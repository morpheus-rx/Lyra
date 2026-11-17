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
//  - Textures, texel buffers, images and storage buffers: null views for now (sampling: d3d_texture.cpp, next).
//
// Everything a draw takes from the rings it takes before it records anything: taking may send the open list to the GPU.
#include "shader_recompiler/backend/spirv/emit_spirv.h"   // (the push block's layout)

#include "d3d_shader.h"

#include "d3d_draw.h"
#include "d3d_pipeline.h"

#include "spirv_to_dxil.h"   // (the runtime data's layout)

#include <algorithm>
#include <cstring>
#include <deque>
#include <unordered_map>

namespace d3d {
namespace {

constexpr uint32_t kRuntimeWords = 12;            // (dxil_spirv_vertex_runtime_data: 36 bytes; the compute one: 28)
constexpr uint64_t kUploadBytes = 256ull << 20;   // the upload ring
constexpr uint32_t kViews = 500000;               // shader-visible CBV / SRV / UAV descriptors
constexpr uint32_t kSamplers = 2048;              // (the most a shader-visible sampler heap holds)
constexpr uint64_t kMaxCopy = 64ull << 20;        // (a vertex or index buffer's copy, at most)
constexpr uint64_t kNone = ~0ull;
constexpr UINT kTables = 4;                       // per stage: CBV, SRV, UAV, sampler (the root parameters from 2)
// (view heap slot 0: a null raw UAV. Mesa lowers a SPIR-V pointer to ResourceDescriptorHeap[address >> 32] read at its low 32
// bits; Eden's shaders read guest memory through the push block's guest pages pointer, 0 here, and skip those reads while it is)
constexpr uint64_t kReservedViews = 1;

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
                gpu_wait(marks.front().second);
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

Ring upload, views;
Ref<ID3D12Resource> upload_buf;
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

std::atomic<int64_t> st_drawn{0}, st_no_program{0}, st_no_pipeline{0}, st_other{0}, st_sampler_resets{0};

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
    logf("d3d12: draws: a %llu MB upload ring, %u views, %u samplers", (unsigned long long)(kUploadBytes >> 20), kViews, kSamplers);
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
        gpu_wait(cmd_flush());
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

/// A texture's view for the handle the draw binds (false: none, a null view goes there). Sampling comes with d3d_texture.cpp
bool texture_view(const State&, uint32_t, const Shader::TextureDescriptor&, D3D12_CPU_DESCRIPTOR_HANDLE) { return false; }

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
        return true;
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
            null_uav(view_at(uav0 + reg + k), uav_dimension(d.type), d.is_integer ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R8G8B8A8_UNORM,
                     false);
            mark(uav0 + reg + k);
        }
    }
    for (size_t i = 0; i < info.storage_buffers_descriptors.size() && i < st.ssbo_reg.size(); i++) {
        const uint16_t reg = st.ssbo_reg[i];
        if (reg == Stage::kNoReg) continue;
        for (uint32_t k = 0; k < std::max(1u, info.storage_buffers_descriptors[i].count) && reg + k < t->n[kUav]; k++) {
            null_uav(view_at(uav0 + reg + k), D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_TYPELESS, true);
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

void set_tables(ID3D12GraphicsCommandList* l, bool compute, const Program& p, const Tables* t) {
    for (size_t k = 0; k < p.stages.size() && k < 2; k++) {
        const UINT base = 2 + (UINT)k * kTables;
        const uint64_t slots[3] = {t[k].first, t[k].first + t[k].n[kCbv], t[k].first + t[k].n[kCbv] + t[k].n[kSrv]};
        for (UINT c = 0; c < 3; c++) {
            const D3D12_GPU_DESCRIPTOR_HANDLE h = view_gpu_at(t[k].n[c] ? slots[c] : 0);
            if (compute) l->SetComputeRootDescriptorTable(base + c, h);
            else l->SetGraphicsRootDescriptorTable(base + c, h);
        }
        const D3D12_GPU_DESCRIPTOR_HANDLE sh{samp_gpu.ptr + (UINT64)(t[k].n[kSampler] ? t[k].samplers : 0) * samp_step};
        if (compute) l->SetComputeRootDescriptorTable(base + 3, sh);
        else l->SetGraphicsRootDescriptorTable(base + 3, sh);
    }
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
    const HRESULT hr = dev.dev->CreateGraphicsPipelineState(&d, IID_PPV_ARGS(pso.put()));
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

std::unordered_map<const Program*, Ref<ID3D12PipelineState>> compute_pipelines;

ID3D12PipelineState* compute_pipeline(const Program& p) {
    if (const auto it = compute_pipelines.find(&p); it != compute_pipelines.end()) return it->second.get();
    D3D12_COMPUTE_PIPELINE_STATE_DESC d{};
    d.pRootSignature = root_compute.get();
    d.CS = {p.stages[0].dxil.data(), p.stages[0].dxil.size()};
    Ref<ID3D12PipelineState> pso;
    const HRESULT hr = dev.dev->CreateComputePipelineState(&d, IID_PPV_ARGS(pso.put()));
    if (FAILED(hr)) {
        static int told;
        if (told++ < 40) {
            logf("d3d12: dispatches: program %016llx: no pipeline (%#lx)", (unsigned long long)p.key, (unsigned long)hr);
            debug_messages();
        }
    }
    ID3D12PipelineState* r = pso.get();
    compute_pipelines[&p].p = pso.p;
    pso.p = nullptr;
    return r;
}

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
    }
    return true;
}

}  // namespace

void rings_flushed(uint64_t value) {
    flushes++;
    if (!ready) return;
    upload.flushed(value);
    views.flushed(value);
}

bool draw(const State& s, Target* const color[8], Target* depth, const DrawArgs& a) {
    if (!s.has_prog || a.count <= 0 || a.instances <= 0) return st_other++, false;
    if (!setup()) return st_other++, false;
    // the targets
    DXGI_FORMAT rtv[8];
    uint8_t types[8]{};
    D3D12_CPU_DESCRIPTOR_HANDLE rtvh[8];
    UINT nrt = 0;
    uint32_t width = 0, height = 0;
    int samples = 1;
    const auto take = [&](const Target* t) {
        width = width ? std::min(width, t->d.width) : t->d.width;
        height = height ? std::min(height, t->d.height) : t->d.height;
        samples = std::max(t->d.samples, 1);
    };
    Target* ct[8]{};
    for (UINT i = 0; i < 8; i++) {
        Target* t = color[i] && !color[i]->depth ? color[i] : nullptr;
        ct[i] = t;
        rtv[i] = t ? t->format : DXGI_FORMAT_UNKNOWN;
        rtvh[i] = t ? t->view : null_rtv;
        if (!t) continue;
        nrt = i + 1;
        types[i] = color_type(t->format);
        take(t);
    }
    for (UINT i = 0; i < nrt; i++)   // (a gap: the null view, and the pipeline told its format)
        if (!ct[i]) rtv[i] = DXGI_FORMAT_R8G8B8A8_UNORM;
    Target* ds = depth && depth->depth ? depth : nullptr;
    if (ds) take(ds);
    if (!width || !height) return st_other++, false;
    const DXGI_FORMAT dsv = ds ? ds->format : DXGI_FORMAT_UNKNOWN;
    // the program, the topology, the pipeline
    const Program* p = program_for(s, false, types);
    if (!p || p->compute || p->stages.empty()) return st_no_program++, false;
    D3D_PRIMITIVE_TOPOLOGY topology;
    int drawn_as = a.prim;
    if (!topology_of(a.prim, &topology, &drawn_as)) return st_other++, false;
    const bool converted = drawn_as != a.prim && a.prim != NVN_DRAW_PRIMITIVE_QUAD_STRIP;
    const bool indexed = a.indexed || converted;
    // (the index buffer D3D12 reads: 16-bit for the game's 8- and 16-bit indices, 32-bit for its 32-bit ones and the made ones)
    const bool wide = converted || a.itype == 2;
    Fixed fx;
    fixed_state(s, drawn_as, indexed ? (wide ? 2 : 1) : -1, rtv, dsv, samples, &fx);
    InputLayout il;
    input_layout(s, p->vertex_inputs, &il);
    ID3D12PipelineState* pso = graphics_pipeline(*p, fx, il, rtv, nrt, dsv, samples);
    if (!pso) return st_no_pipeline++, false;

    // what it takes from the rings: indices, vertices, descriptors
    std::vector<uint32_t> indices, made;
    uint32_t largest = 0;
    if (a.indexed && !read_indices(s, a, indices, &largest)) return st_other++, false;
    if (converted) {
        if (!a.indexed) {   // (the draw's vertices, from its first: BaseVertexLocation puts it back)
            indices.resize((size_t)a.count);
            for (int i = 0; i < a.count; i++) indices[(size_t)i] = (uint32_t)i;
            largest = (uint32_t)a.count - 1;
        }
        convert(a.prim, indices, made);
        if (made.empty()) return st_other++, false;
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
    if (!taken) return st_other++, false;

    // the commands
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return st_other++, false;
    for (UINT i = 0; i < nrt; i++)
        if (ct[i]) target_state(ct[i], D3D12_RESOURCE_STATE_RENDER_TARGET);
    if (ds) target_state(ds, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    set_heaps(l);
    if (graphics_root_at != flushes) {
        l->SetGraphicsRootSignature(root_graphics.get());
        graphics_root_at = flushes;
    }
    l->SetPipelineState(pso);
    l->IASetPrimitiveTopology(topology);
    l->OMSetRenderTargets(nrt, nrt ? rtvh : nullptr, FALSE, ds ? &ds->view : nullptr);
    D3D12_VIEWPORT vp[16];
    D3D12_RECT sc[16];
    {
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
    }
    l->RSSetViewports(16, vp);
    l->RSSetScissorRects(16, sc);
    l->OMSetBlendFactor(s.blend_color);
    l->OMSetStencilRef(s.stencil_ref[0] & 0xFF);
    uint32_t push[kPushWords];
    push_block(*p, width, height, push);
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

bool dispatch(const State& s) {
    if (!setup()) return st_other++, false;
    const uint8_t no_types[8]{};
    const Program* p = program_for(s, true, no_types);
    if (!p || !p->compute || p->stages.empty()) return st_no_program++, false;
    ID3D12PipelineState* pso = compute_pipeline(*p);
    if (!pso) return st_no_pipeline++, false;
    const uint32_t x = std::min(s.grid[0], 65535u), y = std::min(s.grid[1], 65535u), z = std::min(s.grid[2], 65535u);
    if (!x || !y || !z) return st_other++, false;
    Tables tables[1];
    if (!take_all([&] { return program_tables(s, *p, tables); })) return st_other++, false;
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) return st_other++, false;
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
        rt.group_count_x = x, rt.group_count_y = y, rt.group_count_z = z;
        uint32_t words[kRuntimeWords]{};
        static_assert(sizeof rt <= sizeof words, "the runtime data in its root constants");
        std::memcpy(words, &rt, sizeof rt);
        l->SetComputeRoot32BitConstants(1, kRuntimeWords, words, 0);
    }
    set_tables(l, true, *p, tables);
    l->Dispatch(x, y, z);
    st_drawn++;
    return true;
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
