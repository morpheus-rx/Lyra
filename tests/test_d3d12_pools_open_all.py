"""The Direct3D 12 back end's draws have every pool of the game's pool table opened in place for the page table
(gpu/d3d12/d3d_memory.cpp pools_open_all, from each draw's push block), and a look at the table after the game's maps
changed goes over the pools that changed since the last look, not over every pool again.

The game maps and unmaps GPU memory several times a frame, and each change moves the host's maps generation. The look after
it went over every pool of the table, a shared lock and two map lookups each: in Castle Town's market, 7.5 % of the replay
threads' time on the CPU. A pool the last look left opened, or outside the page table's windows, stays so while its range
is the same (one the game freed is retired at a present, which has the next look look at its start again, and an opening
at the same start is only ever replaced by a larger one), and a look passes over it. pools_open_all and pools_refresh are
cut out of the source and run here on stand-ins for the host's pool table, open_pool and pages_map, with the opened and
refused pools' maps counting their lookups:
  - the first look opens the pools in the page table's windows, not one outside them or above the virtual base; a look with
    the maps as they were looks at nothing;
  - after 4,000 pools came, each is opened; after one more came, it is opened and the look looks a few times into the
    opened and refused pools, not 4,000 (at the commit before, 4,005);
  - a pool gone and back at the range it was opened at is not opened again, and is mapped again (its pages may have been
    another's meanwhile); one retired at a present and back is looked at and opened; one grown at its start is opened;
    100 opened by views before a look (inplace_buffer) are not opened again, and the looks after pass over them;
  - a pool open_pool refused is not tried again while its range is the same, and is tried once it grows;
  - each of those looks takes a few lookups.

    python -I -B tests/test_d3d12_pools_open_all.py [--cxx clang++]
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
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <shared_mutex>
#include <utility>
#include <vector>
#include "page_table_census.h"

struct ID3D12Resource { int id; };
struct ID3D12Heap {};
template <class T> struct Ref {
    std::unique_ptr<T> p;
    T* get() const { return p.get(); }
    explicit operator bool() const { return (bool)p; }
};

namespace d3d {
bool env_on(const char*) { return false; }
void logf(const char*, ...) {}
int64_t page_views_used() { return 0; }
struct Host {
    std::mutex mu;
    std::vector<std::array<uint64_t, 2>> table;   // (start, size)
    std::atomic<uint32_t> gen{1};
    int gpu_pools(uint64_t (*out)[2], int max) {
        std::lock_guard<std::mutex> lk(mu);
        for (int i = 0; i < (int)table.size() && i < max; i++) out[i][0] = table[i][0], out[i][1] = table[i][1];
        return (int)table.size();
    }
    uint32_t maps_generation() { return gen.load(); }
};
Host host_object;
Host* host = &host_object;
struct {
    std::atomic<bool> lost{false};
} dev;
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

long lookups = 0;   // (into the opened and the refused pools' maps)
template <class K, class V> struct Counted : std::map<K, V> {
    using Base = std::map<K, V>;
    auto find(const K& k) { lookups++; return Base::find(k); }
    auto find(const K& k) const { lookups++; return Base::find(k); }
    auto count(const K& k) const { lookups++; return Base::count(k); }
    auto contains(const K& k) const { lookups++; return Base::contains(k); }
    auto lower_bound(const K& k) { lookups++; return Base::lower_bound(k); }
    auto lower_bound(const K& k) const { lookups++; return Base::lower_bound(k); }
    auto upper_bound(const K& k) { lookups++; return Base::upper_bound(k); }
    auto upper_bound(const K& k) const { lookups++; return Base::upper_bound(k); }
    V& operator[](const K& k) { lookups++; return Base::operator[](k); }
};

// ---- gpu/d3d12/d3d_memory.cpp, cut
%(pool)s;
%(pools)s
%(pools_refresh)s
constexpr uint64_t kVirtualBase = 1ull << 40;
%(opened)s;
%(opened_vars)s
int maps = 0;
void pages_map(const Opened&, uint64_t, uint64_t) { maps++; }   // (stands in: the real one points the pool's pages into it)
std::set<uint64_t> refuse;   // (pool starts open_pool refuses)
int opens = 0, tries = 0;
Opened* open_pool(uint64_t lo, uint64_t hi) {   // (stands in: the real one opens a heap over the pool's pages)
    tries++;
    if (refuse.count(lo)) {
        open_refused[lo] = hi;
        return nullptr;
    }
    auto o = std::make_unique<Opened>();
    o->lo = lo & ~0xFFFFull, o->hi = (hi + 0xFFFF) & ~0xFFFFull;
    o->buf.p = std::make_unique<ID3D12Resource>();
    o->buf.p->id = ++opens;
    std::unique_lock lk(opened_mu);
    Opened* raw = o.get();
    opened[lo] = raw;
    opened_gen.fetch_add(1, std::memory_order_release);
    opened_all.push_back(std::move(o));
    return raw;
}
%(pools_open_all)s

// ---- the checks
constexpr uint64_t kWin = 0x1000000000ull;   // (the page table's first window: 8 GB from 64 GB)
constexpr int kMany = 4000;
constexpr long kFew = 16;
std::vector<std::array<uint64_t, 2>> table;
void maps_changed() {
    {
        std::lock_guard<std::mutex> lk(host->mu);
        host->table = table;
    }
    host->gen++;
}
struct Look {
    int opens, tries;
    long lookups;
};
Look look() {
    const int o0 = opens, t0 = tries;
    const long l0 = lookups;
    pools_open_all();
    return {opens - o0, tries - t0, lookups - l0};
}
uint64_t opened_end(uint64_t lo) {
    std::shared_lock lk(opened_mu);
    const auto it = opened.Base::find(lo);
    return it == opened.Base::end() ? 0 : it->second->hi;
}

void looks() {
    const uint64_t a = kWin, b = kWin + 0x100000, outside = 0x2000000000ull, high = kVirtualBase + 0x10000;
    table = {{a, 0x10000}, {b, 0x20000}, {outside, 0x10000}, {high, 0x10000}};
    maps_changed();
    Look l = look();
    CHECK(l.opens == 2 && opened_end(a) && opened_end(b), "the first look opened %%d pools, not the 2 in the page table's windows",
          l.opens);
    CHECK(!opened_end(outside) && !opened_end(high), "a pool outside the page table's windows or above the virtual base is opened");
    l = look();
    CHECK(l.tries == 0 && l.lookups == 0, "a look with the maps as they were: %%d opens tried, %%ld lookups", l.tries, l.lookups);
    for (int k = 0; k < kMany; k++) table.push_back({kWin + 0x10000000ull + (uint64_t)k * 0x100000ull, 0x10000});
    maps_changed();
    l = look();
    CHECK(l.opens == kMany, "%%d pools came: %%d opened", kMany, l.opens);

    // (one more pool, among 4,000 opened before)
    const uint64_t e = kWin + 0x8000000;
    table.push_back({e, 0x10000});
    maps_changed();
    l = look();
    CHECK(l.opens == 1 && opened_end(e), "a pool came: %%d opened, not it alone", l.opens);
    CHECK(l.lookups <= kFew, "a look after one pool came looked %%ld times into the opened and refused pools (%%zu pools in the "
          "table): it went over the pools that did not change", l.lookups, table.size());

    // (gone, then back at the range it was opened at with no present between: its opening is still there)
    table.pop_back();
    maps_changed();
    l = look();
    CHECK(l.tries == 0, "a look after a pool went tried %%d opens", l.tries);
    CHECK(l.lookups <= kFew, "a look after a pool went looked %%ld times into the opened and refused pools", l.lookups);
    table.push_back({e, 0x10000});
    maps_changed();
    int maps0 = maps;
    l = look();
    CHECK(l.tries == 0, "a pool back at the range it was opened at is opened again (%%d tries)", l.tries);
    CHECK(maps == maps0 + 1, "a pool back at the range it was opened at is not mapped again (%%d maps): its pages may have been "
          "another's", maps - maps0);
    CHECK(l.lookups <= kFew, "a look after a pool came back looked %%ld times into the opened and refused pools", l.lookups);

    // (retired at a present, as the game freed it, and back at the same range: its start is looked at again)
    {
        std::unique_lock lk(opened_mu);
        opened.Base::erase(e);
    }
    unsettled.push_back(e);
    maps_changed();
    l = look();
    CHECK(l.tries == 1 && l.opens == 1 && opened_end(e), "a pool retired at a present, back at the same range: %%d opens tried, "
          "%%d opened", l.tries, l.opens);
    CHECK(l.lookups <= kFew, "a look after a pool was retired looked %%ld times into the opened and refused pools", l.lookups);

    // (grown at its start: the larger range opened)
    table[0] = {a, 0x30000};
    maps_changed();
    l = look();
    CHECK(l.opens == 1 && opened_end(a) >= a + 0x30000, "a pool grown at its start: %%d opened, the opening at its start ends %%#llx",
          l.opens, (unsigned long long)opened_end(a));
    CHECK(l.lookups <= kFew, "a look after a pool grew looked %%ld times into the opened and refused pools", l.lookups);

    // (refused: not tried again while its range is the same; tried once it grows)
    const uint64_t f = kWin + 0x9000000;
    refuse.insert(f);
    table.push_back({f, 0x10000});
    maps_changed();
    l = look();
    CHECK(l.tries == 1 && l.opens == 0, "a pool open_pool refuses: %%d tries, %%d opened", l.tries, l.opens);
    table.push_back({kWin + 0xA000000, 0x10000});
    maps_changed();
    l = look();
    CHECK(l.tries == 1 && l.opens == 1, "another pool came: %%d opens tried (the refused one again?), %%d opened", l.tries, l.opens);
    CHECK(l.lookups <= kFew, "a look after a pool came, one refused in the table, looked %%ld times into the opened and refused "
          "pools", l.lookups);
    for (auto& p : table)
        if (p[0] == f) p[1] = 0x20000;
    maps_changed();
    l = look();
    CHECK(l.tries == 1, "a refused pool grown at its start: %%d opens tried, not 1", l.tries);

    // (opened by views before the look, inplace_buffer's: not opened again, and passed over by the looks after)
    constexpr int kViewed = 100;
    const uint64_t g = kWin + 0x180000000ull;
    for (int k = 0; k < kViewed; k++) table.push_back({g + (uint64_t)k * 0x100000ull, 0x10000});
    maps_changed();
    for (int k = 0; k < kViewed; k++)
        CHECK(open_pool(g + (uint64_t)k * 0x100000ull, g + (uint64_t)k * 0x100000ull + 0x10000), "the stand-in did not open a pool");
    l = look();
    CHECK(l.tries == 0, "%%d pools views opened before the look: %%d opens tried", kViewed, l.tries);
    CHECK(l.lookups <= kViewed + kFew, "a look after %%d pools came, opened already, looked %%ld times into the opened and refused "
          "pools", kViewed, l.lookups);
    table.push_back({kWin + 0x1C0000000ull, 0x10000});
    maps_changed();
    l = look();
    CHECK(l.tries == 1 && l.opens == 1, "a pool came after those: %%d opens tried, %%d opened", l.tries, l.opens);
    CHECK(l.lookups <= kFew, "a look after a pool came, %%d opened by views before the last look, looked %%ld times into the opened "
          "and refused pools", kViewed, l.lookups);
    l = look();
    CHECK(l.tries == 0 && l.lookups == 0, "a second look with the maps as they were: %%d tries, %%ld lookups", l.tries, l.lookups);
}
}  // namespace d3d

int main() {
    d3d::looks();
    if (d3d::bad) return 1;
    printf("PASS: a look at the pool table goes over the pools that changed since the last\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def counted(text, declaration, as_counted):
    """The cut with the map's declaration made a counting one (None: the declaration is not there once)"""
    if text.count(declaration) != 1:
        print("FAIL: gpu/d3d12/d3d_memory.cpp does not declare %r once" % declaration)
        return None
    return text.replace(declaration, as_counted)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    memory = MEMORY.read_text(encoding="utf-8")
    opened_vars = between(memory, "std::shared_mutex opened_mu;", "Ref<ID3D12Device13> dev13;")
    opened_vars = counted(opened_vars, "std::map<uint64_t, Opened*> opened;", "Counted<uint64_t, Opened*> opened;")
    if opened_vars is not None:
        opened_vars = counted(opened_vars, "std::map<uint64_t, uint64_t> open_refused;", "Counted<uint64_t, uint64_t> open_refused;")
    if opened_vars is None:
        return 1
    code = HARNESS % {
        "pool": block(memory, "struct Pool {"),
        "pools": between(memory, "std::shared_mutex pools_mu;", "\n\n"),
        "pools_refresh": block(memory, "void pools_refresh() {"),
        "opened": block(memory, "struct Opened {"),
        "opened_vars": opened_vars,
        "pools_open_all": block(memory, "void pools_open_all() {"),
    }
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-pools-open-all-") as temporary:
        folder = Path(temporary)
        (folder / "pools_open_all_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_pools_open_all_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", "-I", str(ROOT / "gpu" / "vk"), str(folder / "pools_open_all_test.cpp"), "-o", str(exe)]
               + static):
            print("FAIL: pools_open_all does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: pools_open_all opens the wrong pools, or a look goes over pools that did not change")
            return 1
    print("PASS: pools_open_all opens the pools that came and looks at those that changed since its last look")
    return 0


if __name__ == "__main__":
    sys.exit(main())
