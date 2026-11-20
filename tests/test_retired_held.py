"""The retired pools still holding an import (gpu/vk/vk_memory.cpp retired_held, RX_VK_RETIRED_HELD) give the walks over
every retired pool's results.

retired_imports_give_back runs at every part of a submission over the retired pools (retired_pools, a deque of map nodes
that only grows; past the oldest ones already given back), and memory_guest_imported, at every free of the game's, walks
them all. Both read only the pools with an import, and only retired_imports_give_back takes one: retire_pool lists a pool
with one in retired_held, in the order of retirement, and the give-back drops it from there as it gives it back.
retire_pool, retired_imports_give_back, memory_guest_imported and the table's ways in and out are cut out of the source
and compiled twice, each over its own state: once with RX_VK_RETIRED_HELD off (the walks over retired_pools) and once on
(retired_held). Both run the same random run: live pools made (some with no import, some in pieces), retired, given
states and bindings, idle pools set aside (evicted_pools); the GPU's progress, the clock and the heap's use moving; in each
of the three modes (kept, at once, after a wait). After every step: the same imports queued (handles, value, bytes,
pieces, in order), the same bytes pending, pools_gen, budget figures, log lines and every retired pool's handles, and the
same answer of memory_guest_imported for random ranges.

python -I -B tests/test_retired_held.py --cxx <compiler>
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402
import srccut   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

# (each side's state, as vk_memory.cpp declares it, and its setting of the switch)
STATE = r"""
std::map<uint64_t, Pool> imported;
@REACH@
std::deque<std::map<uint64_t, Pool>::node_type> retired_pools, evicted_pools;
std::vector<Pool*> retired_held;
bool retired_held_on() { return @HELD@; }
std::vector<Pool*> mirror_wanted, sparse_wanted;
Pool* last_pool = nullptr;
Pool* pool_cache[4096];
std::mutex pools_mu;
std::atomic<uint64_t> pools_gen{1};
uint64_t mem_rec_value = 0, mem_completed = 0, mirror_epoch = 0;
struct DeadImport { VkBuffer buffer; VkDeviceMemory memory; uint64_t value; uint64_t lo, bytes; std::vector<VkDeviceMemory> pieces; };
std::deque<DeadImport> dead_imports;
uint64_t st_retired_imports_freed = 0, st_retired_import_bytes_freed = 0;
uint64_t dead_import_bytes = 0;
std::mutex bg_mu;
std::map<uint64_t, uint64_t> bg_inflight;
std::vector<std::pair<uint64_t, Pool>> bg_ready;
uint64_t published_live = 0, published_retired = 0, publishes = 0;
void account_publish(uint64_t live, uint64_t retired) { published_live = live, published_retired = retired, publishes++; }
std::vector<std::string> logs;
void logf(const char* fmt, ...) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    std::vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    logs.push_back(b);
}
void shadow_free(Pool&) {}
void guest_pages_set(uint64_t, uint64_t, uint64_t) {}
"""

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <iterator>
#include <map>
#include <mutex>
#include <random>
#include <string>
#include <vector>
#include <utility>
#include "gpu/vk/import_reach.h"
#include "gpu/vk/retired_give_back.h"
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
typedef struct VkBuffer_T* VkBuffer;
typedef struct VkDeviceMemory_T* VkDeviceMemory;
typedef uint64_t VkDeviceAddress;
#define VK_NULL_HANDLE nullptr
struct Pool {   // (vk_memory.cpp's Pool: the fields these read and write)
    uint64_t lo = 0, hi = 0;
    VkDeviceMemory memory = VK_NULL_HANDLE;
    std::vector<VkDeviceMemory> pieces;
    VkBuffer buffer = VK_NULL_HANDLE;
    VkDeviceAddress address = 0;
    enum : uint8_t { MIRROR_NONE, MIRROR_WANTED, MIRROR_ON, MIRROR_REFUSED } mstate = MIRROR_NONE;
    uint64_t last_value = 0, retired_value = 0, retired_epoch = 0;
    bool inherit_pending = false, any_wanted = false;
    int64_t retired_ms = 0;
};
static retired_give_back::Mode g_mode;
static uint64_t g_used, g_budget;
static bool g_heap_ok;
static int64_t g_now;
static int env_int(const char*, int d) { return d; }
static int64_t import_now_ms() { return g_now; }
static bool system_heap_usage(uint64_t* used, uint64_t* budget) { *used = g_used, *budget = g_budget; return g_heap_ok; }
static retired_give_back::Mode retired_mode() { return g_mode; }
namespace ref {   // (RX_VK_RETIRED_HELD=0: every retired pool walked)
@STATE_REF@
@CODE@
}
namespace now {   // (on, the default: retired_held)
@STATE_NOW@
@CODE@
}
#define BOTH(...) do { { using namespace ref; __VA_ARGS__; } { using namespace now; __VA_ARGS__; } } while (0)
static void same() {
    CHECK(ref::dead_imports.size() == now::dead_imports.size());
    for (size_t i = 0; i < ref::dead_imports.size(); i++) {
        const auto& a = ref::dead_imports[i];
        const auto& b = now::dead_imports[i];
        CHECK(a.buffer == b.buffer && a.memory == b.memory && a.value == b.value && a.lo == b.lo && a.bytes == b.bytes &&
              a.pieces == b.pieces);
    }
    CHECK(ref::dead_import_bytes == now::dead_import_bytes && ref::pools_gen == now::pools_gen && ref::logs == now::logs);
    CHECK(ref::publishes == now::publishes && ref::published_live == now::published_live &&
          ref::published_retired == now::published_retired);
    CHECK(ref::retired_pools.size() == now::retired_pools.size() && ref::imported.size() == now::imported.size());
    CHECK(ref::live_reach.top == now::live_reach.top && ref::live_reach.bound() == now::live_reach.bound());
    size_t held = 0;
    for (size_t i = 0; i < ref::retired_pools.size(); i++) {
        const Pool &a = ref::retired_pools[i].mapped(), &b = now::retired_pools[i].mapped();
        CHECK(a.lo == b.lo && a.memory == b.memory && a.buffer == b.buffer && a.address == b.address && a.pieces == b.pieces);
        CHECK(a.mstate == b.mstate && a.inherit_pending == b.inherit_pending && a.retired_value == b.retired_value);
        held += b.memory != VK_NULL_HANDLE;
    }
    // (a pool is listed only with an import, and the give-back that takes one drops it in the same pass: so the list is
    // exactly the retired pools with one, in the order they were retired)
    CHECK(ref::retired_held.empty() && now::retired_held.size() == held);
    for (size_t i = 1; i < now::retired_held.size(); i++) CHECK(now::retired_held[i - 1]->retired_ms <= now::retired_held[i]->retired_ms);
    for (const Pool* p : now::retired_held) CHECK(p->memory != VK_NULL_HANDLE);
}
int main() {
    std::mt19937_64 rng(20261117);
    auto below = [&](uint64_t n) { return n ? rng() % n : 0; };
    int64_t freed = 0, asked = 0, yes = 0, logged = 0, retired = 0;
    // (one run through the three modes, the lists never emptied: the off side's give-back keeps, in a static, how many of
    // the oldest retired pools it passes for good)
    g_now = 1000, g_budget = 8ull << 30;
    BOTH(mem_rec_value = 10, mem_completed = 8);
    uint64_t next = 0x80000000, id = 1;
    for (auto mode : {retired_give_back::Mode::KEEP, retired_give_back::Mode::AT_ONCE, retired_give_back::Mode::GRACE}) {
        g_mode = mode;
        for (int step = 0; step < 20000; step++) {
            const uint64_t op = below(100);
            if (op < 25) {   // (a pool imported: some with no memory, some in pieces)
                Pool p;
                p.lo = next + below(4) * 4096, p.hi = p.lo + (below(4096) + 1) * 4096;
                next = p.hi + below(3) * (1u << 20);
                if (below(10)) p.memory = (VkDeviceMemory)(uintptr_t)(id++), p.buffer = (VkBuffer)(uintptr_t)(id++), p.address = id++;
                for (uint64_t k = below(4) == 0 ? below(3) + 1 : 0; k; k--) p.pieces.push_back((VkDeviceMemory)(uintptr_t)(id++));
                p.mstate = (decltype(p.mstate))below(4), p.inherit_pending = !below(4), p.any_wanted = !below(8);
                const uint64_t rec = ref::mem_rec_value;
                p.last_value = rec - below(std::min<uint64_t>(rec, 6));
                BOTH(imported_add(p));
            } else if (op < 45 && !ref::imported.empty()) {   // (one remade larger: retired)
                const uint64_t k = below(ref::imported.size());
                BOTH(retire_pool(std::next(imported.begin(), (long)k)));
                retired++;
            } else if (op < 50 && !ref::imported.empty()) {   // (an idle one given back by imports_give_back: waiting)
                const uint64_t k = below(ref::imported.size());
                BOTH(evicted_pools.push_back(imported_take(std::next(imported.begin(), (long)k))));
            } else if (op < 55 && !ref::evicted_pools.empty()) {   // (and freed once the GPU is past it)
                BOTH(evicted_pools.pop_front());
            } else if (op < 65 && !ref::retired_pools.empty()) {   // (a retired one's state moves on: its mirror, its inheritance)
                // (mostly the newer ones: the oldest have long settled in a session)
                const uint64_t n = ref::retired_pools.size(), k = n - 1 - below(std::min<uint64_t>(n, 64)), what = below(3), v = below(4);
                BOTH(Pool& r = retired_pools[k].mapped();
                     if (what == 0) r.mstate = (decltype(r.mstate))v;
                     else if (what == 1) r.inherit_pending = false;
                     else r.last_value = mem_rec_value);
            } else if (op < 85) {   // (a submission's part: the GPU's progress, the clock, the heap; the give-back)
                const uint64_t rec = below(3), lag = below(4), epochs = below(300) + 1, ms = below(4000);
                const uint64_t used = (g_budget / 100) * (60 + below(40));
                g_now += (int64_t)ms, g_used = used, g_heap_ok = below(8) != 0;
                BOTH(mem_rec_value += rec, mem_completed = mem_rec_value - std::min(mem_rec_value, lag), mirror_epoch += epochs,
                     retired_imports_give_back());
            } else {   // (a free of the game's: is any of it imported?)
                const uint64_t lo = 0x80000000 + below(next - 0x80000000 + (64u << 20)), hi = lo + (below(2048) + 1) * 4096;
                const int a = ref::memory_guest_imported(lo, hi), b = now::memory_guest_imported(lo, hi);
                CHECK(a == b);
                asked++, yes += a;
            }
            same();
        }
        logged += (int64_t)ref::logs.size(), freed = (int64_t)ref::dead_imports.size();
        BOTH(logs.clear());
        std::printf("PASS mode %d: 20000 steps, the walk over every retired pool's imports given back, lookups and log lines\n",
                    (int)mode);
    }
    std::printf("PASS %lld pools retired, %lld imports given back, %lld ranges asked (%lld imported), %lld log lines\n",
                (long long)retired, (long long)freed, (long long)asked, (long long)yes, (long long)logged);
    return 0;
}
"""


def default_cxx():
    """The C++ compiler with no --cxx: CXX, then the configured llvm-mingw (LONGSHOT_MINGW), then clang++, g++ or c++"""
    if os.environ.get("CXX"):
        return os.environ["CXX"]
    mingw = os.environ.get("LONGSHOT_MINGW")
    for name in ("clang++.exe", "clang++"):
        if mingw and os.path.isfile(os.path.join(mingw, "bin", name)):
            return os.path.join(mingw, "bin", name)
    return next(filter(None, map(shutil.which, ("clang++", "g++", "c++"))), "c++")


SWITCH_MAIN = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include "gpu/vk/compat/longshot_env.h"
static void logf(const char*, ...) {}
@STUBS@
@FN@
int main(int, char** argv) {
    const long long first = (long long)(@CALL@);
#ifdef _WIN32
    _putenv_s(argv[1], argv[2]);
#else
    setenv(argv[1], argv[2], 1);
#endif
    const long long again = (long long)(@CALL@);   // (read once: the variable changed after the first read changes nothing)
    std::printf("%lld %lld\n", first, again);
    return 0;
}
"""
KILL_ON = ((None, 1), ("0", 0), ("1", 1), ("2", 1), ("off", 0))      # (unset: on; 0 or off: off; any other value: on)
ATTEMPT_OFF = ((None, 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0))   # (unset: off)


def check_switch_read(cxx, source, marker, call, name, cases, stubs=""):
    """The switch as the source reads it (cut with srccut), each case in a fresh process with the variable unset or set in
    the child's environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    root = Path(__file__).resolve().parents[1]
    fn = srccut.block((root / source).read_text(encoding="utf-8"), marker)
    with tempfile.TemporaryDirectory(prefix="switch-") as tmp:
        cpp, exe = Path(tmp) / "switch.cpp", Path(tmp) / "switch.exe"
        cpp.write_text(SWITCH_MAIN.replace("@STUBS@", stubs).replace("@FN@", fn).replace("@CALL@", call), encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-I", str(root), str(cpp), "-o", str(exe)], check=True)
        for value, want in cases:
            env = {k: v for k, v in os.environ.items() if k.upper() != name}
            if value is not None:
                env[name] = value
            for _ in range(2):
                out = subprocess.run([str(exe), name, "0" if want else "1"], env=env, capture_output=True, text=True,
                                     check=True).stdout.split()
                if out != [str(want), str(want)]:
                    raise SystemExit("%s=%r: read %s, want %d at both reads (fresh process, read once)" % (name, value, out, want))
    print("PASS: %s read once: %s" % (name, ", ".join("unset" if v is None else v for v, _ in cases)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=None)
    args = parser.parse_args()
    args.cxx = args.cxx or default_cxx()
    check_switch_read(args.cxx, "gpu/vk/vk_memory.cpp", "bool retired_held_on() {", "retired_held_on()", "RX_VK_RETIRED_HELD", KILL_ON)
    mem = (ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8")
    where = "gpu/vk/vk_memory.cpp"
    for needle in ("\nstd::vector<Pool*> retired_held;", 'static const bool on = env_on_or("RX_VK_RETIRED_HELD", 1);',
                   "\nimport_reach::Reach live_reach;"):
        if needle not in mem:
            raise SystemExit("vk_memory.cpp no longer has: " + needle.strip())
    retire = block(mem, "void retire_pool(std::map<uint64_t, Pool>::iterator it) {", where)
    imported = block(mem, "int memory_guest_imported(uint64_t lo, uint64_t hi) {", where)
    give = block(mem, "void retired_imports_give_back() {", where)
    for name, body, needle in (("retire_pool", retire, "if (old->memory && retired_held_on()) retired_held.push_back(old);"),
                               ("memory_guest_imported", imported, "for (const Pool* r : retired_held)"),
                               ("retired_imports_give_back", give, "if (holds(*q)) retired_held[kept++] = q;"),
                               ("retired_imports_give_back", give, "retired_held.resize(kept);")):
        if needle not in body:
            raise SystemExit("vk_memory.cpp: %s() no longer has: %s" % (name, needle))
    # (the table's ways in and out, and the spans they count: both sides' state, as vk_memory.cpp has them)
    reach = "\n".join(["import_reach::Reach live_reach;",
                       block(mem, "std::map<uint64_t, Pool>::iterator imported_add(const Pool& p) {", where),
                       block(mem, "std::map<uint64_t, Pool>::node_type imported_take(std::map<uint64_t, Pool>::iterator it) {", where)])
    state = STATE.replace("@REACH@", reach)
    fixture = (FIXTURE.replace("@STATE_REF@", state.replace("@HELD@", "false"))
               .replace("@STATE_NOW@", state.replace("@HELD@", "true"))
               .replace("@CODE@", "\n".join([retire, imported, give])))
    with tempfile.TemporaryDirectory(prefix="retired-held-") as tmp:
        src = Path(tmp) / "retired_held.cpp"
        src.write_text(fixture, encoding="utf-8")
        exe = Path(tmp) / "retired-held.exe"
        subprocess.run([args.cxx, "-std=c++20", "-O1", "-Wall", "-I", str(ROOT), str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
