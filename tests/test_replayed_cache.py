"""RX_VK_REPLAYED_CACHE (gpu/vk/vk_replay.cpp get_replayed, completed): the host's question how far the replay is, asked under
its recordings' lock at every nvnCommandBufferAddControlMemory (host/nvn_native.c free_dead_copies), answered from the
timeline as it was last read instead of a call into the driver each time. No game or GPU required.

Cuts the real completed(), replayed_cache_on() and get_replayed() out of vk_replay.cpp and runs them against a stand-in
driver:

  - completed() keeps the highest value it read (a lower one read later does not lower it);
  - with the switch on, 63 of every 64 answers come from that value with no driver call, and every 64th reads the driver;
  - while the bench holds the answer (replayed_hold) the driver is read at every call, and the answer is the lower of the two;
  - RX_VK_REPLAYED_CACHE=0: the driver is read at every call, as before.

python -I -B tests/test_replayed_cache.py [--cxx g++]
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

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
using VkSemaphore = int;
using VkResult = int;
struct { int device = 0; } dev;
VkSemaphore timeline = 1;
uint64_t gpu_value = 0;
int driver_reads = 0;
VkResult vkGetSemaphoreCounterValue(int, VkSemaphore, uint64_t* v) { driver_reads++; *v = gpu_value; return 0; }
std::atomic<uint64_t> replayed_hold{0};
int flush_polls = 0;
void queue_flush_poll() { flush_polls++; }
bool switch_on = true;
bool env_on_or(const char* name, int) { CHECK(!std::strcmp(name, "RX_VK_REPLAYED_CACHE")); return switch_on; }
void logf(const char*, ...) {}
/* COMPLETED */
/* SWITCH */
/* REPLAYED */
int main() {
    // completed() keeps the highest value read: the driver's lower one later does not lower it
    gpu_value = 10;
    CHECK(completed() == 10 && completed_seen.load() == 10);
    gpu_value = 7;
    CHECK(completed() == 7 && completed_seen.load() == 10);
    gpu_value = 20;
    CHECK(completed() == 20 && completed_seen.load() == 20);
    // the switch on: the first call of each 64 reads the driver, the other 63 answer from the value as last read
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
    std::printf("PASS: the host's answer comes from the timeline as last read, the driver asked every 64th call\n");
    return 0;
}
"""

OFF_MAIN = r"""
int main() {
    switch_on = false;
    gpu_value = 5;
    for (int i = 0; i < 10; i++) CHECK(get_replayed() == 5);
    CHECK(driver_reads == 10);
    std::printf("PASS: RX_VK_REPLAYED_CACHE=0 asks the driver at every call\n");
    return 0;
}
"""


def compiled(cxx, name, source):
    with tempfile.TemporaryDirectory(prefix="replayed-cache-") as temp:
        src = Path(temp) / (name + ".cpp")
        exe = Path(temp) / (name + ".exe")   # (the name llvm-mingw writes on Windows; any name runs on Linux)
        src.write_text(source, encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], text=True, capture_output=True, timeout=30)
        print(r.stdout, end="")
        if r.returncode:
            raise SystemExit(r.stderr or "FAIL: " + name)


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
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    a.cxx = a.cxx or default_cxx()
    check_switch_read(a.cxx, "gpu/vk/vk_replay.cpp", "bool replayed_cache_on() {", "replayed_cache_on()", "RX_VK_REPLAYED_CACHE", KILL_ON)
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    seen = "std::atomic<uint64_t> completed_seen{0};\n"
    if seen not in replay:
        raise SystemExit("FAIL: completed_seen, the timeline as last read, is gone from vk_replay.cpp")
    source = (FIXTURE.replace("/* COMPLETED */", seen + block(replay, "uint64_t completed() {"))
              .replace("/* SWITCH */", block(replay, "bool replayed_cache_on() {"))
              .replace("/* REPLAYED */", block(replay, "uint64_t get_replayed() {")))
    compiled(a.cxx, "replayed_cache", source)
    off = source[:source.index("int main() {")] + OFF_MAIN
    compiled(a.cxx, "replayed_cache_off", off)
    print("PASS: RX_VK_REPLAYED_CACHE")


if __name__ == "__main__":
    main()
