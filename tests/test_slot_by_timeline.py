"""RX_VK_SLOT_BY_TIMELINE (gpu/vk/vk_replay.cpp): fewer driver calls at a recording's end and start. A slot is free again by its
recording's number on the recordings' timeline (no fence in the submit, no wait for and reset of one at each reuse), and the
GPU timestamps of every recording that is done are read once a present. No game or GPU required.

Compiles, with stand-ins for the driver, each case in a fresh process:

  - gpu_time_collect_done: one vkGetQueryPoolResults for each run of neighbouring slots whose recording the recordings'
    timeline has passed; a slot not done, not on that timeline, or whose query is not there stays for its own read; each
    one read counted as gpu_time_collect counts it (its time, the A/B's side); nothing with the switch off, the frame
    overlap's tracking on or RX_VK_GPU_TIMELINE on (its submit times are the recorder's: each slot read as it comes
    round); VK_ERROR_DEVICE_LOST from the timeline's read or the queries' goes to device_lost();
  - rec_done and slot_free_by_seq, the slot's wait by its recording's number: a number reached needs one read and no
    wait, an older one no driver call; one not reached is waited for, exactly, on the recordings' timeline (a handle of
    its own), after a held batch is sent; a slot with no number is left to its fence; a wait that fails stops the
    renderer (replay_fatal) and a lost device at the read or the wait goes to device_lost(), the slot not freed;
  - RX_VK_SLOT_BY_TIMELINE as the source reads it: unset, empty, 0, 1, 2, off and no, each twice, the variable flipped after
    the first read (the flip checked).

(The same slot wait also runs in tests/test_fsr_uniform_ownership.py through the real begin_recording and
recording_wait, and tests/test_fsr_image_retirement.py's slot-fence case checks the fence the real submit_recording gives
the driver, on and off; neither fixture builds on main 9dd41326: their stand-ins are behind main's recording code until
#2037 repairs them.)

Reads the source:

  - submit_recording and part_submit give a slot its recording's number in place of the fence, behind the switch;
  - a slot's timestamps are noted with the number its recording gets next, and collected once a present.

python -I -B tests/test_slot_by_timeline.py [--cxx clang++]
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

ROOT = Path(__file__).resolve().parents[1]
NAME = "RX_VK_SLOT_BY_TIMELINE"

TIMES = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
using VkQueryPool = int;
using VkSemaphore = int;
using VkResult = int;
constexpr VkResult VK_SUCCESS = 0, VK_NOT_READY = 1, VK_ERROR_DEVICE_LOST = -4;
constexpr int VK_QUERY_RESULT_64_BIT = 2, VK_QUERY_RESULT_WITH_AVAILABILITY_BIT = 1;
struct { int device = 0; struct { struct { float timestampPeriod = 1.0f; } limits; } props; } dev;
constexpr int kRecordings = 48;
struct Recording { uint64_t value = 0; int slot = 0; };
Recording recordings[kRecordings];
VkQueryPool ts_pool = 1;
VkSemaphore rec_timeline = 1;
bool ts_pending[kRecordings];
uint64_t ts_seq[kRecordings];
int64_t st_gpu_ns, st_gpu_max_ns;
uint64_t rec_done_seen = 0;
bool batch_switch = true, tracking = false, timeline_file = false;
bool slot_by_timeline_on() { return batch_switch; }
bool fo_tracking() { return tracking; }
[[noreturn]] void device_lost(const char* = nullptr) { std::printf("device_lost\n"); std::fflush(stdout); std::_Exit(4); }
// (RX_VK_GPU_TIMELINE's line and the A/B's sides, as gpu_time_collect counts them)
bool gtl_on() { return timeline_file; }
int64_t gtl_submit_ns[64];
int gtl_lines = 0;
void gtl_line(char kind, uint64_t value, int64_t, int64_t, int64_t, int64_t slot) { CHECK(kind == 'R' && recordings[slot].value == value); gtl_lines++; }
int rec_mc_mode[kRecordings];
int64_t st_gpu_mc_ns[3];
// ---- the driver: the recordings' timeline, and the query pool (two queries a slot: a value, and whether it is there) ----
uint64_t rec_gpu = 0;
int counter_reads = 0;
VkResult counter_result = VK_SUCCESS, query_result = VK_SUCCESS;
VkResult vkGetSemaphoreCounterValue(int, VkSemaphore s, uint64_t* v) {
    CHECK(s == rec_timeline);
    counter_reads++;
    if (counter_result != VK_SUCCESS) return counter_result;
    *v = rec_gpu;
    return VK_SUCCESS;
}
struct Query { uint64_t value = 0; bool there = false; } queries[2 * kRecordings];
struct Call { uint32_t first, count; };
std::vector<Call> calls;
VkResult query_results(int, VkQueryPool, uint32_t first, uint32_t count, size_t size, void* data, uint64_t stride, int flags) {
    CHECK(flags == (VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WITH_AVAILABILITY_BIT));
    CHECK(stride == 16 && size == (size_t)count * 16 && count && first + count <= (uint32_t)(2 * kRecordings));
    calls.push_back({first, count});
    if (query_result != VK_SUCCESS) return query_result;
    bool all = true;
    for (uint32_t i = 0; i < count; i++) {
        const Query& q = queries[first + i];
        const uint64_t out[2] = {q.there ? q.value : 0xdeadull, q.there ? 1ull : 0ull};
        std::memcpy(static_cast<uint8_t*>(data) + i * stride, out, sizeof out);
        all = all && q.there;
    }
    return all ? VK_SUCCESS : VK_NOT_READY;
}
// (called through a pointer, as the renderer's loader has it: the compiler does not look into the stand-in)
VkResult (*volatile vkGetQueryPoolResults)(int, VkQueryPool, uint32_t, uint32_t, size_t, void*, uint64_t, int) = query_results;
/* NOTE */
/* COLLECT */
/// a slot's recording: its number on the recordings' timeline, its two timestamps, and whether the second is there
static void slot(int s, uint64_t seq, uint64_t t0, uint64_t t1, bool there = true) {
    ts_pending[s] = true, ts_seq[s] = seq, recordings[s].value = 1000 + seq;
    queries[2 * s] = {t0, true}, queries[2 * s + 1] = {t1, there};
}
static int lost(bool counter) {   // (a lost device seen by the timeline's read, or by the queries' read)
    slot(3, 10, 100, 150);
    rec_gpu = 11;
    (counter ? counter_result : query_result) = VK_ERROR_DEVICE_LOST;
    gpu_time_collect_done();
    std::fprintf(stderr, "FAIL: gpu_time_collect_done came back from VK_ERROR_DEVICE_LOST without device_lost()\n");
    return 1;
}
int main(int argc, char** argv) {
    for (int s = 0; s < kRecordings; s++) recordings[s].slot = s, rec_mc_mode[s] = -1;
    if (argc > 1 && !std::strcmp(argv[1], "lost-counter")) return lost(true);
    if (argc > 1 && !std::strcmp(argv[1], "lost-query")) return lost(false);
    gpu_time_collect_done();
    CHECK(calls.empty() && !counter_reads);   // (nothing pending: no driver call at all)
    // slots 3, 4 and 5, the recordings 10, 11 and 12; the GPU is past 11
    slot(3, 10, 100, 150), slot(4, 11, 200, 290), slot(5, 12, 300, 400);
    rec_mc_mode[4] = 1;   // (made on the A/B's second side)
    rec_gpu = 11;
    gpu_time_collect_done();
    CHECK(calls.size() == 1 && calls[0].first == 6 && calls[0].count == 4 && counter_reads == 1);
    CHECK(!ts_pending[3] && !ts_pending[4] && ts_pending[5] && rec_done_seen == 11);
    CHECK(st_gpu_ns == 50 + 90 && st_gpu_max_ns == 90 && !gtl_lines && st_gpu_mc_ns[1] == 90 && !st_gpu_mc_ns[0]);
    rec_gpu = 12;
    gpu_time_collect_done();
    CHECK(calls.size() == 2 && calls[1].first == 10 && calls[1].count == 2 && !ts_pending[5] && st_gpu_ns == 240 && st_gpu_max_ns == 100);
    // the ring's end and its start: two runs, a call each; a slot between them that is not done is not read
    calls.clear();
    slot(47, 20, 0, 7), slot(0, 21, 0, 9), slot(1, 40, 0, 1000);
    rec_gpu = 30;
    gpu_time_collect_done();
    CHECK(calls.size() == 2 && calls[0].first == 0 && calls[0].count == 2 && calls[1].first == 94 && calls[1].count == 2);
    CHECK(!ts_pending[47] && !ts_pending[0] && ts_pending[1] && st_gpu_ns == 240 + 16);
    // a slot not on the recordings' timeline (no number), and one whose second timestamp is not there: both stay for
    // the slot's own read; the neighbour that is there is taken
    calls.clear();
    ts_pending[1] = false;
    slot(10, 0, 0, 5), slot(20, 25, 0, 5, false), slot(21, 26, 0, 11);
    gpu_time_collect_done();
    CHECK(calls.size() == 1 && calls[0].first == 40 && calls[0].count == 4);
    CHECK(ts_pending[10] && ts_pending[20] && !ts_pending[21] && st_gpu_ns == 240 + 16 + 11);
    // timestamps that do not go up: taken (not asked again), nothing counted
    calls.clear();
    ts_pending[10] = ts_pending[20] = false;
    slot(30, 27, 500, 500);
    gpu_time_collect_done();
    CHECK(calls.size() == 1 && !ts_pending[30] && st_gpu_ns == 240 + 16 + 11 && !gtl_lines);
    // the frame overlap's tracking on: nothing here; each slot is read when it comes round, in order
    calls.clear();
    const int reads = counter_reads;
    tracking = true;
    slot(31, 28, 0, 50);
    gpu_time_collect_done();
    CHECK(calls.empty() && counter_reads == reads && ts_pending[31]);
    // RX_VK_GPU_TIMELINE on: nothing here either; each slot is read when it comes round, after the recorder's submit
    // that wrote its submit time (rec::Settled in recording_wait)
    tracking = false, timeline_file = true;
    gpu_time_collect_done();
    CHECK(calls.empty() && counter_reads == reads && ts_pending[31] && !gtl_lines);
    // RX_VK_SLOT_BY_TIMELINE=0: nothing here; each slot is read when it comes round, as before
    timeline_file = false, batch_switch = false;
    gpu_time_collect_done();
    CHECK(calls.empty() && counter_reads == reads && ts_pending[31]);
    std::printf("PASS: the timestamps of the recordings that are done are read in one call a run of slots\n");
    return 0;
}
"""

SLOTS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
enum VkResult { VK_SUCCESS = 0, VK_ERROR_OUT_OF_HOST_MEMORY = -1, VK_ERROR_DEVICE_LOST = -4 };
enum VkStructureType { VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO = 9 };
struct VkSemaphore_T;
using VkSemaphore = VkSemaphore_T*;
struct VkSemaphoreWaitInfo {
    VkStructureType sType; const void* pNext; uint32_t flags; uint32_t semaphoreCount; const VkSemaphore* pSemaphores;
    const uint64_t* pValues;
};
struct { int device = 0; std::mutex present_mu; } dev;
struct Recording { uint64_t value = 0, batch = 0, seq = 0; bool submitted = false; };
// (the recordings' timeline, a handle of its own; the batch timeline another, never to be waited for here)
VkSemaphore rec_timeline = reinterpret_cast<VkSemaphore>(uintptr_t(0x52)), batch_tl = reinterpret_cast<VkSemaphore>(uintptr_t(0x53));
uint64_t rec_done_seen = 0;
// ---- held submits (RX_VK_BATCH): queue_flush_locked sends the batch being held ----
uint64_t batch_flushed = 0, batch_held = 0;
constexpr int FR_SLOT = 7;
int flush_reason = 0, flushes = 0;
void queue_flush_locked() { flushes++, batch_flushed = batch_held; }
// ---- the driver ----
uint64_t gpu = 0, want = 0;
int reads = 0, waits = 0;
VkResult read_result = VK_SUCCESS, wait_result = VK_SUCCESS;
VkResult vkGetSemaphoreCounterValue(int, VkSemaphore s, uint64_t* v) {
    CHECK(s == rec_timeline);
    reads++;
    if (read_result != VK_SUCCESS) return read_result;
    *v = gpu;
    return VK_SUCCESS;
}
VkResult vkWaitSemaphores(int, const VkSemaphoreWaitInfo* wi, uint64_t timeout) {
    CHECK(wi->sType == VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO && wi->semaphoreCount == 1 && wi->pSemaphores[0] == rec_timeline);
    CHECK(*wi->pValues == want && timeout == UINT64_MAX);   // (the slot's own number, exactly)
    CHECK(batch_flushed >= batch_held);                      // (a held submit sent before its wait)
    waits++;
    if (wait_result != VK_SUCCESS) return wait_result;
    gpu = std::max(gpu, want);
    return VK_SUCCESS;
}
[[noreturn]] void device_lost(const char* = nullptr) { std::printf("device_lost\n"); std::fflush(stdout); std::_Exit(4); }
[[noreturn]] void replay_fatal(const char* why) { std::printf("FATAL: %s\n", why); std::fflush(stdout); std::_Exit(3); }
/* DONE */
/* FREE */
int main(int argc, char** argv) {
    CHECK(argc == 2);
    const char* c = argv[1];
    Recording r;
    r.submitted = true, r.seq = 7;
    if (!std::strcmp(c, "reached")) {   // (the GPU is past it: one read, no wait; an older number then no driver call)
        gpu = 9;
        CHECK(slot_free_by_seq(r) && reads == 1 && !waits && !r.seq && !r.submitted && rec_done_seen == 9);
        Recording old;
        old.submitted = true, old.seq = 8;
        CHECK(slot_free_by_seq(old) && reads == 1 && !waits && !old.submitted);
    } else if (!std::strcmp(c, "wait")) {   // (not reached: waited for, exactly)
        gpu = 6, want = 7;
        CHECK(slot_free_by_seq(r) && reads == 1 && waits == 1 && !r.seq && !r.submitted && rec_done_seen == 7 && !flushes);
    } else if (!std::strcmp(c, "held")) {   // (its batch still held: sent first, then waited for)
        gpu = 6, want = 7, r.batch = 2, batch_held = 2, batch_flushed = 1;
        CHECK(slot_free_by_seq(r) && flushes == 1 && flush_reason == FR_SLOT && waits == 1 && !r.batch && !r.submitted);
    } else if (!std::strcmp(c, "no-number")) {   // (no number: its fence, recording_wait's own)
        r.seq = 0;
        CHECK(!slot_free_by_seq(r) && !reads && !waits && r.submitted);
    } else {   // (a wait or a read that establishes nothing: the process ends before the slot is freed)
        gpu = 6, want = 7;
        if (!std::strcmp(c, "wait-fails")) wait_result = VK_ERROR_OUT_OF_HOST_MEMORY;
        else if (!std::strcmp(c, "wait-lost")) wait_result = VK_ERROR_DEVICE_LOST;
        else if (!std::strcmp(c, "read-lost")) read_result = VK_ERROR_DEVICE_LOST;
        else return 2;
        slot_free_by_seq(r);
        std::fprintf(stderr, "FAIL: the slot was freed though its recording's completion was not established\n");
        return 1;
    }
    std::printf("ok %s\n", c);
    return 0;
}
"""
# (the slot's cases: the exit each must give; 0 passes, 3 replay_fatal, 4 device_lost)
SLOT_CASES = (("reached", 0), ("wait", 0), ("held", 0), ("no-number", 0), ("wait-fails", 3), ("wait-lost", 4), ("read-lost", 4))

SWITCH_MAIN = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "gpu/vk/compat/longshot_env.h"
static void logf(const char*, ...) {}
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
# (unset: on; empty, 0, off or no: off; any other value: on)
KILL_ON = ((None, 1), ("", 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0), ("no", 0))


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
    raise SystemExit("test_slot_by_timeline: no C++ compiler (pass --cxx or set CXX)")


def build(cxx, temp, name, source, *flags):
    src, exe = Path(temp) / (name + ".cpp"), Path(temp) / (name + ".exe")   # (llvm-mingw's name; any name runs on Linux)
    src.write_text(source, encoding="utf-8")
    subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", *flags, str(src), "-o", str(exe)], check=True)
    return exe


def check_times(cxx, temp, replay):
    times = (TIMES.replace("/* NOTE */", block(replay, "void gpu_time_note(const Recording& r, uint64_t t0, uint64_t t1) {"))
             .replace("/* COLLECT */", block(replay, "void gpu_time_collect_done() {")))
    exe = build(cxx, temp, "gpu_times", times)
    r = subprocess.run([str(exe)], text=True, capture_output=True, timeout=30)
    print(r.stdout, end="")
    need(not r.returncode, (r.stderr or "gpu_times exit %d" % r.returncode).strip())
    for case in ("lost-counter", "lost-query"):
        r = subprocess.run([str(exe), case], text=True, capture_output=True, timeout=30)
        need(r.returncode == 4 and r.stdout.strip() == "device_lost", "%s: %s" % (case, (r.stderr or "exit %d" % r.returncode).strip()))
    print("PASS: a lost device seen by the timestamps' collection goes to device_lost()")


def check_slots(cxx, temp, replay):
    """The real rec_done and slot_free_by_seq, each case in a fresh process, with the exit it must give"""
    slots = SLOTS.replace("/* DONE */", block(replay, "bool rec_done(uint64_t seq) {")).replace(
        "/* FREE */", block(replay, "bool slot_free_by_seq(Recording& r) {"))
    exe = build(cxx, temp, "slots", slots, "-Wno-missing-field-initializers")
    for case, code in SLOT_CASES:
        r = subprocess.run([str(exe), case], text=True, capture_output=True, timeout=30)
        need(r.returncode == code, "slot %s: exit %d, want %d: %s" % (case, r.returncode, code, (r.stderr or r.stdout).strip()))
    print("PASS: a slot is free again by its recording's number only once its completion is established")


def check_switch_read(cxx, temp, replay):
    """RX_VK_SLOT_BY_TIMELINE as the source reads it, each case in a fresh process with the variable unset or set in the child's
    environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    exe = build(cxx, temp, "switch", SWITCH_MAIN.replace("@FN@", block(replay, "bool slot_by_timeline_on() {"))
                .replace("@CALL@", "slot_by_timeline_on()"), "-I", str(ROOT))
    for value, want in KILL_ON:
        env = {k: v for k, v in os.environ.items() if k.upper() != NAME}
        if value is not None:
            env[NAME] = value
        for _ in range(2):
            r = subprocess.run([str(exe), NAME, "0" if want else "1"], env=env, capture_output=True, text=True)
            need(not r.returncode and r.stdout.split() == [str(want), str(want)],
                 "%s=%r: read %s, want %d at both reads (fresh process, read once) %s" % (NAME, value, r.stdout.split(), want,
                                                                                         r.stderr.strip()))
    print("PASS: %s read once: %s" % (NAME, ", ".join("unset" if v is None else repr(v) for v, _ in KILL_ON)))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    cxx = compiler(a.cxx)
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    fails = []
    with tempfile.TemporaryDirectory(prefix="submit-batch-") as temp:
        for check in (check_switch_read, check_times, check_slots):   # (each one, whatever the one before gave)
            try:
                check(cxx, temp, replay)
            except SystemExit as e:
                fails.append(str(e))
    need(not fails, "\n".join(fails))
    collect = block(replay, "void gpu_time_collect(Recording& r) {")
    need("gpu_time_note(r, t[0], t[1]);" in collect and "fo_collect(r, t);" in collect,
         "a slot read as it comes round is no longer counted by gpu_time_note, as the ones read once a present are")

    switch = block(replay, "bool slot_by_timeline_on() {")
    need('env_on_or("RX_VK_SLOT_BY_TIMELINE", 1)' in switch and "static const bool v = [] {" in switch,
         "RX_VK_SLOT_BY_TIMELINE is not read once, on unless =0")
    need(replay.count('"RX_VK_SLOT_BY_TIMELINE"') == 1, "RX_VK_SLOT_BY_TIMELINE is read somewhere else too")

    # ---- a slot free again by its recording's number ----
    submit = block(replay, "void submit_recording(")
    need("const bool by_seq = seq && slot_by_timeline_on();" in submit and "by_seq ? VkFence(VK_NULL_HANDLE) : r.fence" in submit
         and "r.seq = r.submitted && by_seq ? seq : 0;" in submit and "r.seq = by_seq ? seq : 0;" in submit,
         "submit_recording no longer gives a slot its recording's number in place of the fence, behind the switch")
    part = block(replay, "void part_submit(const PartSubmit& s) {")
    need("const bool by_seq = s.seq && slot_by_timeline_on();" in part and "by_seq ? VkFence(VK_NULL_HANDLE) : r.fence" in part
         and "r.seq = r.submitted && by_seq ? s.seq : 0;" in part and "r.seq = s.seq && slot_by_timeline_on() ? s.seq : 0;" in part,
         "part_submit (the recorder thread's) no longer gives a slot its recording's number in place of the fence")
    wait = block(replay, "void recording_wait(")
    need(wait.index("if (!r.submitted) return;") < wait.index("if (slot_free_by_seq(r)) return;") < wait.index("vkWaitForFences"),
         "recording_wait no longer asks slot_free_by_seq before the fence")
    free = block(replay, "bool slot_free_by_seq(Recording& r) {")
    need("if (!r.seq) return false;" in free and "if (batch_flushed < r.batch) flush_reason = FR_SLOT, queue_flush_locked();" in free,
         "a slot's wait by its recording's number no longer sends a held submit first, or takes a slot that has no number")

    # ---- the timestamps ----
    end = block(replay, "void gpu_time_end(Recording& r) {")
    need("ts_seq[r.slot] = rec_timeline ? rec_seq + 1 : 0;" in end and replay.count("gpu_time_end(r);") == 1
         and submit.index("gpu_time_end(r);") < submit.index("seq = ++rec_seq;"),
         "a slot's timestamps are no longer noted with the number submit_recording gives their recording next")
    need("gpu_time_collect_done();" in block(replay, "void log_frame_stats() {"), "the timestamps are no longer collected once a present")
    print("PASS: RX_VK_SLOT_BY_TIMELINE")


if __name__ == "__main__":
    main()
