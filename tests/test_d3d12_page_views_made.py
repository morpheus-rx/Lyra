"""The Direct3D 12 back end's page table and its twin with the recorder on (gpu/d3d12/d3d_draw.cpp page_view,
mirror_view_take, mirror_pages_mirror, mirror_pages_range; gpu/d3d12/d3d_memory.cpp pages_map; RX_D3D12_RECORDER,
RX_D3D12_MIRROR_PAGES; docs/d3d12.md).

The page table and its twin are in the GPU upload heap: the CPU writes an entry (a view slot, and an offset in that view)
and the GPU reads it at once, lists in flight too. With the recorder on, view_uav only packs a view for the recorder's
thread, which makes it later: an entry that points at the slot before then sends the GPU to the slot's old view. In Castle
Town's market (2026-11-23, RX_D3D12_RECORDER=1) a list page-faulted in a VRAM mirror given up and released (DRED: "freed
there lately: the VRAM mirror of pool"): a mirror made at a present took a slot given up before, and the twin pointed its
pool's pages at the slot while the new view still waited in the ring.

page_view, mirror_view_take, mirror_pages_mirror, mirror_pages_range, marked_in, page_table and page_table_shadow
(d3d_draw.cpp) and pages_map (d3d_memory.cpp) are cut out of the sources and run with the page table's windows
(gpu/vk/page_table_census.h) and stand-ins: the shader-visible heap (each slot's view as last made), view_uav (made at once
with the recorder off, packed with it on), rec::settle (everything packed made), the timeline (the values sent, the GPU's
completed one behind them) and the marks of GPU work. A seeded model opens pools and opens some again larger (their live
pages then move to the new pool's view), makes their VRAM mirrors, gives them up (released once the GPU passed the list
they were given up in) and makes them again (their slots taken again), and marks pages GPU work writes, with the recorder
on or off at each step. Every entry of the page table and the twin over the pools is checked after each step, before the
recorder makes what it was handed, and whenever the recorder is settled:
  - it points at no view still packed, and at a view made of no buffer released: of its pool's buffer as the newest
    opening has it, or of that pool's mirror now, over the page's bytes;
  - where the pool's view has a mirror's view the GPU was past at the last present the twin points into it (thousands of
    entries do), but at a page GPU work writes, which stays the pool's;
  - a mirror's slot given up is taken again only once the GPU passed the list it was given up in (hundreds are);
  - the twin points at a mirror's view only once the GPU passed the list that was open when the view was written: a list
    that began before may hold the slot's old view in a GPU cache line it read for a neighbouring slot (D3D12 lets no
    descriptor change that work in flight may read), so a slot taken again would read the mirror released before. The
    model runs mirror_pages_due, which mirrors_make runs at each present (an empty stand-in where the source has none).
Broken variants must fail, each for its reason: page_view's slot handed back before its view is made (the code before
the fix), the twin taking a mirror's views at once, or one value early, or never, a slot given up free at the value
sent, mirror_view_take not asking the GPU how far it is, and the twin blind to the pages GPU work writes.

    python -I -B tests/test_d3d12_page_views_made.py [--cxx clang++]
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
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"
CENSUS = ROOT / "gpu" / "vk" / "page_table_census.h"

HEAD = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <utility>
#if defined(__x86_64__) || defined(_M_X64) || defined(__i386__)
#include <immintrin.h>   // (page_view's _mm_sfence)
#else
static inline void _mm_sfence() {}
#endif
#include <vector>
#include "page_table_census.h"

typedef size_t SIZE_T;
typedef unsigned UINT;
struct ID3D12Resource {
    bool released = false;   // (a mirror given up, once the GPU passed the list it was given up in)
};
struct D3D12_CPU_DESCRIPTOR_HANDLE {
    SIZE_T ptr;
};
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R32_TYPELESS = 39 };
enum D3D12_UAV_DIMENSION { D3D12_UAV_DIMENSION_UNKNOWN = 0, D3D12_UAV_DIMENSION_BUFFER = 1 };
enum D3D12_BUFFER_UAV_FLAGS { D3D12_BUFFER_UAV_FLAG_NONE = 0, D3D12_BUFFER_UAV_FLAG_RAW = 1 };
struct D3D12_BUFFER_UAV {
    uint64_t FirstElement;
    UINT NumElements;
    UINT StructureByteStride;
    uint64_t CounterOffsetInBytes;
    D3D12_BUFFER_UAV_FLAGS Flags;
};
struct D3D12_UNORDERED_ACCESS_VIEW_DESC {
    DXGI_FORMAT Format;
    D3D12_UAV_DIMENSION ViewDimension;
    D3D12_BUFFER_UAV Buffer;
};
void logf(const char*, ...) {}

// (the timeline: the last value sent, and the GPU's completed one behind it)
struct Fence {
    uint64_t done = 0;
    uint64_t GetCompletedValue() const { return done; }
};
static Fence the_fence;
static struct {
    uint64_t signaled = 0;
    Fence* fence = &the_fence;
} dev;

// (the shader-visible heap: each slot's view as last made; and the views packed for the recorder, not made yet)
struct View {
    ID3D12Resource* buf = nullptr;
    uint64_t first = 0, words = 0;
    bool raw = false;
};
static std::vector<View> heap(4096);
// (each slot's view: the value of the list open when it was written, made then or packed for the recorder)
static std::vector<uint64_t> made_at(4096, 0);
static uint64_t due_seen = 0;   // (how far the GPU was at the last present's mirror_pages_due)
struct Packed {
    uint64_t slot;
    View v;
};
static std::vector<Packed> packed;
static bool recorder_on = false;
static const D3D12_CPU_DESCRIPTOR_HANDLE view_cpu{1 << 20};
static const UINT view_step = 32;
static void view_uav(ID3D12Resource* r, ID3D12Resource*, const D3D12_UNORDERED_ACCESS_VIEW_DESC* d,
                     D3D12_CPU_DESCRIPTOR_HANDLE h) {
    const uint64_t slot = (h.ptr - view_cpu.ptr) / view_step;
    if (h.ptr < view_cpu.ptr || slot >= heap.size()) {
        std::printf("FAIL: a view written outside the heap\n");
        std::exit(1);
    }
    const View v{r, d->Buffer.FirstElement, d->Buffer.NumElements,
                 d->Format == DXGI_FORMAT_R32_TYPELESS && d->ViewDimension == D3D12_UAV_DIMENSION_BUFFER &&
                     (d->Buffer.Flags & D3D12_BUFFER_UAV_FLAG_RAW) != 0};
    made_at[slot] = dev.signaled + 1;
    if (recorder_on) packed.push_back({slot, v});   // (made when the recorder gets to it, before that list's signal)
    else heap[slot] = v;
}
static void at_settle();   // (the model's: the entries checked against the views still packed)
namespace rec {
static int64_t settled_views = 0;
static void settle() {   // (the recorder caught up: everything packed made)
    if (packed.empty()) return;
    at_settle();
    settled_views += (int64_t)packed.size();
    for (const Packed& p : packed) heap[p.slot] = p.v;
    packed.clear();
}
}  // namespace rec

// (the source's are larger: the model's pools need fewer, and few mirror slots make them taken again often)
constexpr uint64_t kPoolViews = 4, kPoolViewsMax = 64;
constexpr uint64_t kMirrorViews = kPoolViews + kPoolViewsMax + 8, kMirrorViewsMax = 12;

static uint64_t* pages_cpu = nullptr;          // (the page table, as the GPU reads it)
static uint64_t pool_views_used = 0;
static uint64_t* mirror_pages_cpu = nullptr;   // (its twin, as the GPU reads it)
static std::vector<uint64_t> pages_shadow;
static std::map<uint64_t, uint64_t> gpu_pages, store_pages, back_pages;

template <class T>
struct Held {   // (Ref<T>, as far as the cut code uses it)
    T* p = nullptr;
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
struct Mirror {
    Held<ID3D12Resource> buf;
    uint64_t lo = 0, hi = 0;   // (the guest range its pool's buffer holds, from the buffer's start)
};
struct Opened {
    uint64_t lo = 0, hi = 0;
    Held<ID3D12Resource> buf;
    std::vector<int64_t> views;   // (its page views, made at its first map: pages_map, where the source keeps them)
};
"""

MODEL = r"""
static std::mt19937_64 rng(1123);
static uint64_t rnd(uint64_t n) { return n ? rng() % n : 0; }
struct Kind {
    int64_t n = 0;
    uint64_t page = 0, slot = 0;   // (the first)
};
static std::map<std::string, Kind> fails;
static void fail(const char* what, uint64_t page, uint64_t slot) {
    Kind& k = fails[what];
    if (!k.n++) k.page = page, k.slot = slot;
}

static ID3D12Resource resources[1 << 14];
static size_t resources_made = 0;
static ID3D12Resource* new_buffer() {
    if (resources_made == std::size(resources)) {
        std::printf("FAIL: the model made more buffers than it holds\n");
        std::exit(1);
    }
    return &resources[resources_made++];
}

constexpr uint64_t kBase = mkwvk::kPageWindows[0].base;   // (the model's pools: in the first window, whose entries come first)
constexpr uint64_t kRoom = 256ull << 20;                    // (each pool's room: opened again larger within it)
constexpr int kPools = 8;
static_assert(mkwvk::kPageWindows[0].first == 0 && kPools * kRoom <= mkwvk::kPageWindows[0].bytes);
struct Pool {
    uint64_t lo = 0, hi = 0;   // (its newest opening's range)
    Opened* o = nullptr;
};
static std::vector<std::unique_ptr<Opened>> openings;
static Pool pools[kPools];
static std::map<ID3D12Resource*, Mirror> mirrors;                 // (by the pool's buffer, as the back end keeps them)
static std::vector<std::pair<uint64_t, ID3D12Resource*>> dying;   // (mirrors given up: released once the GPU passed the value)
static std::map<uint64_t, uint64_t> given_up_at;   // (a mirror's slot given up -> the value of the list it was given up in)
static int64_t entries = 0, through_mirrors = 0, taken_again = 0, opened_again = 0, marked = 0;

/// Each entry of the page table and the twin over the pools, as a list in flight may read it now. Settling: only that none
/// points at a view still packed (the model's pools and mirrors may be half way through a change then)
static void check_entries(bool settling) {
    std::vector<char> pending(heap.size(), 0);
    for (const Packed& q : packed) pending[q.slot] = 1;
    for (int k = 0; k < kPools; k++) {
        const Pool& pl = pools[k];
        if (!pl.o) continue;
        ID3D12Resource* buf = pl.o->buf.p;
        const auto mi = mirrors.find(buf);
        const Mirror* m = mi != mirrors.end() && mi->second.buf ? &mi->second : nullptr;
        auto g = gpu_pages.lower_bound(pl.lo);   // (marks are single pages, each in one pool's room)
        for (uint64_t p = pl.lo; p < pl.hi; p += 4096) {
            while (g != gpu_pages.end() && g->second <= p) ++g;
            const bool written = g != gpu_pages.end() && g->first <= p;
            const uint64_t i = (p - kBase) >> 12, e = pages_cpu[i], t = mirror_pages_cpu[i], s = e >> 32, ts = t >> 32;
            entries++;
            if (pending[s]) {
                fail(settling ? "the page table points at a view still packed as the recorder settles: written before its view "
                                "was made"
                              : "the page table points at a view the recorder has not made yet: a list in flight reads the "
                                "slot's old view",
                     p, s);
                continue;
            }
            if (!written && ts >= kMirrorViews && pending[ts]) {
                const View& old = heap[ts];
                fail(settling ? "the twin points at a mirror's view still packed as the recorder settles: written before the "
                                "view was made"
                     : !old.buf ? "the twin points at a mirror's view the recorder has not made yet: a list in flight reads "
                                  "an empty slot"
                     : old.buf->released ? "the twin points at a mirror's view the recorder has not made yet: a list in "
                                           "flight reads the slot's old view, of a mirror released since (a page fault)"
                                         : "the twin points at a mirror's view the recorder has not made yet: a list in "
                                           "flight reads the slot's old view, of another buffer",
                     p, ts);
                continue;
            }
            if (settling) continue;
            const View& v = heap[s];
            if (!e || !v.buf) fail("a page of an open pool points at no view in the page table", p, s);
            else if (v.buf->released) fail("the page table points at a view of a buffer released since", p, s);
            else if (v.buf != buf || !v.raw || v.first * 4 + (e & 0xFFFFFFFFull) != p - pl.o->lo)
                fail("the page table's entry is not the newest opening's view over the page's bytes", p, s);
            if (written) {
                if (t != e) fail("a page GPU work writes points elsewhere in the twin than in the page table", p, ts);
                continue;
            }
            const uint64_t ms = s >= kPoolViews && s - kPoolViews < pool_views.size() ? pool_views[s - kPoolViews].mirror : 0;
            if (ts < kMirrorViews) {
                if (t != e) fail("the twin points at another pool view than the page table", p, ts);
                else if (ms && m && due_seen >= made_at[ms])
                    fail("the twin does not point into the pool's mirror, which has a view of the page every list in "
                         "flight began after as of the last present",
                         p, ms);
                continue;
            }
            through_mirrors++;
            const View& w = heap[ts];
            if (!w.buf) fail("the twin points at a slot no view was made in", p, ts);
            else if (w.buf->released) fail("the twin points at a view of a mirror released since (a page fault)", p, ts);
            else if (!m || w.buf != m->buf.p || ts != ms || !w.raw || w.first * 4 + (t & 0xFFFFFFFFull) != p - pl.o->lo)
                fail("the twin points at a view that is not its pool's mirror's now, over the page's bytes", p, ts);
            if (the_fence.done < made_at[ts])
                fail("the twin points at a mirror's view written after a list in flight began: that list may read the "
                     "slot's old view from a GPU cache line it holds (a page fault when it was a mirror released since)",
                     p, ts);
        }
    }
}
static void at_settle() { check_entries(true); }

static void catch_up() {   // (the recorder makes what it was handed, in its own time)
    for (const Packed& q : packed) heap[q.slot] = q.v;
    packed.clear();
}

static void give_up(ID3D12Resource* pool) {   // (as mirrors_make gives one up)
    const auto it = mirrors.find(pool);
    if (it == mirrors.end() || !it->second.buf) return;
    Mirror& m = it->second;
    for (const PoolView& v : pool_views)
        if (v.buf == pool && v.mirror) given_up_at[v.mirror] = dev.signaled + 1;   // (the open list may read it yet)
    mirror_pages_mirror(pool, m, false);
    dying.push_back({dev.signaled + 1, m.buf.p});
    m.buf.p = nullptr;
}

static void make(int k) {   // (as mirrors_make makes one)
    ID3D12Resource* pool = pools[k].o->buf.p;
    Mirror& m = mirrors[pool];
    if (m.buf) return;
    m.lo = pools[k].o->lo, m.hi = pools[k].o->hi;
    m.buf.p = new_buffer();
    mirror_pages_mirror(pool, m, true);
    for (const PoolView& v : pool_views) {
        if (v.buf != pool || !v.mirror) continue;
        const auto g = given_up_at.find(v.mirror);
        if (g == given_up_at.end()) continue;
        taken_again++;
        if (the_fence.done < g->second)
            fail("a mirror's slot taken again before the GPU passed the list it was given up in", 0, v.mirror);
        given_up_at.erase(g);
    }
}

static void open(int k, bool again) {   // (as open_pool opens one, 64 KB aligned)
    Pool& pl = pools[k];
    const uint64_t room = kBase + (uint64_t)k * kRoom + (16ull << 20);
    auto o = std::make_unique<Opened>();
    if (!again) {
        o->lo = room, o->hi = room + ((1 + rnd(24)) << 20) + (rnd(16) << 16);
    } else {   // (larger, over the pages of the one before, which lists in flight may still read)
        o->lo = std::max(room - (16ull << 20), pl.lo - (rnd(4) << 16));
        o->hi = std::min(room + kRoom - (32ull << 20), pl.hi + ((1 + rnd(16)) << 16));
        opened_again++;
    }
    o->buf.p = new_buffer();
    ID3D12Resource* old = pl.o ? pl.o->buf.p : nullptr;
    pages_map(*o, o->lo, o->hi);
    pl.lo = o->lo, pl.hi = o->hi, pl.o = o.get();
    openings.push_back(std::move(o));
    if (old) give_up(old);   // (no entry points into the old pool's mirror now: mirrors_make gives it up)
}

static void mark(int k) {   // (GPU work writes a page: its twin entry goes back to the pool, as mirror_mark has it)
    const uint64_t p = pools[k].lo + (rnd((pools[k].hi - pools[k].lo) >> 12) << 12);
    if (marked_in(gpu_pages, p, p + 4096)) return;
    gpu_pages[p] = p + 4096;
    marked++;
    mirror_pages_range(p, p + 4096);
}

int main() {
    const uint64_t n = mkwvk::kPageWindows[0].bytes >> 12;
    std::vector<uint64_t> table(n), twin(n);
    pages_cpu = table.data(), mirror_pages_cpu = twin.data();
    pages_shadow.assign(n, 0);
    for (int k = 0; k < kPools; k++) open(k, false);   // (the recorder off)
    check_entries(false);
    for (int step = 0; step < 1500; step++) {
        recorder_on = rnd(4) != 0;
        dev.signaled += rnd(3);
        the_fence.done = std::min(dev.signaled, the_fence.done + rnd(3));
        size_t kept = 0;
        for (const auto& d : dying)
            if (d.first > the_fence.done) dying[kept++] = d;
            else d.second->released = true;
        dying.resize(kept);
        due_seen = the_fence.done;
        mirror_pages_due();   // (as mirrors_make at each present)
        const int k = (int)rnd(kPools);
        switch (rnd(10)) {
            case 0:
                if (opened_again < 40) open(k, true);
                break;
            case 1:
            case 2:
            case 3:
                give_up(pools[k].o->buf.p);
                break;
            case 4:
                mark(k);
                break;
            default:
                make(k);
                break;
        }
        check_entries(false);
        catch_up();
    }
    for (const auto& [what, f] : fails)
        std::printf("FAIL: %s: %lld times, first at page %#llx, slot %llu\n", what.c_str(), (long long)f.n,
                    (unsigned long long)f.page, (unsigned long long)f.slot);
    const bool little = through_mirrors < 1000 || taken_again < 100 || opened_again < 20 || marked < 50;
    std::printf("%s: %lld entries checked, %lld through mirrors, %lld slots taken again, %lld pools opened again, %lld "
                "pages marked, %lld views made as the recorder settled\n", little ? "FAIL: the model ran too little" : "model",
                (long long)entries, (long long)through_mirrors, (long long)taken_again, (long long)opened_again,
                (long long)marked, (long long)rec::settled_views);
    return fails.empty() && !little ? 0 : 1;
}
"""

FIX_VIEW = ("    rec::settle();   // (RX_D3D12_RECORDER: the view made before the page table points at it, which the GPU reads "
            "at once)\n")

# (name, the cut, its text, the broken text, what the model must say, whether the text is the fix's own: with the fix not in
# the source, the source as it is is that variant, and fails)
BROKEN = [
    ("page_view's slot handed back before its view is made", "page_view", FIX_VIEW, "",
     "the page table points at a view the recorder has not made yet", True),
    ("the twin taking a mirror's views at once", "mirror_pages_range", "pv.mirror && !pv.mirror_at", "pv.mirror",
     "written after a list in flight began", True),
    ("the twin taking a mirror's views one value early", "mirror_pages_due",
     "const uint64_t done = dev.fence->GetCompletedValue();", "const uint64_t done = dev.fence->GetCompletedValue() + 1;",
     "written after a list in flight began", True),
    ("the twin never taking a mirror's views", "mirror_pages_due", "if (v.mirror_at && v.mirror_at <= done) v.mirror_at = 0;",
     "if (v.mirror_at && false) v.mirror_at = 0;", "the twin does not point into the pool's mirror", True),
    ("a mirror's slot given up free at the value sent", "mirror_pages_mirror",
     "mirror_views_dying.push_back({dev.signaled + 1, v.mirror});", "mirror_views_dying.push_back({dev.signaled, v.mirror});",
     "taken again before the GPU passed the list it was given up in", False),
    ("mirror_view_take not asking the GPU how far it is", "mirror_view_take",
     "const uint64_t done = dev.fence->GetCompletedValue();", "const uint64_t done = ~0ull;",
     "taken again before the GPU passed the list it was given up in", False),
    ("the twin blind to the pages GPU work writes", "mirror_pages_range",
     "const bool marked = (g != gpu_pages.end() && g->first <= p) ||", "const bool marked = false ||",
     "a page GPU work writes points elsewhere in the twin", False),
]

ORDER = ["marked_in", "pool_views", "page_table", "page_table_shadow", "page_view", "mirror_view_take", "mirror_pages_range",
         "mirror_pages_mirror", "mirror_pages_due", "pages_map"]
DUE = "void mirror_pages_due() {"
# (pages_map keeps each pool's views in it since pools close: its own before)
PAGES_MAP = ("void pages_map(Opened& o, uint64_t lo, uint64_t hi) {", "void pages_map(const Opened& o, uint64_t lo, uint64_t hi) {")


def cuts():
    draw = DRAW.read_text(encoding="utf-8")
    memory = MEMORY.read_text(encoding="utf-8")
    return {
        "marked_in": block(draw, "bool marked_in(const std::map<uint64_t, uint64_t>& set, uint64_t lo, uint64_t hi) {"),
        "pool_views": between(draw, "struct PoolView {", "// (RX_D3D12_BLOCKS"),
        "page_table": block(draw, "uint64_t* page_table() {"),
        "page_table_shadow": block(draw, "uint64_t* page_table_shadow() {"),
        "page_view": block(draw, "int64_t page_view(ID3D12Resource* buf, uint64_t offset, uint64_t bytes) {"),
        "mirror_view_take": block(draw, "int64_t mirror_view_take() {"),
        "mirror_pages_range": block(draw, "void mirror_pages_range(uint64_t lo, uint64_t hi) {"),
        "mirror_pages_mirror": block(draw, "void mirror_pages_mirror(ID3D12Resource* pool, const Mirror& m, bool made) {"),
        "pages_map": block(memory, next((m for m in PAGES_MAP if m in memory), PAGES_MAP[0])),
        # (none in the source before the fix: the twin took a mirror's views where mirror_pages_mirror made them)
        "mirror_pages_due": block(draw, DUE) if DUE in draw else "static void mirror_pages_due() {}",
    }


def source(parts):
    return HEAD + "\n".join(parts[k] for k in ORDER) + "\n" + MODEL


def run(cxx, src, folder, name):
    """(built, exit code, output)"""
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    cpp, exe = folder / (name + ".cpp"), folder / (name + ".exe")
    cpp.write_text(src, encoding="utf-8")
    r = subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-I",
                        str(CENSUS.parent), str(cpp), "-o", str(exe)] + (["-static"] if os.name == "nt" else []),
                       creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.returncode:
        return False, r.returncode, r.stdout + r.stderr
    r = subprocess.run([str(exe)], creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300)
    return True, r.returncode, r.stdout + r.stderr


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    a = p.parse_args()
    parts = cuts()
    problems = []
    with tempfile.TemporaryDirectory(prefix="d3d12-page-views-") as tmp:
        folder = Path(tmp)
        built, code, out = run(a.cxx, source(parts), folder, "real")
        print(out, end="")
        if not built:
            raise SystemExit("FAIL: the model does not build")
        if code:
            problems.append("the source as it is: an entry the GPU may read points at a view not made, or the model's "
                            "other checks fail (above)")
        source_fails = code != 0
        for name, cut, old, new, says, fix in BROKEN:
            if parts[cut].count(old) != 1:
                if fix and source_fails and not parts[cut].count(old):
                    print("note: broken variant %r: the fix is not in %s, so the source as it is is this variant" % (name, cut))
                else:
                    problems.append("broken variant %r: its text is not once in %s" % (name, cut))
                continue
            built, code, out = run(a.cxx, source(dict(parts, **{cut: parts[cut].replace(old, new)})), folder, "broken")
            if not built:
                problems.append("broken variant %r does not build:\n%s" % (name, out))
            elif code == 0:
                problems.append("broken variant %r passes" % name)
            elif says not in out:
                problems.append("broken variant %r fails, but not with %r:\n%s" % (name, says, out))
    for f in problems:
        print("FAIL: " + f)
    if problems:
        raise SystemExit(1)
    print("ok: every page table and twin entry points at a view made, of its pool or its mirror now; %d broken variants "
          "fail, each for its reason" % len(BROKEN))


if __name__ == "__main__":
    main()
