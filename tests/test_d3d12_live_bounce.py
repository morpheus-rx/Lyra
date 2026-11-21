"""The Direct3D 12 back end's bounce copies stay live: what the shaders read and write through them is what they would read and
write in the pools, and the pools hold it again once the command list ends.

A dispatch whose atomics write a storage buffer of a pool opened in place runs it on a copy in VRAM (the bounce ring). The copy
went back to the pool after each dispatch: at the save the same ranges were bounced up to 9 times in a row, 39 MB each way a
frame and 12.4 ms of the GPU's 45. Now gpu/d3d12/d3d_draw.cpp keeps the copy live (LiveSet): the next dispatches that bounce the
range, and the storage buffers and indirect arguments inside it, use the copy, and it goes back to its pool (live_prepare,
draws_list_closing) once something could reach the pool there instead: a storage buffer or indirect arguments over part of it, a
stage with global memory that binds no storage buffer holding all of it (its pointers find a bound buffer first, and the pool
through the page table else), and the end of the command list (the CPU learns what the GPU did from the lists' fences).

LiveRange and LiveSet are cut out of their source and run here on programs made up at random, with the rules d3d_draw.cpp
follows around them modelled beside: every byte a view, a pointer or indirect arguments read is the byte that a replay with
no bounce at all would read, every live copy and every pool byte outside them holds what that replay would, and the pools
hold all of it at the list's end. The wiring is read from the sources.

    python -I -B tests/test_d3d12_live_bounce.py [--cxx clang++]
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
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <random>
#include <utility>
#include <vector>

#include "live.inc"

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

// Guest memory as one pool (its buffer's offsets are guest addresses), the bounce ring, and `truth`: guest memory as a replay
// with no bounce has it. The rules around LiveSet are d3d_draw.cpp's: live_prepare, storage_view, live_source, live_back
constexpr uint64_t kMem = 8192, kRing = 1u << 20;
struct World {
    std::vector<uint8_t> pool, ring, truth;
    LiveSet live;
    uint64_t ring_head = 0;
    explicit World(std::mt19937_64& rng) : pool(kMem), ring(kRing), truth(kMem) {
        for (uint64_t i = 0; i < kMem; i++) pool[i] = truth[i] = (uint8_t)rng();
    }
    void back(std::vector<LiveRange>& out) {   // (live_back)
        for (const LiveRange& r : out)
            std::copy(ring.begin() + (long)r.at, ring.begin() + (long)(r.at + (r.hi - r.lo)), pool.begin() + (long)r.pool_off);
        out.clear();
    }
    void back_all() {   // (live_back_all: a watch, RX_D3D12_LIVE_BOUNCE=0, the list's end, after which the ring is free)
        std::vector<LiveRange> out;
        out.swap(live.v);
        back(out);
        ring_head = 0;
    }
    uint8_t* at(uint64_t lo, uint64_t hi) {   // (storage_view, a view no bounce: in a live copy that holds it, else the pool)
        if (const LiveRange* r = live.holding(lo, hi)) return ring.data() + r->at + (lo - r->lo);
        std::vector<LiveRange> out;   // (over part of one: live_prepare sent it back)
        live.take_over(lo, hi, &out);
        check(out.empty(), "a view over part of a live copy after live_prepare", (long long)lo, (long long)hi);
        back(out);
        return pool.data() + lo;
    }
    uint8_t* bounce(uint64_t lo, uint64_t hi) {   // (storage_view, a bounced view)
        if (const LiveRange* r = live.holding(lo, hi)) return ring.data() + r->at + (lo - r->lo);
        at(lo, hi);   // (no live copy over part of it: live_prepare)
        const uint64_t s = ring_head;
        ring_head += (hi - lo + 255) & ~255ull;
        check(ring_head <= kRing, "the harness's ring is full", (long long)ring_head);
        if (ring_head > kRing) return pool.data() + lo;
        check(live.add({lo, hi, nullptr, lo, s}), "add refused a range no live copy is over", (long long)lo, (long long)hi);
        std::copy(pool.begin() + (long)lo, pool.begin() + (long)hi, ring.begin() + (long)s);
        return ring.data() + s;
    }
    void consistent(const char* when) {   // (each byte: a live copy's, else the pool's, is truth's)
        for (uint64_t a = 0; a < kMem; a++) {
            const LiveRange* r = live.holding(a, a + 1);
            const uint8_t got = r ? ring[r->at + (a - r->lo)] : pool[a];
            if (got != truth[a]) {
                check(false, when, (long long)a, r ? 1 : 0);
                return;
            }
        }
    }
};

struct View {
    uint64_t lo, hi;
    bool written, bounced;
    uint8_t* p;
};

int main() {
    // LiveSet itself
    {
        LiveSet s;
        check(s.add({64, 128, nullptr, 64, 0}), "add to an empty set");
        check(!s.add({96, 160, nullptr, 96, 256}), "add over part of a live copy is refused");
        check(!s.add({0, 65, nullptr, 0, 256}), "add over its first byte is refused");
        check(s.add({128, 192, nullptr, 128, 256}), "add right after one");
        check(s.holding(64, 128) && s.holding(64, 128)->lo == 64, "holding: all of it");
        check(s.holding(80, 96) && s.holding(80, 96)->lo == 64, "holding: inside");
        check(!s.holding(60, 70), "holding: over its start");
        check(!s.holding(120, 136), "holding: over two");
        std::vector<LiveRange> out;
        s.take_part(80, 96, &out);
        check(out.empty() && s.v.size() == 2, "take_part: one holds it all, none taken");
        s.take_part(120, 136, &out);
        check(out.size() == 2 && s.v.empty(), "take_part: over two, both taken", (long long)out.size());
        out.clear();
        s.add({0, 64, nullptr, 0, 0}), s.add({64, 128, nullptr, 64, 256}), s.add({512, 1024, nullptr, 512, 512});
        s.take_over(128, 512, &out);
        check(out.empty(), "take_over: the ends are not over it", (long long)out.size());
        s.take_unheld({{0, 128}, {600, 700}}, &out);
        check(out.size() == 1 && out[0].lo == 512 && s.v.size() == 2, "take_unheld: a bound range inside a copy does not hold it");
    }

    // programs made up at random, run against `truth`
    std::mt19937_64 rng(20261117);
    for (int round = 0; round < 300; round++) {
        World w(rng);
        const int programs = 1 + (int)(rng() % 60);
        for (int n = 0; n < programs; n++) {
            const auto range = [&](uint64_t* lo, uint64_t* hi) {
                *lo = (rng() % (kMem / 16)) * 16;
                *hi = std::min<uint64_t>(kMem, *lo + 16 + (rng() % 96) * 4);
            };
            // its views: storage buffers; a written one may bounce (alone, as bounce_alone has it); its indirect arguments
            std::vector<View> views(1 + rng() % 4);
            for (View& v : views) range(&v.lo, &v.hi), v.written = rng() % 2, v.bounced = false;
            const bool atomics = rng() % 3 != 0, global = rng() % 2, indirect = rng() % 4 == 0;
            uint64_t args = 0;
            if (indirect) args = (rng() % ((kMem - 12) / 4)) * 4;
            // live_prepare
            std::vector<LiveRange> out;
            if (indirect) w.live.take_part(args, args + 12, &out);
            std::vector<std::pair<uint64_t, uint64_t>> held;
            for (const View& v : views) w.live.take_part(v.lo, v.hi, &out), held.push_back({v.lo, v.hi});
            if (global) w.live.take_unheld(held, &out);
            w.back(out);
            w.consistent("after live_prepare");
            // the views (storage_view)
            for (size_t i = 0; i < views.size(); i++) {
                View& v = views[i];
                bool alone = true;
                for (size_t j = 0; j < views.size(); j++)
                    if (j != i && views[j].lo < v.hi && v.lo < views[j].hi) alone = false;
                v.bounced = atomics && v.written && alone;
                v.p = v.bounced ? w.bounce(v.lo, v.hi) : w.at(v.lo, v.hi);
            }
            w.consistent("after the views");
            // the arguments (live_source), then what the shaders do: through a view, or a pointer (global memory: the first
            // view whose range holds it, else the pool through the page table)
            if (indirect) {
                const LiveRange* r = w.live.holding(args, args + 12);
                const uint8_t* src = r ? w.ring.data() + r->at + (args - r->lo) : w.pool.data() + args;
                for (int b = 0; b < 12; b++) check(src[b] == w.truth[args + b], "indirect arguments", (long long)args, b);
            }
            for (int op = 0; op < 24; op++) {
                const bool by_pointer = global && rng() % 3 == 0;
                uint64_t a;
                uint8_t* p;
                bool may_write;
                if (by_pointer) {
                    a = rng() % kMem;
                    p = w.pool.data() + a;
                    may_write = true;
                    for (const View& v : views)
                        if (v.lo <= a && a < v.hi) {
                            p = v.p + (a - v.lo);
                            may_write = v.written;
                            break;
                        }
                } else {
                    const View& v = views[rng() % views.size()];
                    a = v.lo + rng() % (v.hi - v.lo);
                    p = v.p + (a - v.lo);
                    may_write = v.written;
                }
                if (may_write && rng() % 2) {
                    const uint8_t x = (uint8_t)rng();
                    *p = x, w.truth[a] = x;
                } else {
                    check(*p == w.truth[a], by_pointer ? "a pointer reads another byte" : "a view reads another byte", (long long)a,
                          n);
                }
            }
            w.consistent("after the program");
            if (rng() % 8 == 0) w.back_all();   // (the list's end)
        }
        w.back_all();
        check(w.pool == w.truth, "the pools at the list's end");
    }
    if (fails) return 1;
    std::printf("ok: live copies\n");
    return 0;
}
"""


def wiring(fails):
    src = DRAW.read_text(encoding="utf-8")
    view = block(src, "bool storage_view(const State& s, const Stage& st, const Shader::StorageBufferDescriptor& d, uint32_t k,")
    prep = block(src, "void live_prepare(const State& s, const Program& p, uint64_t args, uint64_t args_n, bool all) {")
    disp = block(src, "static bool dispatch_one(const State& s, uint64_t indirect = 0) {")
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    closing = block(src, "void draws_list_closing(ID3D12GraphicsCommandList* l) {")
    if "live.holding(base, end)" not in view or \
            "live.add({base, end, in, offset, slot, h ? to : nullptr, true, bounce_draw != nullptr})" not in view:
        fails.append("storage_view: a view inside a live copy takes the copy, and a bounce makes one")
    if "if (inplace_range(s, st, d, k, &lo, &hi)) views.push_back({lo, hi, global.size()});" not in prep or \
            "global.push_back(st.info.uses_global_memory && live_mode() != 2);" not in prep or \
            "for (const auto& v : views) live.take_part(v[0], v[1], &out);" not in prep or \
            not re.search(r"if \(v\[2\] == g\) held\.push_back\(\{v\[0\], v\[1\]\}\);\s*live\.take_unheld\(held, &out\);", prep):
        fails.append("live_prepare: copies over part of a view go back, and those a stage with global memory does not hold")
    if "live.take_part(args, args + args_n, &out)" not in prep:
        fails.append("live_prepare: copies over part of the indirect arguments go back")
    if "live_prepare(s, *p, indirect, indirect ? 12 : 0, watch_writes_here)" not in disp:
        fails.append("dispatch_one: live_prepare before its views")
    if "live_source(indirect, 12, &args, &arg_off)" not in disp:
        fails.append("dispatch_one: its indirect arguments from the live copy that holds them")
    if "if (live_mode() == 0) live_back_all(l);" not in disp:
        fails.append("dispatch_one: RX_D3D12_LIVE_BOUNCE=0 sends the copies back after it")
    if "live_prepare(s, *p, 0, 0, false)" not in draw:
        fails.append("draw_one: live_prepare before its views")
    if "live_prepare(s, *p, indirect ? m.indirect : 0, indirect ? 8 : 0, false)" not in src or \
            "live_source(m.indirect, 8, &args, &arg_off)" not in src:
        fails.append("mesh draws: live_prepare before their views, their counts from a live copy")
    if "live_back_all(l)" not in closing:
        fails.append("draws_list_closing: every live copy back at the list's end")
    dev = DEVICE.read_text(encoding="utf-8")
    flush = block(dev, "uint64_t cmd_flush() {")
    if not re.search(r"draws_list_closing\(s->list\.get\(\)\);[^\n]*\n\s*diag_list_closing", flush) or \
            flush.index("draws_list_closing") > flush.index("->Close()"):
        fails.append("cmd_flush: draws_list_closing before the list closes")
    return src


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = wiring(fails)
    piece = block(src, "struct LiveRange {") + ";\n" + block(src, "struct LiveSet {") + ";\n"
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-live-bounce-") as temporary:
        folder = Path(temporary)
        (folder / "live.inc").write_text(piece, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_live_bounce_test.exe"
        steps = [[args.cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder), str(folder / "test.cpp"),
                  "-o", str(exe)] + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)]]
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the bounce's live copies read and write what the pools would")


if __name__ == "__main__":
    main()
