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
    space; a kind no column shows (ASTC decodes) in none;
  - ab_side the host's answer for the frame from the last present to this one (MkwVkHost.ab_frame asked with the two
    presents on the host's clock), at_ns the present on the host's clock; -1, and ab_frame never asked, from a host older
    than version 34 or one without ab_frame;
  - with no file (the switch off) nothing is written and the host is not asked;
  - the lines read back with dev.py ab's read_trace, cold (a frame that made a pipeline, translated or waited is cold; one
    of quiet uploads and ring waits is not), settled and in_run_stats (each side's frames and mean as made up), and with
    perf.py ab's read_frames (each frame's time and side as written).
Then broken variants must fail: the sums written instead of their differences, the frame's start not given to ab_frame, the
host's version not checked, the compute pipelines left out of pipelines_ms, work_add's or work_add_n's count not summed,
the replay's runs not summed, the sums reset with work_report's window.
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
HEADER = ["frame", "ms", "pipe_waits", "pipe_wait_ms", "left_out", "translate_ms", "pipelines_ms", "uploads", "upload_mb",
          "replay_ms", "ring_wait_ms", "at_ns", "ab_side"]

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

#include "vk_api.h"

namespace d3d {
%(work)s
int64_t steady_now;   // (the fixture's steady clock: work_report's window)
int64_t work_clock() { return steady_now; }
void inplace_flush() {}
std::string rings_line() { return std::string(); }
int reports;
void log_long(const std::string&) { reports++; }
%(replay)s
int64_t host_clock;
int now_asked;
int64_t host_now() { return now_asked++, host_clock; }
int ab_answer = -1;
std::vector<std::pair<int64_t, int64_t>> ab_asked;
int host_ab_frame(int64_t from_ns, int64_t to_ns) { return ab_asked.push_back({from_ns, to_ns}), ab_answer; }
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
%(trace)s;
}  // namespace d3d

using namespace d3d;

struct Add { Work kind; int64_t each_ns, n, each_amount; bool at_once; };
struct Step { int64_t now, at; int answer; int64_t replay; std::vector<Add> adds; };
static const std::vector<Step> steps = {
%(steps)s
};

// argv[1]: the trace's path, - for none (the switch off); argv[2]: the host's version; argv[3]: 1 when it has ab_frame
int main(int argc, char** argv) {
    if (argc < 4) return 2;
    host_table.version = (uint32_t)atoi(argv[2]);
    host_table.now_ns = host_now;
    host_table.ab_frame = atoi(argv[3]) ? host_ab_frame : nullptr;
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
        if (s.replay) work_ran(s.replay);
        steady_now = s.now;
        work_report();   // (its line and its window's reset every 5 s; the sums go on)
        host_clock = s.at, ab_answer = s.answer;
        trace.present(++number, s.now);
    }
    if (trace.f) fclose(trace.f);
    printf("now_ns %%d\nreports %%d\n", now_asked, reports);
    for (const auto& c : ab_asked) printf("ab_frame %%lld %%lld\n", (long long)c.first, (long long)c.second);
    return 0;
}
"""


def scenario():
    """The made-up run: before each present, [(kind, ns each, how many, amount each, at once: work_add_n)], the replay's runs'
    ns, then the present on the steady clock and the host's, and the host's A/B answer for the frame"""
    steps = []
    now, at = 10_000_000_000, 500_000_000_000

    def step(ms, answer, replay, adds):
        nonlocal now, at
        now += int(ms * 1_000_000)
        at += int(ms * 1_000_000) + 1000   # (the host's clock is its own)
        steps.append({"now": now, "at": at, "answer": answer, "replay": replay, "adds": adds})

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
                               ("kWorkAstc", 2_000_000, 3, 1000, False)])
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
        out.append("    {%d, %d, %d, %d, {%s}}," % (s["now"], s["at"], s["answer"], s["replay"], adds))
    return "\n".join(out)


def expected(steps, sides):
    """The lines: one a present after the first, from what was added before it"""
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
                     "replay_ms": s["replay"] / 1e6, "ring_wait_ms": ms("kWorkRingWait"), "at_ns": s["at"],
                     "ab_side": s["answer"] if sides else -1})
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
            if abs(g - v) > (0 if k in ("frame", "at_ns", "ab_side", "pipe_waits", "left_out", "uploads") else 0.006):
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
                                          ("a host without ab_frame", 36, 0, False)):
        path = folder / ("%s-%d-%d.csv" % (name, version, has_ab))
        rc, out = run([str(exe), str(path), str(version), str(has_ab)])
        if rc:
            problems.append("%s: the fixture stopped (%d): %s" % (what, rc, out[:400]))
            continue
        asked = [tuple(int(x) for x in ln.split()[1:]) for ln in out.splitlines() if ln.startswith("ab_frame ")]
        want_asked = list(zip(ats, ats[1:])) if sides else []
        if asked != want_asked:
            problems.append("%s: ab_frame asked %s..., not %s..." % (what, asked[:3], want_asked[:3]))
        if "now_ns %d" % len(steps) not in out.splitlines():
            problems.append("%s: the host's clock not asked once a present: %s" % (what, out.splitlines()[:1]))
        if not any(ln.startswith("reports ") and int(ln.split()[1]) >= 1 for ln in out.splitlines()):
            problems.append("%s: work_report's window never went round in the made-up run: make it longer" % what)
        want = expected(steps, sides)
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
]


def source_checks():
    src = PRESENT.read_text(encoding="utf-8")
    problems = []
    present = block(src, "void present(const nvn_tex* t, const int crop[4]) {")
    marks = ["static FrameTrace trace = frame_trace_open();", "std::unique_lock<std::mutex> lk(replay_mu);",
             "swap->Present(0, 0)", "trace.present(number, work_clock());", "retire_add(value, gpu, std::move(after));"]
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
        "work": "\n".join([block(internal, "enum Work {") + ";", between(internal, "inline bool work_is_count(int k)", "\n"),
                           block(internal, "struct WorkTotals {") + ";"]),
        "replay": "\n".join([between(replay, "enum OpKind {", "\n"),
                             between(replay, "std::mutex work_mu;", "void work_ran(int64_t ns) {"),
                             block(replay, "void work_ran(int64_t ns) {"), block(replay, "void work_report() {"),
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
