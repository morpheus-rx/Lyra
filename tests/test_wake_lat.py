"""HOS_WAKE_LAT's buckets, on host/nn_os_sync.c's own event_wait, queue_get (and the queue_get_impl it calls) and
wake_lat_note: an event wait that wakes to a clear event and sleeps again counts in "after sleeping" and in "of them more
than once"; a single sleep only in "after sleeping"; a wait that times out (after a clear wake and a second sleep) in
nothing; a message queue receive that slept in "after sleeping" (the shared denominator) and never in "more than once",
and it calls none of the presentation observer's hooks (only the one ReceiveLightMessageQueue caller nvn_native.c
watches does). Rows are keyed by the thread's id and keep a copy of its name: a thread that ends, its HosThread then
reused by another thread, keeps its own row and name.

The waits run on real threads; the condition variable only wakes for a notify (no spurious wakes), a timed sleep runs out
only when the check says so, and a clock of the fixture's own moves on such a sleep and when the check asks for the 5 s
report. The check counts the sleeps it expects from the start of each case, so a slow or descheduled thread changes no
step.
Run: python -I -B tests/test_wake_lat.py [--cxx COMPILER] (else $CXX, else LONGSHOT_MINGW's clang++, else c++ on PATH)."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
ROOT = Path(__file__).resolve().parents[1]


def compiler(given):
    """--cxx, then $CXX, then the configured llvm-mingw's clang++ (LONGSHOT_MINGW), then a C++ compiler on PATH"""
    for c in (given, os.environ.get("CXX")):
        if c:
            return shutil.which(c) or (c if os.path.isfile(c) else None)
    mingw = os.environ.get("LONGSHOT_MINGW")
    if mingw:
        c = os.path.join(mingw, "bin", "clang++.exe" if os.name == "nt" else "clang++")
        if os.path.isfile(c):
            return c
    for n in ("c++", "clang++", "g++"):
        if shutil.which(n):
            return shutil.which(n)
    return None


HARNESS = r"""
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
typedef std::mutex SRWLOCK;
#define SRWLOCK_INIT {}
typedef unsigned DWORD;
constexpr DWORD INFINITE = UINT_MAX;
struct Cv { std::condition_variable_any cv; std::atomic<uint64_t> gen{0}; int expired = 0; };
struct Obj {
    uint64_t key{}; int signaled{}, autoclear{}, mwait{}; int64_t sig_ns{};
    int qlen{}, qcap{}, qhead{}; uint64_t *q{}; unsigned life{};
    std::mutex lk; Cv cv;
};
struct HosThread { uint64_t id; char name[48]; };
thread_local HosThread *cur;
HosThread *hos_self() { return cur; }
uint64_t hos_thread_id(HosThread *t) { return t->id; }
const char *hos_thread_name(HosThread *t) { return t->name; }
void hos_thread_name_copy(HosThread *t, char *out, size_t n) { std::snprintf(out, n, "%s", t->name); }
std::atomic<int64_t> clock_ns{1000000000000};
int64_t hos_now_ns() { return clock_ns.load(); }
std::mutex log_lk;
std::vector<std::string> lines;
void hos_log(const char *f, ...) {
    char b[512]; va_list a; va_start(a, f); std::vsnprintf(b, sizeof b, f, a); va_end(a);
    std::lock_guard<std::mutex> g(log_lk); lines.push_back(b);
}
#define HOS_CHAIN(...) ((void)0)
int hos_chain_on = 0;
enum { HOS_CHAIN_WAIT, HOS_CHAIN_WOKE, HOS_CHAIN_SIGNAL };
void hos_chain_note(int, uint64_t, int) {}
void AcquireSRWLockExclusive(std::mutex *m) { m->lock(); }
void ReleaseSRWLockExclusive(std::mutex *m) { m->unlock(); }
std::atomic<int> sleeps{};   // sleeps begun, every thread (counted with the object's lock held)
void WakeConditionVariable(Cv *c) { c->gen++; c->cv.notify_all(); }   // (called with the object's lock held)
void WakeAllConditionVariable(Cv *c) { c->gen++; c->cv.notify_all(); }
void poke_multiwait(Obj *) {}
int wake_lat_on() { return 1; }
void spin_until_set(Obj *, volatile int *) {}
void queue_trace(Obj *, uint64_t, const char *) {}
std::atomic<int> observed{};   // (the presentation observer's hooks: a plain receive calls none)
void nvn_detached_present_wait(const int *, std::mutex *, const unsigned *) { ++observed; }
void nvn_detached_present_received(std::mutex *, unsigned) { ++observed; }
// Wakes only for a notify; a timed sleep also when the check runs it out (expire), which moves the fixture's clock on by
// its length
void hos_cv_sleep(Cv *c, std::mutex *m, DWORD ms) {
    const uint64_t gen = c->gen;
    ++sleeps;
    c->cv.wait(*m, [&] { return c->gen != gen || (ms != INFINITE && c->expired); });
    if (c->gen == gen) c->expired = 0, clock_ns += (int64_t)ms * 1000000;
}
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %s\n", #x); for (auto &l : lines) std::fprintf(stderr, "  %s\n", l.c_str()); std::exit(1); } } while (0)
"""

CASES = r"""
static int want;   // the sleeps begun so far, as the check expects them
static void step() { ++want; while (sleeps.load() < want) std::this_thread::yield(); }   // until the next sleep has begun
static void expire(Obj &e) { std::lock_guard<std::mutex> g(e.lk); e.cv.expired = 1; e.cv.cv.notify_all(); }
// a clear wake: the waiter's sleep ends with the event still clear (a signal another waiter took first, or a wake with no
// signal for it); it checks, finds nothing and sleeps again
static void clear_wake(Obj &e) { std::lock_guard<std::mutex> g(e.lk); WakeAllConditionVariable(&e.cv); }
static bool row(const char *want) {
    for (auto &l : lines) if (l == want) return true;
    return false;
}
int main() {
    HosThread tm{0x51, "Main"}, ta{0x52, "Again"}, tb{0x53, "Once"}, tc{0x54, "TimedOut"}, td{0x55, "Queue"};
    cur = &tm;
    Obj e; e.autoclear = 1;
    event_signal(&e); CHECK(event_wait(&e, 0, 0));   // (the first note ever reports at once and empties the table)
    lines.clear();
    // Again: 101 waits that woke to a clear event and slept again, then one single sleep
    want = sleeps.load();   // (no thread of the case runs yet)
    std::thread a([&] {
        cur = &ta;
        for (int i = 0; i < 102; ++i) CHECK(event_wait(&e, -1, 0));
    });
    for (int i = 0; i < 101; ++i) { step(); clear_wake(e); step(); event_signal(&e); }
    step(); event_signal(&e);
    a.join();
    // Once (the control): 101 single sleeps
    want = sleeps.load();   // (no thread of the case runs yet)
    std::thread b([&] {
        cur = &tb;
        for (int i = 0; i < 101; ++i) CHECK(event_wait(&e, -1, 0));
    });
    for (int i = 0; i < 101; ++i) { step(); event_signal(&e); }
    b.join();
    // TimedOut: a timed wait woken to a clear event that sleeps again and runs out counts nothing; then 101 single sleeps
    want = sleeps.load();   // (no thread of the case runs yet)
    std::thread c([&] {
        cur = &tc;
        CHECK(!event_wait(&e, 50000000, 0));
        for (int i = 0; i < 101; ++i) CHECK(event_wait(&e, -1, 0));
    });
    step(); clear_wake(e); step(); expire(e);
    for (int i = 0; i < 101; ++i) { step(); event_signal(&e); }
    c.join();
    // Queue: 101 message queue receives that slept, then one event wait that slept twice: one row, both in its sleepers
    uint64_t slots[4]; Obj q; q.q = slots; q.qcap = 4;
    want = sleeps.load();   // (no thread of the case runs yet)
    std::thread d([&] {
        cur = &td;
        uint64_t v;
        for (int i = 0; i < 101; ++i) CHECK(queue_get(&q, &v, 1, -1) && v == (uint64_t)i);
        CHECK(event_wait(&e, -1, 0));
    });
    for (int i = 0; i < 101; ++i) { step(); CHECK(queue_put(&q, i, 0, 0)); }
    step(); clear_wake(e); step(); event_signal(&e);
    d.join();
    CHECK(observed.load() == 0);
    // Again's thread has ended; its HosThread is reused by another thread, renamed: 101 single sleeps of its own
    ta.id = 0x56; std::strcpy(ta.name, "Reused");
    want = sleeps.load();   // (no thread of the case runs yet)
    std::thread r([&] {
        cur = &ta;
        for (int i = 0; i < 101; ++i) CHECK(event_wait(&e, -1, 0));
    });
    for (int i = 0; i < 101; ++i) { step(); event_signal(&e); }
    r.join();
    clock_ns += 6000000000;   // the 5 s report, at Main's next note
    event_signal(&e); CHECK(event_wait(&e, 0, 0));
    for (auto &l : lines) std::printf("%s\n", l.c_str());
    // (the latency figures: the fixture's clock stands still while a sleep is met, so every sleeper's is 0)
    CHECK(row("wake: Again: 0 ready, 0 after spinning, 102 after sleeping, 101 of them more than once (signal to running 0.0 us average, 0 us longest)"));
    CHECK(row("wake: Once: 0 ready, 0 after spinning, 101 after sleeping, 0 of them more than once (signal to running 0.0 us average, 0 us longest)"));
    CHECK(row("wake: TimedOut: 0 ready, 0 after spinning, 101 after sleeping, 0 of them more than once (signal to running 0.0 us average, 0 us longest)"));
    CHECK(row("wake: Queue: 0 ready, 0 after spinning, 102 after sleeping, 1 of them more than once (signal to running 0.0 us average, 0 us longest)"));
    CHECK(row("wake: Reused: 0 ready, 0 after spinning, 101 after sleeping, 0 of them more than once (signal to running 0.0 us average, 0 us longest)"));
    CHECK(lines.size() == 5);   // (Main's one ready wait: below the report's 100 sleepers)
    std::printf("wake lat: ok\n");
}
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cxx")
    args = parser.parse_args()
    cxx = compiler(args.cxx)
    if not cxx:
        sys.exit("wake lat: no C++ compiler (--cxx, CXX, LONGSHOT_MINGW or c++ on PATH)")
    source = (ROOT / "host/nn_os_sync.c").read_text(encoding="utf-8")
    functions = "\n".join(block(source, name) for name in
                          ("static int wait_until(", "static int event_peek(", "static void event_signal(",
                           "static void wake_lat_note(", "static int event_wait(", "static int queue_put(",
                           "static int queue_get_impl(", "static int queue_get("))
    with tempfile.TemporaryDirectory() as tmp:
        cpp = Path(tmp) / "wake_lat.cpp"
        exe = cpp.with_suffix(".exe")
        cpp.write_text(HARNESS + functions + CASES, encoding="utf-8")
        subprocess.run([cxx, "-std=c++17", "-O2", "-pthread", str(cpp), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=60)


if __name__ == "__main__":
    main()
