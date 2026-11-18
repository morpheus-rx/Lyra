// dxprobe: the D3D12 runtime's answers that docs/d3d12.md §11 lists as "to check", on this PC's GPU and OS runtime. It reads
// nothing from the game.
//
//   dxprobe heap [--adapter Arc] [--mb 256]
//       guest memory opened in place: a 4 GB reserve committed in part, as the host's guest window is, opened with
//       OpenExistingHeapFromAddress1 at several alignments and sizes; a placed buffer over it, checked both ways and timed
//   dxprobe bypass <compute.dxil> [--adapter Arc]
//       one compute shader (RWByteAddressBuffer u0, 64 threads) made into pipelines with its container hash as it is,
//       zeroed, and set to the bypass values; a pipeline that is made runs once and its stores are checked
//   dxprobe freed [--adapter Arc]
//       pages of a heap opened in place given up as the host gives up a freed region's (DiscardVirtualMemory, MEM_RESET,
//       decommitted and committed again, zeroed): what the GPU reads there once the CPU writes the pages again, and what the
//       CPU reads once the GPU writes them
//   dxprobe runtime: the OS runtime's file version
//   dxprobe views [--adapter Arc] [--n 200000] [--repeat 5]
//       what making a view costs the CPU (constant buffer, texture, null, raw buffer), into a shader-visible heap and a CPU
//       one, against copying a made one (CopyDescriptorsSimple): ns a view
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d12.h>   // (third_party/directx-headers, before llvm-mingw's: README.md)
#include <dxgi1_6.h>
#include <dxguids/dxguids.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

static double now_ms() {
    static LARGE_INTEGER f = [] { LARGE_INTEGER x; QueryPerformanceFrequency(&x); return x; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart * 1000.0 / (double)f.QuadPart;
}
template <class T> struct Com {
    T* p = nullptr;
    Com() = default;
    Com(const Com&) = delete;
    Com& operator=(const Com&) = delete;
    ~Com() { if (p) p->Release(); }
    T** put() { if (p) p->Release(); p = nullptr; return &p; }
    void** put_void() { return (void**)put(); }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
static std::string arg_of(int argc, char** argv, const char* name, const char* def = "") {
    for (int i = 1; i + 1 < argc; i++)
        if (!strcmp(argv[i], name)) return argv[i + 1];
    return def;
}
static std::string narrow(const wchar_t* w) {
    const int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, nullptr, 0, nullptr, nullptr);
    std::string s(n > 0 ? n : 1, 0);
    WideCharToMultiByte(CP_UTF8, 0, w, -1, s.data(), (int)s.size(), nullptr, nullptr);
    s.resize(n > 0 ? n - 1 : 0);
    return s;
}

// (MinGW: a method that returns a struct takes the result's address, as the Windows ABI passes it)
static D3D12_HEAP_DESC desc_of(ID3D12Heap* h) {
#if defined(_MSC_VER)
    return h->GetDesc();
#else
    D3D12_HEAP_DESC r;
    return *h->GetDesc(&r);
#endif
}

struct Gpu {
    Com<IDXGIFactory6> factory;
    Com<IDXGIAdapter1> adapter;
    Com<ID3D12Device> dev;
    Com<ID3D12CommandQueue> queue;
    Com<ID3D12CommandAllocator> alloc;
    Com<ID3D12GraphicsCommandList> list;
    Com<ID3D12Fence> fence;
    UINT64 value = 0;
    HANDLE event = nullptr;
    UINT64 ticks = 0;   // (timestamp frequency)
};
static bool open_gpu(Gpu& g, const std::string& want) {
    if (FAILED(CreateDXGIFactory2(0, __uuidof(IDXGIFactory6), g.factory.put_void()))) return false;
    for (UINT i = 0;; i++) {
        Com<IDXGIAdapter1> a;
        if (FAILED(g.factory->EnumAdapterByGpuPreference(i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, __uuidof(IDXGIAdapter1),
                                                         a.put_void())))
            break;
        DXGI_ADAPTER_DESC1 d;
        a->GetDesc1(&d);
        const std::string name = narrow(d.Description);
        if ((d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) || (!want.empty() && name.find(want) == std::string::npos)) continue;
        if (FAILED(D3D12CreateDevice(a.p, D3D_FEATURE_LEVEL_12_0, __uuidof(ID3D12Device), g.dev.put_void()))) continue;
        printf("adapter: %s\n", name.c_str());
        g.adapter.p = a.p, a.p = nullptr;
        break;
    }
    if (!g.dev) {
        printf("no adapter matches \"%s\"\n", want.c_str());
        return false;
    }
    D3D12_COMMAND_QUEUE_DESC qd{D3D12_COMMAND_LIST_TYPE_DIRECT};
    g.dev->CreateCommandQueue(&qd, __uuidof(ID3D12CommandQueue), g.queue.put_void());
    g.dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, __uuidof(ID3D12CommandAllocator), g.alloc.put_void());
    g.dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, g.alloc.p, nullptr, __uuidof(ID3D12GraphicsCommandList),
                             g.list.put_void());
    g.list->Close();
    g.dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, __uuidof(ID3D12Fence), g.fence.put_void());
    g.event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    g.queue->GetTimestampFrequency(&g.ticks);
    return g.queue && g.list && g.fence;
}
static ID3D12GraphicsCommandList* begin(Gpu& g) {
    g.alloc->Reset();
    g.list->Reset(g.alloc.p, nullptr);
    return g.list.p;
}
static bool run(Gpu& g) {
    if (FAILED(g.list->Close())) return false;
    ID3D12CommandList* l = g.list.p;
    g.queue->ExecuteCommandLists(1, &l);
    g.queue->Signal(g.fence.p, ++g.value);
    g.fence->SetEventOnCompletion(g.value, g.event);
    WaitForSingleObject(g.event, 30000);
    const HRESULT r = g.dev->GetDeviceRemovedReason();
    if (FAILED(r)) printf("device removed: 0x%08lx\n", (unsigned long)r);
    return SUCCEEDED(r);
}
static bool buffer(Gpu& g, D3D12_HEAP_TYPE type, UINT64 size, D3D12_RESOURCE_STATES state, Com<ID3D12Resource>& out,
                   D3D12_RESOURCE_FLAGS flags = D3D12_RESOURCE_FLAG_NONE) {
    D3D12_HEAP_PROPERTIES hp{type};
    D3D12_RESOURCE_DESC rd{D3D12_RESOURCE_DIMENSION_BUFFER, 0, size, 1, 1, 1, DXGI_FORMAT_UNKNOWN, {1, 0},
                           D3D12_TEXTURE_LAYOUT_ROW_MAJOR, flags};
    return SUCCEEDED(g.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, state, nullptr, __uuidof(ID3D12Resource),
                                                    out.put_void()));
}
static bool placed(Gpu& g, ID3D12Heap* heap, UINT64 size, Com<ID3D12Resource>& out, HRESULT* why) {
    D3D12_RESOURCE_DESC rd{D3D12_RESOURCE_DIMENSION_BUFFER, 0, size, 1, 1, 1, DXGI_FORMAT_UNKNOWN, {1, 0},
                           D3D12_TEXTURE_LAYOUT_ROW_MAJOR,
                           D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS};
    *why = g.dev->CreatePlacedResource(heap, 0, &rd, D3D12_RESOURCE_STATE_COMMON, nullptr, __uuidof(ID3D12Resource),
                                       out.put_void());
    return SUCCEEDED(*why);
}
static uint32_t word_at(uint64_t i, uint32_t seed) { return (uint32_t)(i * 2654435761u) ^ seed; }

// ---------------------------------------------------------------- heap
static int cmd_heap(int argc, char** argv) {
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"))) return 3;
    Com<ID3D12Device13> d13;
    if (FAILED(g.dev->QueryInterface(__uuidof(ID3D12Device13), d13.put_void()))) {
        printf("no ID3D12Device13: OpenExistingHeapFromAddress1 is not in this runtime\n");
        return 4;
    }
    const UINT64 mb = std::max(1, atoi(arg_of(argc, argv, "--mb", "256").c_str()));
    const UINT64 bytes = mb << 20, reserve = 4ull << 30;
    uint8_t* base = (uint8_t*)VirtualAlloc(nullptr, reserve, MEM_RESERVE, PAGE_NOACCESS);
    if (!base) {
        printf("no 4 GB reserve\n");
        return 2;
    }
    // (as the host's guest window: one reserve, committed where the game uses it)
    uint8_t* at = base + (1ull << 30);
    if (!VirtualAlloc(at, bytes + (1 << 20), MEM_COMMIT, PAGE_READWRITE)) {
        printf("commit failed\n");
        return 2;
    }
    struct Case { const char* what; uint8_t* p; UINT64 n; };
    const Case cases[] = {
        {"64 KB aligned, 64 KB multiple", at, bytes},
        {"4 KB aligned, 4 KB multiple", at + 4096, bytes - 64 * 1024 + 4096},
        {"64 KB aligned, 4 KB multiple", at, bytes - 4096},
        {"inside a committed range, offset 1 MB", at + (1 << 20), bytes - (1 << 20)},
        {"reaching past the commit (should fail)", at + bytes, 8 << 20},
    };
    Com<ID3D12Heap> main;
    for (const Case& c : cases) {
        Com<ID3D12Heap> h;
        const double t = now_ms();
        const HRESULT hr = d13->OpenExistingHeapFromAddress1(c.p, (SIZE_T)c.n, __uuidof(ID3D12Heap), h.put_void());
        const double ms = now_ms() - t;
        printf("open %-40s %7llu KB: 0x%08lx in %.2f ms", c.what, (unsigned long long)(c.n >> 10), (unsigned long)hr, ms);
        if (SUCCEEDED(hr)) {
            const D3D12_HEAP_DESC d = desc_of(h.p);
            Com<ID3D12Resource> b;
            HRESULT why = 0;
            const bool ok = placed(g, h.p, d.SizeInBytes, b, &why);
            printf(" (heap %llu KB, alignment %llu, flags 0x%x, type %d, cpu page %d, pool %d; placed buffer 0x%08lx)",
                   (unsigned long long)(d.SizeInBytes >> 10), (unsigned long long)d.Alignment, (unsigned)d.Flags,
                   (int)d.Properties.Type, (int)d.Properties.CPUPageProperty, (int)d.Properties.MemoryPoolPreference,
                   (unsigned long)why);
            if (ok && !main && c.p == at && c.n == bytes) main.p = h.p, h.p = nullptr;
        }
        printf("\n");
    }
    if (!main) {
        printf("no heap to test copies with\n");
        return 5;
    }
    Com<ID3D12Resource> host;
    HRESULT why = 0;
    placed(g, main.p, bytes, host, &why);
    Com<ID3D12Resource> vram, readback;
    if (!buffer(g, D3D12_HEAP_TYPE_DEFAULT, bytes, D3D12_RESOURCE_STATE_COMMON, vram) ||
        !buffer(g, D3D12_HEAP_TYPE_READBACK, bytes, D3D12_RESOURCE_STATE_COPY_DEST, readback)) {
        printf("no VRAM or readback buffer of %llu MB\n", (unsigned long long)mb);
        return 2;
    }
    // (1) the CPU's words reach the GPU: host -> VRAM -> readback
    uint32_t* w = (uint32_t*)at;
    const uint64_t words = bytes / 4;
    for (uint64_t i = 0; i < words; i++) w[i] = word_at(i, 0x1234567u);
    auto* l = begin(g);
    l->CopyBufferRegion(vram.p, 0, host.p, 0, bytes);
    D3D12_RESOURCE_BARRIER b{D3D12_RESOURCE_BARRIER_TYPE_TRANSITION};
    b.Transition = {vram.p, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, D3D12_RESOURCE_STATE_COPY_DEST,
                    D3D12_RESOURCE_STATE_COPY_SOURCE};
    l->ResourceBarrier(1, &b);
    l->CopyBufferRegion(readback.p, 0, vram.p, 0, bytes);
    if (!run(g)) return 6;
    uint32_t* r = nullptr;
    D3D12_RANGE all{0, (SIZE_T)bytes};
    readback->Map(0, &all, (void**)&r);
    uint64_t bad = 0;
    for (uint64_t i = 0; i < words; i++) bad += r[i] != word_at(i, 0x1234567u);
    readback->Unmap(0, nullptr);
    printf("CPU words read by the GPU: %llu of %llu wrong\n", (unsigned long long)bad, (unsigned long long)words);
    // (2) the GPU's words reach the CPU: VRAM (another pattern, from an upload buffer) -> host
    Com<ID3D12Resource> upload;
    if (!buffer(g, D3D12_HEAP_TYPE_UPLOAD, bytes, D3D12_RESOURCE_STATE_GENERIC_READ, upload)) return 2;
    uint32_t* u = nullptr;
    upload->Map(0, nullptr, (void**)&u);
    for (uint64_t i = 0; i < words; i++) u[i] = word_at(i, 0xBEEF0000u);
    upload->Unmap(0, &all);
    l = begin(g);
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE, b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_DEST;
    l->ResourceBarrier(1, &b);
    l->CopyBufferRegion(vram.p, 0, upload.p, 0, bytes);
    b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST, b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
    l->ResourceBarrier(1, &b);
    l->CopyBufferRegion(host.p, 0, vram.p, 0, bytes);
    if (!run(g)) return 6;
    bad = 0;
    for (uint64_t i = 0; i < words; i++) bad += w[i] != word_at(i, 0xBEEF0000u);
    printf("GPU words read by the CPU: %llu of %llu wrong\n", (unsigned long long)bad, (unsigned long long)words);
    // (3) copy speed both ways, from timestamps
    Com<ID3D12QueryHeap> qh;
    D3D12_QUERY_HEAP_DESC qd{D3D12_QUERY_HEAP_TYPE_TIMESTAMP, 4};
    g.dev->CreateQueryHeap(&qd, __uuidof(ID3D12QueryHeap), qh.put_void());
    Com<ID3D12Resource> stamps;
    buffer(g, D3D12_HEAP_TYPE_READBACK, 32, D3D12_RESOURCE_STATE_COPY_DEST, stamps);
    std::vector<double> in, out;
    for (int rep = 0; rep < 5; rep++) {
        l = begin(g);
        b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE, b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_DEST;
        l->ResourceBarrier(1, &b);
        l->EndQuery(qh.p, D3D12_QUERY_TYPE_TIMESTAMP, 0);
        l->CopyBufferRegion(vram.p, 0, host.p, 0, bytes);
        l->EndQuery(qh.p, D3D12_QUERY_TYPE_TIMESTAMP, 1);
        b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST, b.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
        l->ResourceBarrier(1, &b);
        l->EndQuery(qh.p, D3D12_QUERY_TYPE_TIMESTAMP, 2);
        l->CopyBufferRegion(host.p, 0, vram.p, 0, bytes);
        l->EndQuery(qh.p, D3D12_QUERY_TYPE_TIMESTAMP, 3);
        l->ResolveQueryData(qh.p, D3D12_QUERY_TYPE_TIMESTAMP, 0, 4, stamps.p, 0);
        if (!run(g)) return 6;
        uint64_t* t = nullptr;
        D3D12_RANGE tr{0, 32};
        stamps->Map(0, &tr, (void**)&t);
        const double s_in = (double)(t[1] - t[0]) / (double)g.ticks, s_out = (double)(t[3] - t[2]) / (double)g.ticks;
        stamps->Unmap(0, nullptr);
        in.push_back((double)bytes / s_in / 1e9), out.push_back((double)bytes / s_out / 1e9);
    }
    std::sort(in.begin(), in.end()), std::sort(out.begin(), out.end());
    printf("copy speed, median of 5, GB/s: host heap -> VRAM %.1f, VRAM -> host heap %.1f\n", in[2], out[2]);
    // (4) the cost of opening: a fresh 1 GB commit, opened whole
    uint8_t* big = base + (2ull << 30);
    if (VirtualAlloc(big, 1ull << 30, MEM_COMMIT, PAGE_READWRITE)) {
        for (int pass = 0; pass < 2; pass++) {
            Com<ID3D12Heap> h;
            const double t = now_ms();
            const HRESULT hr = d13->OpenExistingHeapFromAddress1(big, 1ull << 30, __uuidof(ID3D12Heap), h.put_void());
            printf("open 1 GB, %s: 0x%08lx in %.1f ms\n", pass ? "touched" : "never touched", (unsigned long)hr, now_ms() - t);
            if (!pass) memset(big, 1, 1ull << 30);
        }
    }
    return 0;
}

// ---------------------------------------------------------------- freed
// (host/hos_mem.c discard_pages: a region the game gives back. The heap locks the pages it was opened over: given up under it,
// a page may come back to the CPU as a new one while the GPU keeps the old)
static int cmd_freed(int argc, char** argv) {
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"))) return 3;
    Com<ID3D12Device13> d13;
    if (FAILED(g.dev->QueryInterface(__uuidof(ID3D12Device13), d13.put_void()))) {
        printf("no ID3D12Device13: OpenExistingHeapFromAddress1 is not in this runtime\n");
        return 4;
    }
    typedef DWORD(WINAPI * DiscardFn)(PVOID, SIZE_T);
    const DiscardFn discard = (DiscardFn)(void*)GetProcAddress(GetModuleHandleA("kernel32.dll"), "DiscardVirtualMemory");
    const UINT64 bytes = 1 << 20, words = bytes / 4;
    uint8_t* base = (uint8_t*)VirtualAlloc(nullptr, 64ull << 20, MEM_RESERVE, PAGE_NOACCESS);
    Com<ID3D12Resource> upload, readback;
    if (!base || !buffer(g, D3D12_HEAP_TYPE_UPLOAD, bytes, D3D12_RESOURCE_STATE_GENERIC_READ, upload) ||
        !buffer(g, D3D12_HEAP_TYPE_READBACK, bytes, D3D12_RESOURCE_STATE_COPY_DEST, readback)) {
        printf("no reserve, upload or readback buffer\n");
        return 2;
    }
    const char* const ways[] = {"kept (nothing done)", "DiscardVirtualMemory", "MEM_RESET", "decommitted, committed again",
                                "zeroed in place"};
    constexpr uint32_t kA = 0xA0000000u, kB = 0xB0000000u, kC = 0xC0000000u;
    for (int way = 0; way < 5; way++) {
        uint8_t* at = base + (UINT64)way * (4ull << 20);
        if (!VirtualAlloc(at, bytes, MEM_COMMIT, PAGE_READWRITE)) return 2;
        uint32_t* w = (uint32_t*)at;
        for (uint64_t i = 0; i < words; i++) w[i] = word_at(i, kA);
        Com<ID3D12Heap> heap;
        Com<ID3D12Resource> host;
        HRESULT why = 0;
        if (FAILED(d13->OpenExistingHeapFromAddress1(at, (SIZE_T)bytes, __uuidof(ID3D12Heap), heap.put_void())) ||
            !placed(g, heap.p, bytes, host, &why)) {
            printf("%s: the heap did not open\n", ways[way]);
            continue;
        }
        // (the GPU reads it once before the free: its pages mapped and in use)
        auto* l = begin(g);
        l->CopyBufferRegion(readback.p, 0, host.p, 0, bytes);
        if (!run(g)) return 6;
        // the free
        bool done = true;
        if (way == 1) done = discard && discard(at, (SIZE_T)bytes) == ERROR_SUCCESS;
        if (way == 2) done = VirtualAlloc(at, (SIZE_T)bytes, MEM_RESET, PAGE_READWRITE) != nullptr;
        if (way == 3)
            done = VirtualFree(at, (SIZE_T)bytes, MEM_DECOMMIT) && VirtualAlloc(at, (SIZE_T)bytes, MEM_COMMIT, PAGE_READWRITE);
        if (way == 4) memset(at, 0, bytes);
        uint64_t zero_after = 0;
        for (uint64_t i = 0; i < words; i++) zero_after += w[i] == 0;
        // the CPU writes the pages again; the GPU reads them
        for (uint64_t i = 0; i < words; i++) w[i] = word_at(i, kB);
        l = begin(g);
        l->CopyBufferRegion(readback.p, 0, host.p, 0, bytes);
        if (!run(g)) return 6;
        uint32_t* r = nullptr;
        D3D12_RANGE all{0, (SIZE_T)bytes};
        readback->Map(0, &all, (void**)&r);
        uint64_t got_b = 0, got_a = 0, got_0 = 0;
        for (uint64_t i = 0; i < words; i++)
            got_b += r[i] == word_at(i, kB), got_a += r[i] == word_at(i, kA), got_0 += r[i] == 0;
        readback->Unmap(0, nullptr);
        // the GPU writes them; the CPU reads them
        uint32_t* u = nullptr;
        upload->Map(0, nullptr, (void**)&u);
        for (uint64_t i = 0; i < words; i++) u[i] = word_at(i, kC);
        upload->Unmap(0, &all);
        l = begin(g);
        l->CopyBufferRegion(host.p, 0, upload.p, 0, bytes);
        if (!run(g)) return 6;
        uint64_t cpu_c = 0, cpu_b = 0;
        for (uint64_t i = 0; i < words; i++) cpu_c += w[i] == word_at(i, kC), cpu_b += w[i] == word_at(i, kB);
        printf("%-30s %s; the CPU read %3.0f%% zero after it. The GPU read the CPU's new words in %3.0f%% (the old in %3.0f%%, "
               "zero in %3.0f%%); the CPU read the GPU's in %3.0f%% (its own in %3.0f%%)\n",
               ways[way], done ? "done" : "FAILED", 100.0 * zero_after / words, 100.0 * got_b / words, 100.0 * got_a / words,
               100.0 * got_0 / words, 100.0 * cpu_c / words, 100.0 * cpu_b / words);
    }
    return 0;
}

// ---------------------------------------------------------------- bypass
static bool read_file(const char* p, std::vector<uint8_t>& out) {
    FILE* f = fopen(p, "rb");
    if (!f) return false;
    uint8_t buf[1 << 16];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) out.insert(out.end(), buf, buf + n);
    fclose(f);
    return true;
}
static int cmd_bypass(int argc, char** argv) {
    std::vector<uint8_t> dxil;
    if (argc < 3 || !read_file(argv[2], dxil) || dxil.size() < 32 || memcmp(dxil.data(), "DXBC", 4)) {
        printf("usage: dxprobe bypass <compute.dxil>: a DXIL container\n");
        return 2;
    }
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"))) return 3;
    printf("its hash:");
    for (int i = 4; i < 20; i++) printf(" %02x", dxil[i]);
    printf("\n");
    // (root signature: a root UAV at u0)
    D3D12_ROOT_PARAMETER1 p{D3D12_ROOT_PARAMETER_TYPE_UAV};
    p.Descriptor = {0, 0, D3D12_ROOT_DESCRIPTOR_FLAG_NONE};
    D3D12_VERSIONED_ROOT_SIGNATURE_DESC rs{D3D_ROOT_SIGNATURE_VERSION_1_1};
    rs.Desc_1_1 = {1, &p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    Com<ID3DBlob> blob, err;
    if (FAILED(D3D12SerializeVersionedRootSignature(&rs, blob.put(), err.put()))) return 2;
    Com<ID3D12RootSignature> root;
    if (FAILED(g.dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), __uuidof(ID3D12RootSignature),
                                          root.put_void())))
        return 2;
    Com<ID3D12Resource> out, readback;
    if (!buffer(g, D3D12_HEAP_TYPE_DEFAULT, 256, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, out,
                D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS) ||
        !buffer(g, D3D12_HEAP_TYPE_READBACK, 256, D3D12_RESOURCE_STATE_COPY_DEST, readback))
        return 2;
    struct Variant { const char* what; int fill; };   // (-1: as it is)
    const Variant vs[] = {{"as it is", -1}, {"zeroed", 0}, {"all 0x01 (bypass)", 1}, {"all 0x02 (preview bypass)", 2}};
    for (const Variant& v : vs) {
        std::vector<uint8_t> d = dxil;
        if (v.fill >= 0) memset(d.data() + 4, v.fill, 16);
        D3D12_COMPUTE_PIPELINE_STATE_DESC cd{root.p, {d.data(), d.size()}};
        Com<ID3D12PipelineState> pso;
        const HRESULT hr = g.dev->CreateComputePipelineState(&cd, __uuidof(ID3D12PipelineState), pso.put_void());
        printf("hash %-26s pipeline 0x%08lx", v.what, (unsigned long)hr);
        if (SUCCEEDED(hr)) {
            auto* l = begin(g);
            l->SetComputeRootSignature(root.p);
            l->SetPipelineState(pso.p);
            l->SetComputeRootUnorderedAccessView(0, out->GetGPUVirtualAddress());
            l->Dispatch(1, 1, 1);
            D3D12_RESOURCE_BARRIER b{D3D12_RESOURCE_BARRIER_TYPE_TRANSITION};
            b.Transition = {out.p, 0, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE};
            l->ResourceBarrier(1, &b);
            l->CopyBufferRegion(readback.p, 0, out.p, 0, 256);
            b.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE, b.Transition.StateAfter = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
            l->ResourceBarrier(1, &b);
            if (!run(g)) return 6;
            uint32_t* r = nullptr;
            D3D12_RANGE all{0, 256};
            readback->Map(0, &all, (void**)&r);
            int bad = 0;
            for (uint32_t i = 0; i < 64; i++) bad += r[i] != (i ^ 0xA5A5A5A5u);
            readback->Unmap(0, nullptr);
            printf(", ran: %d of 64 words wrong", bad);
        }
        printf("\n");
    }
    return 0;
}

// ---------------------------------------------------------------- meshlanes
// How many lanes the GPU runs an amplification and a mesh shader with: each stores its WaveGetLaneCount at word 0 (task) and 1
// (mesh), the lanes a WaveActiveBallot(true) counts at 2 and 3, and each thread's WaveGetLaneIndex from byte 256 (task) and 512
// (mesh); a second mesh shader stores its own at 4 and 5 and from byte 768. One workgroup of each, 32 threads
static bool mesh_pso(Gpu& g, ID3D12RootSignature* root, const std::vector<uint8_t>* as, const std::vector<uint8_t>& ms,
                     Com<ID3D12PipelineState>& out, HRESULT* why) {
    // (a subobject: its type, then the struct at that struct's own alignment, the whole aligned to a pointer: d3dx12's
    // CD3DX12_PIPELINE_STATE_STREAM_SUBOBJECT)
    std::vector<uint8_t> stream;
    const auto add = [&](D3D12_PIPELINE_STATE_SUBOBJECT_TYPE type, const void* data, size_t size, size_t align) {
        const size_t at = (stream.size() + sizeof(void*) - 1) & ~(sizeof(void*) - 1);
        const size_t body = (at + sizeof type + align - 1) & ~(align - 1);
        stream.resize((body + size + sizeof(void*) - 1) & ~(sizeof(void*) - 1));
        memcpy(stream.data() + at, &type, sizeof type);
        memcpy(stream.data() + body, data, size);
    };
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_ROOT_SIGNATURE, &root, sizeof root, alignof(ID3D12RootSignature*));
    D3D12_SHADER_BYTECODE a{as ? as->data() : nullptr, as ? as->size() : 0}, m{ms.data(), ms.size()};
    if (as) add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_AS, &a, sizeof a, alignof(D3D12_SHADER_BYTECODE));
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_MS, &m, sizeof m, alignof(D3D12_SHADER_BYTECODE));
    D3D12_RT_FORMAT_ARRAY rts{};
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RENDER_TARGET_FORMATS, &rts, sizeof rts, alignof(D3D12_RT_FORMAT_ARRAY));
    D3D12_DEPTH_STENCIL_DESC ds{};
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_DEPTH_STENCIL, &ds, sizeof ds, alignof(D3D12_DEPTH_STENCIL_DESC));
    D3D12_RASTERIZER_DESC rs{D3D12_FILL_MODE_SOLID, D3D12_CULL_MODE_NONE};
    rs.DepthClipEnable = TRUE;
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RASTERIZER, &rs, sizeof rs, alignof(D3D12_RASTERIZER_DESC));
    Com<ID3D12Device2> d2;
    if (FAILED(g.dev->QueryInterface(__uuidof(ID3D12Device2), d2.put_void()))) return *why = E_NOINTERFACE, false;
    D3D12_PIPELINE_STATE_STREAM_DESC sd{stream.size(), stream.data()};
    *why = d2->CreatePipelineState(&sd, __uuidof(ID3D12PipelineState), out.put_void());
    return SUCCEEDED(*why);
}
static int cmd_meshlanes(int argc, char** argv) {
    std::vector<uint8_t> as, ms, ms2;
    if (argc < 5 || !read_file(argv[2], as) || !read_file(argv[3], ms) || !read_file(argv[4], ms2)) {
        printf("usage: dxprobe meshlanes <as.dxil> <ms.dxil> <ms2.dxil>\n");
        return 2;
    }
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"))) return 3;
    D3D12_FEATURE_DATA_D3D12_OPTIONS1 o1{};
    g.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS1, &o1, sizeof o1);
    D3D12_FEATURE_DATA_D3D12_OPTIONS7 o7{};
    g.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS7, &o7, sizeof o7);
    printf("wave lanes %u-%u, mesh shader tier %d\n", o1.WaveLaneCountMin, o1.WaveLaneCountMax, (int)o7.MeshShaderTier);
    D3D12_ROOT_PARAMETER1 p{D3D12_ROOT_PARAMETER_TYPE_UAV};
    p.Descriptor = {0, 0, D3D12_ROOT_DESCRIPTOR_FLAG_NONE};
    D3D12_VERSIONED_ROOT_SIGNATURE_DESC rsd{D3D_ROOT_SIGNATURE_VERSION_1_1};
    rsd.Desc_1_1 = {1, &p, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
    Com<ID3DBlob> blob, err;
    if (FAILED(D3D12SerializeVersionedRootSignature(&rsd, blob.put(), err.put()))) return 2;
    Com<ID3D12RootSignature> root;
    if (FAILED(g.dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), __uuidof(ID3D12RootSignature),
                                          root.put_void())))
        return 2;
    Com<ID3D12Resource> out, readback;
    if (!buffer(g, D3D12_HEAP_TYPE_DEFAULT, 1024, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, out, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS) ||
        !buffer(g, D3D12_HEAP_TYPE_READBACK, 1024, D3D12_RESOURCE_STATE_COPY_DEST, readback))
        return 2;
    Com<ID3D12GraphicsCommandList6> l6;
    if (FAILED(g.list->QueryInterface(__uuidof(ID3D12GraphicsCommandList6), l6.put_void()))) return printf("no list 6\n"), 2;
    for (int round = 0; round < 3; round++) {
        Com<ID3D12PipelineState> a, b;
        HRESULT ha = 0, hb = 0;
        if (!mesh_pso(g, root.p, &as, ms, a, &ha) || !mesh_pso(g, root.p, nullptr, ms2, b, &hb)) {
            printf("pipelines: 0x%08lx 0x%08lx\n", (unsigned long)ha, (unsigned long)hb);
            return 4;
        }
        auto* l = begin(g);
        l->SetGraphicsRootSignature(root.p);
        l->SetGraphicsRootUnorderedAccessView(0, out->GetGPUVirtualAddress());
        l->SetPipelineState(a.p);
        l6->DispatchMesh(1, 1, 1);
        l->SetPipelineState(b.p);
        l6->DispatchMesh(1, 1, 1);
        D3D12_RESOURCE_BARRIER t{D3D12_RESOURCE_BARRIER_TYPE_TRANSITION};
        t.Transition = {out.p, 0, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE};
        l->ResourceBarrier(1, &t);
        l->CopyBufferRegion(readback.p, 0, out.p, 0, 1024);
        t.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_SOURCE, t.Transition.StateAfter = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
        l->ResourceBarrier(1, &t);
        if (!run(g)) return 6;
        uint32_t* r = nullptr;
        D3D12_RANGE all{0, 1024};
        readback->Map(0, &all, (void**)&r);
        printf("task: %u lanes, ballot %u; mesh: %u lanes, ballot %u; heavy mesh: %u lanes, ballot %u\n", r[0], r[2], r[1], r[3],
               r[4], r[5]);
        for (int k = 0; k < 3; k++) {
            printf("  %s lane ids:", k == 0 ? "task " : k == 1 ? "mesh " : "heavy");
            for (int i = 0; i < 32; i++) printf(" %u", r[64 + k * 64 + i]);
            printf("\n");
        }
        readback->Unmap(0, nullptr);
    }
    return 0;
}

// ---------------------------------------------------------------- views
// What a view costs the CPU to make, against copying one made before from a heap the shaders do not see
// (CopyDescriptorsSimple): constant buffer views at addresses that move as the upload ring's do, a texture's SRV, a null SRV,
// a raw buffer's UAV at moving offsets, each written into a shader-visible heap (as the replay's tables are) and into a CPU
// one. The best of --repeat rounds of --n each, in ns a view
static int cmd_views(int argc, char** argv) {
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"))) return 3;
    const int n = std::max(1000, atoi(arg_of(argc, argv, "--n", "200000").c_str()));
    const int repeat = std::max(1, atoi(arg_of(argc, argv, "--repeat", "5").c_str()));
    constexpr UINT kVisible = 65536, kCpu = 4096;
    constexpr UINT64 kRing = 64ull << 20;
    Com<ID3D12DescriptorHeap> visible, cpu;
    D3D12_DESCRIPTOR_HEAP_DESC hd{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, kVisible, D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE, 0};
    if (FAILED(g.dev->CreateDescriptorHeap(&hd, __uuidof(ID3D12DescriptorHeap), visible.put_void()))) return 2;
    hd.NumDescriptors = kCpu, hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_NONE;
    if (FAILED(g.dev->CreateDescriptorHeap(&hd, __uuidof(ID3D12DescriptorHeap), cpu.put_void()))) return 2;
    const UINT step = g.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    D3D12_CPU_DESCRIPTOR_HANDLE vis0, cpu0;
#if defined(_MSC_VER)
    vis0 = visible->GetCPUDescriptorHandleForHeapStart(), cpu0 = cpu->GetCPUDescriptorHandleForHeapStart();
#else
    visible->GetCPUDescriptorHandleForHeapStart(&vis0), cpu->GetCPUDescriptorHandleForHeapStart(&cpu0);
#endif
    Com<ID3D12Resource> ring, store, tex;
    if (!buffer(g, D3D12_HEAP_TYPE_UPLOAD, kRing, D3D12_RESOURCE_STATE_GENERIC_READ, ring) ||
        !buffer(g, D3D12_HEAP_TYPE_DEFAULT, kRing, D3D12_RESOURCE_STATE_COMMON, store, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS))
        return 2;
    D3D12_HEAP_PROPERTIES hp{D3D12_HEAP_TYPE_DEFAULT};
    D3D12_RESOURCE_DESC td{D3D12_RESOURCE_DIMENSION_TEXTURE2D, 0, 256, 256, 1, 9, DXGI_FORMAT_R8G8B8A8_UNORM, {1, 0},
                           D3D12_TEXTURE_LAYOUT_UNKNOWN, D3D12_RESOURCE_FLAG_NONE};
    if (FAILED(g.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &td, D3D12_RESOURCE_STATE_COMMON, nullptr,
                                              __uuidof(ID3D12Resource), tex.put_void())))
        return 2;
    const D3D12_GPU_VIRTUAL_ADDRESS va0 = ring->GetGPUVirtualAddress();
    printf("descriptor size %u bytes; %d views a round, best of %d\n", step, n, repeat);
    D3D12_SHADER_RESOURCE_VIEW_DESC srv{};
    srv.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    srv.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
    srv.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    srv.Texture2D.MipLevels = 9;
    D3D12_SHADER_RESOURCE_VIEW_DESC none = srv;
    none.Texture2D.MipLevels = 1;
    for (UINT i = 0; i < kCpu; i++)   // (the copies' sources: SRVs of the texture's levels, CBVs, by turns)
        if (i % 2) {
            D3D12_CONSTANT_BUFFER_VIEW_DESC c{va0 + (UINT64)i * 4096, 256u * (1 + i % 16)};
            g.dev->CreateConstantBufferView(&c, {cpu0.ptr + (SIZE_T)i * step});
        } else {
            D3D12_SHADER_RESOURCE_VIEW_DESC d = srv;
            d.Texture2D.MostDetailedMip = i % 9, d.Texture2D.MipLevels = 9 - i % 9;
            g.dev->CreateShaderResourceView(tex.p, &d, {cpu0.ptr + (SIZE_T)i * step});
        }
    const auto time = [&](const char* what, auto&& one) {
        double best = 1e30;
        for (int r = 0; r < repeat; r++) {
            const double t0 = now_ms();
            for (int i = 0; i < n; i++) one(i);
            best = std::min(best, (now_ms() - t0) * 1e6 / n);
        }
        printf("  %-58s %7.1f ns\n", what, best);
    };
    for (const bool shown : {true, false}) {
        const D3D12_CPU_DESCRIPTOR_HANDLE base = shown ? vis0 : cpu0;
        const UINT slots = shown ? kVisible : kCpu;
        const auto at = [&](int i) { return D3D12_CPU_DESCRIPTOR_HANDLE{base.ptr + (SIZE_T)((UINT)i % slots) * step}; };
        printf("into the %s heap:\n", shown ? "shader-visible" : "CPU");
        time("CreateConstantBufferView (moving address, 256-4096 bytes)", [&](int i) {
            D3D12_CONSTANT_BUFFER_VIEW_DESC c{va0 + ((UINT64)i * 768 & (kRing - 1) & ~255ull), 256u * (1 + i % 16)};
            g.dev->CreateConstantBufferView(&c, at(i));
        });
        time("CreateShaderResourceView (a texture's levels)", [&](int i) {
            D3D12_SHADER_RESOURCE_VIEW_DESC d = srv;
            d.Texture2D.MostDetailedMip = i % 3;
            d.Texture2D.MipLevels = 9 - i % 3;
            g.dev->CreateShaderResourceView(tex.p, &d, at(i));
        });
        time("CreateShaderResourceView (null)", [&](int i) { g.dev->CreateShaderResourceView(nullptr, &none, at(i)); });
        time("CreateUnorderedAccessView (raw buffer, moving offset)", [&](int i) {
            D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
            u.Format = DXGI_FORMAT_R32_TYPELESS;
            u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
            u.Buffer.FirstElement = (UINT64)(i * 64) % (kRing / 8);
            u.Buffer.NumElements = 4096;
            u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
            g.dev->CreateUnorderedAccessView(store.p, nullptr, &u, at(i));
        });
        if (shown) {
            time("CopyDescriptorsSimple, 1 from the CPU heap", [&](int i) {
                g.dev->CopyDescriptorsSimple(1, at(i), {cpu0.ptr + (SIZE_T)((UINT)(i * 7) % kCpu) * step},
                                             D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
            });
            time("CopyDescriptorsSimple, 8 from the CPU heap (a view's share)", [&](int i) {
                if (i % 8 == 0)
                    g.dev->CopyDescriptorsSimple(8, at(i), {cpu0.ptr + (SIZE_T)((UINT)(i * 7) % (kCpu - 8)) * step},
                                                 D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
            });
        }
    }
    return 0;
}

static int cmd_runtime() {
    wchar_t path[MAX_PATH];
    GetSystemDirectoryW(path, MAX_PATH);
    for (const wchar_t* dll : {L"\\d3d12core.dll", L"\\d3d12.dll", L"\\d3d12SDKLayers.dll"}) {
        std::wstring p = std::wstring(path) + dll;
        DWORD h = 0, n = GetFileVersionInfoSizeW(p.c_str(), &h);
        std::vector<uint8_t> v(n ? n : 1);
        VS_FIXEDFILEINFO* f = nullptr;
        UINT fl = 0;
        if (n && GetFileVersionInfoW(p.c_str(), 0, n, v.data()) && VerQueryValueW(v.data(), L"\\", (void**)&f, &fl) && f)
            printf("%s: %u.%u.%u.%u\n", narrow(dll + 1).c_str(), HIWORD(f->dwFileVersionMS), LOWORD(f->dwFileVersionMS),
                   HIWORD(f->dwFileVersionLS), LOWORD(f->dwFileVersionLS));
        else
            printf("%s: not found\n", narrow(dll + 1).c_str());
    }
    return 0;
}

int main(int argc, char** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc >= 2 && !strcmp(argv[1], "heap")) return cmd_heap(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "bypass")) return cmd_bypass(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "freed")) return cmd_freed(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "runtime")) return cmd_runtime();
    if (argc >= 2 && !strcmp(argv[1], "meshlanes")) return cmd_meshlanes(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "views")) return cmd_views(argc, argv);
    printf("usage: dxprobe heap [--mb N] | freed | bypass <compute.dxil> | runtime | meshlanes | views [--n N]\n");
    return 1;
}
