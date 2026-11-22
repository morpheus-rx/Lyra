"""The Direct3D 12 back end's replay starts the translations the submitted work asks for further on when a draw waits for one.

At a load the targets hold no earlier picture, so every draw waits for its program (gpu/d3d12/d3d_draw.cpp may_leave_out), and
each program's back half (Mesa's DXIL) was made on a worker while the replay waited for it, one at a time: the save's first load
with the program cache cold held one frame 15.9 s, 269 waits for translations 12.1 s of it (docs/d3d12.md section 3.6). Now a
draw, mesh draw or dispatch that waits for its program first calls translate_ahead (d3d_replay.cpp): it reads the queue's op
stream on from the op after the one being run, with a copy of the queue's state that the bindings and fixed-function state
(bind) and the targets' formats (colour_types_ahead) change as the replay's will, and asks for each draw's and dispatch's program
with that state (program_ahead), which starts the ones not translated.

translate_ahead, the replay's place (ReplayAt), what the look keeps (Ahead), bind, the queue's records and colour_types_ahead are
cut out of the sources and run on recordings made here, with program_ahead noting what each want asked for. Checked:
  - the wants after the op being run, each with the state the replay will have at it: the program bound, a vertex attribute
    bound after the op, the colour types of the targets bound, and through a later submit; a draw under rasterizer discard
    and an indirect draw (left out, M3) ask for nothing, a dispatch under it does; the queue's own state is not changed;
  - the colour types: a slot past the count, an empty slot, a view at two slots (the later one unattached, as draw_targets
    has it), a view's own format;
  - the programs found being translated are counted once each (a program translated already is not);
  - a second wait before the place the look read up to reads on from there, with the state it had there: a submit that came
    since is read, nothing before it again;
  - a look stops once it has taken 1 s of the replay's thread, and the next wait reads on from there; with the replay past
    that place, the look begins again at the replay's op, with the replay's state;
  - outside an op the replay runs, and with RX_D3D12_TRANSLATE_AHEAD=0, nothing is asked.
And from the sources: replay() sets the place around op(), and the draw's, the mesh draw's and the dispatch's waits for their
program go through program_wait_ahead, which looks ahead before it waits.
It does not run program_for, the workers or the game: what a program asked for ahead is checked against the replay's draw
(still_valid) as any other variant is (tests/test_d3d12_workers.py and the program cache's tests).

    python -I -B tests/test_d3d12_translate_ahead.py [--cxx clang++]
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
D3D = ROOT / "gpu" / "d3d12"
REPLAY = D3D / "d3d_replay.cpp"
DRAW = D3D / "d3d_draw.cpp"
INTERNAL = D3D / "d3d_internal.h"
RENDER = ROOT / "gpu" / "render"

HARNESS = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <memory>
#include <set>
#include <unordered_set>
#include <vector>

#include "rx_nvn.h"

namespace d3d {

int ahead_switch = 1;   // (RX_D3D12_TRANSLATE_AHEAD's value)
int env_int(const char* name, int otherwise) { return !std::strcmp(name, "RX_D3D12_TRANSLATE_AHEAD") ? ahead_switch : otherwise; }
void logf(const char*, ...) {}
int64_t clock_now = 0, clock_step = 0;   // (work_clock: each call clock_step later)
int64_t work_clock() { return clock_now += clock_step; }
enum Work { kWorkAhead, kWorkAheadMaking };
int64_t looks = 0, found = 0;
void work_add(Work kind, int64_t, int64_t = 0) { looks += kind == kWorkAhead; }
void work_add_n(Work kind, int64_t n, int64_t, int64_t, int64_t) { found += kind == kWorkAheadMaking ? n : 0; }
struct Attachment { uint8_t type = 0; };   // (the colour type a draw into it writes)
struct Retire;

constexpr int kNvnStages = 8;
%(state)s;
uint64_t bind_clock = 0;

%(payload)s

%(bind)s

%(records)s

%(replay_at)s

void colour_types(const Attachment color[8], const Attachment&, uint8_t types[8]) {
    for (int i = 0; i < 8; i++) types[i] = color[i].type;
}
// (the formats: NVN format 1 a float one, 2 an unsigned, 3 a signed one; none other has a render target. The types as
// Shader::AttributeType's: Float 0, SignedInt 1, UnsignedInt 2)
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN, kFloat, kUint, kSint };
DXGI_FORMAT colour_format(const nvn_tex* t, const nvn_view* v) {
    if (!t || !t->gpu) return DXGI_FORMAT_UNKNOWN;
    const int f = v && v->set_format ? v->format : t->d.format;
    return f == 1 ? kFloat : f == 2 ? kUint : f == 3 ? kSint : DXGI_FORMAT_UNKNOWN;
}
uint8_t color_type(DXGI_FORMAT f) { return f == kUint ? 2 : f == kSint ? 1 : 0; }

%(types_ahead)s

struct Asked {
    uint64_t serial;
    uint32_t vattr0;
    bool compute;
    uint8_t type0, type1;
};
std::vector<Asked> asked;
std::set<uint64_t> made;   // (programs translated already, by serial: no translation started for them)
const void* program_ahead(const State& s, bool compute, const uint8_t types[8]) {
    asked.push_back({s.prog.serial, s.vattr[0], compute, types[0], types[1]});
    return made.count(s.prog.serial) ? nullptr : reinterpret_cast<const void*>((uintptr_t)s.prog.serial);
}

%(ahead)s

%(translate)s

}  // namespace d3d

using namespace d3d;

// A recording: records of {op, size} and a payload, 8-byte aligned, up to a NOP_END. add: the offset of the record after it
struct Recording {
    std::vector<uint64_t> words;
    size_t add(uint32_t op, const void* payload = nullptr, uint32_t n = 0) {
        const uint32_t size = (uint32_t)(sizeof(nvn_op_hdr) + ((n + 7) & ~7u));
        const size_t at = words.size();
        words.resize(at + size / 8);
        const nvn_op_hdr h{op, size};
        std::memcpy(&words[at], &h, sizeof h);
        if (n) std::memcpy(reinterpret_cast<uint8_t*>(&words[at]) + sizeof h, payload, n);
        return words.size() * 8;
    }
    template <class T>
    size_t add(uint32_t op, const T& p) { return add(op, &p, (uint32_t)sizeof p); }
    uint64_t handle() {   // (once every record is added: the words move as they grow)
        add(NOP_END);
        return (uint64_t)(uintptr_t)words.data();
    }
};

nvn_prog program(uint64_t serial) {
    nvn_prog p{};
    p.nstage = 1, p.serial = serial;
    return p;
}
nvn_prog A = program(0xA), B = program(0xB), C = program(0xC), D = program(0xD), E = program(0xE), Z = program(0x2);
nvn_tex texture(int format, uint64_t gpu) {
    nvn_tex t{};
    t.gpu = gpu, t.d.format = format, t.d.width = t.d.height = 64;
    return t;
}
nvn_tex uint_tex = texture(2, 0x1000), float_tex = texture(1, 0x2000);

size_t bind_program(Recording& r, const nvn_prog& p) { return r.add(NOP_BIND_PROGRAM, nvn_p_bind_program{&p, 1}); }
size_t bind_vattr(Recording& r, uint32_t v) {
    nvn_p_bind_vattr b{};
    b.n = 1, b.st[0] = v;
    return r.add(NOP_BIND_VATTR, b);
}
size_t flag(Recording& r, uint32_t op, int v) { return r.add(op, nvn_p_flag{v, 0}); }
size_t draw(Recording& r, uint32_t op = NOP_DRAW) { return r.add(op, nvn_p_draw{4, 0, 3, 0, 1}); }
size_t dispatch(Recording& r, uint32_t op = NOP_DISPATCH) { return r.add(op, nvn_p_dispatch{1, 1, 1, 0}); }

int fails = 0;
void expect(bool ok, const char* what) {
    if (ok) return;
    printf("FAIL: %%s\n", what);
    fails++;
}
bool same(const std::vector<Asked>& want) {
    if (asked.size() != want.size()) return false;
    for (size_t i = 0; i < want.size(); i++)
        if (asked[i].serial != want[i].serial || asked[i].vattr0 != want[i].vattr0 || asked[i].compute != want[i].compute ||
            (!want[i].compute && (asked[i].type0 != want[i].type0 || asked[i].type1 != want[i].type1)))
            return false;
    return true;
}
void show() {
    for (const Asked& a : asked)
        printf("  asked: program %%llx, vattr %%u, %%s, types %%u %%u\n", (unsigned long long)a.serial, a.vattr0,
               a.compute ? "compute" : "graphics", a.type0, a.type1);
}
void begin() {
    asked.clear(), made.clear();
    looks = found = 0, clock_now = clock_step = 0;
    ahead.reset();
    replay_at = {};
}
Pending pending(uint64_t value, uint64_t handle) {
    Pending p;
    p.value = value;
    p.handles = {handle};
    return p;
}

// One submit's ops: the replay runs a draw (its program A bound, its target an unsigned one); after it a vertex attribute is
// bound and drawn with, new targets bound (an unsigned one at two slots) and drawn into, program B bound and dispatched under
// rasterizer discard (a draw there and an indirect draw ask for nothing), then a later submit binds program C, a float target
// through a signed view, and has a mesh draw and an indirect dispatch
void wants_after_the_op() {
    begin();
    Recording r1, r2;
    const size_t now_next = draw(r1);   // (the op being run)
    bind_vattr(r1, 7);
    draw(r1);
    nvn_p_set_rt rt{};
    rt.n = 3, rt.color[0] = &uint_tex, rt.color[1] = &uint_tex, rt.color[2] = nullptr;
    r1.add(NOP_SET_RT, rt);
    draw(r1, NOP_DRAW_IDX);
    bind_program(r1, B);
    flag(r1, NOP_RASTER_DISCARD, 1);
    draw(r1);
    dispatch(r1);
    flag(r1, NOP_RASTER_DISCARD, 0);
    draw(r1, NOP_DRAW_INDIRECT);
    bind_program(r2, C);
    nvn_p_set_rt rt2{};
    rt2.n = 1, rt2.color[0] = &float_tex, rt2.has_cview[0] = 1;
    rt2.cview[0].set_format = 1, rt2.cview[0].format = 3;
    r2.add(NOP_SET_RT, rt2);
    draw(r2, NOP_DRAW_MESH);
    dispatch(r2, NOP_DISPATCH_INDIRECT);
    Queue q;
    q.s.prog = A, q.s.has_prog = true;
    q.color[0].type = 2;
    q.pending.push_back(pending(10, r1.handle()));
    q.pending.push_back(pending(11, r2.handle()));
    made.insert(0xC);   // (C translated already)
    replay_at = {&q, &q.pending[0], 0, now_next};
    translate_ahead();
    const bool ok = same({{0xA, 7, false, 2, 0}, {0xA, 7, false, 2, 0}, {0xB, 7, true, 0, 0}, {0xC, 7, false, 1, 0},
                          {0xC, 7, true, 0, 0}});
    if (!ok) show();
    expect(ok, "each draw and dispatch after the op asks for its program with the state the replay will have there");
    expect(q.s.vattr[0] == 0 && q.s.prog.serial == 0xA, "the look leaves the queue's own state as it was");
    expect(found == 2 && looks == 1, "the programs found being translated are counted once each, translated ones not");

    // (a submit that came since: a second wait before the place read up to reads it on from there, with the state there)
    Recording r3;
    bind_program(r3, D);
    draw(r3);
    q.pending.push_back(pending(12, r3.handle()));
    asked.clear();
    translate_ahead();
    const bool on = same({{0xD, 7, false, 1, 0}});
    if (!on) show();
    expect(on, "a later wait reads on from where the look read up to, a submit that came since with the state there");
    asked.clear();
    const int64_t looked = looks;
    translate_ahead();
    expect(asked.empty() && looks == looked, "nothing read twice, and a wait with nothing new to read is no look");
}

// Ten draws of program A then program E: a look that takes 1 s stops, the next wait reads on from there; with the replay past
// that place, a look begins at the replay's op with the replay's state
void a_look_stops() {
    begin();
    Recording r;
    const size_t now_next = draw(r);
    for (int i = 0; i < 4; i++) draw(r);
    bind_program(r, E);
    size_t e_next[4];
    for (size_t& at : e_next) at = draw(r);
    Queue q;
    q.s.prog = A, q.s.has_prog = true;
    q.pending.push_back(pending(20, r.handle()));
    clock_step = 400'000'000;   // (0.4 s a reading of the clock: the third want ends the look past 1 s)
    replay_at = {&q, &q.pending[0], 0, now_next};
    translate_ahead();
    expect(asked.size() == 3, "a look stops once it has taken 1 s");
    translate_ahead();
    expect(asked.size() == 6 && asked[3].serial == 0xA && asked[4].serial == 0xE,
           "the next wait reads on from where the look stopped, with the state it had there");
    // (the replay past that place, at E's third draw with Z bound in its state: the look begins at the op after it)
    asked.clear();
    q.s.prog = Z;
    replay_at = {&q, &q.pending[0], 0, e_next[2]};
    clock_step = 0;
    translate_ahead();
    const bool restart = asked.size() == 1 && asked[0].serial == 0x2;
    if (!restart) show();
    expect(restart, "with the replay past the place the look read up to, a look begins at the replay's op with its state");
}

void outside_an_op() {
    begin();
    Recording r;
    draw(r);
    Queue q;
    q.s.prog = A, q.s.has_prog = true;
    q.pending.push_back(pending(30, r.handle()));
    translate_ahead();
    expect(asked.empty() && looks == 0, "outside an op the replay runs, nothing is asked");
}

void switched_off() {
    begin();
    ahead_switch = 0;
    Recording r;
    const size_t now_next = draw(r);
    draw(r);
    Queue q;
    q.s.prog = A, q.s.has_prog = true;
    q.pending.push_back(pending(40, r.handle()));
    replay_at = {&q, &q.pending[0], 0, now_next};
    translate_ahead();
    expect(asked.empty() && looks == 0, "RX_D3D12_TRANSLATE_AHEAD=0: nothing is asked");
}

int main(int argc, char** argv) {
    if (argc > 1 && !std::strcmp(argv[1], "off")) {   // (the switch is read once a process)
        switched_off();
        return fails ? 1 : 0;
    }
    wants_after_the_op();
    a_look_stops();
    outside_an_op();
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


def wiring(fails, src, draw):
    """The replay sets its place around each op, and the waits for a program look ahead first"""
    rep = block(src, "bool replay(Queue& q, Pending& p, bool force) {")
    set_at, run_op, clear = (rep.find(x) for x in ("replay_at = {&q, &p, p.at, off + h->size};", "op(q, p, h);",
                                                   "replay_at = {};"))
    if not (0 <= set_at < run_op < clear):
        fails.append("d3d_replay.cpp: replay sets the replay's place before op() and clears it after")
    wait = block(draw, "static void program_wait_ahead(const Program& p) {")
    if not (0 <= wait.find("translate_ahead();") < wait.find("program_wait(p);")):
        fails.append("d3d_draw.cpp: program_wait_ahead looks ahead before it waits")
    for marker, what in (("static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {", "a draw"),
                         ("static bool dispatch_one(const State& s, uint64_t indirect = 0) {", "a dispatch"),
                         ("static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {", "a mesh draw")):
        body = block(draw, marker)
        if "program_wait_ahead(*p)" not in body or "program_wait(*p)" in body:
            fails.append("d3d_draw.cpp: %s waits for its program through program_wait_ahead" % what)
    ahead = block(draw, "const void* program_ahead(const State& s, bool compute, const uint8_t types[8]) {")
    if "program_for(s, compute," not in ahead:
        fails.append("d3d_draw.cpp: program_ahead asks program_for, as the replay's draw does")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    fails = []
    src = REPLAY.read_text(encoding="utf-8")
    draw = DRAW.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    wiring(fails, src, draw)
    code = HARNESS % {
        "state": block(internal, "struct State {"),
        "payload": "\n".join(block(src, marker) for marker in ("template <class T>\nconst T* payload(const nvn_op_hdr* h) {",
                                                               "template <class T>\nT payload_or_zero(const nvn_op_hdr* h) {")),
        "bind": block(src, "void bind(State& s, const nvn_op_hdr* h) {"),
        "records": block(src, "struct Pending {") + ";\n" + block(src, "struct Queue {") + ";",
        "replay_at": between(src, "struct ReplayAt {", "\n// A submit replayed from where it stopped"),
        "types_ahead": block(draw, "void colour_types_ahead(const nvn_p_set_rt& rt, uint8_t types[8]) {"),
        "ahead": between(src, "struct Ahead {", "}  // namespace\n\n// doc: docs/d3d12.md#36-workers\n// At a load"),
        "translate": block(src, "void translate_ahead() {"),
    }
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-ahead-") as temporary:
        folder = Path(temporary)
        (folder / "ahead_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_ahead_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-I", str(RENDER), str(folder / "ahead_test.cpp"), "-o", str(exe)] + static):
            fails.append("translate_ahead and what it reads do not build")
        else:
            if run([str(exe)]):
                fails.append("the look ahead of a wait for a translation asks for the wrong programs")
            if run([str(exe), "off"]):
                fails.append("RX_D3D12_TRANSLATE_AHEAD=0 does not turn the look off")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("ok: a wait for a translation starts the translations the submitted work asks for after it")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
