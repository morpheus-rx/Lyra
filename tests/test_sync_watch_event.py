"""RX_VK_SYNC_WATCH_EVENT (gpu/vk/vk_replay.cpp sync_watch, sync_watch_kick, update_blocked, event_signal_queued, GpuWaiter):
the watch of queues stopped at an event wait (the replay on the submitting thread) sleeps until there is something for it,
instead of waking every millisecond for the whole run. No game or GPU required.

Compiles the real sync_watch (its kick, its tests and hold_gpu.h's rule), the real update_blocked (what a queue stopping or
going on runs), the real event_signal_queued (a CPU signal, the replay on the submitting thread) and the real GpuWaiter,
cut from vk_replay.cpp, with stand-ins for the order's state (a queue stopped is a QueueRun waiting; a look is schedule();
a drain lets every queue on). Each case runs in a process of its own, RX_VK_HOLD_GPU_MS cleared in its environment:

  - idle: nothing stopped, no millisecond sleeps and no look (once the watch is in its sleep); a queue stopped, no look
    before RX_VK_HOLD_MS, then one look and the drain the rule asks for;
  - signal: a CPU signal while a queue is stopped is looked at at once, long before RX_VK_HOLD_MS;
  - race: a CPU signal and the first queue stopping at the same moment, 100 times: each looked at at once;
  - memory: a second queue stopping at an event whose value is guest memory's while one is already stopped: looked at
    every millisecond from then on, each look after a millisecond's sleep (no spinning);
  - gpu_wait: a wait of the game's for the GPU that begins and ends before RX_VK_HOLD_MS holds the queues RX_VK_HOLD_MS past
    its end, as the millisecond looks did;
  - restop: queues that go on and stop anew before the first deadline are looked at at the new one, not the old;
  - overflow: RX_VK_HOLD_MS at INT_MAX is a deadline far away, not one in the past (built with -fwrapv);
  - threaded: the watch never started (Threaded rendering): stopping, going on and signalling store and kick nothing;
  - off: RX_VK_SYNC_WATCH_EVENT off: a millisecond sleep a turn, as before, and nothing stored or kicked.

Then the switch's read (unset: on; empty, 0, off, false, no: off; 1, on, 2: on; read once), and that the submit stores whether
the watch is event-driven before it starts the watch's thread.

python -I -B tests/test_sync_watch_event.py [--cxx g++]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from compiler_command import compiler_command, parse_compiler   # noqa: E402
from srccut import block, between   # noqa: E402
import srccut   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <chrono>
#include <climits>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>
#include "hold_gpu.h"
static std::atomic<int> failures{0};
#define EXPECT(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); failures++; } } while (0)
// (what the fix adds, for this check to build on the source before it too: the source's own, where it has them, hide these)
namespace before_fix {
std::atomic<bool> order_watch_on{false};
std::atomic<int64_t> st_watch_waits[3], st_watch_looks{0}, st_watch_kicks{0};
}
namespace mkwvk {
using namespace before_fix;
int GetCurrentThread() { return 0; }
void SetThreadDescription(int, const wchar_t*) {}
std::atomic<int> sleeps{0};
void Sleep(int ms) { sleeps++; std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
bool switch_on = true;
bool env_on_or(const char* name, int) { EXPECT(!std::strcmp(name, "RX_VK_SYNC_WATCH_EVENT")); return switch_on; }
template <class... T> void logf(const char*, T...) {}
std::atomic<int> hold{60};
int hold_ms() { return hold; }
std::mutex sync_order_mu;
std::atomic<int> blocked_n{0};
std::chrono::steady_clock::time_point blocked_since;
std::atomic<uint64_t> ev_cpu_signals{0}, ev_cpu_settled{0};
std::atomic<bool> ev_wait_in_memory{false};
// (the order's stand-ins: a look, a drain)
using Clock = std::chrono::steady_clock;
std::atomic<int> looks{0}, drains{0};
std::atomic<int64_t> look_ns[4096], drain_ns{0};
int64_t ns_now() { return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count(); }
void burst_begin(uint64_t) {}
void schedule() {   // (a look: the CPU's signals settled)
    look_ns[looks.load() & 4095] = ns_now();
    looks++;
    ev_cpu_settled.store(ev_cpu_signals.load());
}
void burst_end() {}
struct QueueRun {
    bool waiting = false, mem = false;   // (stopped; at an event whose value is guest memory's)
    bool blocked() const { return waiting; }
};
std::unordered_map<uint64_t, QueueRun> qruns;
void drain(int) {
    drains++, drain_ns = ns_now();
    for (auto& [queue, q] : qruns) q.waiting = false;
}
bool waits_on_memory_event() {
    for (const auto& [queue, q] : qruns)
        if (q.waiting && q.mem) return true;
    return false;
}
struct nvn_tex {};
struct nvn_prog {};
std::mutex held_mu;
std::vector<nvn_tex> held_tex_releases;
std::vector<nvn_prog> held_prog_releases;
void do_texture_released(const nvn_tex*) {}
void do_program_released(const nvn_prog*) {}
// (event_signal_queued's: the replay on the submitting thread; the job half is never taken)
bool async_on() { return false; }
std::mutex ev_cpu_mu;
std::vector<std::pair<uint64_t, uint32_t>> ev_cpu_pending;
std::unordered_map<uint64_t, uint64_t> ev_cpu_captures;
std::atomic<bool> ev_cpu_any{false};
uint64_t memory_captures_begun() { return 0; }
enum { JOB_EVENT_SIGNAL = 1 };
struct Job {
    explicit Job(int k) : kind(k) {}
    int kind;
    uint64_t ev_gpu = 0, cap_seq = 0, queue = 0;
    uint32_t ev_value = 0;
    int id = 0;
};
std::mutex submit_order_mu;
bool bh_signal_meets(uint64_t, uint32_t) { return false; }
void memory_capture_submit() {}
uint64_t memory_check_capture_seq() { return 0; }
std::atomic<uint64_t> q_values{0};
struct { std::atomic<int64_t> sig_caps{0}; } bh_st;
void enqueue(Job&&) {}
std::condition_variable bh_signal_cv;
/* KICK */
/* UPDATE_BLOCKED */
/* WATCH */
/* GPU_WAITER */;
/* SIGNAL */
// ---- the cases' ways in: as the submit starts the watch, and as a queue stops and goes on (sync_order_mu held) ----
void start_watch() {
    order_watch_on.store(sync_watch_event_on(), std::memory_order_release);
    std::thread(sync_watch).detach();
}
void stop(uint64_t queue, bool mem = false) {
    std::lock_guard lk(sync_order_mu);
    qruns[queue].waiting = true, qruns[queue].mem = mem;
    update_blocked();
}
void go(uint64_t queue) {
    std::lock_guard lk(sync_order_mu);
    qruns[queue].waiting = false;
    update_blocked();
}
void signal() { event_signal_queued(0x100, 1); }
double ms_since(Clock::time_point t) { return std::chrono::duration<double, std::milli>(Clock::now() - t).count(); }
double ms_between(int64_t a_ns, int64_t b_ns) { return (b_ns - a_ns) / 1e6; }
int64_t ns_of(Clock::time_point t) { return std::chrono::duration_cast<std::chrono::nanoseconds>(t.time_since_epoch()).count(); }
template <class F> bool until(int ms, F f) {
    const auto t0 = Clock::now();
    while (!f()) {
        if (ms_since(t0) > ms) return false;
        std::this_thread::sleep_for(std::chrono::microseconds(200));
    }
    return true;
}
// (the watch in its sleep with nothing stopped, or in its timed one: its own counts, so a late thread cannot pass a check
// without the path it names)
void asleep_idle(int64_t n = 1) { EXPECT(until(2000, [n] { return st_watch_waits[0].load() >= n; })); }
void asleep_timed(int64_t n = 1) { EXPECT(until(2000, [n] { return st_watch_waits[1].load() >= n; })); }
void sleep_to(Clock::time_point t) { std::this_thread::sleep_until(t); }
}  // namespace mkwvk
using namespace mkwvk;
int main(int argc, char** argv) {
    const std::string c = argc > 1 ? argv[1] : "";
    if (c == "idle") {
        start_watch();
        asleep_idle();
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        EXPECT(sleeps == 0 && looks == 0);   // (nothing stopped: asleep)
        hold = 200;
        const auto t0 = Clock::now();
        stop(1);
        asleep_timed();
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        EXPECT(looks == 0);
        EXPECT(until(2000, [] { return drains.load() == 1; }));
        EXPECT(ms_between(ns_of(t0), drain_ns) >= 199 && looks == 1);
        EXPECT(mkwvk::st_watch_kicks.load() == 1);
    } else if (c == "signal") {
        hold = 5000;
        start_watch();
        asleep_idle();
        stop(1);
        asleep_timed();
        const int before = looks;
        const auto t1 = Clock::now();
        signal();
        EXPECT(until(1000, [before] { return looks.load() > before; }));
        EXPECT(ms_since(t1) < 500 && looks == before + 1 && drains == 0);
    } else if (c == "race") {   // (the CPU's signal and the first queue stopping at once: one of the two sees the other)
        hold = 5000;
        start_watch();
        asleep_idle();
        for (int i = 0; i < 100; i++) {
            const int before = looks;
            std::atomic<int> ready{0};
            std::thread a([&] { ready++; while (ready.load() < 2) {} signal(); });
            std::thread b([&] { ready++; while (ready.load() < 2) {} stop(1); });
            a.join(), b.join();
            EXPECT(until(1000, [before] { return looks.load() > before; }));
            go(1);
            if (failures) break;
        }
        EXPECT(drains == 0);
    } else if (c == "memory") {   // (one queue stopped at a stream event, then another at one in guest memory)
        hold = 5000;
        start_watch();
        asleep_idle();
        stop(1);
        asleep_timed();
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
        EXPECT(looks == 0);
        const int at = looks, s0 = sleeps;
        stop(2, true);
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        const int n = looks - at, slept = sleeps - s0;
        EXPECT(n >= 5 && drains == 0);   // (a millisecond's sleep is up to a timer tick on Windows)
        EXPECT(slept >= n - 1);          // (each look after the first follows a millisecond's sleep: no spinning)
        double least = 1e9;
        for (int i = at + 1; i < at + n && i - at < 4000; i++) least = std::min(least, ms_between(look_ns[(i - 1) & 4095], look_ns[i & 4095]));
        EXPECT(least >= 0.9);
    } else if (c == "gpu_wait") {   // (a wait for the GPU begun and ended between two looks, before the first deadline)
        hold = 200;
        start_watch();
        asleep_idle();
        const auto t0 = Clock::now();
        stop(1);
        asleep_timed();
        sleep_to(t0 + std::chrono::milliseconds(20));
        int64_t ended;
        {
            GpuWaiter w(true);
            sleep_to(t0 + std::chrono::milliseconds(150));
            ended = ns_now();
        }
        sleep_to(t0 + std::chrono::milliseconds(280));
        EXPECT(drains == 0);   // (held: the wait ended less than hold_ms ago)
        EXPECT(until(2000, [] { return drains.load() == 1; }));
        EXPECT(ms_between(ended, drain_ns) >= 199);
    } else if (c == "restop") {   // (going on at 100 ms, stopping anew at 110: the deadline is 110 + hold_ms, not 0 + hold_ms)
        hold = 200;
        start_watch();
        asleep_idle();
        const auto t0 = Clock::now();
        stop(1);
        asleep_timed();
        sleep_to(t0 + std::chrono::milliseconds(100));
        go(1);
        sleep_to(t0 + std::chrono::milliseconds(110));
        const auto t1 = Clock::now();
        stop(2);
        sleep_to(t0 + std::chrono::milliseconds(260));
        EXPECT(looks == 0);
        EXPECT(until(2000, [] { return drains.load() == 1; }));
        EXPECT(ms_between(ns_of(t1), drain_ns) >= 199 && looks == 1);
    } else if (c == "overflow") {   // (RX_VK_HOLD_MS=2147483647)
        hold = INT_MAX;
        start_watch();
        asleep_idle();
        stop(1);
        asleep_timed();
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        EXPECT(looks == 0 && drains == 0);
    } else if (c == "threaded") {   // (the watch never started: Threaded rendering's job loop calls update_blocked too)
        for (int i = 0; i < 50; i++) stop(1), signal(), go(1);
        stop(1, true), stop(2), signal();
        EXPECT(mkwvk::st_watch_kicks.load() == 0 && blocked_since_ns.load() == 0);
    } else if (c == "off") {
        switch_on = false;
        start_watch();
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        EXPECT(sleeps >= 5 && looks == 0);
        hold = 5000;
        stop(1), signal(), stop(2, true);
        EXPECT(mkwvk::st_watch_kicks.load() == 0 && blocked_since_ns.load() == 0);
    } else {
        std::fprintf(stderr, "no such case: %s\n", c.c_str());
        failures++;
    }
    if (!failures) std::printf("PASS %s\n", c.c_str());
    std::fflush(stdout), std::fflush(stderr);
    std::_Exit(failures ? 1 : 0);   // (the watch runs for good)
}
"""

CASES = ("idle", "signal", "race", "memory", "gpu_wait", "restop", "overflow", "threaded", "off")


def default_cxx():
    """The C++ compiler with no --cxx, as run_all.py finds it for the suite: CXX (a command, flags allowed), then clang++, g++
    or c++ on PATH"""
    return compiler_command("CXX", "clang++", "g++", "c++")


def child_env():
    """The case's environment: the hold switches the real sync_watch and its stand-ins could read cleared"""
    drop = {"RX_VK_HOLD_GPU_MS", "RX_VK_HOLD_MS", "RX_VK_SYNC_WATCH_EVENT"}
    return {k: v for k, v in os.environ.items() if k.upper() not in drop}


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
# (unset: on; empty, 0, off, false, no: off; 1, on and any other value (2): on)
KILL_ON = ((None, 1), ("", 0), ("0", 0), ("off", 0), ("false", 0), ("no", 0), ("1", 1), ("on", 1), ("2", 1))


def check_switch_read(cxx, source, marker, call, name, cases, stubs=""):
    """The switch as the source reads it (cut with srccut), each case in a fresh process with the variable unset or set in
    the child's environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    fn = srccut.block((ROOT / source).read_text(encoding="utf-8"), marker)
    with tempfile.TemporaryDirectory(prefix="switch-") as tmp:
        cpp, exe = Path(tmp) / "switch.cpp", Path(tmp) / "switch.exe"
        cpp.write_text(SWITCH_MAIN.replace("@STUBS@", stubs).replace("@FN@", fn).replace("@CALL@", call), encoding="utf-8")
        subprocess.run([*cxx, "-std=c++20", "-I", str(ROOT), str(cpp), "-o", str(exe)], check=True)
        for value, want in cases:
            env = {k: v for k, v in os.environ.items() if k.upper() != name}
            if value is not None:
                env[name] = value
            for _ in range(2):
                out = subprocess.run([str(exe), name, "0" if want else "1"], env=env, capture_output=True, text=True,
                                     check=True).stdout.split()
                if out != [str(want), str(want)]:
                    raise SystemExit("%s=%r: read %s, want %d at both reads (fresh process, read once)" % (name, value, out, want))
    print("PASS: %s read once: %s" % (name, ", ".join("unset" if v is None else repr(v) for v, _ in cases)))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    cxx = parse_compiler(a.cxx) if a.cxx else default_cxx()
    if not cxx or not cxx[0]:
        raise SystemExit("no C++ compiler: give --cxx, set CXX or put clang++, g++ or c++ on PATH")
    failed = []   # (every part runs, and each failure is named)

    def part(name, run):
        try:
            run()
        except (SystemExit, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            print("FAIL %s: %s" % (name, e), file=sys.stderr)
            failed.append(name)

    part("switch", lambda: check_switch_read(cxx, "gpu/vk/vk_replay.cpp", "bool sync_watch_event_on() {", "sync_watch_event_on()",
                                             "RX_VK_SYNC_WATCH_EVENT", KILL_ON))
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    where = "gpu/vk/vk_replay.cpp"
    fixture = (FIXTURE.replace("/* KICK */", between(replay, "bool sync_watch_event_on() {", "\nuint64_t done_max = 0", where))
               .replace("/* UPDATE_BLOCKED */", block(replay, "void update_blocked() {", where))
               .replace("/* WATCH */", between(replay, "std::atomic<int> gpu_waiters{0};", "void sync_watch() {", where)
                        + block(replay, "void sync_watch() {", where))
               .replace("/* GPU_WAITER */", block(replay, "struct GpuWaiter {", where))
               .replace("/* SIGNAL */", block(replay, "void event_signal_queued(uint64_t gpu, uint32_t value) {", where)))

    def started_after_flag():
        submit = between(replay, "static std::once_flag watch;", "std::vector<uint64_t> h(handles", where)
        if not ("order_watch_on.store(" in submit and submit.index("order_watch_on.store(") < submit.index("std::thread(sync_watch)")):
            raise SystemExit("the submit must store order_watch_on before it starts the watch's thread (sync_watch reads it once)")
        print("PASS: the submit stores whether the watch is event-driven before it starts the watch")

    part("watch start", started_after_flag)
    with tempfile.TemporaryDirectory(prefix="sync-watch-event-") as temp:
        src = Path(temp) / "sync_watch_event.cpp"
        exe = Path(temp) / "sync_watch_event.exe"   # (the name llvm-mingw writes on Windows; any name runs on Linux)
        src.write_text(fixture, encoding="utf-8")
        # (-fwrapv: a signed overflow in the deadline wraps, as it would in practice, rather than being anything at all)
        part("compile", lambda: subprocess.run([*cxx, "-std=c++20", "-O1", "-fwrapv", "-Wall", "-Wextra", "-Werror",
                                                "-Wno-unused-function", "-pthread", "-I", str(ROOT / "gpu" / "vk"), str(src),
                                                "-o", str(exe)], check=True))
        if "compile" not in failed:
            for case in CASES:
                def run(case=case):
                    r = subprocess.run([str(exe), case], env=child_env(), text=True, capture_output=True, timeout=60)
                    print(r.stdout, end="")
                    if r.returncode:
                        raise SystemExit(r.stderr.strip() or "exit %d" % r.returncode)
                part(case, run)
    if failed:
        raise SystemExit("FAIL: " + ", ".join(failed))
    print("PASS: RX_VK_SYNC_WATCH_EVENT")


if __name__ == "__main__":
    main()
