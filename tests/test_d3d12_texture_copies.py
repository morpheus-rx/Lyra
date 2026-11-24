"""The Direct3D 12 back end's texture-to-texture copies leave every subresource in the state the back end keeps for it, and
copy only from a subresource in COPY_SOURCE into one in COPY_DEST (gpu/d3d12/d3d_texture.cpp copy_t2t, Held, held_for);
and a copy left out leaves the texture it would have written to be uploaded from guest memory (copy_b2t, copy_t2t).

A copy between two levels or two layers of one texture (a render target's chain of mips, an array's layers) took the
whole resource to COPY_SOURCE for its source (Held::state), then the whole resource to COPY_DEST for its destination:
CopyTextureRegion then read a subresource in COPY_DEST, which D3D12 does not allow (the debug layer's error; on a GPU, what
the copy reads is not defined, and a removed device is one outcome).
  - copy_t2t, Held, held_for, side_of, writes_all, skipped, transition, target_level_state, target_state and res_layers are
    cut out of the source and run here on stand-ins for D3D12's resources and command list, which keep each subresource's
    state as the barriers recorded leave it and check every barrier's state before and every copy's states;
  - a texture of its own copied from its layer 0 into its layer 1, and from its level 0 into its level 1; a render target
    (its levels in two states, as while a chain of mips is drawn) from its level 0 into its level 1, and an array target from
    its layer 0 into its layer 1: each copy made, its source in COPY_SOURCE and its destination in COPY_DEST, and after it
    the back end's states (a texture's one, a target's per level) those of every subresource;
  - a copy between overlapping layers of one texture: no copy reads or writes a subresource in another state;
  - a copy between two textures: made, as before.

A copy that writes all of a texture of one level and one layer does not upload it first (held_for's all): held_for took
the texture as uploaded before the copy was known to be made, and the copies left out after it (the upload ring full, a
format it would convert, a level the texture has not, a depth texture) left a texture that was neither uploaded nor
copied into, taken as current: its draws sampled what its new resource held (zeros, or a heap's earlier texels).
  - copy_b2t is cut out too, on stand-ins for guest memory and the upload ring;
  - a buffer copy into all of a new texture: made, and the next draw that samples it uploads nothing (tex_refresh);
  - the same with the upload ring full, and a texture copy into all of a new texture from one of another format (a
    converting copy, left out): the next draw that samples it uploads it from guest memory.

    python -I -B tests/test_d3d12_texture_copies.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <span>
#include <string>
#include <vector>

#include "gpu/render/rx_nvn.h"

static int failures;
static std::string scenario;   // (what is run now: each failure names it)
#define CHECK(c, ...) do { if (!(c)) { std::printf("FAIL: %s: ", scenario.c_str()); std::printf(__VA_ARGS__); std::printf("\n"); failures++; } } while (0)

// ---- D3D12's and DXGI's: what the cuts take
typedef unsigned UINT;
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_TYPELESS = 27, DXGI_FORMAT_R8G8B8A8_UNORM = 28,
                   DXGI_FORMAT_R32_TYPELESS = 39, DXGI_FORMAT_R32_FLOAT = 41 };
enum D3D12_RESOURCE_STATES {
    D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_RENDER_TARGET = 0x4, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80,
    D3D12_RESOURCE_STATE_COPY_DEST = 0x400, D3D12_RESOURCE_STATE_COPY_SOURCE = 0x800, D3D12_RESOURCE_STATE_RESOLVE_DEST = 0x1000,
    D3D12_RESOURCE_STATE_RESOLVE_SOURCE = 0x2000
};
enum D3D12_RESOURCE_BARRIER_TYPE { D3D12_RESOURCE_BARRIER_TYPE_TRANSITION = 0 };
enum D3D12_RESOURCE_BARRIER_FLAGS { D3D12_RESOURCE_BARRIER_FLAG_NONE = 0 };
constexpr UINT D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES = 0xffffffff;
struct ID3D12Resource;
struct D3D12_RESOURCE_TRANSITION_BARRIER {
    ID3D12Resource* pResource;
    UINT Subresource;
    D3D12_RESOURCE_STATES StateBefore, StateAfter;
};
struct D3D12_RESOURCE_BARRIER {
    D3D12_RESOURCE_BARRIER_TYPE Type;
    D3D12_RESOURCE_BARRIER_FLAGS Flags;
    D3D12_RESOURCE_TRANSITION_BARRIER Transition;
};
enum D3D12_RESOURCE_DIMENSION { D3D12_RESOURCE_DIMENSION_TEXTURE2D = 3, D3D12_RESOURCE_DIMENSION_TEXTURE3D = 4 };
struct DXGI_SAMPLE_DESC { UINT Count, Quality; };
struct D3D12_RESOURCE_DESC {
    D3D12_RESOURCE_DIMENSION Dimension;
    uint64_t Width;
    UINT Height;
    uint16_t DepthOrArraySize, MipLevels;
    DXGI_FORMAT Format;
    DXGI_SAMPLE_DESC SampleDesc;
};
struct D3D12_BOX { UINT left, top, front, right, bottom, back; };
enum D3D12_TEXTURE_COPY_TYPE { D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX = 0, D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT = 1 };
struct D3D12_SUBRESOURCE_FOOTPRINT { DXGI_FORMAT Format; UINT Width, Height, Depth, RowPitch; };
struct D3D12_PLACED_SUBRESOURCE_FOOTPRINT { uint64_t Offset; D3D12_SUBRESOURCE_FOOTPRINT Footprint; };
struct D3D12_TEXTURE_COPY_LOCATION {   // (its union's members side by side)
    ID3D12Resource* pResource;
    D3D12_TEXTURE_COPY_TYPE Type;
    UINT SubresourceIndex;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT PlacedFootprint;
};
constexpr UINT D3D12_TEXTURE_DATA_PITCH_ALIGNMENT = 256, D3D12_TEXTURE_DATA_PLACEMENT_ALIGNMENT = 512;

// (a resource: each subresource's state as the barriers recorded so far leave it, and the copies into it)
struct ID3D12Resource {
    D3D12_RESOURCE_DESC desc{};
    std::vector<D3D12_RESOURCE_STATES> states;
    std::vector<int> written;
    UINT subresources() const { return (UINT)states.size(); }
};
// (the command list: each barrier's state before checked against the subresources', each copy's states checked)
struct ID3D12GraphicsCommandList {
    int copies = 0, resolves = 0;
    void ResourceBarrier(UINT n, const D3D12_RESOURCE_BARRIER* bs) {
        for (UINT i = 0; i < n; i++) {
            const D3D12_RESOURCE_TRANSITION_BARRIER& t = bs[i].Transition;
            ID3D12Resource* r = t.pResource;
            if (t.Subresource == D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES) {
                for (UINT k = 0; k < r->subresources(); k++) {
                    CHECK(r->states[k] == t.StateBefore, "a barrier of the whole resource from %#x: its subresource %u is in %#x",
                          t.StateBefore, k, r->states[k]);
                    r->states[k] = t.StateAfter;
                }
                continue;
            }
            if (t.Subresource >= r->subresources()) {
                CHECK(false, "a barrier of subresource %u of a resource of %u", t.Subresource, r->subresources());
                continue;
            }
            CHECK(r->states[t.Subresource] == t.StateBefore, "a barrier of subresource %u from %#x: it is in %#x", t.Subresource,
                  t.StateBefore, r->states[t.Subresource]);
            r->states[t.Subresource] = t.StateAfter;
        }
    }
    void CopyTextureRegion(const D3D12_TEXTURE_COPY_LOCATION* dst, UINT, UINT, UINT, const D3D12_TEXTURE_COPY_LOCATION* src,
                           const D3D12_BOX*) {
        copies++;
        ID3D12Resource* d = dst->pResource;
        CHECK(d->states[dst->SubresourceIndex] == D3D12_RESOURCE_STATE_COPY_DEST,
              "a copy into subresource %u, which is in %#x, not COPY_DEST", dst->SubresourceIndex, d->states[dst->SubresourceIndex]);
        if (src->Type == D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX) {
            ID3D12Resource* s = src->pResource;
            CHECK(s != d || src->SubresourceIndex != dst->SubresourceIndex, "a copy within subresource %u", dst->SubresourceIndex);
            CHECK(s->states[src->SubresourceIndex] == D3D12_RESOURCE_STATE_COPY_SOURCE,
                  "a copy from subresource %u, which is in %#x, not COPY_SOURCE", src->SubresourceIndex,
                  s->states[src->SubresourceIndex]);
        }
        d->written[dst->SubresourceIndex]++;
    }
    void ResolveSubresource(ID3D12Resource* d, UINT ds, ID3D12Resource* s, UINT ss, DXGI_FORMAT) {
        resolves++;
        CHECK(d->states[ds] == D3D12_RESOURCE_STATE_RESOLVE_DEST && s->states[ss] == D3D12_RESOURCE_STATE_RESOLVE_SOURCE,
              "a resolve from subresource %u in %#x into %u in %#x", ss, s->states[ss], ds, d->states[ds]);
        d->written[ds]++;
    }
};
static ID3D12GraphicsCommandList the_list;
ID3D12GraphicsCommandList* cmd() { return &the_list; }
static ID3D12Resource* resource(UINT levels, UINT layers, D3D12_RESOURCE_STATES s,
                                DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_TYPELESS) {
    auto* r = new ID3D12Resource;
    r->desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r->desc.Width = 64, r->desc.Height = 64;
    r->desc.DepthOrArraySize = (uint16_t)layers, r->desc.MipLevels = (uint16_t)levels;
    r->desc.Format = format;
    r->desc.SampleDesc = {1, 0};
    r->states.assign(levels * layers, s);
    r->written.assign(levels * layers, 0);
    return r;
}

// ---- the back end's (d3d_internal.h, d3d_device.cpp, d3d_texture.cpp): what the cuts call, made up here
enum BarrierKind { kBarrierBuffer, kBarrierGeoStorage, kBarrierTexture, kBarrierGameUav, kBarrierUav, kBarrierKinds };
void count_barriers(BarrierKind, int64_t) {}
void list_copied() {}
void logf(const char* f, ...) {
    va_list a;
    va_start(a, f);
    std::printf("  log: ");
    std::vprintf(f, a);
    std::printf("\n");
    va_end(a);
}
D3D12_RESOURCE_DESC desc_of(ID3D12Resource* r) { return r->desc; }
struct MkwVkHost { int (*fmt_bpb)(int format, int* bw, int* bh); };
static int bpb_of(int, int* bw, int* bh) { return *bw = *bh = 1, 4; }   // (RGBA8)
static const MkwVkHost host_stand_in{bpb_of};
const MkwVkHost* host = &host_stand_in;
struct { bool lost = false; } dev;
uint32_t memory_generation() { return 7; }
uint64_t storage_mapping(uint64_t, uint64_t) { return 0; }
uint32_t vmap_generation() { return 0; }
DXGI_FORMAT family(DXGI_FORMAT f) {
    return f == DXGI_FORMAT_R8G8B8A8_UNORM ? DXGI_FORMAT_R8G8B8A8_TYPELESS : f == DXGI_FORMAT_R32_FLOAT ? DXGI_FORMAT_R32_TYPELESS : f;
}
template <class T> struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool depth = false, stencil = false;
    Ref<ID3D12Resource> res;
    std::vector<D3D12_RESOURCE_STATES> level_states;
    uint64_t used = 0;
    bool drawn = false, e5 = false;
    uint64_t used_present = 0, written_present = 0;
};
uint64_t use_count, targets_now = 3;
void dump_note(const Target*) {}
@@SAMPLE_FORMAT@@;
SampleFormat sample_format(int f) {
    SampleFormat s;
    if (f == NVN_FORMAT_RGBA8) s.view = DXGI_FORMAT_R8G8B8A8_UNORM, s.res = DXGI_FORMAT_R8G8B8A8_TYPELESS;
    if (f == NVN_FORMAT_R32F) s.view = DXGI_FORMAT_R32_FLOAT, s.res = DXGI_FORMAT_R32_TYPELESS;
    return s;
}
// (a texture of its own: sampled's, made as tex_make makes it, in COPY_DEST; tex_refresh's upload counted)
struct Tex {
    nvn_texlayout L{};
    uint64_t gpu = 0;
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COPY_DEST;
    uint32_t upload_gen = 0, checked_gen = 0, vmap_seen = 0;
    uint64_t mapping = 0, gpu_wrote = 0;
    bool uploaded = false;
    int uploads = 0;
};
std::map<uint64_t, std::unique_ptr<Tex>> sampled;
uint64_t key_of(const nvn_tex* t, DXGI_FORMAT) { return t->gpu; }
Tex* tex_make(const nvn_tex* t, const SampleFormat& f, std::unique_ptr<Tex>& slot) {
    slot = std::make_unique<Tex>();
    slot->gpu = t->gpu, slot->L = t->L;
    slot->res.p = resource(std::max(1u, t->d.levels), std::max(1u, t->L.layers), D3D12_RESOURCE_STATE_COPY_DEST, f.res);
    return slot.get();
}
void tex_used(Tex*) {}
bool tex_refresh(Tex* x) {
    if (!x->uploaded) x->uploaded = true, x->uploads++;
    return true;
}
std::map<uint64_t, Target*> targets_at;   // (target_sampled's: the render target at a texture's address)
Target* target_sampled(const nvn_tex* t, DXGI_FORMAT) {
    const auto it = targets_at.find(t->gpu);
    return it == targets_at.end() ? nullptr : it->second;
}
void target_refresh(Target*, const nvn_tex*, const SampleFormat&) {}
// (guest memory and the upload ring: copy_b2t's)
static std::vector<uint8_t> guest(1 << 20), ring(1 << 20);
static bool ring_full;
static ID3D12Resource upload_buffer;
const uint8_t* guest_span(uint64_t, uint64_t, uint64_t, std::vector<uint8_t>&) { return guest.data(); }
uint8_t* ring_upload(uint64_t n, uint64_t, ID3D12Resource** buffer, uint64_t* offset) {
    if (ring_full || n > ring.size()) return nullptr;
    *buffer = &upload_buffer, *offset = 0;
    return ring.data();
}
namespace Tegra::Texture::ASTC {
void DecompressSerial(std::span<const uint8_t>, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, std::span<uint8_t>) {}
}

// ---- the cuts
@@RES_LAYERS@@
@@TRANSITION@@
@@LEVEL_STATE@@
@@TARGET_STATE@@
std::atomic<int64_t> st_copies{0}, st_copies_skipped{0};
@@SKIPPED@@
@@SIDE@@;
@@SIDE_OF@@
@@WRITES_ALL@@
@@HELD@@;
@@HELD_FOR@@
@@COPY_T2T@@
@@COPY_B2T@@

// ---- the copies
static nvn_tex texture(uint64_t gpu, uint32_t levels, uint32_t layers, int format = NVN_FORMAT_RGBA8) {
    nvn_tex t{};
    t.gpu = gpu;
    t.d.target = layers > 1 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D;
    t.d.format = format, t.d.width = 64, t.d.height = 64, t.d.depth = 1, t.d.levels = levels;
    t.L.layers = layers, t.L.layer_size = 64 * 64 * 4 * 2, t.L.size = t.L.layer_size * layers;
    return t;
}
// (from level/layer sl/sa of src into dl/da of dst, a size x size region, layers of them)
static nvn_p_copy_tt copy_of(const nvn_tex* src, int sl, int sa, const nvn_tex* dst, int dl, int da, int size, int layers = 1) {
    nvn_p_copy_tt p{};
    p.src = src, p.dst = dst;
    if (sl) p.has_sv = 1, p.sv.set_levels = 1, p.sv.base_level = (uint8_t)sl, p.sv.nlevels = 1;
    if (dl) p.has_dv = 1, p.dv.set_levels = 1, p.dv.base_level = (uint8_t)dl, p.dv.nlevels = 1;
    p.sr = {0, 0, sa, size, size, layers};
    p.dr = {0, 0, da, size, size, layers};
    return p;
}
static std::vector<Target*> targets;
static Target* target(uint64_t gpu, uint32_t levels, uint32_t layers, std::vector<D3D12_RESOURCE_STATES> level_states) {
    auto* t = new Target;
    t->gpu = gpu, t->format = DXGI_FORMAT_R8G8B8A8_UNORM;
    t->res.p = resource(levels, layers, D3D12_RESOURCE_STATE_COMMON);
    for (UINT k = 0; k < t->res->subresources(); k++) t->res->states[k] = level_states[k % levels];
    t->level_states = level_states;
    targets_at[gpu] = t;
    targets.push_back(t);
    return t;
}
// (after a copy: each subresource in the state the back end keeps for it)
static void states_kept() {
    for (auto& [key, x] : sampled) {
        const ID3D12Resource* r = x->res.get();
        for (UINT k = 0; k < r->subresources(); k++)
            CHECK(r->states[k] == x->state, "after it, the texture's subresource %u is in %#x, its state %#x", k, r->states[k],
                  x->state);
    }
    for (const Target* t : targets) {
        const ID3D12Resource* r = t->res.get();
        const UINT levels = r->desc.MipLevels;
        for (UINT k = 0; k < r->subresources(); k++)
            CHECK(r->states[k] == t->level_states[k % levels], "after it, the target's subresource %u (level %u) is in %#x, its "
                  "level's state %#x", k, k % levels, r->states[k], t->level_states[k % levels]);
    }
}
static void fresh(const char* what) {
    scenario = what;
    sampled.clear(), targets_at.clear(), targets.clear();
    the_list = ID3D12GraphicsCommandList{};
    ring_full = false;
}
// (all of a texture of one level and one layer, from guest memory at buf)
static nvn_p_copy_bt buffer_copy(const nvn_tex* t, uint64_t buf) {
    nvn_p_copy_bt p{};
    p.buf = buf, p.tex = t;
    p.r = {0, 0, 0, 64, 64, 1};
    return p;
}
static int written(const ID3D12Resource* r, UINT sub) { return r->written[sub]; }

int main() {
    {
        fresh("a texture of its own, its layer 0 into its layer 1");
        nvn_tex t = texture(0x10000, 1, 2);
        copy_t2t(copy_of(&t, 0, 0, &t, 0, 1, 64));
        const ID3D12Resource* r = sampled.at(t.gpu)->res.get();
        CHECK(the_list.copies == 1 && written(r, 1) == 1 && !written(r, 0), "%d copies, layer 1 written %d times",
              the_list.copies, written(r, 1));
        states_kept();
    }
    {
        fresh("a texture of its own, its level 0 into its level 1");
        nvn_tex t = texture(0x20000, 2, 1);
        copy_t2t(copy_of(&t, 0, 0, &t, 1, 0, 32));
        const ID3D12Resource* r = sampled.at(t.gpu)->res.get();
        CHECK(the_list.copies == 1 && written(r, 1) == 1 && !written(r, 0), "%d copies, level 1 written %d times",
              the_list.copies, written(r, 1));
        states_kept();
    }
    {
        fresh("a render target drawn at its level 0 and sampled at its level 1, its level 0 into its level 1");
        nvn_tex t = texture(0x30000, 2, 1);
        Target* rt = target(t.gpu, 2, 1, {D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE});
        copy_t2t(copy_of(&t, 0, 0, &t, 1, 0, 32));
        CHECK(the_list.copies == 1 && written(rt->res.get(), 1) == 1, "%d copies, level 1 written %d times", the_list.copies,
              written(rt->res.get(), 1));
        CHECK(rt->drawn, "the target is not marked drawn");
        states_kept();
    }
    {
        fresh("an array render target, its layer 0 into its layer 1");
        nvn_tex t = texture(0x40000, 1, 2);
        Target* rt = target(t.gpu, 1, 2, {D3D12_RESOURCE_STATE_RENDER_TARGET});
        copy_t2t(copy_of(&t, 0, 0, &t, 0, 1, 64));
        CHECK(the_list.copies == 1 && written(rt->res.get(), 1) == 1, "%d copies, layer 1 written %d times", the_list.copies,
              written(rt->res.get(), 1));
        states_kept();
    }
    {
        fresh("a texture of its own, its layers 0 and 1 into its layers 1 and 2");
        nvn_tex t = texture(0x50000, 1, 3);
        copy_t2t(copy_of(&t, 0, 0, &t, 0, 1, 64, 2));
        states_kept();
    }
    {
        fresh("one texture into another");
        nvn_tex a = texture(0x60000, 1, 1), b = texture(0x70000, 1, 1);
        copy_t2t(copy_of(&a, 0, 0, &b, 0, 0, 64));
        CHECK(the_list.copies == 1 && written(sampled.at(b.gpu)->res.get(), 0) == 1, "%d copies", the_list.copies);
        states_kept();
    }
    {
        fresh("a buffer copy into all of a new texture");
        nvn_tex t = texture(0x80000, 1, 1);
        copy_b2t(buffer_copy(&t, 0x900000), 64 * 4);
        Tex* x = sampled.at(t.gpu).get();
        CHECK(the_list.copies == 1 && written(x->res.get(), 0) == 1, "%d copies", the_list.copies);
        tex_refresh(x);   // (the next draw that samples it: texture_srv's)
        CHECK(x->uploads == 0, "uploaded %d times before its first draw, though the copy wrote all of it", x->uploads);
        states_kept();
    }
    {
        fresh("a buffer copy into all of a new texture, the upload ring full (left out)");
        nvn_tex t = texture(0x90000, 1, 1);
        ring_full = true;
        copy_b2t(buffer_copy(&t, 0x900000), 64 * 4);
        Tex* x = sampled.at(t.gpu).get();
        CHECK(the_list.copies == 0, "%d copies", the_list.copies);
        tex_refresh(x);
        CHECK(x->uploads == 1, "uploaded %d times before its first draw: it samples what its new resource holds", x->uploads);
        states_kept();
    }
    {
        fresh("a texture copy into all of a new texture from one of another format (converting: left out)");
        nvn_tex a = texture(0xa0000, 1, 1, NVN_FORMAT_R32F), b = texture(0xb0000, 1, 1);
        copy_t2t(copy_of(&a, 0, 0, &b, 0, 0, 64));
        Tex* x = sampled.at(b.gpu).get();
        CHECK(the_list.copies == 0, "%d copies", the_list.copies);
        tex_refresh(x);
        CHECK(x->uploads == 1, "uploaded %d times before its first draw: it samples what its new resource holds", x->uploads);
        states_kept();
    }
    std::printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


def run(command):
    print("+", " ".join(str(c) for c in command), flush=True)
    return subprocess.run(command, timeout=600).returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    texture = TEXTURE.read_text(encoding="utf-8")
    cuts = {
        "@@SAMPLE_FORMAT@@": block(texture, "struct SampleFormat {", where=TEXTURE),
        "@@RES_LAYERS@@": block(texture, "uint32_t res_layers(const D3D12_RESOURCE_DESC& rd) {", where=TEXTURE),
        "@@TRANSITION@@": block(texture, "void transition(ID3D12Resource* res, D3D12_RESOURCE_STATES& state, "
                                         "D3D12_RESOURCE_STATES to) {", where=TEXTURE),
        "@@LEVEL_STATE@@": block(texture, "void target_level_state(Target* t, uint32_t first, uint32_t count, "
                                          "D3D12_RESOURCE_STATES to) {", where=TEXTURE),
        "@@TARGET_STATE@@": block(texture, "void target_state(Target* t, D3D12_RESOURCE_STATES to) {", where=TEXTURE),
        "@@SKIPPED@@": block(texture, "void skipped(int kind, const char* why, const nvn_tex* t) {", where=TEXTURE),
        "@@SIDE@@": block(texture, "struct Side {", where=TEXTURE),
        "@@SIDE_OF@@": block(texture, "bool side_of(const nvn_tex* t, const nvn_view* v, const NVNcopyRegion& r, Side& s) {",
                             where=TEXTURE),
        "@@WRITES_ALL@@": block(texture, "bool writes_all(const nvn_tex* t, const Side& s) {", where=TEXTURE),
        "@@HELD@@": block(texture, "struct Held {", where=TEXTURE),
        "@@HELD_FOR@@": block(texture, "bool held_for(const nvn_tex* t, bool all, Held& h) {", where=TEXTURE),
        "@@COPY_T2T@@": block(texture, "void copy_t2t(const nvn_p_copy_tt& p) {", where=TEXTURE),
        "@@COPY_B2T@@": block(texture, "void copy_b2t(const nvn_p_copy_bt& p, int64_t stride) {", where=TEXTURE),
    }
    code = HARNESS
    for k, v in cuts.items():
        code = code.replace(k, v)
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-texture-copies-") as temporary:
        folder = Path(temporary)
        (folder / "copies.cpp").write_text(code, encoding="utf-8")
        exe = folder / "copies.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-Wno-format", "-I", str(ROOT),
                str(folder / "copies.cpp"), "-o", str(exe)] + static):
            print("FAIL: the copies do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a texture copy leaves a subresource in another state than the back end keeps, copies from or into "
                  "one in the wrong state, or one left out leaves its texture taken as current")
            return 1
    print("PASS: texture copies within one resource and between two take each subresource's state, and keep the back "
          "end's; one left out leaves its texture to be uploaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
