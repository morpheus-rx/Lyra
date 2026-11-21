// (longshot) The Direct3D 12 back end's device: the adapter, the device, one direct queue and its timeline, the command lists.
// docs/d3d12.md, sections 6 and 10. The debug layer, DRED, markers and the capture tools are d3d_diag.cpp's.
#include "d3d_internal.h"

#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace d3d {

const MkwVkHost* host;
Device dev;
ViewHeap rtv_heap, dsv_heap;

void logf(const char* fmt, ...) {
    char b[2048];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    if (host && host->log) host->log(b);
}
void log_long(const std::string& text) {
    // (the host cuts a line at 1 KB: a longer one goes in pieces of at most 960 bytes, cut after a "; ", the later ones marked)
    constexpr size_t kPiece = 960;
    size_t at = 0;
    bool first = true;
    while (at < text.size()) {
        size_t n = std::min(kPiece, text.size() - at);
        if (at + n < text.size()) {
            const size_t cut = text.rfind("; ", at + n - 1);
            if (cut != std::string::npos && cut > at) n = cut + 2 - at;
        }
        logf("%s%.*s", first ? "" : "d3d12:   ... ", (int)n, text.c_str() + at);
        at += n;
        first = false;
    }
}
bool env_on(const char* name) {
    const char* e = getenv(name);
    return e && *e && strcmp(e, "0") != 0;
}
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}
void thread_named(const wchar_t* what) {
    SetThreadDescription(GetCurrentThread(), (std::wstring(L"mkw_vk d3d12 ") + what).c_str());
}
std::string narrow(const wchar_t* text) {
    const int n = WideCharToMultiByte(CP_UTF8, 0, text, -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return {};
    std::string s((size_t)n - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, text, -1, s.data(), n, nullptr, nullptr);
    return s;
}
std::wstring widen(const char* text) {
    const int n = MultiByteToWideChar(CP_UTF8, 0, text, -1, nullptr, 0);
    if (n <= 1) return {};
    std::wstring s((size_t)n - 1, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text, -1, s.data(), n);
    return s;
}

template <class T>
static void move_ref(Ref<T>& to, Ref<T>& from) {
    to.reset();
    to.p = from.p;
    from.p = nullptr;
}

bool device_ok(HRESULT hr, const char* what) {
    if (SUCCEEDED(hr)) return true;
    const HRESULT why = dev.dev ? dev.dev->GetDeviceRemovedReason() : S_OK;
    if (FAILED(why)) {
        if (!dev.lost.exchange(true)) {
            logf("d3d12: device lost: %s failed (%#lx): the device was removed (%#lx). Nothing more is drawn", what,
                 (unsigned long)hr, (unsigned long)why);
            dred_report();
            if (host && host->log_flush) host->log_flush();
        }
        return false;
    }
    static std::atomic<int> logged{0};
    if (logged++ < 64) logf("d3d12: %s failed (%#lx)", what, (unsigned long)hr);
    return false;
}

bool ViewHeap::create(D3D12_DESCRIPTOR_HEAP_TYPE type, UINT n) {
    D3D12_DESCRIPTOR_HEAP_DESC d{};
    d.Type = type;
    d.NumDescriptors = n;
    if (!device_ok(dev.dev->CreateDescriptorHeap(&d, IID_PPV_ARGS(heap.put())), "CreateDescriptorHeap")) return false;
    step = dev.dev->GetDescriptorHandleIncrementSize(type);
    count = n;
    return true;
}
bool ViewHeap::alloc(D3D12_CPU_DESCRIPTOR_HANDLE* out) {
    UINT i;
    if (!free_slots.empty()) {
        i = free_slots.back();
        free_slots.pop_back();
    } else if (heap && next < count) {
        i = next++;
    } else {
        return false;
    }
    *out = cpu_start(heap.get());
    out->ptr += (SIZE_T)i * step;
    changes++;
    return true;
}
void ViewHeap::release(D3D12_CPU_DESCRIPTOR_HANDLE h) {
    if (!heap || !h.ptr) return;
    free_slots.push_back((UINT)((h.ptr - cpu_start(heap.get()).ptr) / step));
}

// ---- command lists: a pool, each with its own allocator, taken again once the GPU is past it ----
namespace {
struct Slot {
    Ref<ID3D12CommandAllocator> alloc;
    Ref<ID3D12GraphicsCommandList> list;
    uint64_t done_at = 0;
};
std::vector<std::unique_ptr<Slot>> slots;
Slot* open_slot;
}  // namespace

ID3D12GraphicsCommandList* cmd() {
    if (mesh_batch_pending) mesh_batch_emit();   // (first: what comes after its draws in the stream comes after them here)
    if (open_slot) return open_slot->list.get();
    if (dev.lost) return nullptr;
    const uint64_t done = dev.fence->GetCompletedValue();
    Slot* s = nullptr;
    for (auto& x : slots)
        if (x->done_at <= done) {
            s = x.get();
            break;
        }
    if (!s && slots.size() >= 64) {   // (all in flight: the oldest, once the GPU is past it)
        s = slots[0].get();
        for (auto& x : slots)
            if (x->done_at < s->done_at) s = x.get();
        gpu_wait(s->done_at);
    }
    if (!s) {
        auto n = std::make_unique<Slot>();
        if (!device_ok(dev.dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(n->alloc.put())),
                       "CreateCommandAllocator") ||
            !device_ok(dev.dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, n->alloc.get(), nullptr,
                                                  IID_PPV_ARGS(n->list.put())),
                       "CreateCommandList"))
            return nullptr;
        n->list->Close();
        name_object(n->alloc.get(), "replay list %zu's allocator", slots.size());
        name_object(n->list.get(), "replay list %zu", slots.size());
        diag_list_named(n->list.get(), ("replay list " + std::to_string(slots.size())).c_str());
        s = n.get();
        slots.push_back(std::move(n));
    }
    if (!device_ok(s->alloc->Reset(), "ID3D12CommandAllocator::Reset") ||
        !device_ok(s->list->Reset(s->alloc.get(), nullptr), "ID3D12GraphicsCommandList::Reset"))
        return nullptr;
    open_slot = s;
    diag_list_opened(s->list.get());   // (the open pass's event and timer go on in it)
    return s->list.get();
}

ID3D12GraphicsCommandList* cmd_open() {
    if (mesh_batch_pending) mesh_batch_emit();   // (a batch waiting opens the list it is recorded on)
    return open_slot ? open_slot->list.get() : nullptr;
}

uint64_t cmd_flush() {
    if (mesh_batch_pending) mesh_batch_emit();   // (on the list sent: its views and copies are that list's)
    if (Slot* s = open_slot) {
        draws_list_closing(s->list.get());                    // (the bounce's live copies back to their pools)
        diag_list_closing(s->list.get(), dev.signaled + 1);   // (its events end, its timestamps resolve)
        open_slot = nullptr;
        if (device_ok(s->list->Close(), "ID3D12GraphicsCommandList::Close") && !dev.lost) {
            ID3D12CommandList* lists[] = {s->list.get()};
            dev.queue->ExecuteCommandLists(1, lists);
            if (device_ok(dev.queue->Signal(dev.fence.get(), dev.signaled + 1), "ID3D12CommandQueue::Signal")) dev.signaled++;
        }
        s->done_at = dev.signaled;
        rings_flushed(dev.signaled);
        debug_messages();
    }
    return dev.signaled;
}

void gpu_wait(uint64_t value) {
    if (!dev.fence || dev.fence->GetCompletedValue() >= value) return;
    dev.fence->SetEventOnCompletion(value, nullptr);   // (no event: blocks until then; a removed device ends it)
}

bool device_create() {
    diag_before_device();
    if (FAILED(CreateDXGIFactory2(debug_level() > 0 ? DXGI_CREATE_FACTORY_DEBUG : 0, IID_PPV_ARGS(dev.factory.put()))) &&
        FAILED(CreateDXGIFactory2(0, IID_PPV_ARGS(dev.factory.put())))) {
        logf("d3d12: no DXGI factory: this back end draws nothing");
        return false;
    }
    // (the adapter: the high-performance one first, the discrete card; RX_D3D12_ADAPTER=<text>: the first whose name has it)
    const char* want = getenv("RX_D3D12_ADAPTER");
    for (UINT i = 0;; i++) {
        Ref<IDXGIAdapter1> a;
        if (dev.factory->EnumAdapterByGpuPreference(i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, IID_PPV_ARGS(a.put())) ==
            DXGI_ERROR_NOT_FOUND)
            break;
        DXGI_ADAPTER_DESC1 desc{};
        if (!a || FAILED(a->GetDesc1(&desc)) || (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) continue;
        const std::string name = narrow(desc.Description);
        if (want && *want && name.find(want) == std::string::npos) continue;
        Ref<ID3D12Device> d;
        if (FAILED(D3D12CreateDevice(a.get(), D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(d.put())))) {
            logf("d3d12: %s makes no Direct3D 12 device of feature level 12_0", name.c_str());
            continue;
        }
        move_ref(dev.adapter, a);
        move_ref(dev.dev, d);
        dev.name = name;
        dev.vendor = desc.VendorId;
        dev.device_id = desc.DeviceId;
        LARGE_INTEGER umd{};
        if (SUCCEEDED(dev.adapter->CheckInterfaceSupport(__uuidof(IDXGIDevice), &umd))) {
            char v[64];
            snprintf(v, sizeof v, "%u.%u.%u.%u", (unsigned)HIWORD(umd.HighPart), (unsigned)LOWORD(umd.HighPart),
                     (unsigned)HIWORD(umd.LowPart), (unsigned)LOWORD(umd.LowPart));
            dev.driver = v;
        }
        break;
    }
    if (!dev.dev) {
        logf("d3d12: no adapter%s%s makes a Direct3D 12 device: this back end draws nothing", want && *want ? " named " : "",
             want && *want ? want : "");
        return false;
    }
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    if (!device_ok(dev.dev->CreateCommandQueue(&q, IID_PPV_ARGS(dev.queue.put())), "CreateCommandQueue") ||
        !device_ok(dev.dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(dev.fence.put())), "CreateFence") ||
        !rtv_heap.create(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 4096) || !dsv_heap.create(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1024))
        return false;
    {
        Ref<IDXGIFactory5> f5;
        BOOL allow = FALSE;
        if (SUCCEEDED(dev.factory->QueryInterface(IID_PPV_ARGS(f5.put()))) &&
            SUCCEEDED(f5->CheckFeatureSupport(DXGI_FEATURE_PRESENT_ALLOW_TEARING, &allow, sizeof allow)))
            dev.tearing = allow != FALSE;
    }
    diag_device_made();
    // (what the later milestones need: the shader model, binding tier, wave sizes, mesh shaders, enhanced barriers)
    D3D12_FEATURE_DATA_SHADER_MODEL sm{(D3D_SHADER_MODEL)0x69};
    while (FAILED(dev.dev->CheckFeatureSupport(D3D12_FEATURE_SHADER_MODEL, &sm, sizeof sm)) && sm.HighestShaderModel > 0x60)
        sm.HighestShaderModel = (D3D_SHADER_MODEL)(sm.HighestShaderModel - 1);
    D3D12_FEATURE_DATA_D3D12_OPTIONS o0{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS1 o1{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS7 o7{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS12 o12{};
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS, &o0, sizeof o0);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS1, &o1, sizeof o1);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS7, &o7, sizeof o7);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS12, &o12, sizeof o12);
    D3D12_FEATURE_DATA_D3D12_OPTIONS4 o4{};
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS4, &o4, sizeof o4);
    dev.caps.shader_model_minor = (uint32_t)sm.HighestShaderModel & 15;
    dev.caps.binding_tier = (int)o0.ResourceBindingTier;
    dev.caps.fp64 = o0.DoublePrecisionFloatShaderOps != FALSE;
    dev.caps.fp16 = o4.Native16BitShaderOpsSupported != FALSE;
    dev.caps.int64 = o1.Int64ShaderOps != FALSE;
    // (64-bit atomics on raw buffers, the storage buffers': shader model 6.6 has them wherever it has 64-bit integers)
    dev.caps.int64_atomics = dev.caps.int64 && dev.caps.shader_model_minor >= 6;
    dev.caps.vp_rt_index_any = o0.VPAndRTArrayIndexFromAnyShaderFeedingRasterizerSupportedWithoutGSEmulation != FALSE;
    dev.caps.wave_min = o1.WaveLaneCountMin;
    dev.caps.wave_max = o1.WaveLaneCountMax;
    // (relaxed format casting: a texture also viewed in other formats of its bits per texel, listed when it is made. target_for's
    // R11G11B10F and RGBA8 render targets that take storage: a shader stores 32-bit integers over them. RX_D3D12_NO_CASTING=1: none)
    dev.caps.relaxed_casting = o12.RelaxedFormatCastingSupported != FALSE && !env_on("RX_D3D12_NO_CASTING") &&
                               SUCCEEDED(dev.dev->QueryInterface(IID_PPV_ARGS(dev.dev10.put())));
    // (mesh shaders: a mesh program's task and mesh stages as D3D12's, docs/d3d12.md section 7; shader model 6.5 is theirs)
    dev.caps.mesh_shaders = o7.MeshShaderTier >= D3D12_MESH_SHADER_TIER_1 && dev.caps.shader_model_minor >= 5 &&
                            SUCCEEDED(dev.dev->QueryInterface(IID_PPV_ARGS(dev.dev2.put())));
    logf("d3d12: shaders: fp64 %d, fp16 %d, int64 %d, int64 atomics %d, viewport and layer index from any stage %d, mesh shaders %d",
         dev.caps.fp64, dev.caps.fp16, dev.caps.int64, dev.caps.int64_atomics, dev.caps.vp_rt_index_any, dev.caps.mesh_shaders);
    logf("d3d12: %s (vendor %#x, device %#x), driver %s: shader model %d.%d, binding tier %d, waves of %u to %u lanes, mesh "
         "shader tier %d, enhanced barriers %s, relaxed format casting %s, tearing %s",
         dev.name.c_str(), dev.vendor, dev.device_id, dev.driver.empty() ? "?" : dev.driver.c_str(), sm.HighestShaderModel >> 4,
         sm.HighestShaderModel & 15, (int)o0.ResourceBindingTier, o1.WaveLaneCountMin, o1.WaveLaneCountMax,
         (int)o7.MeshShaderTier, o12.EnhancedBarriersSupported ? "yes" : "no",
         dev.caps.relaxed_casting ? "yes" : (o12.RelaxedFormatCastingSupported ? "off" : "no"), dev.tearing ? "yes" : "no");
    logf("report: gpu %s, Direct3D 12 driver %s", dev.name.c_str(), dev.driver.empty() ? "?" : dev.driver.c_str());
    return true;
}

}  // namespace d3d
