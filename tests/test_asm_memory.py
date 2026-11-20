"""The small pools' capture ranges (gpu/vk/asm/memory.S lsasm_pool_ranges) come out as the original refresh made them.

refresh_pool_ranges_locked (gpu/vk/vk_memory.cpp) keeps the pools up to RX_VK_CAPTURE_POOL_MB as page ranges, sorted and
merged: it copied the kept pools (with RX_VK_CAPTURE_EAGER, those young enough by a map of each pool's first capture),
sorted the ranges and merged them. Without RX_VK_CAPTURE_EAGER the host's list is by address: pool_ranges (the kernel on
x86-64, a C loop elsewhere) keeps, rounds and merges it in one pass, -1 when the list is not by address or an end wraps,
and the original path runs then. Cut out of the source and checked against the original (main's, copied below), each at
the SSE2 and AVX2 levels, in the Windows and System V conventions (tests/asm_kit.py):
  - pool_ranges, both branches, against the original's filter, sort and merge: lists by address with gaps, overlaps,
    touching and repeated starts, empty and too large pools, starts at and past 1 TB, unaligned starts and sizes, sizes at
    and around the cap; lists out of order (the pass either says -1 or, where the order did not matter, gives the
    original's ranges) and ends that wrap. The list and the ranges between pages that fault: a read or write past either
    end fails;
  - refresh_pool_ranges_locked itself, with and without RX_VK_CAPTURE_EAGER, over a run of mapping changes and captures:
    the same ranges after each call as the original's, and its version moved whenever they changed (and only when the
    original's would have).

--bench: the original refresh against the pass, the C loop and the kernel, over ~1,465 pools; the same list each time and
eight lists in turn after other work (the loop's branch history gone, as between two refreshes in play).

python -I -B tests/test_asm_memory.py --cxx <compiler> [--bench]
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asm_kit
from srccut import block

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

# (the original refresh_pool_ranges_locked, as main had it (#1553: built again only when the mappings changed, or every 64
# captures with RX_VK_CAPTURE_EAGER's ages, whose map is kept only then); and its filter, sort and merge alone, with no ages)
REFERENCE = r"""
namespace ref {
uint32_t pool_cap_gen = 0;
uint64_t pool_cap_built = 0, cap_ranges_ver = 1;
std::unordered_map<uint64_t, uint64_t> pool_first_seen;
std::vector<std::pair<uint64_t, uint64_t>> pool_cap_ranges;
void refresh_pool_ranges_locked() {   // (cap_ranges_mu held)
    if (!capture_pool_max()) return;
    const uint32_t g = host->maps_generation();
    const uint64_t expiry = eager_captures();
    static bool initialized = false;
    if (initialized && g == pool_cap_gen && (!expiry || captures_made - pool_cap_built < 64)) return;
    initialized = true;
    pool_cap_gen = g, pool_cap_built = captures_made;
    static std::vector<std::array<uint64_t, 2>> list(8192);
    const int n = host->gpu_pools(reinterpret_cast<uint64_t(*)[2]>(list.data()), (int)list.size());
    std::vector<std::pair<uint64_t, uint64_t>> v;
    std::unordered_map<uint64_t, uint64_t> seen;
    v.reserve((size_t)std::max(n, 0));
    if (expiry) seen.reserve((size_t)std::max(n, 0));
    for (int i = 0; i < n; i++) {
        if (!list[i][1] || list[i][1] > capture_pool_max() || list[i][0] >= (1ull << 40)) continue;
        if (expiry) {
            const auto it = pool_first_seen.find(list[i][0]);
            const uint64_t first = it != pool_first_seen.end() ? it->second : captures_made;
            seen[list[i][0]] = first;
            if (captures_made - first >= expiry) continue;
        }
        v.push_back({list[i][0] & ~4095ull, (list[i][0] + list[i][1] + 4095) & ~4095ull});
    }
    if (expiry) pool_first_seen.swap(seen);
    std::sort(v.begin(), v.end());
    std::vector<std::pair<uint64_t, uint64_t>> m;
    for (const auto& r : v) {
        if (!m.empty() && r.first <= m.back().second) m.back().second = std::max(m.back().second, r.second);
        else m.push_back(r);
    }
    if (m != pool_cap_ranges) {   // (upstream #1553: the version moves only when the ranges did)
        pool_cap_ranges.swap(m);
        cap_ranges_ver++;
    }
}
std::vector<std::pair<uint64_t, uint64_t>> ranges(const std::array<uint64_t, 2>* list, int64_t n, uint64_t max) {
    std::vector<std::pair<uint64_t, uint64_t>> v, m;
    for (int64_t i = 0; i < n; i++)
        if (list[i][1] && list[i][1] <= max && list[i][0] < (1ull << 40))
            v.push_back({list[i][0] & ~4095ull, (list[i][0] + list[i][1] + 4095) & ~4095ull});
    std::sort(v.begin(), v.end());
    for (const auto& r : v) {
        if (!m.empty() && r.first <= m.back().second) m.back().second = std::max(m.back().second, r.second);
        else m.push_back(r);
    }
    return m;
}
}  // namespace ref
"""

FIXTURE = r'''
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <unordered_map>
#include <utility>
#include <vector>
#include "gpu/vk/asm/memory.h"
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
using Ranges = std::vector<std::pair<uint64_t, uint64_t>>;
// (room for 4096 ranges ending at a page that faults: a read or write past the end fails)
static uint8_t* guarded_end() {
    const size_t span = 4096 * 16;
#ifdef _WIN32
    uint8_t* p = (uint8_t*)VirtualAlloc(nullptr, span + 4096, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    DWORD old;
    CHECK(p && VirtualProtect(p + span, 4096, PAGE_NOACCESS, &old));
#else
    uint8_t* p = (uint8_t*)mmap(nullptr, span + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(p != MAP_FAILED && !mprotect(p + span, 4096, PROT_NONE));
#endif
    return p + span;
}
// (the host as refresh_pool_ranges_locked asks it: hos_gpu_pools' list and the mappings' generation)
static std::vector<std::array<uint64_t, 2>> host_list;
static uint32_t host_gen = 1;
struct Host {
    uint32_t (*maps_generation)();
    int (*gpu_pools)(uint64_t (*out)[2], int max);
};
static uint32_t host_maps_generation() { return host_gen; }
static int host_gpu_pools(uint64_t (*out)[2], int max) {
    const int n = std::min((int)host_list.size(), max);
    for (int i = 0; i < n; i++) out[i][0] = host_list[i][0], out[i][1] = host_list[i][1];
    return n;
}
static const Host host_v{host_maps_generation, host_gpu_pools};
static const Host* host = &host_v;
static uint64_t pool_max = 64ull << 20, eager = 0, captures_made = 0;
static uint64_t capture_pool_max() { return pool_max; }
static uint64_t eager_captures() { return eager; }
@REFERENCE@
@POOL_RANGES@
@POOL_RANGES_C@
namespace now {
uint32_t pool_cap_gen = 0;
uint64_t pool_cap_built = 0, cap_ranges_ver = 1;
std::unordered_map<uint64_t, uint64_t> pool_first_seen;
std::vector<std::pair<uint64_t, uint64_t>> pool_cap_ranges;
@REFRESH@
}  // namespace now

static std::mt19937_64 rng(2468);
static uint64_t below(uint64_t n) { return n ? rng() % n : 0; }
// (a host list by address: the shapes the pools come in, and the edges)
static std::vector<std::array<uint64_t, 2>> pools_by_address(int n, uint64_t max) {
    std::vector<std::array<uint64_t, 2>> l((size_t)n);
    uint64_t a = below(4) == 0 ? (1ull << 40) - below(64) * 4096 - below(4096) : 0x80000000ull + below(1u << 20);
    for (int i = 0; i < n; i++) {
        uint64_t size;
        switch (below(12)) {
        case 0: size = 0; break;
        case 1: size = max; break;
        case 2: size = max + 1; break;
        case 3: size = max - below(3); break;
        case 4: size = 1 + below(4096); break;
        case 5: size = max + 1 + below(1ull << 32); break;
        case 6: size = (1 + below(64)) * 4096; break;
        default: size = below(4) == 0 ? (1 + below(256)) * 4096 - below(4096) : (1 + below(64)) << 20; break;
        }
        uint64_t lo = a;
        switch (below(8)) {
        case 0: break;   // (where the last one starts: a repeated start)
        case 1: lo = a + below(std::max<uint64_t>(1, l[i ? i - 1 : 0][1])); break;   // (inside the last one)
        default: lo = a + below(3) * 4096 + (below(3) == 0 ? below(4096) : 0); break;
        }
        if (below(30) == 0) lo += 1ull << 40;   // (past 1 TB: left out, a native pool's address)
        l[(size_t)i] = {lo, size};
        a = std::max(a, lo & ((1ull << 40) - 1)) + (below(3) ? size : 0);
    }
    std::stable_sort(l.begin(), l.end(), [](const auto& x, const auto& y) { return x[0] < y[0]; });   // (as the host's)
    return l;
}
static int64_t pass(bool kernel, const std::vector<std::array<uint64_t, 2>>& in, uint64_t max, Ranges& out) {
    static uint8_t* const list_end = guarded_end();
    static uint8_t* const room_end = guarded_end();
    const size_t n = in.size();
    CHECK(n <= 4096);
    auto* list = (std::array<uint64_t, 2>*)(list_end - n * 16);   // (the list and the ranges' room end at the faulting page)
    auto* room = (std::pair<uint64_t, uint64_t>*)(room_end - n * 16);
    std::copy(in.begin(), in.end(), list);
    const int64_t k = kernel ? pool_ranges(list, (int64_t)n, max, room) : pool_ranges_c(list, (int64_t)n, max, room);
    CHECK(k >= -1 && k <= (int64_t)n);
    out.assign(room, room + std::max<int64_t>(k, 0));
    return k;
}
static bool in_order(const std::vector<std::array<uint64_t, 2>>& l, uint64_t max) {   // (the kept ones by start, no end wrapped)
    uint64_t last = 0;
    for (const auto& p : l) {
        if (!p[1] || p[1] > max || p[0] >= (1ull << 40)) continue;
        const uint64_t lo = p[0] & ~4095ull, hi = (p[0] + p[1] + 4095) & ~4095ull;
        if (lo < last || hi <= lo) return false;
        last = lo;
    }
    return true;
}
static long lists, sorted_lists, unsorted_lists, fell_back;
static void check_pass(const std::vector<std::array<uint64_t, 2>>& l, uint64_t max) {
    Ranges a, c;
    const int64_t ka = pass(true, l, max, a), kc = pass(false, l, max, c);
    CHECK(ka == kc);
    CHECK(a == c);
    const Ranges want = ref::ranges(l.data(), (int64_t)l.size(), max);
    if (in_order(l, max)) CHECK(ka == (int64_t)want.size());
    if (ka >= 0) CHECK(a == want);   // (out of order where it did not matter: the original's ranges all the same)
    else fell_back++;
    lists++;
}

static void check_refresh(bool with_eager) {
    eager = with_eager ? 1 + below(5) : 0;
    pool_max = below(4) ? 64ull << 20 : (1 + below(256)) << 20;
    captures_made = below(1000);
    host_gen = (uint32_t)rng();
    ref::pool_cap_gen = now::pool_cap_gen = 0, ref::pool_cap_built = now::pool_cap_built = 0;
    ref::cap_ranges_ver = now::cap_ranges_ver = 1;
    ref::pool_first_seen.clear(), now::pool_first_seen.clear(), ref::pool_cap_ranges.clear(), now::pool_cap_ranges.clear();
    host_list = pools_by_address(1 + (int)below(300), pool_max);
    for (int step = 0; step < 200; step++) {
        switch (below(6)) {   // (the mappings changed, or not; a pool made or gone; the list out of order)
        case 0: break;
        case 1: host_gen++; break;
        case 2: host_gen++, host_list = pools_by_address((int)below(300), pool_max); break;
        case 3:
            host_gen++;
            if (!host_list.empty()) host_list.erase(host_list.begin() + (ptrdiff_t)below(host_list.size()));
            break;
        case 4: {
            host_gen++;
            const auto more = pools_by_address(1 + (int)below(4), pool_max);
            host_list.insert(host_list.end(), more.begin(), more.end());
            std::stable_sort(host_list.begin(), host_list.end(), [](const auto& x, const auto& y) { return x[0] < y[0]; });
            break;
        }
        default:
            host_gen++;
            if (host_list.size() > 1) std::swap(host_list[below(host_list.size())], host_list[below(host_list.size())]);
            break;
        }
        captures_made += below(3) ? 1 : below(80);
        const Ranges before = now::pool_cap_ranges;
        const uint64_t ref_ver = ref::cap_ranges_ver, now_ver = now::cap_ranges_ver;
        ref::refresh_pool_ranges_locked();
        now::refresh_pool_ranges_locked();
        CHECK(now::pool_cap_ranges == ref::pool_cap_ranges);
        if (now::pool_cap_ranges != before) CHECK(now::cap_ranges_ver != now_ver);
        if (now::cap_ranges_ver != now_ver) CHECK(ref::cap_ranges_ver != ref_ver);
        if (with_eager) CHECK(now::cap_ranges_ver == ref::cap_ranges_ver);   // (the original path, as it was)
    }
}

#ifdef MEMORY_BENCH
static std::vector<std::array<uint64_t, 2>> play_pools(int n, uint64_t seed) {   // (~70% small, ~25% up to 64 MB, the rest larger)
    std::mt19937_64 r(seed);
    std::vector<std::array<uint64_t, 2>> l((size_t)n);
    uint64_t a = 0x80000000ull;
    for (int i = 0; i < n; i++) {
        const int kind = (int)(r() % 100);
        uint64_t size = kind < 70 ? (r() % 256 + 1) * 4096 : kind < 95 ? (r() % 64 + 1) << 20 : (r() % 512 + 65) << 20;
        if (r() % 8 == 0) size -= r() % 4096;
        l[(size_t)i] = {a, size};
        a = (a + size + (r() % 3 ? (r() % 64) * 4096 : 0) + 4095) & ~4095ull;
    }
    return l;
}
static volatile uint64_t sink;
static void other_work(std::mt19937_64& r) {   // (branches of their own between two refreshes)
    uint64_t s = 0;
    for (int i = 0; i < 200000; i++) {
        const uint64_t x = r();
        if (x & 1) s += x;
        if (x & 2) s ^= x >> 3;
        if ((x & 12) == 4) s -= x;
    }
    sink = s;
}
#endif

int main() {
    for (int t = 0; t < 4000; t++) {
        const uint64_t max = t % 7 == 0 ? UINT64_MAX - below(4) : t % 5 == 0 ? (1 + below(64)) << 20 : 64ull << 20;
        auto l = pools_by_address((int)below(t % 50 == 0 ? 3000 : 120), max);
        if (max > (1ull << 62))   // (sizes that wrap the end: the original's sort of them is not by address)
            for (auto& p : l)
                if (below(20) == 0) p[1] = UINT64_MAX - below(1ull << 20);
        if (t % 3 == 1 && l.size() > 1) {   // (out of order: a pair swapped, or the whole list reversed)
            if (below(4) == 0) std::reverse(l.begin(), l.end());
            else std::swap(l[below(l.size())], l[below(l.size())]);
            unsorted_lists++;
        } else {
            sorted_lists++;
        }
        check_pass(l, max);
    }
    check_pass({}, 64ull << 20);
    check_pass({{{0x1000, 0}}, {{0x2000, (64ull << 20) + 1}}, {{1ull << 40, 4096}}}, 64ull << 20);   // (none kept)
    check_pass({{{(1ull << 40) - 1, 1}}}, 64ull << 20);   // (the last byte below 1 TB)
    std::printf("PASS %ld lists (%ld by address, %ld not; %ld of them left to the sort) as the original made them\n", lists,
                sorted_lists, unsorted_lists, fell_back);
    for (int t = 0; t < 120; t++) check_refresh(t % 3 == 2);
    std::printf("PASS 120 runs of 200 refreshes (with and without RX_VK_CAPTURE_EAGER): the original's ranges, the version "
                "moved when they changed\n");
#ifdef MEMORY_BENCH
    {
        const int n = 1465;
        std::vector<std::vector<std::array<uint64_t, 2>>> ls;
        for (int i = 0; i < 8; i++) ls.push_back(play_pools(n, 100 + i));
        Ranges room((size_t)n);
        std::mt19937_64 r(5);
        double best[2][4];   // ([same list, eight in turn][original refresh, C, kernel, -])
        for (auto& b : best) std::fill(b, b + 4, 1e30);
        pool_max = 64ull << 20, eager = 0;
        for (int shape = 0; shape < 2; shape++)
            for (int rep = 0; rep < 160; rep++)
                for (int which = 0; which < 3; which++) {
                    const auto& l = ls[shape ? (size_t)(rep % 8) : 0];
                    if (shape) other_work(r);
                    if (which == 0) host_list = l, host_gen++, ref::pool_cap_gen = 0;
                    const auto t0 = std::chrono::steady_clock::now();
                    if (which == 0) ref::refresh_pool_ranges_locked();
                    else if (which == 1) sink = (uint64_t)pool_ranges_c(l.data(), n, pool_max, room.data());
                    else sink = (uint64_t)pool_ranges(l.data(), n, pool_max, room.data());
                    const double us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t0).count();
                    best[shape][which] = std::min(best[shape][which], us);
                }
        for (int shape = 0; shape < 2; shape++)
            std::printf("BENCH %d pools (%zu ranges), %s: original refresh %.2f us, the pass in C %.2f us, kernel %.2f us "
                        "(best of 160)\n", n, ref::ranges(ls[0].data(), n, pool_max).size(),
                        shape ? "eight lists in turn after other work" : "the same list each time", best[shape][0],
                        best[shape][1], best[shape][2]);
    }
#endif
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=os.environ.get("CXX") or "g++", help="the C++ compiler (default: CXX, else g++)")
    parser.add_argument("--clang", help="the clang of the cross assembly (default: beside --cxx, else on PATH)")
    parser.add_argument("--bench", action="store_true", help="time the refresh's pass over ~1,465 pools too")
    args = parser.parse_args()
    if not asm_kit.x86_64():
        print("SKIP: not an x86-64 host")
        return
    mem = (asm_kit.ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8")
    ranges = block(mem, "int64_t pool_ranges(")
    x86 = "#if defined(__x86_64__) || defined(_M_X64)"
    if x86 not in ranges or "lsasm_pool_ranges(" not in ranges:
        raise SystemExit("vk_memory.cpp: pool_ranges() no longer calls lsasm_pool_ranges on x86-64")
    refresh = block(mem, "void refresh_pool_ranges_locked() {")
    for needle in ("if (!expiry && n >= 0) {", "pool_ranges(list.data(), n, capture_pool_max(), fresh.data())",
                   "if (fresh != pool_cap_ranges) pool_cap_ranges.swap(fresh), cap_ranges_ver++;"):
        if needle not in refresh:
            raise SystemExit("vk_memory.cpp: refresh_pool_ranges_locked() no longer has: " + needle)
    fixture = (FIXTURE.replace("@REFERENCE@", REFERENCE).replace("@POOL_RANGES@", ranges)
               .replace("@POOL_RANGES_C@", ranges.replace(x86, "#if 0").replace("int64_t pool_ranges(", "int64_t pool_ranges_c("))
               .replace("@REFRESH@", refresh))
    with tempfile.TemporaryDirectory(prefix="asm-memory-") as tmp:
        asm_kit.run_fixture(args.cxx, "asm_memory", fixture, [asm_kit.ROOT / "gpu/vk/asm/memory.S"], tmp,
                            extra=["-DMEMORY_BENCH"] if args.bench else [], clang=args.clang)


if __name__ == "__main__":
    main()
