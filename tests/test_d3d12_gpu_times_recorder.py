"""RX_D3D12_GPU_TIMES with the recorder on (RX_D3D12_RECORDER, gpu/d3d12/d3d_diag.cpp; docs/d3d12-tools.md): a list's
ExecuteCommandLists is made on the recorder's thread, after the replay closed the list, and the idle report times the
GPU's start of each list from its submit. The recorder stamps the submit by the list's fence value (diag_list_executing),
and times_read takes the stamp when its list's fence passed (list_executed_at), else the replay's close.

The stamps are cut out of d3d_diag.cpp and run against a stand-in clock (no game, no GPU). It checks:
  - with RX_D3D12_GPU_TIMES off nothing is stamped;
  - each of the last 256 lists stamped reads back its own time, one older (its stamp written over) or never stamped
    reads back the replay's close;
  - with the recorder's thread stamping as fast as it can and another reading lists just stamped, a list reads back its
    own time or the close, never another list's.
Broken variants (no stamp, a stamp taken with the timers off, a stamp read without its value) must fail. And read from
the sources: the recorder's packet stamps a list right before its ExecuteCommandLists, and times_read takes the stamp
before the list's place and gap are timed.

    python -I -B tests/test_d3d12_gpu_times_recorder.py [--cxx clang++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DIAG = ROOT / "gpu" / "d3d12" / "d3d_diag.cpp"
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

PROGRAM = r"""
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <thread>

// ---- the system's, stood in for ----
union LARGE_INTEGER {
    long long QuadPart;
};
std::atomic<long long> clock_now{0};
int QueryPerformanceCounter(LARGE_INTEGER* q) {
    q->QuadPart = clock_now.load(std::memory_order_relaxed);
    return 1;
}

namespace d3d {
int times_every = 300;
// ---- cut from d3d_diag.cpp ----
@stamps@
@executing@
}  // namespace d3d

using namespace d3d;
int fails = 0;
#define CHECK(c, ...)                     \
    do {                                  \
        if (!(c)) {                       \
            printf("FAIL: " __VA_ARGS__); \
            printf("\n");                 \
            fails++;                      \
        }                                 \
    } while (0)

void stamp(uint64_t v) {   // (as the recorder's packet: its submit at v * 10 on the clock)
    clock_now.store((long long)v * 10, std::memory_order_relaxed);
    diag_list_executing(v);
}

int main() {
    // (1) the timers off: nothing stamped
    times_every = 0;
    stamp(5);
    CHECK(list_executed_at(5, -1) == -1, "with RX_D3D12_GPU_TIMES off a list was stamped");
    times_every = 300;
    // (2) the last 256 stamped read back, older ones and ones never stamped the close
    for (uint64_t v = 1; v <= 300; v++) stamp(v);
    int own = 0, closed = 0;
    for (uint64_t v = 45; v <= 300; v++) own += list_executed_at(v, -1) == (int64_t)v * 10;
    for (uint64_t v = 1; v <= 44; v++) closed += list_executed_at(v, -1) == -1;
    CHECK(own == 256, "%d of the last 256 lists stamped read back their own submit", own);
    CHECK(closed == 44, "%d of 44 lists whose stamp a newer one wrote over read back the replay's close", closed);
    CHECK(list_executed_at(301, -1) == -1, "a list not stamped yet read back a submit");
    // (3) stamped on one thread as fast as it goes, read on another just after
    std::atomic<uint64_t> written{300};
    std::atomic<bool> done{false};
    constexpr uint64_t kLast = 2000300;
    std::thread recorder([&] {
        for (uint64_t v = 301; v <= kLast; v++) {
            stamp(v);
            written.store(v, std::memory_order_release);
        }
        done = true;
    });
    long long reads = 0, hits = 0, wrong = 0;
    for (uint64_t k = 0; !done.load() || k < 1000; k++) {
        const uint64_t w = written.load(std::memory_order_acquire);
        const uint64_t v = w - k % 200;
        const int64_t got = list_executed_at(v, -1);
        reads++;
        if (got == (int64_t)v * 10) hits++;
        else if (got != -1) wrong++;
    }
    recorder.join();
    CHECK(!wrong, "%lld of %lld reads beside the recorder took another list's submit", wrong, reads);
    CHECK(hits > reads / 10, "beside the recorder only %lld of %lld reads found the list's own submit", hits, reads);
    if (!fails) printf("%lld reads beside the recorder, %lld their list's own submit\n", reads, hits);
    return fails ? 1 : 0;
}
"""

BROKEN = [
    ("no stamp", "executing", "    if (!times_every) return;", "    return;"),
    ("a stamp taken with the timers off", "executing", "    if (!times_every) return;", ""),
    ("a stamp read without its value", "stamps",
     "    if (e.value.load(std::memory_order_acquire) != value) return closed;\n"
     "    const int64_t q = e.qpc.load(std::memory_order_relaxed);\n"
     "    std::atomic_thread_fence(std::memory_order_acquire);\n"
     "    return e.value.load(std::memory_order_relaxed) == value ? q : closed;",
     "    (void)closed;\n    return e.qpc.load(std::memory_order_relaxed);"),
]


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def wiring(diag):
    device = DEVICE.read_text(encoding="utf-8")
    flushed = block(device, "uint64_t cmd_flush() {", where=DEVICE)
    problems = in_order(flushed, ["rec::Pack(0).call([l, v] {", "if (device_ok(l->Close(), ", "diag_list_executing(v);",
                                  "dev.queue->ExecuteCommandLists(1, lists);"], "cmd_flush()'s packet")
    read = block(diag, "void times_read() {", where=DIAG)
    problems += in_order(read, ["ListTimes& t = waiting.front();", "t.sent = list_executed_at(t.value, t.sent);",
                                "if (place_times) place_note(t, a, b);", "idle.prev_sent = t.sent"], "times_read()")
    return problems


def run(cxx, parts, tmp, name):
    """(None when it does not build, else whether it passed; its output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(re.sub(r"@(\w+)@", lambda m: parts[m.group(1)], PROGRAM), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe), "-pthread"]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    try:
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False, "no end in 60 s\n"
    return r.returncode == 0, r.stdout + r.stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    diag = DIAG.read_text(encoding="utf-8")
    parts = {
        "stamps": between(diag, "struct ExecStamp {", "/// The lists whose fence value passed", where=DIAG),
        "executing": block(diag, "void diag_list_executing(uint64_t value) {", where=DIAG),
    }
    problems = wiring(diag)
    with tempfile.TemporaryDirectory(prefix="d3d12-gpu-times-recorder-") as tmp:
        ok, out = run(args.cxx, parts, tmp, "stamps")
        print(out.strip())
        if ok is None:
            problems.append("the program does not build")
        elif not ok:
            problems.append("the program fails")
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            bok, bout = run(args.cxx, dict(parts, **{part: parts[part].replace(old, new)}), tmp, "broken%d" % i)
            if bok is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif bok:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: with RX_D3D12_RECORDER on, RX_D3D12_GPU_TIMES times each list from its submit on the recorder's thread "
              "(the last 256 by their fence values, the close else, never another list's), stamped right before "
              "ExecuteCommandLists; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
