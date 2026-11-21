"""The Direct3D 12 back end's draw targets (gpu/d3d12/d3d_draw.cpp bind_targets): a draw into the same views as the draw
before it on the same command list, with the same viewports, scissors, blend factor and stencil reference, sets none of
them again, and every draw's list holds what the draw takes.

Each draw bound its render targets (OMSetRenderTargets), its 16 viewports and scissors, its blend factor and its stencil
reference on the list. Set for each draw, they took 5.6 % of the replay threads' time on the CPU in the driver and the
runtime standing still in Castle Town's market, though most draws follow one into the same targets with the same state.
bind_targets, the draw targets' struct and the RTV and DSV heaps (d3d_internal.h's ViewHeap, d3d_device.cpp's alloc and
release) are cut out of the source and run here on a stand-in list that holds what was set on it (nothing on a new one),
the heaps' slots each remembering the view made in it:
  - 100 draws alike on one list set each of the five once;
  - 20,000 draws over ten sets of targets (one with no colour target, two with no depth target, four that bind some of
    another's views), four sets of viewports, three scissors, three blend factors and three stencil references, each
    mostly the one before, with lists sent now and then, depth targets bound read-only now and then, and a target's
    view given back and its slot taken by another view (d3d_device.cpp's heaps, cut), and one draw in five a mesh batch's
    member (bind_targets' keep: its targets' states asked for and nothing set on the list then, bound later by targets_set
    from what was kept, the draw's state changed meanwhile): after each, the list holds the views, viewports, scissors,
    blend factor and stencil reference the draw takes, and the viewports given back are the draw's; the targets are bound no
    more often than they change.

    python -I -B tests/test_d3d12_bind_targets.py [--cxx clang++]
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
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <random>
#include <vector>

// (the D3D12 parts the cut reaches, as d3d12.h names them)
typedef unsigned UINT;
typedef int BOOL;
typedef long LONG;
typedef size_t SIZE_T;
#define FALSE 0
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_RENDER_TARGET = 0x4, D3D12_RESOURCE_STATE_DEPTH_WRITE = 0x10,
                             D3D12_RESOURCE_STATE_DEPTH_READ = 0x20, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80 };
struct D3D12_CPU_DESCRIPTOR_HANDLE { SIZE_T ptr; };
struct D3D12_VIEWPORT { float TopLeftX, TopLeftY, Width, Height, MinDepth, MaxDepth; };
struct D3D12_RECT { LONG left, top, right, bottom; };
enum D3D12_DESCRIPTOR_HEAP_TYPE { D3D12_DESCRIPTOR_HEAP_TYPE_RTV = 2, D3D12_DESCRIPTOR_HEAP_TYPE_DSV = 3 };
struct ID3D12DescriptorHeap { SIZE_T start; };
template <class T> struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
constexpr D3D12_RESOURCE_STATES kDepthSampled =
    (D3D12_RESOURCE_STATES)(D3D12_RESOURCE_STATE_DEPTH_READ | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
void logf(const char*, ...) {}
uint64_t flushes = 0;   // (the lists sent)

// ---- the descriptor heaps (d3d_internal.h's and d3d_device.cpp's, cut): each slot remembers the view written in it, a number
// of its own, as a list reads it when bound
D3D12_CPU_DESCRIPTOR_HANDLE cpu_start(ID3D12DescriptorHeap* h) { return {h->start}; }
%(view_heap)s;
%(view_heap_alloc)s
%(view_heap_release)s
ViewHeap rtv_heap, dsv_heap;
ID3D12DescriptorHeap rtv_slots{0x100000}, dsv_slots{0x800000};
std::map<SIZE_T, int> holds;
int written = 0;
long slot_events = 0;   // (views given out and given back)
D3D12_CPU_DESCRIPTOR_HANDLE take(ViewHeap& heap) {   // (a slot, and a view made in it)
    D3D12_CPU_DESCRIPTOR_HANDLE h{};
    CHECK(heap.alloc(&h), "no slot for a view");
    holds[h.ptr] = ++written;
    slot_events++;
    return h;
}
void give_back(ViewHeap& heap, D3D12_CPU_DESCRIPTOR_HANDLE h) {   // (a target let go: its view's slot)
    holds.erase(h.ptr);
    heap.release(h);
    slot_events++;
}
int view_held(D3D12_CPU_DESCRIPTOR_HANDLE h) {
    const auto it = holds.find(h.ptr);
    return it == holds.end() ? -1 : it->second;
}

// ---- the targets and what bind_targets calls of d3d_texture.cpp
struct Target {
    bool drawn = false, e5 = false;
};
long level_states = 0, rendered = 0;
void target_level_state(Target*, uint32_t, uint32_t, D3D12_RESOURCE_STATES) { level_states++; }
void target_rendered(Target*) { rendered++; }
struct Attachment {
    Target* t = nullptr;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    uint32_t level = 0;
};
D3D12_CPU_DESCRIPTOR_HANDLE read_only{};   // (depth_view_read_only's: the depth target's read-only view)
D3D12_CPU_DESCRIPTOR_HANDLE depth_view_read_only(const Attachment&) { return read_only; }
struct State {   // (d3d_internal.h's, what bind_targets reads of it)
    float viewport[16][4]{};
    float depth_near = 0.0f, depth_far = 1.0f;
    int32_t scissor[4]{0, 0, 0, 0};
    uint32_t stencil_ref[2]{0, 0};
    float blend_color[4]{};
};

// ---- the command list: what a draw on it takes, as set on it (nothing on a new list), and the calls made
struct List {
    bool om = false, vps = false, scs = false, bf = false, sr = false;
    UINT nrt = 0;
    int rtv[8]{}, dsv = 0;   // (the views the slots held when bound; 0: no depth target)
    D3D12_VIEWPORT vp[16]{};
    D3D12_RECT sc[16]{};
    float blend[4]{};
    UINT stencil = 0;
    long om_calls = 0, vp_calls = 0, sc_calls = 0, bf_calls = 0, sr_calls = 0;
    void OMSetRenderTargets(UINT n, const D3D12_CPU_DESCRIPTOR_HANDLE* h, BOOL single, const D3D12_CPU_DESCRIPTOR_HANDLE* ds) {
        om_calls++;
        CHECK(n <= 8 && !single && (n == 0 || h), "OMSetRenderTargets(%%u, %%p, %%d)", n, (const void*)h, single);
        om = true, nrt = n;
        for (UINT i = 0; i < n && i < 8; i++) rtv[i] = view_held(h[i]);
        dsv = ds ? view_held(*ds) : 0;
    }
    void RSSetViewports(UINT n, const D3D12_VIEWPORT* v) {
        vp_calls++;
        CHECK(n == 16, "RSSetViewports(%%u)", n);
        vps = true;
        std::memcpy(vp, v, sizeof vp);
    }
    void RSSetScissorRects(UINT n, const D3D12_RECT* r) {
        sc_calls++;
        CHECK(n == 16, "RSSetScissorRects(%%u)", n);
        scs = true;
        std::memcpy(sc, r, sizeof sc);
    }
    void OMSetBlendFactor(const float f[4]) {
        bf_calls++;
        bf = true;
        std::memcpy(blend, f, sizeof blend);
    }
    void OMSetStencilRef(UINT r) {
        sr_calls++;
        sr = true, stencil = r;
    }
    void sent() { om = vps = scs = bf = sr = false; }   // (the next list holds none of it)
};
typedef List ID3D12GraphicsCommandList;

// ---- gpu/d3d12/d3d_draw.cpp, cut
%(draw_targets)s;
%(bound)s
%(bind_targets)s

// ---- the checks
List list;
void send() {   // (cmd_flush: the open list goes, rings_flushed counts it)
    list.sent();
    flushes++;
}
// What a draw takes (the viewport as the game gives it, of a positive size; the scissor clipped to the target, none: all of it)
D3D12_VIEWPORT viewport_of(const State& s, int i) {
    return {s.viewport[i][0], s.viewport[i][1], s.viewport[i][2], s.viewport[i][3], s.depth_near, s.depth_far};
}
D3D12_RECT scissor_of(const State& s, const DrawTargets& g) {
    if (s.scissor[2] <= 0 || s.scissor[3] <= 0) return {0, 0, (LONG)g.width, (LONG)g.height};
    const LONG l = std::max(0, s.scissor[0]), t = std::max(0, s.scissor[1]);
    return {l, t, std::max<LONG>(l, std::min<LONG>(s.scissor[0] + s.scissor[2], (LONG)g.width)),
            std::max<LONG>(t, std::min<LONG>(s.scissor[1] + s.scissor[3], (LONG)g.height))};
}
bool same_vp(const D3D12_VIEWPORT& a, const D3D12_VIEWPORT& b) { return !std::memcmp(&a, &b, sizeof a); }
bool same_rect(const D3D12_RECT& a, const D3D12_RECT& b) { return !std::memcmp(&a, &b, sizeof a); }
// The list holds what the draw takes: its views, as their slots hold them now, its viewports, scissors, blend factor and
// stencil reference; and the viewports given back are its own
void holds_the_draw(const char* what, long draw, const State& s, const DrawTargets& g, const Attachment& depth, bool depth_read,
                    const D3D12_VIEWPORT vp[16]) {
    CHECK(list.om && list.vps && list.scs && list.bf && list.sr, "%%s, draw %%ld: the list has no %%s", what, draw,
          !list.om ? "targets" : !list.vps ? "viewports" : !list.scs ? "scissors" : !list.bf ? "blend factor" : "stencil reference");
    bool views = list.nrt == g.nrt;
    for (UINT i = 0; i < g.nrt && views; i++) views = list.rtv[i] == view_held(g.rtvh[i]);
    const int dsv = !g.ds ? 0 : view_held(depth_read && read_only.ptr ? read_only : depth.view);
    CHECK(views && list.dsv == dsv, "%%s, draw %%ld: the list's targets are not the draw's (%%u colour, depth view %%d; the draw's %%u, %%d)",
          what, draw, list.nrt, list.dsv, g.nrt, dsv);
    bool vps = true, given = true;
    for (int i = 0; i < 16; i++) {
        const D3D12_VIEWPORT want = viewport_of(s, i);
        vps = vps && same_vp(list.vp[i], want), given = given && same_vp(vp[i], want);
    }
    CHECK(vps, "%%s, draw %%ld: the list's viewports are not the draw's", what, draw);
    CHECK(given, "%%s, draw %%ld: the viewports given back are not the draw's", what, draw);
    bool scs = true;
    for (int i = 0; i < 16; i++) scs = scs && same_rect(list.sc[i], scissor_of(s, g));
    CHECK(scs, "%%s, draw %%ld: the list's scissors are not the draw's", what, draw);
    CHECK(!std::memcmp(list.blend, s.blend_color, sizeof list.blend), "%%s, draw %%ld: the list's blend factor is not the draw's",
          what, draw);
    CHECK(list.stencil == (s.stencil_ref[0] & 0xFF), "%%s, draw %%ld: the list's stencil reference %%u, the draw's %%u", what, draw,
          list.stencil, s.stencil_ref[0] & 0xFF);
}

// Ten sets of targets, their colour views and their depth view: six of their own, and four of the first two's views (two of
// the second's four colour views and its depth view; its four colour views and no depth view; the first's depth view with
// another colour view; the second's views with its last colour view another)
Target colour[8], depth_targets[3];
struct Set {
    DrawTargets g;
    Attachment depth;
};
std::vector<Set> sets;
void make_sets() {
    ID3D12DescriptorHeap* const slots[2] = {&rtv_slots, &dsv_slots};
    ViewHeap* const heaps[2] = {&rtv_heap, &dsv_heap};
    for (int k = 0; k < 2; k++) heaps[k]->heap.p = slots[k], heaps[k]->step = 64, heaps[k]->count = 1024;
    const int shapes[6][2] = {{1, 1}, {4, 1}, {2, 0}, {0, 2}, {1, 0}, {3, 1}};   // (colour targets, depth: 0 none, 1 or 2)
    for (const auto& sh : shapes) {
        Set x;
        x.g.nrt = (UINT)sh[0];
        x.g.width = 1920, x.g.height = 1080;
        for (int i = 0; i < sh[0]; i++) x.g.ct[i] = &colour[i], x.g.rtvh[i] = take(rtv_heap);
        if (sh[1]) {
            x.g.ds = &depth_targets[sh[1]];
            x.depth.t = x.g.ds, x.depth.view = take(dsv_heap);
        }
        sets.push_back(x);
    }
    Set fewer = sets[1], no_depth = sets[1], other_colour = sets[0], other_last = sets[1];
    fewer.g.nrt = 2;
    no_depth.g.ds = nullptr, no_depth.depth = Attachment{};
    other_colour.g.ct[0] = &colour[5], other_colour.g.rtvh[0] = take(rtv_heap);   // (the first's depth view, another colour view)
    other_last.g.ct[3] = &colour[6], other_last.g.rtvh[3] = take(rtv_heap);       // (the second's, its last colour view another)
    for (const Set& x : {fewer, no_depth, other_colour, other_last}) sets.push_back(x);
}
State state_of(int vps, int scissor, int blend, int stencil) {
    State s;
    for (int i = 0; i < 16; i++) {
        s.viewport[i][0] = (float)(vps * 10 + i), s.viewport[i][1] = (float)(vps * 3);
        s.viewport[i][2] = 640.0f + (float)(vps * 320), s.viewport[i][3] = 360.0f + (float)(vps * 180);
    }
    s.depth_near = 0.0f, s.depth_far = vps == 3 ? 0.5f : 1.0f;
    const int32_t rects[3][4] = {{0, 0, 0, 0}, {100, 50, 800, 600}, {1800, 1000, 400, 400}};   // (none, inside, over the edge)
    std::memcpy(s.scissor, rects[scissor], sizeof s.scissor);
    const float colours[3][4] = {{0, 0, 0, 0}, {1, 1, 1, 1}, {0.25f, 0.5f, 0.75f, 1}};
    std::memcpy(s.blend_color, colours[blend], sizeof s.blend_color);
    s.stencil_ref[0] = (uint32_t)(stencil * 0x80 + 1), s.stencil_ref[1] = 7;
    return s;
}

void alike() {   // (100 draws alike on one list: each set once)
    send();
    const Set& x = sets[0];
    const State s = state_of(1, 1, 2, 1);
    const long om = list.om_calls, vp = list.vp_calls, sc = list.sc_calls, bf = list.bf_calls, sr = list.sr_calls;
    const long ls = level_states, rd = rendered;
    for (long i = 0; i < 100; i++) {
        D3D12_VIEWPORT vps[16];
        bind_targets(&list, s, x.g, x.depth, vps, false);
        holds_the_draw("100 draws alike", i, s, x.g, x.depth, false, vps);
    }
    CHECK(list.om_calls - om == 1 && list.vp_calls - vp == 1 && list.sc_calls - sc == 1 && list.bf_calls - bf == 1 &&
              list.sr_calls - sr == 1,
          "100 draws alike on one list: the targets bound %%ld times, the viewports set %%ld, the scissors %%ld, the blend factor "
          "%%ld, the stencil reference %%ld (once each)",
          list.om_calls - om, list.vp_calls - vp, list.sc_calls - sc, list.bf_calls - bf, list.sr_calls - sr);
    CHECK(level_states - ls == 200 && rendered - rd == 200, "100 draws into a colour and a depth target: %%ld state changes asked, "
          "%%ld marked drawn (200 each: each draw's)", level_states - ls, rendered - rd);
}

void many() {   // (20,000 draws, each mostly the one before)
    std::mt19937 rng(12345);
    const auto chance = [&](int percent) { return (int)(rng() %% 100) < percent; };
    send();
    int set = 0, vps = 0, scissor = 0, blend = 0, stencil = 0;
    bool depth_read = false;
    long need_bind = 0;   // (draws whose targets differ from the bound ones: a new list, other views, or a slot taken again)
    const long om0 = list.om_calls;
    bool fresh = true;
    int last_set = -1;
    bool last_read = false;
    long last_events = slot_events;
    for (long draw = 0; draw < 20000; draw++) {
        if (chance(1)) send(), fresh = true;
        if (chance(10)) set = (int)(rng() %% sets.size());
        if (chance(10)) vps = (int)(rng() %% 4);
        if (chance(10)) scissor = (int)(rng() %% 3);
        if (chance(5)) blend = (int)(rng() %% 3);
        if (chance(5)) stencil = (int)(rng() %% 3);
        if (chance(5)) depth_read = !depth_read;
        read_only = depth_read ? D3D12_CPU_DESCRIPTOR_HANDLE{0x900000} : D3D12_CPU_DESCRIPTOR_HANDLE{0};
        holds[0x900000] = 999999;
        if (chance(1)) {   // (a target's view given back and its slot taken by another view: the same handle, another view)
            Set& x = sets[rng() %% 6];
            if (x.g.nrt) {
                const UINT i = (UINT)(rng() %% x.g.nrt);
                give_back(rtv_heap, x.g.rtvh[i]);
                x.g.rtvh[i] = take(rtv_heap);
            } else if (x.g.ds) {
                give_back(dsv_heap, x.depth.view);
                x.depth.view = take(dsv_heap);
            }
        }
        const Set& x = sets[set];
        const State s = state_of(vps, scissor, blend, stencil);
        const bool reads = depth_read && x.g.ds;
        if (fresh || set != last_set || reads != last_read || slot_events != last_events) need_bind++;
        fresh = false, last_set = set, last_read = reads, last_events = slot_events;
        D3D12_VIEWPORT given[16];
        if (chance(20)) {   // (a mesh batch's member: its targets in their states and marked drawn now, bound later from what was kept)
            const long calls = list.om_calls + list.vp_calls + list.sc_calls + list.bf_calls + list.sr_calls, ls = level_states;
            BindKept k;
            D3D12_VIEWPORT unused[16];
            State gone = s;
            bind_targets(nullptr, gone, x.g, x.depth, unused, depth_read, &k);
            gone = state_of((vps + 1) %% 4, (scissor + 1) %% 3, (blend + 1) %% 3, (stencil + 1) %% 3);   // (moved on since)
            CHECK(list.om_calls + list.vp_calls + list.sc_calls + list.bf_calls + list.sr_calls == calls,
                  "20,000 draws, draw %%ld: its targets kept to be bound later, but something was set on the list", draw);
            CHECK(level_states - ls == (long)x.g.nrt + (x.g.ds ? 1 : 0),
                  "20,000 draws, draw %%ld: its targets kept to be bound later, %%ld of their states asked for now (%%ld)", draw,
                  level_states - ls, (long)x.g.nrt + (x.g.ds ? 1 : 0));
            targets_set(&list, k.s, x.g, k.dsv, given);   // (as mesh_batch_emit records the draw)
        } else {
            bind_targets(&list, s, x.g, x.depth, given, depth_read);
        }
        holds_the_draw("20,000 draws", draw, s, x.g, x.depth, depth_read, given);
    }
    CHECK(list.om_calls - om0 <= need_bind, "20,000 draws: the targets bound %%ld times, %%ld draws took other targets than the one "
          "before", list.om_calls - om0, need_bind);
    printf("20,000 draws: the targets bound %%ld times (%%ld draws took other targets than the one before), the viewports set %%ld "
           "times, the scissors %%ld, the blend factor %%ld, the stencil reference %%ld; %%llu lists\n", list.om_calls - om0, need_bind,
           list.vp_calls, list.sc_calls, list.bf_calls, list.sr_calls, (unsigned long long)flushes);
}
}  // namespace d3d

int main() {
    d3d::make_sets();
    d3d::alike();
    d3d::many();
    if (d3d::bad) return 1;
    printf("PASS: a draw into the same targets with the same state sets none of it again, and each list holds what its draws take\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = DRAW.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    device = DEVICE.read_text(encoding="utf-8")
    bound = block(src, "struct BoundTargets {") + " bound_targets;" if "struct BoundTargets {" in src else ""
    code = HARNESS % {
        "view_heap": block(internal, "struct ViewHeap {"),
        "view_heap_alloc": block(device, "bool ViewHeap::alloc(D3D12_CPU_DESCRIPTOR_HANDLE* out) {"),
        "view_heap_release": block(device, "void ViewHeap::release(D3D12_CPU_DESCRIPTOR_HANDLE h) {"),
        "draw_targets": block(src, "struct DrawTargets {"),
        "bound": bound,
        "bind_targets": "\n".join([block(src, "struct BindState {") + ";", block(src, "struct BindKept {") + ";",
                                   block(src, "template <class S>\nvoid targets_set("),
                                   block(src, "void bind_targets(ID3D12GraphicsCommandList* l, const State& s, const DrawTargets& g,")]),
    }
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-bind-targets-") as temporary:
        folder = Path(temporary)
        (folder / "bind_targets_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_bind_targets_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-missing-field-initializers", str(folder / "bind_targets_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: bind_targets does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a draw into the targets bound before sets them again, or a list holds other targets or state than its "
                  "draws take")
            return 1
    print("PASS: bind_targets binds what changed since the draw before on the list, and each list holds what its draws take")
    return 0


if __name__ == "__main__":
    sys.exit(main())
