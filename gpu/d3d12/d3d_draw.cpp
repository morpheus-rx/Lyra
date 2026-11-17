// (longshot) The Direct3D 12 back end's draws and dispatches (docs/d3d12.md, section 4). M2: a draw takes the bound program's
// variant (d3d_shader.cpp), a pipeline for it and the fixed-function state (d3d_pipeline.cpp), and copies of what it reads:
//
//  - Root signature, one for graphics and one for compute: Eden's push block as root constants (b0, space 30), Mesa's runtime data
//    (b0, space 31), then per stage four descriptor tables, one per register class, each from register 0 of the class's space
//    (kClassSpace) and unbounded (tier 3).
//  - Descriptors: per draw and stage, the CBVs, SRVs and UAVs its registers take, in a shader-visible ring; the samplers in
//    tables of their own, shared by every draw that has the same ones.
//  - Constant buffers, vertex and index buffers: copies in an upload ring, made at the replay (uniform buffers through the
//    updates the stream has not written to memory yet: d3d_memory.cpp ub_read). The pools opened in place come later.
//  - Textures: views of the render target or the uploaded texture d3d_texture.cpp gives for the handle (texture_srv); images:
//    views of the render target at their address (texture_uav). Storage buffers: raw UAVs of the game's memory pools opened in
//    place (d3d_memory.cpp inplace_buffer), else of snapshots of the guest memory they name, in a ring in the GPU upload heap
//    (storage_view). Texel buffers: null views for now.
//  - A compute pass that does not run here and writes an image larger than what it samples (the movie's upscale network): a
//    linear upscale in its place (upscale_stub, as the Vulkan back end's).
//  - Mesh draws: Eden's compute fallback (mesh_one): the task and mesh stages as compute dispatches that write records, drawn by a
//    vertex stage made for them.
//
// Everything a draw takes from the rings it takes before it records anything: taking may send the open list to the GPU.
#include "shader_recompiler/backend/spirv/emit_spirv.h"   // (the push block's layout)

#include "d3d_shader.h"

#include "d3d_draw.h"
#include "d3d_pipeline.h"

#include "spirv_to_dxil.h"   // (the runtime data's layout)

#include "../vk/shaders/movie_upscale_comp_spv.h"   // (upscale_stub's shaders, the Vulkan back end's)
#include "../vk/shaders/taau_upscale_comp_spv.h"

#include <algorithm>
#include <cstring>
#include <deque>
#include <unordered_map>
#include <unordered_set>

namespace d3d {
namespace {

constexpr uint32_t kRuntimeWords = 12;            // (dxil_spirv_vertex_runtime_data: 36 bytes; the compute one: 28)
constexpr uint64_t kUploadBytes = 256ull << 20;   // the upload ring
constexpr uint32_t kViews = 500000;               // shader-visible CBV / SRV / UAV descriptors
constexpr uint32_t kSamplers = 2048;              // (the most a shader-visible sampler heap holds)
constexpr uint64_t kMaxCopy = 64ull << 20;        // (a vertex or index buffer's copy, at most)
constexpr uint64_t kStorageBytes = 64ull << 20;   // the storage ring: storage buffers' snapshots, in the GPU upload heap
constexpr uint64_t kStorageCap = 1ull << 20;      // (a storage buffer's snapshot, at most)
constexpr uint64_t kNone = ~0ull;
constexpr UINT kTables = 4;                       // per stage: CBV, SRV, UAV, sampler (the root parameters from 2)
// (view heap slot 0: a null raw UAV. Mesa lowers a SPIR-V pointer to ResourceDescriptorHeap[address >> 32] read at its low 32
// bits; Eden's shaders read guest memory through the push block's guest pages pointer, 0 here, and skip those reads while it is.
// Slots 1 and 2: the mesh draws' records and payload buffers, which their stages reach through pointers too)
constexpr uint64_t kRecordsView = 1, kPayloadView = 2;
constexpr uint64_t kReservedViews = 3;

uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {
    const uint8_t* b = (const uint8_t*)p;
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 0x100000001b3ull;
    return h;
}
template <class T>
uint64_t hash_of(const T& v, uint64_t h) {
    return hash_bytes(&v, sizeof v, h);
}

// ---------------------------------------------------------------- rings

/// Space taken in order, and given back once the GPU passed the work that took it. Offsets are virtual (they wrap at size)
struct Ring {
    uint64_t size = 0;
    uint64_t head = 0, tail = 0;
    std::deque<std::pair<uint64_t, uint64_t>> marks;   // (head at a flush, the timeline value that frees what is before it)

    /// n units aligned to align (a block never wraps): its offset in the ring, or kNone
    uint64_t alloc(uint64_t n, uint64_t align) {
        if (!n || n > size) return kNone;
        for (;;) {
            if (dev.lost) return kNone;
            uint64_t at = (head + align - 1) / align * align;
            if (at % size + n > size) at = (at / size + 1) * size;
            if (at + n - tail <= size) {
                head = at + n;
                return at % size;
            }
            const uint64_t done = dev.fence->GetCompletedValue();
            bool freed = false;
            while (!marks.empty() && marks.front().second <= done) {
                tail = marks.front().first;
                marks.pop_front();
                freed = true;
            }
            if (freed) continue;
            if (!marks.empty()) {   // (the oldest work that holds it)
                const int64_t t0 = work_clock();
                gpu_wait(marks.front().second);
                work_add(kWorkRingWait, work_clock() - t0);
                continue;
            }
            // (all of it the open list's: the list goes to the GPU, and then it is waited for)
            cmd_flush();
            if (marks.empty()) return kNone;
        }
    }
    void flushed(uint64_t value) {
        if (marks.empty() || marks.back().first != head) marks.push_back({head, value});
    }
};

Ring upload, views, storage;
Ref<ID3D12Resource> upload_buf;
Ref<ID3D12Resource> storage_buf;   // (GPU upload heap: the CPU writes it, the shaders read it through raw UAVs)
uint8_t* storage_cpu = nullptr;
uint8_t* upload_cpu = nullptr;
D3D12_GPU_VIRTUAL_ADDRESS upload_va = 0;
Ref<ID3D12DescriptorHeap> view_heap, samp_heap;
UINT view_step = 0, samp_step = 0;
D3D12_CPU_DESCRIPTOR_HANDLE view_cpu{}, samp_cpu{};
D3D12_GPU_DESCRIPTOR_HANDLE view_gpu{}, samp_gpu{};
Ref<ID3D12RootSignature> root_graphics, root_compute;
Ref<ID3D12Resource> constants_buf;   // (the unset attributes' (0, 0, 0, 1), as float, unsigned and signed)
D3D12_CPU_DESCRIPTOR_HANDLE null_rtv{};
bool ready = false, given_up = false;
uint64_t flushes = 0;          // (sends of the open list: the heaps and root signatures are set again on the next one)
uint64_t heaps_set_at = ~0ull, graphics_root_at = ~0ull, compute_root_at = ~0ull;

std::atomic<int64_t> st_drawn{0}, st_no_program{0}, st_no_pipeline{0}, st_other{0}, st_sampler_resets{0}, st_stubbed{0};

// Buffers whose state the command lists change: the pools opened in place (storage buffers, indirect arguments) and the indirect
// arguments' copies. A buffer's state decays to COMMON when the command list it was used in has run, and its first use in the
// next promotes it without a barrier; a later use another way in the same list takes a transition, which also orders it after
// the earlier one (a pass's stores before the copy of the arguments it wrote)
struct BufferUse {
    uint64_t list = ~0ull;   // (the flushes count of the list the state is of)
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;
};
std::unordered_map<ID3D12Resource*, BufferUse> buffer_uses;

void buffer_use(ID3D12GraphicsCommandList* l, ID3D12Resource* r, D3D12_RESOURCE_STATES to) {
    BufferUse& u = buffer_uses[r];
    if (u.list != flushes) u.list = flushes, u.state = D3D12_RESOURCE_STATE_COMMON;
    if (u.state == to) return;
    if (u.state != D3D12_RESOURCE_STATE_COMMON) {
        D3D12_RESOURCE_BARRIER b{};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition.pResource = r;
        b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b.Transition.StateBefore = u.state;
        b.Transition.StateAfter = to;
        l->ResourceBarrier(1, &b);
    }
    u.state = to;
}

// (RX_D3D12_LOG_DRAWS=<n>) the draws and dispatches recorded after the n-th present, RX_D3D12_LOG_DRAWS_MAX (400) at most: what
// each binds, and why one is left out; the frame's targets, clears and texture copies between them (d3d_replay.cpp)
std::atomic<int64_t> log_at{-2};   // (-2: not read yet)
int64_t log_frame() {
    int64_t n = log_at.load();
    if (n == -2) {
        const char* e = getenv("RX_D3D12_LOG_DRAWS");
        n = e && *e ? (int64_t)atoll(e) : (int64_t)-1;
        log_at = n;
    }
    return n;
}
int log_max() {
    static const int n = [] {
        const char* e = getenv("RX_D3D12_LOG_DRAWS_MAX");
        return e && *e ? std::max(atoi(e), 1) : 400;
    }();
    return n;
}
thread_local std::string* dlog;       // (while a draw or a dispatch is logged: its textures, as they were bound)
thread_local const char* left_why;    // (why the last one was left out)
int logged_draws;                     // (replay_mu)
bool logging_now() {
    if (log_frame() < 0 || logged_draws >= log_max()) return false;
    int64_t p = 0;
    frame_info(&p, nullptr, nullptr, nullptr);
    return p == log_frame();
}
bool left(std::atomic<int64_t>& counter, const char* why) {
    counter++;
    left_why = why;
    return false;
}

// (a slot of the view ring)
D3D12_CPU_DESCRIPTOR_HANDLE view_at(uint64_t slot) { return {view_cpu.ptr + (SIZE_T)(slot + kReservedViews) * view_step}; }
D3D12_GPU_DESCRIPTOR_HANDLE view_gpu_at(uint64_t slot) { return {view_gpu.ptr + (slot + kReservedViews) * view_step}; }

/// n bytes of the upload ring: where the CPU writes them, and their GPU address (null: none)
uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {
    const uint64_t at = upload.alloc(n, align);
    if (at == kNone) return nullptr;
    *va = upload_va + at;
    return upload_cpu + at;
}

// ---------------------------------------------------------------- setup

ID3D12RootSignature* make_root(bool compute) {
    D3D12_DESCRIPTOR_RANGE1 ranges[2][kTables]{};
    D3D12_ROOT_PARAMETER1 params[2 + 2 * kTables]{};
    UINT n = 0;
    for (UINT space : {kPushSpace, kRuntimeSpace}) {
        D3D12_ROOT_PARAMETER1& p = params[n++];
        p.ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        p.Constants.ShaderRegister = 0;
        p.Constants.RegisterSpace = space;
        p.Constants.Num32BitValues = space == kPushSpace ? kPushWords : kRuntimeWords;
        p.ShaderVisibility = D3D12_SHADER_VISIBILITY_ALL;
    }
    const D3D12_SHADER_VISIBILITY vis[2] = {compute ? D3D12_SHADER_VISIBILITY_ALL : D3D12_SHADER_VISIBILITY_VERTEX,
                                            D3D12_SHADER_VISIBILITY_PIXEL};
    const D3D12_DESCRIPTOR_RANGE_TYPE types[kTables] = {D3D12_DESCRIPTOR_RANGE_TYPE_CBV, D3D12_DESCRIPTOR_RANGE_TYPE_SRV,
                                                       D3D12_DESCRIPTOR_RANGE_TYPE_UAV, D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER};
    for (int st = 0; st < (compute ? 1 : 2); st++)
        for (UINT c = 0; c < kTables; c++) {
            D3D12_DESCRIPTOR_RANGE1& r = ranges[st][c];
            r.RangeType = types[c];
            r.NumDescriptors = UINT_MAX;   // (unbounded: each draw's table is as long as its program needs)
            r.BaseShaderRegister = 0;
            r.RegisterSpace = kClassSpace[c];
            // (written per draw, and only the registers the program reads: none of them static)
            r.Flags = c == 3 ? D3D12_DESCRIPTOR_RANGE_FLAG_DESCRIPTORS_VOLATILE
                             : D3D12_DESCRIPTOR_RANGE_FLAG_DESCRIPTORS_VOLATILE | D3D12_DESCRIPTOR_RANGE_FLAG_DATA_VOLATILE;
            r.OffsetInDescriptorsFromTableStart = 0;
            D3D12_ROOT_PARAMETER1& p = params[n++];
            p.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
            p.DescriptorTable.NumDescriptorRanges = 1;
            p.DescriptorTable.pDescriptorRanges = &r;
            p.ShaderVisibility = vis[st];
        }
    D3D12_VERSIONED_ROOT_SIGNATURE_DESC d{};
    d.Version = D3D_ROOT_SIGNATURE_VERSION_1_1;
    d.Desc_1_1.NumParameters = n;
    d.Desc_1_1.pParameters = params;
    // (heap indexing: Mesa's lowered pointers, kReservedViews)
    d.Desc_1_1.Flags = compute ? D3D12_ROOT_SIGNATURE_FLAG_CBV_SRV_UAV_HEAP_DIRECTLY_INDEXED
                               : D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT |
                                     D3D12_ROOT_SIGNATURE_FLAG_CBV_SRV_UAV_HEAP_DIRECTLY_INDEXED;
    Ref<ID3DBlob> blob, err;
    if (FAILED(D3D12SerializeVersionedRootSignature(&d, blob.put(), err.put()))) {
        logf("d3d12: draws: the %s root signature does not serialize: %s", compute ? "compute" : "graphics",
             err ? (const char*)err->GetBufferPointer() : "?");
        return nullptr;
    }
    ID3D12RootSignature* rs = nullptr;
    if (!device_ok(dev.dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), IID_PPV_ARGS(&rs)),
                   "CreateRootSignature"))
        return nullptr;
    return rs;
}

bool setup() {
    if (ready) return true;
    if (given_up || dev.lost) return false;
    given_up = true;   // (until all of it stands)
    if (dev.caps.binding_tier < 3) {
        logf("d3d12: draws: resource binding tier %d: the unbounded tables need tier 3; nothing is drawn", dev.caps.binding_tier);
        return false;
    }
    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = D3D12_HEAP_TYPE_UPLOAD;
    D3D12_RESOURCE_DESC rd{};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    rd.Width = kUploadBytes;
    rd.Height = 1;
    rd.DepthOrArraySize = 1;
    rd.MipLevels = 1;
    rd.SampleDesc.Count = 1;
    rd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    if (!device_ok(dev.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr,
                                                    IID_PPV_ARGS(upload_buf.put())),
                   "CreateCommittedResource (the upload ring)"))
        return false;
    const D3D12_RANGE none{0, 0};
    if (!device_ok(upload_buf->Map(0, &none, reinterpret_cast<void**>(&upload_cpu)), "Map (the upload ring)")) return false;
    upload_va = upload_buf->GetGPUVirtualAddress();
    upload.size = kUploadBytes;
    {   // (storage buffers: snapshots of the guest memory they name, which the shaders read through raw UAVs. A UAV needs a heap
        // the GPU may write, and the GPU upload heap (resizable BAR) is one the CPU writes too. Without it they read 0)
        D3D12_FEATURE_DATA_D3D12_OPTIONS16 o16{};
        if (SUCCEEDED(dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS16, &o16, sizeof o16)) && o16.GPUUploadHeapSupported) {
            D3D12_HEAP_PROPERTIES gp{};
            gp.Type = D3D12_HEAP_TYPE_GPU_UPLOAD;
            D3D12_RESOURCE_DESC sd = rd;
            sd.Width = kStorageBytes;
            sd.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
            if (SUCCEEDED(dev.dev->CreateCommittedResource(&gp, D3D12_HEAP_FLAG_NONE, &sd, D3D12_RESOURCE_STATE_COMMON, nullptr,
                                                           IID_PPV_ARGS(storage_buf.put()))) &&
                SUCCEEDED(storage_buf->Map(0, &none, reinterpret_cast<void**>(&storage_cpu))))
                storage.size = kStorageBytes;
            else
                storage_buf.reset(), storage_cpu = nullptr;
        }
        if (!storage.size) logf("d3d12: draws: no GPU upload heap here: the shaders' storage buffers read 0");
    }

    rd.Width = 256;
    if (!device_ok(dev.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, D3D12_RESOURCE_STATE_GENERIC_READ, nullptr,
                                                    IID_PPV_ARGS(constants_buf.put())),
                   "CreateCommittedResource (the attributes' constants)"))
        return false;
    {
        uint32_t* c = nullptr;
        if (!device_ok(constants_buf->Map(0, &none, reinterpret_cast<void**>(&c)), "Map (the attributes' constants)")) return false;
        const uint32_t words[12] = {0, 0, 0, 0x3F800000u, 0, 0, 0, 1, 0, 0, 0, 1};   // (float, unsigned, signed (0, 0, 0, 1))
        std::memcpy(c, words, sizeof words);
        constants_buf->Unmap(0, nullptr);
    }

    D3D12_DESCRIPTOR_HEAP_DESC hd{};
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
    hd.NumDescriptors = kViews;
    hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
    if (!device_ok(dev.dev->CreateDescriptorHeap(&hd, IID_PPV_ARGS(view_heap.put())), "CreateDescriptorHeap (views)")) return false;
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER;
    hd.NumDescriptors = kSamplers;
    if (!device_ok(dev.dev->CreateDescriptorHeap(&hd, IID_PPV_ARGS(samp_heap.put())), "CreateDescriptorHeap (samplers)"))
        return false;
    view_step = dev.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    samp_step = dev.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
    view_cpu = cpu_start(view_heap.get());
    view_gpu = gpu_start(view_heap.get());
    samp_cpu = cpu_start(samp_heap.get());
    samp_gpu = gpu_start(samp_heap.get());
    views.size = kViews - kReservedViews;
    {
        D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
        u.Format = DXGI_FORMAT_R32_TYPELESS;
        u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
        u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
        dev.dev->CreateUnorderedAccessView(nullptr, nullptr, &u, view_cpu);   // (slot 0)
    }

    root_graphics.p = make_root(false);
    root_compute.p = make_root(true);
    if (!root_graphics || !root_compute) return false;

    if (!rtv_heap.alloc(&null_rtv)) return false;
    D3D12_RENDER_TARGET_VIEW_DESC nd{};
    nd.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    nd.ViewDimension = D3D12_RTV_DIMENSION_TEXTURE2D;
    dev.dev->CreateRenderTargetView(nullptr, &nd, null_rtv);
    given_up = false;
    ready = true;
    logf("d3d12: draws: a %llu MB upload ring, %u views, %u samplers; storage buffers: %s", (unsigned long long)(kUploadBytes >> 20),
         kViews, kSamplers, storage.size ? "a 64 MB ring in the GPU upload heap" : "none");
    return true;
}

// ---------------------------------------------------------------- samplers

struct SamplerTables {
    std::unordered_map<uint64_t, uint32_t> at;   // (the samplers' contents -> the table's first slot)
    uint32_t next = 0;
    uint64_t resets = 0;
} samplers;

/// A table of n samplers: its first slot, the same table for the same samplers. A full heap is used again from its start
/// once the GPU is idle (resets moves: the tables taken before are gone)
uint32_t sampler_table(const D3D12_SAMPLER_DESC* d, uint32_t n) {
    const uint64_t h = hash_bytes(d, sizeof *d * n, n);
    if (const auto it = samplers.at.find(h); it != samplers.at.end()) return it->second;
    if (samplers.next + n > kSamplers) {
        const int64_t t0 = work_clock();
        gpu_wait(cmd_flush());
        work_add(kWorkRingWait, work_clock() - t0);
        samplers.at.clear();
        samplers.next = 0;
        samplers.resets++;
        st_sampler_resets++;
    }
    const uint32_t first = samplers.next;
    samplers.next += n;
    for (uint32_t k = 0; k < n; k++) dev.dev->CreateSampler(&d[k], {samp_cpu.ptr + (SIZE_T)(first + k) * samp_step});
    samplers.at.emplace(h, first);
    return first;
}

D3D12_SAMPLER_DESC default_sampler() {
    D3D12_SAMPLER_DESC d{};
    d.Filter = D3D12_FILTER_MIN_MAG_MIP_LINEAR;
    d.AddressU = d.AddressV = d.AddressW = D3D12_TEXTURE_ADDRESS_MODE_WRAP;
    d.MaxAnisotropy = 1;
    d.ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER;
    d.MaxLOD = D3D12_FLOAT32_MAX;
    return d;
}

// ---------------------------------------------------------------- views

D3D12_SRV_DIMENSION srv_dimension(Shader::TextureType t, bool ms) {
    switch (t) {
    case Shader::TextureType::Color1D: return D3D12_SRV_DIMENSION_TEXTURE1D;
    case Shader::TextureType::ColorArray1D: return D3D12_SRV_DIMENSION_TEXTURE1DARRAY;
    case Shader::TextureType::ColorArray2D: return ms ? D3D12_SRV_DIMENSION_TEXTURE2DMSARRAY : D3D12_SRV_DIMENSION_TEXTURE2DARRAY;
    case Shader::TextureType::Color3D: return D3D12_SRV_DIMENSION_TEXTURE3D;
    case Shader::TextureType::ColorCube: return D3D12_SRV_DIMENSION_TEXTURECUBE;
    case Shader::TextureType::ColorArrayCube: return D3D12_SRV_DIMENSION_TEXTURECUBEARRAY;
    case Shader::TextureType::Buffer: return D3D12_SRV_DIMENSION_BUFFER;
    default: return ms ? D3D12_SRV_DIMENSION_TEXTURE2DMS : D3D12_SRV_DIMENSION_TEXTURE2D;
    }
}
D3D12_UAV_DIMENSION uav_dimension(Shader::TextureType t) {
    switch (t) {
    case Shader::TextureType::Color1D: return D3D12_UAV_DIMENSION_TEXTURE1D;
    case Shader::TextureType::ColorArray1D: return D3D12_UAV_DIMENSION_TEXTURE1DARRAY;
    case Shader::TextureType::ColorArray2D: case Shader::TextureType::ColorCube: case Shader::TextureType::ColorArrayCube:
        return D3D12_UAV_DIMENSION_TEXTURE2DARRAY;
    case Shader::TextureType::Color3D: return D3D12_UAV_DIMENSION_TEXTURE3D;
    case Shader::TextureType::Buffer: return D3D12_UAV_DIMENSION_BUFFER;
    default: return D3D12_UAV_DIMENSION_TEXTURE2D;
    }
}
void null_srv(D3D12_CPU_DESCRIPTOR_HANDLE at, D3D12_SRV_DIMENSION dim, DXGI_FORMAT f) {
    D3D12_SHADER_RESOURCE_VIEW_DESC d{};
    d.Format = f;
    d.ViewDimension = dim;
    d.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
    switch (dim) {
    case D3D12_SRV_DIMENSION_TEXTURE1D: d.Texture1D.MipLevels = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURE1DARRAY: d.Texture1DArray.MipLevels = 1, d.Texture1DArray.ArraySize = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURE2DARRAY: d.Texture2DArray.MipLevels = 1, d.Texture2DArray.ArraySize = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURE2DMSARRAY: d.Texture2DMSArray.ArraySize = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURE3D: d.Texture3D.MipLevels = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURECUBE: d.TextureCube.MipLevels = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURECUBEARRAY: d.TextureCubeArray.MipLevels = 1, d.TextureCubeArray.NumCubes = 1; break;
    case D3D12_SRV_DIMENSION_TEXTURE2D: d.Texture2D.MipLevels = 1; break;
    case D3D12_SRV_DIMENSION_BUFFER: break;
    default: break;
    }
    dev.dev->CreateShaderResourceView(nullptr, &d, at);
}
void null_uav(D3D12_CPU_DESCRIPTOR_HANDLE at, D3D12_UAV_DIMENSION dim, DXGI_FORMAT f, bool raw) {
    D3D12_UNORDERED_ACCESS_VIEW_DESC d{};
    d.Format = raw ? DXGI_FORMAT_R32_TYPELESS : f;
    d.ViewDimension = dim;
    if (dim == D3D12_UAV_DIMENSION_BUFFER && raw) d.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
    if (dim == D3D12_UAV_DIMENSION_TEXTURE1DARRAY) d.Texture1DArray.ArraySize = 1;
    if (dim == D3D12_UAV_DIMENSION_TEXTURE2DARRAY) d.Texture2DArray.ArraySize = 1;
    if (dim == D3D12_UAV_DIMENSION_TEXTURE3D) d.Texture3D.WSize = 1;
    dev.dev->CreateUnorderedAccessView(nullptr, nullptr, &d, at);
}

/// A texture's view for the handle the draw binds (false: none, a null view goes there): what d3d_texture.cpp holds for its
/// registration, in the shader's dimension. Its upload, if it needs one, goes on the open list before the draw
bool texture_view(const State&, uint32_t h, const Shader::TextureDescriptor& d, D3D12_CPU_DESCRIPTOR_HANDLE at) {
    nvn_tex t;
    nvn_view v;
    bool has_view = false;
    if (!texture_of((int)(h & 0xFFFFF), &t, &v, &has_view)) {
        if (dlog) *dlog += " tex ?;";
        return false;
    }
    const bool ok = texture_srv(&t, has_view ? &v : nullptr, srv_dimension(d.type, d.is_multisample), at);
    if (dlog) {
        char b[128];
        snprintf(b, sizeof b, " tex %#llx %ux%u fmt %#x%s %s;", (unsigned long long)t.gpu, t.d.width, t.d.height, (unsigned)t.d.format,
                 has_view && v.set_format ? " (view fmt)" : "", ok ? "ok" : "NULL");
        *dlog += b;
    }
    return ok;
}

/// The DXGI format of an image format a shader names (Typeless: none, the texture's own)
DXGI_FORMAT image_format(Shader::ImageFormat f) {
    switch (f) {
    case Shader::ImageFormat::R8_UINT: return DXGI_FORMAT_R8_UINT;
    case Shader::ImageFormat::R8_SINT: return DXGI_FORMAT_R8_SINT;
    case Shader::ImageFormat::R16_UINT: return DXGI_FORMAT_R16_UINT;
    case Shader::ImageFormat::R16_SINT: return DXGI_FORMAT_R16_SINT;
    case Shader::ImageFormat::R32_UINT: return DXGI_FORMAT_R32_UINT;
    case Shader::ImageFormat::R32G32_UINT: return DXGI_FORMAT_R32G32_UINT;
    case Shader::ImageFormat::R32G32B32A32_UINT: return DXGI_FORMAT_R32G32B32A32_UINT;
    default: return DXGI_FORMAT_UNKNOWN;
    }
}

/// A storage image's view for the handle the draw or dispatch binds (false: none, a null view goes there)
bool image_view(uint32_t h, const Shader::ImageDescriptor& d, D3D12_CPU_DESCRIPTOR_HANDLE at) {
    nvn_tex t;
    nvn_view v;
    bool has_view = false;
    if (!texture_of((int)(h & 0xFFFFF), &t, &v, &has_view)) return false;
    ImageUse u;
    u.dim = uav_dimension(d.type);
    u.as = image_format(d.format);
    u.integer = d.is_integer;
    u.written = d.is_written, u.read = d.is_read;
    const bool ok = texture_uav(&t, has_view ? &v : nullptr, u, at);
    if (dlog) {
        char b[128];
        snprintf(b, sizeof b, " img %#llx %ux%u fmt %#x %s;", (unsigned long long)t.gpu, t.d.width, t.d.height, (unsigned)t.d.format,
                 ok ? "ok" : "NULL");
        *dlog += b;
    }
    return ok;
}

/// One stage's descriptors: its CBV, SRV and UAV tables (one block of the view ring) and its sampler table
struct Tables {
    uint64_t first = 0;        // (the block's first slot)
    uint32_t n[kClasses]{};    // (each class's registers)
    uint32_t samplers = 0;     // (the sampler table's first slot)
};

/// A constant buffer of the stage, copied into the upload ring: c0 / c2 the driver's banks, c1 the program's own constants, c3..
/// its uniform buffers. false: the ring has no room (va 0: nothing bound there, a null view)
bool constant_buffer(const State& s, const Stage& st, uint32_t index, D3D12_GPU_VIRTUAL_ADDRESS* va, uint32_t* size) {
    *va = 0, *size = 0;
    if (index == 0 || index == 2) {
        uint8_t* p = upload_take(kBankBytes, 256, va);
        if (!p) return false;
        uint8_t bank[kBankBytes];   // (made in cached memory, then copied: the ring is write-combined)
        driver_bank_fill(s, (int)index, st.nvn_stage, bank, kBankBytes);
        std::memcpy(p, bank, kBankBytes);
        *size = kBankBytes;
        return true;
    }
    if (index == 1) {
        if (st.c1.empty()) return true;
        const uint64_t n = std::min<uint64_t>(st.c1.size(), 65536);
        uint8_t* p = upload_take((n + 255) & ~255ull, 256, va);
        if (!p) return false;
        std::memcpy(p, st.c1.data(), n);
        *size = (uint32_t)n;
        return true;
    }
    if (index >= 3 && index < 3 + 16 && st.nvn_stage >= 0 && st.nvn_stage < kNvnStages) {
        const nvn_p_bind_buf& u = s.ubo[st.nvn_stage][index - 3];
        if (!u.addr) return true;
        const uint64_t n = u.size ? std::min<uint64_t>(u.size, 65536) : 65536;
        uint8_t* p = upload_take((n + 255) & ~255ull, 256, va);
        if (!p) return false;
        ub_read(u.addr, p, n);
        *size = (uint32_t)n;
        if (dlog) {
            float f[8]{};
            ub_read(u.addr, f, std::min<uint64_t>(sizeof f, n));
            char b[200];
            snprintf(b, sizeof b, " s%d c%u %#llx+%#llx (%g %g %g %g %g %g %g %g);", st.nvn_stage, index, (unsigned long long)u.addr,
                     (unsigned long long)u.size, f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7]);
            *dlog += b;
        }
        return true;
    }
    return true;
}

/// A storage buffer's raw UAV at `at` (element k of descriptor d): of the guest memory its address and size in the stage's banks
/// name, from its 16-byte aligned base as the translated shader addresses it (HostTranslateInfo::min_ssbo_alignment). In place
/// when its pool is opened so (inplace_buffer): what the shader stores reaches guest memory, later passes and the CPU. Otherwise a
/// snapshot, kStorageCap at most, whose stores stay in it. false: none (a null view goes there)
bool storage_view(const State& s, const Stage& st, const Shader::StorageBufferDescriptor& d, uint32_t k,
                  D3D12_CPU_DESCRIPTOR_HANDLE at) {
    if (!storage.size) return false;
    const uint32_t off = d.cbuf_offset + k * 16;
    const uint64_t addr = stage_cbuf_word(s, st, d.cbuf_index, off) | (uint64_t)stage_cbuf_word(s, st, d.cbuf_index, off + 4) << 32;
    const uint64_t size = stage_cbuf_word(s, st, d.cbuf_index, off + 8);
    if (!addr) return false;
    const uint64_t base = addr & ~15ull;
    uint64_t n = std::max<uint64_t>((size + (addr - base) + 3) & ~3ull, 16);
    {
        const int64_t t0 = work_clock();
        uint64_t offset = 0, avail = 0;
        if (ID3D12Resource* in = inplace_buffer(base, &offset, &avail)) {
            // (a size past its pool's end: to the end; a raw view's elements are at most 2^27)
            const uint64_t words = std::min<uint64_t>(std::min(n, avail) / 4, 1ull << 27);
            D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
            u.Format = DXGI_FORMAT_R32_TYPELESS;
            u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
            u.Buffer.FirstElement = offset / 4;
            u.Buffer.NumElements = (UINT)std::max<uint64_t>(words, 1);
            u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
            dev.dev->CreateUnorderedAccessView(in, nullptr, &u, at);
            if (ID3D12GraphicsCommandList* l = cmd()) buffer_use(l, in, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            work_add(kWorkInplace, work_clock() - t0, (int64_t)words * 4);
            if (dlog) {
                char b[120];
                snprintf(b, sizeof b, " ssbo c%u+%#x %#llx+%#llx in place%s;", d.cbuf_index, off, (unsigned long long)addr,
                         (unsigned long long)size, d.is_written ? " written" : "");
                *dlog += b;
            }
            return true;
        }
    }
    if (n > kStorageCap) {
        static int logged;
        if (logged++ < 8)
            logf("d3d12: a storage buffer of %llu bytes is read as its first %llu", (unsigned long long)n,
                 (unsigned long long)kStorageCap);
        n = kStorageCap;
    }
    if (d.is_written) {
        static int logged;
        if (logged++ < 4) logf("d3d12: a shader writes a storage buffer: its stores stay on the GPU, in the snapshot it was given");
    }
    const uint64_t got = storage.alloc(n, 256);
    if (got == kNone) return false;
    const int64_t t0 = work_clock();
    ub_read(base, storage_cpu + got, n);   // (with the stream's uniform updates over it)
    work_add(kWorkStorage, work_clock() - t0, (int64_t)n);
    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
    u.Format = DXGI_FORMAT_R32_TYPELESS;
    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
    u.Buffer.FirstElement = got / 4;
    u.Buffer.NumElements = (UINT)(n / 4);
    u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
    dev.dev->CreateUnorderedAccessView(storage_buf.get(), nullptr, &u, at);
    if (dlog) {
        char b[120];
        snprintf(b, sizeof b, " ssbo c%u+%#x %#llx+%#llx%s;", d.cbuf_index, off, (unsigned long long)addr, (unsigned long long)size,
                 d.is_written ? " written" : "");
        *dlog += b;
    }
    return true;
}

/// One stage's descriptors written: false when a ring has no room. samplers_reset: the sampler heap went round (the tables
/// taken before it are gone: the caller takes them again)
bool stage_tables(const State& s, const Stage& st, Tables* t) {
    const Shader::Info& info = st.info;
    for (int c = 0; c < kClasses; c++) t->n[c] = st.count[c];
    const uint64_t views_n = (uint64_t)t->n[kCbv] + t->n[kSrv] + t->n[kUav];
    if (views_n) {
        t->first = views.alloc(views_n, 1);
        if (t->first == kNone) return false;
    }
    const uint64_t srv0 = t->first + t->n[kCbv], uav0 = srv0 + t->n[kSrv];
    std::vector<uint8_t> written(views_n, 0);
    const auto mark = [&](uint64_t slot) {
        if (slot - t->first < views_n) written[slot - t->first] = 1;
    };
    // constant buffers
    for (size_t i = 0; i < info.constant_buffer_descriptors.size() && i < st.cbuf_reg.size(); i++) {
        const uint16_t reg = st.cbuf_reg[i];
        if (reg == Stage::kNoReg) continue;
        const auto& d = info.constant_buffer_descriptors[i];
        for (uint32_t k = 0; k < d.count && reg + k < t->n[kCbv]; k++) {
            D3D12_GPU_VIRTUAL_ADDRESS va;
            uint32_t size;
            if (!constant_buffer(s, st, d.index + k, &va, &size)) return false;
            D3D12_CONSTANT_BUFFER_VIEW_DESC c{va, va ? (size + 255) & ~255u : 0};
            dev.dev->CreateConstantBufferView(&c, view_at(t->first + reg + k));
            mark(t->first + reg + k);
        }
    }
    // textures and their samplers (a combined sampler's register is its texture's)
    std::vector<D3D12_SAMPLER_DESC> samps(t->n[kSampler], default_sampler());
    for (size_t i = 0; i < info.texture_descriptors.size() && i < st.tex_reg.size(); i++) {
        const uint16_t reg = st.tex_reg[i];
        if (reg == Stage::kNoReg) continue;
        const auto& d = info.texture_descriptors[i];
        for (uint32_t k = 0; k < d.count && reg + k < t->n[kSrv]; k++) {
            const uint32_t h = d.handle_is_pointer_word ? 0 : handle_of(s, st, d, k);
            const D3D12_CPU_DESCRIPTOR_HANDLE at = view_at(srv0 + reg + k);
            if (!h || !texture_view(s, h, d, at))
                null_srv(at, srv_dimension(d.type, d.is_multisample),
                         d.is_integer ? DXGI_FORMAT_R32_UINT : d.is_depth ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM);
            mark(srv0 + reg + k);
            // (a shadow texture's sampler compares: D3D12 takes the comparison from the sampler, the default's too)
            nvn_samp_par sp;
            if (reg + k >= samps.size()) continue;
            if (h && sampler_of((int)(h >> 20), &sp)) {
                sampler_desc(sp, d.is_depth, 0, &samps[reg + k]);
            } else if (d.is_depth) {
                samps[reg + k].Filter = D3D12_FILTER_COMPARISON_MIN_MAG_MIP_LINEAR;
                samps[reg + k].ComparisonFunc = D3D12_COMPARISON_FUNC_LESS_EQUAL;
            }
        }
    }
    // texel buffers (SRVs) and image buffers (UAVs)
    for (size_t i = 0; i < info.texture_buffer_descriptors.size() && i < st.texbuf_reg.size(); i++) {
        const uint16_t reg = st.texbuf_reg[i];
        if (reg == Stage::kNoReg) continue;
        for (uint32_t k = 0; k < info.texture_buffer_descriptors[i].count && reg + k < t->n[kSrv]; k++) {
            null_srv(view_at(srv0 + reg + k), D3D12_SRV_DIMENSION_BUFFER, DXGI_FORMAT_R32_UINT);
            mark(srv0 + reg + k);
        }
    }
    for (size_t i = 0; i < info.image_buffer_descriptors.size() && i < st.imgbuf_reg.size(); i++) {
        const uint16_t reg = st.imgbuf_reg[i];
        if (reg == Stage::kNoReg) continue;
        for (uint32_t k = 0; k < info.image_buffer_descriptors[i].count && reg + k < t->n[kUav]; k++) {
            null_uav(view_at(uav0 + reg + k), D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_UINT, false);
            mark(uav0 + reg + k);
        }
    }
    // images and storage buffers (UAVs)
    for (size_t i = 0; i < info.image_descriptors.size() && i < st.img_reg.size(); i++) {
        const uint16_t reg = st.img_reg[i];
        if (reg == Stage::kNoReg) continue;
        const auto& d = info.image_descriptors[i];
        for (uint32_t k = 0; k < d.count && reg + k < t->n[kUav]; k++) {
            const uint32_t h = handle_of(s, st, d, k);
            const D3D12_CPU_DESCRIPTOR_HANDLE at = view_at(uav0 + reg + k);
            if (!h || !image_view(h, d, at))
                null_uav(at, uav_dimension(d.type), d.is_integer ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R8G8B8A8_UNORM, false);
            mark(uav0 + reg + k);
        }
    }
    for (size_t i = 0; i < info.storage_buffers_descriptors.size() && i < st.ssbo_reg.size(); i++) {
        const uint16_t reg = st.ssbo_reg[i];
        if (reg == Stage::kNoReg) continue;
        const auto& d = info.storage_buffers_descriptors[i];
        for (uint32_t k = 0; k < std::max(1u, d.count) && reg + k < t->n[kUav]; k++) {
            const D3D12_CPU_DESCRIPTOR_HANDLE at = view_at(uav0 + reg + k);
            if (!storage_view(s, st, d, k, at)) null_uav(at, D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_TYPELESS, true);
            mark(uav0 + reg + k);
        }
    }
    // (a register no descriptor named: null, so the table holds no stale view)
    for (uint64_t j = 0; j < views_n; j++) {
        if (written[j]) continue;
        const uint64_t slot = t->first + j;
        if (slot < srv0) {
            D3D12_CONSTANT_BUFFER_VIEW_DESC c{0, 0};
            dev.dev->CreateConstantBufferView(&c, view_at(slot));
        } else if (slot < uav0) {
            null_srv(view_at(slot), D3D12_SRV_DIMENSION_TEXTURE2D, DXGI_FORMAT_R8G8B8A8_UNORM);
        } else {
            null_uav(view_at(slot), D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_TYPELESS, true);
        }
    }
    if (!samps.empty()) t->samplers = sampler_table(samps.data(), (uint32_t)samps.size());
    return true;
}

/// Every stage's tables
bool program_tables(const State& s, const Program& p, Tables* t) {
    for (size_t k = 0; k < p.stages.size() && k < 2; k++)
        if (!stage_tables(s, p.stages[k], &t[k])) return false;
    return true;
}

/// What a draw or a dispatch takes from the rings, taken again when the open list went to the GPU on the way (a ring or the
/// sampler heap was full): what it took before is freed with that list's work, and may be written over before its own runs
template <class F>
bool take_all(F&& take) {
    for (int attempt = 0; attempt < 2; attempt++) {
        const uint64_t f0 = flushes, r0 = samplers.resets;
        if (!take()) return false;
        if (flushes == f0 && samplers.resets == r0) return true;
    }
    return false;
}

/// One stage's tables at the root parameters of stage k (a graphics root's vertex 0 and fragment 1; the compute root's 0)
void set_stage_tables(ID3D12GraphicsCommandList* l, bool compute, size_t k, const Tables& t) {
    const UINT base = 2 + (UINT)k * kTables;
    const uint64_t slots[3] = {t.first, t.first + t.n[kCbv], t.first + t.n[kCbv] + t.n[kSrv]};
    for (UINT c = 0; c < 3; c++) {
        const D3D12_GPU_DESCRIPTOR_HANDLE h = view_gpu_at(t.n[c] ? slots[c] : 0);
        if (compute) l->SetComputeRootDescriptorTable(base + c, h);
        else l->SetGraphicsRootDescriptorTable(base + c, h);
    }
    const D3D12_GPU_DESCRIPTOR_HANDLE sh{samp_gpu.ptr + (UINT64)(t.n[kSampler] ? t.samplers : 0) * samp_step};
    if (compute) l->SetComputeRootDescriptorTable(base + 3, sh);
    else l->SetGraphicsRootDescriptorTable(base + 3, sh);
}

void set_tables(ID3D12GraphicsCommandList* l, bool compute, const Program& p, const Tables* t) {
    for (size_t k = 0; k < p.stages.size() && k < 2; k++) set_stage_tables(l, compute, k, t[k]);
}

void set_heaps(ID3D12GraphicsCommandList* l) {
    if (heaps_set_at == flushes) return;
    ID3D12DescriptorHeap* heaps[2] = {view_heap.get(), samp_heap.get()};
    l->SetDescriptorHeaps(2, heaps);
    heaps_set_at = flushes;
}

void push_block(const Program& p, uint32_t width, uint32_t height, uint32_t out[kPushWords]) {
    std::memset(out, 0, kPushWords * 4);
    uint8_t* b = reinterpret_cast<uint8_t*>(out);
    const float one = 1.0f;
    std::memcpy(b + Shader::Backend::SPIRV::RESCALING_LAYOUT_DOWN_FACTOR_OFFSET, &one, 4);
    bool render_area = false;
    for (const Stage& st : p.stages) render_area |= st.info.uses_render_area;
    if (render_area) {   // (at the block's own offset, 0, over the rescaling words: gpu/vk/vk_draw.cpp push_constants)
        const float ra[4] = {(float)width, (float)height, 0.0f, 0.0f};
        std::memcpy(b + Shader::Backend::SPIRV::RENDERAREA_LAYOUT_OFFSET, ra, sizeof ra);
    }
}

// ---------------------------------------------------------------- pipelines

std::unordered_map<uint64_t, Ref<ID3D12PipelineState>> pipelines;

uint64_t fixed_key(const Fixed& f, uint64_t h) {
    h = hash_of(f.blend.AlphaToCoverageEnable, h);
    h = hash_of(f.blend.IndependentBlendEnable, h);
    for (const D3D12_RENDER_TARGET_BLEND_DESC& r : f.blend.RenderTarget) {   // (field by field: each has padding)
        const uint32_t w[10] = {(uint32_t)r.BlendEnable,    (uint32_t)r.LogicOpEnable,  (uint32_t)r.SrcBlend,
                                (uint32_t)r.DestBlend,      (uint32_t)r.BlendOp,        (uint32_t)r.SrcBlendAlpha,
                                (uint32_t)r.DestBlendAlpha, (uint32_t)r.BlendOpAlpha,   (uint32_t)r.LogicOp,
                                (uint32_t)r.RenderTargetWriteMask};
        h = hash_of(w, h);
    }
    h = hash_of(f.raster, h);
    const D3D12_DEPTH_STENCIL_DESC& d = f.depth;   // (field by field: it has padding)
    const uint32_t w[6] = {(uint32_t)d.DepthEnable, (uint32_t)d.DepthWriteMask, (uint32_t)d.DepthFunc, (uint32_t)d.StencilEnable,
                           d.StencilReadMask, d.StencilWriteMask};
    h = hash_of(w, h);
    h = hash_of(d.FrontFace, h);
    h = hash_of(d.BackFace, h);
    h = hash_of(f.sample_mask, h);
    h = hash_of(f.topology_type, h);
    return hash_of(f.strip_cut, h);
}

ID3D12PipelineState* graphics_pipeline(const Program& p, const Fixed& fx, const InputLayout& il, const DXGI_FORMAT rtv[8],
                                       UINT nrt, DXGI_FORMAT dsv, int samples) {
    uint64_t key = hash_of(&p, 0x9e3779b97f4a7c15ull);
    key = fixed_key(fx, key);
    for (UINT i = 0; i < il.n; i++) {
        const D3D12_INPUT_ELEMENT_DESC& e = il.e[i];
        const uint32_t w[6] = {e.SemanticIndex, (uint32_t)e.Format, e.InputSlot, e.AlignedByteOffset, (uint32_t)e.InputSlotClass,
                               e.InstanceDataStepRate};
        key = hash_of(w, key);
    }
    key = hash_bytes(rtv, sizeof(DXGI_FORMAT) * 8, key);
    key = hash_of(nrt, key);
    key = hash_of(dsv, key);
    key = hash_of(samples, key);
    if (const auto it = pipelines.find(key); it != pipelines.end()) return it->second.get();
    D3D12_GRAPHICS_PIPELINE_STATE_DESC d{};
    d.pRootSignature = root_graphics.get();
    d.VS = {p.stages[0].dxil.data(), p.stages[0].dxil.size()};
    if (p.stages.size() > 1) d.PS = {p.stages[1].dxil.data(), p.stages[1].dxil.size()};
    d.BlendState = fx.blend;
    d.SampleMask = fx.sample_mask;
    d.RasterizerState = fx.raster;
    d.DepthStencilState = fx.depth;
    d.InputLayout = {il.e, il.n};
    d.IBStripCutValue = fx.strip_cut;
    d.PrimitiveTopologyType = fx.topology_type;
    d.NumRenderTargets = nrt;
    for (UINT i = 0; i < 8; i++) d.RTVFormats[i] = i < nrt ? rtv[i] : DXGI_FORMAT_UNKNOWN;
    d.DSVFormat = dsv;
    d.SampleDesc.Count = (UINT)std::max(samples, 1);
    Ref<ID3D12PipelineState> pso;
    const int64_t t0 = work_clock();
    const HRESULT hr = dev.dev->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(pso.put()));
    const int64_t ns = work_clock() - t0;
    work_add(kWorkPipeline, ns);
    if (ns >= 250'000'000) {
        static int told;
        if (told++ < 30) logf("d3d12: program %016llx's pipeline took %.0f ms to make", (unsigned long long)p.key, (double)ns / 1e6);
    }
    if (FAILED(hr)) {
        static int told;
        if (told++ < 40) {
            logf("d3d12: draws: program %016llx: no pipeline (%#lx): %u inputs, %u targets (first format %d), depth format %d, "
                 "%d samples",
                 (unsigned long long)p.key, (unsigned long)hr, il.n, nrt, nrt ? (int)rtv[0] : 0, (int)dsv, samples);
            debug_messages();
        }
    }
    ID3D12PipelineState* r = pso.get();
    pipelines[key].p = pso.p;
    pso.p = nullptr;
    return r;
}

std::unordered_map<const Stage*, Ref<ID3D12PipelineState>> compute_pipelines;

/// A compute stage's pipeline: a compute program's, or a mesh program's task or mesh stage (key: its program's, for the log)
ID3D12PipelineState* stage_pipeline(const Stage& st, uint64_t key) {
    if (const auto it = compute_pipelines.find(&st); it != compute_pipelines.end()) return it->second.get();
    D3D12_COMPUTE_PIPELINE_STATE_DESC d{};
    d.pRootSignature = root_compute.get();
    d.CS = {st.dxil.data(), st.dxil.size()};
    Ref<ID3D12PipelineState> pso;
    const int64_t t0 = work_clock();
    const HRESULT hr = dev.dev->CreateComputePipelineState(&d, IID_PPV_ARGS(pso.put()));
    work_add(kWorkCompute, work_clock() - t0);
    if (FAILED(hr)) {
        static int told;
        if (told++ < 40) {
            logf("d3d12: dispatches: program %016llx (NVN stage %d): no pipeline (%#lx)", (unsigned long long)key, st.nvn_stage,
                 (unsigned long)hr);
            debug_messages();
        }
    }
    ID3D12PipelineState* r = pso.get();
    compute_pipelines[&st].p = pso.p;
    pso.p = nullptr;
    return r;
}

ID3D12PipelineState* compute_pipeline(const Program& p) { return stage_pipeline(p.stages[0], p.key); }

// ---------------------------------------------------------------- vertices and indices

/// The colour output type a fragment stage writes to a target of format f (Shader::AttributeType)
uint8_t color_type(DXGI_FORMAT f) {
    switch (f) {
    case DXGI_FORMAT_R8_UINT: case DXGI_FORMAT_R8G8_UINT: case DXGI_FORMAT_R8G8B8A8_UINT: case DXGI_FORMAT_R16_UINT:
    case DXGI_FORMAT_R16G16_UINT: case DXGI_FORMAT_R16G16B16A16_UINT: case DXGI_FORMAT_R32_UINT: case DXGI_FORMAT_R32G32_UINT:
    case DXGI_FORMAT_R32G32B32A32_UINT: case DXGI_FORMAT_R10G10B10A2_UINT:
        return (uint8_t)Shader::AttributeType::UnsignedInt;
    case DXGI_FORMAT_R8_SINT: case DXGI_FORMAT_R8G8_SINT: case DXGI_FORMAT_R8G8B8A8_SINT: case DXGI_FORMAT_R16_SINT:
    case DXGI_FORMAT_R16G16_SINT: case DXGI_FORMAT_R16G16B16A16_SINT: case DXGI_FORMAT_R32_SINT: case DXGI_FORMAT_R32G32_SINT:
    case DXGI_FORMAT_R32G32B32A32_SINT:
        return (uint8_t)Shader::AttributeType::SignedInt;
    default:
        return (uint8_t)Shader::AttributeType::Float;
    }
}

/// The draw's indices as the game's buffer has them (u8 and u16 widened), and the largest one (a restart index not counted)
bool read_indices(const State& s, const DrawArgs& a, std::vector<uint32_t>& out, uint32_t* largest) {
    const uint32_t unit = a.itype == 0 ? 1 : a.itype == 1 ? 2 : 4;
    if (!a.ibuf || (uint64_t)a.count * unit > kMaxCopy) return false;
    std::vector<uint8_t> raw((size_t)a.count * unit);
    ub_read(a.ibuf, raw.data(), raw.size());
    out.resize((size_t)a.count);
    const uint32_t restart = s.restart ? s.restart_index : ~0u;
    uint32_t top = 0;
    for (size_t i = 0; i < out.size(); i++) {
        uint32_t v;
        if (unit == 1) v = raw[i];
        else if (unit == 2) v = (uint32_t)raw[2 * i] | (uint32_t)raw[2 * i + 1] << 8;
        else std::memcpy(&v, raw.data() + 4 * i, 4);
        out[i] = v;
        if (v != restart) top = std::max(top, v);
    }
    *largest = top;
    return true;
}

/// The triangles (or lines) a primitive D3D12 has none of is drawn as, as indices into the draw's vertices: quads and polygons
/// and fans as triangle lists, line loops as strips closed
void convert(int prim, const std::vector<uint32_t>& in, std::vector<uint32_t>& out) {
    out.clear();
    const size_t n = in.size();
    switch (prim) {
    case NVN_DRAW_PRIMITIVE_QUADS:   // (as gpu/vk/vk_draw.cpp: 0 1 2, 0 2 3)
        for (size_t q = 0; q + 3 < n; q += 4) {
            const uint32_t v[6] = {in[q], in[q + 1], in[q + 2], in[q], in[q + 2], in[q + 3]};
            out.insert(out.end(), v, v + 6);
        }
        break;
    case NVN_DRAW_PRIMITIVE_TRIANGLE_FAN: case NVN_DRAW_PRIMITIVE_POLYGON:
        for (size_t i = 1; i + 1 < n; i++) {
            const uint32_t v[3] = {in[0], in[i], in[i + 1]};
            out.insert(out.end(), v, v + 3);
        }
        break;
    case NVN_DRAW_PRIMITIVE_LINE_LOOP:
        out = in;
        if (n > 1) out.push_back(in[0]);
        break;
    default:
        out = in;
        break;
    }
}

/// The draw's index buffer in the upload ring (restart: the game's value that cuts a strip, D3D12's 0xFFFF / 0xFFFFFFFF there)
bool upload_indices(const std::vector<uint32_t>& in, bool wide, uint32_t restart, D3D12_INDEX_BUFFER_VIEW* ibv) {
    const uint64_t n = in.size();
    const uint32_t unit = wide ? 4 : 2;
    uint8_t* q = upload_take(n * unit, 256, &ibv->BufferLocation);
    if (!q) return false;
    // (made in cached memory, then copied: the ring is write-combined)
    if (wide && restart == ~0u) {
        std::memcpy(q, in.data(), n * 4);
    } else if (wide) {
        std::vector<uint32_t> v(n);
        for (uint64_t i = 0; i < n; i++) v[i] = in[i] == restart ? 0xFFFFFFFFu : in[i];
        std::memcpy(q, v.data(), n * 4);
    } else {
        std::vector<uint16_t> v(n);
        for (uint64_t i = 0; i < n; i++) v[i] = in[i] == restart ? (uint16_t)0xFFFF : (uint16_t)in[i];
        std::memcpy(q, v.data(), n * 2);
    }
    ibv->SizeInBytes = (UINT)(n * unit);
    ibv->Format = wide ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R16_UINT;
    return true;
}

/// The vertex streams the input layout reads, copied into the upload ring from their start: a stream per vertex up to the last
/// vertex the draw reads, one per instance up to its last instance's element (the bound range and kMaxCopy the most)
bool upload_vertices(const State& s, uint32_t streams, const DrawArgs& a, int64_t last_vertex, D3D12_VERTEX_BUFFER_VIEW vbv[16]) {
    for (int j = 0; j < 16; j++) {
        vbv[j] = {};
        if (!(streams >> j & 1)) continue;
        const NVNbufferRange& b = s.vbuf[j];
        const nvn_vs_st& vs = s.vstream[j];
        uint32_t reach = 16;   // (past an element's start, what its attributes read)
        for (int i = 0; i < s.nvattr && i < 16; i++) {
            nvn_va_st at;
            std::memcpy(&at, &s.vattr[i], sizeof at);
            if ((int)at.stream == j) reach = std::max<uint32_t>(reach, at.offset + 16);
        }
        const uint64_t elems = vs.divisor ? (uint64_t)std::max(a.base_instance, 0) + (uint64_t)(a.instances - 1) / vs.divisor + 1
                                          : (uint64_t)std::max<int64_t>(last_vertex, 0) + 1;
        uint64_t bytes = (elems - 1) * vs.stride + std::max<uint64_t>(reach, vs.stride);
        if (b.size) bytes = std::min<uint64_t>(bytes, b.size);
        bytes = std::min(bytes, kMaxCopy);
        if (!b.address || !bytes) continue;
        uint8_t* q = upload_take(bytes, 256, &vbv[j].BufferLocation);
        if (!q) return false;
        ub_read(b.address, q, bytes);
        vbv[j].SizeInBytes = (UINT)bytes;
        vbv[j].StrideInBytes = vs.stride;
        if (dlog) {
            float f[6]{};
            ub_read(b.address, f, std::min<uint64_t>(sizeof f, bytes));
            char t[200];
            snprintf(t, sizeof t, " vb%d %#llx+%#llx stride %u: %llu bytes (%g %g %g %g %g %g);", j, (unsigned long long)b.address,
                     (unsigned long long)b.size, vs.stride, (unsigned long long)bytes, f[0], f[1], f[2], f[3], f[4], f[5]);
            *dlog += t;
        }
    }
    return true;
}

// ---------------------------------------------------------------- targets

/// A draw's targets: the colour targets' formats and views (a gap: the null view), what the fragment stage writes to each, the
/// area they all cover, their samples, and the depth target
struct DrawTargets {
    DXGI_FORMAT rtv[8]{};
    uint8_t types[8]{};
    D3D12_CPU_DESCRIPTOR_HANDLE rtvh[8]{};
    UINT nrt = 0;
    uint32_t width = 0, height = 0;
    int samples = 1;
    Target* ct[8]{};
    Target* ds = nullptr;
    DXGI_FORMAT dsv = DXGI_FORMAT_UNKNOWN;
};

/// false: no target
bool draw_targets(const Attachment color[8], const Attachment& depth, DrawTargets* out) {
    DrawTargets& g = *out;
    const auto take = [&](const Target* t) {
        g.width = g.width ? std::min(g.width, t->d.width) : t->d.width;
        g.height = g.height ? std::min(g.height, t->d.height) : t->d.height;
        g.samples = std::max(t->d.samples, 1);
    };
    for (UINT i = 0; i < 8; i++) {
        Target* t = color[i].t && !color[i].t->depth ? color[i].t : nullptr;
        for (UINT j = 0; t && j < i; j++)   // (a view at two slots: the later one left unattached, as the Vulkan back end's)
            if (g.ct[j] && g.rtvh[j].ptr == color[i].view.ptr) t = nullptr;
        g.ct[i] = t;
        g.rtv[i] = t ? color[i].format : DXGI_FORMAT_UNKNOWN;
        g.rtvh[i] = t ? color[i].view : null_rtv;
        if (!t) continue;
        g.nrt = i + 1;
        g.types[i] = color_type(color[i].format);
        take(t);
    }
    for (UINT i = 0; i < g.nrt; i++)   // (a gap: the null view, and the pipeline told its format)
        if (!g.ct[i]) g.rtv[i] = DXGI_FORMAT_R8G8B8A8_UNORM;
    g.ds = depth.t && depth.t->depth ? depth.t : nullptr;
    if (g.ds) take(g.ds);
    g.dsv = g.ds ? depth.format : DXGI_FORMAT_UNKNOWN;
    return g.width && g.height;
}

/// The targets in their states and bound, and what D3D12 takes from the command list rather than the pipeline: the viewports and
/// scissors (vp: the viewports, whose first one's size the runtime data takes), the blend factor, the stencil reference
void bind_targets(ID3D12GraphicsCommandList* l, const State& s, const DrawTargets& g, const Attachment& depth, D3D12_VIEWPORT vp[16]) {
    for (UINT i = 0; i < g.nrt; i++)
        if (g.ct[i]) target_state(g.ct[i], D3D12_RESOURCE_STATE_RENDER_TARGET), g.ct[i]->drawn = true;
    if (g.ds) target_state(g.ds, D3D12_RESOURCE_STATE_DEPTH_WRITE), g.ds->drawn = true;
    l->OMSetRenderTargets(g.nrt, g.nrt ? g.rtvh : nullptr, FALSE, g.ds ? &depth.view : nullptr);
    D3D12_RECT sc[16];
    const uint32_t width = g.width, height = g.height;
    const float zn = std::clamp(s.depth_near, 0.0f, 1.0f), zf = std::clamp(s.depth_far, 0.0f, 1.0f);
    D3D12_RECT r{0, 0, (LONG)width, (LONG)height};
    if (s.scissor[2] > 0 && s.scissor[3] > 0) {
        r.left = std::max(0, s.scissor[0]), r.top = std::max(0, s.scissor[1]);
        r.right = std::max<LONG>(r.left, std::min<LONG>((LONG)s.scissor[0] + s.scissor[2], (LONG)width));
        r.bottom = std::max<LONG>(r.top, std::min<LONG>((LONG)s.scissor[1] + s.scissor[3], (LONG)height));
    }
    for (int i = 0; i < 16; i++) {
        float x = s.viewport[i][0], y = s.viewport[i][1], w = s.viewport[i][2], h = s.viewport[i][3];
        if (w == 0.0f && h == 0.0f) x = 0, y = 0, w = (float)width, h = (float)height;
        // (NVN's NDC has +y up as D3D's: the viewport as the game gives it is the Vulkan back end's flipped one)
        if (h < 0) {
            static int told;
            if (told++ < 4) logf("d3d12: draws: a viewport of negative height (%g): drawn upside down", h);
            y += h, h = -h;
        }
        if (w < 0) x += w, w = -w;
        vp[i] = {x, y, std::max(w, 1.0f), std::max(h, 1.0f), zn, zf};
        sc[i] = r;
    }
    l->RSSetViewports(16, vp);
    l->RSSetScissorRects(16, sc);
    l->OMSetBlendFactor(s.blend_color);
    l->OMSetStencilRef(s.stencil_ref[0] & 0xFF);
}

}  // namespace

void rings_flushed(uint64_t value) {
    flushes++;
    if (!ready) return;
    upload.flushed(value);
    views.flushed(value);
    storage.flushed(value);
}

uint8_t* ring_upload(uint64_t n, uint64_t align, ID3D12Resource** buffer, uint64_t* offset) {
    if (!setup()) return nullptr;
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;
    uint8_t* p = upload_take(n, align, &va);
    if (!p) return nullptr;
    *buffer = upload_buf.get();
    *offset = va - upload_va;
    return p;
}

static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {
    if (!s.has_prog || a.count <= 0 || a.instances <= 0) return left(st_other, "no program, or nothing to draw");
    if (!setup()) return left(st_other, "the draws' setup failed");
    DrawTargets tg;
    if (!draw_targets(color, depth, &tg)) return left(st_other, "no target");
    // the program, the topology, the pipeline
    const Program* p = program_for(s, false, tg.types);
    if (!p || p->compute || p->stages.empty()) return left(st_no_program, "its program does not translate");
    if (p->mesh) return left(st_other, "a mesh program's draw that is no mesh draw");
    if (dlog) {
        char b[48];
        snprintf(b, sizeof b, " key %016llx;", (unsigned long long)p->key);
        *dlog += b;
    }
    D3D_PRIMITIVE_TOPOLOGY topology;
    int drawn_as = a.prim;
    if (!topology_of(a.prim, &topology, &drawn_as)) return left(st_other, "its primitive");
    const bool converted = drawn_as != a.prim && a.prim != NVN_DRAW_PRIMITIVE_QUAD_STRIP;
    const bool indexed = a.indexed || converted;
    // (the index buffer D3D12 reads: 16-bit for the game's 8- and 16-bit indices, 32-bit for its 32-bit ones and the made ones)
    const bool wide = converted || a.itype == 2;
    Fixed fx;
    fixed_state(s, drawn_as, indexed ? (wide ? 2 : 1) : -1, tg.rtv, tg.dsv, tg.samples, &fx);
    InputLayout il;
    input_layout(s, p->vertex_inputs, &il);
    if (dlog) {
        for (UINT i = 0; i < il.n; i++) {
            const D3D12_INPUT_ELEMENT_DESC& e = il.e[i];
            nvn_va_st at;
            std::memcpy(&at, &s.vattr[e.SemanticIndex & 15], sizeof at);
            char b[120];
            snprintf(b, sizeof b, " in%u fmt %#x -> DXGI %d slot %u +%u%s;", e.SemanticIndex, (unsigned)at.fmt, (int)e.Format,
                     e.InputSlot, e.AlignedByteOffset, e.InputSlotClass == D3D12_INPUT_CLASSIFICATION_PER_INSTANCE_DATA ? " instanced" : "");
            *dlog += b;
        }
    }
    ID3D12PipelineState* pso = graphics_pipeline(*p, fx, il, tg.rtv, tg.nrt, tg.dsv, tg.samples);
    if (!pso) return left(st_no_pipeline, "no pipeline");

    // what it takes from the rings: indices, vertices, descriptors
    std::vector<uint32_t> indices, made;
    uint32_t largest = 0;
    if (a.indexed && !read_indices(s, a, indices, &largest)) return left(st_other, "its indices");
    if (converted) {
        if (!a.indexed) {   // (the draw's vertices, from its first: BaseVertexLocation puts it back)
            indices.resize((size_t)a.count);
            for (int i = 0; i < a.count; i++) indices[(size_t)i] = (uint32_t)i;
            largest = (uint32_t)a.count - 1;
        }
        convert(a.prim, indices, made);
        if (made.empty()) return left(st_other, "no indices made");
    }
    const std::vector<uint32_t>& draw_indices = converted ? made : indices;
    const int64_t base = a.indexed ? a.base_vertex : a.first;   // (BaseVertexLocation, and the runtime data's first vertex)
    const int64_t last_vertex = indexed ? base + (int64_t)largest : (int64_t)a.first + a.count - 1;
    const uint32_t restart = s.restart && !converted ? s.restart_index : ~0u;
    D3D12_INDEX_BUFFER_VIEW ibv{};
    D3D12_VERTEX_BUFFER_VIEW vbv[16]{};
    Tables tables[2];
    const bool taken = take_all([&] {
        if (indexed && !upload_indices(draw_indices, wide, restart, &ibv)) return false;
        return upload_vertices(s, il.streams, a, last_vertex, vbv) && program_tables(s, *p, tables);
    });
    if (!taken) return left(st_other, "the rings (indices, vertices, views)");

    // the commands
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return left(st_other, "no command list");
    set_heaps(l);
    if (graphics_root_at != flushes) {
        l->SetGraphicsRootSignature(root_graphics.get());
        graphics_root_at = flushes;
    }
    l->SetPipelineState(pso);
    l->IASetPrimitiveTopology(topology);
    D3D12_VIEWPORT vp[16];
    bind_targets(l, s, tg, depth, vp);
    uint32_t push[kPushWords];
    push_block(*p, tg.width, tg.height, push);
    l->SetGraphicsRoot32BitConstants(0, kPushWords, push, 0);
    {
        dxil_spirv_vertex_runtime_data rt{};
        rt.first_vertex = (uint32_t)base;
        rt.base_instance = (uint32_t)a.base_instance;
        rt.is_indexed_draw = a.indexed;
        rt.draw_id = 0;
        rt.viewport_width = vp[0].Width;
        rt.viewport_height = vp[0].Height;
        uint32_t words[kRuntimeWords]{};
        static_assert(sizeof rt <= sizeof words, "the runtime data in its root constants");
        std::memcpy(words, &rt, sizeof rt);
        l->SetGraphicsRoot32BitConstants(1, kRuntimeWords, words, 0);
    }
    set_tables(l, false, *p, tables);
    for (int j = 0; j < 16; j++)
        if (il.streams >> j & 1) l->IASetVertexBuffers((UINT)j, 1, &vbv[j]);
    if (il.constant) {
        const D3D12_VERTEX_BUFFER_VIEW c{constants_buf->GetGPUVirtualAddress(), 48, 0};
        l->IASetVertexBuffers(kConstantSlot, 1, &c);
    }
    if (indexed) {
        l->IASetIndexBuffer(&ibv);
        l->DrawIndexedInstanced((UINT)draw_indices.size(), (UINT)a.instances, 0, (INT)(converted && !a.indexed ? a.first : a.base_vertex),
                                (UINT)a.base_instance);
    } else {
        l->DrawInstanced((UINT)a.count, (UINT)a.instances, (UINT)a.first, (UINT)a.base_instance);
    }
    st_drawn++;
    return true;
}

bool draw(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {
    if (!logging_now()) return draw_one(s, color, depth, a);
    std::string tex;
    dlog = &tex, left_why = nullptr;
    const bool ok = draw_one(s, color, depth, a);
    dlog = nullptr;
    char line[3000];
    // (the outcome first: a log line is cut at about a kilobyte, and a draw's bindings run longer)
    int n = snprintf(line, sizeof line, "d3d12: draw %d: %s; program %llu, prim %d, %d %s x%d;", logged_draws++,
                     ok ? "drawn" : left_why ? left_why : "left out", (unsigned long long)s.prog.serial, a.prim, a.count,
                     a.indexed ? "indices" : "vertices", a.instances);
    for (int i = 0; i < 8 && n < (int)sizeof line - 200; i++)
        if (color[i].t)
            n += snprintf(line + n, sizeof line - n, " c%d %#llx DXGI %d %ux%u;", i, (unsigned long long)color[i].t->gpu,
                          (int)color[i].format, color[i].t->d.width, color[i].t->d.height);
    if (depth.t)
        n += snprintf(line + n, sizeof line - n, " ds %#llx DXGI %d %ux%u;", (unsigned long long)depth.t->gpu, (int)depth.format,
                      depth.t->d.width, depth.t->d.height);
    uint64_t dsw = 0;
    std::memcpy(&dsw, &s.ds, std::min(sizeof dsw, sizeof s.ds));
    n += snprintf(line + n, sizeof line - n,
                  " viewport %g,%g %gx%g; scissor %d,%d %dx%d; blend %#x (%u %u %u %u), mask %#x; cull %u front %u; depth %llx;",
                  s.viewport[0][0], s.viewport[0][1], s.viewport[0][2], s.viewport[0][3], s.scissor[0], s.scissor[1], s.scissor[2],
                  s.scissor[3], (unsigned)s.color.blend_en, (unsigned)s.blend[0].src_rgb, (unsigned)s.blend[0].dst_rgb,
                  (unsigned)s.blend[0].src_a, (unsigned)s.blend[0].dst_a, s.chmask.mask, (unsigned)s.poly.cull,
                  (unsigned)s.poly.front, (unsigned long long)(dsw & 0xFFFFFF));
    if (n < (int)sizeof line - 100)
        snprintf(line + n, sizeof line - n, "%s", tex.c_str());
    logf("%s", line);
    return ok;
}

namespace {
/// (RX_D3D12_LOG_DISPATCH) a compute program's first dispatch: whether it runs, its grid, and what it binds
void log_dispatch(const State& s, const char* what) {
    static const bool on = env_on("RX_D3D12_LOG_DISPATCH");
    static std::unordered_set<uint64_t> seen;
    if (!on || seen.size() >= 200 || !seen.insert(s.prog.serial).second) return;
    char line[2000];
    int n = snprintf(line, sizeof line, "d3d12: dispatch of program %llu (%s): grid %ux%ux%u;", (unsigned long long)s.prog.serial,
                     what, s.grid[0], s.grid[1], s.grid[2]);
    const auto desc = [&](const char* kind, int slot, uint64_t h) {
        nvn_tex t;
        nvn_view v;
        bool hv = false;
        if (!h || !texture_of((int)(h & 0xFFFFF), &t, &v, &hv) || n >= (int)sizeof line - 120) return;
        n += snprintf(line + n, sizeof line - n, " %s%d %#llx %ux%ux%u fmt %#x%s;", kind, slot, (unsigned long long)t.gpu,
                      t.d.width, t.d.height, t.d.depth, (unsigned)t.d.format, hv && v.set_format ? " (view fmt)" : "");
    };
    for (int i = 0; i < 32; i++) desc("img", i, s.img[5][i]);
    for (int i = 0; i < 32; i++) desc("tex", i, s.tex[5][i]);
    for (int i = 0; i < 16 && n < (int)sizeof line - 64; i++)
        if (s.ssbo[5][i].addr) n += snprintf(line + n, sizeof line - n, " ssbo%d %llu bytes;", i, (unsigned long long)s.ssbo[5][i].size);
    logf("%s", line);
}

// ---------------------------------------------------------------- the upscale stand-in

// (gpu/vk/vk_draw.cpp upscale_stub and movie_upscale) OoT's movie upscaler is a network of compute passes over storage buffer
// feature maps whose matrix multiplies do not translate here (DXIL has no cooperative matrices, and the Vulkan back end's
// expansion of them needs waves of 32); its last pass writes the output image the frame is drawn over, black when it is left
// out. A compute pass that does not run here and writes a storage image larger than the largest colour texture it samples (and
// does not also write) is replaced by a linear upscale of that texture into the image (shaders/movie_upscale.comp): the frame at
// its size, without the network's detail. RX_D3D12_NO_UPSCALE_STUB=1: left out
//
// Two of them, by the output's format: an RGBA8 one (the movie's network) takes a linear upscale (shaders/movie_upscale.comp);
// an R11G11B10F one (the gameplay networks, whose input the pass before them stores as RGB9E5: the square root of the scene's
// colour, their perceptual encoding) takes the Vulkan back end's gameplay stand-in (shaders/taau_upscale.comp: FXAA on the
// input, squared back), without its bound by the last frame (its history image is the output)
struct Stub {
    const char* name;
    const uint32_t* spv;
    size_t words;
    uint32_t uavs;   // (its images: the output, and the gameplay one's history)
    Program p;
    Ref<ID3D12PipelineState> pso;
    bool tried = false;
    bool told = false;
};
Stub stub_movie{"the movie upscale stand-in", MOVIE_UPSCALE_COMP_SPV, sizeof MOVIE_UPSCALE_COMP_SPV / 4, 1};
Stub stub_gameplay{"the gameplay upscale stand-in", TAAU_UPSCALE_COMP_SPV, sizeof TAAU_UPSCALE_COMP_SPV / 4, 2};

const Program* stub_program(Stub& stub) {
    if (stub.tried) return stub.pso ? &stub.p : nullptr;
    stub.tried = true;
    std::string why;
    if (!builtin_program(stub.spv, stub.words, stub.p, why)) {
        logf("d3d12: %s does not translate: %s", stub.name, why.c_str());
        return nullptr;
    }
    const Stage& st = stub.p.stages[0];
    if (st.count[kCbv] || st.count[kSrv] != 1 || st.count[kUav] != stub.uavs || st.count[kSampler] != 1) {
        logf("d3d12: %s's registers are not one texture, %u images and one sampler (%u, %u, %u, %u)", stub.name, stub.uavs,
             st.count[kCbv], st.count[kSrv], st.count[kUav], st.count[kSampler]);
        return nullptr;
    }
    D3D12_COMPUTE_PIPELINE_STATE_DESC d{};
    d.pRootSignature = root_compute.get();
    d.CS = {st.dxil.data(), st.dxil.size()};
    if (!device_ok(dev.dev->CreateComputePipelineState(&d, IID_PPV_ARGS(stub.pso.put())), "CreateComputePipelineState (an upscale "
                                                                                          "stand-in)")) {
        debug_messages();
        return nullptr;
    }
    return &stub.p;
}

bool upscale_stub(const State& s) {
    static const bool off = env_on("RX_D3D12_NO_UPSCALE_STUB");
    if (off) return false;
    uint32_t ntex_slots = 0, nimg_slots = 0;   // (the program's own slots: later ones hold other passes' bindings)
    cs_slot_counts(s, &ntex_slots, &nimg_slots);
    ntex_slots = std::min(ntex_slots, 128u), nimg_slots = std::min(nimg_slots, 32u);
    struct Bound {
        nvn_tex t{};
        nvn_view v{};
        bool has_view = false;
        uint64_t area = 0;
    } in, out;
    uint64_t img_gpu[32]{}, tex_gpu[128]{};
    int nimg = 0, ntex = 0;
    std::string seen;   // (what it binds, for the line that says why it was not stood in for)
    const auto decline = [&](const char* why) {
        static std::unordered_set<uint64_t> told;   // (once a program)
        if (told.size() < 64 && told.insert(s.prog.serial).second)
            logf("d3d12: program %llu (does not translate) is not stood in for: %s (%u texture and %u image slots;%s)",
                 (unsigned long long)s.prog.serial, why, ntex_slots, nimg_slots, seen.c_str());
        return false;
    };
    for (uint32_t i = 0; i < ntex_slots; i++) {   // (what the pass samples: an image it also samples is an input, not the output)
        Bound b;
        if (s.tex[5][i] && texture_of((int)(s.tex[5][i] & 0xFFFFF), &b.t, &b.v, &b.has_view)) {
            tex_gpu[ntex++] = b.t.gpu;
            char x[96];
            snprintf(x, sizeof x, " tex %#llx %ux%ux%u fmt %#x;", (unsigned long long)b.t.gpu, b.t.d.width, b.t.d.height, b.t.d.depth,
                     (unsigned)b.t.d.format);
            seen += x;
        }
    }
    for (uint32_t i = 0; i < nimg_slots; i++) {
        Bound b;
        if (!s.img[5][i] || !texture_of((int)(s.img[5][i] & 0xFFFFF), &b.t, &b.v, &b.has_view)) continue;
        img_gpu[nimg++] = b.t.gpu;
        char x[96];
        snprintf(x, sizeof x, " img %#llx %ux%ux%u fmt %#x;", (unsigned long long)b.t.gpu, b.t.d.width, b.t.d.height, b.t.d.depth,
                 (unsigned)b.t.d.format);
        seen += x;
        if (std::find(tex_gpu, tex_gpu + ntex, b.t.gpu) != tex_gpu + ntex) continue;
        b.area = (uint64_t)b.t.d.width * b.t.d.height;
        if (b.t.d.depth <= 1 && b.area > out.area) out = b;
    }
    if (!out.area) return decline("no image it writes and does not sample");
    for (uint32_t i = 0; i < ntex_slots; i++) {
        Bound b;
        if (!s.tex[5][i] || !texture_of((int)(s.tex[5][i] & 0xFFFFF), &b.t, &b.v, &b.has_view)) continue;
        if (b.t.d.depth > 1 || b.t.d.target != out.t.d.target) continue;
        if (std::find(img_gpu, img_gpu + nimg, b.t.gpu) != img_gpu + nimg) continue;   // (the network's own buffers)
        b.area = (uint64_t)b.t.d.width * b.t.d.height;
        if (b.area > in.area) in = b;
    }
    if (!in.area || out.area <= in.area) return decline("no smaller colour texture it samples");
    const bool gameplay = out.t.d.format == NVN_FORMAT_R11G11B10F;
    Stub& stub = gameplay ? stub_gameplay : stub_movie;
    const Program* p = stub_program(stub);
    if (!p) return false;
    Tables t;
    const bool taken = take_all([&] {
        t = Tables{};
        t.n[kSrv] = t.n[kSampler] = 1;
        t.n[kUav] = stub.uavs;
        t.first = views.alloc(1 + stub.uavs, 1);
        if (t.first == kNone) return false;
        if (!texture_srv(&in.t, in.has_view ? &in.v : nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, view_at(t.first))) return false;
        // (the movie's rgba8 image: the output's of the RGBA8 family, sRGB written as UNORM; the gameplay one's r11f_g11f_b10f)
        ImageUse u;
        u.as = gameplay ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        u.written = true;
        for (uint32_t k = 0; k < stub.uavs; k++)   // (the gameplay one's history: the output itself, stored the same)
            if (!texture_uav(&out.t, out.has_view ? &out.v : nullptr, u, view_at(t.first + 1 + k))) return false;
        D3D12_SAMPLER_DESC sd = default_sampler();
        sd.AddressU = sd.AddressV = sd.AddressW = D3D12_TEXTURE_ADDRESS_MODE_CLAMP;
        sd.MaxLOD = 0.25f;
        t.samplers = sampler_table(&sd, 1);
        return true;
    });
    if (!taken) return decline("its views: the texture or the image was refused");
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return false;
    set_heaps(l);
    if (compute_root_at != flushes) {
        l->SetComputeRootSignature(root_compute.get());
        compute_root_at = flushes;
    }
    l->SetPipelineState(stub.pso.get());
    const uint32_t w = std::max(1u, out.t.d.width), h = std::max(1u, out.t.d.height);
    uint32_t push[kPushWords]{w, h, gameplay ? 2u : 0u};   // (pc.size; the gameplay one's pc.valid: FXAA, no history)
    l->SetComputeRoot32BitConstants(0, kPushWords, push, 0);
    const uint32_t gx = (w + 7) / 8, gy = (h + 7) / 8;
    {
        dxil_spirv_compute_runtime_data rt{};
        rt.group_count_x = gx, rt.group_count_y = gy, rt.group_count_z = 1;
        uint32_t words[kRuntimeWords]{};
        std::memcpy(words, &rt, sizeof rt);
        l->SetComputeRoot32BitConstants(1, kRuntimeWords, words, 0);
    }
    set_tables(l, true, *p, &t);
    l->Dispatch(gx, gy, 1);
    D3D12_RESOURCE_BARRIER b{};   // (its stores before what reads the image next)
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    l->ResourceBarrier(1, &b);
    if (!stub.told) {
        stub.told = true;
        logf("d3d12: a compute pass that does not run here (program %llu, an upscale network) is %s: %ux%u to %ux%u",
             (unsigned long long)s.prog.serial, stub.name, in.t.d.width, in.t.d.height, w, h);
    }
    return true;
}
}  // namespace

namespace {
// (NOP_DISPATCH_INDIRECT) The group counts go to the GPU's dispatch and to the runtime data's counts (spirv_to_dxil's
// NumWorkgroups), so each indirect dispatch copies the game's three words twice into a slot of a buffer of its own, which the
// command signature reads: the root constants first, then the dispatch. The mesh draws' dispatches and draws take slots of it
// too (draw_signature: a draw's four words)
constexpr uint32_t kIndirectSlots = 256, kIndirectStride = 24;
Ref<ID3D12Resource> indirect_args;
Ref<ID3D12CommandSignature> dispatch_signature, draw_signature;
uint32_t indirect_next = 0;

/// The next slot's offset (a slot is used again 256 slots on: its copy's transition orders it after the last read of it)
uint64_t indirect_slot() { return (uint64_t)(indirect_next++ % kIndirectSlots) * kIndirectStride; }

bool indirect_ready() {
    static bool tried;
    if (tried) return dispatch_signature.get() != nullptr && draw_signature.get() != nullptr;
    tried = true;
    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_RESOURCE_DESC rd{};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    rd.Width = (UINT64)kIndirectSlots * kIndirectStride;
    rd.Height = 1, rd.DepthOrArraySize = 1, rd.MipLevels = 1;
    rd.SampleDesc.Count = 1;
    rd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    if (!device_ok(dev.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, D3D12_RESOURCE_STATE_COMMON, nullptr,
                                                    IID_PPV_ARGS(indirect_args.put())),
                   "CreateCommittedResource (the indirect arguments)"))
        return false;
    D3D12_INDIRECT_ARGUMENT_DESC a[2]{};
    a[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT;
    a[0].Constant.RootParameterIndex = 1;   // (the runtime data: group_count_x, _y, _z first)
    a[0].Constant.DestOffsetIn32BitValues = 0;
    a[0].Constant.Num32BitValuesToSet = 3;
    a[1].Type = D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH;
    D3D12_COMMAND_SIGNATURE_DESC d{};
    d.ByteStride = kIndirectStride;
    d.NumArgumentDescs = 2;
    d.pArgumentDescs = a;
    if (!device_ok(dev.dev->CreateCommandSignature(&d, root_compute.get(), IID_PPV_ARGS(dispatch_signature.put())),
                   "CreateCommandSignature (indirect dispatches)")) {
        debug_messages();
        return false;
    }
    D3D12_INDIRECT_ARGUMENT_DESC da{};
    da.Type = D3D12_INDIRECT_ARGUMENT_TYPE_DRAW;
    D3D12_COMMAND_SIGNATURE_DESC dd{};
    dd.ByteStride = 16;
    dd.NumArgumentDescs = 1;
    dd.pArgumentDescs = &da;
    if (!device_ok(dev.dev->CreateCommandSignature(&dd, nullptr, IID_PPV_ARGS(draw_signature.put())),
                   "CreateCommandSignature (the mesh draws' draws)")) {
        debug_messages();
        return false;
    }
    return true;
}

/// A slot of the ring with three words at src + off copied twice (a dispatch's group counts: the runtime data's, then the
/// dispatch's), ready to be read. src, a buffer the shaders reach through raw views (a pool opened in place, the mesh draws'
/// records), is left in UNORDERED_ACCESS for them: the work that reads the arguments may take views of it
uint64_t dispatch_args_from(ID3D12GraphicsCommandList* l, ID3D12Resource* src, uint64_t off) {
    const uint64_t slot = indirect_slot();
    buffer_use(l, src, D3D12_RESOURCE_STATE_COPY_SOURCE);
    buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_COPY_DEST);
    l->CopyBufferRegion(indirect_args.get(), slot, src, off, 12);
    l->CopyBufferRegion(indirect_args.get(), slot + 12, src, off, 12);
    buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT);
    buffer_use(l, src, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    return slot;
}
}  // namespace

static bool dispatch_one(const State& s, uint64_t indirect = 0) {
    if (!setup()) return left(st_other, "the draws' setup failed");
    const uint8_t no_types[8]{};
    const Program* p = program_for(s, true, no_types);
    const bool translated = p && p->compute && !p->stages.empty();
    ID3D12PipelineState* pso = translated ? compute_pipeline(*p) : nullptr;
    if (!pso) {
        log_dispatch(s, translated ? "no pipeline" : "not translated");
        if (upscale_stub(s)) return st_drawn++, st_stubbed++, left_why = "the upscale stand-in", true;
        return left(translated ? st_no_pipeline : st_no_program, translated ? "no pipeline" : "its program does not translate");
    }
    log_dispatch(s, "runs");
    const uint32_t x = std::min(s.grid[0], 65535u), y = std::min(s.grid[1], 65535u), z = std::min(s.grid[2], 65535u);
    if (!indirect && (!x || !y || !z)) return left(st_other, "an empty grid");
    uint64_t arg_off = 0, arg_avail = 0;
    ID3D12Resource* args = indirect ? inplace_buffer(indirect, &arg_off, &arg_avail) : nullptr;
    if (indirect && (!args || arg_avail < 12)) return left(st_other, "its arguments are not in a pool opened in place");
    if (indirect && !indirect_ready()) return left(st_other, "no indirect dispatches here");
    Tables tables[1];
    if (!take_all([&] { return program_tables(s, *p, tables); })) return left(st_other, "the rings (views)");
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return left(st_other, "no command list");
    set_heaps(l);
    if (compute_root_at != flushes) {
        l->SetComputeRootSignature(root_compute.get());
        compute_root_at = flushes;
    }
    l->SetPipelineState(pso);
    uint32_t push[kPushWords];
    push_block(*p, 0, 0, push);
    l->SetComputeRoot32BitConstants(0, kPushWords, push, 0);
    {
        dxil_spirv_compute_runtime_data rt{};
        if (!indirect) rt.group_count_x = x, rt.group_count_y = y, rt.group_count_z = z;   // (indirect: the signature's)
        uint32_t words[kRuntimeWords]{};
        static_assert(sizeof rt <= sizeof words, "the runtime data in its root constants");
        std::memcpy(words, &rt, sizeof rt);
        l->SetComputeRoot32BitConstants(1, kRuntimeWords, words, 0);
    }
    set_tables(l, true, *p, tables);
    if (indirect) {
        const uint64_t slot = dispatch_args_from(l, args, arg_off);
        l->ExecuteIndirect(dispatch_signature.get(), 1, indirect_args.get(), slot, nullptr, 0);
    } else {
        l->Dispatch(x, y, z);
    }
    st_drawn++;
    return true;
}

bool dispatch(const State& s) {
    if (!logging_now()) return dispatch_one(s);
    std::string tex;
    dlog = &tex, left_why = nullptr;
    const bool ok = dispatch_one(s);
    dlog = nullptr;
    logf("d3d12: dispatch %d: %s; program %llu, grid %ux%ux%u;%s", logged_draws++,
         ok ? (left_why ? left_why : "runs") : left_why ? left_why : "left out", (unsigned long long)s.prog.serial, s.grid[0],
         s.grid[1], s.grid[2], tex.c_str());
    return ok;
}

bool dispatch_indirect(const State& s, uint64_t addr) {
    if (!logging_now()) return dispatch_one(s, addr);
    std::string tex;
    dlog = &tex, left_why = nullptr;
    const bool ok = dispatch_one(s, addr);
    dlog = nullptr;
    logf("d3d12: dispatch %d (indirect): %s; program %llu;%s", logged_draws++,
         ok ? (left_why ? left_why : "runs") : left_why ? left_why : "left out", (unsigned long long)s.prog.serial, tex.c_str());
    return ok;
}

// ---------------------------------------------------------------- mesh draws (Eden's compute fallback)

namespace {
// (gpu/vk/vk_draw.cpp fallback_record; docs/d3d12.md section 7) A mesh draw's task and mesh stages run as compute dispatches that
// write records, a primitive corner each, into one records buffer every mesh draw takes in turn; the program's made vertex stage
// draws them with an indirect draw, a vertex a record. The records' header (MESH_FALLBACK_HEADER_WORDS) is the draw's arguments
// (its vertex count: the records taken), the records' allocator, and the mesh stage's dispatch (the mesh workgroups the task stage
// started); each draw sets it from a template. The payload buffer: a map from the mesh dispatch to the slots the task threads
// started, then each task workgroup's payload. The stages reach both through pointers in the push block (Mesa's: a heap index
// above a byte offset), the views at kRecordsView and kPayloadView. D3D12 reads no buffer as indirect arguments while a view of it
// is in use, so the header's arguments are copied into the indirect ring first
struct Fallback {
    Ref<ID3D12Resource> records, payload, consts;
    uint64_t payload_bytes = 0;
    bool tried = false;
} fb;
constexpr uint64_t kOnesAt = 32;   // (in consts: two 1s after the header's template, for an indirect draw's {count, 1, 1})

/// A buffer of `bytes` in a heap of `type` (default: one views may write; upload: one the CPU writes)
bool make_buffer(Ref<ID3D12Resource>& out, uint64_t bytes, D3D12_HEAP_TYPE type, const char* what) {
    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = type;
    D3D12_RESOURCE_DESC rd{};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    rd.Width = bytes;
    rd.Height = 1, rd.DepthOrArraySize = 1, rd.MipLevels = 1;
    rd.SampleDesc.Count = 1;
    rd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    if (type == D3D12_HEAP_TYPE_DEFAULT) rd.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    const D3D12_RESOURCE_STATES state = type == D3D12_HEAP_TYPE_UPLOAD ? D3D12_RESOURCE_STATE_GENERIC_READ : D3D12_RESOURCE_STATE_COMMON;
    if (device_ok(dev.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, state, nullptr, IID_PPV_ARGS(out.put())), what))
        return true;
    out.reset();
    return false;
}

/// A raw view of a whole buffer at heap slot `slot` (one of kReservedViews, not the ring's)
void whole_view(ID3D12Resource* r, uint64_t bytes, uint64_t slot) {
    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
    u.Format = DXGI_FORMAT_R32_TYPELESS;
    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
    u.Buffer.NumElements = (UINT)(bytes / 4);
    u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
    dev.dev->CreateUnorderedAccessView(r, nullptr, &u, {view_cpu.ptr + (SIZE_T)slot * view_step});
}

/// The records buffer, and a payload buffer of `payload` bytes at least: made again larger when it is not, once the GPU is idle
/// (the draws in flight read the old one through the same view)
bool fallback_ready(uint64_t payload) {
    using namespace Shader::Backend::SPIRV;
    static_assert(MESH_FALLBACK_DRAW_WORD == 0 && MESH_FALLBACK_ALLOC_WORD == 4 && MESH_FALLBACK_DISPATCH_WORD == 5 &&
                      MESH_FALLBACK_HEADER_WORDS == 8 && kOnesAt == MESH_FALLBACK_HEADER_WORDS * 4,
                  "the records' header as the template has it");
    if (!fb.tried) {
        fb.tried = true;
        const uint64_t bytes = (uint64_t)(MESH_FALLBACK_HEADER_WORDS + MESH_FALLBACK_RECORD_WORDS) * 4;
        if (!make_buffer(fb.records, bytes, D3D12_HEAP_TYPE_DEFAULT, "CreateCommittedResource (the mesh draws' records)") ||
            !make_buffer(fb.consts, 256, D3D12_HEAP_TYPE_UPLOAD, "CreateCommittedResource (the mesh draws' header)"))
            return fb.records.reset(), fb.consts.reset(), false;
        uint32_t* w = nullptr;
        const D3D12_RANGE none{0, 0};
        if (!device_ok(fb.consts->Map(0, &none, reinterpret_cast<void**>(&w)), "Map (the mesh draws' header)"))
            return fb.records.reset(), fb.consts.reset(), false;
        // (the draw's command: no vertices, one instance; the allocator at 0; the mesh dispatch: no workgroups, its y and z 1)
        const uint32_t words[10] = {0, 1, 0, 0, 0, 0, 1, 1, 1, 1};
        std::memcpy(w, words, sizeof words);
        fb.consts->Unmap(0, nullptr);
        whole_view(fb.records.get(), bytes, kRecordsView);
        logf("d3d12: mesh draws: Eden's compute fallback, a %llu MB records buffer", (unsigned long long)(bytes >> 20));
    }
    if (!fb.records) return false;
    if (fb.payload_bytes >= payload) return true;
    const uint64_t bytes = std::max<uint64_t>((payload + (1ull << 20) - 1) & ~((1ull << 20) - 1), 16ull << 20);
    if (fb.payload) {
        const int64_t t0 = work_clock();
        gpu_wait(cmd_flush());
        work_add(kWorkRingWait, work_clock() - t0);
    }
    fb.payload_bytes = 0;
    if (!make_buffer(fb.payload, bytes, D3D12_HEAP_TYPE_DEFAULT, "CreateCommittedResource (the mesh draws' payloads)")) return false;
    fb.payload_bytes = bytes;
    whole_view(fb.payload.get(), bytes, kPayloadView);
    logf("d3d12: mesh draws: a %llu MB payload buffer", (unsigned long long)(bytes >> 20));
    return true;
}

void uav_barrier(ID3D12GraphicsCommandList* l) {
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    l->ResourceBarrier(1, &b);
}

/// A compute stage's group counts in the runtime data (spirv_to_dxil's NumWorkgroups): a direct dispatch's (an indirect one sets
/// them from its arguments)
void compute_runtime(ID3D12GraphicsCommandList* l, uint32_t x, uint32_t y, uint32_t z) {
    dxil_spirv_compute_runtime_data rt{};
    rt.group_count_x = x, rt.group_count_y = y, rt.group_count_z = z;
    uint32_t words[kRuntimeWords]{};
    static_assert(sizeof rt <= sizeof words, "the runtime data in its root constants");
    std::memcpy(words, &rt, sizeof rt);
    l->SetComputeRoot32BitConstants(1, kRuntimeWords, words, 0);
}
}  // namespace

static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {
    using namespace Shader::Backend::SPIRV;
    static const bool off = env_on("RX_D3D12_NO_MESH");
    if (off) return left(st_other, "RX_D3D12_NO_MESH");
    if (!s.has_prog) return left(st_other, "no program");
    if (m.count_addr) return left(st_other, "a mesh draw with a count (left out, as the Vulkan back end's fallback leaves it)");
    const bool indirect = m.kind != 0;
    if (indirect && !m.indirect) return left(st_other, "an indirect mesh draw with no arguments");
    if (!setup()) return left(st_other, "the draws' setup failed");
    DrawTargets tg;
    if (!draw_targets(color, depth, &tg)) return left(st_other, "no target");
    const Program* p = program_for(s, false, tg.types);
    if (!p || p->stages.empty()) return left(st_no_program, "its program does not translate");
    if (!p->mesh || p->mesh_cs.size() != (p->mesh_task ? 2u : 1u)) return left(st_other, "a mesh draw of a program with no mesh stage");
    if (dlog) {
        char b[64];
        snprintf(b, sizeof b, " key %016llx;", (unsigned long long)p->key);
        *dlog += b;
    }
    // its workgroups: a direct draw's count; an indirect one's {count, first} where the GPU wrote them, in a pool opened in place
    const uint32_t capacity = MESH_FALLBACK_CAPACITY;
    const uint32_t groups = indirect ? 0u : (uint32_t)std::clamp(m.y, 0, (int)capacity);
    if (!indirect && !groups) return true;   // (nothing to draw)
    uint64_t arg_off = 0, arg_avail = 0;
    ID3D12Resource* args = indirect ? inplace_buffer(m.indirect, &arg_off, &arg_avail) : nullptr;
    if (indirect && (!args || arg_avail < 8 || (arg_off & 3))) return left(st_other, "its arguments are not in a pool opened in place");
    if (!indirect_ready()) return left(st_other, "no indirect draws here");
    // the pipelines: the task and mesh stages', and the draw's
    D3D_PRIMITIVE_TOPOLOGY topology;
    int drawn_as = p->mesh_prim;
    if (!topology_of(p->mesh_prim, &topology, &drawn_as)) return left(st_other, "its primitive");
    Fixed fx;
    fixed_state(s, drawn_as, -1, tg.rtv, tg.dsv, tg.samples, &fx);
    const InputLayout no_inputs{};
    ID3D12PipelineState* pso = graphics_pipeline(*p, fx, no_inputs, tg.rtv, tg.nrt, tg.dsv, tg.samples);
    if (!pso) return left(st_no_pipeline, "no pipeline");
    ID3D12PipelineState* cs[2]{};
    for (size_t k = 0; k < p->mesh_cs.size(); k++)
        if (!(cs[k] = stage_pipeline(p->mesh_cs[k], p->key))) return left(st_no_pipeline, "no pipeline for its task or mesh stage");
    const uint64_t threads = p->mesh_task_threads;
    const uint64_t payload = p->mesh_task ? (uint64_t)capacity * 4 + (capacity + threads - 1) / threads * p->mesh_payload_words * 4 : 4;
    if (!fallback_ready(payload)) return left(st_other, "no records or payload buffer");
    // what it takes from the rings: each stage's tables, and the task stage's view of an indirect draw's arguments (it reads the
    // first workgroup there)
    Tables ct[2], gt[2];
    uint64_t input = kNone;
    const bool taken = take_all([&] {
        for (size_t k = 0; k < p->mesh_cs.size(); k++)
            if (!stage_tables(s, p->mesh_cs[k], &ct[k])) return false;
        if (!program_tables(s, *p, gt)) return false;
        input = kNone;
        if (indirect && p->mesh_task) {
            input = views.alloc(1, 1);
            if (input == kNone) return false;
            D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
            u.Format = DXGI_FORMAT_R32_TYPELESS;
            u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
            u.Buffer.FirstElement = arg_off / 4;
            u.Buffer.NumElements = 2;
            u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
            dev.dev->CreateUnorderedAccessView(args, nullptr, &u, view_at(input));
        }
        return true;
    });
    if (!taken) return left(st_other, "the rings (views)");
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return left(st_other, "no command list");
    set_heaps(l);
    // the push block, and the fallback's pointers in it: the draw's first workgroup for the task stage (an indirect draw's: the task
    // stage reads it from its arguments), the payload, the records, an indirect draw's arguments
    uint32_t push[kPushWords];
    push_block(*p, tg.width, tg.height, push);
    {
        static_assert(MESH_FALLBACK_PUSH_END <= kPushWords * 4, "the fallback's pointers in the push block");
        uint8_t* b = reinterpret_cast<uint8_t*>(push);
        const uint32_t first = indirect ? 0u : (uint32_t)std::max(m.x, 0);
        const uint64_t pay = kPayloadView << 32, rec = kRecordsView << 32;
        const uint64_t in = input != kNone ? (input + kReservedViews) << 32 : 0;
        std::memcpy(b + MESH_FIRST_PUSH_OFFSET, &first, 4);
        std::memcpy(b + MESH_FALLBACK_PAYLOAD_PUSH_OFFSET, &pay, 8);
        std::memcpy(b + MESH_FALLBACK_RECORDS_PUSH_OFFSET, &rec, 8);
        std::memcpy(b + MESH_FALLBACK_INDIRECT_INPUT_PUSH_OFFSET, &in, 8);
    }
    ID3D12Resource* const records = fb.records.get();
    ID3D12Resource* const payloads = fb.payload.get();
    // 1. the header from its template (the transition orders it after the last mesh draw's reads)
    buffer_use(l, records, D3D12_RESOURCE_STATE_COPY_DEST);
    l->CopyBufferRegion(records, 0, fb.consts.get(), 0, MESH_FALLBACK_HEADER_WORDS * 4);
    buffer_use(l, records, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    buffer_use(l, payloads, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    if (compute_root_at != flushes) {
        l->SetComputeRootSignature(root_compute.get());
        compute_root_at = flushes;
    }
    l->SetComputeRoot32BitConstants(0, kPushWords, push, 0);
    // an indirect draw's {count, first} as a dispatch's {count, 1, 1}
    const auto count_args = [&] {
        const uint64_t slot = indirect_slot();
        buffer_use(l, args, D3D12_RESOURCE_STATE_COPY_SOURCE);
        buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_COPY_DEST);
        for (const uint64_t at : {slot, slot + 12}) {
            l->CopyBufferRegion(indirect_args.get(), at, args, arg_off, 4);
            l->CopyBufferRegion(indirect_args.get(), at + 4, fb.consts.get(), kOnesAt, 8);
        }
        buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT);
        buffer_use(l, args, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        return slot;
    };
    // 2. the task stage: its workgroups the draw's count; each thread that keeps a meshlet takes an index of the mesh dispatch in
    // the header and writes its slot there in the payload buffer's map
    if (p->mesh_task) {
        l->SetPipelineState(cs[0]);
        set_stage_tables(l, true, 0, ct[0]);
        if (indirect) {
            const uint64_t slot = count_args();
            compute_runtime(l, 0, 0, 0);   // (the counts: the signature's)
            l->ExecuteIndirect(dispatch_signature.get(), 1, indirect_args.get(), slot, nullptr, 0);
        } else {
            const uint32_t n = std::min<uint32_t>(groups, std::max<uint32_t>(1, capacity / p->mesh_task_threads));
            compute_runtime(l, n, 1, 1);
            l->Dispatch(n, 1, 1);
        }
        uav_barrier(l);   // (its payloads and map before the mesh stage reads them)
    }
    // 3. the mesh stage: the workgroups the task stage started (their count in the header), or the draw's
    const size_t mk = p->mesh_task ? 1 : 0;
    l->SetPipelineState(cs[mk]);
    set_stage_tables(l, true, 0, ct[mk]);
    if (p->mesh_task) {
        const uint64_t slot = dispatch_args_from(l, records, MESH_FALLBACK_DISPATCH_WORD * 4);
        compute_runtime(l, 0, 0, 0);
        l->ExecuteIndirect(dispatch_signature.get(), 1, indirect_args.get(), slot, nullptr, 0);
    } else if (indirect) {
        const uint64_t slot = count_args();
        compute_runtime(l, 0, 0, 0);
        l->ExecuteIndirect(dispatch_signature.get(), 1, indirect_args.get(), slot, nullptr, 0);
    } else {
        compute_runtime(l, groups, 1, 1);
        l->Dispatch(groups, 1, 1);
    }
    // 4. the draw: the records taken, a vertex each (its arguments copied out of the header once the mesh stage is done with them)
    const uint64_t draw_slot = indirect_slot();
    buffer_use(l, records, D3D12_RESOURCE_STATE_COPY_SOURCE);
    buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_COPY_DEST);
    l->CopyBufferRegion(indirect_args.get(), draw_slot, records, MESH_FALLBACK_DRAW_WORD * 4, 16);
    buffer_use(l, indirect_args.get(), D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT);
    buffer_use(l, records, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    if (graphics_root_at != flushes) {
        l->SetGraphicsRootSignature(root_graphics.get());
        graphics_root_at = flushes;
    }
    l->SetPipelineState(pso);
    l->IASetPrimitiveTopology(topology);
    D3D12_VIEWPORT vp[16];
    bind_targets(l, s, tg, depth, vp);
    l->SetGraphicsRoot32BitConstants(0, kPushWords, push, 0);
    {
        dxil_spirv_vertex_runtime_data rt{};   // (the records from vertex 0, one instance)
        rt.viewport_width = vp[0].Width;
        rt.viewport_height = vp[0].Height;
        uint32_t words[kRuntimeWords]{};
        std::memcpy(words, &rt, sizeof rt);
        l->SetGraphicsRoot32BitConstants(1, kRuntimeWords, words, 0);
    }
    set_tables(l, false, *p, gt);
    l->ExecuteIndirect(draw_signature.get(), 1, indirect_args.get(), draw_slot, nullptr, 0);
    st_drawn++;
    return true;
}

bool draw_mesh(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {
    if (!logging_now()) return mesh_one(s, color, depth, m);
    std::string tex;
    dlog = &tex, left_why = nullptr;
    const bool ok = mesh_one(s, color, depth, m);
    dlog = nullptr;
    uint32_t g[2]{};   // (an indirect draw's {count, first} as guest memory holds them now: a GPU pass may write them still)
    if (m.kind != 0 && m.indirect) ub_read(m.indirect, g, sizeof g);
    logf("d3d12: draw %d (mesh): %s; program %llu, kind %d: %s %d from %d;%s", logged_draws++,
         ok ? "drawn" : left_why ? left_why : "left out", (unsigned long long)s.prog.serial, m.kind,
         m.kind != 0 ? "indirect, now" : "direct", m.kind != 0 ? (int)g[0] : m.y, m.kind != 0 ? (int)g[1] : m.x, tex.c_str());
    return ok;
}

bool draw_log_on() { return logging_now(); }

void draw_log_present(int64_t number, int64_t frame_draws) {
    static const int64_t busy = getenv("RX_D3D12_LOG_DRAWS_BUSY") ? atoll(getenv("RX_D3D12_LOG_DRAWS_BUSY")) : 0;
    static bool armed;
    if (busy <= 0 || armed || frame_draws < busy || log_frame() >= 0) return;
    armed = true;
    log_at = number + 5;
    logf("d3d12: present %lld had %lld draws: the draw log takes the frame after present %lld", (long long)number,
         (long long)frame_draws, (long long)(number + 5));
}

void barrier() {
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return;
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    b.UAV.pResource = nullptr;
    l->ResourceBarrier(1, &b);
}

void draw_stats(int64_t* drawn, int64_t* no_program, int64_t* no_pipeline, int64_t* other) {
    if (drawn) *drawn = st_drawn.load();
    if (no_program) *no_program = st_no_program.load();
    if (no_pipeline) *no_pipeline = st_no_pipeline.load();
    if (other) *other = st_other.load();
}

}  // namespace d3d
