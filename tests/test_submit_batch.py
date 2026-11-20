"""RX_VK_SUBMIT_BATCH (gpu/vk/vk_replay.cpp): fewer driver calls at a recording's end and start. A slot is free again by its
recording's number on the recordings' timeline (no fence in the submit, no wait for and reset of one at each reuse), the
GPU timestamps of every recording that is done are read once a present, a later part of a submission takes the GPU's
progress as last read, and where submits are neither batched nor the recorder thread's a submit thread sends each one.
No game or GPU required.

Compiles, with stand-ins for the driver:

  - gpu_time_collect_done: one vkGetQueryPoolResults for each run of neighbouring slots whose recording the recordings'
    timeline has passed; a slot not done, not on that timeline, or whose query is not there stays for its own read; each
    one read counted as gpu_time_collect counts it (its time, its RX_VK_GPU_TIMELINE line, the A/B's side); nothing with
    the switch off or the frame overlap's tracking on.

(The slot's wait by its number, slot_free_by_seq, runs in tests/test_fsr_uniform_ownership.py through the real
begin_recording and recording_wait.)

Reads the source:

  - submit_recording and part_submit give a slot its recording's number in place of the fence, behind the switch;
  - the submit thread only flushes what is held (queue_flush_for), is kicked where a submit is held, and gives way to
    RX_VK_BATCH, to batched submits (RADV), to the bench and to the recorder thread (which submits each part itself);
  - a slot's timestamps are noted with the number its recording gets next, and collected once a present;
  - only split_part's next recording takes the timeline as last read.

python -I -B tests/test_submit_batch.py [--cxx g++]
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
constexpr VkResult VK_SUCCESS = 0, VK_NOT_READY = 1;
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
bool batch_switch = true, tracking = false;
bool submit_batch_on() { return batch_switch; }
bool fo_tracking() { return tracking; }
// (RX_VK_GPU_TIMELINE's line and the A/B's sides, as gpu_time_collect counts them)
bool gtl_on() { return true; }
int64_t gtl_submit_ns[64];
int gtl_lines = 0;
void gtl_line(char kind, uint64_t value, int64_t, int64_t, int64_t, int64_t slot) { CHECK(kind == 'R' && recordings[slot].value == value); gtl_lines++; }
int rec_mc_mode[kRecordings];
int64_t st_gpu_mc_ns[3];
// ---- the driver: the recordings' timeline, and the query pool (two queries a slot: a value, and whether it is there) ----
uint64_t rec_gpu = 0;
int counter_reads = 0;
VkResult vkGetSemaphoreCounterValue(int, VkSemaphore, uint64_t* v) {
    counter_reads++;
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
int main() {
    for (int s = 0; s < kRecordings; s++) recordings[s].slot = s, rec_mc_mode[s] = -1;
    gpu_time_collect_done();
    CHECK(calls.empty() && !counter_reads);   // (nothing pending: no driver call at all)
    // slots 3, 4 and 5, the recordings 10, 11 and 12; the GPU is past 11
    slot(3, 10, 100, 150), slot(4, 11, 200, 290), slot(5, 12, 300, 400);
    rec_mc_mode[4] = 1;   // (made on the A/B's second side)
    rec_gpu = 11;
    gpu_time_collect_done();
    CHECK(calls.size() == 1 && calls[0].first == 6 && calls[0].count == 4 && counter_reads == 1);
    CHECK(!ts_pending[3] && !ts_pending[4] && ts_pending[5] && rec_done_seen == 11);
    CHECK(st_gpu_ns == 50 + 90 && st_gpu_max_ns == 90 && gtl_lines == 2 && st_gpu_mc_ns[1] == 90 && !st_gpu_mc_ns[0]);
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
    const int lines = gtl_lines;
    slot(30, 27, 500, 500);
    gpu_time_collect_done();
    CHECK(calls.size() == 1 && !ts_pending[30] && st_gpu_ns == 240 + 16 + 11 && gtl_lines == lines);
    // the frame overlap's tracking on: nothing here; each slot is read when it comes round, in order
    calls.clear();
    const int reads = counter_reads;
    tracking = true;
    slot(31, 28, 0, 50);
    gpu_time_collect_done();
    CHECK(calls.empty() && counter_reads == reads && ts_pending[31]);
    // RX_VK_SUBMIT_BATCH=0: nothing here; each slot is read when it comes round, as before
    tracking = false, batch_switch = false;
    gpu_time_collect_done();
    CHECK(calls.empty() && counter_reads == reads && ts_pending[31]);
    std::printf("PASS: the timestamps of the recordings that are done are read in one call a run of slots\n");
    return 0;
}
"""


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


def compiled(cxx, name, source):
    with tempfile.TemporaryDirectory(prefix="submit-batch-") as temp:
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
    check_switch_read(a.cxx, "gpu/vk/vk_replay.cpp", "bool submit_batch_on() {", "submit_batch_on()", "RX_VK_SUBMIT_BATCH", KILL_ON)
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")

    times = (TIMES.replace("/* NOTE */", block(replay, "void gpu_time_note(const Recording& r, uint64_t t0, uint64_t t1) {"))
             .replace("/* COLLECT */", block(replay, "void gpu_time_collect_done() {")))
    compiled(a.cxx, "gpu_times", times)
    collect = block(replay, "void gpu_time_collect(Recording& r) {")
    need("gpu_time_note(r, t[0], t[1]);" in collect and "fo_collect(r, t);" in collect,
         "a slot read as it comes round is no longer counted by gpu_time_note, as the ones read once a present are")

    switch = block(replay, "bool submit_batch_on() {")
    need('env_on_or("RX_VK_SUBMIT_BATCH", 1)' in switch and "static const bool v = [] {" in switch,
         "RX_VK_SUBMIT_BATCH is not read once, on unless =0")
    need(replay.count('"RX_VK_SUBMIT_BATCH"') == 1, "RX_VK_SUBMIT_BATCH is read somewhere else too")

    # ---- a slot free again by its recording's number ----
    submit = block(replay, "void submit_recording(")
    need("const bool by_seq = seq && submit_batch_on();" in submit and "by_seq ? VkFence(VK_NULL_HANDLE) : r.fence" in submit
         and "r.seq = r.submitted && by_seq ? seq : 0;" in submit and "r.seq = by_seq ? seq : 0;" in submit,
         "submit_recording no longer gives a slot its recording's number in place of the fence, behind the switch")
    part = block(replay, "void part_submit(const PartSubmit& s) {")
    need("const bool by_seq = s.seq && submit_batch_on();" in part and "by_seq ? VkFence(VK_NULL_HANDLE) : r.fence" in part
         and "r.seq = r.submitted && by_seq ? s.seq : 0;" in part and "r.seq = s.seq && submit_batch_on() ? s.seq : 0;" in part,
         "part_submit (the recorder thread's) no longer gives a slot its recording's number in place of the fence")
    wait = block(replay, "void recording_wait(")
    need(wait.index("if (!r.submitted) return;") < wait.index("if (slot_free_by_seq(r)) return;") < wait.index("vkWaitForFences"),
         "recording_wait no longer asks slot_free_by_seq before the fence")
    free = block(replay, "bool slot_free_by_seq(Recording& r) {")
    need("if (!r.seq) return false;" in free and "if (batch_flushed < r.batch) flush_reason = FR_SLOT, queue_flush_locked();" in free,
         "a slot's wait by its recording's number no longer sends a held submit first, or takes a slot that has no number")

    # ---- the submit thread ----
    thread = block(replay, "void submit_thread_main() {")
    need("queue_flush_for(FR_OTHER);" in thread and "vkQueueSubmit2" not in thread and "queue_flush_locked" not in thread,
         "the submit thread does more than flush what is held, under dev.present_mu")
    need("return pend_held.load(std::memory_order_acquire);" in thread, "the submit thread no longer sleeps until a submit is held")
    need(replay.count("submit_thread_kick();") == 1 and "if (!pend.cbs.empty()) submit_thread_kick();" in submit,
         "the submit thread is kicked somewhere else than where submit_recording holds a submit")
    need("submit_thread_kick" not in part, "the recorder thread's part submits are its own: no submit thread there")
    on = block(replay, "bool submit_thread_on() {")
    for word in ("submit_batch_on()", "!dev.policy.set(Sw::batch_submits)", "!batch_wanted()", '!getenv("RX_VK_BENCH")',
                 "rec::mode() != rec::THREAD"):
        need(word in on, "the submit thread no longer gives way to RX_VK_BATCH, batched submits, the bench or the recorder "
             "thread (%s)" % word)
    need("return (batch_wanted() || submit_thread_on()) && batch_tl != VK_NULL_HANDLE;" in block(replay, "bool batch_on() {"),
         "a submit for the submit thread is not held as a batched one")

    # ---- the timestamps, and the timeline as last read ----
    end = block(replay, "void gpu_time_end(Recording& r) {")
    need("ts_seq[r.slot] = rec_timeline ? rec_seq + 1 : 0;" in end and replay.count("gpu_time_end(r);") == 1
         and submit.index("gpu_time_end(r);") < submit.index("seq = ++rec_seq;"),
         "a slot's timestamps are no longer noted with the number submit_recording gives their recording next")
    need("gpu_time_collect_done();" in block(replay, "void log_frame_stats() {"), "the timestamps are no longer collected once a present")
    later = block(replay, "uint64_t completed_for_recording() {")
    need("rec_is_part && submit_batch_on() ? completed_seen.load(std::memory_order_relaxed) : completed()" in later,
         "only a later part of a submission, behind the switch, may take the timeline as last read")
    need("completed_for_recording()" in block(replay, "Recording& begin_recording(uint64_t value) {"),
         "begin_recording no longer asks completed_for_recording")
    split = block(replay, "void split_part(VkCommandBuffer& cmd) {")
    need(split.index("rec_is_part = true;") < split.index("begin_recording(rec_cur_value);") < split.index("rec_is_part = false;")
         and replay.count("rec_is_part = true;") == 1, "rec_is_part is set outside split_part's begin")
    print("PASS: RX_VK_SUBMIT_BATCH")


if __name__ == "__main__":
    main()
