"""RX_VK_SUBMIT_WORKER (gpu/vk/vk_replay.cpp): the submit worker, a thread of its own (mkw_vk submit) that sends the submits the
replay holds, off by default (an attempt: RX_VK_SUBMIT_WORKER=1 turns it on). No game or GPU required.

Compiles the source's own worker (its state, thread, kick, start, the Reflex split, batch_on and the close's stop), with
queue_flush_locked, queue_flush_for and queue_flush_poll, against a fake queue (vkQueueSubmit2 records each command buffer in the
order it reached the queue), each case in a fresh process:

  - wake: the worker started, asleep, wakes for a held submit and sends it once; fifty more held in a row reach the queue once
    each and in the order they were held; the worker's submits are timed in its own counter (sw_submit_ns), not in the replaying
    thread's PROF_QSUBMIT, and each flush is counted by its reason with the time it was held (FR_WORKER);
  - reflex: a submit of another game frame sends the batch held for the frame before, tagged with that frame (FR_REFLEX);
    nothing is split with the worker off;
  - a thread that cannot be started (std::thread's std::system_error injected): no worker, nothing held, submits not held
    (batch_on false);
  - off: the switch unset (its default) or =0, RADV (GCN or not), RX_VK_BATCH set, batched submits, the recorder thread,
    RX_VK_GPU_TIMELINE, RX_VK_BENCH, no batches' timeline: never started, and batch_on false (every other case sets it =1);
  - stop: asleep, it stops and is joined at once, and a kick after it says no worker; the stop leaves no worker behind
    (submit_worker_on and batch_on false: the replaying thread submits directly again); with a submit held while the queue's
    lock is busy, the stop waits for it, and what is held after the stop goes out with the close's flush, once, in order; a
    worker stuck in a driver submit: the stop gives up after 2 s, says so and says false, and the worker is still counted on
    (it is still there); the start asked twice starts one thread (a second std::thread assigned to a joinable one would end
    the process), and none after a stop;
  - a held batch the driver refuses: with the worker it stops the renderer (replay_fatal), a lost device goes to device_lost();
    with the worker off RX_VK_BATCH's batch goes on as before;
  - polls: with the worker a poll and a zero-budget wait never wait for a busy queue's lock (the worker sends), and send once it
    is free; with the worker off the poll waits for the lock, as before;
  - RX_VK_SUBMIT_WORKER as the source reads it: unset, empty, 0, 1, 2, off and no, each twice in a fresh process, the variable
    flipped after the first read.

Reads the source: submit_recording asks reflex_split_wanted before it opens a batch and kicks the worker after the cap's flush;
replay_start starts the worker after the batches' timeline is made and before the recordings; the close stops it before it lets
the swapchain go and, when the stop says false (the worker in a driver call), lets nothing go and returns; the back end never
destroys the device (no vkDestroyDevice call in gpu/vk), so the worker's driver call cannot outlive it; the switch is read in
one place; the present's line says the worker's counts.

python -I -B tests/test_submit_worker.py [--cxx clang++]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NAME = "RX_VK_SUBMIT_WORKER"
SPAWN = "std::thread(submit_worker_main)"

FIXTURE = r"""
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <optional>
#include <string>
#include <system_error>
#include <thread>
#include <vector>
#include "gpu/vk/compat/longshot_env.h"
#define CHECK(x) do { if (!(x)) { std::printf("FAIL:%d %s\n", __LINE__, #x); std::fflush(stdout); std::_Exit(1); } } while (0)
// ---- Vulkan, as much as the cut uses ----
using VkResult = int;
using VkSemaphore = uint64_t;
using VkCommandBuffer = uint64_t;
using VkFence = uint64_t;
using VkQueue = int;
constexpr uint64_t VK_NULL_HANDLE = 0;
constexpr VkResult VK_SUCCESS = 0, VK_ERROR_OUT_OF_HOST_MEMORY = -1, VK_ERROR_DEVICE_LOST = -4;
enum { VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO = 1, VK_STRUCTURE_TYPE_SUBMIT_INFO_2, VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO };
constexpr uint64_t VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT = 1;
struct VkSemaphoreSubmitInfo { int sType; const void* pNext = nullptr; VkSemaphore semaphore = 0; uint64_t value = 0; uint64_t stageMask = 0; };
struct VkCommandBufferSubmitInfo { int sType; const void* pNext = nullptr; VkCommandBuffer commandBuffer = 0; };
struct VkSubmitInfo2 {
    int sType; const void* pNext = nullptr; uint32_t waitSemaphoreInfoCount = 0; const VkSemaphoreSubmitInfo* pWaitSemaphoreInfos = nullptr;
    uint32_t commandBufferInfoCount = 0; const VkCommandBufferSubmitInfo* pCommandBufferInfos = nullptr;
    uint32_t signalSemaphoreInfoCount = 0; const VkSemaphoreSubmitInfo* pSignalSemaphoreInfos = nullptr;
};
// ---- the device, its policy, the recorder, the switches ----
enum class Sw { batch_submits };
struct {
    int device = 0;
    VkQueue queue = 7;
    std::mutex present_mu;
    struct { bool radv_ = false, gcn_ = false; bool radv() const { return radv_; } bool radv_gcn() const { return radv_ && gcn_; } } facts;
    struct { bool batch_submits = false, set_ = false; bool set(Sw) const { return set_; } } policy;
} dev;
namespace rec {
enum { OFF, DEFER, THREAD };
int mode_now = OFF;
int mode() { return mode_now; }
enum { B_QUEUE_LOCK };
bool settle_parts(int, uint64_t) { return true; }   // (no recorder parts: met at once)
struct Settled { Settled() {} ~Settled() {} };
}
bool timeline_file = false;
bool gtl_on() { return timeline_file; }
VkSemaphore timeline = 1, rec_timeline = 2;
// (the replaying thread's phase counter, and a clock that always moves)
enum { PROF_QSUBMIT, PROF_COUNT };
int64_t prof_ns[PROF_COUNT];
std::atomic<int64_t> clock_ns{0};
int64_t prof_now() { return clock_ns += 1000; }
struct ProfScope {
    int phase; int64_t t0;
    explicit ProfScope(int p) : phase(p), t0(prof_now()) {}
    ~ProfScope() { prof_ns[phase] += prof_now() - t0; }
};
// (the log, kept for the cases that read what it said)
std::mutex log_mu;
std::string log_text;
void logf(const char* f, ...) {
    char line[512];
    va_list a;
    va_start(a, f);
    std::vsnprintf(line, sizeof line, f, a);
    va_end(a);
    std::lock_guard lk(log_mu);
    log_text += line, log_text += "\n";
}
bool logged(const char* s) { std::lock_guard lk(log_mu); return log_text.find(s) != std::string::npos; }
int logged_n(const char* s) {
    std::lock_guard lk(log_mu);
    int n = 0;
    for (size_t at = log_text.find(s); at != std::string::npos; at = log_text.find(s, at + 1)) n++;
    return n;
}
[[noreturn]] void device_lost() { std::printf("device_lost\n"); std::fflush(stdout); std::_Exit(4); }
[[noreturn]] void replay_fatal(const char* why) { std::printf("FATAL %s\n", why); std::fflush(stdout); std::_Exit(5); }
void note_timeline_sent(uint64_t) {}
bool memory_sparse_wait(VkSemaphoreSubmitInfo*) { return false; }
// (Windows' thread calls, where no header of the C++ library brought them)
#if !defined(_WINDOWS_)
int GetCurrentThread() { return 0; }
void SetThreadDescription(int, const wchar_t*) {}
void SetThreadPriority(int, int) {}
constexpr int THREAD_PRIORITY_ABOVE_NORMAL = 1;
#endif
// (std::thread, or its failure to start: injected)
bool spawn_fails = false;
std::thread spawn(void (*f)()) {
    if (spawn_fails) throw std::system_error(std::make_error_code(std::errc::resource_unavailable_try_again));
    return std::thread(f);
}
// ---- the fake queue: each command buffer in the order it reached the queue, each submit's Reflex frame ----
std::mutex queue_mu;
std::vector<uint64_t> queue_order, queue_frames;
int submits = 0;
VkResult submit_result = VK_SUCCESS;
std::atomic<bool> submit_stall{false};   // (a driver submit that does not come back while set)
std::atomic<int> in_submit{0};
uint64_t frame_tag = 0;
const void* reflex_submit_id(const void* next, uint64_t frame) { frame_tag = frame; return next; }
VkResult vkQueueSubmit2(VkQueue q, uint32_t n, const VkSubmitInfo2* si, VkFence) {
    CHECK(q == dev.queue && n == 1);
    in_submit++;
    while (submit_stall.load()) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    std::lock_guard lk(queue_mu);
    if (submit_result != VK_SUCCESS) return submit_result;
    for (uint32_t i = 0; i < si->commandBufferInfoCount; i++) queue_order.push_back(si->pCommandBufferInfos[i].commandBuffer);
    queue_frames.push_back(frame_tag);
    submits++;
    return VK_SUCCESS;
}
std::vector<uint64_t> sent() { std::lock_guard lk(queue_mu); return queue_order; }
void queue_flush_locked();
/* PEND */
/* WORKER */
/* STOP */
/* FLUSH */
/* FOR */
/* POLL */
// ---- the replay's side: a submit held as submit_recording holds one (its hold path's statements, in its order) ----
void hold_locked(uint64_t cb, uint64_t frame) {
    if (reflex_split_wanted(frame)) flush_reason = FR_REFLEX, queue_flush_locked();
    if (pend.cbs.empty()) batch_next++, pend_since = std::chrono::steady_clock::now(), pend.reflex = frame;
    VkCommandBufferSubmitInfo c{VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO};
    c.commandBuffer = cb;
    pend.cbs.push_back(c);
    pend_held.store(true, std::memory_order_release);
    submit_worker_kick();   // (no worker: held, for the next wait, present or flush, as RX_VK_BATCH's)
}
void hold(uint64_t cb, uint64_t frame = 1) {
    std::lock_guard lk(dev.present_mu);
    hold_locked(cb, frame);
}
template <class F> bool eventually(F f, int ms = 5000) {
    for (int i = 0; i < ms; i++) {
        if (f()) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return f();
}
void sleep_ms(int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
int64_t since_ms(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t).count();
}
int run(const std::string& c) {
    if (c == "wake") {
        submit_worker_start();
        CHECK(submit_worker_on() && batch_on() && logged("made by the submit thread"));
        sleep_ms(50);   // (asleep)
        hold(11);
        CHECK(eventually([] { return sent().size() == 1; }));
        sleep_ms(50);
        CHECK(sent() == std::vector<uint64_t>{11} && submits == 1);   // (once)
        CHECK(st_reason[FR_WORKER] == 1 && sw_submits.load() == 1 && sw_submit_ns.load() > 0 && sw_reason_ns[FR_WORKER] > 0);
        CHECK(prof_ns[PROF_QSUBMIT] == 0);   // (the worker's time is its own counter's, not the replaying thread's phase)
        for (uint64_t cb = 12; cb <= 60; cb++) hold(cb);
        CHECK(eventually([] { return sent().size() == 50; }));
        sleep_ms(50);
        const std::vector<uint64_t> got = sent();
        CHECK(got.size() == 50);
        for (size_t i = 0; i < got.size(); i++) CHECK(got[i] == 11 + i);   // (in the order held, each once)
        std::lock_guard lk(dev.present_mu);   // (what the worker counts, read under its lock)
        int64_t counted = 0;
        for (int r = 0; r < FR_COUNT; r++) counted += st_reason[r];
        CHECK(counted == submits && st_flushes == submits && sw_submits.load() == submits && !pend_held.load() && pend.cbs.empty());
        return 0;
    }
    if (c == "reflex" || c == "reflex-off") {
        if (c == "reflex") submit_worker_started.store(true);   // (the worker's state, without its thread: what is held stays)
        hold(1, 7), hold(2, 7);
        CHECK(sent().empty());
        hold(3, 8);   // (the next game frame)
        if (c == "reflex-off") {
            CHECK(sent().empty() && pend.cbs.size() == 3);
            return 0;
        }
        CHECK(sent() == (std::vector<uint64_t>{1, 2}) && queue_frames == std::vector<uint64_t>{7} && st_reason[FR_REFLEX] == 1);
        CHECK(pend.cbs.size() == 1 && pend.reflex == 8);
        CHECK(prof_ns[PROF_QSUBMIT] > 0);   // (a flush on the replaying thread is its phase, as before)
        return 0;
    }
    if (c == "spawn-fails") {
        spawn_fails = true;
        submit_worker_start();
        CHECK(!submit_worker_on() && !batch_on() && !submit_worker_kick() && logged("could not be started"));
        CHECK(!pend_held.load() && pend.cbs.empty());   // (nothing held before or after: every submit direct)
        CHECK(submit_worker_stop());
        return 0;
    }
    if (c.rfind("off-", 0) == 0) {
        const std::string w = c.substr(4);
        if (w == "radv") dev.facts.radv_ = true;
        else if (w == "gcn") dev.facts.radv_ = dev.facts.gcn_ = true;
        else if (w == "batch-set") dev.policy.set_ = true;
        else if (w == "batched") dev.policy.batch_submits = true;
        else if (w == "recorder") rec::mode_now = rec::THREAD;
        else if (w == "timeline") timeline_file = true;
        else if (w == "no-batch-tl") batch_tl = VK_NULL_HANDLE;
        submit_worker_start();
        CHECK(!submit_worker_on() && !submit_worker_kick());
        if (w != "batched") CHECK(!batch_on());
        if (w != "switch" && w != "switch0") CHECK(logged("is off with"));
        return 0;
    }
    if (c == "stop-asleep") {
        submit_worker_start();
        sleep_ms(20);
        const auto t0 = std::chrono::steady_clock::now();
        CHECK(submit_worker_stop());
        CHECK(since_ms(t0) < 1000 && submit_worker.exited && !submit_worker.th.joinable());
        CHECK(!submit_worker_kick() && submit_worker_stop());
        return 0;
    }
    if (c == "stop-resets") {   // (no worker left behind: the replaying thread submits directly again, nothing held)
        submit_worker_start();
        sleep_ms(20);
        CHECK(submit_worker_on() && batch_on());
        CHECK(submit_worker_stop());
        CHECK(!submit_worker_on() && !batch_on() && !submit_worker_kick());
        return 0;
    }
    if (c == "stop-stuck") {   // (the worker in a driver submit that does not come back: the stop gives up and says so)
        submit_worker_start();
        submit_stall = true;
        hold(1);
        CHECK(eventually([] { return in_submit.load() == 1; }));
        const auto t0 = std::chrono::steady_clock::now();
        CHECK(!submit_worker_stop());
        CHECK(since_ms(t0) >= 1900 && since_ms(t0) < 4000 && logged("did not stop within 2 s"));
        CHECK(submit_worker_on());   // (still there, in the driver: not counted gone)
        submit_stall = false;
        CHECK(eventually([] { return sent() == std::vector<uint64_t>{1}; }));
        return 0;
    }
    if (c == "start-twice") {   // (replay_start asked again: one thread, never a std::thread assigned over a joinable one)
        submit_worker_start();
        submit_worker_start();
        CHECK(submit_worker_on() && submit_worker.th.joinable() && logged_n("made by the submit thread") == 1);
        CHECK(submit_worker_stop());
        submit_worker_start();   // (after a stop: none started again)
        CHECK(!submit_worker_on() && !submit_worker.th.joinable() && logged_n("made by the submit thread") == 1);
        return 0;
    }
    if (c == "stop-pending") {
        submit_worker_start();
        std::atomic<int> stopped{-1};
        std::thread s;
        {
            std::unique_lock busy(dev.present_mu);   // (the queue's lock busy: a present, a flush)
            hold_locked(1, 1);
            sleep_ms(50);   // (the worker woken, waiting for the lock)
            s = std::thread([&] { stopped = submit_worker_stop() ? 1 : 0; });
            sleep_ms(50);
        }
        s.join();
        CHECK(stopped == 1 && submit_worker.exited);
        hold(2);   // (after the stop: held, for the close's flush)
        CHECK(!submit_worker_kick());
        {
            std::lock_guard lk(dev.present_mu);   // (the close: device_wait_idle_locked's flush)
            queue_flush_locked();
        }
        CHECK(sent() == (std::vector<uint64_t>{1, 2}));   // (once each, in order)
        return 0;
    }
    if (c == "fail-worker" || c == "lost-worker") {
        submit_result = c == "fail-worker" ? VK_ERROR_OUT_OF_HOST_MEMORY : VK_ERROR_DEVICE_LOST;
        submit_worker_start();
        hold(1);
        sleep_ms(3000);
        std::printf("FAIL: the worker's refused batch did not stop the renderer\n");
        return 1;
    }
    if (c == "fail-off") {   // (RX_VK_BATCH's own batch, no worker: as before)
        submit_result = VK_ERROR_OUT_OF_HOST_MEMORY;
        hold(1);
        {
            std::lock_guard lk(dev.present_mu);
            queue_flush_locked();
        }
        CHECK(logged("batched submit 1 failed") && pend.cbs.empty());
        return 0;
    }
    if (c == "poll" || c == "poll-off") {
        if (c == "poll") submit_worker_started.store(true);   // (the worker's state, without its thread: the lock stays busy)
        hold(1);
        pend_since = std::chrono::steady_clock::now() - std::chrono::seconds(1);   // (past RX_VK_BATCH_POLL_US)
        std::atomic<bool> release{false};
        std::thread busy([&] {
            std::lock_guard lk(dev.present_mu);
            while (!release.load()) sleep_ms(1);
        });
        sleep_ms(20);
        std::atomic<bool> polled{false};
        std::thread poller([&] { queue_flush_poll(); polled = true; });
        sleep_ms(200);
        if (c == "poll-off") {
            CHECK(!polled.load());   // (waits for the lock, as before)
            release = true;
            busy.join(), poller.join();
            CHECK(sent() == std::vector<uint64_t>{1} && st_reason[FR_POLL] == 1);
            return 0;
        }
        CHECK(polled.load() && sent().empty());   // (did not wait for a busy queue)
        const auto t0 = std::chrono::steady_clock::now();
        queue_flush_for(FR_WAIT, 0);   // (a wait with no time to spend: neither)
        CHECK(since_ms(t0) < 150 && sent().empty());
        poller.join();
        release = true;
        busy.join();
        queue_flush_poll();   // (the lock free: sent)
        CHECK(sent() == std::vector<uint64_t>{1} && st_reason[FR_POLL] == 1);
        hold(2);
        queue_flush_for(FR_WAIT, 1000000000ull);   // (a wait with time to spend, the lock free: sent)
        CHECK(sent() == (std::vector<uint64_t>{1, 2}) && st_reason[FR_WAIT] == 1);
        return 0;
    }
    std::printf("FAIL: no case %s\n", c.c_str());
    return 2;
}
int main(int argc, char** argv) {
    if (argc < 2) return 2;
    batch_tl = 3;   // (the batches' timeline made: replay_start)
    const int r = run(argv[1]);
    std::fflush(stdout);
    std::_Exit(r);   // (the worker's state is never destroyed: the process ends with it asleep, as at ExitProcess)
}
"""

CASES = (("wake", 0, ""), ("reflex", 0, ""), ("reflex-off", 0, ""), ("spawn-fails", 0, ""),
         ("off-switch", 0, ""), ("off-switch0", 0, ""), ("off-radv", 0, ""), ("off-gcn", 0, ""), ("off-batch-set", 0, ""),
         ("off-batched", 0, ""), ("off-recorder", 0, ""), ("off-timeline", 0, ""), ("off-bench", 0, ""), ("off-no-batch-tl", 0, ""),
         ("stop-asleep", 0, ""), ("stop-pending", 0, ""), ("stop-resets", 0, ""), ("stop-stuck", 0, ""), ("start-twice", 0, ""),
         ("fail-worker", 5, "FATAL"), ("lost-worker", 4, "device_lost"), ("fail-off", 0, ""), ("poll", 0, ""), ("poll-off", 0, ""))

SWITCH_MAIN = r"""
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "gpu/vk/compat/longshot_env.h"
@FN@
int main(int, char** argv) {
    const long long first = (long long)(@CALL@);
#ifdef _WIN32
    const bool set = _putenv_s(argv[1], argv[2]) == 0;
#else
    const bool set = setenv(argv[1], argv[2], 1) == 0;
#endif
    const char* now = std::getenv(argv[1]);
    if (!set || !now || std::strcmp(now, argv[2])) {   // (a flip that did not happen would hide a second read)
        std::fprintf(stderr, "FAIL: %s not set to %s\n", argv[1], argv[2]);
        return 1;
    }
    const long long again = (long long)(@CALL@);   // (read once: the variable changed after the first read changes nothing)
    std::printf("%lld %lld\n", first, again);
    return 0;
}
"""
OFF_UNLESS_ON = ((None, 0), ("", 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0), ("no", 0))


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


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
    raise SystemExit("test_submit_worker: no C++ compiler (pass --cxx or set CXX)")


def build(cxx, temp, name, source):
    src, exe = Path(temp) / (name + ".cpp"), Path(temp) / (name + ".exe")   # (llvm-mingw's name; any name runs on Linux)
    src.write_text(source, encoding="utf-8")
    subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers", "-pthread",
                    "-I", str(ROOT), str(src), "-o", str(exe)], check=True)
    return exe


def fixture(replay):
    worker = between(replay, "// ---- (longshot, RX_VK_SUBMIT_WORKER) the submit worker", "} // namespace\n")
    need(worker.count(SPAWN) == 1, "submit_worker_start no longer starts its thread as %s (the failure is injected there)" % SPAWN)
    pend = between(replay, "VkSemaphore batch_tl = VK_NULL_HANDLE;", "// (longshot, RX_VK_GPU_TIMELINE=1: diag)")
    return (FIXTURE
            .replace("/* PEND */", pend)
            .replace("/* WORKER */", worker.replace(SPAWN, "spawn(submit_worker_main)"))
            .replace("/* STOP */", block(replay, "bool submit_worker_stop() {"))
            .replace("/* FLUSH */", block(replay, "void queue_flush_locked() {"))
            .replace("/* FOR */", block(replay, "uint64_t queue_flush_for(int why, uint64_t settle_ns = UINT64_MAX) {"))
            .replace("/* POLL */", block(replay, "void queue_flush_poll() {")))


def check_worker(cxx, temp, replay):
    """The source's worker against the fake queue, each case in a fresh process with the switch set as it must be"""
    exe = build(cxx, temp, "worker", fixture(replay))
    fails = []
    for case, code, says in CASES:
        env = {k: v for k, v in os.environ.items() if k.upper() not in (NAME, "RX_VK_BENCH", "RX_VK_BATCH_POLL_US")}
        if case == "off-switch0":   # (off-switch: unset, its default, off; every other case runs with it on, =1)
            env[NAME] = "0"
        elif case != "off-switch":
            env[NAME] = "1"
        if case == "off-bench":
            env["RX_VK_BENCH"] = "1"
        try:
            r = subprocess.run([str(exe), case], env=env, text=True, capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            fails.append("%s: no answer in 60 s (a wake-up lost, or a stop that never came back)" % case)
            continue
        if r.returncode != code or says not in r.stdout:
            fails.append("%s: exit %d, want %d: %s" % (case, r.returncode, code, (r.stdout + r.stderr).strip()))
    need(not fails, "\n".join(fails))
    print("PASS: the submit worker wakes, sends each held submit once and in order, splits at a game frame, stops, and "
          "is never started where it must not be (%d cases)" % len(CASES))


def check_switch_read(cxx, temp, replay):
    """RX_VK_SUBMIT_WORKER as the source reads it, each case in a fresh process with the variable unset or set in the child's
    environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    exe = build(cxx, temp, "switch", SWITCH_MAIN.replace("@FN@", block(replay, "bool submit_worker_switch() {"))
                .replace("@CALL@", "submit_worker_switch()"))
    for value, want in OFF_UNLESS_ON:
        env = {k: v for k, v in os.environ.items() if k.upper() != NAME}
        if value is not None:
            env[NAME] = value
        for _ in range(2):
            r = subprocess.run([str(exe), NAME, "0" if want else "1"], env=env, capture_output=True, text=True)
            need(not r.returncode and r.stdout.split() == [str(want), str(want)],
                 "%s=%r: read %s, want %d at both reads (fresh process, read once) %s" % (NAME, value, r.stdout.split(), want,
                                                                                         r.stderr.strip()))
    print("PASS: %s read once: %s" % (NAME, ", ".join("unset" if v is None else repr(v) for v, _ in OFF_UNLESS_ON)))


def check_wiring(replay, main_cpp):
    need(replay.count('"%s"' % NAME) == 1, "%s is read somewhere else too" % NAME)
    submit = block(replay, "void submit_recording(")
    split = submit.index("if (reflex_split_wanted(frame)) flush_reason = FR_REFLEX, queue_flush_locked();")
    opened = submit.index("if (pend.cbs.empty()) batch_next++, pend_since = std::chrono::steady_clock::now(), pend.reflex = frame;")
    cap = submit.index("if (pend.cbs.size() >= cap) flush_reason = FR_CAP, queue_flush_locked();")
    kick = submit.index("if (!pend.cbs.empty() && submit_worker_kick()) return;")
    idle = submit.index("if (!pend.cbs.empty() && batch_gpu_idle())")
    need(split < opened < cap < kick < idle, "submit_recording: the Reflex split before a batch is opened, the worker's kick "
                                             "after the cap's flush and before the idle GPU's")
    start = block(replay, "bool replay_start() {")
    need(start.index("&batch_tl) != VK_SUCCESS") < start.index("submit_worker_start();") < start.index("for (Recording& r : recordings)"),
         "replay_start no longer starts the worker after the batches' timeline and before any recording")
    close = block(main_cpp, "void mkwvk_close_asked(void) {")
    need(0 <= close.find("const bool worker_stopped = submit_worker_stop();") < close.find("retire_swapchain();"),
         "the close no longer stops the submit worker before it lets the swapchain go, or ignores what the stop says")
    gave_up = block(close, "if (!worker_stopped) {")
    need("return;" in gave_up and close.index("if (!worker_stopped) {") < close.find("retire_swapchain();") and
         close.index("if (!worker_stopped) {") < close.find("std::unique_lock qk(dev.present_mu"),
         "a close whose stop of the submit worker failed (the worker in a driver call) goes on to let the swapchain go")
    vk = ROOT / "gpu" / "vk"
    destroys = sorted(p.name for p in vk.glob("*.cpp") if "vkDestroyDevice(" in p.read_text(encoding="utf-8", errors="replace"))
    need(not destroys, "the back end destroys the device (%s): a submit worker's driver call could outlive it" % ", ".join(destroys))
    need("vk: submit thread: %lld submits" in replay, "the present's line no longer says the worker's counts")
    print("PASS: the worker's wiring in submit_recording, replay_start and the close")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    cxx = compiler(a.cxx)
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    main_cpp = (ROOT / "gpu" / "vk" / "vk_main.cpp").read_text(encoding="utf-8")
    fails = []
    with tempfile.TemporaryDirectory(prefix="submit-worker-") as temp:
        for check in (check_switch_read, check_worker):   # (each one, whatever the one before gave)
            try:
                check(cxx, temp, replay)
            except SystemExit as e:
                fails.append(str(e))
    try:
        check_wiring(replay, main_cpp)
    except (SystemExit, ValueError) as e:
        fails.append(str(e))
    need(not fails, "\n".join(fails))
    print("PASS: %s" % NAME)


if __name__ == "__main__":
    main()
