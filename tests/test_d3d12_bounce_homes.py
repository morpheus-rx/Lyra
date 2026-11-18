"""The Direct3D 12 back end's bounce keeps its copies in VRAM (homes): what the shaders read and write through them is what they
would read and write in the pools, the pools hold all of it at each list's end, and a home's room is not handed out again before
the GPU passed the last list that used it.

A dispatch whose atomics write a storage buffer of a pool opened in place runs it on a copy in VRAM, live until it goes back to the
pool (tests/test_d3d12_live_bounce.py). At the save the game turns between 2 or 3 sets of those buffers, 55 ranges and 60 MB a
frame, each bounced in one of the 3 frames before, and of the 69 MB copied in a frame the CPU had written 0.12 MB since the range's
copy before. gpu/d3d12/d3d_draw.cpp keeps the copy after it goes back (HomeSet): the next draw or dispatch with a storage buffer
inside the range takes it again (home_take, in live_prepare), with only the pages the CPU wrote since copied in
(memory_written_runs, from d3d_memory.cpp's page stamps), before the rules that send back the live copies over part of a view or
out of a pointer's reach: taken for one view while the views are taken, a home could be over part of a view bound to its pool
before it. A storage buffer written in place over part of a home gives it up; the homes no frame took for 120 frames, and those
used least lately when there is no room, give up their VRAM (HomeHeap) once the GPU passed them.

LiveRange, LiveSet, HomeHeap, Home, HomeSet and memory_written_runs are cut out of their sources and run here, on programs made up
at random (dispatches, and draws of two stages) between lists, CPU writes and frames, with the rules d3d_draw.cpp follows around
them modelled beside: every byte a view, a stage's pointer or indirect arguments read is the byte a replay with no copies would
read, and the pools hold all of it at each list's end. The wiring is read from the sources.

    python -I -B tests/test_d3d12_bounce_homes.py [--cxx clang++]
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
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"
PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdio>
#include <map>
#include <memory>
#include <random>
#include <utility>
#include <vector>

// d3d_memory.cpp's page stamps, as memory_written_runs reads them
constexpr uint64_t kPageShift = 12, kChunkPages = 1u << 16, kRegionPages = 512, kPages = 1ull << 27;
std::vector<std::unique_ptr<uint32_t[]>> gen_chunks;
std::vector<uint32_t> region_gen;
uint32_t gen_now = 1;
void stamp_page(uint64_t p, uint32_t g) {
    if (gen_chunks.empty()) gen_chunks.resize(kPages / kChunkPages), region_gen.assign(kPages / kRegionPages, 0);
    auto& c = gen_chunks[p / kChunkPages];
    if (!c) {
        c.reset(new uint32_t[kChunkPages]);
        std::fill(c.get(), c.get() + kChunkPages, 0u);
    }
    c[p % kChunkPages] = g;
    region_gen[p / kRegionPages] = g;
}

#include "homes.inc"

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

// Guest memory at kBase as one pool (its buffer's offsets are lo - kBase), the bounce ring, the homes' VRAM and its shadows, and
// `truth`: guest memory as a replay with no copies has it, but for what the CPU writes into a live copy's range: the copy keeps
// the byte as it was (stale) until it goes back, and if a view changed the 256 bytes around it (or the whole range, sent back
// whole) the copy's byte goes back over the CPU's. The rules around the sets are d3d_draw.cpp's: live_prepare, storage_view,
// home_take, live_back, back_diffs (back_diff.comp)
constexpr uint64_t kBase = 0x10000, kMem = 64 << 10, kRing = 1u << 20, kHomes = 24 << 10, kBlock = 256;
enum { kRingBuf = 0, kHomeBuf = 1 };
static int home_tag;   // (the homes' buffer, as LiveRange::buf has it)
struct World {
    std::vector<uint8_t> pool, ring, vram, shadow, truth;
    std::vector<uint64_t> vram_busy;   // (each byte of the homes' VRAM: the last list that used it)
    LiveSet live;
    HomeSet homes;
    uint64_t ring_head = 0, list = 1, done = 0, frame = 0;
    std::vector<uint8_t> cpu_dirty;    // (pages the CPU wrote since the last collection)
    std::vector<uint8_t> stale;        // (each byte: the CPU wrote it while a live copy held it)
    std::map<uint64_t, std::vector<uint8_t>> went_live;   // (each live copy, by lo: its bytes as it went live)
    bool compare;                      // (a written home goes back compared with its shadow; false: whole, no shadows)
    std::mt19937_64* rng;
    World(std::mt19937_64& r, bool cmp) : pool(kMem), ring(kRing), vram(kHomes), shadow(kHomes), truth(kMem), vram_busy(kHomes, 0),
                                          cpu_dirty(kMem >> 12, 0), stale(kMem, 0), compare(cmp), rng(&r) {
        for (uint64_t i = 0; i < kMem; i++) pool[i] = truth[i] = (uint8_t)r();
        for (uint64_t i = 0; i < kHomes; i++) vram[i] = shadow[i] = (uint8_t)r();   // (what the VRAM held before)
        homes.heap.reset(kHomes);
    }
    uint8_t* copy_of(const LiveRange& r) { return (r.buf ? vram.data() : ring.data()) + r.at; }
    bool fresh(uint64_t a, uint8_t got) { return got == truth[a - kBase] || stale[a - kBase]; }   // (a stale byte: either)
    void shadow_copy(uint64_t at, uint64_t n) {   // (d3d_draw.cpp shadow_copy)
        if (compare) std::copy(vram.begin() + (long)at, vram.begin() + (long)(at + n), shadow.begin() + (long)at);
    }
    void back(std::vector<LiveRange>& out) {   // (live_back)
        for (const LiveRange& r : out) {
            const uint64_t n = r.hi - r.lo;
            uint8_t* c = copy_of(r);
            const bool compared = r.dirty && compare && r.buf && (*rng)() % 8 != 0;   // (1 in 8: its set of views busy, whole)
            const std::vector<uint8_t>& was = went_live[r.lo];
            check(was.size() == n, "a live copy's bytes as it went live", (long long)r.lo, (long long)was.size());
            if (r.dirty && was.size() == n)   // (the rule: a byte the CPU wrote under the copy is lost where the copy goes back
                                              // over it: all of it when it goes back whole, else the blocks of 256 bytes from
                                              // the range's start the views changed)
                for (uint64_t b = 0; b < n; b += kBlock) {
                    const uint64_t e = std::min(n, b + kBlock);
                    if (!compared || !std::equal(c + b, c + e, was.begin() + (long)b))
                        for (uint64_t a = r.lo + b; a < r.lo + e; a++)
                            if (stale[a - kBase]) truth[a - kBase] = c[a - r.lo];
                }
            if (compared) {   // (back_diffs, back_diff.comp)
                for (uint64_t b = 0; b < n; b += kBlock) {
                    const uint64_t e = std::min(n, b + kBlock);
                    if (std::equal(c + b, c + e, shadow.begin() + (long)(r.at + b))) continue;
                    std::copy(c + b, c + e, pool.begin() + (long)(r.lo - kBase + b));
                    std::copy(c + b, c + e, shadow.begin() + (long)(r.at + b));
                }
            } else if (r.dirty) {
                std::copy(c, c + n, pool.begin() + (long)(r.lo - kBase));
                if (r.buf) shadow_copy(r.at, n);
            }
            std::fill(stale.begin() + (long)(r.lo - kBase), stale.begin() + (long)(r.hi - kBase), 0);   // (the pool's again)
            went_live.erase(r.lo);
            for (uint64_t a = r.lo; a < r.hi; a++)
                if (pool[a - kBase] != truth[a - kBase]) {
                    check(false, "a live copy's range after it went back is truth's", (long long)a, compared);
                    break;
                }
            if (!r.buf) continue;
            Home* h = homes.holding(r.lo, r.hi);
            check(h && h->lo == r.lo && h->live, "a live copy in the homes' VRAM has its home", (long long)r.lo);
            if (!h || h->lo != r.lo) continue;
            h->live = false;
            h->busy = list;
            if (r.dirty && !compared) h->gen = gen_now;
        }
        out.clear();
    }
    void cpu_write_now(std::mt19937_64& r) {   // (the CPU writes guest memory while the list is open, collected at once)
        const uint64_t a = r() % kMem, end = std::min(kMem, a + 1 + r() % 64);
        for (uint64_t j = a; j < end; j++) {
            pool[j] = truth[j] = (uint8_t)r();
            if (live.holding(kBase + j, kBase + j + 1)) stale[j] = 1;
        }
        const uint32_t g = ++gen_now;
        for (uint64_t p = a >> 12; p <= (end - 1) >> 12; p++) stamp_page((kBase >> 12) + p, g);
    }
    void back_all() {
        std::vector<LiveRange> out;
        out.swap(live.v);
        back(out);
    }
    LiveRange* take(Home& h) {   // (home_take)
        for (const LiveRange& r : live.v)
            if (r.lo < h.hi && h.lo < r.hi) return nullptr;
        std::vector<std::pair<uint64_t, uint64_t>> runs;
        memory_written_runs(h.lo, h.hi - h.lo, h.gen, &runs);
        uint64_t last = h.lo;
        for (const auto& [a, b] : runs) {
            check(last <= a && a < b && h.lo <= a && b <= h.hi, "the written runs: in order, inside", (long long)a, (long long)b);
            last = b;
            std::copy(pool.begin() + (long)(a - kBase), pool.begin() + (long)(b - kBase), vram.begin() + (long)(h.at + (a - h.lo)));
        }
        for (const auto& [a, b] : runs) shadow_copy(h.at + (a - h.lo), b - a);
        if (!live.add({h.lo, h.hi, nullptr, h.lo - kBase, h.at, &home_tag, false})) return nullptr;
        went_live[h.lo].assign(vram.begin() + (long)h.at, vram.begin() + (long)(h.at + (h.hi - h.lo)));
        h.gen = gen_now, h.live = true, h.used = frame;
        use(live.v.back());
        return &live.v.back();
    }
    void use(const LiveRange& r) {   // (the list uses a live copy in the homes' VRAM: its room is busy until the list has run)
        if (r.buf) std::fill(vram_busy.begin() + (long)r.at, vram_busy.begin() + (long)(r.at + (r.hi - r.lo)), list);
    }
    uint8_t* view(uint64_t lo, uint64_t hi, bool written, bool bounced) {   // (storage_view: it takes no home)
        if (LiveRange* r = live.holding(lo, hi)) {
            if (written) r->dirty = true;
            use(*r);
            return copy_of(*r) + (lo - r->lo);
        }
        std::vector<LiveRange> out;
        live.take_over(lo, hi, &out);
        check(out.empty(), "a view over part of a live copy after live_prepare", (long long)lo, (long long)hi);
        back(out);
        if (written)
            for (uint64_t at : homes.over(lo, hi)) homes.drop(at);
        if (!bounced) return pool.data() + (lo - kBase);
        Home* h = homes.make(lo, hi, nullptr, lo - kBase, frame, done);
        uint64_t slot;
        if (h) {
            slot = h->at;
            for (uint64_t i = h->at; i < h->at + (hi - lo); i++)
                if (vram_busy[i] > done) {
                    check(false, "a home's room handed out before the GPU passed its last list", (long long)i, (long long)vram_busy[i]);
                    break;
                }
        } else {
            slot = ring_head;
            ring_head += (hi - lo + 255) & ~255ull;
            check(ring_head <= kRing, "the harness's ring is full", (long long)ring_head);
            if (ring_head > kRing) return pool.data() + (lo - kBase);
        }
        if (!live.add({lo, hi, nullptr, lo - kBase, slot, h ? &home_tag : nullptr})) {
            check(false, "add refused a range no live copy is over", (long long)lo, (long long)hi);
            if (h) homes.drop(h->lo);
            return pool.data() + (lo - kBase);
        }
        uint8_t* to = (h ? vram.data() : ring.data()) + slot;
        std::copy(pool.begin() + (long)(lo - kBase), pool.begin() + (long)(hi - kBase), to);
        went_live[lo].assign(to, to + (hi - lo));
        if (h) shadow_copy(slot, hi - lo), h->gen = gen_now, h->live = true, use(live.v.back());
        return to;
    }
    void consistent(const char* when) {   // (each byte: a live copy's, else the pool's, is truth's; a home out of the list holds the
                                           // pool's bytes but in the pages the CPU wrote since its generation, and its shadow
                                           // holds what it holds)
        for (uint64_t a = kBase; a < kBase + kMem; a++) {
            const LiveRange* r = live.holding(a, a + 1);
            const uint8_t got = r ? copy_of(*r)[a - r->lo] : pool[a - kBase];
            if (!fresh(a, got)) {
                check(false, when, (long long)a, r ? 1 : 0);
                return;
            }
            if (!r && stale[a - kBase]) {
                check(false, "a byte out of the live copies is stale", (long long)a);
                return;
            }
        }
        if (compare)
            for (const auto& [lo, h] : homes.m)
                if (!h.live && !std::equal(vram.begin() + (long)h.at, vram.begin() + (long)(h.at + (h.hi - h.lo)),
                                           shadow.begin() + (long)h.at)) {
                    check(false, "a home out of the list has its shadow", (long long)lo);
                    return;
                }
        for (const auto& [lo, h] : homes.m) {   // (a live home has its live copy, and no other live copy is over a home)
            bool own = false, other = false;
            for (const LiveRange& r : live.v)
                if (r.lo < h.hi && h.lo < r.hi) (r.buf && r.lo == h.lo && r.hi == h.hi ? own : other) = true;
            if (own != h.live || other) {
                check(false, "a live home has its live copy, and no other live copy is over a home", (long long)lo, other);
                return;
            }
        }
        for (const auto& [lo, h] : homes.m) {
            if (h.live) continue;
            std::vector<std::pair<uint64_t, uint64_t>> runs;
            memory_written_runs(h.lo, h.hi - h.lo, h.gen, &runs);
            for (uint64_t a = h.lo; a < h.hi; a++) {
                bool written = false;
                for (const auto& [x, y] : runs) written |= x <= a && a < y;
                if (!written && vram[h.at + (a - h.lo)] != pool[a - kBase]) {
                    check(false, "a home out of the list holds the pool's bytes", (long long)a, (long long)h.lo);
                    return;
                }
            }
        }
    }
    void list_end(std::mt19937_64& rng) {   // (draws_list_closing; the GPU runs the list; the CPU writes; the next submit collects)
        back_all();
        check(pool == truth, "the pools at the list's end");
        ring_head = 0;
        done = list - (rng() % 2);   // (the GPU passed this list, or is one behind)
        list++;
        const int writes = (int)(rng() % 6);
        for (int i = 0; i < writes; i++) {
            const uint64_t a = rng() % kMem, n = 1 + rng() % 64;
            for (uint64_t j = a; j < std::min(kMem, a + n); j++) {
                pool[j] = truth[j] = (uint8_t)rng();
                cpu_dirty[j >> 12] = 1;
            }
        }
        bool any = false;   // (memory_collect_written)
        for (uint8_t d : cpu_dirty) any |= d != 0;
        if (any) {
            const uint32_t g = ++gen_now;
            for (uint64_t p = 0; p < cpu_dirty.size(); p++)
                if (cpu_dirty[p]) stamp_page((kBase >> 12) + p, g), cpu_dirty[p] = 0;
        }
        if (rng() % 3 == 0) frame++, homes.stale(frame, 3);   // (draws_frame_end, homes kept 3 frames here)
    }
};

struct View {
    uint64_t lo, hi;
    int stage;
    bool written, bounced;
    uint8_t* p;
};

int main() {
    // memory_written_runs against the pages one by one
    {
        std::mt19937_64 rng(7);
        for (int round = 0; round < 200; round++) {
            gen_chunks.clear(), region_gen.clear();
            const uint64_t first = (rng() % 4) * (kChunkPages - 3);   // (near a chunk's end too)
            std::vector<uint32_t> g(3000, 0);
            for (int i = 0; i < 400; i++) {
                const uint64_t p = rng() % g.size();
                g[p] = 1 + (uint32_t)(rng() % 9);
                stamp_page(first + p, g[p]);
            }
            for (uint64_t p = 0; p < g.size(); p++)   // (a region's stamp is its newest page's here, as the collections make it)
                region_gen[(first + p) / kRegionPages] = std::max(region_gen[(first + p) / kRegionPages], g[p]);
            const uint32_t since = (uint32_t)(rng() % 10);
            const uint64_t lo = (first << 12) + rng() % (g.size() << 12) / 2, hi = lo + 1 + rng() % (g.size() << 11);
            std::vector<std::pair<uint64_t, uint64_t>> runs;
            memory_written_runs(lo, hi - lo, since, &runs);
            std::vector<std::pair<uint64_t, uint64_t>> want;
            for (uint64_t a = lo; a < hi;) {
                const uint64_t p = a >> 12, next = std::min(hi, (p + 1) << 12);
                const bool w = p - first < g.size() && g[p - first] > since;
                if (w) {
                    if (!want.empty() && want.back().second == a) want.back().second = next;
                    else want.push_back({a, next});
                }
                a = next;
            }
            check(runs == want, "memory_written_runs: the runs of pages written since", (long long)runs.size(), (long long)want.size());
        }
        gen_chunks.clear(), region_gen.clear();
    }

    // HomeHeap against a byte map
    {
        std::mt19937_64 rng(11);
        for (int round = 0; round < 100; round++) {
            HomeHeap h;
            h.reset(64 * 256);
            std::vector<std::pair<uint64_t, uint64_t>> held;   // (offset, bytes)
            std::vector<int> owner(64 * 256, 0);
            uint64_t value = 1;
            for (int op = 0; op < 300; op++) {
                if (rng() % 2) {
                    const uint64_t n = 1 + rng() % 3000, at = h.take(n);
                    if (at == HomeHeap::kNo) continue;
                    const uint64_t r = (n + 255) & ~255ull;
                    check(at % 256 == 0 && at + r <= h.size, "take: aligned, inside", (long long)at, (long long)n);
                    for (uint64_t i = at; i < at + r && i < owner.size(); i++) {
                        check(owner[i] == 0, "take: a byte handed out twice", (long long)i, (long long)op);
                        owner[i] = 1;
                    }
                    held.push_back({at, n});
                } else if (!held.empty()) {
                    const size_t k = rng() % held.size();
                    h.give(held[k].first, held[k].second, value++);
                    for (uint64_t i = held[k].first; i < held[k].first + ((held[k].second + 255) & ~255ull); i++) owner[i] = 2;
                    held.erase(held.begin() + (long)k);
                }
                const uint64_t done = value - std::min<uint64_t>(value, rng() % 4);
                for (const auto& p : h.pending)   // (what reclaim frees: those the GPU passed)
                    if (p[0] <= done)
                        for (uint64_t i = p[1]; i < p[1] + p[2]; i++) owner[i] = 0;
                h.reclaim(done);
                uint64_t prev_end = 0;
                bool first = true;
                for (const auto& [at, n] : h.free) {
                    check(first || at > prev_end, "free blocks: in order, not touching", (long long)at, (long long)prev_end);
                    for (uint64_t i = at; i < at + n; i++) check(owner[i] == 0, "a free byte that is held or pending", (long long)i);
                    prev_end = at + n, first = false;
                }
            }
            for (const auto& p : held) h.give(p.first, p.second, value);
            h.reclaim(value);
            check(h.free.size() == 1 && h.free.begin()->first == 0 && h.free.begin()->second == h.size && h.pending.empty(),
                  "all of it free again", (long long)h.free.size());
        }
    }

    // HomeSet itself
    {
        HomeSet s;
        s.heap.reset(4096);
        Home* a = s.make(0x1000, 0x1400, nullptr, 0, 1, 0);
        check(a && a->at == 0, "make: the first home at 0");
        check(!s.make(0x1200, 0x1600, nullptr, 0, 1, 0), "make: refused over part of a home");
        Home* b = s.make(0x2000, 0x2800, nullptr, 0, 2, 0);
        check(b && s.holding(0x2100, 0x2200) == b && !s.holding(0x13f0, 0x1410), "holding: inside one, not over two");
        check(s.over(0x13f0, 0x2010).size() == 2 && s.over(0x1400, 0x2000).empty(), "over: the ends do not touch");
        s.m[0x1000].live = true;
        s.drop(0x1000);
        check(s.m.count(0x1000) == 1, "drop: not a live home");
        s.m[0x2000].busy = 5;
        check(!s.make(0x3000, 0x3a00, nullptr, 0, 3, 4) && s.m.count(0x2000) == 1,
              "make: no room, one home live and the other not passed by the GPU (and kept: its room is not free yet)");
        check(s.make(0x3000, 0x3a00, nullptr, 0, 3, 5) && !s.m.count(0x2000), "make: the GPU passed it, it gives up its room");
        s.m[0x1000].live = false;
        s.stale(10, 3);
        check(s.m.empty(), "stale: none taken for 3 frames", (long long)s.m.size());
    }

    // programs made up at random, lists, CPU writes and frames, run against `truth`
    std::mt19937_64 rng(20261118);
    for (int round = 0; round < 450; round++) {
        gen_chunks.clear(), region_gen.clear(), gen_now = 1;
        World w(rng, round % 3 != 0);   // (2 in 3: homes compared as they go back; 1 in 3: RX_D3D12_WHOLE_BACK=1)
        const int programs = 1 + (int)(rng() % 120);
        for (int n = 0; n < programs; n++) {
            const auto range = [&](uint64_t* lo, uint64_t* hi) {   // (a few ranges again and again, as the game's buffers)
                const uint64_t k = rng() % 12;
                *lo = kBase + (k * 5376) % (kMem - 9000) / 16 * 16 + (rng() % 4 == 0 ? (rng() % 64) * 16 : 0);
                *hi = std::min<uint64_t>(kBase + kMem, *lo + 16 + ((k * 977) % 8000) / 4 * 4);
            };
            const int stages = rng() % 3 == 0 ? 2 : 1;   // (a draw's two stages, or a dispatch's one: only a dispatch bounces)
            std::vector<View> views(1 + rng() % 4);
            for (View& v : views) range(&v.lo, &v.hi), v.stage = (int)(rng() % stages), v.written = rng() % 2, v.bounced = false;
            const bool global[2] = {rng() % 2 == 0, rng() % 2 == 0};   // (each stage: global memory)
            const bool atomics = rng() % 3 != 0, indirect = rng() % 4 == 0;
            uint64_t args = 0;
            if (indirect) args = kBase + (rng() % ((kMem - 12) / 4)) * 4;
            // live_prepare: the homes holding a view go live, then the rules send back what they must
            for (const View& v : views)
                if (!w.live.holding(v.lo, v.hi))
                    if (Home* h = w.homes.holding(v.lo, v.hi); h && !h->live) w.take(*h);
            std::vector<LiveRange> out;
            if (indirect) w.live.take_part(args, args + 12, &out);
            for (const View& v : views) w.live.take_part(v.lo, v.hi, &out);
            for (int s = 0; s < stages; s++) {
                if (!global[s]) continue;
                std::vector<std::pair<uint64_t, uint64_t>> held;
                for (const View& v : views)
                    if (v.stage == s) held.push_back({v.lo, v.hi});
                w.live.take_unheld(held, &out);
            }
            w.back(out);
            w.consistent("after live_prepare");
            // the views (storage_view; bounce_alone: no other view of the stage over it)
            for (size_t i = 0; i < views.size(); i++) {
                View& v = views[i];
                bool alone = true;
                for (size_t j = 0; j < views.size(); j++)
                    if (j != i && views[j].stage == v.stage && views[j].lo < v.hi && v.lo < views[j].hi) alone = false;
                v.bounced = stages == 1 && atomics && v.written && alone;
                v.p = w.view(v.lo, v.hi, v.written, v.bounced);
            }
            w.consistent("after the views");
            if (indirect) {   // (live_source)
                const LiveRange* r = w.live.holding(args, args + 12);
                const uint8_t* src = r ? w.copy_of(*r) + (args - r->lo) : w.pool.data() + (args - kBase);
                for (int b = 0; b < 12; b++) check(w.fresh(args + b, src[b]), "indirect arguments", (long long)args, b);
            }
            for (int op = 0; op < 24; op++) {   // (the shaders: through a view, or a stage's pointer: the first view of the stage
                                                // holding it, else the pool)
                const int s = (int)(rng() % stages);
                const bool by_pointer = global[s] && rng() % 3 == 0;
                uint64_t a;
                uint8_t* p;
                bool may_write;
                if (by_pointer) {
                    a = kBase + rng() % kMem;
                    p = w.pool.data() + (a - kBase);
                    may_write = false;   // (pointers store only through bound buffers: RX_VK_FOLLOW_STORES is off)
                    for (const View& v : views)
                        if (v.stage == s && v.lo <= a && a < v.hi) {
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
                    *p = x, w.truth[a - kBase] = x, w.stale[a - kBase] = 0;
                } else {
                    check(w.fresh(a, *p), by_pointer ? "a pointer reads another byte" : "a view reads another byte", (long long)a, n);
                }
            }
            w.consistent("after the program");
            if (rng() % 3 == 0) w.cpu_write_now(rng), w.consistent("after the CPU's write");
            if (rng() % 6 == 0) w.list_end(rng);
        }
        w.list_end(rng);
    }
    if (fails) return 1;
    std::printf("ok: homes\n");
    return 0;
}
"""


def wiring(fails):
    src = DRAW.read_text(encoding="utf-8")
    view = block(src, "bool storage_view(const State& s, const Stage& st, const Shader::StorageBufferDescriptor& d, uint32_t k,")
    prepare = block(src, "void live_prepare(const State& s, const Program& p, uint64_t args, uint64_t args_n, bool all) {")
    take = block(src, "LiveRange* home_take(ID3D12GraphicsCommandList* l, Home& h) {")
    back = block(src, "void live_back(ID3D12GraphicsCommandList* l, std::vector<LiveRange>& out) {")
    frame = block(src, "void draws_frame_end() {")
    taken, rules = prepare.find("home_take(l, *h)"), prepare.find("live.take_part(")
    if "homes.holding(v[0], v[1]); h && !h->live" not in prepare or taken < 0 or rules < 0 or taken > rules:
        fails.append("live_prepare: a home holding one of the program's views goes live before the rules send copies back")
    if "home_take" in view:
        fails.append("storage_view: takes no home (its range could be over part of a view taken before it)")
    if not re.search(r"if \(d\.is_written\)[^\n]*\n\s*for \(uint64_t lo : homes\.over\(base, end\)\) homes\.drop\(lo\);", view):
        fails.append("storage_view: a view written in place over part of a home gives it up")
    if "homes.make(base, end, in, offset, home_frame, dev.fence->GetCompletedValue())" not in view or \
            "homes.drop(h->lo);" not in view:
        fails.append("storage_view: a bounce makes a home (and gives it up when it does not go live)")
    if "memory_written_runs(h.lo, h.hi - h.lo, h.gen, &runs)" not in take or \
            "if (r.lo < h.hi && h.lo < r.hi) return nullptr;" not in take:
        fails.append("home_take: none over part of a live copy; the pages the CPU wrote since copied in")
    if "h->busy = dev.signaled + 1;" not in back or "if (!r.dirty || diffed[i]) continue;" not in back:
        fails.append("live_back: only the copies a view wrote go back; the home is busy until the list ran")
    if "if (r.dirty && !diffed[i]) h->gen = memory_generation();" not in back:
        fails.append("live_back: a home sent back whole is its pool, but for what the CPU writes after; one compared keeps its "
                     "take's generation (its pool keeps what the CPU wrote in the blocks the views left)")
    compared, whole = back.find("back_diffs(l, out, diffed);"), back.find("CopyBufferRegion(pool, r.pool_off, copy_buf(r)")
    if compared < 0 or whole < 0 or compared > whole:
        fails.append("live_back: the homes a view wrote are compared (back_diffs) before the others go back whole")
    if "if (r.buf) shadow_copy(l, r.at, r.hi - r.lo);" not in back:
        fails.append("live_back: a home sent back whole is copied to its shadow")
    shadow = block(src, "void shadow_copy(ID3D12GraphicsCommandList* l, uint64_t at, uint64_t n) {")
    if "l->CopyBufferRegion(shadow_buf.get(), at, home_buf.get(), at, n);" not in shadow:
        fails.append("shadow_copy: the homes' bytes to the same place in their shadows")
    copied_in, shadowed = take.find("live_in_bytes += (int64_t)(b - a);"), \
        take.find("for (const auto& [a, b] : runs) shadow_copy(l, h.at + (a - h.lo), b - a);")
    if copied_in < 0 or shadowed < copied_in:
        fails.append("home_take: the runs copied into the home are copied to its shadow")
    made, ready = view.find("homes.make(base, end, in, offset"), view.find("back_diff_ready()")
    if "if (h) shadow_copy(l, slot, words * 4);" not in view or ready < 0 or ready > made:
        fails.append("storage_view: a new home is copied to its shadow, the shadows made before the first home")
    diffs = block(src, "void back_diffs(ID3D12GraphicsCommandList* l, const std::vector<LiveRange>& out, "
                       "std::vector<uint8_t>& diffed) {")
    if "if (!r.dirty || r.buf != home_buf.get()" not in diffs or "diffed[i] = 1" not in diffs:
        fails.append("back_diffs: the homes a view wrote are compared, and only those")
    if "if (homes_diff.used[set] > dev.signaled) {" not in diffs or "homes_diff.used[set] = dev.signaled + 1;" not in diffs:
        fails.append("back_diffs: a set of views the open list holds is not taken (the home goes back whole)")
    if diffs.count("b.Type = D3D12_RESOURCE_BARRIER_TYPE_UAV;") != 2:
        fails.append("back_diffs: a UAV barrier before the comparisons (the views' stores) and one after (the pools' blocks)")
    if "homes.stale(home_frame, 120)" not in frame:
        fails.append("draws_frame_end: the homes no frame took for 120 frames give up their VRAM")
    if "draws_frame_end();" not in PRESENT.read_text(encoding="utf-8"):
        fails.append("d3d_present.cpp: draws_frame_end at each present")
    return src


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = wiring(fails)
    mem = MEMORY.read_text(encoding="utf-8")
    piece = "".join(block(src, marker) + ";\n" for marker in
                    ["struct LiveRange {", "struct LiveSet {", "struct HomeHeap {", "struct Home {", "struct HomeSet {"])
    piece += block(mem, "void memory_written_runs(uint64_t guest, uint64_t size, uint32_t gen, "
                        "std::vector<std::pair<uint64_t, uint64_t>>* runs) {") + "\n"
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-bounce-homes-") as temporary:
        folder = Path(temporary)
        (folder / "homes.inc").write_text(piece, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_bounce_homes_test.exe"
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
    print("ok: the bounce's homes read and write what the pools would, and give their VRAM back once the GPU passed them")


if __name__ == "__main__":
    main()
