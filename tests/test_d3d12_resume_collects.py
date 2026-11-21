"""A queue of the Direct3D 12 back end's replay that goes on past a wait it stopped at records the work after it with what the
game's CPU wrote while it was stopped.

gpu/d3d12/d3d_replay.cpp replays a submit when it comes, and stops a queue at a NOP_WAIT_EVENT that does not hold until the event's
signal comes (event_signal: the game's CPU signals it), a present, a fence wait that needs the work, or 50 ms pass (settle, drain).
OoT submits a frame's work behind a wait for an event it signals once the frame's data is all written. The CPU's writes are collected
(memory_collect_written: each page written stamped with a generation) when a submit comes, and the work recorded after it reads
guest memory as of that collection: the bounce's homes copy in only the pages stamped since their copy (d3d_draw.cpp home_take), and
textures are uploaded again from the pages stamped since. A queue that went on was recorded with nothing collected since its
submit, before the CPU wrote the data its wait was for: the homes kept the frame before's values where the game had written new
ones (a counter the game resets each frame, its dispatch's group counts), their copies back wrote them over the game's, and over
Zora River the GPU faulted (DXGI_ERROR_DEVICE_HUNG, a page fault, about 9 runs of 10).

The replay's queues are cut out of d3d_replay.cpp (its records, globals, replay, run, step, settle, drain, force_parked, submit,
event_signal) and run here with each record but the wait standing for work the GPU does: the stand-in for op() notes whether the
CPU's writes so far were collected when the work was recorded. A submit stops at its wait, the CPU writes, and the queue goes on:
  - at the event's signal (event_signal);
  - at a present (force_parked);
  - stopped too long (settle, overdue);
  - with a later submit of the same queue behind the stopped one.
As the queue stops, the open list goes to the GPU, once a stop, so the GPU runs the work before the wait meanwhile
(send_at_stop; the host's A/B answering RX_D3D12_NO_SEND_AT_STOP=1 keeps it open, as before).
It does not model threads, the GPU, or the collection itself (the host's write watch).

    python -I -B tests/test_d3d12_resume_collects.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
REPLAY = ROOT / "gpu" / "d3d12" / "d3d_replay.cpp"
API = ROOT / "gpu" / "d3d12" / "d3d_api.cpp"
RENDER = ROOT / "gpu" / "render"

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <vector>

#include "rx_nvn.h"

namespace d3d {

// The game's CPU's writes to guest memory so far, and those the replay collected: work recorded now reads memory as of them
int cpu_writes = 0, collected = 0;
void memory_collect_written() { collected = cpu_writes; }

struct Seen {
    uint32_t op;
    int collected, written;
};
std::vector<Seen> seen;   // (each record replayed as work, and what of the CPU's writes was collected when it was)

void logf(const char*, ...) {}
bool env_on(const char*) { return false; }
int kept_open = -1;   // (the host's A/B's answer for RX_D3D12_NO_SEND_AT_STOP; -1: the environment's)
int ab_stub(const char* name, int normal) { return std::strcmp(name, "RX_D3D12_NO_SEND_AT_STOP") || kept_open < 0 ? normal : kept_open; }
struct Host {
    int64_t clock = 0;
    int version = 36;
    int (*ab_value)(const char*, int) = ab_stub;
    void gpu_read(uint64_t, void* p, uint64_t n) { std::memset(p, 0, n); }   // (an event's word the replay has no value of: 0)
    int64_t now_ns() { return clock += 1000; }
} host_stub, *host = &host_stub;
struct State {};
struct Attachment {};
std::mutex replay_mu;
int64_t work_clock() { return 0; }
void work_ran(int64_t) {}
void work_report() {}
void send_if_long() {}
void homes_note(const char*) {}   // (RX_D3D12_HOME_TRACE's)
uint64_t flushed = 0;
uint64_t cmd_flush() { return ++flushed; }
const void* cmd_open() { return &flushed; }   // (a list is open)
int64_t diag_clock() { return 0; }
void diag_stopped(int64_t, int64_t) {}
void diag_replay_ran(int64_t, int64_t) {}
int64_t drawn_unsent() { return 1; }

%(globals)s

%(reads)s

void op(Queue&, Pending&, const nvn_op_hdr* h) { seen.push_back({h->op, collected, cpu_writes}); }
bool overdue_now = false;   // (the queue stopped too long: the watcher's settle sends it on past its wait)
bool overdue(Queue&, int64_t) { return overdue_now; }

%(queues)s

}  // namespace d3d

using namespace d3d;

// A recording: records of {op, size} and a payload, 8-byte aligned, up to a NOP_END
struct Recording {
    std::vector<uint64_t> words;
    void add(uint32_t op, const void* payload = nullptr, uint32_t n = 0) {
        const uint32_t size = (uint32_t)(sizeof(nvn_op_hdr) + ((n + 7) & ~7u));
        const size_t at = words.size();
        words.resize(at + size / 8);
        const nvn_op_hdr h{op, size};
        std::memcpy(&words[at], &h, sizeof h);
        if (n) std::memcpy(reinterpret_cast<uint8_t*>(&words[at]) + sizeof h, payload, n);
    }
    void wait(uint64_t event, uint32_t value) {   // (EQUAL)
        const nvn_p_wait_event w{event, 0, value};
        add(NOP_WAIT_EVENT, &w, sizeof w);
    }
    uint64_t handle() {
        add(NOP_END);
        return (uint64_t)(uintptr_t)words.data();
    }
};

constexpr uint64_t kEvent = 0x10000, kQueue = 1;
constexpr uint32_t kBefore = NOP_DISPATCH, kAfter = NOP_DRAW, kLater = NOP_BARRIER;   // (work before the wait, after it, a later submit's)

int fails = 0;
void expect(bool ok, const char* how, const char* what) {
    if (ok) return;
    printf("FAIL (%%s): %%s\n", how, what);
    fails++;
}
const Seen* recorded(uint32_t op) {
    for (const Seen& s : seen)
        if (s.op == op) return &s;
    return nullptr;
}
// The work `op` was recorded, with every write the CPU made before it collected
bool current(uint32_t op) {
    const Seen* s = recorded(op);
    return s && s->collected == s->written;
}

void begin() {
    queues.clear(), events.clear(), retire_q.clear(), seen.clear();
    parked_count = 0, stopped_min = UINT64_MAX;
    cpu_writes = collected = 0, overdue_now = false;
    flushed = 0, stop_sends = stop_drawn = 0;
}

// A submit of work before a wait for kEvent and work after it; the queue stops at the wait, the CPU writes the frame's data, and
// go() sends the queue on
template <class Go>
void stopped_then(const char* how, Go go, bool later_submit = false, int kept = -1) {
    begin();
    kept_open = kept;
    Recording frame;
    frame.add(kBefore);
    frame.wait(kEvent, 1);
    frame.add(kAfter);
    const uint64_t h = frame.handle();
    submit(&h, 1, kQueue);
    expect(current(kBefore), how, "the work before the wait is recorded with what the CPU wrote before its submit");
    expect(parked_count == 1 && !recorded(kAfter), how, "the queue stops at the wait");
    if (kept == 1) expect(flushed == 0, how, "RX_D3D12_NO_SEND_AT_STOP=1: the open list is kept open at the stop");
    else expect(flushed == 1, how, "the open list goes to the GPU as the queue stops at the wait");
    settle();   // (looked at again, still stopped: the watcher's)
    expect(flushed == (kept == 1 ? 0u : 1u) && parked_count == 1, how, "a stopped queue looked at again sends nothing more");
    Recording next;
    next.add(kLater);
    const uint64_t h2 = next.handle();
    if (later_submit) submit(&h2, 1, kQueue);
    if (later_submit) expect(flushed == (kept == 1 ? 0u : 1u), how, "a later submit behind the stopped queue sends nothing more");
    cpu_writes++;   // (the frame's data)
    go();
    expect(parked_count == 0, how, "the queue goes on");
    expect(recorded(kAfter) != nullptr, how, "the work after the wait is recorded");
    expect(current(kAfter), how, "the work after the wait is recorded with what the CPU wrote while its queue was stopped");
    if (later_submit) expect(current(kLater), how, "a later submit behind the stopped one is recorded with what the CPU wrote since it");
}

int main() {
    stopped_then("the event's signal", [] { event_signal(kEvent, 1); });
    stopped_then("a present", [] { force_parked(); });
    stopped_then("stopped too long", [] { overdue_now = true, settle(); });
    stopped_then("a later submit behind it", [] { event_signal(kEvent, 1); }, true);
    stopped_then("the event's signal, the list kept open at the stop", [] { event_signal(kEvent, 1); }, false, 1);
    stopped_then("a later submit, the list kept open at the stop", [] { event_signal(kEvent, 1); }, true, 1);
    if (!fails) printf("ok: the work after a wait is recorded with what the CPU wrote while its queue was stopped\n");
    fflush(stdout);
    return fails ? 1 : 0;
}
"""


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def wiring(fails, src):
    """The paths a stopped queue goes on by reach the functions run here"""
    api = API.read_text(encoding="utf-8")
    if "void api_event_signal(uint64_t gpu, uint32_t value) { event_signal(gpu, value); }" not in api:
        fails.append("d3d_api.cpp: the game's CPU signals an event through event_signal")
    for marker, call, what in (
            ("void watcher() {", "settle();", "the watcher sends a queue stopped too long on through settle"),
            ("void present_hold(std::unique_lock<std::mutex>& lk) {", "force_parked();", "a present sends the stopped queues on through force_parked"),
            ("int wait_for(uint64_t fence, uint64_t timeout_ns) {", "drain(fence);", "a fence wait that needs stopped work sends it on through drain")):
        if call not in block(src, marker):
            fails.append("d3d_replay.cpp: " + what)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    fails = []
    src = REPLAY.read_text(encoding="utf-8")
    wiring(fails, src)
    globals_ = between(src, "struct Deferred {", "template <class T>\nconst T* payload(const nvn_op_hdr* h) {")
    reads = "\n".join(block(src, marker) for marker in (
        "template <class T>\nconst T* payload(const nvn_op_hdr* h) {",
        "uint32_t read32(uint64_t gpu) {",
        "uint32_t event_value(uint64_t gpu) {",
        "bool wait_holds(const nvn_p_wait_event& w) {"))
    queues = "\n".join(block(src, marker) for marker in (
        "bool replay(Queue& q, Pending& p, bool force) {",
        "void retired_ready(Retire* r, uint64_t gpu) {",
        "void stopped_update() {",
        "void send_at_stop() {",
        "bool run(Queue& q, bool force) {",
        "bool step(Queue& q, bool force) {",
        "void settle() {",
        "void drain(uint64_t upto = UINT64_MAX) {",
        "void force_parked() {",
        "uint64_t push_value() {",
        "void submit(const uint64_t* handles, int n, uint64_t queue) {",
        "void event_signal(uint64_t gpu, uint32_t value) {"))
    code = HARNESS % {"globals": globals_, "reads": reads, "queues": queues}
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-resume-") as temporary:
        folder = Path(temporary)
        (folder / "resume_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_resume_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-I", str(RENDER), str(folder / "resume_test.cpp"), "-o", str(exe)] + static):
            fails.append("the replay's queues do not build")
        elif run([str(exe)]):
            fails.append("a queue that goes on past a wait records its work without what the CPU wrote while it was stopped")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("ok: a queue stopped at a wait goes on with the CPU's writes collected")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
