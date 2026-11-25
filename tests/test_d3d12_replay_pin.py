"""The Direct3D 12 back end's replay on the core the host keeps for it (gpu/d3d12/d3d_replay.cpp ReplayPin, docs/d3d12.md
section 6; RX_D3D12_REPLAY_PIN), and its threads named for the host's samplers.

ReplayPin is cut out of the source and run against stand-ins for the system's thread affinity and the host's table (no
game, no GPU):
  - a pin moves the thread to the host's reserved processors (MkwVkHost.reserved_cpus) and its end puts back the
    processors the thread had; a pin inside another (a present's drain inside its own) changes nothing, and the outermost
    one's end puts them back;
  - the log says once where the replay runs;
  - the pin is off unless RX_D3D12_REPLAY_PIN=1: unset or 0, the thread's processors are left alone and the log says
    nothing; set, side 1 of HOS_AB=RX_D3D12_REPLAY_PIN=0 or no reserved core (none, or a host without reserved_cpus)
    leaves them alone too; a pin made on one side of the A/B is put back on the other;
  - a pin the system refused (processors outside the process's) puts nothing back;
  - a host without ab_value is not asked for the A/B's value.
Broken variants (the nested pin pinning again, no putting back, the switch not read, the pin on unless set, putting back
after a refused pin, the processors put back kept for the next pin) must fail.
And read from the sources: run() (every queue's replay: a submit, a CPU signal's replay on the watcher, a present's or a
fence wait's drain) and present() (under replay_mu, before its hold and drain, its pin gone before XeLL's sleep) pin;
the back end's threads (the watcher, the retire thread, the workers, the preparation) are named with the prefix the host's
sampler takes (host/mkw_glue.c: "mkw_vk").

    python -I -B tests/test_d3d12_replay_pin.py [--cxx clang++]
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
REPLAY = D3D12 / "d3d_replay.cpp"
PRESENT = D3D12 / "d3d_present.cpp"
DEVICE = D3D12 / "d3d_device.cpp"
JOBS = D3D12 / "d3d_jobs.cpp"
PREPARE = D3D12 / "d3d_prepare.cpp"
GLUE = ROOT / "host" / "mkw_glue.c"

PROGRAM = r"""
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

typedef uintptr_t DWORD_PTR;
typedef void* HANDLE;

// (the system: the thread's processors, and the process's, outside which a pin is refused)
static DWORD_PTR thread_mask = 0x3ff, process_mask = 0xfffff;
static int affinity_calls = 0;
static HANDLE GetCurrentThread() { return (HANDLE)(intptr_t)-2; }
static DWORD_PTR SetThreadAffinityMask(HANDLE, DWORD_PTR m) {
    affinity_calls++;
    if (!m || (m & ~process_mask)) return 0;
    const DWORD_PTR was = thread_mask;
    thread_mask = m;
    return was;
}

namespace d3d {
// (the host: its reserved processors, its A/B)
struct MkwVkHost {
    uint32_t version;
    uint64_t (*reserved_cpus)(void);
    int (*ab_value)(const char* name, int normal);
};
static uint64_t reserved = 0xc00;
static uint64_t reserved_fn() { return reserved; }
static int side = 0;   // (HOS_AB=RX_D3D12_REPLAY_PIN=0: side 1 reads 0)
static int ab_asked = 0;
static int ab_fn(const char* name, int normal) {
    ab_asked++;
    return !strcmp(name, "RX_D3D12_REPLAY_PIN") && side ? 0 : normal;
}
static MkwVkHost the_host = {36, reserved_fn, ab_fn};
static const MkwVkHost* host = &the_host;

static std::string logged;
static void logf(const char* fmt, ...) {
    char b[512];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    logged += b;
    logged += "\n";
}
static int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}

struct ReplayPin {
    ReplayPin();
    ~ReplayPin();
    ReplayPin(const ReplayPin&) = delete;
    ReplayPin& operator=(const ReplayPin&) = delete;
};

namespace {
@state@
@mask@
@on@
}  // namespace
@pin@
@unpin@
}  // namespace d3d
using namespace d3d;

static int failures = 0;
#define CHECK(c) do { if (!(c)) { printf("check failed, line %d: %s\n", __LINE__, #c); failures++; } } while (0)

static int count(const std::string& s, const char* what) {
    int n = 0;
    for (size_t at = s.find(what); at != std::string::npos; at = s.find(what, at + 1)) n++;
    return n;
}

int main(int argc, char** argv) {
    const std::string mode = argc > 1 ? argv[1] : "main";
    if (mode == "none") reserved = 0;
    if (mode == "nohost") the_host.reserved_cpus = nullptr;
    if (mode == "noab") the_host.ab_value = nullptr;
    if (mode == "main" || mode == "noab") {
        {   // (a pin, a pin inside it: moved once, put back at the outermost one's end)
            ReplayPin outer;
            CHECK(thread_mask == 0xc00 && affinity_calls == 1);
            {
                ReplayPin inner;
                CHECK(thread_mask == 0xc00 && affinity_calls == 1);
            }
            CHECK(thread_mask == 0xc00 && affinity_calls == 1);
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 2);
        for (int i = 0; i < 5; i++) {   // (each replay pins and puts back)
            ReplayPin p;
            CHECK(thread_mask == 0xc00);
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 12);
        CHECK(count(logged, "d3d12: the replay runs on logical processors 0xc00 while it replays") == 1);
        if (mode == "noab") CHECK(ab_asked == 0);
    }
    if (mode == "main") {
        CHECK(ab_asked == 6);   // (once at each outermost pin)
        side = 1;               // (side 1: left alone)
        {
            ReplayPin p;
            CHECK(thread_mask == 0x3ff && affinity_calls == 12);
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 12);
        side = 0;   // (a pin made on side 0 and ended on side 1: put back all the same)
        {
            ReplayPin p;
            CHECK(thread_mask == 0xc00);
            side = 1;
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 14);
        {   // (side 1 at the start, side 0 at the end: nothing to put back)
            ReplayPin p;
            side = 0;
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 14);
        process_mask = 0x3ff;   // (a process kept off the reserved core: the pin refused, nothing put back)
        {
            ReplayPin p;
            CHECK(thread_mask == 0x3ff && affinity_calls == 15);
        }
        CHECK(thread_mask == 0x3ff && affinity_calls == 15);
    }
    if (mode == "none" || mode == "nohost" || mode == "off" || mode == "unset") {
        for (int i = 0; i < 3; i++) {
            ReplayPin p;
            ReplayPin q;
            CHECK(thread_mask == 0x3ff);
        }
        CHECK(affinity_calls == 0 && thread_mask == 0x3ff);
        CHECK(logged.empty());   // (no word of a core it does not run on)
    }
    printf("replay pin %s: %s\n", mode.c_str(), failures ? "FAILED" : "all passed");
    return failures ? 1 : 0;
}
"""

# (what, the part, the text, what it becomes: each must make the program fail)
BROKEN = [
    ("the pin inside another pins again", "pin", "if (pin_depth++) return;", "pin_depth++;"),
    ("the thread's processors not put back", "unpin", "SetThreadAffinityMask(GetCurrentThread(), pin_prev), ", ""),
    ("the switch not read", "pin", "if (!pin_on()) return;", "(void)pin_on();"),
    ("the pin on unless set", "on", 'env_int("RX_D3D12_REPLAY_PIN", 0)', 'env_int("RX_D3D12_REPLAY_PIN", 1)'),
    ("put back after a refused pin", "unpin", "if (pin_prev) SetThreadAffinityMask", "SetThreadAffinityMask"),
    ("the processors put back kept for the next pin", "unpin", ", pin_prev = 0;", ";"),
]

MODES = ("main", "none", "nohost", "noab", "off", "unset")   # (the switch 1 in the first four)


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def first_statement(body):
    """The function's first statement: from after its opening brace to the first semicolon"""
    return body[body.index("{") + 1:].split(";", 1)[0].strip() + ";"


def wiring():
    replay = REPLAY.read_text(encoding="utf-8")
    present = PRESENT.read_text(encoding="utf-8")
    problems = []
    if first_statement(block(replay, "bool run(Queue& q, bool force) {", where=REPLAY)) != "ReplayPin pin;":
        problems.append("run() does not pin the replay first: a queue's replay runs where the system puts it")
    body = block(present, "void present(const nvn_tex* t, const int crop[4]) {", where=PRESENT)
    problems += in_order(body, ["std::unique_lock<std::mutex> lk(replay_mu);", "ReplayPin pin;", "present_hold(lk);",
                                "swap->Present(sync, tear ? DXGI_PRESENT_ALLOW_TEARING : 0);",
                                "\n    }\n    {\n        mkwvk::FpsWait fw(mkwvk::fps_stats::kPace);", "xell_sleep();"], "present()")
    if body.count("ReplayPin pin;") != 1:
        problems.append("present() pins more than once")
    for path, marker, name in ((REPLAY, "void watcher() {", "watcher"), (REPLAY, "void retirer() {", "retire"),
                               (JOBS, "void worker() {", "worker"), (PREPARE, "void run() {", "prepare")):
        got = first_statement(block(path.read_text(encoding="utf-8"), marker, where=path))
        if got != 'thread_named(L"%s");' % name:
            problems.append("%s: %s does not name its thread first (%r)" % (path.name, marker, got))
    named = block(DEVICE.read_text(encoding="utf-8"), "void thread_named(const wchar_t* what) {", where=DEVICE)
    find(named, 'SetThreadDescription(GetCurrentThread(), (std::wstring(L"mkw_vk d3d12 ") + what).c_str());', where=DEVICE)
    find(GLUE.read_text(encoding="utf-8"), 'if (!strncmp(desc, "mkw_vk", 6)) snprintf(name, sizeof name, "%s", desc);',
         where=GLUE)
    return problems


def run(cxx, parts, tmp, name):
    """Build the program with these cuts and run each mode: (None when it does not build, else the failing modes; output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(re.sub(r"@(\w+)@", lambda m: parts[m.group(1)], PROGRAM), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    failed, out = [], ""
    for mode in MODES:
        env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_REPLAY_PIN"}
        if mode != "unset":
            env["RX_D3D12_REPLAY_PIN"] = "0" if mode == "off" else "1"
        r = subprocess.run([str(exe), mode], capture_output=True, text=True, env=env)
        out += r.stdout + r.stderr
        if r.returncode:
            failed.append(mode)
    return failed, out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    replay = REPLAY.read_text(encoding="utf-8")
    parts = {
        "state": between(replay, "thread_local int pin_depth = 0;", "uint64_t pin_mask() {", where=REPLAY),
        "mask": block(replay, "uint64_t pin_mask() {", where=REPLAY),
        "on": block(replay, "bool pin_on() {", where=REPLAY),
        "pin": block(replay, "ReplayPin::ReplayPin() {", where=REPLAY),
        "unpin": block(replay, "ReplayPin::~ReplayPin() {", where=REPLAY),
    }
    problems = wiring()
    with tempfile.TemporaryDirectory(prefix="d3d12-replay-pin-") as tmp:
        failed, out = run(args.cxx, parts, tmp, "replay_pin")
        print(out.strip())
        if failed is None:
            problems.append("the program does not build")
        elif failed:
            problems.append("the program fails in modes " + ", ".join(failed))
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            bfailed, bout = run(args.cxx, dict(parts, **{part: parts[part].replace(old, new)}), tmp, "broken%d" % i)
            if bfailed is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif not bfailed:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: with RX_D3D12_REPLAY_PIN=1 (off unless set) the replay runs on the reserved core while it replays, its "
              "thread's own processors put back after; "
              "the back end's threads named for the sampler; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
