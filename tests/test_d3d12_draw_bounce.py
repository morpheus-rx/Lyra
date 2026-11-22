"""The Direct3D 12 back end's bounce for draws: a draw whose atomics write a storage buffer of a pool opened in place runs it
on a home in VRAM, as a dispatch's, and the copy made for it survives the command list its take sends.

A copy recorded on the open list makes the next draw begin a list of its own (copy_split: on the B580 a draw after a copy in
the same list faulted). Every live copy went back to its pool as a list closed (draws_list_closing), so a copy made by a
draw's take went back as the split sent its list, the take made again on the next list copied it in again, sent that list
too, and after four tries the draw was left out. gpu/d3d12/d3d_draw.cpp now marks the copies made live for a draw fresh
(its bounce, a home's take): live_back_all keeps them live, the take made again finds them, and live_settle makes them
like the others once the draw is drawn or left out (left out, it goes back unwritten).

LiveRange, LiveSet, live_back_all, live_settle, draws_list_closing, list_copied, copy_split_due, copy_split and take_all
are cut out of the source and run here over a model of storage_view (a view inside a live copy takes it, else a home is
made and copied in) and a GPU that is guest memory as one pool. It checks:
  - a draw bounced on a list with a copy from before: one copy in, one list sent, the draw taken on the next with the copy
    still live; a dispatch's live copy goes back as that list is sent; the draw's goes back at the list's end, written;
  - a ring full while the take is made (the list sent from inside it): the fresh copy kept across that too;
  - a draw left out after its take: its copy goes back unwritten;
  - random runs of dispatches, draws (drawn or left out, with lists sent inside their takes) and lists' ends: every byte a
    view reads is what a replay with no bounce reads, and the pools hold all of it at each list's end.
Then broken variants must fail: live_back_all sending fresh copies back (as before: the draw left out), live_settle leaving
them fresh (they never go back), and live_settle leaving a left-out draw's copy written. The wiring (storage_view's
bounce for draws, home_take, draw_one's guard, bounce_alone over every stage) is read from the source.

    python -I -B tests/test_d3d12_draw_bounce.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"

# (what the cut functions use, defined before them)
STANDINS = r"""
struct ID3D12GraphicsCommandList {};
#define logf test_logf   // (not the C library's)
static bool env_on(const char* name) {
    const char* v = std::getenv(name);
    return v && *v && std::strcmp(v, "0") != 0;
}
static void logf(const char*, ...) {}
static uint64_t flushes = 0, copied_at = ~0ull;
static bool mesh_batch_pending = false;   // (d3d_draw.cpp's mesh batches: none here; tests/test_d3d12_mesh_batch.py has them)
static void gp_reset() {}   // (RX_D3D12_GP_TABLE=3's per-draw rule, each take's own: tests/test_d3d12_gp_table_rule.py)
static int64_t st_splits = 0, st_splits_bare = 0;
// (a list sent on the way and RX_D3D12_KEEP_LIVE: off here, every list's end sends the copies back as before;
// tests/test_d3d12_keep_live.py has them)
static bool on_the_way = false;
static int64_t st_lists_on_the_way = 0, st_kept_live = 0;
struct OnTheWay { OnTheWay() {} };
struct ListSwitches { bool keep_live = false; };
static const ListSwitches& list_switches() { static const ListSwitches w; return w; }
static struct {
    uint64_t resets = 0;
} samplers;
static uint64_t cmd_flush();
"""

# (after LiveRange and LiveSet: the open list's live copies, and live_back over the model's memory)
GLOBALS = r"""
LiveSet live;
int fresh_n;

// The model's memory: guest memory as one pool (its offsets are guest addresses), the homes (a range's home at its own
// address) and the bounce ring; `truth`, guest memory as a replay with no bounce has it; `sent`, each copy live_back took
// (its first byte, whether it was written)
constexpr uint64_t kMem = 4096;
static std::vector<uint8_t> pool(kMem), homes(kMem), ring(kMem), truth(kMem);
static std::vector<std::pair<uint64_t, bool>> sent;
static uint8_t* copy_at(const LiveRange& r) { return (r.buf ? homes.data() : ring.data()) + r.at; }
void live_back(ID3D12GraphicsCommandList*, std::vector<LiveRange>& out) {
    for (const LiveRange& r : out) {
        sent.push_back({r.lo, r.dirty});
        if (r.dirty) std::copy(copy_at(r), copy_at(r) + (r.hi - r.lo), pool.begin() + (long)r.pool_off);
    }
    out.clear();
}
"""

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <utility>
#include <vector>

#include "cut.inc"

static ID3D12GraphicsCommandList the_list;
static uint64_t cmd_flush() {   // (d3d_device.cpp's: the list's end, then the next list)
    draws_list_closing(&the_list);
    return ++flushes;
}

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

static bool was_sent(uint64_t lo, bool* dirty = nullptr) {
    for (const auto& s : sent)
        if (s.first == lo) {
            if (dirty) *dirty = s.second;
            return true;
        }
    return false;
}

// (live_prepare, before a take: the live copies over part of [lo, hi) go back)
static void prepare(uint64_t lo, uint64_t hi) {
    std::vector<LiveRange> out;
    live.take_part(lo, hi, &out);
    live_back(&the_list, out);
}

// storage_view for a written view [lo, hi) a bounce may take: inside a live copy, the copy (written); else one made, copied
// in (list_copied) and live, in a home for a draw (fresh) and in the bounce ring for a dispatch. view: where it reads
struct View {
    uint64_t lo, hi;
    uint8_t* view = nullptr;
    int copies = 0;
};
static uint64_t ring_head = 0;
static bool take_view(View& v, bool draw) {
    if (LiveRange* r = live.holding(v.lo, v.hi)) {
        r->dirty = true;
        v.view = copy_at(*r) + (v.lo - r->lo);
        return true;
    }
    uint64_t at = v.lo;
    if (!draw) {
        at = ring_head, ring_head += (v.hi - v.lo + 15) & ~15ull;
        if (ring_head > kMem) return false;
    }
    LiveRange r{v.lo, v.hi, nullptr, v.lo, at, draw ? (void*)homes.data() : nullptr, true, draw};
    if (!live.add(r)) return false;
    fresh_n += draw;
    std::copy(pool.begin() + (long)v.lo, pool.begin() + (long)v.hi, copy_at(r));
    list_copied();
    v.copies++;
    v.view = copy_at(r);
    return true;
}

// The shader's stores through a taken view: in the copy it reads, and in `truth`
static void store(View& v, std::mt19937_64& rng, int n) {
    for (int i = 0; i < n; i++) {
        const uint64_t a = v.lo + rng() % (v.hi - v.lo);
        const uint8_t x = (uint8_t)rng();
        v.view[a - v.lo] = x, truth[a] = x;
    }
}

static void consistent(const char* when) {   // (each byte: a live copy's, else the pool's, is truth's)
    for (uint64_t a = 0; a < kMem; a++) {
        const LiveRange* r = live.holding(a, a + 1);
        const uint8_t got = r ? copy_at(*r)[a - r->lo] : pool[a];
        if (got != truth[a]) return check(false, when, (long long)a, r ? 1 : 0);
    }
}

static void list_end() {
    cmd_flush();
    ring_head = 0;   // (the bounce ring's slots go with the list)
}

static void reset(std::mt19937_64& rng) {
    live.v.clear(), sent.clear(), fresh_n = 0, ring_head = 0, copied_at = ~0ull;
    for (uint64_t a = 0; a < kMem; a++) pool[a] = truth[a] = (uint8_t)rng(), homes[a] = ring[a] = 0;
}

int main() {
    std::mt19937_64 rng(20261121);

    // a draw bounced on a list where a dispatch's home is live (taken with no page to copy in: no copy on the list), its
    // copy in sending that list
    {
        reset(rng);
        std::copy(pool.begin(), pool.begin() + 64, homes.begin());
        check(live.add({0, 64, nullptr, 0, 0, homes.data(), false}), "the dispatch's home taken");
        View d{0, 64};
        check(take_all([&] { return take_view(d, false); }) && d.copies == 0, "the dispatch's view in its home", d.copies);
        store(d, rng, 8);
        View w{512, 640};
        const uint64_t f0 = flushes;
        const bool taken = take_all([&] { return take_view(w, true); }, 1);
        check(taken, "a draw whose take copies its storage buffer in is taken", w.copies);
        check(w.copies == 1, "the draw's buffer copied in once", w.copies);
        check(flushes == f0 + 1, "one list sent for the copy", (long long)(flushes - f0));
        bool written = false;
        check(was_sent(0, &written) && written, "the dispatch's home went back, written, as that list was sent");
        check(!was_sent(512), "the draw's fresh copy stayed live as that list was sent");
        check(live.holding(512, 640) && live.holding(512, 640)->fresh, "the draw's copy live and fresh in its take");
        if (taken && w.view) store(w, rng, 16);
        live_settle(taken);
        check(live.holding(512, 640) && !live.holding(512, 640)->fresh && fresh_n == 0, "settled: fresh no more");
        consistent("after the draw");
        list_end();
        bool dirty = false;
        check(was_sent(512, &dirty) && dirty, "the draw's copy went back written at the list's end");
        check(live.v.empty(), "no live copy past the list's end", (long long)live.v.size());
        check(pool == truth, "the pools at the list's end");
    }

    // a ring full while the draw's take is made: the list sent from inside it, the take made again
    {
        reset(rng);
        View w{1024, 1088};
        int tries = 0;
        const bool taken = take_all([&] {
            const bool ok = take_view(w, true);
            if (tries++ == 1) cmd_flush();   // (its second try: a ring full sends the list)
            return ok;
        }, 1);
        check(taken && w.copies == 1, "a ring full in the take: the copy kept, the draw taken", tries, w.copies);
        if (taken) store(w, rng, 4);
        live_settle(taken);
        list_end();
        check(pool == truth, "the pools after a take with a ring full");
    }

    // a draw left out after its take: its copy goes back unwritten
    {
        reset(rng);
        View w{2048, 2112};
        check(take_all([&] { return take_view(w, true); }, 1), "the left-out draw's take");
        live_settle(false);
        pool[2050] = truth[2050] = 0x5a;   // (the CPU writes it meanwhile)
        list_end();
        bool dirty = true;
        check(was_sent(2048, &dirty) && !dirty, "a left-out draw's copy goes back unwritten");
        check(pool == truth, "the pools after a left-out draw");
    }

    // random runs
    for (int round = 0; round < 400; round++) {
        reset(rng);
        const int ops = 1 + (int)(rng() % 40);
        for (int n = 0; n < ops; n++) {
            const int what = (int)(rng() % 8);
            if (what == 0) {
                list_end();
                consistent("after a list's end");
                check(live.v.empty() && fresh_n == 0, "a list's end: no live copy", (long long)live.v.size());
                continue;
            }
            View v{(rng() % (kMem / 16)) * 16, 0};
            v.hi = std::min<uint64_t>(kMem, v.lo + 16 + (rng() % 24) * 16);
            prepare(v.lo, v.hi);
            const bool draw = what >= 4, ring_full = draw && rng() % 4 == 0;
            int tries = 0;
            const bool taken = take_all([&] {
                const bool ok = take_view(v, draw);
                if (ring_full && tries++ == 0) cmd_flush();
                return ok;
            }, draw ? 1 : 0);
            const bool drawn = taken && (!draw || rng() % 5 != 0);
            if (drawn) store(v, rng, 1 + (int)(rng() % 8));
            if (draw) live_settle(drawn);
            if (draw) check(taken, "a draw's take with its copy in", v.copies, n);
            if (draw && taken) check(v.copies <= 1, "a draw's buffer copied in once", v.copies, n);
            consistent(draw ? "after a draw" : "after a dispatch");
        }
        list_end();
        check(pool == truth, "the pools at the run's end");
    }
    if (fails) return 1;
    std::printf("ok: a draw's bounce\n");
    return 0;
}
"""

# (each must make the harness fail: the line the change rests on undone, or another wrong)
BROKEN = [
    ("live_back_all sends the fresh copies back (as before the change)",
     "else live.take_if([](const LiveRange& r) { return !r.fresh; }, &out);", "else out.swap(live.v);"),
    ("live_settle leaves the copies fresh",
     "if (r.fresh) r.fresh = false, r.dirty = r.dirty && drawn;", "if (r.fresh) r.dirty = r.dirty && drawn;"),
    ("live_settle leaves a left-out draw's copy written",
     "if (r.fresh) r.fresh = false, r.dirty = r.dirty && drawn;", "if (r.fresh) r.fresh = false, r.dirty = r.dirty || drawn;"),
]


def wiring(src, fails):
    view = block(src, "bool storage_view(const State& s, const Stage& st, const Shader::StorageBufferDescriptor& d, uint32_t k,")
    take = block(src, "LiveRange* home_take(ID3D12GraphicsCommandList* l, Home& h) {")
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    disp = block(src, "static bool dispatch_one(const State& s, uint64_t indirect = 0) {")
    alone = block(src, "bool bounce_alone(const State& s, const Stage& st, const Shader::StorageBufferDescriptor& self, uint32_t self_k,")
    closing = block(src, "void draws_list_closing(ID3D12GraphicsCommandList* l) {")
    if "(bounce_here || bounce_draw) && st.storage_atomics && d.is_written" not in view:
        fails.append("storage_view: a draw's atomics bounce (bounce_draw)")
    if "l && !bounce_draw ? bounce.alloc(words * 4, 256) : kNone" not in view:
        fails.append("storage_view: a draw's copy in a home only, never the bounce ring's slot that goes with the list")
    if "live.add({base, end, in, offset, slot, h ? to : nullptr, true, bounce_draw != nullptr})" not in view or \
            "fresh_n += bounce_draw != nullptr;" not in view:
        fails.append("storage_view: a draw's bounce made fresh, and counted")
    if "live.add({h.lo, h.hi, h.pool, h.pool_off, h.at, home_buf.get(), false, bounce_draw != nullptr})" not in take or \
            "fresh_n += bounce_draw != nullptr;" not in take:
        fails.append("home_take: a home taken for a draw made fresh, and counted")
    guard = draw.find("} draw_bounce(no_draw_bounce || !homes_on() ? nullptr : p);")
    if guard < 0 or "~DrawBounce() { bounce_draw = nullptr, live_settle(recorded); }" not in draw or \
            guard > draw.find("live_prepare(s, *p, 0, 0, false);"):
        fails.append("draw_one: bounce_draw set before live_prepare, and settled at its every way out")
    recorded = draw.find("draw_bounce.recorded = true;")
    if recorded < 0 or recorded > draw.find("DrawIndexedInstanced") or recorded > draw.find("l->DrawInstanced"):
        fails.append("draw_one: recorded set before the draw is recorded")
    if 'env_on("RX_D3D12_NO_DRAW_BOUNCE")' not in draw:
        fails.append("draw_one: RX_D3D12_NO_DRAW_BOUNCE=1 bounces no draw")
    if "bounce_draw" in disp:
        fails.append("dispatch_one: a dispatch's bounce is not a draw's")
    if not re.search(r"for \(const Stage& t : bounce_draw->stages\)\s*if \(!alone_in\(t\) \|\| \(&t != &st && "
                     r"t\.info\.uses_global_memory\)\) return false;", alone):
        fails.append("bounce_alone: a draw's buffer overlaps no storage buffer of any stage, and no other stage has global memory")
    if "live_back_all(l)" not in closing:
        fails.append("draws_list_closing: the live copies back at the list's end")


def build_and_run(cxx, piece, folder, name):
    """0 when the harness passes; its output printed only when asked (verbose) by the caller"""
    (folder / "cut.inc").write_text(piece, encoding="utf-8")
    (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
    exe = folder / (name + ".exe")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_NO_COPY_SPLIT"}
    steps = [[cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-I" + str(folder),
              str(folder / "test.cpp"), "-o", str(exe)] + (["-static"] if os.name == "nt" else []),
             [str(exe)]]
    out = ""
    for i, command in enumerate(steps):
        result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=300, env=env)
        out += result.stdout + result.stderr
        if result.returncode:
            return ("build" if i == 0 else "run"), out
    return None, out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = DRAW.read_text(encoding="utf-8")
    wiring(src, fails)
    take_all = block(src, "bool take_all(F&& take, int draw = 0) {")
    piece = "\n".join([
        STANDINS,
        block(src, "struct LiveRange {") + ";",
        block(src, "struct LiveSet {") + ";",
        GLOBALS,
        block(src, "void live_back_all(ID3D12GraphicsCommandList* l) {"),
        block(src, "void live_settle(bool drawn) {"),
        block(src, "void draws_list_closing(ID3D12GraphicsCommandList* l) {"),
        block(src, "void list_copied() {"),
        block(src, "bool copy_split_due() {"),
        block(src, "void copy_split(bool global) {"),
        "template <class F>\n" + take_all,
    ]) + "\n"
    with tempfile.TemporaryDirectory(prefix="d3d12-draw-bounce-") as temporary:
        folder = Path(temporary)
        failed, out = build_and_run(args.cxx, piece, folder, "d3d12_draw_bounce_test")
        print(out, end="")
        if failed:
            fails.append("the harness fails to %s" % failed)
        for what, old, new in BROKEN:
            if piece.count(old) != 1:
                fails.append("broken variant %r: its line is not in the cut once" % what)
                continue
            failed, out = build_and_run(args.cxx, piece.replace(old, new), folder, "broken")
            if failed != "run":
                fails.append("broken variant %r: %s" % (what, "it passes" if not failed else "it does not build"))
                if failed:
                    print(out, end="")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: a draw's copies made for it stay live across the list its take sends, and go back at the list's end")


if __name__ == "__main__":
    main()
