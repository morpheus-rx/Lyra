"""RX_VK_SYNC_WATCH_EVENT (gpu/vk/vk_replay.cpp sync_watch, sync_watch_kick, update_blocked, event_signal_queued): the watch of
queues stopped at an event wait (the replay on the submitting thread) sleeps until there is something for it, instead of
waking every millisecond for the whole run. No game or GPU required.

Runs the real sync_watch, cut from vk_replay.cpp with its kick, its tests and hold_gpu.h's rule, on a thread of its own
against stand-ins for the order's state (a look is schedule(); a drain lets every queue on):

  - nothing stopped: no millisecond sleeps and no look;
  - a queue stopped: no look before RX_VK_HOLD_MS, then one look and the drain the rule asks for;
  - a CPU signal while a queue is stopped: a look at once, long before RX_VK_HOLD_MS;
  - a queue stopped at an event whose value is guest memory's: looked at every millisecond, as before;
  - RX_VK_SYNC_WATCH_EVENT=0: a millisecond sleep a turn, as before.

Then reads the source: update_blocked stores when the queues stopped and how many before it kicks the watch, and a CPU
signal is counted, then a full fence, then blocked_n read (else a queue that stops then and the signal miss each other).

python -I -B tests/test_sync_watch_event.py [--cxx g++]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, between   # noqa: E402
import srccut   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
#include "hold_gpu.h"
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::_Exit(1); } } while (0)
namespace mkwvk {
int GetCurrentThread() { return 0; }
void SetThreadDescription(int, const wchar_t*) {}
std::atomic<int> sleeps{0};
void Sleep(int ms) { sleeps++; std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
bool switch_on = true;
bool env_on_or(const char* name, int) { CHECK(!std::strcmp(name, "RX_VK_SYNC_WATCH_EVENT")); return switch_on; }
template <class... T> void logf(const char*, T...) {}
std::atomic<int> hold{60};
int hold_ms() { return hold; }
std::mutex sync_order_mu;
std::atomic<int> blocked_n{0};
std::chrono::steady_clock::time_point blocked_since;
std::atomic<uint64_t> ev_cpu_signals{0}, ev_cpu_settled{0};
std::atomic<bool> ev_wait_in_memory{false};
std::atomic<int> looks{0}, drains{0};
void burst_begin(uint64_t) {}
void schedule() { looks++; ev_cpu_settled.store(ev_cpu_signals.load()); }   // (a look: the CPU's signals settled)
void burst_end() {}
void drain(int) { drains++; blocked_n = 0; ev_wait_in_memory = false; }
/* KICK */
void update_blocked() {}   // (the watch's own calls: the stand-ins above set the state)
/// a queue stops, as update_blocked says it (stores, then the kick)
void stop(bool in_memory = false) {
    std::lock_guard lk(sync_order_mu);
    blocked_since = std::chrono::steady_clock::now();
    blocked_since_ns.store(std::chrono::duration_cast<std::chrono::nanoseconds>(blocked_since.time_since_epoch()).count());
    ev_wait_in_memory = in_memory;
    blocked_n = 1;
    sync_watch_kick();
}
/// the CPU signals an event, as event_signal_queued does
void signal() {
    ev_cpu_signals.fetch_add(1);
    std::atomic_thread_fence(std::memory_order_seq_cst);
    if (blocked_n.load()) sync_watch_kick();
}
/* WATCH */
int64_t ms_since(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t).count();
}
bool until(int ms, bool (*f)()) {
    const auto t0 = std::chrono::steady_clock::now();
    while (!f()) {
        if (ms_since(t0) > ms) return false;
        std::this_thread::sleep_for(std::chrono::microseconds(200));
    }
    return true;
}
}  // namespace mkwvk
using namespace mkwvk;
int main() {
    /* MAIN */
    std::fflush(stdout);
    std::_Exit(0);   // (the watch runs for good)
}
"""

ON = r"""
    std::thread(sync_watch).detach();
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    CHECK(sleeps == 0 && looks == 0);   // (nothing stopped: asleep)
    // a queue stops: nothing before hold_ms, then the rule's drain
    hold = 200;
    const auto t0 = std::chrono::steady_clock::now();
    stop();
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    CHECK(looks == 0);
    CHECK(until(2000, [] { return drains.load() == 1; }));
    CHECK(ms_since(t0) >= 190 && looks == 1);
    // a CPU signal while a queue is stopped: looked at at once, long before hold_ms
    hold = 5000;
    stop();
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    const int before = looks;
    const auto t1 = std::chrono::steady_clock::now();
    signal();
    CHECK(until(1000, [] { return looks.load() > 1; }));
    CHECK(ms_since(t1) < 500 && looks == before + 1 && drains == 1);
    // stopped at an event in guest memory: every millisecond
    drain(0), drains = 1;
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    const int at = looks;
    stop(true);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    CHECK(looks - at >= 5 && drains == 1);   // (a millisecond's sleep is up to a timer tick on Windows)
    std::printf("PASS: the watch sleeps until a queue stops, then until hold_ms or a CPU signal\n");
"""

OFF = r"""
    switch_on = false;
    std::thread(sync_watch).detach();
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    CHECK(sleeps >= 5 && looks == 0);
    std::printf("PASS: RX_VK_SYNC_WATCH_EVENT=0 wakes every millisecond\n");
"""


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


def compiled(cxx, name, source):
    with tempfile.TemporaryDirectory(prefix="sync-watch-event-") as temp:
        src = Path(temp) / (name + ".cpp")
        exe = Path(temp) / (name + ".exe")   # (the name llvm-mingw writes on Windows; any name runs on Linux)
        src.write_text(source, encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-pthread",
                        "-I", str(ROOT / "gpu" / "vk"), str(src), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)], text=True, capture_output=True, timeout=60)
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
    check_switch_read(a.cxx, "gpu/vk/vk_replay.cpp", "bool sync_watch_event_on() {", "sync_watch_event_on()", "RX_VK_SYNC_WATCH_EVENT", KILL_ON)
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")

    kick = block(replay, "bool sync_watch_event_on() {") + "\n" + between(replay, "std::mutex order_watch_mu;", "\nuint64_t done_max = 0")
    watch = ("std::atomic<int> gpu_waiters{0};\n" + between(replay, "std::atomic<int64_t> st_hold_gpu{0}, st_hold_gpu_forced{0};", "\n//")
             + "\n" + block(replay, "bool watch_look_due() {") + "\n" + block(replay, "std::chrono::steady_clock::time_point watch_hold_until() {")
             + "\n" + block(replay, "void sync_watch() {"))
    need("std::atomic<int> gpu_waiters{0};" in replay, "gpu_waiters is no longer an atomic int: update this check's cut")
    base = FIXTURE.replace("/* KICK */", kick).replace("/* WATCH */", watch)
    compiled(a.cxx, "sync_watch_event", base.replace("/* MAIN */", ON))
    compiled(a.cxx, "sync_watch_event_off", base.replace("/* MAIN */", OFF))

    blocked = block(replay, "void update_blocked() {")
    need(blocked.index("blocked_since_ns.store(") < blocked.index("blocked_n = n;") < blocked.index("sync_watch_kick();"),
         "update_blocked must store when the queues stopped and how many before it kicks the watch")
    need("if (n && (!was || (!mem_was && ev_wait_in_memory.load(std::memory_order_acquire)))) sync_watch_kick();" in blocked,
         "update_blocked no longer kicks the watch when a queue stops, or when one stops at an event in guest memory")
    signal = block(replay, "void event_signal_queued(")
    count, fence, read = (signal.index(x) for x in ("ev_cpu_signals.fetch_add", "std::atomic_thread_fence(std::memory_order_seq_cst);",
                                                    "if (blocked_n.load()) sync_watch_kick();"))
    need(count < fence < read < signal.index("return;"), "a CPU signal must be counted, then a full fence, then blocked_n read: "
         "else a queue that stops at that moment and the signal can miss each other")
    need(signal.index("std::lock_guard lk(ev_cpu_mu);") < count < signal.index("}", count) < fence, "the watch is kicked with ev_cpu_mu held")
    print("PASS: RX_VK_SYNC_WATCH_EVENT")


if __name__ == "__main__":
    main()
