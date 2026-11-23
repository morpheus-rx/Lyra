"""The Direct3D 12 back end's native mesh draws (gpu/d3d12/d3d_draw.cpp mesh_native_ready and mesh_native_one; docs/d3d12.md
section 7.1): their indirect command signature sets no root argument, and what the GPU dispatches is the draw's.

On the B580 (driver 32.0.101.9175) an ExecuteIndirect whose command signature sets a root argument before DISPATCH_MESH (the
push block's first task workgroup, a root constant) hangs the GPU once the mesh stage reads a constant buffer, as every
translated stage does: the device is removed (DXGI_ERROR_DEVICE_HUNG), no page fault. The same mesh shader drawn with
DispatchMesh, or through a signature of DispatchMesh's counts alone, runs in a fraction of a millisecond. So:
- the signature mesh_native_ready makes holds DispatchMesh's counts alone;
- an indirect draw of a program with no task stage dispatches {count, 1, 1}, the count its arguments hold, whatever their
  first workgroup (a mesh stage alone reads none);
- an indirect draw of a program with a task stage is the fallback's (mesh_native_one returns 0, records nothing): its task
  stage reads the first workgroup from the push block, and only a root argument in the signature could set it from the
  arguments on the GPU;
- a direct draw dispatches its workgroups with its first workgroup in the push block (set by the CPU), and one of more
  workgroups than DispatchMesh takes is the fallback's;
- with RX_D3D12_GP_TABLE=4 a draw that must search is the fallback's (returns 0, records nothing: S's pipelines draw it
  there), as the native half's stages choose by the pushed bit, which T's fragment stage beside them must not be pushed;
  one that reads the table alone is drawn natively, and so is one that searches with =3 (its bit pushed).

mesh_native_ready, mesh_native_one and the indirect ring are cut out of the source and compiled with stand-ins: a device
that keeps each command signature as made (and refuses one with a root argument and no root signature, as D3D12 does), and
a command list that runs what is recorded on the words of its buffers: copies, root constants, and ExecuteIndirect reading
each argument of its signature in order. Then broken variants must fail: the root constant back in the signature, an
indirect draw with a task stage drawn natively, the first workgroup copied where the count goes, a direct draw's first
workgroup not pushed, a draw that must search drawn natively with RX_D3D12_GP_TABLE=4.

    python -I -B tests/test_d3d12_native_mesh_signature.py [--cxx clang++] [-v]
"""
import argparse
import concurrent.futures
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
DRAW = D3D12 / "d3d_draw.cpp"
SHADER = D3D12 / "d3d_shader.h"
SPIRV = ROOT / "gpu" / "vk" / "eden" / "shader_recompiler" / "backend" / "spirv" / "emit_spirv.h"
DXIL = ROOT / "third_party" / "mesa-spirv-to-dxil" / "include" / "spirv_to_dxil.h"

HARNESS = r'''
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

// ---------------------------------------------------------------- the push block's words (emit_spirv.h)
namespace Shader::Backend::SPIRV {
using u32 = uint32_t;
using u64 = uint64_t;
using f32 = float;
@spirv@
}  // namespace Shader::Backend::SPIRV

// (spirv_to_dxil.h's runtime data)
@runtime_data@

@shader_consts@
@draw_consts@

[[noreturn]] __attribute__((format(printf, 1, 2))) void fail(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    std::printf("FAIL: ");
    std::vprintf(fmt, a);
    std::printf("\n");
    va_end(a);
    std::fflush(stdout);
    std::exit(1);
}

// ---------------------------------------------------------------- D3D12: what the cut code uses of it
typedef unsigned int UINT;
typedef uint64_t UINT64;
typedef long HRESULT;
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
#define IID_PPV_ARGS(pp) (pp)
constexpr HRESULT E_INVALIDARG = (HRESULT)0x80070057L;
enum D3D12_RESOURCE_STATES : int {
    D3D12_RESOURCE_STATE_COMMON = 0,
    D3D12_RESOURCE_STATE_UNORDERED_ACCESS = 0x8,
    D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT = 0x200,
    D3D12_RESOURCE_STATE_COPY_DEST = 0x400,
    D3D12_RESOURCE_STATE_COPY_SOURCE = 0x800,
};
enum D3D12_HEAP_TYPE { D3D12_HEAP_TYPE_DEFAULT = 1, D3D12_HEAP_TYPE_UPLOAD = 2 };
enum D3D12_INDIRECT_ARGUMENT_TYPE {
    D3D12_INDIRECT_ARGUMENT_TYPE_DRAW = 0,
    D3D12_INDIRECT_ARGUMENT_TYPE_DRAW_INDEXED,
    D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH,
    D3D12_INDIRECT_ARGUMENT_TYPE_VERTEX_BUFFER_VIEW,
    D3D12_INDIRECT_ARGUMENT_TYPE_INDEX_BUFFER_VIEW,
    D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT,
    D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT_BUFFER_VIEW,
    D3D12_INDIRECT_ARGUMENT_TYPE_SHADER_RESOURCE_VIEW,
    D3D12_INDIRECT_ARGUMENT_TYPE_UNORDERED_ACCESS_VIEW,
    D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_RAYS,
    D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH,
};
struct D3D12_INDIRECT_ARGUMENT_DESC {
    D3D12_INDIRECT_ARGUMENT_TYPE Type;
    union {
        struct { UINT Slot; } VertexBuffer;
        struct { UINT RootParameterIndex, DestOffsetIn32BitValues, Num32BitValuesToSet; } Constant;
        struct { UINT RootParameterIndex; } ConstantBufferView;
        struct { UINT RootParameterIndex; } ShaderResourceView;
        struct { UINT RootParameterIndex; } UnorderedAccessView;
    };
};
struct D3D12_COMMAND_SIGNATURE_DESC {
    UINT ByteStride;
    UINT NumArgumentDescs;
    const D3D12_INDIRECT_ARGUMENT_DESC* pArgumentDescs;
    UINT NodeMask;
};
struct D3D12_DISPATCH_MESH_ARGUMENTS { UINT ThreadGroupCountX, ThreadGroupCountY, ThreadGroupCountZ; };
struct D3D12_RANGE { size_t Begin, End; };
struct D3D12_VIEWPORT { float TopLeftX, TopLeftY, Width, Height, MinDepth, MaxDepth; };
enum D3D12_DEPTH_WRITE_MASK { D3D12_DEPTH_WRITE_MASK_ZERO = 0, D3D12_DEPTH_WRITE_MASK_ALL = 1 };
struct D3D12_DEPTH_STENCIL_DESC {
    int DepthEnable;
    D3D12_DEPTH_WRITE_MASK DepthWriteMask;
    int StencilEnable;
    uint8_t StencilWriteMask;
};
struct D3D12_BLEND_DESC { int unused; };

// ---------------------------------------------------------------- the model's GPU objects
struct ID3D12Resource {
    std::string what;
    std::vector<uint32_t> w;
    HRESULT Map(UINT, const D3D12_RANGE*, void** p) {
        *p = w.data();
        return 0;
    }
    void Unmap(UINT, const D3D12_RANGE*) {}
};
struct ID3D12RootSignature { int id = 0; };
struct ID3D12PipelineState { int id = 0; };
struct ID3D12CommandSignature {
    std::vector<D3D12_INDIRECT_ARGUMENT_DESC> args;
    UINT stride = 0;
    ID3D12RootSignature* root = nullptr;
};
template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    T** put() { return p = nullptr, &p; }
    void reset() { p = nullptr; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
bool is_draw(D3D12_INDIRECT_ARGUMENT_TYPE t) {
    return t == D3D12_INDIRECT_ARGUMENT_TYPE_DRAW || t == D3D12_INDIRECT_ARGUMENT_TYPE_DRAW_INDEXED ||
           t == D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH || t == D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_RAYS ||
           t == D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH;
}
UINT words_of(const D3D12_INDIRECT_ARGUMENT_DESC& a) {
    switch (a.Type) {
    case D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT: return a.Constant.Num32BitValuesToSet;
    case D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH: return 3;
    default: fail("a command signature argument of type %d: not one the model knows", (int)a.Type);
    }
}
struct ID3D12Device {
    /// As D3D12: the draw or dispatch last and alone, a stride that holds the arguments, and a root signature when the
    /// signature sets a root argument
    HRESULT CreateCommandSignature(const D3D12_COMMAND_SIGNATURE_DESC* d, ID3D12RootSignature* root, ID3D12CommandSignature** out) {
        UINT words = 0, draws = 0;
        bool root_args = false;
        for (UINT i = 0; i < d->NumArgumentDescs; i++) {
            const D3D12_INDIRECT_ARGUMENT_DESC& a = d->pArgumentDescs[i];
            words += words_of(a);
            if (is_draw(a.Type)) draws++;
            else root_args = true;
            if (is_draw(a.Type) && i + 1 != d->NumArgumentDescs) return E_INVALIDARG;
        }
        if (draws != 1 || d->ByteStride < words * 4 || (d->ByteStride & 3) || (root_args && !root)) return E_INVALIDARG;
        auto* s = new ID3D12CommandSignature;
        s->args.assign(d->pArgumentDescs, d->pArgumentDescs + d->NumArgumentDescs);
        s->stride = d->ByteStride, s->root = root;
        *out = s;
        return 0;
    }
};
struct Device {
    ID3D12Device* dev = nullptr;
    ID3D12Device* dev2 = nullptr;
} dev;

/// What the GPU dispatched: its counts, and the push block as the dispatch saw it
struct Dispatched {
    UINT x, y, z;
    uint32_t push[kPushWords];
    bool indirect;
};
struct ID3D12GraphicsCommandList {
    uint32_t push[kPushWords]{};
    ID3D12RootSignature* root = nullptr;
    std::vector<Dispatched> dispatched;
    void CopyBufferRegion(ID3D12Resource* dst, UINT64 dst_at, ID3D12Resource* src, UINT64 src_at, UINT64 n) {
        if ((dst_at | src_at | n) & 3) fail("a copy of %llu bytes at %llu from %llu: not in words", (unsigned long long)n,
                                            (unsigned long long)dst_at, (unsigned long long)src_at);
        if ((dst_at + n) / 4 > dst->w.size() || (src_at + n) / 4 > src->w.size())
            fail("a copy past the end of %s or %s", dst->what.c_str(), src->what.c_str());
        std::memmove(&dst->w[dst_at / 4], &src->w[src_at / 4], n);
    }
    void SetGraphicsRootSignature(ID3D12RootSignature* r) {
        root = r;
        std::memset(push, 0, sizeof push);   // (D3D12: setting the root signature unsets its arguments)
    }
    void SetPipelineState(ID3D12PipelineState*) {}
    void SetGraphicsRoot32BitConstants(UINT param, UINT n, const void* data, UINT at) {
        if (param != 0) return;
        if (at + n > kPushWords) fail("root constants past the push block: %u at %u", n, at);
        std::memcpy(push + at, data, n * 4);
    }
    void ExecuteIndirect(ID3D12CommandSignature* sig, UINT most, ID3D12Resource* args, UINT64 at, ID3D12Resource* count, UINT64) {
        if (!sig) fail("ExecuteIndirect with no command signature");
        if (most != 1 || count) fail("ExecuteIndirect of %u commands, with a count buffer: not a mesh draw's", most);
        if (at & 3) fail("ExecuteIndirect's arguments at %llu: not 4-aligned", (unsigned long long)at);
        UINT64 word = at / 4;
        for (const D3D12_INDIRECT_ARGUMENT_DESC& a : sig->args) {
            if (word + words_of(a) > args->w.size()) fail("ExecuteIndirect reads past the end of %s", args->what.c_str());
            if (a.Type == D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT) {
                if (sig->root != root) fail("an indirect root constant under another root signature than its signature's");
                if (a.Constant.RootParameterIndex == 0)
                    for (UINT k = 0; k < a.Constant.Num32BitValuesToSet; k++) push[a.Constant.DestOffsetIn32BitValues + k] = args->w[word + k];
            } else if (a.Type == D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH) {
                Dispatched d{args->w[word], args->w[word + 1], args->w[word + 2], {}, true};
                std::memcpy(d.push, push, sizeof push);
                dispatched.push_back(d);
            }
            word += words_of(a);
        }
        if (word * 4 > at + sig->stride) fail("ExecuteIndirect read past its signature's stride");
    }
    void DispatchMesh(UINT x, UINT y, UINT z) {
        Dispatched d{x, y, z, {}, false};
        std::memcpy(d.push, push, sizeof push);
        dispatched.push_back(d);
    }
};
using ID3D12GraphicsCommandList6 = ID3D12GraphicsCommandList;

// ---------------------------------------------------------------- what the cut code calls
void logf(const char*, ...) {}
void debug_messages() {}
bool device_ok(HRESULT hr, const char*) { return SUCCEEDED(hr); }
bool make_buffer(Ref<ID3D12Resource>& out, uint64_t bytes, D3D12_HEAP_TYPE, const char* what) {
    out.p = new ID3D12Resource{what, std::vector<uint32_t>(bytes / 4)};
    return true;
}
Ref<ID3D12RootSignature> root_mesh;
uint64_t flushes = 1, graphics_root_at = ~0ull;
int markers = 0;
void diag_mark(const char*) {}
bool diag_aside(const char*) { return false; }
void diag_aside_end() {}
void diag_mesh_step(ID3D12GraphicsCommandList*, uint64_t, const char*) {}
std::atomic<int64_t> st_other{0}, st_drawn{0}, st_mesh_native{0};
const char* left_why = nullptr;
bool left(std::atomic<int64_t>& counter, const char* why) {
    counter++;
    left_why = why;
    return false;
}

// (d3d_shader.h's and d3d_draw.cpp's: what the cut code reads of them)
struct Stage { std::vector<uint8_t> dxil; };
struct Program {
    uint64_t key = 0;
    bool mesh_task = false;
    std::vector<Stage> stages, mesh_native;
};
struct State {
    struct { uint64_t serial = 0; } prog;
};
struct Attachment { int unused = 0; };
struct MeshArgs {   // (d3d_draw.h's)
    int kind = 0;
    int x = 0, y = 0, z = 0, max = 0, stride = 0;
    uint64_t indirect = 0, count_addr = 0;
};
struct DrawTargets {
    uint32_t width = 1920, height = 1080;
    void* ds = nullptr;
    uint32_t ds_level = 0;
};
struct Fixed {
    D3D12_BLEND_DESC blend{};
    D3D12_DEPTH_STENCIL_DESC depth{};
};
struct Pipe { Ref<ID3D12PipelineState> pso; };
struct Tables { int unused = 0; };
ID3D12PipelineState the_pso;
Pipe the_pipe;
Pipe* mesh_native_pipeline(const Program&, const Fixed&, const DrawTargets&) { return &the_pipe; }
bool pipe_made(const Pipe&) { return true; }
ID3D12GraphicsCommandList* open_list = nullptr;
ID3D12GraphicsCommandList* cmd() { return open_list; }
ID3D12GraphicsCommandList6* list6(ID3D12GraphicsCommandList* l) { return l; }
void live_prepare(const State&, const Program&, uint64_t, uint64_t, bool) {}
void live_source(uint64_t, uint64_t, ID3D12Resource**, uint64_t*) {}
template <class F>
bool take_all(F&& take, int = 0) { return take(); }
void colour_note(const DrawTargets&, const D3D12_BLEND_DESC&) {}
uint8_t colour_taken(uint64_t, const DrawTargets&) { return 0; }
bool stage_tables(const State&, const Stage&, Tables*) { return true; }
bool depth_read_only_on() { return false; }
void* draw_depth = nullptr;
uint32_t draw_depth_level = 0;
bool draw_depth_sampled = false;
void set_heaps(ID3D12GraphicsCommandList*) {}
bool push_search = false;   // (what push_block says of the draw: its global loads must search)
bool push_block(const Program&, uint32_t, uint32_t, uint32_t out[kPushWords]) {
    for (uint32_t i = 0; i < kPushWords; i++) out[i] = 0x5000 + i;
    return push_search;
}
int gp_mode = 0;   // (RX_D3D12_GP_TABLE)
bool gp_two(const Program&) { return gp_mode == 4; }
void buffer_use(ID3D12GraphicsCommandList*, ID3D12Resource*, D3D12_RESOURCE_STATES) {}
void list_copied() {}
const DrawTargets& bound_as(const DrawTargets& g, uint8_t, DrawTargets*) { return g; }
void bind_targets(ID3D12GraphicsCommandList*, const State&, const DrawTargets& g, const Attachment&, D3D12_VIEWPORT vp[16], bool) {
    vp[0] = D3D12_VIEWPORT{0, 0, (float)g.width, (float)g.height, 0, 1};
}
void set_stage_tables(ID3D12GraphicsCommandList*, bool, size_t, const Tables&) {}
void serial_barrier(ID3D12GraphicsCommandList*) {}

// ---------------------------------------------------------------- the cut code
@ring@
bool indirect_ready() {
    if (!indirect_args) indirect_args.p = new ID3D12Resource{"the indirect ring", std::vector<uint32_t>(kIndirectSlots * kIndirectStride / 4)};
    return true;
}
@set_pso@
@native@
@one@

// ---------------------------------------------------------------- the checks
using Shader::Backend::SPIRV::MESH_FIRST_PUSH_OFFSET;
int drawn_indirect = 0, drawn_direct = 0, fallback = 0;

/// One draw on a fresh list: what mesh_native_one returned, and what the GPU dispatched
int draw_one(bool task, bool indirect, uint32_t a, uint32_t b, std::vector<Dispatched>* out) {
    ID3D12GraphicsCommandList list;
    open_list = &list;
    flushes++;   // (a list of its own: the root signature is set on it again)
    static ID3D12Resource guest{"the guest's arguments", std::vector<uint32_t>(64)};
    for (uint32_t& w : guest.w) w = 0xdeadbeef;
    Program p;
    p.key = 0x1234, p.mesh_task = task;
    p.stages.resize(2);
    p.mesh_native.resize(task ? 2 : 1);
    State s;
    Attachment depth;
    MeshArgs m;
    DrawTargets tg;
    Fixed fx;
    if (indirect) {
        m.kind = 1, m.indirect = 64;   // (any address: the model's live_source opens the arguments where they are given)
        guest.w[4] = a, guest.w[5] = b;   // (its {count, first} at byte 16)
    } else {
        m.x = (int)a, m.y = (int)b;   // (first, workgroups)
    }
    const int r = mesh_native_one(s, depth, m, p, tg, fx, &guest, 16);
    *out = list.dispatched;
    open_list = nullptr;
    return r;
}

int main() {
    ID3D12Device device;
    ID3D12RootSignature root;
    dev.dev = dev.dev2 = &device;
    root_mesh.p = &root;
    the_pipe.pso.p = &the_pso;
    if (!mesh_native_ready()) fail("mesh_native_ready() made no command signature (the model's device refused it, or a step failed)");
    const ID3D12CommandSignature* sig = mesh_signature.get();
    if (!sig) fail("mesh_native_ready() returned true with no command signature");
    for (const D3D12_INDIRECT_ARGUMENT_DESC& a : sig->args)
        if (!is_draw(a.Type))
            fail("the native mesh draws' command signature sets a root argument (type %d) before DispatchMesh: on the B580 such a "
                 "signature hangs the GPU once the mesh stage reads a constant buffer (docs/d3d12.md section 7.1)", (int)a.Type);
    if (sig->args.size() != 1 || sig->args[0].Type != D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH)
        fail("the native mesh draws' command signature is not DispatchMesh's counts alone");
    std::vector<Dispatched> d;
    // indirect draws of a mesh stage alone: {count, 1, 1}, whatever the first workgroup
    for (const uint32_t count : {0u, 1u, 9u, 632u, 65535u})
        for (const uint32_t first : {0u, 7u, 1900u}) {
            const int r = draw_one(false, true, count, first, &d);
            if (r != 1) fail("an indirect draw of a mesh stage alone ({%u, %u}): returned %d, not drawn natively (%s)", count, first,
                             r, left_why ? left_why : "the fallback's");
            if (d.size() != 1 || !d[0].indirect)
                fail("an indirect draw of a mesh stage alone ({%u, %u}): %zu dispatches, not one indirect", count, first, d.size());
            if (d[0].x != count || d[0].y != 1 || d[0].z != 1)
                fail("an indirect draw of a mesh stage alone ({%u, %u}) dispatched %u x %u x %u, not %u x 1 x 1", count, first,
                     d[0].x, d[0].y, d[0].z, count);
            drawn_indirect++;
        }
    // indirect draws with a task stage: the fallback's
    for (const uint32_t first : {0u, 5u}) {
        const int r = draw_one(true, true, 9, first, &d);
        if (r != 0 || !d.empty())
            fail("an indirect draw with a task stage ({9, %u}) drawn natively (returned %d, %zu dispatches): its task stage reads "
                 "the first workgroup from the push block, which only a root argument in the command signature could set from "
                 "its arguments, and that hangs the B580", first, r, d.size());
        fallback++;
    }
    // direct draws: their workgroups, the first workgroup in the push block; past DispatchMesh's limit, the fallback's
    for (const bool task : {false, true}) {
        for (const uint32_t groups : {1u, 5u, 65535u}) {
            const int r = draw_one(task, false, 3, groups, &d);
            if (r != 1 || d.size() != 1 || d[0].indirect)
                fail("a direct draw of %u workgroups%s: returned %d, %zu dispatches", groups, task ? " with a task stage" : "", r, d.size());
            if (d[0].x != groups || d[0].y != 1 || d[0].z != 1)
                fail("a direct draw of %u workgroups dispatched %u x %u x %u", groups, d[0].x, d[0].y, d[0].z);
            if (d[0].push[MESH_FIRST_PUSH_OFFSET / 4] != 3)
                fail("a direct draw from workgroup 3%s: its push block's first workgroup is %u", task ? " with a task stage" : "",
                     d[0].push[MESH_FIRST_PUSH_OFFSET / 4]);
            drawn_direct++;
        }
        if (draw_one(task, false, 3, 0, &d) != 1 || !d.empty()) fail("a direct draw of no workgroups dispatched something");
        if (draw_one(task, false, 0, 65536, &d) != 0 || !d.empty()) fail("a direct draw of 65536 workgroups drawn natively");
        fallback++;
    }
    // RX_D3D12_GP_TABLE=4: a draw that must search is the fallback's, nothing recorded; one that reads the table alone native,
    // and with =3 one that searches (its bit pushed)
    for (const int mode : {3, 4})
        for (const bool search : {false, true}) {
            gp_mode = mode, push_search = search;
            const int r = draw_one(false, false, 3, 5, &d);
            const bool native = !(mode == 4 && search);
            if (native ? r != 1 || d.size() != 1 : r != 0 || !d.empty())
                fail("RX_D3D12_GP_TABLE=%d, a direct draw that %s: returned %d, %zu dispatches (%s)", mode,
                     search ? "must search" : "reads the table alone", r, d.size(),
                     native ? "not drawn natively" : "drawn natively, its fragment stage T's");
            if (!native) fallback++;
        }
    gp_mode = 0, push_search = false;
    std::printf("model: %d indirect draws of a mesh stage alone dispatched {count, 1, 1}, %d direct draws with their first workgroup "
                "pushed, %d left to the fallback\n", drawn_indirect, drawn_direct, fallback);
    return 0;
}
'''

# (broken variants: what, the cut, then (old, new) or a function of the cut's text)
OLD_SIGNATURE = """    D3D12_INDIRECT_ARGUMENT_DESC a[2]{};
    a[0].Type = D3D12_INDIRECT_ARGUMENT_TYPE_CONSTANT;
    a[0].Constant.RootParameterIndex = 0;
    a[0].Constant.DestOffsetIn32BitValues = Shader::Backend::SPIRV::MESH_FIRST_PUSH_OFFSET / 4;
    a[0].Constant.Num32BitValuesToSet = 1;
    a[1].Type = D3D12_INDIRECT_ARGUMENT_TYPE_DISPATCH_MESH;
    D3D12_COMMAND_SIGNATURE_DESC d{};
    d.ByteStride = 16;
    d.NumArgumentDescs = 2;
    d.pArgumentDescs = a;
"""


def root_constant_back(text):
    """The signature as it was: the push block's first workgroup (a root constant), then DispatchMesh's counts, its slot
    {first, count, 1, 1}"""
    start = text.find("    D3D12_INDIRECT_ARGUMENT_DESC a{};")
    end = text.find("    if (!device_ok(dev.dev->CreateCommandSignature(")
    if start < 0 or end < 0:
        return None
    text = text[:start] + OLD_SIGNATURE + text[end:]
    return text.replace("CreateCommandSignature(&d, nullptr,", "CreateCommandSignature(&d, root_mesh.get(),", 1)


BROKEN = [
    ("the push block's first workgroup set by a root constant in the signature again", "native", root_constant_back),
    ("an indirect draw with a task stage drawn natively", "one", "    if (indirect && p.mesh_task) return 0;\n", ""),
    ("the first workgroup copied where DispatchMesh reads the count", "one",
     "l->CopyBufferRegion(indirect_args.get(), slot, args, arg_off, 4);",
     "l->CopyBufferRegion(indirect_args.get(), slot, args, arg_off + 4, 4);"),
    ("a direct draw's first workgroup not pushed", "one",
     "std::memcpy(reinterpret_cast<uint8_t*>(push) + MESH_FIRST_PUSH_OFFSET, &first, 4);", ""),
    ("a draw that must search drawn natively with RX_D3D12_GP_TABLE=4", "one",
     "if (push_block(p, tg.width, tg.height, push) && gp_two(p)) return 0;", "push_block(p, tg.width, tg.height, push);"),
]


def cuts_of():
    draw = DRAW.read_text(encoding="utf-8")
    return {
        "spirv": between(SPIRV.read_text(encoding="utf-8"), "constexpr u32 NUM_TEXTURE_SCALING_WORDS",
                         "constexpr u64 MESH_FALLBACK_POOL_OFFSET"),
        "runtime_data": block(DXIL.read_text(encoding="utf-8"), "struct dxil_spirv_vertex_runtime_data {") + ";",
        "shader_consts": between(SHADER.read_text(encoding="utf-8"), "constexpr uint32_t kPushWords", ";") + ";",
        "draw_consts": between(draw, "constexpr uint32_t kRuntimeWords", ";") + ";",
        "ring": between(draw, "constexpr uint32_t kIndirectSlots", "bool indirect_ready() {"),
        "native": between(draw, "Ref<ID3D12CommandSignature> mesh_signature;", "/// A pipeline state stream"),
        "one": block(draw, "int mesh_native_one("),
        "set_pso": "ID3D12PipelineState* pso_set = nullptr;\nuint64_t pso_at = ~0ull;\nint64_t st_pso_sets = 0, st_pso_kept = 0;\n" +
                   block(draw, "void set_pso(ID3D12GraphicsCommandList* l, ID3D12PipelineState* pso) {"),   # (6e7b2991)
    }


def edited(text, edit):
    """text with a broken variant's edit: None when the edit no longer applies"""
    if callable(edit[0]):
        return edit[0](text)
    old, new = edit
    return text.replace(old, new) if text.count(old) == 1 else None


def run(command, timeout=300):
    try:
        r = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, "timed out after %d s" % timeout
    return r.returncode, (r.stdout + r.stderr).strip()


def check(cxx, folder, cuts, name):
    """(what is wrong, the model's line): a build error, the first failing check, or none"""
    source = folder / (name + ".cpp")
    source.write_text(re.sub(r"@(\w+)@", lambda m: cuts[m.group(1)], HARNESS), encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-Wno-unused-const-variable", "-Wno-unused-variable",
                   str(source), "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (llvm-mingw's runtime: a DLL off PATH)
    if rc:
        return "it does not build:\n" + out[:3000], ""
    rc, out = run([str(exe)])
    if rc:
        return (out[out.index("FAIL:"):][:1500] if "FAIL:" in out else "exit %d without failing a check: %s" % (rc, out[-1500:])), ""
    return None, out.splitlines()[-1] if out else ""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="the model's counts and each broken variant's failure")
    args = p.parse_args()
    cuts = cuts_of()
    failed = []
    with tempfile.TemporaryDirectory(prefix="d3d12-native-mesh-signature-") as temporary:
        folder = Path(temporary)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(len(BROKEN) + 1, os.cpu_count() or 4))) as pool:
            base = pool.submit(check, args.cxx, folder, cuts, "signature")
            variants = []
            for i, (what, key, *edit) in enumerate(BROKEN):
                changed = edited(cuts[key], edit)
                if changed is None:
                    failed.append("the broken variant %r no longer applies (its text is not in the source once): update the test" % what)
                    continue
                variants.append((what, pool.submit(check, args.cxx, folder, dict(cuts, **{key: changed}), "broken%d" % i)))
            problem, line = base.result()
            if problem:
                failed.append("the native mesh draws: " + problem)
            elif args.verbose:
                print(line)
            for what, future in variants:
                found, _ = future.result()
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found.startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found))
                elif not found.startswith("FAIL:"):
                    failed.append("the broken variant %r ended without failing a check: %s" % (what, found))
                elif args.verbose:
                    print("%s: %s" % (what, found.splitlines()[0][:300]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: the native mesh draws' command signature is DispatchMesh's counts alone (no root argument, which hangs the "
          "B580); %s; %d broken variants fail" % (line.split(": ", 1)[-1], len(BROKEN)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
