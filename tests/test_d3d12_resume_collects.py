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

The runs above have the host's A/B answer RX_D3D12_SIGNAL_THREAD=0: the signal replays on its own thread. Unset (its default:
the environment's value with the host's A/B answering it, or with a host that has no A/B) or with the A/B answering 1, the
signal's thread goes on at once and leaves the replay it lets go on to the watcher (catch_up; the watcher's turn is a call
here): the queue is still stopped when the signal returns, and the texture and sampler registrations made after the signal
wait (texture_registration, sampler_registration). The watcher records the work after the wait with the CPU's writes
collected and the registrations as they were at the signal, then makes the kept ones in the order they came. A submit, a
present or a second signal that comes before the watcher's turn replays that work first, in the order the game made them:
the second signal's work sees the registrations made between the two signals, not those after it. A queue's fence value
(fence_of, the game's FenceSync) is its last submit's, answered on another thread while the replay's lock is held, as the
watcher holds it replaying.
It does not model the threads' timing, the GPU, or the collection itself (the host's write watch).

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
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <future>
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
    int collected, written, registered;   // (registered: how many of the game's registrations were made when it was recorded)
};
std::vector<Seen> seen;   // (each record replayed as work, and what of the CPU's writes was collected when it was)

void logf(const char*, ...) {}
bool env_on(const char*) { return false; }
int env_int(const char*, int otherwise) { return otherwise; }   // (the run's switches unset: their defaults)
int kept_open = -1;     // (the host's A/B's answer for RX_D3D12_NO_SEND_AT_STOP; -1: the environment's)
int signal_side = -1;   // (and for RX_D3D12_SIGNAL_THREAD)
int ab_stub(const char* name, int normal) {
    if (!std::strcmp(name, "RX_D3D12_SIGNAL_THREAD")) return signal_side < 0 ? normal : signal_side;
    return std::strcmp(name, "RX_D3D12_NO_SEND_AT_STOP") || kept_open < 0 ? normal : kept_open;
}
// The bank's registrations as made (a sampler's id negative), and the descriptor check (every pointer here is good)
std::vector<int> registered;
void register_texture(int id, const nvn_tex*, const nvn_view*) { registered.push_back(id); }
void register_sampler(int id, const nvn_samp_par*) { registered.push_back(-id); }
const void* descriptor_ok(const void* p, size_t) { return p; }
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
struct ReplayPin {   // (the replay's core: tests/test_d3d12_replay_pin.py)
    ReplayPin() {}
    ~ReplayPin() {}
};
int64_t work_clock() { return 0; }
struct RunDetail {};   // (the frame trace's detail of a run: tests/test_d3d12_frame_trace.py)
void work_ran(int64_t, const RunDetail&) {}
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

void op(Queue&, Pending&, const nvn_op_hdr* h) { seen.push_back({h->op, collected, cpu_writes, (int)registered.size()}); }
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
constexpr uint64_t kEvent2 = 0x20000;
constexpr uint32_t kBefore = NOP_DISPATCH, kAfter = NOP_DRAW, kLater = NOP_BARRIER;   // (work before the wait, after it, a later submit's)
constexpr uint32_t kAfter2 = NOP_DRAW_IDX;   // (work after a second wait)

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
    signal_left = holding = false, held.clear(), registered.clear(), signals_left = signals_caught = 0;
    for (auto& n : forced_by) n = 0;
    kept_open = signal_side = -1;
    host_stub.ab_value = ab_stub;
    last_values.clear();
}

// A submit of work before a wait for kEvent and work after it; the queue stops at the wait, the CPU writes the frame's data, and
// go() sends the queue on
template <class Go>
void stopped_then(const char* how, Go go, bool later_submit = false, int kept = -1) {
    begin();
    kept_open = kept;
    signal_side = 0;   // (the host's A/B answering RX_D3D12_SIGNAL_THREAD=0: a signal replays on its thread)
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

nvn_tex tex{};
nvn_view view{};
nvn_samp_par samp{};

// RX_D3D12_SIGNAL_THREAD=1: a submit stops at its wait, a registration is made, the CPU writes and signals, two more are made;
// then() comes before the watcher's turn (nothing: the watcher's turn first)
template <class Then>
void left_then(const char* how, Then then, bool caught, int side = 1) {
    begin();
    signal_side = side;                       // (-1: the A/B answers the normal value, the default)
    if (side == -2) host_stub.ab_value = nullptr;   // (a host with no A/B: the environment's value, the default)
    Recording frame;
    frame.add(kBefore);
    frame.wait(kEvent, 1);
    frame.add(kAfter);
    const uint64_t h = frame.handle();
    submit(&h, 1, kQueue);
    texture_registration(1, &tex, nullptr);
    expect(registered.size() == 1, how, "a registration while no signal's replay is left is made at once");
    cpu_writes++;   // (the frame's data)
    event_signal(kEvent, 1);
    expect(parked_count == 1 && !recorded(kAfter), how, "the signal's thread goes on, the work after the wait not replayed yet");
    texture_registration(2, &tex, &view);
    sampler_registration(3, &samp);
    expect(registered.size() == 1, how, "the registrations made after the signal wait for its replay");
    Recording next;
    next.add(kLater);
    const uint64_t h2 = next.handle();
    then(h2);
    catch_up(true);   // (the watcher's turn)
    expect(parked_count == 0, how, "the queue goes on");
    expect(current(kAfter), how, "the work after the wait is recorded with what the CPU wrote before the signal collected");
    expect(recorded(kAfter) && recorded(kAfter)->registered == 1, how,
           "the work after the wait looks up the registrations as they were at the signal");
    expect(registered == std::vector<int>({1, 2, -3}), how, "then the registrations kept are made, in the order they came");
    expect(signals_left == 1 && signals_caught == (caught ? 1 : 0), how,
           "the signals left to the watcher counted, and those a game's thread replayed first");
    texture_registration(4, &tex, nullptr);
    expect(registered.size() == 4, how, "once that replay is done, a registration is made at once again");
}

// RX_D3D12_SIGNAL_THREAD=1: a submit with two waits; the first signal's replay is left, a registration is made, the CPU writes,
// then the second signal: its thread replays the first's work before it sets the second, and leaves the second's
void two_signals() {
    const char* how = "a second signal before the watcher's turn";
    begin();
    signal_side = 1;
    Recording frame;
    frame.add(kBefore);
    frame.wait(kEvent, 1);
    frame.add(kAfter);
    frame.wait(kEvent2, 1);
    frame.add(kAfter2);
    const uint64_t h = frame.handle();
    submit(&h, 1, kQueue);
    cpu_writes++;
    event_signal(kEvent, 1);
    texture_registration(5, &tex, nullptr);   // (between the two signals)
    cpu_writes++;
    event_signal(kEvent2, 1);
    expect(recorded(kAfter) && recorded(kAfter)->registered == 0, how,
           "the first signal's work is replayed first, with the registrations as they were at it");
    expect(parked_count == 1 && !recorded(kAfter2), how, "the second signal's work is left to the watcher");
    texture_registration(6, &tex, nullptr);   // (after the second)
    catch_up(true);
    expect(parked_count == 0 && current(kAfter2), how, "the watcher replays the second signal's work with the CPU's writes collected");
    expect(recorded(kAfter2) && recorded(kAfter2)->registered == 1, how,
           "the second signal's work sees the registration made between the signals, not the one after it");
    expect(registered == std::vector<int>({5, 6}), how, "the registrations are made in the order they came");
    expect(signals_left == 2 && signals_caught == 1, how, "both signals left, the first replayed by the second's thread");
}

// A queue's fence value asked (fence_of, the game's FenceSync) while the replay's lock is held, as the watcher holds it while it
// replays what a CPU signal left it: answered at once, with the queue's last submit's value
void fence_while_replaying() {
    const char* how = "a queue's fence asked while the replay runs";
    begin();
    Recording frame;
    frame.add(kBefore);
    const uint64_t h = frame.handle();
    submit(&h, 1, kQueue);
    const uint64_t last = pushed.load();   // (the submit's: nothing else handed a value out)
    Recording other;
    other.add(kLater);
    const uint64_t h2 = other.handle();
    submit(&h2, 1, kQueue + 1);
    std::unique_lock<std::mutex> lk(replay_mu);   // (the watcher, replaying)
    auto asked = std::async(std::launch::async, [] { return std::make_pair(fence_of(kQueue), fence_of(kQueue + 7)); });
    if (asked.wait_for(std::chrono::seconds(10)) != std::future_status::ready) {
        printf("FAIL (%%s): fence_of waits for the replay's lock\n", how);
        fflush(stdout);
        std::_Exit(1);   // (its thread stays blocked)
    }
    const auto answers = asked.get();
    expect(answers.first == last, how, "a queue's fence value is its last submit's, not another queue's");
    expect(answers.second == pushed.load(), how, "a queue with no submit is answered with the last value handed out");
}

int main() {
    stopped_then("the event's signal", [] { event_signal(kEvent, 1); });
    stopped_then("a present", [] { force_parked(); });
    stopped_then("stopped too long", [] { overdue_now = true, settle(); });
    stopped_then("a later submit behind it", [] { event_signal(kEvent, 1); }, true);
    stopped_then("the event's signal, the list kept open at the stop", [] { event_signal(kEvent, 1); }, false, 1);
    stopped_then("a later submit, the list kept open at the stop", [] { event_signal(kEvent, 1); }, true, 1);
    left_then("the signal's replay left to the watcher", [](uint64_t) {}, false);
    left_then("the signal's replay left to the watcher by default", [](uint64_t) {}, false, -1);
    left_then("the signal's replay left to the watcher by default, a host with no A/B", [](uint64_t) {}, false, -2);
    left_then("a submit before the watcher's turn", [](uint64_t h2) {
        const char* how = "a submit before the watcher's turn";
        submit(&h2, 1, kQueue);
        expect(recorded(kAfter) && recorded(kLater) && recorded(kAfter) < recorded(kLater), how,
               "the signal's work is replayed before the submit's");
        expect(recorded(kAfter) && recorded(kAfter)->registered == 1, how, "the signal's work sees the registrations made before it");
        expect(recorded(kLater) && recorded(kLater)->registered == 3, how, "the submit's work sees the registrations made before it");
        expect(current(kLater), how, "the submit's work is recorded with what the CPU wrote before it");
    }, true);
    left_then("a present before the watcher's turn", [](uint64_t) {
        force_parked();
        expect(recorded(kAfter) && forced_by[why_present] == 0 && forced_by[why_time] == 0, "a present before the watcher's turn",
               "the signal's work is replayed at the present, gone on by its signal, not forced");
    }, true);
    two_signals();
    fence_while_replaying();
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
    signal = block(api, "void api_event_signal(uint64_t gpu, uint32_t value) {", where=API)
    if "    event_signal(gpu, value);\n" not in signal:   # (inside the FPS counter's FpsRender, as each entry)
        fails.append("d3d_api.cpp: the game's CPU signals an event through event_signal")
    for line in ("void api_register_texture(int id, const nvn_tex* t, const nvn_view* v) { texture_registration(id, t, v); }",
                 "void api_register_sampler(int id, const nvn_samp_par* p) { sampler_registration(id, p); }"):
        if line not in api:
            fails.append("d3d_api.cpp: the game's registrations go through texture_registration and sampler_registration")
    if "uint64_t api_fence_q(uint64_t queue) { return fence_of(queue); }" not in api:
        fails.append("d3d_api.cpp: the game's FenceSync asks fence_of")
    if "catch_up(true);" not in block(src, "void watcher() {"):
        fails.append("d3d_replay.cpp: the watcher replays what a CPU signal left it (catch_up)")
    hold = block(src, "void present_hold(std::unique_lock<std::mutex>& lk) {")
    if "catch_up();" not in hold or hold.index("catch_up();") > hold.index("unparked_cv.wait_for"):
        fails.append("d3d_replay.cpp: a present replays what a CPU signal left the watcher before it waits for the stopped queues")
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
    # (the replay's place, which replay sets around each op: tests/test_d3d12_translate_ahead.py)
    queues = between(src, "struct ReplayAt {", "\n// A submit replayed from where it stopped") + "\n".join(
        block(src, marker) for marker in (
        "bool replay(Queue& q, Pending& p, bool force) {",
        "void retired_ready(Retire* r, uint64_t gpu) {",
        "void stopped_update() {",
        "void send_at_stop() {",
        "bool run(Queue& q, bool force) {",
        "bool step(Queue& q, bool force) {",
        "void settle() {",
        "bool signal_thread() {",
        "void catch_up(bool watcher = false) {",
        "void drain(uint64_t upto = UINT64_MAX) {",
        "void force_parked() {",
        "uint64_t push_value() {",
        "void submit(const uint64_t* handles, int n, uint64_t queue) {",
        "void event_signal(uint64_t gpu, uint32_t value) {",
        "void texture_registration(int id, const nvn_tex* t, const nvn_view* v) {",
        "void sampler_registration(int id, const nvn_samp_par* p) {",
        "uint64_t fence_of(uint64_t queue) {"))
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
