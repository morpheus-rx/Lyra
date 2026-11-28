"""The Direct3D 12 back end's mesh batches (gpu/d3d12/d3d_draw.cpp, RX_D3D12_MESH_BATCH; docs/d3d12.md section 7.2): the
fallback's mesh draws in a row of the stream, into the same targets, none of whose stages writes memory, joined into a batch
(mesh_batch_join) and recorded together later (mesh_batch_emit): their headers and counts, their task stages, the mesh
stages' dispatches the task stages counted, the mesh stages, the draws' arguments, then the draws in the stream's order, one
barrier call between steps for them all.

The batch's code (MeshMember to mesh_batch_join, mesh_batch_emit, and the part of mesh_one that joins a draw) is cut out of
the source with what it calls there: buffer_transition and buffer_use_now, the indirect ring, copy_split_due, copy_split and
take_all, set_stage_tables, bound_as, targets_set and bind_targets, compute_runtime, target_level_state and target_level_is
(gpu/d3d12/d3d_texture.cpp), env_on and env_int (gpu/d3d12/d3d_device.cpp), over the real MkwVkHost (gpu/vk/vk_api.h). The
command lists are stand-ins with the hook each of cmd(), cmd_open() and cmd_flush() (d3d_device.cpp) and target_free()
(d3d_texture.cpp) has in the source pasted in, and a stand-in device makes buffers the model follows a word at a time. A
model then plays a seeded stream of a few thousand mesh draws: with and without task stages, direct and indirect (their
counts written by culling dispatches, some into live copies), threads and payload words per program (some taking 12.75 MB
or 75 MB of payloads: a batch ends for room, the payload buffer is made larger), in runs into the same targets or not, with
RX_D3D12_MESH_BATCH read once a list from HOS_AB (2 to 16 mostly; 0, 1, -3 and 20 too); among them draws, dispatches,
markers, lists sent, targets let go and made again, sampler heaps going round, uploads, and takes that record or not. Its
command list runs the GPU's part as it is recorded: each buffer's state, the uses no barrier has ordered yet, and the data,
so that a draw's vertex count is the one its own mesh stage counted from what its own task stage wrote. It checks:
  - each member: its header set, then its task stage, then its mesh stage, then its draw's arguments copied, then its draw;
    its header and an indirect draw's {count, 1, 1}'s 1s written as words (WriteBufferImmediate, in COPY_DEST), the
    template's, never copied from the template (a blit each);
  - a UAV barrier between the task stages and the mesh stages, the mesh dispatches copied out after it, and no barrier
    missing between GPU work that writes a buffer and work that reads or writes it (the batch before's payloads included);
  - every transition from the state the buffer is in on the list (a take's view of it counted as its use, as
    buffer_use_now counts it: those whose view no GPU work used yet are counted in each run's line); copies read in
    COPY_SOURCE and write in COPY_DEST, the indirect commands read their arguments in INDIRECT_ARGUMENT, the stages run with
    the records and payloads in UNORDERED_ACCESS;
  - the draws in the stream's order, each with its own pipeline, topology, push block, runtime data, tables (in the sampler
    heap it took them from), targets (their views still theirs, in the states it took), viewport, scissor, blend factor and
    stencil reference, on the list it joined on;
  - in a batch, a records slot each and the payload parts apart, each 256-aligned and in the buffer; the push block's
    records and payload pointers the member's;
  - the ring's slots: what each indirect command reads is what was copied there for its member;
  - a batch is recorded before a draw into other targets joins, when it holds RX_D3D12_MESH_BATCH's count, and when the
    payload buffer has no room for the draw, and counted so; anything else recorded on a list (a draw, a dispatch, a marker,
    an upload, a transition) comes after the batch waiting; a draw after one takes on a list of its own (copy_split_due),
    and on the batch's with RX_D3D12_NO_COPY_SPLIT=1;
  - cmd(), cmd_open(), cmd_flush() and target_free() each record a batch waiting first, and mesh_batch_emit clears its flag
    before it asks for the list;
  - the counts: batches, members, why each ended, the draws drawn on their own for a stage that writes memory or targets in
    other states; with RX_D3D12_SERIAL=1 none batched, with no records past slot 2 the draw drawn on its own, from a host
    without ab_value the environment's count;
  - with RX_D3D12_GP_TABLE=4 (the gp4 run: members search at random, programs with S's pipelines for their draw, their
    task and mesh stages, both or neither): in a batch with a member that searches, every member's draw and stages run
    with S's pipelines where it has them, the members that do not search themselves too, T's where it has none; in a
    batch with none, T's; each member switched counted (st_gp_searching).
Then broken variants must fail: the draws recorded before the mesh stages, the UAV barrier after the task stages dropped,
the payloads' offset not moved on, every member's records in slot 0, copy_split_due blind to a batch waiting, the hook
dropped from cmd(), cmd_open(), cmd_flush() or target_free(), the flag cleared after the list is asked for, the payloads'
UAV barrier before the task stages dropped, a header not set from its template, an indirect draw's 1s not written,
the words not written at all, and with RX_D3D12_GP_TABLE=4 a member
that does not search itself left on T's in a batch that searches, S's draw pipeline not set, S's stages' not set.

    python -I -B tests/test_d3d12_mesh_batch.py [--cxx clang++] [-v]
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
DEVICE = D3D12 / "d3d_device.cpp"
TEXTURE = D3D12 / "d3d_texture.cpp"
INTERNAL = D3D12 / "d3d_internal.h"
SHADER = D3D12 / "d3d_shader.h"
SPIRV = ROOT / "gpu" / "vk" / "eden" / "shader_recompiler" / "backend" / "spirv" / "emit_spirv.h"
DXIL = ROOT / "third_party" / "mesa-spirv-to-dxil" / "include" / "spirv_to_dxil.h"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <unordered_map>
#include <vector>

#include "vk_api.h"

// ---------------------------------------------------------------- the push block and the fallback's buffers (emit_spirv.h)
namespace Shader::Backend::SPIRV {
using u32 = uint32_t;
using u64 = uint64_t;
using f32 = float;
@spirv@
}  // namespace Shader::Backend::SPIRV

// (spirv_to_dxil.h's runtime data)
@runtime_data@

// ---------------------------------------------------------------- D3D12: what the cut code uses of it
typedef unsigned int UINT;
typedef long LONG;
typedef size_t SIZE_T;
typedef uint64_t UINT64;
constexpr int FALSE = 0;
enum D3D12_RESOURCE_STATES : int {
    D3D12_RESOURCE_STATE_COMMON = 0,
    D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER = 0x1,
    D3D12_RESOURCE_STATE_INDEX_BUFFER = 0x2,
    D3D12_RESOURCE_STATE_RENDER_TARGET = 0x4,
    D3D12_RESOURCE_STATE_UNORDERED_ACCESS = 0x8,
    D3D12_RESOURCE_STATE_DEPTH_WRITE = 0x10,
    D3D12_RESOURCE_STATE_DEPTH_READ = 0x20,
    D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE = 0x40,
    D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80,
    D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT = 0x200,
    D3D12_RESOURCE_STATE_COPY_DEST = 0x400,
    D3D12_RESOURCE_STATE_COPY_SOURCE = 0x800,
    D3D12_RESOURCE_STATE_GENERIC_READ = 0xac3,
};
constexpr D3D12_RESOURCE_STATES operator|(D3D12_RESOURCE_STATES a, D3D12_RESOURCE_STATES b) {
    return D3D12_RESOURCE_STATES((int)a | (int)b);
}
enum D3D12_RESOURCE_BARRIER_TYPE { D3D12_RESOURCE_BARRIER_TYPE_TRANSITION, D3D12_RESOURCE_BARRIER_TYPE_ALIASING, D3D12_RESOURCE_BARRIER_TYPE_UAV };
constexpr UINT D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES = 0xffffffffu;
enum D3D12_HEAP_TYPE { D3D12_HEAP_TYPE_DEFAULT = 1, D3D12_HEAP_TYPE_UPLOAD = 2 };
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_D32_FLOAT = 40 };
enum D3D_PRIMITIVE_TOPOLOGY {
    D3D_PRIMITIVE_TOPOLOGY_UNDEFINED = 0,
    D3D_PRIMITIVE_TOPOLOGY_POINTLIST = 1,
    D3D_PRIMITIVE_TOPOLOGY_LINELIST = 2,
    D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST = 4,
    D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP = 5,
};
typedef D3D_PRIMITIVE_TOPOLOGY D3D12_PRIMITIVE_TOPOLOGY;   // (as d3d12.h)
struct D3D12_CPU_DESCRIPTOR_HANDLE { SIZE_T ptr; };
struct D3D12_GPU_DESCRIPTOR_HANDLE { UINT64 ptr; };
struct D3D12_VIEWPORT { float TopLeftX, TopLeftY, Width, Height, MinDepth, MaxDepth; };
struct D3D12_RECT { LONG left, top, right, bottom; };
struct D3D12_RESOURCE_DESC { int unused; };
typedef UINT64 D3D12_GPU_VIRTUAL_ADDRESS;
struct D3D12_WRITEBUFFERIMMEDIATE_PARAMETER {
    D3D12_GPU_VIRTUAL_ADDRESS Dest;
    UINT Value;
};
enum D3D12_WRITEBUFFERIMMEDIATE_MODE { D3D12_WRITEBUFFERIMMEDIATE_MODE_DEFAULT = 0 };
struct ID3D12Resource;
struct D3D12_RESOURCE_TRANSITION_BARRIER {
    ID3D12Resource* pResource;
    UINT Subresource;
    D3D12_RESOURCE_STATES StateBefore, StateAfter;
};
struct D3D12_RESOURCE_UAV_BARRIER { ID3D12Resource* pResource; };
struct D3D12_RESOURCE_BARRIER {   // (a union in d3d12.h)
    D3D12_RESOURCE_BARRIER_TYPE Type;
    int Flags;
    D3D12_RESOURCE_TRANSITION_BARRIER Transition;
    D3D12_RESOURCE_UAV_BARRIER UAV;
};

@shader_consts@
@draw_consts@

#define U(x) ((unsigned long long)(x))

// ---------------------------------------------------------------- the model's GPU objects (what its command list does: below)
enum Who : int { kNobody = -3, kMixed = -2, kTemplate = -1 };   // (who wrote a word last; >= 0: a member, or a culling dispatch)
struct Access {   // (a use of a buffer that no barrier has ordered yet)
    uint64_t lo, hi;
    bool write, atomic, uav;
    uint64_t op;
};
struct ID3D12Resource {
    std::string what;
    uint64_t bytes = 0;
    bool upload = false, texture = false;   // (texture: a target's or a texture's, whose states target_level_state keeps)
    std::vector<uint32_t> w;                // (its first 32 KB: the words the model follows)
    std::vector<int> who;
    D3D12_RESOURCE_STATES gpu = D3D12_RESOURCE_STATE_COMMON;      // (on the open list; a take's view of it counted as a use)
    D3D12_RESOURCE_STATES strict = D3D12_RESOURCE_STATE_COMMON;   // (on the open list, GPU work's uses only)
    int marked = -1;                        // (the event whose take marked it UNORDERED_ACCESS before GPU work on the list used it)
    const char* marked_by = "";             // (what that event was)
    std::vector<Access> pending;
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;       // (its index + 1 above 32 bits)
    D3D12_GPU_VIRTUAL_ADDRESS GetGPUVirtualAddress() const { return va; }
};
enum PipeKind { kNoKind, kTaskStage, kMeshStage, kMeshDraw, kCulling };
struct ID3D12PipelineState { int kind = kNoKind; };
struct ID3D12RootSignature { int id = 0; };
struct ID3D12CommandSignature { int id = 0; };
struct ID3D12DescriptorHeap { int id = 0; };
template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    void reset() { p = nullptr; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
enum ModelWork { kOpDraw, kOpDispatch, kOpMarker, kOpAlone };
struct ID3D12GraphicsCommandList {
    uint64_t number = 0;   // (flushes as it opened)
    bool closed = false, has_copy = false, heaps_set = false, om_set = false, vp_set = false, sc_set = false;
    bool blend_set = false, stencil_set = false;
    ID3D12DescriptorHeap* heaps[2]{};
    ID3D12RootSignature* compute_root = nullptr;
    ID3D12RootSignature* graphics_root = nullptr;
    ID3D12PipelineState* pso = nullptr;
    D3D_PRIMITIVE_TOPOLOGY topology = D3D_PRIMITIVE_TOPOLOGY_UNDEFINED;
    uint32_t compute_push[kPushWords]{}, graphics_push[kPushWords]{};
    uint32_t compute_rt[kRuntimeWords]{}, graphics_rt[kRuntimeWords]{};
    D3D12_GPU_DESCRIPTOR_HANDLE compute_tables[16]{}, graphics_tables[16]{};
    UINT om_nrt = 0;
    D3D12_CPU_DESCRIPTOR_HANDLE om_rtv[8]{}, om_dsv{};
    bool om_has_dsv = false;
    D3D12_VIEWPORT vp[16]{};
    D3D12_RECT sc[16]{};
    float blend[4]{};
    UINT stencil = 0;
    void ResourceBarrier(UINT n, const D3D12_RESOURCE_BARRIER* b);
    void CopyBufferRegion(ID3D12Resource* dst, UINT64 dst_at, ID3D12Resource* src, UINT64 src_at, UINT64 n);
    void WriteBufferImmediate(UINT n, const D3D12_WRITEBUFFERIMMEDIATE_PARAMETER* w, const D3D12_WRITEBUFFERIMMEDIATE_MODE* modes);
    void SetPipelineState(ID3D12PipelineState* p);
    void SetComputeRootSignature(ID3D12RootSignature* r);
    void SetGraphicsRootSignature(ID3D12RootSignature* r);
    void SetComputeRoot32BitConstants(UINT param, UINT n, const void* data, UINT at);
    void SetGraphicsRoot32BitConstants(UINT param, UINT n, const void* data, UINT at);
    void SetComputeRootDescriptorTable(UINT param, D3D12_GPU_DESCRIPTOR_HANDLE h);
    void SetGraphicsRootDescriptorTable(UINT param, D3D12_GPU_DESCRIPTOR_HANDLE h);
    void SetDescriptorHeaps(UINT n, ID3D12DescriptorHeap* const* h);
    void ExecuteIndirect(ID3D12CommandSignature* sig, UINT most, ID3D12Resource* args, UINT64 at, ID3D12Resource* count, UINT64 count_at);
    void Dispatch(UINT x, UINT y, UINT z);
    void IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY t);
    void OMSetRenderTargets(UINT n, const D3D12_CPU_DESCRIPTOR_HANDLE* rtv, int single, const D3D12_CPU_DESCRIPTOR_HANDLE* dsv);
    void RSSetViewports(UINT n, const D3D12_VIEWPORT* v);
    void RSSetScissorRects(UINT n, const D3D12_RECT* r);
    void OMSetBlendFactor(const float c[4]);
    void OMSetStencilRef(UINT s);
    void Model(ModelWork what, int event);   // (the stream's own work, which the cut code does not record)
};

// ---------------------------------------------------------------- what the cut code calls
[[noreturn]] void fail(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
using ID3D12GraphicsCommandList6 = ID3D12GraphicsCommandList;   // (WriteBufferImmediate: the list's own here)
ID3D12GraphicsCommandList6* list6(ID3D12GraphicsCommandList* l) { return l; }
ID3D12GraphicsCommandList* cmd();
ID3D12GraphicsCommandList* cmd_open();
uint64_t cmd_flush();
void gpu_wait(uint64_t, bool = false) {}
extern bool mesh_batch_pending;
void mesh_batch_emit();
void logf(const char*, ...) {}
@env@
int64_t work_clock() { return 0; }
enum Work { kWorkRingWait };
void work_add(Work, int64_t, int64_t = 0) {}
enum BarrierKind { kBarrierBuffer, kBarrierGeoStorage, kBarrierTexture, kBarrierGameUav, kBarrierUav, kBarrierKinds };
int64_t st_barriers[kBarrierKinds];
void count_barriers(BarrierKind kind, int64_t n) { st_barriers[kind] += n; }
std::string* dlog = nullptr;
int markers = 0;
bool diag_aside(const char*) { return false; }
void diag_aside_end() {}
void diag_mesh_step(ID3D12GraphicsCommandList*, uint64_t, const char*) {}
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;

@views@

// (the model's, which the device's stand-ins below keep)
ID3D12Resource* new_res(const char* what, uint64_t bytes, bool upload, bool texture);
ID3D12GraphicsCommandList* open_list = nullptr;
std::vector<int> waiting;                          // (the members joined and not drawn, in the stream's order)
std::map<uint64_t, ID3D12Resource*> views_made;    // (whole_view's: a pointer's heap index -> the buffer it reaches)
ID3D12Resource* records_res[16]{};                 // (slot k's records, as batch_slot made them)
ID3D12Resource* payload_res = nullptr;             // (the batch's payload buffer)
int records_made = 0, slot_limit = 16, payload_makes = 0;
uint64_t payload_size = 0;
struct Span {
    uint64_t lo, hi;
    int tag;
};
std::vector<Span> payload_spans;                   // (who wrote each part of the payload buffer last)

/// (the device) A buffer the model follows. The "slots" run makes no records past slot 2
bool make_buffer(Ref<ID3D12Resource>& out, uint64_t bytes, D3D12_HEAP_TYPE type, const char* what) {
    const bool records = std::strstr(what, "a mesh batch's records") != nullptr;
    const bool payloads = std::strstr(what, "a mesh batch's payloads") != nullptr;
    if (records && records_made >= slot_limit) {
        out.reset();
        return false;
    }
    if (payloads && out.get()) {   // (made again larger: once the GPU is past the old one, and nothing waits to read it)
        if (open_list) fail("the payload buffer made again with a list open that holds the old one");
        if (!waiting.empty()) fail("the payload buffer made again while member %d waits to read the old one", waiting.front());
    }
    out.p = new_res(what, bytes, type == D3D12_HEAP_TYPE_UPLOAD, false);
    if (records) records_res[records_made++] = out.p;
    if (payloads) payload_res = out.p, payload_size = bytes, payload_makes++, payload_spans.clear();
    return true;
}

/// (the device) A raw view of a whole buffer at a reserved heap slot: what a pointer with that heap index reaches
void whole_view(ID3D12Resource* r, uint64_t bytes, uint64_t slot) {
    if (slot < kBatchViews || slot >= kReservedViews) fail("a whole view at heap slot %llu: not one of the batches'", U(slot));
    if (!r || r->bytes != bytes) fail("a whole view at heap slot %llu: not of its whole buffer", U(slot));
    views_made[slot] = r;
}

@counters@
@ends@
std::atomic<int64_t> st_drawn{0}, st_mesh_fallback{0}, st_other{0};
const char* left_why = nullptr;
bool left(std::atomic<int64_t>& counter, const char* why) {
    counter++;
    left_why = why;
    return false;
}

@buffer@

// (d3d_shader.h's: what the cut code reads of a program, its stages and its mesh stages, and whether one writes memory)
struct Descriptor { bool is_written = false; };
struct StageInfo {
    bool stores_global_memory = false;
    std::vector<Descriptor> storage_buffers_descriptors, image_buffer_descriptors, image_descriptors;
};
struct Stage { StageInfo info; };
struct Program {
    std::vector<Stage> stages, mesh_cs;
    std::vector<Stage> search, mesh_cs_search;   // (RX_D3D12_GP_TABLE=4's S)
    bool search_failed = false;
    bool mesh = false, mesh_task = false;
    uint32_t mesh_task_threads = 1, mesh_payload_words = 0;
    uint64_t key = 0;
};
// (d3d_draw.cpp's: a pipeline, made; the model's are made when asked for)
struct Pipe { Ref<ID3D12PipelineState> pso; };
void pipe_wait(const Pipe&) {}
@tables@

struct SamplerTables { uint64_t resets = 0; } samplers;   // (the sampler heaps gone round: take_all takes again)
Ref<ID3D12DescriptorHeap> view_heap;
ID3D12DescriptorHeap* samp_heap = nullptr;
UINT view_step = 32, samp_step = 32;
D3D12_GPU_DESCRIPTOR_HANDLE view_gpu{0x7000000000ull}, samp_gpu{0x7100000000ull};
Ref<ID3D12RootSignature> root_graphics, root_compute;
@view_gpu_at@

// (d3d_shader.cpp's: RX_D3D12_GP_TABLE. 0, the search, but in the gp4 run: 4, a batch's members drawn with S's pipelines
// when one searches. =3's bit is not modelled (the members' push blocks stay as they were made): its rule is the same, and
// tests/test_d3d12_gp_table_rule.py has the rule)
int gp_mode = 0;
int gp_table_mode() { return gp_mode; }
// (mesh_batch_emit looks again at its members' clean live copies: none kept here, as the members' push blocks are made by
// mesh_one_part; tests/test_d3d12_mesh_batch_gp.py has that look)
struct ListSwitches {
    int gp_draws = 0;
};
const ListSwitches& list_switches() {
    static const ListSwitches w;
    return w;
}
struct LiveRange {
    uint64_t lo = 0, hi = 0;
    bool dirty = false;
};
struct NoLiveCopies {
    LiveRange* holding(uint64_t, uint64_t) { return nullptr; }
} live;

@gp@
@split@

@set_tables@

// (d3d_internal.h's Target: what the cut code reads of it, and the model's)
struct Target {
    Ref<ID3D12Resource> res;
    std::vector<D3D12_RESOURCE_STATES> level_states;
    bool drawn = false, e5 = false, depth = false, stencil = false;
    int id = 0;                                 // (the model's: made again, another)
    D3D12_CPU_DESCRIPTOR_HANDLE view{}, ro{};   // (its view, and a depth target's read-only one)
    uint32_t width = 0, height = 0;
};
@depth_sampled@
@attachment@
void dump_note(const Target*) {}
D3D12_RESOURCE_DESC desc_of(ID3D12Resource*) { return {}; }
uint32_t res_layers(const D3D12_RESOURCE_DESC&) { return 1; }
void target_rendered(Target*) {}
@target_level_state@
@target_level_is@
D3D12_CPU_DESCRIPTOR_HANDLE depth_view_read_only(const Attachment& a) { return a.t ? a.t->ro : D3D12_CPU_DESCRIPTOR_HANDLE{0}; }
// (the RTV and DSV heaps: a slot given back is taken again first, and each slot taken counts a change)
struct ViewHeap {
    SIZE_T base = 0, next = 0;
    std::vector<SIZE_T> free_slots;
    uint64_t changes = 0;
    std::map<SIZE_T, int> holds;   // (the model's: the target each slot holds a view of, -1 none)
    D3D12_CPU_DESCRIPTOR_HANDLE alloc(int target) {
        SIZE_T p = base + 32 * next;
        if (!free_slots.empty()) p = free_slots.back(), free_slots.pop_back();
        else next++;
        changes++;
        holds[p] = target;
        return {p};
    }
    void release(D3D12_CPU_DESCRIPTOR_HANDLE h) {
        holds[h.ptr] = -1;
        free_slots.push_back(h.ptr);
    }
};
ViewHeap rtv_heap{0x100000}, dsv_heap{0x200000};
D3D12_CPU_DESCRIPTOR_HANDLE null_rtv{0xF000};
// (what bind_targets reads of a draw's state: State's fields of those names)
struct State {
    float viewport[16][4]{};
    float depth_near = 0.0f, depth_far = 1.0f;
    int32_t scissor[4]{};
    uint32_t stencil_ref[2]{};
    float blend_color[4]{};
};

@targets@

@list_copied@

@ring@

@fallback@
@template@;
@immediates@

@compute_runtime@

struct MeshArgs {   // (d3d_draw.h's: an indirect draw's arguments, where the guest has them)
    int kind = 0;
    uint64_t indirect = 0;
};
// (the model's) An indirect draw's {count, first}, as a culling dispatch wrote them: in its pool opened in place, or in a live
// copy of that range in VRAM
struct ArgSlot {
    ID3D12Resource* pool = nullptr;
    uint64_t off = 0, addr = 0;
    bool live = false;
    ID3D12Resource* at = nullptr;   // (where the GPU wrote them: the pool, or the live copy)
    uint64_t at_off = 0;
    uint32_t count = 0, first = 0;
    int by = kNobody;
};
std::vector<ArgSlot> arg_slots;
/// (d3d_draw.cpp's) Where the GPU reads guest memory [addr, addr + n): the live copy that holds it, else where it was given
void live_source(uint64_t addr, uint64_t n, ID3D12Resource** src, uint64_t* off) {
    for (auto it = arg_slots.rbegin(); it != arg_slots.rend(); ++it)
        if (it->addr == addr) {
            if (it->live) *src = it->at, *off = it->at_off;
            return;
        }
}

@batch@

bool mesh_batch_pending = false;

@emit@

// ---------------------------------------------------------------- the model
const char* mode_name = "model";
std::mt19937_64 rng;
uint32_t rnd(uint32_t n) { return n ? (uint32_t)(rng() % n) : 0; }
int now_event = -1, next_event = 0;
bool in_emit = false, in_join = false, split_on = true, serial_on = false, env_mode = false;
uint64_t op_now = 0, signaled = 0;
int emit_barriers = 0, expect_end = -1, force_most = -1;
uint32_t model_most_now = 0;
uint64_t model_used = 0;   // (the payload bytes the model's batch took: its parts packed at 256 bytes)
std::vector<std::unique_ptr<ID3D12Resource>> resources;
std::vector<std::unique_ptr<ID3D12GraphicsCommandList>> lists;
ID3D12Resource* geometry_now = nullptr;   // (what the stream's next draw reads as geometry)
ID3D12Resource* storage_now = nullptr;    // (what its next draw or dispatch reads through a storage view)
const std::vector<ArgSlot>* culling = nullptr;   // (what the culling dispatch recorded next writes)
int64_t strict_later = 0, strict_own = 0, strict_other = 0;
char strict_first[256] = "";   // (the first of those in a batch whose view the work that recorded it took)
const char* now_what = "";     // (the event being played: whose take a view is)
const char* const end_names[] = {"other work", "other targets", "full", "no room in the payload buffer"};

void fail(const char* fmt, ...) {
    std::printf("FAIL: ");
    va_list a;
    va_start(a, fmt);
    std::vprintf(fmt, a);
    va_end(a);
    std::printf(" (%s run, event %d)\n", mode_name, now_event);
    std::fflush(stdout);
    std::exit(1);
}

ID3D12Resource* new_res(const char* what, uint64_t bytes, bool upload, bool texture) {
    auto r = std::make_unique<ID3D12Resource>();
    r->what = what, r->bytes = bytes, r->upload = upload, r->texture = texture;
    const size_t words = texture ? 0 : (size_t)(std::min<uint64_t>(bytes, 32768) / 4);
    r->w.assign(words, 0), r->who.assign(words, kNobody);
    r->va = (D3D12_GPU_VIRTUAL_ADDRESS)(resources.size() + 1) << 32;
    resources.push_back(std::move(r));
    return resources.back().get();
}

const char* state_name(int s) {
    switch (s) {
    case D3D12_RESOURCE_STATE_COMMON: return "COMMON";
    case D3D12_RESOURCE_STATE_UNORDERED_ACCESS: return "UNORDERED_ACCESS";
    case D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT: return "INDIRECT_ARGUMENT";
    case D3D12_RESOURCE_STATE_COPY_DEST: return "COPY_DEST";
    case D3D12_RESOURCE_STATE_COPY_SOURCE: return "COPY_SOURCE";
    case D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER | D3D12_RESOURCE_STATE_INDEX_BUFFER: return "VERTEX_AND_CONSTANT_BUFFER | INDEX_BUFFER";
    }
    return "another state";
}

// (a mesh program: its draw's pipelines, plain and with its depth read-only, and its task and mesh stages')
struct Prog {
    Program p;
    bool writes = false;
    int weight = 0;
    D3D_PRIMITIVE_TOPOLOGY topology = D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST;
    ID3D12PipelineState draw[2], stage[2];
    ID3D12PipelineState* cs[2]{};
    // (RX_D3D12_GP_TABLE=4: S's pipelines for its draw, plain and read-only, and for its task and mesh stages, where it has
    // them: where S's code is T's it has none)
    bool s_draw = false, s_stages = false;
    ID3D12PipelineState draw_s[2], stage_s[2];
    Pipe draw_pipe_s[2], stage_pipe_s[2];
};
Prog progs[12];

// (a mesh draw as the model plays it: what its stages and its draw must find, and how far it got)
struct Member {
    int tag = -1;
    Prog* prog = nullptr;
    bool indirect = false, task = false;
    uint32_t groups = 0, tasks = 0, written = 0, mesh = 0, starts = 0;   // (its task workgroups, those that write a payload, its mesh ones)
    int count_by = kNobody;                   // (an indirect draw's: the culling dispatch that wrote its count)
    ID3D12Resource* args = nullptr;           // (an indirect draw's {count, first}: where the GPU wrote them)
    uint64_t arg_off = 0, need = 0;           // (need: its part of the payload buffer, as the model counts it)
    ID3D12Resource* storage = nullptr;        // (a pool its take made a storage view of)
    ID3D12PipelineState* pso = nullptr;
    ID3D12PipelineState* cs[2]{};
    bool search = false;                      // (RX_D3D12_GP_TABLE=4: its own rule says it searches)
    ID3D12PipelineState* pso_s = nullptr;     // (and S's pipelines mesh_one asked for: none where it has no S)
    ID3D12PipelineState* cs_s[2]{};
    D3D_PRIMITIVE_TOPOLOGY topology{};
    Tables ct[2], gt[2];
    UINT64 samp_base = 0;
    ID3D12DescriptorHeap* samp_heap = nullptr;
    uint32_t push[kPushWords]{};
    UINT nrt = 0;
    SIZE_T rtv[8]{};
    int rtv_holds[8]{};
    Target* ct_t[8]{};
    uint32_t ct_level[8]{};
    Target* ds = nullptr;
    uint32_t ds_level = 0;
    bool ds_ro = false;
    SIZE_T dsv = 0;
    int dsv_holds = -1;
    D3D12_VIEWPORT vp0{};
    D3D12_RECT sc0{};
    float blend[4]{};
    UINT stencil = 0;
    bool ready = false, joined = false, refused = false;
    uint32_t slot = 0;
    uint64_t off = 0, list = 0, drawn_list = ~0ull, draw_at = ~0ull;
    int step = 0;           // (1 its header set, 2 its task stage run, 3 its mesh stage, 4 its arguments copied, 5 drawn)
    unsigned header = 0;    // (its header's words written since it joined, a bit each)
    bool ordered = false;   // (a UAV barrier since its task stage)
};
std::map<int, Member> members;
Member* cur = nullptr;   // (the mesh draw mesh_one_part plays)

struct Counts {
    int64_t batches = 0, batched = 0, ends[kBatchEnds]{}, alone_writes = 0, alone_states = 0, refused = 0, alone = 0, mesh = 0;
    int64_t largest = 0, task_members = 0, indirect_task_members = 0, split_after = 0, nosplit_after = 0;
    int64_t search_batches = 0, searching = 0, searching_others = 0;   // (RX_D3D12_GP_TABLE=4: batches that search, members on S)
} model;

Target targets[9];   // (0 to 5 colour, 6 to 8 depth)
struct TargetSet {
    int ct[2];
    UINT nct;
    int ds;
};
const TargetSet kSets[4] = {{{0, 1}, 2, 6}, {{2, -1}, 1, 7}, {{3, 4}, 2, -1}, {{5, -1}, 1, 8}};
const uint32_t kTargetW[9] = {640, 640, 320, 1280, 1280, 256, 640, 320, 256};
const uint32_t kTargetH[9] = {360, 360, 180, 720, 720, 256, 360, 180, 256};
ID3D12Resource* pools[4];   // (pools opened in place: {count, first} at [0, 4096), geometry at 4096, storage at 4352)
ID3D12Resource* live_buf = nullptr;
ID3D12Resource* texture_res = nullptr;
ID3D12Resource* upload_res = nullptr;
ID3D12DescriptorHeap heap_views{1}, samp_heaps[2] = {{2}, {3}};
ID3D12RootSignature root_g{1}, root_c{2};
ID3D12CommandSignature sig_dispatch{1}, sig_draw{2};
ID3D12PipelineState cull_pso{kCulling};

// ---------------------------------------------------------------- the GPU's part: states, uses, data
void state_use(ID3D12Resource* r, D3D12_RESOURCE_STATES need, const char* what) {
    if (r->texture || r->upload) return;
    if (r->gpu == D3D12_RESOURCE_STATE_COMMON) r->gpu = need;   // (a buffer's first use on a list promotes it)
    else if ((r->gpu & need) != need)
        fail("%s: %s used as %s while it is in %s", what, r->what.c_str(), state_name(need), state_name(r->gpu));
    if (r->strict == D3D12_RESOURCE_STATE_COMMON) r->strict = need;
}

void access(ID3D12Resource* r, uint64_t lo, uint64_t hi, bool write, bool atomic, D3D12_RESOURCE_STATES need, const char* what) {
    if (!r) fail("%s: no buffer", what);
    if (r->texture) return;
    if (hi > r->bytes) fail("%s: [%#llx, %#llx) of %s, past its %llu bytes", what, U(lo), U(hi), r->what.c_str(), U(r->bytes));
    if (r->upload) {
        if (write || need != D3D12_RESOURCE_STATE_COPY_SOURCE) fail("%s: %s used other than as a copy's source", what, r->what.c_str());
        return;
    }
    state_use(r, need, what);
    for (const Access& a : r->pending)
        if (a.op != op_now && a.lo < hi && lo < a.hi && (write || a.write) && !(atomic && a.atomic))
            fail("%s %s [%#llx, %#llx) of %s, which GPU work recorded before it %s, with no barrier between", what,
                 write ? "writes" : "reads", U(lo), U(hi), r->what.c_str(), a.write ? "wrote" : "read");
    r->pending.push_back({lo, hi, write, atomic, need == D3D12_RESOURCE_STATE_UNORDERED_ACCESS, op_now});
}

/// A take made a storage view of r on the open list (buffer_use_now marked it UNORDERED_ACCESS): the GPU work that binds the
/// view uses it so, which the model counts from now, as the source does
void viewed(ID3D12Resource* r) {
    if (r->strict == D3D12_RESOURCE_STATE_COMMON && r->marked < 0) r->marked = now_event, r->marked_by = now_what;
    if (r->gpu == D3D12_RESOURCE_STATE_COMMON) r->gpu = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
}

uint32_t word_at(const ID3D12Resource* r, uint64_t byte, int* who) {
    const size_t i = (size_t)(byte / 4);
    if (i >= r->w.size()) {
        *who = kNobody;
        return 0;
    }
    *who = r->who[i];
    return r->w[i];
}

void word_add(ID3D12Resource* r, uint64_t byte, uint32_t v, int tag) {   // (an atomic add by member tag)
    const size_t i = (size_t)(byte / 4);
    if (i >= r->w.size()) return;
    r->w[i] += v;
    r->who[i] = r->who[i] == kTemplate || r->who[i] == tag ? tag : kMixed;
}

void payload_wrote(uint64_t lo, uint64_t hi, int tag) {
    payload_spans.erase(std::remove_if(payload_spans.begin(), payload_spans.end(), [&](const Span& s) { return s.lo < hi && lo < s.hi; }),
                        payload_spans.end());
    payload_spans.push_back({lo, hi, tag});
}

void payload_read(uint64_t lo, uint64_t hi, int tag) {
    for (const Span& s : payload_spans)
        if (s.tag == tag && s.lo <= lo && hi <= s.hi) return;
    fail("member %d's mesh stage reads [%#llx, %#llx) of the payload buffer, which its task stage did not write last", tag, U(lo), U(hi));
}

ID3D12Resource* reached(const uint32_t* push, uint32_t at, uint64_t* low) {   // (a push block's pointer: heap index, offset)
    uint64_t v;
    std::memcpy(&v, reinterpret_cast<const uint8_t*>(push) + at, 8);
    *low = v & 0xffffffffull;
    const auto it = views_made.find(v >> 32);
    return it == views_made.end() ? nullptr : it->second;
}

void tables_check(const D3D12_GPU_DESCRIPTOR_HANDLE* got, const Tables& t, const Member& m, const char* what) {
    for (UINT c = 0; c < 3; c++)
        if (got[c].ptr != view_gpu_at(t.first + c).ptr) fail("member %d's %s: its descriptor table %u is not the one it took", m.tag, what, c);
    if (got[3].ptr != m.samp_base + (UINT64)t.samplers * samp_step)
        fail("member %d's %s: its sampler table is not the one it took, in the heap it took it from", m.tag, what);
}

bool level_in(const Target* t, uint32_t level, D3D12_RESOURCE_STATES s) {
    if (!t->res || t->level_states.empty()) return true;
    return t->level_states[std::min<size_t>(level, t->level_states.size() - 1)] == s;
}

int records_slot(const ID3D12Resource* r) {
    for (int k = 0; k < records_made; k++)
        if (records_res[k] == r) return k;
    return -1;
}

Member* waiting_at(int slot, int step) {
    for (int t : waiting) {
        Member& m = members[t];
        if ((int)m.slot == slot && m.step == step) return &m;
    }
    return nullptr;
}

void culling_run() {   // (its {count, first} written for the indirect draws to come)
    if (!culling) fail("a culling dispatch with nothing to write");
    for (const ArgSlot& a : *culling) {
        access(a.at, a.at_off, a.at_off + 8, true, false, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, "a culling dispatch");
        const size_t i = (size_t)(a.at_off / 4);
        a.at->w[i] = a.count, a.at->who[i] = a.by;
        a.at->w[i + 1] = a.first, a.at->who[i + 1] = a.by;
    }
}

/// A member's task or mesh stage, x workgroups (who_x: who wrote that count, for an indirect one)
void stage_run(ID3D12GraphicsCommandList* l, uint32_t x, uint32_t y, uint32_t z, int who_x) {
    using namespace Shader::Backend::SPIRV;
    constexpr D3D12_RESOURCE_STATES kUav = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
    if (!in_emit) fail("a task or mesh stage recorded outside mesh_batch_emit");
    const ID3D12PipelineState* ps = l->pso;
    if (!ps || (ps->kind != kTaskStage && ps->kind != kMeshStage)) fail("a dispatch with no mesh draw's stage bound");
    const int tag = (int)l->compute_push[22];
    const auto it = members.find(tag);
    if (it == members.end() || !it->second.joined || l->compute_push[23] != ~(uint32_t)tag) fail("a stage with no member's push block");
    Member& m = it->second;
    const bool task = ps->kind == kTaskStage;
    const char* what = task ? "task stage" : "mesh stage";
    const int k = task || !m.task ? 0 : 1;
    if (ps != m.cs[k]) fail("member %d's %s runs another program's pipeline", tag, what);
    if (l->compute_root != root_compute.get()) fail("member %d's %s with no compute root signature", tag, what);
    if (!l->heaps_set || l->heaps[0] != view_heap.get() || l->heaps[1] != m.samp_heap)
        fail("member %d's %s: not the descriptor heaps it took its tables from", tag, what);
    if (std::memcmp(l->compute_push, m.push, sizeof m.push)) fail("member %d's %s: not its push block", tag, what);
    tables_check(l->compute_tables + 2, m.ct[k], m, what);
    if (y != 1 || z != 1) fail("member %d's %s runs %u x %u x %u workgroups", tag, what, x, y, z);
    uint64_t rec_lo = 0, pay_lo = 0;
    ID3D12Resource* rec = reached(m.push, MESH_FALLBACK_RECORDS_PUSH_OFFSET, &rec_lo);
    ID3D12Resource* pay = reached(m.push, MESH_FALLBACK_PAYLOAD_PUSH_OFFSET, &pay_lo);
    if (!rec || rec != records_res[m.slot] || rec_lo) fail("member %d's %s: its records pointer reaches no records of its slot", tag, what);
    state_use(rec, kUav, what);
    const uint64_t words = m.prog->p.mesh_payload_words;
    const uint64_t map_hi = pay_lo + 4ull * m.mesh, part_lo = pay_lo + 4ull * MESH_FALLBACK_CAPACITY;
    const uint64_t part_hi = part_lo + 4ull * m.written * words;
    if (m.task) {
        if (!pay || pay != payload_res) fail("member %d's %s: its payload pointer reaches no payload buffer", tag, what);
        state_use(pay, kUav, what);
        if (part_hi > pay->bytes || pay_lo + m.need > pay->bytes)
            fail("member %d's payloads [%#llx, %#llx) run past the payload buffer's %llu bytes", tag, U(pay_lo), U(pay_lo + m.need), U(pay->bytes));
    }
    if (task) {
        if (m.step != 1) fail(m.step ? "member %d's task stage ran again" : "member %d's task stage ran before its header was set", tag);
        if (x != m.tasks) fail("member %d's task stage runs %u workgroups, not %u", tag, x, m.tasks);
        if (m.indirect && x && who_x != m.count_by) fail("member %d's task stage: its count is not the one culling dispatch %d wrote", tag, m.count_by);
        access(rec, MESH_FALLBACK_DISPATCH_WORD * 4, MESH_FALLBACK_DISPATCH_WORD * 4 + 4, true, true, kUav, "a task stage");
        if (m.mesh) {
            word_add(rec, MESH_FALLBACK_DISPATCH_WORD * 4, m.mesh, tag);
            access(pay, pay_lo, map_hi, true, false, kUav, "a task stage's map");
            payload_wrote(pay_lo, map_hi, tag);
        }
        if (part_hi > part_lo) {
            access(pay, part_lo, part_hi, true, false, kUav, "a task stage's payloads");
            payload_wrote(part_lo, part_hi, tag);
        }
        m.step = 2, m.ordered = false;
        return;
    }
    if (m.step != (m.task ? 2 : 1))
        fail(m.step < (m.task ? 2 : 1) ? "member %d's mesh stage ran before its header was set or its task stage ran" : "member %d's mesh stage ran again", tag);
    if (m.task && !m.ordered) fail("member %d's mesh stage: no UAV barrier since its task stage wrote its payloads", tag);
    if (x != m.mesh) fail("member %d's mesh stage runs %u workgroups, not %u", tag, x, m.mesh);
    if (x && m.task && who_x != tag) fail("member %d's mesh stage: its count is not the one its task stage counted", tag);
    if (x && !m.task && m.indirect && who_x != m.count_by) fail("member %d's mesh stage: its count is not the one culling dispatch %d wrote", tag, m.count_by);
    if (m.task && m.mesh) access(pay, pay_lo, map_hi, false, false, kUav, "a mesh stage's map"), payload_read(pay_lo, map_hi, tag);
    if (m.task && part_hi > part_lo) access(pay, part_lo, part_hi, false, false, kUav, "a mesh stage's payloads"), payload_read(part_lo, part_hi, tag);
    if (m.storage) access(m.storage, 4352, 4608, false, false, kUav, "a mesh stage's storage view");
    if (m.mesh) {
        access(rec, MESH_FALLBACK_DRAW_WORD * 4, MESH_FALLBACK_DRAW_WORD * 4 + 4, true, true, kUav, "a mesh stage");
        access(rec, MESH_FALLBACK_ALLOC_WORD * 4, MESH_FALLBACK_ALLOC_WORD * 4 + 4, true, true, kUav, "a mesh stage");
        access(rec, MESH_FALLBACK_HEADER_WORDS * 4, MESH_FALLBACK_HEADER_WORDS * 4 + 192ull * m.mesh, true, false, kUav, "a mesh stage's records");
        word_add(rec, MESH_FALLBACK_DRAW_WORD * 4, 3 * m.mesh, tag), word_add(rec, MESH_FALLBACK_ALLOC_WORD * 4, 3 * m.mesh, tag);
    }
    m.step = 3;
}

/// A member's draw, its arguments at `at` of the ring
void draw_run(ID3D12GraphicsCommandList* l, uint64_t at) {
    using namespace Shader::Backend::SPIRV;
    if (!in_emit) fail("a mesh batch's draw recorded outside mesh_batch_emit");
    if (!l->pso || l->pso->kind != kMeshDraw) fail("a mesh draw's draw with no mesh draw's pipeline bound");
    const int tag = (int)l->graphics_push[22];
    const auto it = members.find(tag);
    if (it == members.end() || !it->second.joined || l->graphics_push[23] != ~(uint32_t)tag) fail("a draw with no member's push block");
    Member& m = it->second;
    if (waiting.empty() || waiting.front() != tag) fail("member %d drawn out of the stream's order (member %d is next)", tag, waiting.empty() ? -1 : waiting.front());
    if (m.step != 4)
        fail(m.step < 3 ? "member %d drawn before its mesh stage ran" : "member %d drawn before its draw's arguments were copied out of its header", tag);
    if (at != m.draw_at) fail("member %d's draw reads its arguments at %#llx; they were copied to %#llx", tag, U(at), U(m.draw_at));
    if (flushes != m.list) fail("member %d drawn on list %llu: it joined on list %llu, whose rings hold its tables", tag, U(flushes), U(m.list));
    if (l->graphics_root != root_graphics.get()) fail("member %d drawn with no graphics root signature", tag);
    if (!l->heaps_set || l->heaps[0] != view_heap.get() || l->heaps[1] != m.samp_heap)
        fail("member %d drawn without the descriptor heaps it took its tables from", tag);
    if (l->pso != m.pso) fail("member %d drawn with another draw's pipeline", tag);
    if (l->topology != m.topology) fail("member %d drawn with another draw's topology", tag);
    if (std::memcmp(l->graphics_push, m.push, sizeof m.push)) fail("member %d drawn with another push block", tag);
    dxil_spirv_vertex_runtime_data rt;
    std::memcpy(&rt, l->graphics_rt, sizeof rt);
    if (rt.viewport_width != m.vp0.Width || rt.viewport_height != m.vp0.Height)
        fail("member %d's runtime data: a viewport of %g x %g, not its %g x %g", tag, rt.viewport_width, rt.viewport_height, m.vp0.Width, m.vp0.Height);
    tables_check(l->graphics_tables + 2, m.gt[0], m, "draw's vertex stage");
    tables_check(l->graphics_tables + 6, m.gt[1], m, "draw's fragment stage");
    if (!l->om_set || l->om_nrt != m.nrt) fail("member %d drawn into %u colour targets, not its %u", tag, l->om_nrt, m.nrt);
    for (UINT i = 0; i < m.nrt; i++) {
        if (l->om_rtv[i].ptr != m.rtv[i]) fail("member %d drawn into another colour view at %u", tag, i);
        if (m.rtv[i] != null_rtv.ptr && rtv_heap.holds[m.rtv[i]] != m.rtv_holds[i]) fail("member %d drawn into colour view %u after its target let it go", tag, i);
        if (m.ct_t[i] && !level_in(m.ct_t[i], m.ct_level[i], D3D12_RESOURCE_STATE_RENDER_TARGET))
            fail("member %d drawn while its colour target %u is out of RENDER_TARGET", tag, i);
    }
    if (m.ds ? !l->om_has_dsv || l->om_dsv.ptr != m.dsv : l->om_has_dsv) fail("member %d drawn with another depth view", tag);
    if (m.ds && dsv_heap.holds[m.dsv] != m.dsv_holds) fail("member %d drawn with its depth view after its target let it go", tag);
    if (m.ds && !level_in(m.ds, m.ds_level, m.ds_ro ? kDepthSampled : D3D12_RESOURCE_STATE_DEPTH_WRITE))
        fail("member %d drawn while its depth target is out of the state it took", tag);
    if (!l->vp_set || std::memcmp(&l->vp[0], &m.vp0, sizeof m.vp0)) fail("member %d drawn with another viewport", tag);
    if (!l->sc_set || std::memcmp(&l->sc[0], &m.sc0, sizeof m.sc0)) fail("member %d drawn with another scissor", tag);
    if (!l->blend_set || std::memcmp(l->blend, m.blend, sizeof m.blend)) fail("member %d drawn with another blend factor", tag);
    if (!l->stencil_set || l->stencil != m.stencil) fail("member %d drawn with another stencil reference", tag);
    int who[4];
    uint32_t a[4];
    for (int i = 0; i < 4; i++) a[i] = word_at(indirect_args.get(), at + 4 * i, &who[i]);
    if (a[0] != 3 * m.mesh || a[1] != 1 || a[2] || a[3])
        fail("member %d's draw arguments are {%u, %u, %u, %u}, not {%u, 1, 0, 0}", tag, a[0], a[1], a[2], a[3], 3 * m.mesh);
    if (m.mesh && who[0] != tag) fail("member %d's draw: its vertex count is not the one its mesh stage counted", tag);
    uint64_t rec_lo = 0;
    ID3D12Resource* rec = reached(m.push, MESH_FALLBACK_RECORDS_PUSH_OFFSET, &rec_lo);
    if (!rec || rec != records_res[m.slot]) fail("member %d's draw reads no records of its slot", tag);
    state_use(rec, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, "a mesh batch's draw");
    if (m.mesh)
        access(rec, MESH_FALLBACK_HEADER_WORDS * 4, MESH_FALLBACK_HEADER_WORDS * 4 + 192ull * m.mesh, false, false,
               D3D12_RESOURCE_STATE_UNORDERED_ACCESS, "a mesh batch's draw");
    m.step = 5, m.drawn_list = flushes;
    waiting.erase(waiting.begin());
}

// ---------------------------------------------------------------- the command list
void op(ID3D12GraphicsCommandList* l, const char* what) {
    op_now++;
    if (l->closed) fail("%s recorded on list %llu after it was sent", what, U(l->number));
    if (!in_emit && !waiting.empty())
        fail("%s recorded (event %d) while member %d's draw waits in a batch: the batch was not recorded first", what, now_event, waiting.front());
}

void scramble(uint32_t* push, uint32_t* rt, D3D12_GPU_DESCRIPTOR_HANDLE* tables) {   // (root arguments another's)
    std::fill(push, push + kPushWords, 0xdeadbeefu);
    std::fill(rt, rt + kRuntimeWords, 0xdeadbeefu);
    std::fill(tables, tables + 16, D3D12_GPU_DESCRIPTOR_HANDLE{0});
}

void ID3D12GraphicsCommandList::ResourceBarrier(UINT n, const D3D12_RESOURCE_BARRIER* b) {
    op(this, "a barrier");
    if (in_emit) emit_barriers++;
    for (UINT i = 0; i < n; i++) {
        const D3D12_RESOURCE_BARRIER& x = b[i];
        if (x.Type == D3D12_RESOURCE_BARRIER_TYPE_UAV) {
            for (auto& r : resources)
                if (!x.UAV.pResource || r.get() == x.UAV.pResource)
                    r->pending.erase(std::remove_if(r->pending.begin(), r->pending.end(), [](const Access& a) { return a.uav; }), r->pending.end());
            if (!x.UAV.pResource || x.UAV.pResource == payload_res)
                for (int t : waiting)
                    if (members[t].step == 2) members[t].ordered = true;
            continue;
        }
        if (x.Type != D3D12_RESOURCE_BARRIER_TYPE_TRANSITION) fail("an aliasing barrier");
        ID3D12Resource* r = x.Transition.pResource;
        if (!r) fail("a transition of nothing");
        if (r->texture) continue;   // (a target's: target_level_state's, its states kept with it)
        const D3D12_RESOURCE_STATES before = x.Transition.StateBefore, after = x.Transition.StateAfter;
        if (before == after) fail("a transition of %s from %s to itself", r->what.c_str(), state_name(before));
        if (before != r->gpu) fail("a transition of %s from %s: it is in %s on the GPU", r->what.c_str(), state_name(before), state_name(r->gpu));
        if (before != r->strict) {   // (a take's view gave it that state; no GPU work on the list used it so yet)
            const bool own = std::find(waiting.begin(), waiting.end(), r->marked) != waiting.end();
            (!in_emit ? strict_other : own ? strict_own : strict_later)++;
            if (in_emit && !own && !strict_first[0])
                std::snprintf(strict_first, sizeof strict_first, "%s from %s to %s, the view %s (event %d) took", r->what.c_str(),
                              state_name(before), state_name(after), r->marked_by, r->marked);
        }
        r->gpu = r->strict = after;
        r->pending.clear();
    }
}

void ID3D12GraphicsCommandList::CopyBufferRegion(ID3D12Resource* dst, UINT64 dst_at, ID3D12Resource* src, UINT64 src_at, UINT64 n) {
    using namespace Shader::Backend::SPIRV;
    op(this, "a copy");
    has_copy = true;
    if (!dst || !src || !n || ((dst_at | src_at | n) & 3)) fail("a copy of %llu bytes from %#llx to %#llx: not words", U(n), U(src_at), U(dst_at));
    access(src, src_at, src_at + n, false, false, D3D12_RESOURCE_STATE_COPY_SOURCE, "a copy");
    access(dst, dst_at, dst_at + n, true, false, D3D12_RESOURCE_STATE_COPY_DEST, "a copy");
    for (uint64_t i = 0; i < n / 4; i++) {
        const size_t d = (size_t)(dst_at / 4 + i), s = (size_t)(src_at / 4 + i);
        if (d >= dst->w.size()) break;
        const bool known = s < src->w.size();
        dst->w[d] = known ? src->w[s] : 0xdeadbeefu, dst->who[d] = known ? src->who[s] : kNobody;
    }
    const int into = records_slot(dst), from = records_slot(src);
    if (src == fb.consts.get())
        fail("%s copied from the header's template: a blit each, where the words are written (WriteBufferImmediate)",
             into >= 0 ? "a header" : "an indirect draw's 1s");
    if (into >= 0) {
        fail("slot %d's records written by a copy", into);
    } else if (from >= 0) {
        if (!in_emit) fail("slot %d's records read outside mesh_batch_emit", from);
        if (dst != indirect_args.get()) fail("slot %d's records copied elsewhere than the indirect ring", from);
        if (src_at == MESH_FALLBACK_DISPATCH_WORD * 4 && n == 12) {   // (3. the mesh dispatch its task stage counted)
            Member* m = waiting_at(from, 2);
            if (!m) fail("slot %d's mesh dispatch copied out before its member's task stage ran", from);
            if (!m->ordered) fail("member %d's mesh dispatch copied out before the UAV barrier after its task stage", m->tag);
        } else if (src_at == MESH_FALLBACK_DRAW_WORD * 4 && n == 16) {   // (5. its draw's arguments)
            Member* m = waiting_at(from, 3);
            if (!m) fail("slot %d's draw arguments copied out before its member's mesh stage ran", from);
            m->step = 4, m->draw_at = dst_at;
        } else {
            fail("slot %d's records copied from %#llx, %llu bytes: neither a dispatch nor a draw", from, U(src_at), U(n));
        }
    }
}

void ID3D12GraphicsCommandList::WriteBufferImmediate(UINT n, const D3D12_WRITEBUFFERIMMEDIATE_PARAMETER* w,
                                                     const D3D12_WRITEBUFFERIMMEDIATE_MODE* modes) {
    using namespace Shader::Backend::SPIRV;
    op(this, "words written");
    has_copy = true;   // (as a copy: list_copied)
    for (UINT i = 0; i < n; i++) {
        if (modes && modes[i] != D3D12_WRITEBUFFERIMMEDIATE_MODE_DEFAULT) fail("a word written in a marker's mode");
        ID3D12Resource* r = nullptr;
        for (const auto& q : resources)
            if (q->va && q->va == (w[i].Dest & ~0xffffffffull)) r = q.get();
        const uint64_t at = w[i].Dest & 0xffffffffull;
        if (!r || r->texture || (at & 3)) fail("a word written at %#llx: in no buffer, or not a word", U(w[i].Dest));
        access(r, at, at + 4, true, false, D3D12_RESOURCE_STATE_COPY_DEST, "a word written");
        if (at / 4 < r->w.size()) r->w[at / 4] = w[i].Value, r->who[at / 4] = kTemplate;
        const int into = records_slot(r);
        if (into < 0) continue;
        // (1. a member's header, from the template)
        if (!in_emit) fail("slot %d's records written outside mesh_batch_emit", into);
        if (at >= MESH_FALLBACK_HEADER_WORDS * 4) fail("slot %d's records written past its header", into);
        if (w[i].Value != fb.consts->w[at / 4])
            fail("slot %d's header word %llu written %u, not the template's", into, U(at / 4), w[i].Value);
        Member* m = waiting_at(into, 0);
        if (!m || (m->header >> (at / 4) & 1)) fail("slot %d's header set again, or with no member of the batch at that slot", into);
        m->header |= 1u << (at / 4);
        if (m->header == (1u << MESH_FALLBACK_HEADER_WORDS) - 1) m->step = 1;
    }
}

void ID3D12GraphicsCommandList::SetPipelineState(ID3D12PipelineState* p) {
    op(this, "a pipeline");
    pso = p;
}

void ID3D12GraphicsCommandList::SetComputeRootSignature(ID3D12RootSignature* r) {
    op(this, "a root signature");
    if (compute_root != r) compute_root = r, scramble(compute_push, compute_rt, compute_tables);
}

void ID3D12GraphicsCommandList::SetGraphicsRootSignature(ID3D12RootSignature* r) {
    op(this, "a root signature");
    if (graphics_root != r) graphics_root = r, scramble(graphics_push, graphics_rt, graphics_tables);
}

void ID3D12GraphicsCommandList::SetComputeRoot32BitConstants(UINT param, UINT n, const void* data, UINT at) {
    op(this, "root constants");
    uint32_t* to = param == 0 ? compute_push : param == 1 ? compute_rt : nullptr;
    if (!to || at + n > (param ? kRuntimeWords : kPushWords)) fail("compute root constants at parameter %u: %u words at %u", param, n, at);
    std::memcpy(to + at, data, n * 4);
}

void ID3D12GraphicsCommandList::SetGraphicsRoot32BitConstants(UINT param, UINT n, const void* data, UINT at) {
    op(this, "root constants");
    uint32_t* to = param == 0 ? graphics_push : param == 1 ? graphics_rt : nullptr;
    if (!to || at + n > (param ? kRuntimeWords : kPushWords)) fail("graphics root constants at parameter %u: %u words at %u", param, n, at);
    std::memcpy(to + at, data, n * 4);
}

void ID3D12GraphicsCommandList::SetComputeRootDescriptorTable(UINT param, D3D12_GPU_DESCRIPTOR_HANDLE h) {
    op(this, "a descriptor table");
    if (param >= 16) fail("a compute descriptor table at parameter %u", param);
    compute_tables[param] = h;
}

void ID3D12GraphicsCommandList::SetGraphicsRootDescriptorTable(UINT param, D3D12_GPU_DESCRIPTOR_HANDLE h) {
    op(this, "a descriptor table");
    if (param >= 16) fail("a graphics descriptor table at parameter %u", param);
    graphics_tables[param] = h;
}

void ID3D12GraphicsCommandList::SetDescriptorHeaps(UINT n, ID3D12DescriptorHeap* const* h) {
    op(this, "the descriptor heaps");
    if (n != 2) fail("%u descriptor heaps set", n);
    heaps[0] = h[0], heaps[1] = h[1], heaps_set = true;
}

void ID3D12GraphicsCommandList::ExecuteIndirect(ID3D12CommandSignature* sig, UINT most, ID3D12Resource* args, UINT64 at,
                                                ID3D12Resource* count, UINT64) {
    op(this, "an indirect command");
    if (most != 1 || count || args != indirect_args.get()) fail("an indirect command not of one command from the ring");
    if (sig == dispatch_signature.get()) {   // (the runtime data's counts, then the dispatch's)
        access(args, at, at + 24, false, false, D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT, "an indirect dispatch");
        uint32_t a[6];
        int who[6];
        for (int i = 0; i < 6; i++) a[i] = word_at(args, at + 4 * i, &who[i]);
        if (a[0] != a[3] || a[1] != a[4] || a[2] != a[5])
            fail("an indirect dispatch whose runtime counts (%u, %u, %u) are not its own (%u, %u, %u)", a[0], a[1], a[2], a[3], a[4], a[5]);
        std::memcpy(compute_rt, a, 12);
        stage_run(this, a[3], a[4], a[5], who[3]);
    } else if (sig == draw_signature.get()) {
        access(args, at, at + 16, false, false, D3D12_RESOURCE_STATE_INDIRECT_ARGUMENT, "a mesh batch's draw");
        draw_run(this, at);
    } else {
        fail("an indirect command of no signature the replay made");
    }
}

void ID3D12GraphicsCommandList::Dispatch(UINT x, UINT y, UINT z) {
    op(this, "a dispatch");
    if (pso && pso->kind == kCulling) return culling_run();
    if (compute_rt[0] != x || compute_rt[1] != y || compute_rt[2] != z)
        fail("a dispatch of %u x %u x %u whose runtime data says %u x %u x %u", x, y, z, compute_rt[0], compute_rt[1], compute_rt[2]);
    stage_run(this, x, y, z, kNobody);
}

void ID3D12GraphicsCommandList::IASetPrimitiveTopology(D3D_PRIMITIVE_TOPOLOGY t) {
    op(this, "a topology");
    topology = t;
}

void ID3D12GraphicsCommandList::OMSetRenderTargets(UINT n, const D3D12_CPU_DESCRIPTOR_HANDLE* rtv, int, const D3D12_CPU_DESCRIPTOR_HANDLE* dsv) {
    op(this, "the targets");
    if (n > 8) fail("%u colour targets bound", n);
    om_set = true, om_nrt = n;
    for (UINT i = 0; i < n; i++) om_rtv[i] = rtv[i];
    om_has_dsv = dsv != nullptr, om_dsv = dsv ? *dsv : D3D12_CPU_DESCRIPTOR_HANDLE{0};
}

void ID3D12GraphicsCommandList::RSSetViewports(UINT n, const D3D12_VIEWPORT* v) {
    op(this, "the viewports");
    if (n != 16) fail("%u viewports set", n);
    std::copy(v, v + 16, vp), vp_set = true;
}

void ID3D12GraphicsCommandList::RSSetScissorRects(UINT n, const D3D12_RECT* r) {
    op(this, "the scissors");
    if (n != 16) fail("%u scissors set", n);
    std::copy(r, r + 16, sc), sc_set = true;
}

void ID3D12GraphicsCommandList::OMSetBlendFactor(const float c[4]) {
    op(this, "the blend factor");
    std::copy(c, c + 4, blend), blend_set = true;
}

void ID3D12GraphicsCommandList::OMSetStencilRef(UINT s) {
    op(this, "the stencil reference");
    stencil = s, stencil_set = true;
}

void ID3D12GraphicsCommandList::Model(ModelWork what, int event) {
    static const char* const names[] = {"a draw", "a dispatch", "a marker", "a mesh draw drawn on its own"};
    op(this, names[what]);
    if (in_emit) fail("%s (event %d) recorded inside mesh_batch_emit", names[what], event);
    if (what == kOpDraw && split_on && has_copy)
        fail("a draw (event %d) recorded on a list after a copy on it: copy_split did not give it a list of its own", event);
    if (geometry_now) access(geometry_now, 4096, 4352, false, false, kGeometryRead, "a draw's geometry"), geometry_now = nullptr;
    if (storage_now) access(storage_now, 4352, 4608, false, false, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, "a storage view"), storage_now = nullptr;
    if (what == kOpMarker) return;
    pso = nullptr;   // (its own pipeline, root arguments and topology: none of them the batch's)
    pso_set = nullptr, pso_at = flushes;   // (set as draw_one and dispatch_one set theirs: set_pso, set_topology, 6e7b2991)
    if (what != kOpDispatch) {
        scramble(graphics_push, graphics_rt, graphics_tables), topology = D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP;
        topology_set = D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP, topology_at = flushes;
    }
    if (what != kOpDraw) scramble(compute_push, compute_rt, compute_tables);
    if (what == kOpAlone) has_copy = true;   // (its header and arguments copied before its draw: list_copied)
}

// ---------------------------------------------------------------- the command lists (d3d_device.cpp's) and target_free
// (d3d_texture.cpp's), each with the hook the source gives it
ID3D12GraphicsCommandList* cmd() {
@hook_cmd@
    if (open_list) return open_list;
    lists.push_back(std::make_unique<ID3D12GraphicsCommandList>());
    open_list = lists.back().get();
    open_list->number = flushes;
    return open_list;
}

ID3D12GraphicsCommandList* cmd_open() {
@hook_open@
    return open_list;
}

uint64_t cmd_flush() {
@hook_flush@
    if (!waiting.empty()) fail("cmd_flush() with member %d waiting in a batch: the batch not recorded on the list it sends", waiting.front());
    if (ID3D12GraphicsCommandList* l = open_list) {
        l->closed = true;
        open_list = nullptr;
        for (auto& r : resources)   // (its work done: each buffer back in COMMON, all it did before the next list's)
            r->gpu = r->strict = D3D12_RESOURCE_STATE_COMMON, r->marked = -1, r->pending.clear();
        signaled++;
        flushes++;   // (rings_flushed)
    }
    return signaled;
}

void target_free(Target* y) {
@hook_free@
    ViewHeap& h = y->depth ? dsv_heap : rtv_heap;
    h.release(y->view);
    if (y->depth) dsv_heap.release(y->ro);
    y->res.reset();
    y->level_states.clear();
}

// ---------------------------------------------------------------- the batch's two ends, as the model expects them
/// (mesh_batch_emit) Recorded with what the model joined, all drawn, counted so, and why
void mesh_batch_emit() {
    if (in_emit) fail("mesh_batch_emit entered again from inside itself (the list it asks for): its batch still waits");
    if (!mesh_batch_pending) {
        if (!waiting.empty()) fail("member %d waits with no batch waiting", waiting.front());
        mesh_batch_emit_cut();
        return;
    }
    if (waiting.empty()) fail("a batch waits with no member the model joined");
    const int why = in_join ? expect_end : kEndOther;
    if (why < 0) fail("member %d's join recorded the batch, which it fits", cur ? cur->tag : -1);
    const std::vector<int> batch = waiting;
    const int64_t b0 = st_batches, n0 = st_batched, e0 = st_batch_ends[why];
    bool tasks = false;
    for (int t : batch) tasks |= members[t].task;
    bool search = false;   // (RX_D3D12_GP_TABLE=4: one member that searches makes them all search, each on S's where it has them)
    for (int t : batch) search |= members[t].search;
    if (search) {
        model.search_batches++;
        for (int t : batch) {
            Member& m = members[t];
            if (!m.pso_s && !m.cs_s[0] && !m.cs_s[1]) continue;
            if (m.pso_s) m.pso = m.pso_s;
            for (int k = 0; k < 2; k++)
                if (m.cs_s[k]) m.cs[k] = m.cs_s[k];
            model.searching++, model.searching_others += !m.search;
        }
    }
    in_emit = true, emit_barriers = 0;
    mesh_batch_emit_cut();
    in_emit = false;
    if (mesh_batch_pending) fail("mesh_batch_emit returned with its batch still waiting");
    if (!waiting.empty()) fail("member %d not drawn as its batch was recorded", waiting.front());
    if (st_batches != b0 + 1 || st_batched != n0 + (int64_t)batch.size() || st_batch_ends[why] != e0 + 1)
        fail("a batch of %zu (%s) counted as %lld batches, %lld members, %lld ended so", batch.size(), end_names[why],
             (long long)(st_batches - b0), (long long)(st_batched - n0), (long long)(st_batch_ends[why] - e0));
    if (emit_barriers > (tasks ? 6 : 4)) fail("a batch of %zu recorded with %d barrier calls", batch.size(), emit_barriers);
    model.batches++, model.batched += (int64_t)batch.size(), model.ends[why]++;
    model.largest = std::max<int64_t>(model.largest, (int64_t)batch.size());
    model_used = 0;
}

/// (mesh_batch_join) The batch waiting recorded first for the reasons the model finds, and none other; the member's slot, its
/// payload part and its push block's pointers its own
bool mesh_batch_join(MeshMember& x, uint32_t most, uint64_t payload) {
    using namespace Shader::Backend::SPIRV;
    Member& m = *cur;
    if (most != model_most_now) fail("member %d joins with a batch of %u at most; RX_D3D12_MESH_BATCH says %u for its list", m.tag, most, model_most_now);
    if (payload != m.need) fail("member %d asks %llu bytes of the payload buffer; its task stage writes in %llu", m.tag, U(payload), U(m.need));
    if (x.p != &m.prog->p || x.pso != m.pso || x.cs[0] != m.cs[0] || x.cs[1] != m.cs[1] || x.topology != m.topology ||
        x.indirect != m.indirect || (m.indirect && (x.args != m.args || x.arg_off != m.arg_off)) || (!m.indirect && x.groups != m.groups) ||
        (m.task && !m.indirect && x.task_groups != m.tasks))
        fail("member %d joins as another draw", m.tag);
    int why = -1;
    if (!waiting.empty()) {
        const Member& f = members[waiting.front()];
        bool same = f.nrt == m.nrt && (f.ds != nullptr) == (m.ds != nullptr) && (!m.ds || f.dsv == m.dsv);
        for (UINT i = 0; same && i < m.nrt; i++) same = f.rtv[i] == m.rtv[i];
        if (!same) why = kEndTargets;
        else if (waiting.size() >= most) why = kEndFull;
        else if (payload && ((model_used + 255) & ~255ull) + payload > payload_size) why = kEndPayload;
    }
    expect_end = why;
    const int64_t before = st_batches;
    in_join = true;
    const bool ok = mesh_batch_join_cut(x, most, payload);
    in_join = false;
    expect_end = -1;
    if (why >= 0 && st_batches == before) fail("member %d joined a batch it should have ended (%s): not recorded first", m.tag, end_names[why]);
    if (!ok) {
        if ((int)waiting.size() < slot_limit) fail("member %d did not join, with records for slot %zu", m.tag, waiting.size());
        m.refused = true, model.refused++;
        return false;
    }
    if ((int)waiting.size() >= slot_limit) fail("member %d joined at slot %zu, which the device made no records for", m.tag, waiting.size());
    if (!mesh_batch_pending) fail("member %d joined and no batch waits", m.tag);
    if (x.slot >= 16) fail("member %d joined at slot %u", m.tag, x.slot);
    for (int t : waiting)
        if (members[t].slot == x.slot) fail("member %d takes records slot %u, which member %d of its batch holds", m.tag, x.slot, t);
    m.joined = true, m.slot = x.slot, m.list = flushes;
    std::memcpy(m.push, x.push, sizeof m.push);
    uint64_t rec_lo = 0, pay_lo = 0;
    if (reached(m.push, MESH_FALLBACK_RECORDS_PUSH_OFFSET, &rec_lo) != records_res[x.slot] || rec_lo)
        fail("member %d's records pointer is not its slot's records", m.tag);
    ID3D12Resource* pay = reached(m.push, MESH_FALLBACK_PAYLOAD_PUSH_OFFSET, &pay_lo);
    m.off = pay_lo;
    if (payload) {
        if (pay != payload_res) fail("member %d's payload pointer is not the batch's payload buffer", m.tag);
        if ((m.off & 255) || m.off + payload > payload_size)
            fail("member %d's part of the payloads [%#llx, %#llx): not 256-aligned in the buffer's %llu bytes", m.tag, U(m.off), U(m.off + payload), U(payload_size));
        for (int t : waiting) {
            const Member& o = members[t];
            if (o.need && m.off < o.off + o.need && o.off < m.off + payload)
                fail("member %d's part of the payloads [%#llx, %#llx) is member %d's [%#llx, %#llx) too", m.tag, U(m.off), U(m.off + payload), t, U(o.off), U(o.off + o.need));
        }
        const uint64_t at = (model_used + 255) & ~255ull;
        if (m.off != at) fail("member %d's part of the payloads at %#llx, not packed after its batch's at %#llx", m.tag, U(m.off), U(at));
        model_used = at + payload;
    }
    waiting.push_back(m.tag);
    return true;
}

// ---------------------------------------------------------------- the stream's draws, as the model makes them
int pick_prog() {
    int total = 0;
    for (const Prog& p : progs) total += p.weight;
    int r = (int)rnd((uint32_t)total);
    for (int i = 0; i < 12; i++) {
        if (r < progs[i].weight) return i;
        r -= progs[i].weight;
    }
    return 0;
}

const int kMostTable[20] = {16, 2, 5, 16, 8, 0, 12, 16, 3, 1, 16, 7, 20, 16, -3, 4, 16, 11, 16, 6};
int ab_most(uint64_t list) { return force_most >= 0 ? force_most : kMostTable[(list * 7 + 3) % 20]; }
int ab_value(const char* name, int normal) { return std::strcmp(name, "RX_D3D12_MESH_BATCH") ? normal : ab_most(flushes); }
uint32_t model_most() {   // (RX_D3D12_MESH_BATCH for the open list, as the model reads it)
    if (serial_on) return 0;
    const int v = std::clamp(env_mode ? 6 : ab_most(flushes), 0, 16);
    return v >= 2 ? (uint32_t)v : 0;
}

void step() { now_event = next_event++; }

void target_make(Target& t, bool depth, uint32_t w, uint32_t h, uint32_t levels) {
    static int ids = 0;
    t.id = ++ids;
    t.depth = depth, t.width = w, t.height = h;
    t.res.p = new_res(depth ? "a depth target" : "a colour target", 0, false, true);
    t.level_states.assign(levels, D3D12_RESOURCE_STATE_COMMON);
    t.view = (depth ? dsv_heap : rtv_heap).alloc(t.id);
    if (depth) t.ro = dsv_heap.alloc(t.id);
}

void set_targets(int set, DrawTargets* tg, Attachment* depth) {
    const TargetSet& ts = kSets[set];
    *tg = DrawTargets{};
    *depth = Attachment{};
    for (UINT i = 0; i < ts.nct; i++) {
        Target* t = &targets[ts.ct[i]];
        tg->ct[i] = t, tg->rtv[i] = DXGI_FORMAT_R8G8B8A8_UNORM, tg->rtvh[i] = t->view, tg->ct_level[i] = 0;
        tg->nrt = i + 1, tg->width = t->width, tg->height = t->height;
    }
    if (ts.ds >= 0) {
        Target* t = &targets[ts.ds];
        tg->ds = t, tg->ds_level = 0, tg->dsv = DXGI_FORMAT_D32_FLOAT;
        depth->t = t, depth->view = t->view, depth->format = DXGI_FORMAT_D32_FLOAT, depth->level = 0;
    }
}

State random_state(const DrawTargets& tg, Member* m) {
    State s{};
    const uint32_t w = tg.width, h = tg.height;
    const uint32_t vw = 16 + rnd(w - 15), vh = 16 + rnd(h - 15), vx = rnd(w - vw + 1), vy = rnd(h - vh + 1);
    s.viewport[0][0] = (float)vx, s.viewport[0][1] = (float)vy, s.viewport[0][2] = (float)vw, s.viewport[0][3] = (float)vh;
    s.depth_near = (float)rnd(50) / 100.0f, s.depth_far = 0.5f + (float)rnd(51) / 100.0f;
    D3D12_RECT sc{0, 0, (LONG)w, (LONG)h};
    if (rnd(2)) {
        const uint32_t sw = 1 + rnd(w), sh = 1 + rnd(h), sx = rnd(w - sw + 1), sy = rnd(h - sh + 1);
        s.scissor[0] = (int32_t)sx, s.scissor[1] = (int32_t)sy, s.scissor[2] = (int32_t)sw, s.scissor[3] = (int32_t)sh;
        sc = {(LONG)sx, (LONG)sy, (LONG)(sx + sw), (LONG)(sy + sh)};
    }
    s.stencil_ref[0] = rnd(256);
    for (int i = 0; i < 4; i++) s.blend_color[i] = (float)rnd(5) * 0.25f;
    if (m) {
        m->vp0 = {(float)vx, (float)vy, (float)vw, (float)vh, s.depth_near, s.depth_far};
        m->sc0 = sc;
        std::memcpy(m->blend, s.blend_color, sizeof m->blend);
        m->stencil = s.stencil_ref[0] & 0xFF;
    }
    return s;
}

// (what a draw's take does besides taking its tables: a texture's upload, another target sampled, a storage view of a pool,
// its depth target sampled, one of its colour targets sampled at the level it draws)
struct Extras {
    bool upload = false, uploaded = false, depth_read = false;
    int sample = -1, unbind = -1;
    ID3D12Resource* storage = nullptr;
};

int other_target(int set) {
    const TargetSet& ts = kSets[set];
    for (;;) {
        const int i = (int)rnd(9);
        if (i != ts.ct[0] && i != ts.ct[1] && i != ts.ds) return i;
    }
}

Extras random_extras(int set, const DrawTargets& tg, bool mesh) {
    Extras x;
    x.upload = rnd(1000) < (mesh ? 10u : 100u);
    if (rnd(1000) < (mesh ? 20u : 100u)) x.sample = other_target(set);
    if (rnd(1000) < (mesh ? 50u : 100u)) x.storage = rnd(5) ? pools[rnd(4)] : live_buf;
    x.depth_read = tg.ds && rnd(1000) < (mesh ? 40u : 80u);
    if (mesh && tg.nrt >= 2 && rnd(1000) < 15) x.unbind = 1;
    return x;
}

void upload_now() {   // (a texture's upload, as a take makes it: a copy on the open list)
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) fail("no list for an upload");
    l->CopyBufferRegion(texture_res, 0, upload_res, 0, 256);
    list_copied();
}

Tables tables_of(int tag, int k) {
    Tables t;
    t.first = (uint64_t)tag * 16 + (uint64_t)k * 4;
    for (int c = 0; c < kClasses; c++) t.n[c] = 1;
    t.samplers = (uint32_t)(tag * 4 + k) % 2000;
    return t;
}

bool mesh_take(Member& mm, Extras& x, const DrawTargets& tg, Tables* ct, Tables* gt, bool* depth_read, uint8_t* unbound) {
    if (x.upload && !x.uploaded) x.uploaded = true, upload_now();
    if (x.sample >= 0) target_level_state(&targets[x.sample], 0, 1, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
    if (x.storage) buffer_use_now(x.storage, D3D12_RESOURCE_STATE_UNORDERED_ACCESS), viewed(x.storage);
    *depth_read = false, *unbound = 0;
    if (x.depth_read && tg.ds) target_level_state(tg.ds, tg.ds_level, 1, kDepthSampled), *depth_read = true;
    if (x.unbind >= 0 && (UINT)x.unbind < tg.nrt && tg.ct[x.unbind])
        target_level_state(tg.ct[x.unbind], tg.ct_level[x.unbind], 1, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE), *unbound = (uint8_t)(1u << x.unbind);
    for (int k = 0; k < 2; k++) ct[k] = tables_of(mm.tag, k), gt[k] = tables_of(mm.tag, 2 + k);
    mm.storage = x.storage;
    return true;
}

void push_of(const Member& mm, bool indirect, uint32_t push[kPushWords]) {   // (mesh_one's push block, the tag in its last words)
    using namespace Shader::Backend::SPIRV;
    static_assert(MESH_FALLBACK_PUSH_END <= 22 * 4, "the tag past the fallback's pointers");
    for (uint32_t i = 0; i < kPushWords; i++) push[i] = (uint32_t)mm.tag * 2654435761u + i;
    uint8_t* b = reinterpret_cast<uint8_t*>(push);
    const uint64_t table = kPagesView << 32, pay = kPayloadView << 32, rec = kRecordsView << 32, in = 0;
    const uint32_t first = indirect ? 0u : 7u;
    std::memcpy(b + GUEST_PAGES_PUSH_OFFSET, &table, 8);
    std::memcpy(b + MESH_FIRST_PUSH_OFFSET, &first, 4);
    std::memcpy(b + MESH_FALLBACK_PAYLOAD_PUSH_OFFSET, &pay, 8);
    std::memcpy(b + MESH_FALLBACK_RECORDS_PUSH_OFFSET, &rec, 8);
    std::memcpy(b + MESH_FALLBACK_INDIRECT_INPUT_PUSH_OFFSET, &in, 8);
    push[22] = (uint32_t)mm.tag, push[23] = ~(uint32_t)mm.tag;
}

/// What the model expects of the member's draw: its targets as bound (bound_as's), their views and states, its tables
void model_bound(Member& mm, const DrawTargets& tg, uint8_t unbound, bool depth_read, const Tables* ct, const Tables* gt, ID3D12PipelineState* pso) {
    mm.nrt = tg.nrt;
    for (UINT i = 0; i < tg.nrt; i++) {
        const bool off = (unbound >> i & 1) || !tg.ct[i];
        mm.rtv[i] = off ? null_rtv.ptr : tg.rtvh[i].ptr;
        mm.ct_t[i] = off ? nullptr : tg.ct[i];
        mm.ct_level[i] = tg.ct_level[i];
        mm.rtv_holds[i] = off ? -2 : rtv_heap.holds[mm.rtv[i]];
    }
    mm.ds = tg.ds, mm.ds_level = tg.ds_level, mm.ds_ro = tg.ds && depth_read;
    mm.dsv = !tg.ds ? 0 : mm.ds_ro ? tg.ds->ro.ptr : tg.ds->view.ptr;
    mm.dsv_holds = tg.ds ? dsv_heap.holds[mm.dsv] : -2;
    std::copy(ct, ct + 2, mm.ct), std::copy(gt, gt + 2, mm.gt);
    mm.pso = pso;
    mm.samp_base = samp_gpu.ptr, mm.samp_heap = samp_heap;
}

bool model_ready(const Member& mm) {   // (its targets in the states its draw takes)
    for (UINT i = 0; i < mm.nrt; i++)
        if (mm.ct_t[i] && !level_in(mm.ct_t[i], mm.ct_level[i], D3D12_RESOURCE_STATE_RENDER_TARGET)) return false;
    return !mm.ds || level_in(mm.ds, mm.ds_level, mm.ds_ro ? kDepthSampled : D3D12_RESOURCE_STATE_DEPTH_WRITE);
}

/// (the fallback's own path, which the batch does not cut) The mesh draw recorded at once
void alone(Member& mm, const State& s, const DrawTargets& tg, uint8_t unbound, const Attachment& depth, bool depth_read) {
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) fail("no list for mesh draw %d", mm.tag);
    D3D12_VIEWPORT vp[16];
    DrawTargets own;
    bind_targets(l, s, bound_as(tg, unbound, &own), depth, vp, depth_read);
    for (uint32_t i = rnd(3); i; i--) indirect_slot();   // (its own slots of the ring)
    list_copied();
    storage_now = mm.storage;
    l->Model(kOpAlone, mm.tag);
    model.alone++;
}

/// mesh_one past its pipelines: the two parts of it the batch is (cut), the model's take between them, the fallback's own
/// path when the draw does not join
bool mesh_one_part(Member& mm, Extras& ex, const State& s, const DrawTargets& tg, const Attachment& depth, const ArgSlot* a) {
    using namespace Shader::Backend::SPIRV;
    cur = &mm;
    const Program* p = &mm.prog->p;
    MeshArgs m;
    m.kind = a ? 1 : 0, m.indirect = a ? a->addr : 0;
    const bool indirect = m.kind != 0;
    const uint32_t capacity = MESH_FALLBACK_CAPACITY;
    const uint32_t groups = indirect ? 0u : mm.groups;
    ID3D12Resource* args = a ? a->pool : nullptr;
    uint64_t arg_off = a ? a->off : 0;
    const D3D_PRIMITIVE_TOPOLOGY topology = mm.prog->topology;
    ID3D12PipelineState* pso = &mm.prog->draw[0];
    ID3D12PipelineState* cs[2] = {mm.prog->cs[0], mm.prog->cs[1]};
    const uint64_t threads = p->mesh_task_threads;
    @mesh_one_most@
    Tables ct[2], gt[2];
    bool depth_read = false;
    uint8_t unbound = 0;
    if (!take_all([&] { return mesh_take(mm, ex, tg, ct, gt, &depth_read, &unbound); })) fail("mesh draw %d: its take given up", mm.tag);
    if (depth_read) pso = &mm.prog->draw[1];   // (read_only_depth_pipe's)
    uint32_t push[kPushWords];
    push_of(mm, indirect, push);
    model_bound(mm, tg, unbound, depth_read, ct, gt, pso);
    mm.ready = model_ready(mm);
    // (RX_D3D12_GP_TABLE=4: whether its own rule says it searches, and S's pipelines, as mesh_one asks for them)
    const bool search = gp_mode == 4 && rnd(100) < 20;
    Pipe* spipe = gp_mode == 4 && mm.prog->s_draw ? &mm.prog->draw_pipe_s[depth_read ? 1 : 0] : nullptr;
    Pipe* scpipe[2]{};
    for (size_t k = 0; k < p->mesh_cs.size(); k++)
        if (gp_mode == 4 && mm.prog->s_stages) scpipe[k] = &mm.prog->stage_pipe_s[k];
    mm.search = search, mm.pso_s = spipe ? spipe->pso.get() : nullptr;
    for (int k = 0; k < 2; k++) mm.cs_s[k] = scpipe[k] ? scpipe[k]->pso.get() : nullptr;
    @mesh_one_batch@
    alone(mm, s, tg, unbound, depth, depth_read);
    return true;
}

struct MeshSpec {
    int prog = -1, set = -1, indirect = -1, starts = -1;   // (-1: the stream's choice)
    bool quiet = false;                                    // (a take that records nothing)
};
int run_set = 0;

void ev_mesh(const MeshSpec& sp) {
    now_what = "a mesh draw's take";
    const uint64_t CAP = Shader::Backend::SPIRV::MESH_FALLBACK_CAPACITY;
    const int tag = now_event;
    Member& mm = members[tag];
    mm.tag = tag;
    Prog& pr = progs[sp.prog >= 0 ? sp.prog : pick_prog()];
    mm.prog = &pr, mm.task = pr.p.mesh_task;
    const int set = sp.set >= 0 ? sp.set : run_set;
    const ArgSlot* a = nullptr;
    if (sp.indirect != 0 && !arg_slots.empty() && (sp.indirect == 1 || rnd(100) < 40))
        a = &arg_slots[arg_slots.size() - 1 - rnd((uint32_t)std::min<size_t>(arg_slots.size(), 64))];
    mm.indirect = a != nullptr;
    const uint64_t threads = std::max<uint32_t>(pr.p.mesh_task_threads, 1), words = pr.p.mesh_payload_words;
    const uint64_t per = (CAP + threads - 1) / threads;
    mm.groups = mm.indirect ? 0u : rnd(10) ? 1 + rnd(300) : 1 + rnd(3000);
    mm.starts = sp.starts >= 0 ? (uint32_t)sp.starts : rnd(4);
    if (a) mm.count_by = a->by, mm.args = a->at, mm.arg_off = a->at_off;
    if (mm.task) {
        mm.tasks = a ? a->count : (uint32_t)std::min<uint64_t>(mm.groups, std::max<uint64_t>(1, CAP / threads));
        mm.written = (uint32_t)std::min<uint64_t>(mm.tasks, per);
        mm.mesh = (uint32_t)std::min<uint64_t>(CAP, (uint64_t)mm.written * mm.starts);
        mm.need = (CAP + (a ? per : mm.tasks) * words) * 4;
    } else {
        mm.mesh = a ? a->count : mm.groups;
    }
    mm.cs[0] = pr.cs[0], mm.cs[1] = pr.cs[1], mm.topology = pr.topology;
    DrawTargets tg;
    Attachment depth;
    set_targets(set, &tg, &depth);
    const State s = random_state(tg, &mm);
    Extras x = sp.quiet ? Extras{} : random_extras(set, tg, true);
    const uint32_t most = model_most();
    model_most_now = most;
    if (!mesh_one_part(mm, x, s, tg, depth, a)) fail("mesh draw %d left out: %s", tag, left_why ? left_why : "?");
    model.mesh++;
    const bool may = most && !pr.writes && mm.ready;
    if (most && pr.writes) model.alone_writes++;
    if (most && !pr.writes && !mm.ready) model.alone_states++;
    if (mm.joined && !may) fail("mesh draw %d joined a batch (RX_D3D12_MESH_BATCH %u, a stage writing memory %d, its targets ready %d)", tag, most, (int)pr.writes, (int)mm.ready);
    if (!mm.joined && may && !mm.refused) fail("mesh draw %d drawn on its own: it could join (no stage writes memory, its targets are in their states)", tag);
    if (mm.joined && mm.task) model.task_members++, model.indirect_task_members += mm.indirect;
}

struct DrawSpec {
    int set = -1;
    bool quiet = false;
};

void ev_draw(const DrawSpec& sp) {   // (draw_one's: take_all with draw 1 or 2, then its targets bound and the draw)
    now_what = "a draw's take";
    const int tag = now_event;
    const int set = sp.set >= 0 ? sp.set : (int)rnd(4);
    DrawTargets tg;
    Attachment depth;
    set_targets(set, &tg, &depth);
    const State s = random_state(tg, nullptr);
    Extras x = sp.quiet ? Extras{} : random_extras(set, tg, false);
    ID3D12Resource* geometry = sp.quiet || rnd(3) ? nullptr : pools[rnd(4)];
    if (geometry == x.storage) geometry = nullptr;
    const bool waited = !waiting.empty();
    const int last = waited ? waiting.back() : -1;
    const uint64_t f0 = flushes;
    bool depth_read = false;
    const bool taken = take_all([&] {
        if (x.upload && !x.uploaded) x.uploaded = true, upload_now();
        if (x.sample >= 0) target_level_state(&targets[x.sample], 0, 1, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        if (x.storage) buffer_use_now(x.storage, D3D12_RESOURCE_STATE_UNORDERED_ACCESS), viewed(x.storage);
        depth_read = x.depth_read && tg.ds;
        if (depth_read) target_level_state(tg.ds, tg.ds_level, 1, kDepthSampled);
        return true;
    }, 1 + (int)rnd(2));
    if (!taken) fail("draw %d: its take given up", tag);
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) fail("no list for draw %d", tag);
    if (geometry) buffer_use(l, geometry, kGeometryRead), geometry_now = geometry;
    D3D12_VIEWPORT vp[16];
    bind_targets(l, s, tg, depth, vp, depth_read);
    storage_now = x.storage;
    l->Model(kOpDraw, tag);
    if (waited && split_on) {
        if (members[last].drawn_list >= l->number)
            fail("draw %d after a batch waiting is on the batch's list %llu: copy_split gave it none of its own", tag, U(l->number));
        model.split_after++;
    }
    if (waited && !split_on) {
        if (flushes != f0) fail("RX_D3D12_NO_COPY_SPLIT=1: draw %d after a batch waiting sent the list", tag);
        model.nosplit_after++;
    }
}

uint64_t args_made = 0, lives_made = 0;
void ev_cull() {   // (a culling dispatch: {count, first} for indirect mesh draws to come, in their pools or a live copy)
    now_what = "a culling dispatch's take";
    std::vector<ArgSlot> made;
    for (uint32_t i = 1 + rnd(6); i; i--) {
        ArgSlot a;
        const uint64_t k = args_made++;
        a.pool = pools[k % 4], a.off = (k / 4 % 256) * 16, a.addr = 0x100000 + k * 16;
        a.live = rnd(4) == 0;
        a.at = a.live ? live_buf : a.pool, a.at_off = a.live ? (lives_made++ % 256) * 16 : a.off;
        a.count = rnd(9) ? 1 + rnd(120) : 0, a.first = rnd(1000), a.by = now_event;
        made.push_back(a);
    }
    if (!take_all([&] {
            for (const ArgSlot& a : made) buffer_use_now(a.at, D3D12_RESOURCE_STATE_UNORDERED_ACCESS), viewed(a.at);
            return true;
        }))
        fail("a culling dispatch's take given up");
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) fail("no list for a culling dispatch");
    D3D12_RESOURCE_BARRIER b{};   // (the game's before it: its writes after what read them)
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;
    l->ResourceBarrier(1, &b);
    culling = &made;
    set_pso(l, &cull_pso);   // (dispatch_one's: through set_pso, which keeps what the list has)
    l->Dispatch(1, 1, 1);
    culling = nullptr;
    l->Model(kOpDispatch, now_event);
    arg_slots.insert(arg_slots.end(), made.begin(), made.end());
    if (arg_slots.size() > 512) arg_slots.erase(arg_slots.begin(), arg_slots.begin() + 256);
}

void ev_dispatch() {
    now_what = "a dispatch's take";
    ID3D12Resource* r = rnd(2) ? pools[rnd(4)] : nullptr;
    if (!take_all([&] {
            if (r) buffer_use_now(r, D3D12_RESOURCE_STATE_UNORDERED_ACCESS), viewed(r);
            return true;
        }))
        fail("a dispatch's take given up");
    ID3D12GraphicsCommandList* l = cmd();
    if (!l) fail("no list for a dispatch");
    storage_now = r;
    l->Model(kOpDispatch, now_event);
}

void ev_marker() {
    if (ID3D12GraphicsCommandList* l = cmd_open()) l->Model(kOpMarker, now_event);
}

void ev_free() {   // (a target let go, and one of its shape made again: its view slots taken again)
    Target& t = targets[rnd(9)];
    const uint32_t levels = (uint32_t)std::max<size_t>(t.level_states.size(), 1);
    target_free(&t);
    target_make(t, t.depth, t.width, t.height, levels);
}

void ev_samplers() {   // (sampler_table: the heap in use full, the open list sent with it, the next heap taken)
    cmd_flush();
    samp_heap = samp_heap == &samp_heaps[0] ? &samp_heaps[1] : &samp_heaps[0];
    samp_gpu.ptr = samp_heap == &samp_heaps[0] ? 0x7100000000ull : 0x7200000000ull;
    samplers.resets++;
}

void other() {
    const uint32_t r = rnd(100);
    if (r < 34) ev_draw(DrawSpec{});
    else if (r < 54) ev_cull();
    else if (r < 62) ev_dispatch();
    else if (r < 70) ev_marker();
    else if (r < 78) cmd_flush();
    else if (r < 85) ev_free();
    else if (r < 88) ev_samplers();
    else if (r < 92) gpu_wait(cmd_flush());
    else upload_now();
}

void stream(int until) {   // (runs of mesh draws, mostly into the same targets, a few other events between)
    int left = 0, prog = -1;
    while (next_event < until) {
        if (!left) {
            for (uint32_t i = rnd(10) < 3 ? 0 : 1 + rnd(3); i; i--) step(), other();
            left = 1 + (int)rnd(28);
            if (rnd(10) < 4) run_set = (int)rnd(4);
            prog = rnd(10) < 6 ? pick_prog() : -1;
        }
        step();
        MeshSpec sp;
        if (prog >= 0 && rnd(10) < 7) sp.prog = prog;
        ev_mesh(sp);
        left--;
    }
}

void prime() {   // (each target in the state a draw into it leaves: the mesh draws after them may join)
    for (int set = 0; set < 4; set++) {
        step();
        DrawSpec d;
        d.set = set, d.quiet = true;
        ev_draw(d);
    }
}

void flush_new() {   // (anything waiting recorded, and a list of its own for what comes next)
    cmd();
    cmd_flush();
}

void expect_waiting(size_t n, const char* what) {
    if (waiting.size() != n) fail("%s: %zu members wait, not %zu", what, waiting.size(), n);
}

/// The hooks and the ends, each once on its own (the "model" run)
void scenarios() {
    force_most = 16;
    prime();
    MeshSpec a;
    a.prog = 0, a.set = 0, a.indirect = 0, a.quiet = true;
    // a draw after a batch waiting: its take on a list of its own (copy_split_due), as its draw
    flush_new(), step(), ev_mesh(a);
    expect_waiting(1, "a mesh draw into targets in their states");
    step();
    DrawSpec d;
    d.set = 0, d.quiet = true;
    ev_draw(d);
    // cmd() records a batch waiting before it gives the list
    flush_new(), step(), ev_mesh(a), step();
    if (!cmd() || !waiting.empty()) fail("cmd() with a batch waiting gave its list without recording the batch first");
    // cmd_open() records a batch waiting on a list it opens
    flush_new(), step(), ev_mesh(a), step();
    if (!cmd_open() || !waiting.empty()) fail("cmd_open() with a batch waiting and no list open: the batch not recorded on a list it opens");
    // cmd_flush() records it on the list it sends
    flush_new(), step(), ev_mesh(a);
    const int sent = waiting.front();
    const uint64_t list = flushes;
    step(), cmd_flush();
    if (!waiting.empty() || members[sent].drawn_list != list) fail("cmd_flush() with a batch waiting: the batch not recorded on the list it sent");
    // target_free() records it while its targets hold their views
    MeshSpec b = a;
    b.set = 1;
    flush_new(), step(), ev_mesh(b), step();
    target_free(&targets[2]);
    const bool kept = !waiting.empty();
    target_make(targets[2], false, kTargetW[2], kTargetH[2], 1);
    if (kept) fail("target_free() let a target go with a batch waiting that draws into it, not recorded first");
    prime();
    // 16 members, then one more: the batch ends full
    flush_new();
    for (int i = 0; i < 17; i++) step(), ev_mesh(a);
    // two batches with task stages on one list (the second's task stages after the first's mesh stages read the payloads),
    // two members in the first; the third into other targets
    flush_new();
    MeshSpec t;
    t.prog = 3, t.set = 0, t.indirect = 0, t.quiet = true, t.starts = 2;
    step(), ev_mesh(t), step(), ev_mesh(t);
    t.set = 2;
    step(), ev_mesh(t), step(), cmd();
    // members of 12.75 MB of payloads each (indirect, program 7): five fit in 64 MB, the sixth ends the batch
    step(), ev_cull(), step(), ev_cull();
    flush_new();
    MeshSpec v;
    v.prog = 7, v.set = 0, v.indirect = 1, v.quiet = true;
    for (int i = 0; i < 7; i++) step(), ev_mesh(v);
    // a member of 75 MB (indirect, program 8): the payload buffer made larger, the batch waiting recorded first
    v.prog = 8;
    step(), ev_mesh(v), step(), cmd();
    flush_new();
    force_most = -1;
    flush_new();
}

void prog_make(int i, bool task, uint32_t threads, uint32_t words, int writes, int weight, D3D_PRIMITIVE_TOPOLOGY topology) {
    Prog& pr = progs[i];
    pr.p.stages.resize(2);
    pr.p.mesh_cs.resize(task ? 2 : 1);
    pr.p.mesh = true, pr.p.mesh_task = task, pr.p.mesh_task_threads = threads, pr.p.mesh_payload_words = words;
    pr.p.key = 0x1000 + (uint64_t)i;
    pr.p.mesh_cs[0].info.storage_buffers_descriptors.push_back({false});   // (read only: no write)
    if (writes == 1) pr.p.stages[1].info.image_descriptors.push_back({true});
    if (writes == 2) pr.p.mesh_cs.back().info.storage_buffers_descriptors.push_back({true});
    if (writes == 3) pr.p.mesh_cs[0].info.stores_global_memory = true;
    pr.writes = writes != 0, pr.weight = weight, pr.topology = topology;
    pr.draw[0].kind = pr.draw[1].kind = kMeshDraw;
    pr.stage[0].kind = task ? kTaskStage : kMeshStage, pr.stage[1].kind = kMeshStage;
    pr.cs[0] = &pr.stage[0], pr.cs[1] = task ? &pr.stage[1] : nullptr;
    // (RX_D3D12_GP_TABLE=4: S's for its draw and its stages, for its draw alone, for its stages alone, or none)
    pr.s_draw = i % 4 == 0 || i % 4 == 1, pr.s_stages = i % 4 == 0 || i % 4 == 2;
    pr.draw_s[0].kind = pr.draw_s[1].kind = kMeshDraw;
    pr.stage_s[0].kind = pr.stage[0].kind, pr.stage_s[1].kind = kMeshStage;
    for (int k = 0; k < 2; k++) pr.draw_pipe_s[k].pso.p = &pr.draw_s[k], pr.stage_pipe_s[k].pso.p = &pr.stage_s[k];
}

void init() {
    view_heap.p = &heap_views;
    samp_heap = &samp_heaps[0];
    root_graphics.p = &root_g, root_compute.p = &root_c;
    indirect_args.p = new_res("the indirect ring", (uint64_t)kIndirectSlots * kIndirectStride, false, false);
    dispatch_signature.p = &sig_dispatch, draw_signature.p = &sig_draw;
    fb.consts.p = new_res("the header's template", 256, true, false);
    for (int i = 0; i < 10; i++) fb.consts->w[i] = kHeaderTemplate[i], fb.consts->who[i] = kTemplate;
    for (ID3D12Resource*& p : pools) p = new_res("a pool opened in place", 8192, false, false);
    live_buf = new_res("a live copy", 8192, false, false);
    texture_res = new_res("a texture", 0, false, true);
    upload_res = new_res("the upload ring", 1 << 20, true, false);
    for (int i = 0; i < 9; i++) target_make(targets[i], i >= 6, kTargetW[i], kTargetH[i], i == 0 || i == 3 ? 2 : 1);
    const D3D_PRIMITIVE_TOPOLOGY tri = D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST;
    prog_make(0, false, 1, 0, 0, 14, tri);
    prog_make(1, false, 1, 0, 0, 10, D3D_PRIMITIVE_TOPOLOGY_LINELIST);
    prog_make(2, true, 32, 4, 0, 12, tri);
    prog_make(3, true, 64, 64, 0, 12, tri);
    prog_make(4, true, 128, 0, 0, 8, D3D_PRIMITIVE_TOPOLOGY_POINTLIST);
    prog_make(5, true, 8, 300, 0, 6, tri);
    prog_make(6, true, 1, 4, 0, 6, tri);
    prog_make(7, true, 32, 1600, 0, 10, tri);   // (indirect: 12.75 MB of payloads)
    prog_make(8, true, 1, 300, 0, 1, tri);      // (indirect: 75 MB, past the 64 MB the buffer starts at)
    prog_make(9, false, 1, 0, 1, 4, tri);       // (its fragment stage writes an image)
    prog_make(10, true, 64, 4, 2, 4, tri);      // (its mesh stage writes a storage buffer)
    prog_make(11, true, 16, 400, 3, 2, tri);    // (its task stage stores global memory)
}

int main(int argc, char** argv) {
    mode_name = argc > 1 ? argv[1] : "model";
    const std::string mode = mode_name;
    if (mode != "model" && mode != "nosplit" && mode != "slots" && mode != "env" && mode != "serial" && mode != "gp4")
        fail("no run %s", mode_name);
    gp_mode = mode == "gp4" ? 4 : 0;
    uint64_t seed = 0x6d657368;
    for (const char c : mode) seed = seed * 131 + (unsigned char)c;
    rng.seed(seed);
    split_on = !env_on("RX_D3D12_NO_COPY_SPLIT");
    serial_on = env_on("RX_D3D12_SERIAL");
    env_mode = mode == "env";
    slot_limit = mode == "slots" ? 3 : 16;
    if (split_on != (mode != "nosplit") || serial_on != (mode == "serial") || (env_mode && env_int("RX_D3D12_MESH_BATCH", 0) != 6))
        fail("the %s run with another environment", mode_name);
    host_table.version = MKWVK_API_VERSION;   // (d3d_api.cpp takes a host of its own version only)
    host_table.ab_value = env_mode ? nullptr : ab_value;   // (env: no ab_value asked, the environment's count)
    init();
    if (mode == "model") scenarios();
    stream(next_event + 6000);
    step();
    flush_new();
    if (mesh_batch_pending || !waiting.empty()) fail("a batch still waits after the last list was sent");
    int64_t joined = 0;
    for (const auto& [tag, mm] : members) {
        if (mm.joined && mm.step != 5) fail("member %d never drawn", tag);
        joined += mm.joined;
    }
    if (st_batches != model.batches || st_batched != model.batched || st_batched != joined || st_mesh_fallback != joined)
        fail("the counts: %lld batches of %lld members, %lld drawn by the fallback; the model: %lld of %lld", (long long)st_batches,
             (long long)st_batched, (long long)st_mesh_fallback.load(), (long long)model.batches, (long long)joined);
    for (int r = 0; r < kBatchEnds; r++)
        if (st_batch_ends[r] != model.ends[r])
            fail("%lld batches counted as ended for %s; the model: %lld", (long long)st_batch_ends[r], end_names[r], (long long)model.ends[r]);
    if (st_gp_searching != model.searching)
        fail("%lld members counted as drawn with S's pipelines; the model: %lld", (long long)st_gp_searching, (long long)model.searching);
    if (st_alone_writes != model.alone_writes || st_alone_states != model.alone_states)
        fail("drawn on their own: %lld for a stage writing memory, %lld for targets in other states; the model: %lld, %lld",
             (long long)st_alone_writes, (long long)st_alone_states, (long long)model.alone_writes, (long long)model.alone_states);
    const auto need = [](bool ok, const char* what) {
        if (!ok) fail("the model did not cover %s", what);
    };
    need(model.mesh >= 2000, "a few thousand mesh draws");
    if (mode == "model") {
        need(model.ends[kEndTargets] && model.ends[kEndFull] && model.ends[kEndPayload] && model.ends[kEndOther], "each end of a batch");
        need(model.largest == 16, "a batch of 16");
        need(payload_makes >= 2, "the payload buffer made larger");
        need(model.batched >= 1000 && model.task_members >= 200 && model.indirect_task_members >= 20, "members of each kind");
        need(model.alone_writes && model.alone_states, "mesh draws drawn on their own");
        need(model.split_after >= 20, "draws after a batch waiting");
    }
    if (mode == "nosplit") need(model.nosplit_after >= 10 && model.batches >= 100, "draws after a batch waiting with no split");
    if (mode == "slots") need(model.refused >= 10 && model.largest == 3, "draws with no records slot");
    if (mode == "env") need(model.largest == 6 && model.batches >= 100, "batches of the environment's 6");
    if (mode == "serial") need(!model.batches && model.alone == model.mesh, "no batch");
    if (mode == "gp4")
        need(model.search_batches >= 100 && model.searching_others >= 100, "batches that search, with members that do not search "
             "themselves");
    else
        need(!model.search_batches, "no batch searching but with RX_D3D12_GP_TABLE=4");
    std::printf("%s: %lld mesh draws, %lld in %lld batches of %lld at most; the batches ended by other work %lld, other targets "
                "%lld, full %lld, the payloads' room %lld; %lld drawn on their own (a stage writing memory %lld, targets in other "
                "states %lld, no records slot %lld); the payload buffer made %d times; transitions from a state a take's view gave "
                "the buffer, no GPU work on its list having used it so yet: %lld in batches, the view the work that recorded them "
                "took; %lld in batches, a member's view; %lld elsewhere%s%s\n",
                mode_name, (long long)model.mesh, (long long)model.batched, (long long)model.batches, (long long)model.largest,
                (long long)model.ends[kEndOther], (long long)model.ends[kEndTargets], (long long)model.ends[kEndFull],
                (long long)model.ends[kEndPayload], (long long)model.alone, (long long)model.alone_writes,
                (long long)model.alone_states, (long long)model.refused, payload_makes, (long long)strict_later, (long long)strict_own,
                (long long)strict_other, strict_first[0] ? "; the first of the former: " : "", strict_first);
    return 0;
}
"""

RUNS = [
    ("model", {}),
    ("nosplit", {"RX_D3D12_NO_COPY_SPLIT": "1"}),
    ("slots", {}),
    ("env", {"RX_D3D12_MESH_BATCH": "6"}),
    ("serial", {"RX_D3D12_SERIAL": "1"}),
    ("gp4", {}),
]

HOOK = "if (mesh_batch_pending) mesh_batch_emit();"


def draws_first(emit):
    """The draws (6.) recorded before the mesh stages (4.)"""
    start = emit.find("    // 6. the draws, in the stream's order")
    end = emit.find("    if (drawn_aside) diag_aside_end();")
    four = emit.find("    // 4. the mesh stages")
    if min(start, end, four) < 0 or not four < start < end:
        return None
    return emit[:four] + emit[start:end] + emit[four:start] + emit[end:]


def flag_late(emit):
    """The batch's flag cleared once it has asked for its list"""
    first = "    mesh_batch_pending = false;   // (first: what is recorded below asks for the list)\n"
    ask = "    ID3D12GraphicsCommandList* l = ms.empty() ? nullptr : cmd();\n"
    if emit.count(first) != 1 or emit.count(ask) != 1:
        return None
    return emit.replace(first, "").replace(ask, ask + "    mesh_batch_pending = false;\n")


BROKEN = [
    ("the draws recorded before the mesh stages", "emit", draws_first),
    ("the UAV barrier between the task stages and the mesh stages dropped", "emit", "        br.uav(nullptr);\n", ""),
    ("the payloads' offset not moved on", "batch", "    if (payload) b.payload_used = off + payload;\n", ""),
    ("every member's records in slot 0", "batch", "const uint32_t slot = (uint32_t)b.m.size();", "const uint32_t slot = 0;"),
    ("copy_split_due blind to a batch waiting", "split", "return on && (copied_at == flushes || mesh_batch_pending);",
     "return on && copied_at == flushes;"),
    ("the hook dropped from cmd()", "hook_cmd", HOOK, ""),
    ("the hook dropped from cmd_open()", "hook_open", HOOK, ""),
    ("the hook dropped from cmd_flush()", "hook_flush", HOOK, ""),
    ("the hook dropped from target_free()", "hook_free", HOOK, ""),
    ("the flag cleared after the list is asked for", "emit", flag_late),
    ("the payloads' UAV barrier before the task stages dropped", "emit",
     "    if (tasks && buffer_state(payloads) == D3D12_RESOURCE_STATE_UNORDERED_ACCESS) br.uav(payloads);\n", ""),
    ("a header not set from its template", "emit", "        im.header(records(x));\n", ""),
    ("an indirect draw's 1s not written", "emit", "        im.ones(indirect_args.get(), x.count_at);\n", ""),
    ("the words written past the batch's copies", "immediates", "        if (n) list6(l)->WriteBufferImmediate(n, w, nullptr), list_copied();\n", ""),
    ("=4: a member that does not search itself left on T's in a batch that searches", "emit",
     "if (!gp_two(*x.p) || (!x.spipe && !x.scpipe[0] && !x.scpipe[1])) continue;",
     "if (!gp_two(*x.p) || !x.search || (!x.spipe && !x.scpipe[0] && !x.scpipe[1])) continue;"),
    ("=4: S's draw pipeline not set", "emit", "if (x.spipe && x.spipe->pso) x.pso = x.spipe->pso.get();", ""),
    ("=4: S's task and mesh stages' pipelines not set", "emit",
     "if (x.scpipe[k] && x.scpipe[k]->pso) x.cs[k] = x.scpipe[k]->pso.get();", ""),
]


def hook_of(body):
    """The line of a function's body that records a batch waiting (its hook): nothing when it has none"""
    return next((line for line in body.splitlines() if "mesh_batch_emit" in line), "")


def cuts_of():
    draw = DRAW.read_text(encoding="utf-8")
    device = DEVICE.read_text(encoding="utf-8")
    texture = TEXTURE.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    shader = SHADER.read_text(encoding="utf-8")
    one = block(draw, "static bool mesh_one(")
    join = "bool mesh_batch_join(MeshMember& x, uint32_t most, uint64_t payload) {"
    batch = between(draw, "struct MeshMember {", "// ---------------------------------------------------------------- the mesh draws' immediate writes")
    if batch.count(join) != 1:
        raise SystemExit("FAIL: %r is not once in the batch's code (reshaped? update the check with the source)" % join)
    return {
        "spirv": between(SPIRV.read_text(encoding="utf-8"), "constexpr u32 NUM_TEXTURE_SCALING_WORDS",
                         "constexpr u64 MESH_FALLBACK_POOL_OFFSET"),
        "runtime_data": "\n".join(block(DXIL.read_text(encoding="utf-8"), m) + ";" for m in
                                  ("struct dxil_spirv_compute_runtime_data {", "struct dxil_spirv_vertex_runtime_data {")),
        "shader_consts": between(shader, "enum RegClass", ";") + ";\n" + between(shader, "constexpr uint32_t kPushWords", ";") + ";",
        "draw_consts": between(draw, "constexpr uint32_t kRuntimeWords", ";") + ";\n" + between(draw, "constexpr UINT kTables", ";") + ";",
        "env": block(device, "bool env_on(const char* name) {") + "\n" + block(device, "int env_int(const char* name, int otherwise) {"),
        "views": between(draw, "constexpr uint64_t kRecordsView", "constexpr uint64_t kBlocksMax"),
        "counters": between(draw, "uint64_t flushes = 0;", "\nstd::atomic<int64_t> st_drawn"),
        "ends": between(draw, "enum BatchEnd", "std::atomic<int64_t> st_pending"),
        "buffer": between(draw, "struct BufferUse {", "void blocks_copy("),
        "tables": block(draw, "struct Tables {") + ";",
        "view_gpu_at": block(draw, "D3D12_GPU_DESCRIPTOR_HANDLE view_gpu_at(uint64_t slot) {"),
        "gp": between(draw, "enum GpWhy {", "/// (storage_view) A binding in a live copy") +
              between(draw, "/// A push block's page table word", "/// A storage buffer's raw UAV at"),
        "split": "\n\n".join([block(draw, "bool copy_split_due() {"), block(draw, "void copy_split(bool global) {"),
                              "template <class F>\n" + block(draw, "bool take_all(F&& take")]),
        "set_tables": "\n\n".join(block(draw, m) for m in (
            "void set_stage_tables(ID3D12GraphicsCommandList* l, bool compute, size_t k, const Tables& t) {",
            "void set_tables(ID3D12GraphicsCommandList* l, bool compute, const Program& p, const Tables* t) {",
            "void set_heaps(ID3D12GraphicsCommandList* l) {",
            "void set_pso(ID3D12GraphicsCommandList* l, ID3D12PipelineState* pso) {",   # (6e7b2991)
            "void set_topology(ID3D12GraphicsCommandList* l, D3D12_PRIMITIVE_TOPOLOGY t) {")),
        "depth_sampled": between(internal, "constexpr D3D12_RESOURCE_STATES kDepthSampled", ";") + ";",
        "attachment": block(internal, "struct Attachment {") + ";",
        "target_level_state": block(texture, "void target_level_state(Target* t, uint32_t first, uint32_t count, D3D12_RESOURCE_STATES to) {"),
        "target_level_is": block(texture, "bool target_level_is(const Target* t, uint32_t level, D3D12_RESOURCE_STATES s) {"),
        "targets": "\n\n".join([
            block(draw, "struct DrawTargets {") + ";",
            block(draw, "struct BoundTargets {") + " bound_targets;",
            block(draw, "const DrawTargets& bound_as("),
            block(draw, "bool stage_writes_memory(const Stage& st) {"),
            block(draw, "struct BindState {") + ";",
            block(draw, "struct BindKept {") + ";",
            block(draw, "template <class S>\nvoid targets_set("),
            block(draw, "void bind_targets(ID3D12GraphicsCommandList* l, const State& s, const DrawTargets& g,"),
        ]),
        "list_copied": block(draw, "void list_copied() {"),
        "ring": between(draw, "constexpr uint32_t kIndirectSlots", "bool indirect_ready() {"),
        "fallback": block(draw, "struct Fallback {") + " fb;\n" + between(draw, "constexpr uint64_t kOnesAt", "\n"),
        "template": between(draw, "constexpr uint32_t kHeaderTemplate[10] = ", ";"),
        "immediates": block(draw, "struct Immediates {") + ";",
        "compute_runtime": block(draw, "void compute_runtime(ID3D12GraphicsCommandList* l, uint32_t x, uint32_t y, uint32_t z) {"),
        "batch": batch.replace(join, join.replace("mesh_batch_join(", "mesh_batch_join_cut(")),
        "emit": block(draw, "void mesh_batch_emit() {").replace("void mesh_batch_emit() {", "void mesh_batch_emit_cut() {"),
        "mesh_one_most": between(one, "const uint32_t batch_most = mesh_batch_most();", "// what it takes from the rings"),
        "mesh_one_batch": block(one, "if (batchable) {"),
        "hook_cmd": hook_of(block(device, "ID3D12GraphicsCommandList* cmd() {")),
        "hook_open": hook_of(block(device, "ID3D12GraphicsCommandList* cmd_open() {")),
        "hook_flush": hook_of(block(device, "uint64_t cmd_flush() {")),
        "hook_free": hook_of(block(texture, "void target_free(Target* y) {")),
    }


def edited(text, edit):
    """text with a broken variant's edit: None when the edit no longer applies"""
    if callable(edit[0]):
        return edit[0](text)
    old, new = edit
    return text.replace(old, new) if text.count(old) == 1 else None


def run(command, env=None, timeout=300):
    try:
        r = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 1, "timed out after %d s" % timeout
    return r.returncode, (r.stdout + r.stderr).strip()


def build(cxx, folder, cuts, name):
    source = folder / (name + ".cpp")
    source.write_text(re.sub(r"@(\w+)@", lambda m: cuts[m.group(1)], HARNESS), encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-Wno-unused-const-variable",   # (emit_spirv.h's constants this leaves unused)
                   "-I", str(ROOT / "gpu" / "vk"), str(source), "-o", str(exe)]
                  + (["-static"] if os.name == "nt" else []))   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    return exe, (None if rc == 0 else out)


def check(cxx, folder, cuts, name, every):
    """What is wrong with the batches built from these cuts (every run's; a broken variant's: up to its first failing run), and
    each passing run's counts"""
    exe, error = build(cxx, folder, cuts, name)
    if error:
        return ["it does not build:\n" + error[:3000]], []
    problems, lines = [], []
    for mode, env in RUNS:
        e = {k: v for k, v in os.environ.items() if not k.startswith("RX_D3D12_") and k != "HOS_AB"}
        e.update(env)
        rc, out = run([str(exe), mode], env=e)
        if rc:
            problems.append(out[out.index("FAIL:"):][:1500] if "FAIL:" in out else "%s run: exit %d without failing a check: %s"
                            % (mode, rc, out[-1500:]))
            if not every:
                break
        else:
            lines.append(out.splitlines()[-1] if out else mode)
    return problems, lines


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each run's counts and each broken variant's first failure")
    args = p.parse_args()
    cuts = cuts_of()
    failed = []
    for key, where in (("hook_cmd", "cmd()"), ("hook_open", "cmd_open()"), ("hook_flush", "cmd_flush()"), ("hook_free", "target_free()")):
        if HOOK not in cuts[key]:
            failed.append("%s has no hook that records a batch waiting first (%r)" % (where, HOOK))
    with tempfile.TemporaryDirectory(prefix="d3d12-mesh-batch-") as temporary:
        folder = Path(temporary)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(len(BROKEN) + 1, os.cpu_count() or 4))) as pool:
            base = pool.submit(check, args.cxx, folder, cuts, "batch", True)
            variants = []
            for i, (what, key, *edit) in enumerate(BROKEN):
                changed = edited(cuts[key], edit)
                if changed is None:
                    failed.append("the broken variant %r no longer applies (its text is not in the source once): update the test" % what)
                    continue
                variants.append((what, pool.submit(check, args.cxx, folder, dict(cuts, **{key: changed}), "broken%d" % i, False)))
            problems, lines = base.result()
            failed += ["the batches: " + x for x in problems]
            if problems:
                for _, future in variants:
                    future.cancel()
            for line in lines if args.verbose else ():
                print(line)
            for what, future in variants:
                if future.cancelled():
                    continue
                found, _ = future.result()
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found[0].startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found[0]))
                elif not found[0].startswith("FAIL:"):
                    failed.append("the broken variant %r ended without failing a check: %s" % (what, found[0]))
                elif args.verbose:
                    print("%s: %s" % (what, found[0].splitlines()[0][:300]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    counts = next((line for line in lines if line.startswith("model:")), "")
    print("PASS: mesh batches recorded as the stream's draws joined them: each member's steps in order, its draw in the stream's "
          "order with its own state, targets and arguments on the list it joined on, a barrier wherever GPU work's writes meet "
          "other work, each end where it is due and counted, a batch waiting recorded before anything else on its list; %s; "
          "%d broken variants fail" % (counts.split(": ", 1)[-1].split(";")[0], len(BROKEN)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
