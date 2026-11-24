"""The Direct3D 12 back end's draws that sample one of their own colour targets (gpu/d3d12/d3d_texture.cpp texture_srv,
gpu/d3d12/d3d_draw.cpp bind_targets): no draw samples a subresource of a colour target while it is in RENDER_TARGET, unless
it writes the very level it samples, and a draw that samples one target and draws into another is barriered as before.

GPU-based validation reported error 1358 in the save's loading: a pixel stage read a subresource of a 128x128x6 cube target
through its SRV in RENDER_TARGET. Each draw took its tables first (texture_srv moves the levels a view covers to the
shader-resource states) and bound its targets after (bind_targets moves the level each colour view draws into, all its
layers, to RENDER_TARGET): a draw that samples the target it draws into, with a view over the level drawn, read that level
in RENDER_TARGET. texture_srv, target_level_state, view_levels, target_sampled, the texture key, bind_targets, the draw
targets' struct and the draw routes' colour_note, colour_taken and bound_as are cut out of the source and run here, a draw's
order as the routes have it, on a stand-in command list that keeps a state per subresource and checks each barrier's
StateBefore against it:
  - a cube of 8 levels and 6 layers drawn level by level, each level's draw sampling the cube through a view of all its
    levels (the ambient light's cube), and through a view of levels 2 to 7: no subresource the SRV covers is in
    RENDER_TARGET when the draw is made, the SRV covers the levels before the one drawn, from the view's first, and the
    level drawn is in RENDER_TARGET;
  - a one-level 1920x1080 target bound at a slot the draw does not write (its colour write mask 0) and sampled: it is not
    bound (the null view at its slot) and it is in a shader-resource state, while the target at the next slot is bound;
  - a draw that samples A and draws into B (a chain of 4 levels and 6 layers read at one level, a one-level target
    drawn) makes the same barriers, in the same order, as the same draw made in the base's order (no colour target noted);
  - a draw that samples, at the level it draws into, a target it writes (a feedback loop: no D3D12 state allows it) is
    bound as before, counted, and its program named in the log once;
  - 4,000 draws over 6 targets of 1, 3 or 8 levels and 1 or 6 layers, at random levels and write masks, sampling random
    views of them: each barrier from the state its subresources were in, every bound colour view's level in
    RENDER_TARGET, and every subresource an SRV covers in a shader-resource state unless the draw was counted as one
    that samples a target where it writes it;
  - draw_one, mesh_one and mesh_native_one note their colour targets before the draw's tables are taken and bind what
    colour_taken left (bound_as).

    python -I -B tests/test_d3d12_colour_sampled.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
TEXTURE_SRV = ("bool texture_srv(const nvn_tex* t, const nvn_view* v, D3D12_SRV_DIMENSION dim, D3D12_CPU_DESCRIPTOR_HANDLE at, "
               "int id,\n                 uint32_t version) {")
BIND_TARGETS = "void bind_targets(ID3D12GraphicsCommandList* l, const State& s, const DrawTargets& g,"
# (each route: its marker, the call that takes its draw's tables, and the bind of its targets)
ROUTES = [
    ("static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {",
     "program_tables(s, *p, tables)"),
    ("static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {",
     "program_tables(s, *p, gt)"),
    ("int mesh_native_one(const State& s, const Attachment& depth, const MeshArgs& m, const Program& p, const DrawTargets& tg,",
     "stage_tables(s, *as, &t[0])"),
]
BIND = "bind_targets(l, s, bound_as(tg, unbound, &own), depth, vp, depth_read);"
# (mesh_one's draw that joins a mesh batch, RX_D3D12_MESH_BATCH: what bound_as leaves of its targets, kept to be bound as the
# batch is recorded)
KEPT = ("x.g = bound_as(tg, unbound, &own);", "bind_targets(nullptr, s, x.g, depth, unused, depth_read, &x.bind);")

# (a source with no colour_note binds its targets as it did: the draw's order run here is then the base's)
BASE_ROUTE = r"""
struct DrawColour {};
void colour_note(const DrawTargets&, const D3D12_BLEND_DESC&) {}
uint8_t colour_taken(uint64_t, const DrawTargets&) { return 0; }
const DrawTargets& bound_as(const DrawTargets& g, uint8_t, DrawTargets*) { return g; }
"""

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// (the D3D12 and NVN parts the cuts reach, as their headers name them)
typedef unsigned UINT;
typedef int BOOL;
typedef long LONG;
typedef size_t SIZE_T;
#define FALSE 0
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R16G16B16A16_TYPELESS = 9, DXGI_FORMAT_R16G16B16A16_FLOAT = 10,
                   DXGI_FORMAT_R11G11B10_FLOAT = 26, DXGI_FORMAT_R8G8B8A8_TYPELESS = 27, DXGI_FORMAT_R8G8B8A8_UNORM = 28,
                   DXGI_FORMAT_R9G9B9E5_SHAREDEXP = 67 };
enum D3D12_SRV_DIMENSION { D3D12_SRV_DIMENSION_TEXTURE2D = 4, D3D12_SRV_DIMENSION_TEXTURECUBE = 9 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_RENDER_TARGET = 0x4,
                             D3D12_RESOURCE_STATE_DEPTH_WRITE = 0x10, D3D12_RESOURCE_STATE_DEPTH_READ = 0x20,
                             D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE = 0x40,
                             D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80 };
enum D3D12_RESOURCE_BARRIER_TYPE { D3D12_RESOURCE_BARRIER_TYPE_TRANSITION = 0 };
enum D3D12_RESOURCE_DIMENSION { D3D12_RESOURCE_DIMENSION_TEXTURE2D = 3, D3D12_RESOURCE_DIMENSION_TEXTURE3D = 4 };
constexpr UINT D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES = 0xffffffffu;
struct D3D12_CPU_DESCRIPTOR_HANDLE { SIZE_T ptr; };
struct D3D12_VIEWPORT { float TopLeftX, TopLeftY, Width, Height, MinDepth, MaxDepth; };
struct D3D12_RECT { LONG left, top, right, bottom; };
struct D3D12_RENDER_TARGET_BLEND_DESC { BOOL BlendEnable; uint8_t RenderTargetWriteMask; };
struct D3D12_BLEND_DESC { BOOL AlphaToCoverageEnable, IndependentBlendEnable; D3D12_RENDER_TARGET_BLEND_DESC RenderTarget[8]; };
struct ID3D12Resource { long id; uint32_t levels, layers; };
struct D3D12_RESOURCE_DESC { D3D12_RESOURCE_DIMENSION Dimension; uint32_t DepthOrArraySize; };
struct D3D12_RESOURCE_TRANSITION_BARRIER {
    ID3D12Resource* pResource;
    UINT Subresource;
    D3D12_RESOURCE_STATES StateBefore, StateAfter;
};
struct D3D12_RESOURCE_BARRIER { D3D12_RESOURCE_BARRIER_TYPE Type; int Flags; D3D12_RESOURCE_TRANSITION_BARRIER Transition; };
template <class T> struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
enum { NVN_TEXTURE_TARGET_2D = 1, NVN_TEXTURE_TARGET_3D = 2, NVN_TEXTURE_TARGET_2D_ARRAY = 5, NVN_TEXTURE_TARGET_RECTANGLE = 7,
       NVN_TEXTURE_TARGET_CUBEMAP = 8, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY = 9, NVN_TEXTURE_TARGET_BUFFER = 10 };
enum { NVN_FORMAT_RGBA8 = 0x25, NVN_FORMAT_RGBA16F = 0x30, NVN_FORMAT_R11G11B10F = 0x40, NVN_FORMAT_RGB9E5F = 0x41 };
struct nvn_texdesc {
    int target = NVN_TEXTURE_TARGET_2D, format = 0;
    uint32_t width = 0, height = 0, depth = 1, levels = 1;
    int samples = 1;
    uint32_t stride = 0;
};
struct nvn_texlayout {
    uint32_t layers = 1, tileH = 4, tileD = 0;
    uint64_t size = 0;
};
struct nvn_tex {
    uint64_t gpu = 0;
    nvn_texdesc d;
    nvn_texlayout L;
};
typedef struct {   // (gpu/render/rx_nvn.h's)
    uint8_t set_levels : 1, set_layers : 1, set_format : 1, set_target : 1, set_swizzle : 1, pad0 : 3;
    uint8_t base_level, nlevels, target; uint16_t min_layer, nlayers; uint16_t format; uint8_t swz[4]; uint8_t pad1[2];
} nvn_view;
bool nvn_tex_is_linear(const nvn_texdesc*) { return false; }
struct Host {
    uint32_t tex_linear_stride(const nvn_texdesc*) { return 0; }
} the_host, *host = &the_host;

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
std::vector<std::string> logged;
void logf(const char* f, ...) {
    char b[512];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    logged.push_back(b);
}
struct Dev {
    bool lost = false;
} dev;
long st_refused = 0;
uint64_t flushes = 0;

// ---- formats and states: what the cuts call of d3d_texture.cpp, as stand-ins
DXGI_FORMAT family(DXGI_FORMAT f) {
    switch (f) {
    case DXGI_FORMAT_R8G8B8A8_UNORM: case DXGI_FORMAT_R8G8B8A8_TYPELESS: return DXGI_FORMAT_R8G8B8A8_TYPELESS;
    case DXGI_FORMAT_R16G16B16A16_FLOAT: case DXGI_FORMAT_R16G16B16A16_TYPELESS: return DXGI_FORMAT_R16G16B16A16_TYPELESS;
    default: return f;
    }
}
struct SampleFormat {
    DXGI_FORMAT res = DXGI_FORMAT_UNKNOWN, view = DXGI_FORMAT_UNKNOWN;
    uint8_t widen = 0;   // (what key_of reads of the upload: none of these formats is widened or decoded)
    bool astc = false;
};
SampleFormat sample_format(int f) {
    SampleFormat s;
    s.view = f == NVN_FORMAT_RGBA8 ? DXGI_FORMAT_R8G8B8A8_UNORM : f == NVN_FORMAT_RGBA16F ? DXGI_FORMAT_R16G16B16A16_FLOAT
           : f == NVN_FORMAT_R11G11B10F ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_UNKNOWN;
    s.res = family(s.view);
    return s;
}
UINT mapping(const nvn_texdesc&, const nvn_view*, const SampleFormat&) { return 0x1688; }
struct SrvCache {};
constexpr D3D12_RESOURCE_STATES kSampled =
    (D3D12_RESOURCE_STATES)(D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE | D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
constexpr D3D12_RESOURCE_STATES kDepthSampled =
    (D3D12_RESOURCE_STATES)(D3D12_RESOURCE_STATE_DEPTH_READ | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE |
                            D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);

// ---- the render targets (d3d_internal.h's Target, what the cuts read of it)
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool depth = false, stencil = false;
    Ref<ID3D12Resource> res;
    uint32_t levels = 1;
    std::vector<D3D12_RESOURCE_STATES> level_states;
    uint64_t used = 0, used_present = 0, upload_gen = 0;
    bool drawn = false, e5 = false, castable = false;
    SrvCache srvs;
};
struct Attachment {
    Target* t = nullptr;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    uint32_t level = 0;
};
Target* draw_depth = nullptr;
uint32_t draw_depth_level = 0;
bool draw_depth_sampled = false;
uint64_t targets_now = 0, use_count = 0, found_gen = 1;
std::unordered_map<uint64_t, std::vector<std::unique_ptr<Target>>> targets;
void target_refresh(Target*, const nvn_tex*, const SampleFormat&) {}
bool storage_written_since(uint64_t, uint64_t, uint64_t) { return false; }
void dump_note(const Target*) {}
D3D12_RESOURCE_DESC desc_of(ID3D12Resource* r) { return {D3D12_RESOURCE_DIMENSION_TEXTURE2D, r->layers}; }
uint32_t res_layers(const D3D12_RESOURCE_DESC& rd) { return rd.DepthOrArraySize; }
long rendered = 0;
void target_rendered(Target*) { rendered++; }
D3D12_CPU_DESCRIPTOR_HANDLE depth_view_read_only(const Attachment&) { return {0}; }
struct ViewHeap {
    uint64_t changes = 0;
} rtv_heap, dsv_heap;
D3D12_CPU_DESCRIPTOR_HANDLE null_rtv{0x7700};

// ---- the command list: a state per subresource of each resource, each barrier checked against it
struct State {   // (d3d_internal.h's, what bind_targets reads of it)
    float viewport[16][4]{};
    float depth_near = 0.0f, depth_far = 1.0f;
    int32_t scissor[4]{0, 0, 0, 0};
    uint32_t stencil_ref[2]{0, 0};
    float blend_color[4]{};
};
struct Barrier {
    long res;
    UINT sub;
    int before, after;
    bool operator==(const Barrier& o) const { return res == o.res && sub == o.sub && before == o.before && after == o.after; }
};
struct List {
    std::map<const ID3D12Resource*, std::vector<int>> sub;   // (level + layer * levels)
    std::vector<Barrier> barriers;
    UINT nrt = 0;
    SIZE_T rtv[8]{};
    const char* what = "";
    void ResourceBarrier(UINT n, const D3D12_RESOURCE_BARRIER* bs) {
        for (UINT k = 0; k < n; k++) {
            const D3D12_RESOURCE_TRANSITION_BARRIER& b = bs[k].Transition;
            std::vector<int>& s = sub[b.pResource];
            CHECK(!s.empty(), "%s: a barrier on a resource the list does not know", what);
            barriers.push_back({b.pResource->id, b.Subresource, (int)b.StateBefore, (int)b.StateAfter});
            const bool all = b.Subresource == D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
            for (size_t i = 0; i < s.size(); i++) {
                if (!all && i != b.Subresource) continue;
                CHECK(s[i] == (int)b.StateBefore, "%s: a barrier on resource %ld subresource %zu from %#x, it is in %#x", what,
                      b.pResource->id, i, (unsigned)b.StateBefore, (unsigned)s[i]);
                s[i] = (int)b.StateAfter;
            }
            CHECK(all || b.Subresource < s.size(), "%s: a barrier on subresource %u of %zu", what, b.Subresource, s.size());
        }
    }
    void OMSetRenderTargets(UINT n, const D3D12_CPU_DESCRIPTOR_HANDLE* h, BOOL, const D3D12_CPU_DESCRIPTOR_HANDLE*) {
        nrt = n;
        for (UINT i = 0; i < n && i < 8; i++) rtv[i] = h[i].ptr;
    }
    void RSSetViewports(UINT, const D3D12_VIEWPORT*) {}
    void RSSetScissorRects(UINT, const D3D12_RECT*) {}
    void OMSetBlendFactor(const float*) {}
    void OMSetStencilRef(UINT) {}
} list;
typedef List ID3D12GraphicsCommandList;
ID3D12GraphicsCommandList* cmd() { return &list; }

// ---- what texture_srv made of the views: the resource and the levels each SRV covers (make_srv's reading of the view)
struct Srv {
    const ID3D12Resource* res;
    uint32_t level0, nlevels;
};
std::vector<Srv> srvs;
bool make_srv(ID3D12Resource* res, DXGI_FORMAT, UINT, const nvn_view* v, D3D12_SRV_DIMENSION, D3D12_CPU_DESCRIPTOR_HANDLE, SrvCache*) {
    const uint32_t levels = std::max(1u, res->levels);
    const uint32_t level0 = std::min<uint32_t>(v && v->set_levels ? v->base_level : 0, levels - 1);
    const uint32_t n = std::clamp<uint32_t>(v && v->set_levels && v->nlevels ? v->nlevels : levels - level0, 1, levels - level0);
    srvs.push_back({res, level0, n});
    return true;
}
void refused(const char*, const nvn_tex*, D3D12_SRV_DIMENSION) { CHECK(false, "a view of a render target refused"); }

// ---- gpu/d3d12/d3d_texture.cpp, cut: the key, what texture_srv found, the states
@@KEY@@;
@@KEY_HASH@@;
struct Tex {
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;
    uint64_t gpu_wrote = 0;
    SrvCache srvs;
};
std::unordered_map<Key, std::unique_ptr<Tex>, KeyHash> sampled;
std::atomic<int> memos_now{0};   // (d3d_draw.cpp's RX_D3D12_MEMOS: texture_srv's memo by texture id, off: no id is given here)
@@FOUND@@
Tex* tex_make(const nvn_tex*, const SampleFormat&, std::unique_ptr<Tex>&) { return nullptr; }
void tex_used(Tex*) {}
bool tex_refresh(Tex*) { return true; }
void transition(ID3D12Resource*, D3D12_RESOURCE_STATES& state, D3D12_RESOURCE_STATES to) { state = to; }
@@BARRIER_KIND@@;
void count_barriers(BarrierKind, int64_t) {}   // (the barriers counted for the 5 s line)
@@VIEW_LEVELS@@
@@TARGET_LEVEL_STATE@@
@@KEY_OF@@
@@TARGET_SAMPLED@@

// ---- gpu/d3d12/d3d_draw.cpp, cut: the draw's targets, and what the routes do with its colour targets
@@DRAW_TARGETS@@;
@@BOUND@@
@@COLOUR@@
@@TEXTURE_SRV_DECL@@;   // (d3d_internal.h's, its defaults: texture_view gives the id and version, the RGB9E5 call neither)
@@TEXTURE_SRV@@
@@BIND_TARGETS@@

// ---- the checks
std::vector<std::unique_ptr<ID3D12Resource>> resources;
Target* make_target(uint64_t gpu, uint32_t w, uint32_t h, uint32_t layers, uint32_t levels, int target) {   // (target_for)
    auto x = std::make_unique<Target>();
    x->gpu = gpu, x->d.target = target, x->d.width = w, x->d.height = h, x->d.depth = layers, x->d.levels = levels;
    x->d.format = NVN_FORMAT_RGBA16F, x->format = DXGI_FORMAT_R16G16B16A16_FLOAT, x->levels = levels;
    resources.push_back(std::make_unique<ID3D12Resource>(ID3D12Resource{(long)resources.size(), levels, layers}));
    x->res.p = resources.back().get();
    x->level_states.assign(levels, D3D12_RESOURCE_STATE_RENDER_TARGET);
    list.sub[x->res.p].assign((size_t)levels * layers, D3D12_RESOURCE_STATE_RENDER_TARGET);
    x->used = ++use_count;
    auto& at = targets[gpu];
    at.push_back(std::move(x));
    found_gen++;
    return at.back().get();
}
nvn_tex tex_of(const Target* t) {
    nvn_tex x;
    x.gpu = t->gpu, x.d = t->d, x.L.layers = t->d.depth, x.L.size = (uint64_t)t->d.width * t->d.height * 8 * t->d.depth;
    return x;
}
nvn_view levels_view(uint32_t base, uint32_t n) {   // (n 0: all from base)
    nvn_view v{};
    v.set_levels = 1, v.base_level = (uint8_t)base, v.nlevels = (uint8_t)n;
    return v;
}
D3D12_CPU_DESCRIPTOR_HANDLE rtv_of(const Target* t, uint32_t level) { return {0x100000 + (SIZE_T)t->res.p->id * 64 + level}; }
struct Sampled {
    const Target* t;
    nvn_view v;
    bool whole;   // (no view: all its levels)
};
struct Made {   // (what a draw left: its SRVs, whether it counted a feedback loop)
    std::vector<Srv> srvs;
    bool feedback;
    DrawTargets g;
};
int64_t feedback_seen = 0;   // (the draws counted as sampling a target where they write it)
// A draw as the routes make it: its colour targets noted (noted: else the base's order, none), its textures' SRVs made, then
// its targets bound
Made draw(const char* what, uint64_t program, std::vector<std::pair<Target*, uint32_t>> colour, const uint8_t masks[8],
          const std::vector<Sampled>& sampled_views, bool noted = true) {
    list.what = what;
    DrawTargets g;
    D3D12_BLEND_DESC blend{};
    blend.IndependentBlendEnable = 1;
    for (size_t i = 0; i < colour.size(); i++) {
        g.ct[i] = colour[i].first, g.ct_level[i] = colour[i].second, g.rtvh[i] = rtv_of(colour[i].first, colour[i].second);
        g.nrt = (UINT)i + 1, g.width = colour[i].first->d.width >> colour[i].second, g.height = colour[i].first->d.height >> colour[i].second;
        blend.RenderTarget[i].RenderTargetWriteMask = masks[i];
    }
    if (noted) colour_note(g, blend);
    srvs.clear();
    for (const Sampled& s : sampled_views) {
        const nvn_tex t = tex_of(s.t);
        texture_srv(&t, s.whole ? nullptr : &s.v,
                    s.t->d.target == NVN_TEXTURE_TARGET_CUBEMAP ? D3D12_SRV_DIMENSION_TEXTURECUBE : D3D12_SRV_DIMENSION_TEXTURE2D,
                    D3D12_CPU_DESCRIPTOR_HANDLE{0x1000});
    }
    const int64_t before = feedback_seen;
    const uint8_t unbound = colour_taken(program, g);
    @@COUNT_FEEDBACK@@
    DrawTargets own;
    const DrawTargets& b = bound_as(g, unbound, &own);
    State st;
    D3D12_VIEWPORT vp[16];
    Attachment depth;
    bind_targets(&list, st, b, depth, vp, false);
    // every bound colour view's level in RENDER_TARGET (all its layers)
    for (UINT i = 0; i < g.nrt; i++) {
        if (list.rtv[i] == null_rtv.ptr) continue;
        const Target* t = g.ct[i];
        const std::vector<int>& s = list.sub[t->res.p];
        for (uint32_t a = 0; a < t->d.depth; a++)
            CHECK(s[g.ct_level[i] + a * t->levels] == D3D12_RESOURCE_STATE_RENDER_TARGET,
                  "%s: the colour view at slot %u (level %u) is bound with layer %u in %#x", what, i, g.ct_level[i], a,
                  (unsigned)s[g.ct_level[i] + a * t->levels]);
    }
    return {srvs, feedback_seen != before, g};
}
// The subresources an SRV covers that are in RENDER_TARGET, or in no shader-resource state, as the draw is made
int not_sampled(const Srv& v, int* rt) {
    const std::vector<int>& s = list.sub[v.res];
    int n = 0;
    *rt = 0;
    for (uint32_t m = v.level0; m < v.level0 + v.nlevels; m++)
        for (uint32_t a = 0; a < v.res->layers; a++) {
            const int st = s[m + a * v.res->levels];
            if (st & D3D12_RESOURCE_STATE_RENDER_TARGET) ++*rt;
            if (!(st & D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE)) n++;
        }
    return n;
}

// (a case's last line: what it checked, or how many of its checks failed: CHECK prints the first 20 of all)
void verdict(int bad0, const char* what) {
    if (bad == bad0) printf("%s: checked\n", what);
    else printf("FAIL: %s: %d checks failed\n", what, bad - bad0);
}

void cube() {   // (a cube of 8 levels drawn level by level, each level reading the cube through a view of all its levels)
    const int bad0 = bad;
    Target* c = make_target(0x80000000ull, 128, 128, 6, 8, NVN_TEXTURE_TARGET_CUBEMAP);
    const uint8_t write[8] = {0xF};
    for (int pass = 0; pass < 2; pass++) {   // (a view of all its levels; a view of levels 2 to 7)
        const uint32_t base = pass ? 2 : 0;
        draw("the cube's level 0", 1, {{c, 0}}, write, {});
        for (uint32_t L = 1; L < 8; L++) {
            char what[96];
            snprintf(what, sizeof what, "the cube's level %u drawn, sampled through a view of levels %u to 7", L, base);
            const Made m = draw(what, 1, {{c, L}}, write, {{c, levels_view(base, 0), pass == 0}});
            CHECK(m.srvs.size() == 1, "%s: %zu SRVs made", what, m.srvs.size());
            if (m.srvs.empty()) continue;
            // (L == base: the view starts at the level drawn, which the draw writes: a feedback loop, left as it is and counted)
            CHECK(m.feedback == (L == base), "%s: %s as a draw that samples where it writes", what, m.feedback ? "counted" : "not counted");
            if (L == base) continue;
            int rt = 0;
            const int off = not_sampled(m.srvs[0], &rt);
            CHECK(!off && !rt, "%s: %d subresources the SRV covers are in RENDER_TARGET, %d in no shader-resource state", what, rt,
                  off);
            if (L > base)
                CHECK(m.srvs[0].level0 == base && m.srvs[0].nlevels == L - base, "%s: the SRV covers levels %u to %u (want %u to %u)",
                      what, m.srvs[0].level0, m.srvs[0].level0 + m.srvs[0].nlevels - 1, base, L - 1);
        }
    }
    verdict(bad0, "a cube of 8 levels and 6 layers drawn level by level and sampled");
}

void not_written() {   // (a target at a slot the draw does not write, sampled: not bound, in a shader-resource state)
    const int bad0 = bad;
    Target* a = make_target(0x90000000ull, 1920, 1080, 1, 1, NVN_TEXTURE_TARGET_2D);
    Target* b = make_target(0x91000000ull, 1920, 1080, 1, 1, NVN_TEXTURE_TARGET_2D);
    const uint8_t masks[8] = {0, 0xF};
    const char* what = "a 1920x1080 target bound, not written and sampled";
    const Made m = draw(what, 2, {{a, 0}, {b, 0}}, masks, {{a, nvn_view{}, true}});
    CHECK(list.nrt == 2 && list.rtv[0] == null_rtv.ptr, "%s: it is bound (slot 0 holds %#zx, not the null view)", what, list.rtv[0]);
    CHECK(list.nrt == 2 && list.rtv[1] == rtv_of(b, 0).ptr, "%s: the target the draw writes is not bound at slot 1", what);
    int rt = 0;
    const int off = m.srvs.empty() ? -1 : not_sampled(m.srvs[0], &rt);
    CHECK(!off && !rt && list.sub[a->res.p][0] == kSampled, "%s: it is in %#x", what, (unsigned)list.sub[a->res.p][0]);
    CHECK(!m.feedback, "%s: counted as a draw that samples where it writes", what);
    verdict(bad0, "a target bound at a slot not written and sampled");
}

void other() {   // (a draw that samples A and draws into B: the barriers the base's order makes)
    const int bad0 = bad;
    std::vector<Barrier> made[2];
    for (int k = 0; k < 2; k++) {
        list.barriers.clear();
        Target* a = make_target(0xA0000000ull + (uint64_t)k * 0x1000000, 256, 256, 6, 4, NVN_TEXTURE_TARGET_2D_ARRAY);
        Target* b = make_target(0xB0000000ull + (uint64_t)k * 0x1000000, 1920, 1080, 1, 1, NVN_TEXTURE_TARGET_2D);
        const uint8_t write[8] = {0xF};
        draw("A's level 2 drawn", 3, {{a, 2}}, write, {}, k == 0);
        draw("B sampled", 3, {{a, 0}}, write, {{b, nvn_view{}, true}}, k == 0);
        const size_t from = list.barriers.size();
        draw("A's level 2 sampled while B is drawn", 3, {{b, 0}}, write, {{a, levels_view(2, 1), false}}, k == 0);
        made[k].assign(list.barriers.begin() + (long)from, list.barriers.end());
        for (Barrier& x : made[k]) x.res -= (long)a->res.p->id;   // (the two runs' resources, numbered alike)
    }
    CHECK(made[0] == made[1], "a draw that samples A and draws into B: %zu barriers, %zu in the base's order, or others", made[0].size(),
          made[1].size());
    CHECK(made[1].size() == 6 + 1, "a draw that samples A's level 2 and draws into B: %zu barriers (6 layers of A's level, B)",
          made[1].size());
    printf("a draw that samples A and draws into B: %zu barriers (in the base's order %zu)\n", made[0].size(), made[1].size());
    verdict(bad0, "a draw that samples A and draws into B");
}

void loop() {   // (a draw that samples, at the level it draws into, a target it writes: bound as before, counted, named once)
    const int bad0 = bad;
    Target* t = make_target(0xC0000000ull, 640, 360, 1, 1, NVN_TEXTURE_TARGET_2D);
    const uint8_t write[8] = {0xF};
    const size_t lines = logged.size();
    const int64_t seen = feedback_seen;
    for (int i = 0; i < 3; i++) draw("a feedback loop", 0x1234, {{t, 0}}, write, {{t, nvn_view{}, true}});
    draw("a feedback loop, another program", 0x5678, {{t, 0}}, write, {{t, nvn_view{}, true}});
    CHECK(list.rtv[0] == rtv_of(t, 0).ptr && list.sub[t->res.p][0] == D3D12_RESOURCE_STATE_RENDER_TARGET,
          "a draw that samples a target where it writes it: not bound in RENDER_TARGET as before");
    CHECK(feedback_seen - seen == 4, "4 draws that sample a target where they write it: %lld counted", (long long)(feedback_seen - seen));
    int named = 0;
    for (size_t i = lines; i < logged.size(); i++)
        if (logged[i].find("samples the colour target it writes") != std::string::npos) named++;
    CHECK(named == 2, "4 such draws of 2 programs: %d lines name them (one a program)", named);
    verdict(bad0, "a draw that samples a target where it writes it: bound as before, counted, its program named once");
}

void model() {   // (4,000 draws over 6 targets at random levels, write masks and views)
    const int bad0 = bad;
    std::mt19937 rng(1358);
    std::vector<Target*> ts;
    const uint32_t shapes[6][2] = {{1, 1}, {3, 1}, {8, 6}, {8, 1}, {3, 6}, {1, 6}};   // (levels, layers)
    for (int i = 0; i < 6; i++)
        ts.push_back(make_target(0xD0000000ull + (uint64_t)i * 0x1000000, 256, 256, shapes[i][1], shapes[i][0],
                                 shapes[i][1] == 6 ? NVN_TEXTURE_TARGET_CUBEMAP : NVN_TEXTURE_TARGET_2D));
    long left_sampled = 0, unbound = 0;
    for (long d = 0; d < 4000; d++) {
        std::vector<std::pair<Target*, uint32_t>> colour;
        uint8_t masks[8]{};
        const int n = 1 + (int)(rng() % 3);
        for (int i = 0; i < n; i++) {
            Target* t = ts[rng() % ts.size()];
            bool twice = false;
            for (const auto& c : colour) twice |= c.first == t;
            if (twice) continue;   // (a target at one slot of a draw: two of its levels at two slots are not checked here)
            colour.push_back({t, (uint32_t)(rng() % t->levels)});
            masks[colour.size() - 1] = rng() % 4 ? 0xF : 0;
        }
        std::vector<Sampled> views;
        for (int k = (int)(rng() % 3); k > 0; k--) {
            const Target* t = rng() % 2 ? colour[rng() % colour.size()].first : ts[rng() % ts.size()];
            const uint32_t base = (uint32_t)(rng() % t->levels);
            views.push_back({t, levels_view(base, (uint32_t)(rng() % (t->levels - base + 1))), rng() % 4 == 0});
        }
        char what[64];
        snprintf(what, sizeof what, "4,000 draws, draw %ld", d);
        const Made m = draw(what, 0x9000 + d % 7, colour, masks, views);
        for (const Srv& v : m.srvs) {
            int rt = 0;
            const int off = not_sampled(v, &rt);
            if (off || rt) {
                CHECK(m.feedback, "%s: %d subresources an SRV covers are in RENDER_TARGET, %d in no shader-resource state, and the "
                      "draw is not counted as one that samples where it writes", what, rt, off);
                continue;
            }
            left_sampled++;
        }
        for (UINT i = 0; i < m.g.nrt; i++) unbound += list.rtv[i] == null_rtv.ptr;
        for (UINT i = 0; i < m.g.nrt; i++)
            CHECK(list.rtv[i] != null_rtv.ptr || !masks[i], "%s: slot %u, which the draw writes, is left unbound", what, i);
    }
    printf("4,000 draws: %ld SRVs over shader-resource states alone, %ld slots left unbound\n", left_sampled, unbound);
    verdict(bad0, "4,000 draws");
}
}  // namespace d3d

int main() {
    d3d::cube();
    d3d::not_written();
    d3d::other();
    d3d::loop();
    d3d::model();
    if (d3d::bad) return 1;
    printf("PASS: no draw samples a colour target's subresources in RENDER_TARGET but where it writes them\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def routes_note(draw):
    """Each route notes its colour targets before its draw's tables are taken, and binds what colour_taken left"""
    ok = True
    for marker, tables in ROUTES:
        body = block(draw, marker)
        name = marker.split("(")[0].split()[-1]
        note, take, taken, bind = body.find("colour_note("), body.find(tables), body.find("colour_taken("), body.find(BIND)
        if min(note, take, taken, bind) < 0 or not note < take < taken < bind:
            print("FAIL: %s does not note its colour targets (colour_note) before its tables (%s), and bind what colour_taken "
                  "left (%s) after" % (name, tables, BIND))
            ok = False
        binds = 1
        if name == "mesh_one" and KEPT[0] in body:
            kept_as, kept = body.find(KEPT[0]), body.find(KEPT[1])
            if not taken < kept_as < kept:
                print("FAIL: mesh_one's draw joining a mesh batch does not keep what bound_as left of its targets (%s, then %s) "
                      "after colour_taken" % KEPT)
                ok = False
            binds = 2
        if body.count("bind_targets(") != binds:
            print("FAIL: %s binds its targets %d times (%d, through bound_as)" % (name, body.count("bind_targets("), binds))
            ok = False
    return ok


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    tex = TEXTURE.read_text(encoding="utf-8")
    draw = DRAW.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    noted = "struct DrawColour {" in internal
    if noted:
        colour = "\n".join([block(internal, "struct DrawColour {") + ";", "DrawColour draw_colour;", "int64_t st_colour_feedback = 0;",
                            block(tex, "const nvn_view* colour_view("), block(draw, "void colour_note("),
                            block(draw, "uint8_t colour_taken("), block(draw, "const DrawTargets& bound_as(")])
        count = "feedback_seen = st_colour_feedback;"
    else:
        print("(no DrawColour in d3d_internal.h: the draw's order run as the source has it, its colour targets not noted)")
        colour, count = BASE_ROUTE, ""
    bind_targets = block(draw, BIND_TARGETS)
    if "struct BindKept {" in draw:   # (its second half, targets_set, and what a mesh batch's member keeps)
        bind_targets = "\n".join([block(draw, "struct BindState {") + ";", block(draw, "struct BindKept {") + ";",
                                  block(draw, "template <class S>\nvoid targets_set("), bind_targets])
    code = HARNESS
    for k, v in (("@@KEY@@", block(tex, "struct Key {")), ("@@KEY_HASH@@", block(tex, "struct KeyHash {")),
                 ("@@FOUND@@", between(tex, "struct TexFound {", "uint64_t tex_bytes = 0;")),
                 ("@@VIEW_LEVELS@@", block(tex, "void view_levels(uint32_t levels, const nvn_view* v, uint32_t* first, uint32_t* count) {")),
                 ("@@TARGET_LEVEL_STATE@@", block(tex, "void target_level_state(Target* t, uint32_t first, uint32_t count, "
                                                       "D3D12_RESOURCE_STATES to) {")),
                 ("@@KEY_OF@@", block(tex, "Key key_of(const nvn_tex* t, DXGI_FORMAT fam) {")),
                 ("@@BARRIER_KIND@@", block(internal, "enum BarrierKind {")),
                 ("@@TARGET_SAMPLED@@", block(tex, "Target* target_sampled(const nvn_tex* t, DXGI_FORMAT fam) {")),
                 ("@@DRAW_TARGETS@@", block(draw, "struct DrawTargets {")),
                 ("@@BOUND@@", block(draw, "struct BoundTargets {") + " bound_targets;"),
                 ("@@COLOUR@@", colour), ("@@COUNT_FEEDBACK@@", count),
                 ("@@TEXTURE_SRV_DECL@@", between(internal, "bool texture_srv(", ";")),
                 ("@@TEXTURE_SRV@@", block(tex, TEXTURE_SRV)), ("@@BIND_TARGETS@@", bind_targets)):
        code = code.replace(k, v)
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-colour-sampled-") as temporary:
        folder = Path(temporary)
        (folder / "colour_sampled_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_colour_sampled_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-missing-field-initializers", str(folder / "colour_sampled_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: texture_srv and bind_targets do not build")
            return 1
        failed = run([str(exe)]) != 0
    if failed:
        print("FAIL: a draw samples a colour target's subresources in RENDER_TARGET where it does not write them, or barriers a "
              "target it does not draw into otherwise than before")
    if not routes_note(draw):
        failed = True
    if failed:
        return 1
    print("PASS: a draw samples its colour targets in a shader-resource state but where it writes them, and others as before")
    return 0


if __name__ == "__main__":
    sys.exit(main())
