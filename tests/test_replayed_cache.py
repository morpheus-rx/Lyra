"""RX_VK_REPLAYED_CACHE (gpu/vk/vk_replay.cpp get_replayed, completed): the host's question how far the replay is, asked under
its recordings' lock at every nvnCommandBufferAddControlMemory (host/nvn_native.c free_dead_copies), answered from the
timeline as it was last read instead of a call into the driver each time. No game or GPU required.

Cuts the real completed(), replayed_cache_on() and get_replayed() out of vk_replay.cpp, and free_dead_copies() and
dead_copy_add() out of host/nvn_native.c, into one fixture run against a stand-in driver, each case in a fresh process
with the switch set in its environment:

  - completed() keeps the highest value it read (a lower one read later does not lower it); a read that fails keeps
    nothing and answers 0, even when the driver wrote a value before failing; VK_ERROR_DEVICE_LOST goes to device_lost();
  - with the switch on, 63 of every 64 answers come from that value with no driver call, and every 64th reads the driver;
  - while the bench holds the answer (replayed_hold) the driver is read at every call, and the answer is the lower of the two;
  - the host's recordings let go: a copy the GPU is past stays while the answer is the one last read, and goes at the
    driver read that follows;
  - the switch as replay_start reads it (once, through env_on_or): unset, empty, 0, 1, 2, off and no, each twice, the
    variable flipped after the read (checked); off reads the driver at every call and keeps nothing.

python -I -B tests/test_replayed_cache.py [--cxx clang++]
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NAME = "RX_VK_REPLAYED_CACHE"

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "gpu/vk/compat/longshot_env.h"
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
enum VkResult { VK_SUCCESS = 0, VK_ERROR_OUT_OF_HOST_MEMORY = -1, VK_ERROR_DEVICE_LOST = -4 };
using VkSemaphore = int;
struct { int device = 0; } dev;
VkSemaphore timeline = 1;
uint64_t gpu_value = 0;                // (what the stand-in driver reads)
VkResult driver_result = VK_SUCCESS;   // (what it returns)
uint64_t written_on_failure = 0;       // (what a failing read writes first: nothing when 0)
int driver_reads = 0;
VkResult vkGetSemaphoreCounterValue(int, VkSemaphore, uint64_t* v) {
    driver_reads++;
    if (driver_result != VK_SUCCESS) {
        if (written_on_failure) *v = written_on_failure;
        return driver_result;
    }
    *v = gpu_value;
    return VK_SUCCESS;
}
[[noreturn]] void device_lost(const char* = nullptr) { std::printf("device_lost\n"); std::fflush(stdout); std::exit(7); }
std::atomic<uint64_t> replayed_hold{0};
int flush_polls = 0;
void queue_flush_poll() { flush_polls++; }
void logf(const char*, ...) {}
/* DECLS */
/* SWITCH */
/* COMPLETED */
/* REPLAYED */
// host/nvn_native.c: the recordings' copies let go once the replay is past them
typedef long long LONG64;
LONG64 InterlockedAdd64(volatile LONG64* p, LONG64 v) { const LONG64 n = *p + v; *p = n; return n; }
int pooled = 0;
void pool_put(void*, unsigned) { pooled++; }
void* hos_xrealloc(void* p, size_t n, const char*) { void* q = std::realloc(p, n); CHECK(q); return q; }
uint64_t rx_nvn_replayed() { return get_replayed(); }
int64_t hos_now_ns() { static int64_t t; return t += 1000; }   // (each read 1 us after the last)
static volatile LONG64 copy_bytes = 4096;
/* HOST */

static void set_env(const char* name, const char* value) {   // (checked: a flip that failed would hide a second read)
#ifdef _WIN32
    CHECK(_putenv_s(name, value) == 0);
#else
    CHECK(setenv(name, value, 1) == 0);
#endif
    const char* now = std::getenv(name);
    CHECK(now && !std::strcmp(now, value));
}

// the timeline as last read, its cadence, the bench's hold, a failed read
static int cache_case() {
    CHECK(replayed_cache_on());   // (replay_start: once, at the renderer's start)
    gpu_value = 10;
    CHECK(completed() == 10 && completed_seen.load() == 10);
    gpu_value = 7;
    CHECK(completed() == 7 && completed_seen.load() == 10);
    gpu_value = 20;
    CHECK(completed() == 20 && completed_seen.load() == 20);
    // the first call of each 64 reads the driver, the other 63 answer from the value as last read
    driver_reads = 0;
    gpu_value = 30;
    CHECK(get_replayed() == 30 && driver_reads == 1);   // (call 0 of 64: read)
    gpu_value = 40;
    for (int i = 1; i < 64; i++) CHECK(get_replayed() == 30);
    CHECK(driver_reads == 1 && flush_polls == 64);   // (the held submits still looked at every call)
    CHECK(get_replayed() == 40 && driver_reads == 2);   // (the 64th: read again)
    // the bench's hold: the driver read at every call, the lower of the two
    replayed_hold = 35;
    CHECK(get_replayed() == 35 && driver_reads == 3);
    CHECK(get_replayed() == 35 && driver_reads == 4);
    replayed_hold = 0;
    // a read that fails, the driver having written a larger value first: nothing kept, nothing answered above the last
    // good read, at completed() and at get_replayed's own read
    driver_result = VK_ERROR_OUT_OF_HOST_MEMORY, written_on_failure = 1000;
    CHECK(completed() == 0 && completed_seen.load() == 40);
    const int before = driver_reads;
    uint64_t answer = 0;
    for (int n = 0; n < 64 && driver_reads == before; n++) {
        answer = get_replayed();
        CHECK(answer <= 40);
    }
    CHECK(driver_reads == before + 1 && completed_seen.load() == 40);
    driver_result = VK_SUCCESS, written_on_failure = 0;
    gpu_value = 50;
    CHECK(completed() == 50 && completed_seen.load() == 50);
    std::printf("PASS: the host's answer comes from the timeline as last read (a failed read keeps nothing), the driver "
                "asked every 64th call\n");
    return 0;
}

// a lost device: the renderer's device_lost()
static int lost_case() {
    CHECK(replayed_cache_on());
    driver_result = VK_ERROR_DEVICE_LOST, written_on_failure = 1000;
    completed();
    std::fprintf(stderr, "FAIL: completed() came back from VK_ERROR_DEVICE_LOST without device_lost()\n");
    return 1;
}

// the host's copies: one the GPU is past stays while the answer is the one last read, and goes at the next driver read
static int reclaim_case() {
    CHECK(replayed_cache_on());
    gpu_value = 10;
    free_dead_copies();   // (call 0 of 64: the driver read, 10)
    CHECK(completed_seen.load() == 10 && driver_reads == 1);
    static copy_prefix copy{0, 4096, 3};
    dead_copy_add(&copy, 12);   // (let go after the replay passes 12)
    gpu_value = 12;             // (the GPU is past it now; the answer is still the one last read)
    for (int i = 1; i < 64; i++) free_dead_copies();
    CHECK(pooled == 0 && ndead == 1 && copy_bytes == 4096 && driver_reads == 1);
    free_dead_copies();   // (the 64th: read again, 12)
    CHECK(pooled == 1 && ndead == 0 && copy_bytes == 0 && driver_reads == 2);
    // (the report's figures: the bytes waiting, their peak, one pass that let a copy go and its time)
    CHECK(dead_bytes == 0 && dead_peak == 4096 && free_passes == 1 && free_ns == 1000 && free_max_ns == 1000);
    std::printf("PASS: a copy the GPU is past stays while the answer is the one last read and goes at the next read\n");
    return 0;
}

// the switch as replay_start reads it: argv[2] the answer expected, the variable flipped after the read
static int switch_case(const char* want) {
    const bool on = replayed_cache_on();
    set_env("RX_VK_REPLAYED_CACHE", on ? "0" : "1");
    for (int i = 0; i < 128; i++) gpu_value = (uint64_t)i + 1, get_replayed();
    CHECK(driver_reads == (on ? 2 : 128));
    if (!on) CHECK(completed_seen.load() == 0);   // (off: nothing kept either)
    CHECK(on == (want[0] == '1'));
    std::printf("%d\n", (int)on);
    return 0;
}

int main(int argc, char** argv) {
    CHECK(argc >= 2);
    if (!std::strcmp(argv[1], "cache")) return cache_case();
    if (!std::strcmp(argv[1], "lost")) return lost_case();
    if (!std::strcmp(argv[1], "reclaim")) return reclaim_case();
    if (!std::strcmp(argv[1], "switch") && argc == 3) return switch_case(argv[2]);
    return 2;
}
"""
# (unset: on; empty, 0, off or no: off; any other value: on)
CASES = ((None, 1), ("", 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0), ("no", 0))
HOST_DECLS = ("typedef struct { uint64_t magic, bytes, cls; } copy_prefix;",
              "typedef struct { copy_prefix *p; uint64_t after; } dead_copy;",
              "static dead_copy *dead;", "static size_t ndead, cap_dead;", "static uint64_t dead_first = UINT64_MAX;",
              "static uint64_t dead_bytes, dead_peak, free_passes, free_ns, free_max_ns;")


def compiler(given):
    """--cxx, else $CXX, else the configured llvm-mingw's clang++ (LONGSHOT_MINGW, on Windows only: run_all.py sets it to the
    clone's folder; on Linux it is a cross toolchain for Windows), else clang++, g++ or c++ on PATH"""
    for c in (given, os.environ.get("CXX")):
        if c:
            return shutil.which(c) or c
    mingw = os.environ.get("LONGSHOT_MINGW", "") if os.name == "nt" else ""
    if mingw and os.path.isfile(os.path.join(mingw, "bin", "clang++.exe")):
        return os.path.join(mingw, "bin", "clang++.exe")
    for n in ("clang++", "g++", "c++"):
        if shutil.which(n):
            return shutil.which(n)
    raise SystemExit("test_replayed_cache: no C++ compiler (pass --cxx or set CXX)")


def line_of(text, start, where):
    """The one line of text that starts with start (a declaration the fixture takes as the source has it)"""
    found = [ln for ln in text.splitlines() if ln.startswith(start)]
    if len(found) != 1:
        raise SystemExit("FAIL: %r is not one line of %s" % (start, where))
    return found[0]


def fixture_source():
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    host = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    # (the cache's atomics, as the source declares them: completed_seen, and the switch's value where it is kept apart)
    decls = re.findall(r"^std::atomic<[^>]+> (?:completed_seen|replayed_cache)\{[^}]*\};$", replay, re.M)
    if not any("completed_seen" in d for d in decls):
        raise SystemExit("FAIL: completed_seen, the timeline as last read, is gone from vk_replay.cpp")
    host_part = "\n".join(line_of(host, d, "host/nvn_native.c") for d in HOST_DECLS)
    host_part += "\n" + block(host, "static void free_dead_copies(void) {") + "\n"
    host_part += block(host, "static void dead_copy_add(copy_prefix *p, uint64_t after) {") + "\n"
    return (FIXTURE.replace("/* DECLS */", "\n".join(decls))
            .replace("/* SWITCH */", block(replay, "bool replayed_cache_on() {"))
            .replace("/* COMPLETED */", block(replay, "uint64_t completed() {"))
            .replace("/* REPLAYED */", block(replay, "uint64_t get_replayed() {"))
            .replace("/* HOST */", host_part))


def run(exe, args, value=None):
    """The fixture in a fresh process, RX_VK_REPLAYED_CACHE unset or set to value in its environment"""
    env = {k: v for k, v in os.environ.items() if k.upper() != NAME}
    if value is not None:
        env[NAME] = value
    return subprocess.run([str(exe)] + args, env=env, capture_output=True, text=True, timeout=30)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    cxx = compiler(a.cxx)
    fails = []
    with tempfile.TemporaryDirectory(prefix="replayed-cache-") as temp:
        src, exe = Path(temp) / "replayed_cache.cpp", Path(temp) / "replayed_cache.exe"
        src.write_text(fixture_source(), encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(src), "-o", str(exe)],
                       check=True)
        for case in ("cache", "reclaim"):
            r = run(exe, [case])
            print(r.stdout, end="")
            if r.returncode:
                fails.append("%s: %s" % (case, (r.stderr or "exit %d" % r.returncode).strip()))
        r = run(exe, ["lost"])
        if r.returncode == 7 and r.stdout.strip() == "device_lost":
            print("PASS: a read that comes back VK_ERROR_DEVICE_LOST goes to device_lost()")
        else:
            fails.append("lost: %s" % (r.stderr or "exit %d" % r.returncode).strip())
        for value, want in CASES:
            for _ in range(2):   # (a repeat, each a fresh process)
                r = run(exe, ["switch", str(want)], value)
                if r.returncode or r.stdout.split() != [str(want)]:
                    fails.append("%s=%r: %s (want %s, read once, at the renderer's start)"
                                 % (NAME, value, (r.stderr or r.stdout).strip(), "on" if want else "off"))
                    break
        if not fails:
            print("PASS: %s read once at the start: %s" % (NAME, ", ".join("unset" if v is None else repr(v) for v, _ in CASES)))
    if fails:
        raise SystemExit("FAIL: %s\n  %s" % (NAME, "\n  ".join(fails)))
    print("PASS: %s" % NAME)


if __name__ == "__main__":
    main()
