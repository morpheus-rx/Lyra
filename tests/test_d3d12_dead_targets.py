"""The Direct3D 12 back end lets go of the render targets another target was drawn over: OoT's frame targets, made at offsets
of a scratch heap that shift from frame to frame, do not pile up in VRAM.

gpu/d3d12/d3d_texture.cpp keeps a render target for each texture the game draws into, by its storage's address and its exact
shape (target_for). OoT makes a frame's targets one after another in a scratch heap whose offsets move from frame to frame, so
each frame's are targets of their own. All kept, they took Castle Town's market from 1.6 GB of render targets to 26 GB in 40 s
of the camera turning, past what the driver allows: it paged, 4 fps. After each present textures_frame lets go of the targets
another was drawn over since their last use (targets_dead and target_free): of one level and layer, once the GPU ran the frame
that last used them, and with no queue binding them; drawn over from other starts, an eighth of them or more between those
(the Vulkan back end's rule, gpu/vk/target_overlap.h), once a present went by without them; drawn over from their own start,
once 60 went by without them (docs/d3d12.md section 8.4). RX_D3D12_KEEP_TARGETS=1 keeps all of them, as before.

The frame's code (texture_stats up to textures_line: textures_frame, and targets_dead and target_free when they are there),
target_rendered, target_sampled, same and target_slices are cut out of the source and run here on stand-ins for target_for, the
views' heaps, the GPU's timeline and the queues' bindings. Each target let go is checked against the harness's own record of its
uses and of every draw: let go only at a present's end, drawn over since its last use (from other starts, an eighth of it or
more between them, an overlap counted once; from its own start, 60 presents unused), the GPU past the list of the frame that
last used it, bound by no queue, of one level and layer, no dump asked for, its views back in their heaps. And:
  - the scratch heap: 6 targets a frame (one of them depth) at offsets that move each frame, each pass sampling the one before,
    400 frames with the GPU a frame behind: no more than 4 frames' worth held (all 2,400 were); the picture's own target and one
    a menu drew in 10 frames only, which nothing drew over, kept;
  - from its start: drawn over a frame later stays 59 presents unused and goes at the 60th; a shadow map drawn every 8
    presents over storage another target is drawn in each frame (the market's 128 x 128 depth target, made 2,161 times when a
    present unused let it go) is made once, and goes 60 presents after its last draw; one drawn once and sampled 100 presents
    is kept 60 presents from its last sample;
  - drawn over in the frame that last used it, from its start or from another: stays (both are used there);
  - from another start: less than an eighth of it stays, an eighth goes, a smaller one inside it (a view of a part) stays;
  - from two other starts: a sixteenth over its head and one over its tail, an eighth together, go; two over the same tenth of
    it count once, and it stays;
  - the GPU: a target the stalled GPU has not run the frame of stays, and goes once it has;
  - drawn into after a present while still bound, with no new binding, then drawn over: kept until the GPU ran that frame;
  - sampled in a frame another was drawn over it in: kept until the GPU ran that frame;
  - bound by a queue: kept until no queue binds it; an array's, a cube map's, a 3D or a mipmapped target: kept; an array of
    one layer: goes; RX_D3D12_DUMP_TARGETS set: kept; unused 100 presents, then drawn over from its start: goes;
  - target_rendered: the present a target was first drawn at kept, its use and write stamped;
  - the books: the targets held as n_targets and target_bytes count them, no address left with none, every view given out
    once and given back once to its own heap;
  - RX_D3D12_KEEP_TARGETS=1: the scratch heap's targets all kept.
target_bound (gpu/d3d12/d3d_replay.cpp) and the census line (targets_line) are cut and run on stand-in queues: a queue's colour
or depth target is bound and kept, and goes once the queue binds others; the line counts the targets held, their addresses and
VRAM, those unused 600 presents, those behind a newer one at their address, and the dead ones let go. The wiring is read from the
source: target_for stamps a target it finds or makes as used and keeps its size and VRAM, and counts it and puts its address in
the map only once nothing can fail; every write that marks a target drawn stamps it written; and present sends the frame's list
before textures_frame, recording nothing between (the timeline's value kept for a present is the list that took the frame's
targets).
It checks which targets go and the books, not the GPU: no D3D12, no driver, no game.

    python -I -B tests/test_d3d12_dead_targets.py [--cxx clang++]
"""
import argparse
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
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"
REPLAY = ROOT / "gpu" / "d3d12" / "d3d_replay.cpp"
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"
VK = ROOT / "gpu" / "vk"   # (target_overlap.h, texture_budget.h: the cut code includes them)

PREFIX = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

#include "target_overlap.h"
#include "texture_budget.h"

namespace d3d {

// ---- what the cut code reads of Windows, DXGI and D3D12: no device, and an adapter that answers nothing
typedef long HRESULT;
typedef size_t SIZE_T;
#define SUCCEEDED(hr) (((HRESULT)(hr)) >= 0)
#define IID_PPV_ARGS(pp) (void**)(pp)
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_D32_FLOAT = 40 };
enum DXGI_MEMORY_SEGMENT_GROUP { DXGI_MEMORY_SEGMENT_GROUP_LOCAL = 0, DXGI_MEMORY_SEGMENT_GROUP_NON_LOCAL = 1 };
struct D3D12_CPU_DESCRIPTOR_HANDLE {
    SIZE_T ptr;
};
struct DXGI_QUERY_VIDEO_MEMORY_INFO {
    uint64_t Budget, CurrentUsage, AvailableForReservation, CurrentReservation;
};
struct DXGI_ADAPTER_DESC1 {
    uint64_t DedicatedVideoMemory;
};
struct IDXGIAdapter3 {
    HRESULT QueryVideoMemoryInfo(unsigned, DXGI_MEMORY_SEGMENT_GROUP, DXGI_QUERY_VIDEO_MEMORY_INFO*) { return -1; }
};
struct IDXGIAdapter1 {
    HRESULT GetDesc1(DXGI_ADAPTER_DESC1*) { return -1; }
    HRESULT QueryInterface(void**) { return -1; }
};
struct MEMORYSTATUSEX {
    unsigned long dwLength;
    uint64_t ullTotalPhys;
};
bool GlobalMemoryStatusEx(MEMORYSTATUSEX*) { return false; }
template <class T> struct Ref {
    T* p = nullptr;
    T** put() { return &p; }
    T* get() const { return p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
struct ID3D12Fence {   // (the GPU's timeline: the value it completed)
    uint64_t completed = 0;
    uint64_t GetCompletedValue() const { return completed; }
};
ID3D12Fence the_fence;
struct Device {
    uint64_t signaled = 0;   // (cmd_flush: the timeline's value of the last list sent)
    ID3D12Fence* fence = &the_fence;
    IDXGIAdapter1* adapter = nullptr;
    bool lost = false;
} dev;
// (d3d_draw.cpp's mesh batches: none waiting here; target_free records one first, tests/test_d3d12_mesh_batch.py)
bool mesh_batch_pending = false;
void mesh_batch_emit() {}

enum : int { NVN_TEXTURE_TARGET_1D, NVN_TEXTURE_TARGET_2D, NVN_TEXTURE_TARGET_3D, NVN_TEXTURE_TARGET_1D_ARRAY,
             NVN_TEXTURE_TARGET_2D_ARRAY, NVN_TEXTURE_TARGET_2D_MULTISAMPLE, NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY,
             NVN_TEXTURE_TARGET_RECTANGLE, NVN_TEXTURE_TARGET_CUBEMAP, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY };
struct nvn_texdesc {
    int target = NVN_TEXTURE_TARGET_2D;
    int format = 0;
    uint32_t width = 1, height = 1, depth = 1, levels = 1;
    int samples = 1;
};
struct nvn_tex {
    uint64_t gpu = 0;
    nvn_texdesc d{};
};
constexpr int kColour = 0x25, kDepth = 0x33;   // (the NVN formats here: a colour one, and a depth one)

// ---- the views' heaps: the views given out and not given back
SIZE_T next_handle = 0x10000;
struct ViewHeap {
    std::set<SIZE_T> out;
    int bad = 0;   // (views given back that were not out of this heap: twice, or another heap's)
    D3D12_CPU_DESCRIPTOR_HANDLE take() {
        next_handle += 0x40;
        out.insert(next_handle);
        return D3D12_CPU_DESCRIPTOR_HANDLE{next_handle};
    }
    void release(D3D12_CPU_DESCRIPTOR_HANDLE h) {   // (as d3d_device.cpp's: a null view is none)
        if (h.ptr && !out.erase(h.ptr)) bad++;
    }
};
ViewHeap rtv_heap, dsv_heap;

// ---- d3d_internal.h's Target, and the harness's record of its last use; each one destroyed is checked (on_gone)
struct Target;
void on_gone(const Target* t);
std::set<const Target*> alive;   // (made and not destroyed)
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool depth = false, stencil = false;
    uint32_t levels = 1;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    uint64_t used = 0;
    bool drawn = false, e5 = false;
    int64_t first_present = -1;
    uint64_t bytes = 0, size = 0, used_present = 0, written_present = 0;
    std::vector<std::pair<uint64_t, D3D12_CPU_DESCRIPTOR_HANDLE>> views;
    std::vector<std::pair<SIZE_T, D3D12_CPU_DESCRIPTOR_HANDLE>> read_only;
    uint64_t h_used = 0;   // (the harness's: the frame that last used it, as the presents counted while it was recorded)
    Target() { alive.insert(this); }
    ~Target() {
        on_gone(this);
        alive.erase(this);
    }
};

std::unordered_map<uint64_t, std::vector<std::unique_ptr<Target>>> targets;
// (the pool of the dead targets' resources: tests/test_d3d12_target_pool.py runs it; none is kept here)
std::vector<int> pool;
uint64_t pool_bytes = 0;
int64_t st_pool_taken = 0;
uint64_t pool_most() { return 0; }
void pool_trim(uint64_t) {}
void pool_put(Target&) {}
size_t n_targets;
uint64_t use_count;
uint64_t target_bytes = 0;
uint64_t targets_now = 0;
uint64_t found_gen = 1;   // (what texture_srv found goes when a target or a texture does: tests/test_d3d12_texture_found.py)
std::unordered_set<const Target*> dump_set;
const char* dump_folder = nullptr;   // (RX_D3D12_DUMP_TARGETS)
const char* dump_dir() { return dump_folder; }
bool env_on(const char* name) {
    const char* v = getenv(name);
    return v && *v && strcmp(v, "0") != 0;
}
void logf(const char*, ...) {}
int64_t presents_counted = 0;   // (d3d_present.cpp's presents: frame_info's)
void frame_info(int64_t* p, int64_t*, int*, int*) {
    if (p) *p = presents_counted;
}
DXGI_FORMAT family(DXGI_FORMAT f) { return f; }

// ---- the sampled textures: none here, so textures_frame's budget has nothing to let go
struct Key {
    uint64_t gpu;
    bool operator==(const Key& o) const { return gpu == o.gpu; }
};
struct KeyHash {
    size_t operator()(const Key& k) const { return (size_t)k.gpu; }
};
struct Tex {
    Ref<int> res;
    uint64_t gpu_wrote = 0, used_frame = 0, bytes = 0, moved_at = 0;
};
std::unordered_map<Key, std::unique_ptr<Tex>, KeyHash> sampled;
uint64_t tex_bytes = 0, tex_now = 0;
std::unordered_set<uint64_t> tex_gone;
int64_t st_evicted = 0, st_evicted_bytes = 0, st_remade = 0;
std::atomic<int64_t> st_textures{0}, st_uploads{0}, st_upload_bytes{0}, st_refused{0}, st_copies{0}, st_copies_skipped{0};
std::atomic<int64_t> st_frame_ns{0};   // (textures_frame's time, the performance summary's)
int64_t work_clock() { return 0; }   // (the replay's clock: standing still here)
void tex_heaps_trim() {}   // (the placed textures' heaps: none here, tests/test_d3d12_tex_heaps.py)
void tex_compact(bool, bool) {}
uint64_t tex_heaps_returnable() { return 0; }
bool tex_compact_stuck = false;
"""

# (the rules' run: target_bound answers from the harness's set of bound targets)
BOUND_STANDIN = r"""
std::set<const Target*> bound;   // (the queues' bound colour and depth targets, as target_bound answers)
bool target_bound(const Target* t) { return bound.count(t) != 0; }
"""

# (the census's run: d3d_replay.cpp's target_bound itself, over stand-in queues)
QUEUES = r"""
struct Attachment {
    Target* t = nullptr;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    uint32_t level = 0;
};
struct Queue {
    Attachment color[8] = {};
    Attachment depth;
};
std::unordered_map<uint64_t, Queue> queues;
"""

MODEL = r"""
// ---- the harness: the game's frames as the replay records them, and what the GPU completed
std::vector<uint64_t> flushed{0};   // (the timeline's value once each present's list was sent: flushed[p], p presents counted)
enum { kCaughtUp, kOneBehind, kStalled };
int gpu_mode = kOneBehind;
bool in_frame_end = false;   // (textures_frame runs: the one place a target may go)
bool checking = false;       // (the run's frees are checked, not those at the end)
int fails = 0;
uint64_t made = 0, gone_n = 0, gone_bytes = 0;

#define CHECK(c, ...)                                                                                                      \
    do {                                                                                                                   \
        if (!(c) && ++fails <= 40) {                                                                                       \
            printf("FAIL: " __VA_ARGS__);                                                                                  \
            printf("\n");                                                                                                  \
        }                                                                                                                  \
    } while (0)

uint64_t stamp() { return (uint64_t)presents_counted; }   // (the frame being recorded: the presents counted so far)

struct Write {
    const Target* x;
    uint64_t lo, hi, frame;
};
std::vector<Write> writes;   // (every draw and clear)

nvn_tex tex(uint64_t gpu, uint32_t w, uint32_t h, int format = kColour, int target = NVN_TEXTURE_TARGET_2D, uint32_t depth = 1,
            uint32_t levels = 1) {
    nvn_tex t;
    t.gpu = gpu;
    t.d.target = target, t.d.format = format, t.d.width = w, t.d.height = h, t.d.depth = depth, t.d.levels = levels;
    return t;
}
uint64_t layout_size(const nvn_texdesc& d) {   // (its layout's bytes, as the harness lays it out: 4 a texel)
    return (uint64_t)d.width * d.height * 4 * std::max(1u, d.depth) * std::max(1u, d.levels);
}

/// target_for as d3d_texture.cpp has it, without D3D12: the target at the address of the texture's shape (same), else a new one,
/// its views given out (a depth target's, a view of another level and its read-only twin from the DSV heap; a colour target's and
/// a view of another level from the RTV heap) and its VRAM counted; either way stamped as used
Target* target_for(const nvn_tex& t) {
    if (const auto it = targets.find(t.gpu); it != targets.end())
        for (auto& x : it->second)
            if (same(x->d, t.d)) {
                x->used = ++use_count;
                x->used_present = targets_now;
                x->h_used = stamp();
                return x.get();
            }
    auto x = std::make_unique<Target>();
    x->gpu = t.gpu, x->d = t.d, x->levels = std::max(1u, t.d.levels);
    x->depth = t.d.format == kDepth;
    x->format = x->depth ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
    x->size = layout_size(t.d);
    x->bytes = (x->size + 0xFFFF) & ~0xFFFFull;
    ViewHeap& heap = x->depth ? dsv_heap : rtv_heap;
    x->view = heap.take();
    x->views.push_back({1, heap.take()});   // (a view of another level, layer or format: from its own kind's heap)
    if (x->depth) x->read_only.push_back({x->view.ptr, dsv_heap.take()});
    n_targets++, target_bytes += x->bytes, made++;
    x->used = ++use_count;
    x->used_present = targets_now;
    x->h_used = stamp();
    auto& at = targets[t.gpu];
    at.push_back(std::move(x));
    return at.back().get();
}
/// A draw or a clear into t (bind_targets, clear_color: target_rendered)
void draw(Target* t) {
    target_rendered(t);
    t->drawn = true;
    t->h_used = stamp();
    writes.push_back({t, t->gpu, t->gpu + t->size, stamp()});
}
/// A draw that samples t's texture: the render target that holds it (target_sampled)
Target* sample(const nvn_tex& t) {
    Target* x = target_sampled(&t, t.d.format == kDepth ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM);
    if (x) x->h_used = stamp();
    return x;
}
/// d3d_present.cpp's present around textures_frame: the frame's list sent (the timeline's next value), the present counted, the
/// GPU's progress (caught up, a frame behind, or stalled where it was), then the frame's end
void present() {
    dev.signaled++;
    presents_counted++;
    flushed.push_back(dev.signaled);
    if (gpu_mode == kCaughtUp) the_fence.completed = dev.signaled;
    else if (gpu_mode == kOneBehind) the_fence.completed = flushed[(size_t)presents_counted - 1];
    in_frame_end = true;
    textures_frame(presents_counted);
    in_frame_end = false;
}
void presents(int n) {
    for (int i = 0; i < n; i++) present();
}
bool is_alive(const Target* t) { return t && alive.count(t) != 0; }
uint64_t region(int i) { return 0x1000000000ull + (uint64_t)i * 0x100000000ull; }   // (each case's storage, far from the others')

constexpr uint64_t kSameStart = 60;   // (docs/d3d12.md 8.4: the presents one drawn over from its own start goes unused first)

/// Whether the draws over other targets since a target's last use let it go now, by the rule: one from its start, once it went
/// kSameStart presents unused; those from other starts, their parts in it that are not inside it (a view of a part of it) an
/// eighth of it or more between them, an overlap counted once
bool drawn_over(const Target* y) {
    const uint64_t lo = y->gpu, hi = y->gpu + y->size;
    std::vector<std::pair<uint64_t, uint64_t>> parts;
    for (const Write& w : writes) {
        if (w.x == y || w.frame <= y->h_used) continue;
        if (w.lo == lo) {
            if ((uint64_t)presents_counted - y->h_used >= kSameStart) return true;
            continue;
        }
        if (w.lo >= lo && w.hi <= hi) continue;
        const uint64_t a = std::max(lo, w.lo), b = std::min(hi, w.hi);
        if (b > a) parts.push_back({a, b});
    }
    std::sort(parts.begin(), parts.end());
    uint64_t covered = 0, end = lo;
    for (const auto& [a, b] : parts)
        if (b > end) covered += b - std::max(a, end), end = b;
    return covered * 8 >= hi - lo;
}
uint32_t layers_of(const nvn_texdesc& d) {   // (its layers or slices: an array's, a cube map's faces, a 3D target's)
    const bool layered = d.target == NVN_TEXTURE_TARGET_2D_ARRAY || d.target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY ||
                         d.target == NVN_TEXTURE_TARGET_CUBEMAP || d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY ||
                         d.target == NVN_TEXTURE_TARGET_3D;
    return layered ? std::max(1u, d.depth) : 1;
}
/// A target destroyed: one the run let go, checked against the harness's own record of its uses and of every draw
void on_gone(const Target* t) {
    if (!checking) return;
    gone_n++, gone_bytes += t->bytes;
    char what[200];
    snprintf(what, sizeof what, "%#llx %ux%u (target %d, %u levels, %u layers), last used in the frame after present %llu, let go at "
             "present %lld", (unsigned long long)t->gpu, t->d.width, t->d.height, t->d.target, t->levels, layers_of(t->d),
             (unsigned long long)t->h_used, (long long)presents_counted);
    CHECK(in_frame_end, "a render target let go outside a present's end (textures_frame): %s", what);
    CHECK(!dump_folder, "a render target let go while RX_D3D12_DUMP_TARGETS keeps the frame's: %s", what);
    CHECK(!target_bound(t), "a render target let go while a queue has it bound: %s", what);
    CHECK(t->levels == 1 && layers_of(t->d) == 1, "a render target of more than one level or layer let go: %s", what);
    const uint64_t its_list = flushed[t->h_used + 1];   // (sent by the present that ended the frame that last used it)
    CHECK(the_fence.completed >= its_list, "a render target let go before the GPU was past its last use (the GPU at %llu, its "
          "frame's list %llu): %s", (unsigned long long)the_fence.completed, (unsigned long long)its_list, what);
    CHECK(drawn_over(t), "a render target let go that the rule did not let go (what was drawn over it since its last use): %s",
          what);
    bool back = !rtv_heap.out.count(t->view.ptr) && !dsv_heap.out.count(t->view.ptr);
    for (const auto& v : t->views) back = back && !rtv_heap.out.count(v.second.ptr) && !dsv_heap.out.count(v.second.ptr);
    for (const auto& v : t->read_only) back = back && !dsv_heap.out.count(v.second.ptr);
    CHECK(back, "a render target let go with its views not given back to their heaps: %s", what);
    CHECK(!dump_set.count(t), "a render target let go and still in the dump's set: %s", what);
}

/// The books: the targets held as n_targets and target_bytes count them, no address left with none, and the views out of each
/// heap those of the targets held, none given back twice or to another heap
void books() {
    size_t held = 0;
    uint64_t bytes = 0;
    std::set<SIZE_T> rtv, dsv;
    bool empty = false;
    for (const auto& [a, at] : targets) {
        empty = empty || at.empty();
        for (const auto& x : at) {
            held++, bytes += x->bytes;
            (x->depth ? dsv : rtv).insert(x->view.ptr);
            for (const auto& v : x->views) (x->depth ? dsv : rtv).insert(v.second.ptr);
            for (const auto& v : x->read_only) dsv.insert(v.second.ptr);
        }
    }
    CHECK(held == alive.size(), "%zu render targets alive, %zu of them in the map", alive.size(), held);
    CHECK(n_targets == held, "n_targets counts %zu render targets, and %zu are held", n_targets, held);
    CHECK(target_bytes == bytes, "target_bytes counts %llu bytes, and the render targets held have %llu",
          (unsigned long long)target_bytes, (unsigned long long)bytes);
    CHECK(!empty, "an address whose render targets all went is still in the map, with none");
    CHECK(rtv == rtv_heap.out && dsv == dsv_heap.out, "the views given out are not the render targets' held (RTVs: %zu out, %zu "
          "held; DSVs: %zu out, %zu held)", rtv_heap.out.size(), rtv.size(), dsv_heap.out.size(), dsv.size());
    CHECK(!rtv_heap.bad && !dsv_heap.bad, "views given back that were not out of their heap: %d RTVs, %d DSVs", rtv_heap.bad,
          dsv_heap.bad);
    CHECK(made - gone_n == held, "%llu render targets made, %llu let go, and %zu held", (unsigned long long)made,
          (unsigned long long)gone_n, held);
}
"""

RULES = r"""
/// OoT's frame: its targets one after another in a scratch heap, from an offset that moves each frame (the market's camera
/// turning), each pass sampling the one before; the picture's own target, of its own storage, drawn and presented each frame; and
/// one a menu drew in the first 10 frames only. Nothing draws over the picture's or the menu's
void scratch(bool keep) {
    const uint64_t heap = 0x100000000ull, picture = 0x300000000ull, menu = 0x380000000ull;
    struct Shape {
        uint32_t w, h;
        int format;
    };
    const Shape shapes[6] = {{1280, 720, kColour}, {640, 360, kColour}, {640, 360, kDepth},
                             {320, 180, kColour},  {1280, 720, kColour}, {160, 90, kColour}};
    gpu_mode = kOneBehind;
    const uint64_t made0 = made, gone0 = gone_n;
    Target* pic = nullptr;
    Target* menu_t = nullptr;
    const int frames = 400;
    for (int f = 0; f < frames; f++) {
        uint64_t at = heap + (uint64_t)f * 0x13000;
        nvn_tex before{};
        for (int i = 0; i < 6; i++) {
            const nvn_tex t = tex(at, shapes[i].w, shapes[i].h, shapes[i].format);
            draw(target_for(t));
            if (i) CHECK(sample(before), "a pass's sampled target is not held");
            before = t;
            at += layout_size(t.d);
        }
        if (f < 10) draw(menu_t = target_for(tex(menu, 1280, 720)));
        pic = target_for(tex(picture, 2560, 1440));
        sample(before);
        draw(pic);
        target_for(tex(picture, 2560, 1440));   // (the present's)
        present();
    }
    size_t held = 0;
    for (const auto& [a, at] : targets)
        if (a >= heap && a < picture) held += at.size();
    const uint64_t n = made - made0 - 2;   // (the scratch heap's: all but the picture's and the menu's)
    if (keep)
        CHECK(held == n && gone_n == gone0, "RX_D3D12_KEEP_TARGETS=1: render targets were let go (%zu of the scratch heap's %llu "
              "held, %llu let go)", held, (unsigned long long)n, (unsigned long long)(gone_n - gone0));
    else
        CHECK(held <= 4 * 6, "the scratch heap's render targets pile up: %zu of the %llu made are held after %d frames of 6 (4 "
              "frames' worth at most, 24)", held, (unsigned long long)n, frames);
    CHECK(is_alive(pic), "the picture's own render target, which nothing was drawn over, was let go");
    CHECK(is_alive(menu_t), "a render target unused since frame 10, which nothing was drawn over, was let go");
}

void same_start(bool keep) {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(1);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    present();
    Target* x = target_for(tex(a, 640, 360));   // (another shape where it was: the next frame's pass)
    draw(x);
    presents((int)kSameStart - 2);
    CHECK(is_alive(y), "a render target another was drawn over from its start was let go after %d presents unused, not %d",
          (int)kSameStart - 1, (int)kSameStart);
    present();
    if (keep) {
        CHECK(is_alive(y), "RX_D3D12_KEEP_TARGETS=1: a render target drawn over from its start was let go");
        return;
    }
    CHECK(!is_alive(y), "a render target another was drawn over from its start is kept after %d presents unused",
          (int)kSameStart);
    CHECK(is_alive(x), "the render target drawn over another from its start was let go");
}

/// A shadow map drawn every 8 presents over storage another pass draws in each frame, from the same start: the market's 128 x 128
/// depth target, let go a present after each use when one present unused let a target drawn over from its start go, and made
/// again 2,161 times in 8 minutes. Made once; and gone 60 presents after its last draw
void in_turn() {
    gpu_mode = kOneBehind;
    const uint64_t a = region(14);
    const uint64_t made0 = made;
    Target* shadow = nullptr;
    for (int f = 0; f < 400; f++) {
        if (f % 8 == 0) draw(shadow = target_for(tex(a, 128, 128, kDepth)));
        draw(target_for(tex(a, 192, 192)));
        present();
    }
    CHECK(made - made0 == 2, "render targets drawn in turn from one start are let go and made again: %llu made for their 2 shapes "
          "in 400 presents", (unsigned long long)(made - made0));
    CHECK(is_alive(shadow), "a shadow map drawn every 8 presents was let go");
    presents((int)kSameStart + 2);   // (no longer drawn: the other drawn over it since, the GPU a frame behind)
    CHECK(!is_alive(shadow), "a render target drawn over from its start is kept %d presents after its last draw",
          (int)kSameStart + 2 + 7);
}

/// Drawn once and sampled for 100 presents, then drawn over from its start: its presents unused counted from its last sample
void sampled_long() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(15);
    Target* y = target_for(tex(a, 256, 256));
    draw(y);
    for (int i = 0; i < 100; i++) {
        CHECK(sample(tex(a, 256, 256)) == y, "a sampled texture's render target is not the one at its storage");
        present();
    }
    draw(target_for(tex(a, 128, 128)));
    presents(10);
    CHECK(is_alive(y), "a render target sampled until 10 presents ago, then drawn over from its start, was let go: its presents "
          "unused counted from its last draw, not its last use");
    presents((int)kSameStart);
    CHECK(!is_alive(y), "a render target drawn over from its start is kept %d presents after its last sample", (int)kSameStart + 10);
}

void same_frame() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(2);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    sample(tex(a, 1280, 720));
    // (drawn over it in the frame that last used it, from another start and from its own: all of them are used there)
    Target* x = target_for(tex(a + 0x10000, 1280, 720));
    draw(x);
    Target* z = target_for(tex(a, 640, 360));
    draw(z);
    presents((int)kSameStart + 10);
    CHECK(is_alive(y) && is_alive(x) && is_alive(z), "render targets drawn over each other in the frame that last used them were "
          "let go");
}

void eighth() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(3), b = region(4), c = region(5);
    const uint64_t s = 640ull * 360 * 4, part = s / 8;
    Target* under = target_for(tex(a, 640, 360));
    Target* just = target_for(tex(b, 640, 360));
    Target* outer = target_for(tex(c, 1280, 720));
    draw(under), draw(just), draw(outer);
    present();
    draw(target_for(tex(a + s - part + 64, 1280, 720)));   // (over less than an eighth of it, from past its start)
    draw(target_for(tex(b + s - part, 1280, 720)));        // (over an eighth of it)
    draw(target_for(tex(c + 0x100000, 320, 180)));         // (inside it: a view of a part of it)
    presents(3);
    CHECK(is_alive(under), "a render target another was drawn over less than an eighth of, from another start, was let go");
    CHECK(!is_alive(just), "a render target another was drawn over an eighth of, from another start, is kept");
    CHECK(is_alive(outer), "a render target a smaller one was drawn inside of was let go");
}

void summed() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(16), b = region(17);
    const uint64_t s = 640ull * 360 * 4, s16 = s / 16, tenth = s / 10;
    Target* both = target_for(tex(a, 640, 360));
    Target* once = target_for(tex(b, 640, 360));
    draw(both), draw(once);
    present();
    // (a sixteenth over its head, from before its start, and one over its tail, from inside it: an eighth between them)
    draw(target_for(tex(a - s16, (uint32_t)(2 * s16 / 4), 1)));
    draw(target_for(tex(a + s - s16, (uint32_t)(2 * s16 / 4), 1)));
    // (two over its head, from before its start: the same tenth of it each)
    draw(target_for(tex(b - s16, (uint32_t)((s16 + tenth) / 4), 1)));
    draw(target_for(tex(b - 2 * s16, (uint32_t)((2 * s16 + tenth) / 4), 1)));
    presents(3);
    CHECK(!is_alive(both), "a render target two others were drawn over a sixteenth of each, from other starts, is kept");
    CHECK(is_alive(once), "a render target two others were drawn over the same tenth of was let go: an overlap counted twice");
}

void gpu_behind() {
    gpu_mode = kCaughtUp;
    present();
    gpu_mode = kStalled;   // (the GPU stops where it is: the frame before y's)
    const uint64_t a = region(6);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    present();
    const uint64_t its_list = flushed.back();   // (the list that drew it, sent by the present that ended its frame)
    draw(target_for(tex(a + 0x10000, 1280, 720)));   // (drawn over it from past its start)
    presents(3);
    CHECK(is_alive(y), "a render target was let go while the GPU had not run the frame that last used it");
    the_fence.completed = its_list;
    present();
    CHECK(!is_alive(y), "a render target drawn over is kept once the GPU ran the frame that last used it");
}

void bound_across_present() {
    gpu_mode = kOneBehind;
    const uint64_t a = region(7);
    Target* y = target_for(tex(a, 1280, 720));
    bound.insert(y);   // (NOP_SET_RT: a queue's colour target)
    draw(y);
    present();
    draw(y);           // (the next frame's first draws go into it, with no new NOP_SET_RT)
    bound.erase(y);    // (the queue binds others)
    Target* x = target_for(tex(a + 0x10000, 1280, 720));   // (drawn over it from past its start, in the same frame)
    draw(x);
    present();
    CHECK(is_alive(y), "a render target drawn into after a present while still bound was let go before the GPU ran that frame");
    draw(x);
    present();
    CHECK(!is_alive(y), "a render target drawn over after its last draw is kept once the GPU ran past it");
}

void sampled_later() {
    gpu_mode = kOneBehind;
    const uint64_t a = region(8);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    present();
    Target* x = target_for(tex(a + 0x10000, 1280, 720));
    draw(x);
    CHECK(sample(tex(a, 1280, 720)) == y, "a sampled texture's render target is not the one at its storage");
    present();
    CHECK(is_alive(y), "a render target sampled in the frame another was drawn over it in was let go before the GPU ran that frame");
    draw(x);
    present();
    CHECK(!is_alive(y), "a render target drawn over after it was last sampled is kept once the GPU ran past it");
}

void bound_by_queue() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(9);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    bound.insert(y);   // (a queue keeps it bound: its next draws may go into it)
    present();
    draw(target_for(tex(a + 0x10000, 1280, 720)));   // (another queue's pass draws over it)
    presents(3);
    CHECK(is_alive(y), "a render target a queue has bound was let go");
    bound.erase(y);
    present();
    CHECK(!is_alive(y), "a render target drawn over is kept once no queue has it bound");
}

void layered() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(10), step = 0x10000000;
    Target* array = target_for(tex(a, 1280, 720, kColour, NVN_TEXTURE_TARGET_2D_ARRAY, 6));
    Target* cube = target_for(tex(a + step, 256, 256, kColour, NVN_TEXTURE_TARGET_CUBEMAP, 6));
    Target* mips = target_for(tex(a + 2 * step, 1280, 720, kColour, NVN_TEXTURE_TARGET_2D, 1, 4));
    Target* volume = target_for(tex(a + 3 * step, 128, 128, kColour, NVN_TEXTURE_TARGET_3D, 16));
    Target* one = target_for(tex(a + 4 * step, 1280, 720, kColour, NVN_TEXTURE_TARGET_2D_ARRAY, 1));
    for (Target* t : {array, cube, mips, volume, one}) draw(t);
    present();
    // (a 2D target drawn over each from before its start, over an eighth of it or more: what lets a target of one layer go)
    for (int i = 0; i < 5; i++) draw(target_for(tex(a + i * step - 0x10000, 1280, 720)));
    presents(3);
    CHECK(is_alive(array) && is_alive(cube), "an array's or a cube map's render target (6 layers) was let go");
    CHECK(is_alive(mips), "a render target of 4 levels was let go");
    CHECK(is_alive(volume), "a 3D render target (16 slices) was let go");
    CHECK(!is_alive(one), "an array's render target of one layer, drawn over, is kept");
}

void dumping() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(11);
    dump_folder = "dumps";   // (RX_D3D12_DUMP_TARGETS: the logged frame's targets are kept for the dump)
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    dump_set.insert(y);
    present();
    Target* x = target_for(tex(a + 0x10000, 1280, 720));
    draw(x);
    dump_set.insert(x);
    presents(3);
    CHECK(is_alive(y), "a render target was let go while RX_D3D12_DUMP_TARGETS is set");
    dump_folder = nullptr;
    present();
    CHECK(!is_alive(y), "a render target drawn over is kept once no dump is asked for");
    dump_set.clear();
}

void long_unused() {
    gpu_mode = kCaughtUp;
    const uint64_t a = region(12);
    Target* y = target_for(tex(a, 1280, 720));
    draw(y);
    presents(100);   // (past the 64 presents whose timeline values are kept)
    CHECK(is_alive(y), "a render target nothing was drawn over was let go for being unused");
    draw(target_for(tex(a, 640, 360)));   // (from its start: past the 60 presents unused already)
    presents(2);
    CHECK(!is_alive(y), "a render target unused 100 presents, then drawn over from its start, is kept");
}

void rendered() {
    gpu_mode = kCaughtUp;
    Target* t = target_for(tex(region(13), 64, 64));
    CHECK(t->first_present == -1, "a render target made counts as drawn before any draw");
    const int64_t first = presents_counted;
    draw(t);
    CHECK(t->first_present == first, "target_rendered: the present a target was first drawn at is %lld, not %lld",
          (long long)t->first_present, (long long)first);
    presents(2);
    draw(t);
    CHECK(t->first_present == first, "target_rendered: a later draw moved the present the target was first drawn at");
    CHECK(targets_now == (uint64_t)presents_counted && t->used_present == targets_now && t->written_present == targets_now,
          "target_rendered: a draw is not stamped as the target's use and write with the presents counted (used %llu, written "
          "%llu, targets_now %llu, the presents %lld)", (unsigned long long)t->used_present,
          (unsigned long long)t->written_present, (unsigned long long)targets_now, (long long)presents_counted);
}

}  // namespace d3d

int main(int argc, char** argv) {
    using namespace d3d;
    const bool keep = argc > 1 && !strcmp(argv[1], "keep");
    checking = true;
    scratch(keep);
    same_start(keep);
    if (!keep) {
        in_turn(), sampled_long(), same_frame(), eighth(), summed(), gpu_behind(), bound_across_present(), sampled_later();
        bound_by_queue(), layered(), dumping(), long_unused(), rendered();
    }
    books();
    checking = false;
    targets.clear();
    if (fails) return 1;
    printf("ok [%s]: %llu render targets made, %llu let go (%llu MB)%s\n", keep ? "RX_D3D12_KEEP_TARGETS=1" : "defaults",
           (unsigned long long)made, (unsigned long long)gone_n, (unsigned long long)(gone_bytes >> 20),
           keep ? ": all kept" : ", each drawn over since its last use and the GPU past it");
    return 0;
}
"""

CENSUS = r"""
void census() {
    gpu_mode = kCaughtUp;
    // (target_bound: a queue's colour target, another's depth target)
    const uint64_t a = region(1), b = region(2);
    Target* y = target_for(tex(a, 1280, 720));
    Target* z = target_for(tex(b, 640, 360, kDepth));
    draw(y), draw(z);
    queues[0x1234].color[5].t = y;
    queues[0x5678].depth.t = z;
    CHECK(target_bound(y) && target_bound(z), "target_bound: a queue's colour or depth target is not bound");
    present();
    draw(target_for(tex(a + 0x10000, 1280, 720)));   // (drawn over each from past its start)
    draw(target_for(tex(b + 0x10000, 640, 360, kDepth)));
    presents(2);
    CHECK(is_alive(y) && is_alive(z), "a render target a queue has bound was let go (target_bound)");
    queues[0x1234].color[5].t = nullptr;
    queues[0x5678].depth.t = nullptr;
    CHECK(!target_bound(y) && !target_bound(z), "target_bound: a target no queue binds any more is bound");
    present();
    CHECK(!is_alive(y) && !is_alive(z), "a render target drawn over is kept once its queue binds others");
    // (the line: one unused 600 presents, one behind a newer one at its address, the dead ones let go)
    Target* idle = target_for(tex(region(3), 2560, 1440));
    draw(idle);
    presents(600);
    const uint64_t c = region(4);
    draw(target_for(tex(c, 1280, 720)));
    draw(target_for(tex(c, 640, 360)));   // (in the same frame: both kept, the first behind the second)
    present();
    size_t held = 0;
    uint64_t bytes = 0, unused = 0, unused_bytes = 0, behind = 0, behind_bytes = 0;
    for (const auto& [at, list] : targets) {
        uint64_t newest = 0;
        for (const auto& x : list) newest = std::max(newest, x->used);
        for (const auto& x : list) {
            held++, bytes += x->bytes;
            if (x->h_used + 600 <= stamp()) unused++, unused_bytes += x->bytes;
            if (x->used != newest) behind++, behind_bytes += x->bytes;
        }
    }
    CHECK(unused >= 1 && behind == 1 && gone_n == 2, "the census's case is not what it should be (%llu unused, %llu behind, "
          "%llu let go)", (unsigned long long)unused, (unsigned long long)behind, (unsigned long long)gone_n);
    char want[640];
    snprintf(want, sizeof want, "render targets: %zu at %zu addresses, %llu MB; %llu not used in 600 presents (%llu MB); %llu "
             "behind a newer one at their address (%llu MB); %llu dead ones let go (%llu MB), 0 made of their resources, 0 of those "
             "kept (0 MB); the most: 2560x1440 NVN 0x25 x1 14 MB, ", held, targets.size(), (unsigned long long)(bytes >> 20), (unsigned long long)unused,
             (unsigned long long)(unused_bytes >> 20), (unsigned long long)behind, (unsigned long long)(behind_bytes >> 20),
             (unsigned long long)gone_n, (unsigned long long)(gone_bytes >> 20));
    const std::string line = targets_line();
    CHECK(line.rfind(want, 0) == 0, "targets_line says\n  %s\nnot\n  %s...", line.c_str(), want);
}

}  // namespace d3d

int main() {
    using namespace d3d;
    checking = true;
    census();
    books();
    checking = false;
    targets.clear();
    queues.clear();
    if (fails) return 1;
    printf("ok: target_bound answers from the queues' bindings; targets_line counts the targets held, unused, behind and let go\n");
    return 0;
}
"""


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def build(cxx, folder, name, code):
    """The harness compiled: its exe, or None when it does not build"""
    source = folder / (name + ".cpp")
    source.write_text(code, encoding="utf-8")
    exe = folder / ("d3d12_dead_targets_" + name + ".exe")
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    if run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
            "-I", str(VK), str(source), "-o", str(exe)] + static):
        return None
    return exe


def wiring(texture, others, present):
    """What the harness stands in for, read from the source: target_for stamps the target it finds or makes as used, keeps a new
    one's size and VRAM, and counts it and puts its address in the map only past its last return with nothing made; every write
    that marks a render target drawn stamps it as written; and present sends the frame's list before textures_frame and records
    nothing between: a target is let go once the GPU completed the list sent at the present after its last use, so a use
    recorded between the two would be in a later list than its stamp says"""
    bad = []
    making = block(texture, "Target* target_for(const nvn_tex* t) {")
    made_at = making.find("auto x = std::make_unique<Target>();")
    if made_at < 0 or "x->used_present = targets_now" not in making[:made_at]:
        bad.append("target_for does not stamp the target it finds as used (used_present = targets_now)")
    new = making[made_at:] if made_at >= 0 else ""
    for text, what in (("x->size = t->L.size", "its storage's size (size)"), ("target_bytes += x->bytes", "its VRAM (target_bytes)"),
                       ("x->used_present = targets_now", "its use (used_present)")):
        if text not in new:
            bad.append("target_for does not keep a target it makes " + what)
    last_none = making.rfind("return nullptr")   # (a view's heap full, the device refusing it: nothing made)
    for text, what, then in (("target_bytes += x->bytes", "counts a target's VRAM (target_bytes)", "stays counted"),
                             ("targets[t->gpu]", "puts a target's address in the map", "leaves its address with no target")):
        at = making.find(text)
        if 0 <= at < last_none:
            bad.append("target_for %s before a return with nothing made: one that could not be made %s" % (what, then))
    for source in [texture] + others:
        for m in re.finditer(r"[^;{}]*\bdrawn = true[^;]*;", source):
            if "target_rendered(" not in m.group(0) and "written_present = targets_now" not in m.group(0):
                bad.append("a write that marks a render target drawn does not stamp it written: " + " ".join(m.group(0).split()))
    body = block(present, "void present(const nvn_tex* t, const int crop[4]) {")
    flush, end = body.find("cmd_flush()"), body.find("textures_frame(number)")
    if flush < 0 or end < 0 or flush > end:
        bad.append("present does not send the frame's list (cmd_flush) before textures_frame: the timeline's value kept for the "
                   "present is not the list that took the frame's render targets")
    else:
        for call in ("target_for(", "target_sampled(", "target_rendered(", "cmd()"):
            if call in body[flush:end]:
                bad.append("present records into the next list between cmd_flush and textures_frame (%s): a target used there is in "
                           "a later list than its stamp says" % call)
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    texture = TEXTURE.read_text(encoding="utf-8")
    common = "\n".join([
        block(texture, "bool same(const nvn_texdesc& a, const nvn_texdesc& b) {"),
        block(texture, "Target* target_sampled(const nvn_tex* t, DXGI_FORMAT fam) {"),
        block(texture, "bool array_target(int target) {"),
        block(texture, "uint32_t target_layers(const nvn_texdesc& d) {"),
        block(texture, "uint32_t target_slices(const nvn_texdesc& d) {"),
        block(texture, "void target_rendered(Target* t) {"),
    ])
    frame = between(texture, "void texture_stats(", "std::string textures_line() {")
    failed = 0
    with tempfile.TemporaryDirectory(prefix="d3d12-dead-targets-") as temporary:
        folder = Path(temporary)
        exe = build(args.cxx, folder, "rules", "\n".join([PREFIX, common, BOUND_STANDIN, frame, MODEL, RULES]))
        if not exe:
            print("FAIL: textures_frame and the render targets' rule do not build")
            return 1
        for keep in (False, True):
            env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_KEEP_TARGETS"}
            if keep:
                env["RX_D3D12_KEEP_TARGETS"] = "1"
            if run([str(exe)] + (["keep"] if keep else []), env=env):
                print("FAIL: render targets drawn over since their last use are not let go as they should be%s" %
                      (" (RX_D3D12_KEEP_TARGETS=1)" if keep else ""))
                failed = 1
        failed |= wiring(texture, [DRAW.read_text(encoding="utf-8"), REPLAY.read_text(encoding="utf-8")],
                         PRESENT.read_text(encoding="utf-8"))
        replay = REPLAY.read_text(encoding="utf-8")
        code = "\n".join([PREFIX, common, QUEUES, block(replay, "bool target_bound(const Target* t) {"), frame,
                          block(texture, "std::string targets_line() {"), MODEL, CENSUS])
        exe = build(args.cxx, folder, "census", code)
        if not exe:
            print("FAIL: target_bound and targets_line do not build")
            return 1
        env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_KEEP_TARGETS"}
        if run([str(exe)], env=env):
            print("FAIL: target_bound or the render targets' census line is not what it should be")
            failed = 1
    if not failed:
        print("PASS: the render targets drawn over since their last use go once the GPU ran past them, and no others")
    return failed


if __name__ == "__main__":
    sys.exit(main())
