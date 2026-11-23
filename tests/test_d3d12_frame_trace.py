"""The Direct3D 12 back end's frame trace (gpu/d3d12/d3d_present.cpp FrameTrace, RX_VK_FRAME_TRACE=1): a line a present
that scripts/devtools/ab.py (dev.py ab) and scripts/profiling/ab.py (perf.py ab) read as they read the Vulkan back end's, so
that an A/B within one run (HOS_AB, host/hos_ab.c) measures the D3D12 back end too.

FrameTrace is cut out of the source, and with it the sums it reads (gpu/d3d12/d3d_replay.cpp: work_add, work_add_n, work_ran,
work_totals, and work_report, whose 5 s window is reset as the run goes on), over the real Work and WorkTotals
(gpu/d3d12/d3d_internal.h) and the real MkwVkHost (gpu/vk/vk_api.h). A made-up run adds work through work_add and work_add_n
before each present, on a stand-in host whose clock and A/B answers it sets. It checks:
  - no line at the first present, then a line a present: its number, the time since the last present, and in each column
    what was added since the last present, never the sums (the loading before the first present is in them): the waits for
    translations and pipelines (one at a time, and several at once), the draws, dispatches and mesh draws left out, the
    translations' time, the pipelines' (compute ones too), the uploads and their MB, the replay's runs, its waits for ring
    space, the uploads' time, the draws seen and the dispatches recorded (draws_recorded, dispatches_recorded), the command
    lists sent and their time, the waits for a list's slot, the present's wait for the replay's lock and
    its time under it, the menu's frame, the last present's end, the CPU's writes collected; a kind no column shows (ASTC
    decodes) in none;
  - the game's frame as the FPS counter's Breakdown split it (fps_last_frame at the present), each part in its column as
    it is; the game's main thread's CPU, blocked and virtual-core times (MkwVkHost.main_thread_times), what they grew by
    since the last present, never the sums, and 0 from a host older than version 27, which is not asked;
  - ab_side the host's answer for the frame from the last present to this one (MkwVkHost.ab_frame asked with the two
    presents on the host's clock), at_ns the present on the host's clock; -1, and ab_frame never asked, from a host older
    than version 34 or one without ab_frame;
  - the replay's runs' detail (work_ran's RunDetail, a stand-in here for the system's calls): replay_runs the runs measured,
    replay_cpu_ms the share of each run's time the thread ran (its cycles over the time stamp counter's) times the run's
    time, none for a run without the counter's, replay_slow_ms the time of the runs begun on a slower core,
    replay_watcher_ms the watcher's, each what it grew by since the last present; a run without the detail (before the
    trace was on) in replay_ms alone; the pools opened in place and their time (pools_opened, pool_open_ms);
  - with no file (the switch off) nothing is written and the host is not asked;
  - the lines read back with dev.py ab's read_trace, cold (a frame that made a pipeline, translated or waited is cold; one
    of quiet uploads and ring waits is not), settled and in_run_stats (each side's frames and mean as made up), and with
    perf.py ab's read_frames (each frame's time and side as written).
Then broken variants must fail: the sums written instead of their differences, the frame's start not given to ab_frame, the
host's version not checked, the compute pipelines left out of pipelines_ms, work_add's or work_add_n's count not summed,
the replay's runs not summed, the sums reset with work_report's window, the main thread's sums written instead of their
differences, its times asked of a host older than version 27, the Breakdown's parts in each other's columns, the draws'
sum written instead of what it grew by, the
lists' sending time and the slots' waits in each other's columns, the present's wait for the lock and its time under it in
each other's columns, the runs' count written instead of what it grew by, the runs' cycles written as their CPU time, every
run's time counted as a slower core's, the slower cores' time and the watcher's in each other's columns, the runs without
the detail counted.
The call in present (after the swapchain's Present, before the presented frame is retired, under replay_mu) and the file's
place (frames.csv in HOS_PROFILE_DIR, else logs/longshot_frames.csv) are read from the source.

    python -I -B tests/test_d3d12_frame_trace.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from devtools import ab   # noqa: E402
from profiling import ab as abtrace   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"
REPLAY = ROOT / "gpu" / "d3d12" / "d3d_replay.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
MB = 1048576
PARTS = ["game_ms", "render_ms", "gpu_wait_ms", "pace_ms", "wait_render_ms", "wait_gpu_ms", "wait_main_ms"]   # (fps_stats::Part)
MAIN = ["main_vcore_ms", "main_blocked_ms", "main_cpu_ms"]   # (main_thread_times' out[0], [1], [2])
HEADER = ["frame", "ms", "pipe_waits", "pipe_wait_ms", "left_out", "translate_ms", "pipelines_ms", "uploads", "upload_mb",
          "uploads_ms", "replay_ms", "draws", "dispatches", "ring_wait_ms", "lists", "send_ms", "slot_wait_ms",
          "present_lock_ms", "present_ms", "menu_ms",
          "frame_end_ms", "collect_ms"] + PARTS + ["main_cpu_ms", "main_blocked_ms", "main_vcore_ms", "at_ns", "ab_side",
                                       "replay_runs", "replay_cpu_ms", "replay_slow_ms", "replay_watcher_ms",
                                       "pools_opened", "pool_open_ms"]

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#include "fps_stats.h"
#include "vk_api.h"

namespace mkwvk {
fps_stats::Frame frame_now;   // (the step's Breakdown: what fps_last_frame gives at its present)
fps_stats::Frame fps_last_frame() { return frame_now; }
}  // namespace mkwvk

namespace d3d {
%(work)s
int64_t steady_now;   // (the fixture's steady clock: work_report's window)
int64_t work_clock() { return steady_now; }
void inplace_flush() {}
// (work_add's: whether a kind's time was spent inside a replay run, WorkTotals in_replay; none here)
int pin_depth = 0;
bool job_run_in_wait() { return false; }
std::string rings_line() { return std::string(); }
int reports;
void log_long(const std::string&) { reports++; }
// (RunDetail, d3d_replay.cpp: a run's start for the frame trace's detail; here what the step gives, without the system's calls)
struct RunDetail {
    struct Took {
        int64_t cycles = 0, tsc = 0;
    };
    bool on = false, slow = false, watcher = false;
    int64_t cycles = 0, tsc = 0;
    Took took() const { return {cycles, tsc}; }
};
%(replay)s
int64_t host_clock;
int now_asked;
int64_t host_now() { return now_asked++, host_clock; }
int ab_answer = -1;
std::vector<std::pair<int64_t, int64_t>> ab_asked;
int host_ab_frame(int64_t from_ns, int64_t to_ns) { return ab_asked.push_back({from_ns, to_ns}), ab_answer; }
int64_t draws_now, dispatches_now;   // (the op stream's draws seen and the dispatches recorded so far: the step's)
int64_t draws_recorded() { return draws_now; }
int64_t dispatches_recorded() { return dispatches_now; }
int64_t main_now[3];   // (the main thread's sums the host gives: the step's)
int main_asked;
int host_main_thread_times(int64_t out[3]) {
    main_asked++;
    for (int i = 0; i < 3; i++) out[i] = main_now[i];
    return 1;
}
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
%(trace)s;
}  // namespace d3d

using namespace d3d;

struct Add { Work kind; int64_t each_ns, n, each_amount; bool at_once; };
struct Run { int64_t ns; bool on, slow, watcher; int64_t cycles, tsc; };
struct Step { int64_t now, at; int answer; std::vector<Run> runs; std::vector<Add> adds; float parts[mkwvk::fps_stats::kParts];
              int64_t main[3]; int64_t draws, dispatches; };
static const std::vector<Step> steps = {
%(steps)s
};

// argv[1]: the trace's path, - for none (the switch off); argv[2]: the host's version; argv[3]: 1 when it has ab_frame
int main(int argc, char** argv) {
    if (argc < 4) return 2;
    host_table.version = (uint32_t)atoi(argv[2]);
    host_table.now_ns = host_now;
    host_table.ab_frame = atoi(argv[3]) ? host_ab_frame : nullptr;
    host_table.main_thread_times = host_main_thread_times;   // (set whatever the version: a version check keeps it unasked)
    FrameTrace trace;
    if (strcmp(argv[1], "-") != 0) {
        trace.f = fopen(argv[1], "w");
        if (!trace.f) return 3;
        fputs(FrameTrace::header(), trace.f);
    }
    int64_t number = 0;
    for (const Step& s : steps) {
        for (const Add& a : s.adds) {
            if (a.at_once) work_add_n(a.kind, a.n, a.each_ns * a.n, a.each_ns, a.each_amount * a.n);
            else
                for (int64_t i = 0; i < a.n; i++) work_add(a.kind, a.each_ns, a.each_amount);
        }
        for (const Run& r : s.runs) {
            RunDetail d;
            d.on = r.on, d.slow = r.slow, d.watcher = r.watcher, d.cycles = r.cycles, d.tsc = r.tsc;
            work_ran(r.ns, d);
        }
        steady_now = s.now;
        work_report();   // (its line and its window's reset every 5 s; the sums go on)
        host_clock = s.at, ab_answer = s.answer;
        for (int i = 0; i < mkwvk::fps_stats::kParts; i++) mkwvk::frame_now.part[i] = s.parts[i];
        for (int i = 0; i < 3; i++) main_now[i] = s.main[i];
        draws_now = s.draws, dispatches_now = s.dispatches;
        trace.present(++number, s.now);
    }
    if (trace.f) fclose(trace.f);
    printf("now_ns %%d\nreports %%d\nmain %%d\n", now_asked, reports, main_asked);
    for (const auto& c : ab_asked) printf("ab_frame %%lld %%lld\n", (long long)c.first, (long long)c.second);
    return 0;
}
"""


def runs_of(replay, i):
    """A step's replay of `replay` ns as runs (ns, detail on, begun on a slower core, the watcher's, cycles, counter): the
    detail on in each, the runs' share on the CPU, their cores and threads different from step to step (step i), one run
    without the counter's ticks (no CPU time) now and then"""
    a = replay // 4
    return [(a, True, i % 3 == 1, True, a // 2, a),                       # (half of it on the CPU)
            (a, True, False, i % 2 == 0, 3 * a // 4, a),                  # (three quarters)
            (replay - 2 * a - 1000, True, i % 4 == 2, True, 9 * a, 10 * a),   # (nine tenths, the counter's ticks not the ns)
            (1000, True, True, False, 7, 0 if i % 5 == 3 else 7)] + (     # (a short run, the counter's ticks at times 0)
        [(500_000, False, True, True, 400_000, 500_000)] if i % 6 == 4 else [])   # (now and then one without the detail)


def scenario():
    """The made-up run: before each present, [(kind, ns each, how many, amount each, at once: work_add_n)], the replay's runs
    (runs_of), then the present on the steady clock and the host's, and the host's A/B answer for the frame"""
    steps = []
    now, at = 10_000_000_000, 500_000_000_000
    main = [0, 0, 0]   # (the main thread's sums: a virtual core's waits, blocked, on the CPU)
    ops = [0, 0]   # (the draws seen and the dispatches recorded so far)

    def step(ms, answer, replay, adds):
        nonlocal now, at
        now += int(ms * 1_000_000)
        at += int(ms * 1_000_000) + 1000   # (the host's clock is its own)
        i = len(steps)
        # (the Breakdown's parts, each its own, of 2 decimals as written; and what the main thread did, the loading's sums
        # first)
        parts = [ms / 2 + 0.25, 3.5 + i % 3, 1.25 * (i % 2), 0.5, 0.75 * (i % 4 == 1), 2.0 * (i % 5 == 2), 0.25 * (i % 3 == 0)]
        for k, grow in enumerate((100_000 * (i % 4), 2_000_000 + 10_000 * i, 6_000_000 + 1_000 * i)):
            main[k] += grow if i else grow * 900
        ops[0] += 1200 + 37 * i if i else 90_000
        ops[1] += 150 + (i % 7) if i else 8_000
        # (the loading's runs before the trace was on: no detail)
        runs = runs_of(replay, i) if i else [(replay, False, True, True, replay, replay)]
        steps.append({"now": now, "at": at, "answer": answer, "runs": runs, "adds": adds, "parts": parts,
                      "main": list(main), "draws": ops[0], "dispatches": ops[1]})

    # (the loading before the first present: sums the trace never writes)
    step(0, -1, 4_000_000_000, [("kWorkTranslate", 60_000_000, 40, 0, False), ("kWorkPipeline", 7_000_000, 120, 0, False),
                                ("kWorkWaitPipeline", 40_000_000, 7, 0, False), ("kWorkUpload", 1_000_000, 300, MB, False),
                                ("kWorkLeftPending", 0, 55, 0, False), ("kWorkRingWait", 3_000_000, 9, 0, False)])
    # (a frame that did all of it; ASTC decodes are in no column)
    step(16.7, -1, 9_000_000, [("kWorkTranslate", 1_250_000, 2, 0, False), ("kWorkPipeline", 3_000_000, 1, 0, False),
                               ("kWorkCompute", 1_000_000, 1, 0, False), ("kWorkWaitProgram", 400_000, 1, 0, False),
                               ("kWorkWaitPipeline", 550_000, 2, 0, True), ("kWorkLeftPending", 0, 3, 0, False),
                               ("kWorkLeftDispatch", 0, 1, 0, False), ("kWorkLeftMesh", 0, 2, 0, False),
                               ("kWorkUpload", 375_000, 4, MB // 2, False), ("kWorkRingWait", 250_000, 1, 0, False),
                               ("kWorkAstc", 2_000_000, 3, 1000, False), ("kWorkSend", 120_000, 5, 0, False),
                               ("kWorkSlotWait", 3_500_000, 1, 0, False), ("kWorkPresentLock", 2_250_000, 1, 0, False),
                               ("kWorkPresent", 1_750_000, 1, 0, False), ("kWorkMenu", 310_000, 1, 0, False),
                               ("kWorkFrameEnd", 640_000, 1, 0, False), ("kWorkCollect", 45_000, 6, 8192, False),
                               ("kWorkPoolOpen", 1_500_000, 3, 4 * MB, False)])
    # (cold by one sign alone each: a compute pipeline made, a translation, a wait for a program)
    step(33.4, -1, 8_000_000, [("kWorkCompute", 1_500_000, 1, 0, False)])
    step(33.4, -1, 8_000_000, [("kWorkTranslate", 1_200_000, 1, 0, False)])
    step(33.4, -1, 8_000_000, [("kWorkWaitProgram", 50_000, 1, 0, False)])
    # (quiet: three frames in the A/B's warm-up, then five periods of ten frames, sides 0 and 1 in turn, each period's first
    # frame a transition (side + 2); side 0's frames 100 ms, side 1's 110 ms; uploads and ring waits, which are not cold)
    for _ in range(3):
        step(100, -1, 8_000_000, [("kWorkUpload", 300_000, 2, 65536, False)])
    for period in range(5):
        side = period % 2
        for k in range(10):
            step(110 if side else 100, side + (2 if k == 0 else 0), 8_000_000,
                 [("kWorkRingWait", 20_000, 1, 0, False)] if k % 3 == 0 else [])
    return steps


def steps_code(steps):
    out = []
    for s in steps:
        adds = ", ".join("{%s, %d, %d, %d, %s}" % (k, ns, n, amount, "true" if once else "false")
                         for k, ns, n, amount, once in s["adds"])
        parts = ", ".join("%.2ff" % v for v in s["parts"])
        runs = ", ".join("{%d, %s, %s, %s, %d, %d}" % (ns, *("true" if b else "false" for b in (on, slow, watcher)), cycles, tsc)
                         for ns, on, slow, watcher, cycles, tsc in s["runs"])
        out.append("    {%d, %d, %d, {%s}, {%s}, {%s}, {%d, %d, %d}, %d, %d}," % (
            s["now"], s["at"], s["answer"], runs, adds, parts, *s["main"], s["draws"], s["dispatches"]))
    return "\n".join(out)


def expected(steps, sides, mains=True):
    """The lines: one a present after the first, from what was added before it; the main thread's columns 0 from a host
    without its times (mains False)"""
    rows = []
    for i in range(1, len(steps)):
        s, last = steps[i], steps[i - 1]

        def n(*kinds):
            return sum(c for k, _, c, _, _ in s["adds"] if k in kinds)

        def ms(*kinds):
            return sum(ns * c for k, ns, c, _, _ in s["adds"] if k in kinds) / 1e6

        rows.append({"frame": i + 1, "ms": (s["now"] - last["now"]) / 1e6,
                     "pipe_waits": n("kWorkWaitProgram", "kWorkWaitPipeline"),
                     "pipe_wait_ms": ms("kWorkWaitProgram", "kWorkWaitPipeline"),
                     "left_out": n("kWorkLeftPending", "kWorkLeftDispatch", "kWorkLeftMesh"),
                     "translate_ms": ms("kWorkTranslate"), "pipelines_ms": ms("kWorkPipeline", "kWorkCompute"),
                     "uploads": n("kWorkUpload"),
                     "upload_mb": sum(a * c for k, _, c, a, _ in s["adds"] if k == "kWorkUpload") / MB,
                     "uploads_ms": ms("kWorkUpload"), "draws": s["draws"] - last["draws"],
                     "dispatches": s["dispatches"] - last["dispatches"],
                     "replay_ms": sum(r[0] for r in s["runs"]) / 1e6, "ring_wait_ms": ms("kWorkRingWait"),
                     "lists": n("kWorkSend"),
                     "send_ms": ms("kWorkSend"), "slot_wait_ms": ms("kWorkSlotWait"),
                     "present_lock_ms": ms("kWorkPresentLock"), "present_ms": ms("kWorkPresent"), "menu_ms": ms("kWorkMenu"),
                     "frame_end_ms": ms("kWorkFrameEnd"), "collect_ms": ms("kWorkCollect"), "at_ns": s["at"],
                     "ab_side": s["answer"] if sides else -1,
                     "replay_runs": sum(1 for r in s["runs"] if r[1]),
                     "replay_cpu_ms": sum(int(c / t * ns) for ns, on, _, _, c, t in s["runs"] if on and t > 0) / 1e6,
                     "replay_slow_ms": sum(r[0] for r in s["runs"] if r[1] and r[2]) / 1e6,
                     "replay_watcher_ms": sum(r[0] for r in s["runs"] if r[1] and r[3]) / 1e6,
                     "pools_opened": n("kWorkPoolOpen"), "pool_open_ms": ms("kWorkPoolOpen")})
        rows[-1].update(zip(PARTS, s["parts"]))
        rows[-1].update((k, (s["main"][j] - last["main"][j]) / 1e6 if mains else 0) for j, k in enumerate(MAIN))
    return rows


def run(command, timeout=300):
    r = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def compare(path, want, problems, what):
    rows = ab.read_trace(str(path))
    with open(path, encoding="utf-8") as f:
        header = f.readline().strip().split(",")
    if header != HEADER:
        problems.append("%s: the header is %s, not %s" % (what, header, HEADER))
        return rows
    if len(rows) != len(want):
        problems.append("%s: %d lines, not %d (one a present after the first)" % (what, len(rows), len(want)))
        return rows
    for got, w in zip(rows, want):
        for k, v in w.items():
            g = ab.num(got, k)
            if abs(g - v) > (0 if k in ("frame", "at_ns", "ab_side", "pipe_waits", "left_out", "uploads", "lists", "draws",
                                        "dispatches", "replay_runs", "pools_opened") else 0.006):
                problems.append("%s: frame %d's %s is %s, not %s" % (what, w["frame"], k, got.get(k), v))
                if len(problems) > 12:
                    return rows
    return rows


def readers(rows, path, want, problems):
    """dev.py ab's and perf.py ab's readings of the trace"""
    cold = [ab.cold(r) for r in rows]
    if cold != [True] * 4 + [False] * (len(rows) - 4):
        problems.append("dev.py ab's cold frames are %s, not the first four only" % [i for i, c in enumerate(cold) if c])
    if not ab.settled(rows):
        problems.append("dev.py ab does not find the trace settled after 5.5 s of quiet frames")
    if ab.settled(rows[:4 + 3 + 10], quiet_s=1.35) or not ab.settled(rows[:4 + 3 + 10], quiet_s=1.2):
        problems.append("dev.py ab's settle does not see the cold frames 1.3 s before the end of the trace")
    stats = ab.in_run_stats(rows, "d3d12")[0]
    s0, s1 = stats["sides"]["0"], stats["sides"]["1"]
    if (stats["periods"], stats["periods_left_out"], stats["transition_frames"], stats["outside_frames"]) != (5, 0, 5, 7) or \
            (s0["frames"], s1["frames"]) != (27, 18) or abs(s0["mean_ms"] - 100) > 0.01 or abs(s1["mean_ms"] - 110) > 0.01:
        problems.append("dev.py ab's in_run_stats: %d periods (%d left out), %d transition and %d outside frames, side 0 %d "
                        "frames of %.2f ms, side 1 %d of %.2f, not 5 (0), 5 and 7, 27 of 100 ms and 18 of 110"
                        % (stats["periods"], stats["periods_left_out"], stats["transition_frames"],
                           stats["outside_frames"], s0["frames"], s0["mean_ms"], s1["frames"], s1["mean_ms"]))
    frames = abtrace.read_frames(str(path))
    if [(round(m, 2), v) for m, v in frames] != [(round(w["ms"], 2), w["ab_side"]) for w in want]:
        problems.append("perf.py ab's read_frames gives %s..., not each frame's time and side" % frames[:6])


def check(cxx, folder, cuts, steps, name):
    """What is wrong with the trace built from these cuts (none: it does what the docstring says)"""
    problems = []
    code = HARNESS % dict(cuts, steps=steps_code(steps))
    (folder / (name + ".cpp")).write_text(code, encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-I", str(ROOT / "gpu" / "vk"), str(folder / (name + ".cpp")),
                   "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    if rc:
        return ["it does not build:\n" + out[:3000]]
    ats = [s["at"] for s in steps]
    for what, version, has_ab, sides in (("a host of version 36", 36, 1, True), ("a host of version 33", 33, 1, False),
                                          ("a host without ab_frame", 36, 0, False), ("a host of version 26", 26, 1, False)):
        mains = version >= 27
        path = folder / ("%s-%d-%d.csv" % (name, version, has_ab))
        rc, out = run([str(exe), str(path), str(version), str(has_ab)])
        if rc:
            problems.append("%s: the fixture stopped (%d): %s" % (what, rc, out[:400]))
            continue
        asked = [tuple(int(x) for x in ln.split()[1:]) for ln in out.splitlines() if ln.startswith("ab_frame ")]
        want_asked = list(zip(ats, ats[1:])) if sides else []
        if asked != want_asked:
            problems.append("%s: ab_frame asked %s..., not %s..." % (what, asked[:3], want_asked[:3]))
        if "main %d" % (len(steps) if mains else 0) not in out.splitlines():
            problems.append("%s: the main thread's times not asked once a present, or asked of a host before version 27: %s"
                            % (what, [ln for ln in out.splitlines() if ln.startswith("main ")]))
        if "now_ns %d" % len(steps) not in out.splitlines():
            problems.append("%s: the host's clock not asked once a present: %s" % (what, out.splitlines()[:1]))
        if not any(ln.startswith("reports ") and int(ln.split()[1]) >= 1 for ln in out.splitlines()):
            problems.append("%s: work_report's window never went round in the made-up run: make it longer" % what)
        want = expected(steps, sides, mains)
        rows = compare(path, want, problems, what)
        if sides and not problems:
            readers(rows, path, want, problems)
    rc, out = run([str(exe), "-", "36", "1"])
    if rc or "now_ns 0" not in out.splitlines() or "ab_frame" in out:
        problems.append("with no file, the host was asked: %s" % out[:200])
    return problems


BROKEN = [
    ("the sums written instead of their differences", "trace", "last_ns = now_ns, last_at = at, last = t;",
     "last_ns = now_ns, last_at = at;"),
    ("the frame's start not given to ab_frame", "trace", "host->ab_frame(last_at, at)", "host->ab_frame(0, at)"),
    ("the host's version not checked", "trace", "host->version >= 34 && host->ab_frame ?", "host->ab_frame ?"),
    ("the compute pipelines left out of pipelines_ms", "trace", "ms(kWorkPipeline) + ms(kWorkCompute)", "ms(kWorkPipeline)"),
    ("work_add's count not summed", "replay", "work_sums.ns[kind] += ns, work_sums.n[kind]++,", "work_sums.ns[kind] += ns,"),
    ("work_add_n's count not summed", "replay", "work_sums.n[kind] += n, ", ""),
    ("the replay's runs not summed", "replay", "    work_sums.replay += ns;\n", "\n"),
    ("the sums reset with work_report's window", "replay", "    work = WorkWindow{};\n",
     "    work = WorkWindow{};\n    work_sums = WorkTotals{};\n"),
    ("the main thread's sums written instead of their differences", "trace", "        std::memcpy(last_mt, mt, sizeof mt);\n",
     "\n"),
    ("the main thread's times asked of a host older than version 27", "trace",
     "host->version >= 27 && host->main_thread_times", "host->main_thread_times"),
    ("the Breakdown's parts in each other's columns", "trace", "ff.part[fs::kGame], ff.part[fs::kRender]",
     "ff.part[fs::kRender], ff.part[fs::kGame]"),
    ("the draws' sum written instead of what it grew by", "trace", "        last_draws = draws, last_dispatches = dispatches;\n",
     "        last_dispatches = dispatches;\n"),
    ("the lists' sending time and the slots' waits in each other's columns", "trace",
     "ms(kWorkSend), ms(kWorkSlotWait)", "ms(kWorkSlotWait), ms(kWorkSend)"),
    ("the present's wait for the lock and its time under it in each other's columns", "trace",
     "ms(kWorkPresentLock), ms(kWorkPresent)", "ms(kWorkPresent), ms(kWorkPresentLock)"),
    ("the runs' count written instead of what it grew by", "trace", "(long long)(t.runs - last.runs)", "(long long)t.runs"),
    ("the runs' cycles written as their CPU time", "replay",
     "(int64_t)((double)took.cycles / (double)took.tsc * (double)ns)", "took.cycles"),
    ("every run's time counted as a slower core's", "replay", "    if (d.slow) work_sums.replay_slow += ns;\n",
     "    work_sums.replay_slow += ns;\n"),
    ("the slower cores' time and the watcher's in each other's columns", "trace",
     "(double)(t.replay_slow - last.replay_slow) / 1e6,\n                    (double)(t.replay_watcher - last.replay_watcher) / 1e6",
     "(double)(t.replay_watcher - last.replay_watcher) / 1e6,\n                    (double)(t.replay_slow - last.replay_slow) / 1e6"),
    ("the runs counted with the detail off", "replay", "    if (!d.on) return;\n    work_sums.runs++;\n",
     "    work_sums.runs++;\n    if (!d.on) return;\n"),
]


def source_checks():
    src = PRESENT.read_text(encoding="utf-8")
    problems = []
    present = block(src, "void present(const nvn_tex* t, const int crop[4]) {")
    marks = ["static FrameTrace trace = frame_trace_open();", "std::unique_lock<std::mutex> lk(replay_mu);",
             "swap->Present(sync, tear ? DXGI_PRESENT_ALLOW_TEARING : 0)", "trace.present(number, work_clock());", "retire_add(value, gpu, std::move(after));"]
    at = [present.find(m) for m in marks]
    if -1 in at or at != sorted(at) or present.count("trace.present(") != 1:
        problems.append("present does not trace each present once, after the swapchain's Present and under replay_mu: %s"
                        % dict(zip(marks, at)))
    opened = block(src, "FrameTrace frame_trace_open() {")
    for need in ('env_on("RX_VK_FRAME_TRACE")', 'getenv("HOS_PROFILE_DIR")', '"/frames.csv"',
                 'mkwvk::log_path("longshot_frames.csv")', "fputs(FrameTrace::header(), t.f);"):
        if need not in opened:
            problems.append("frame_trace_open has no %s: the trace's switch, place or header" % need)
    return problems


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each broken variant's first failure")
    args = p.parse_args()
    internal = INTERNAL.read_text(encoding="utf-8")
    replay = REPLAY.read_text(encoding="utf-8")
    present = PRESENT.read_text(encoding="utf-8")
    cuts = {
        "work": "\n".join([block(internal, "enum Work {") + ";", block(internal, "inline bool work_is_count(int k) {"),
                           block(internal, "struct WorkTotals {") + ";"]),
        "replay": "\n".join([between(replay, "enum OpKind {", "\n"),
                             between(replay, "std::mutex work_mu;", "void work_ran(int64_t ns, const RunDetail& d) {"),
                             block(replay, "void work_ran(int64_t ns, const RunDetail& d) {"),
                             block(replay, "void work_report() {"),
                             block(replay, "void work_add(Work kind, int64_t ns, int64_t amount) {"),
                             block(replay, "void work_add_n(Work kind, int64_t n, int64_t ns, int64_t longest, int64_t amount) {"),
                             block(replay, "WorkTotals work_totals() {")]),
        "trace": block(present, "struct FrameTrace {"),
    }
    steps = scenario()
    failed = source_checks()
    with tempfile.TemporaryDirectory(prefix="d3d12-frame-trace-") as temporary:
        folder = Path(temporary)
        problems = check(args.cxx, folder, cuts, steps, "trace")
        if problems:
            failed += ["the frame trace: " + x for x in problems]
        else:
            for i, (what, part, old, new) in enumerate(BROKEN):
                if cuts[part].count(old) != 1:
                    failed.append("the broken variant %r no longer applies (%r is not in the source once): update the test"
                                  % (what, old))
                    continue
                found = check(args.cxx, folder, dict(cuts, **{part: cuts[part].replace(old, new)}), steps, "broken%d" % i)
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found[0].startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found[0]))
                elif args.verbose:
                    print("%s: %s" % (what, found[0]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: the D3D12 frame trace writes each frame's differences, its time and its A/B side as dev.py ab and perf.py "
          "ab read them; %d broken variants fail" % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
