"""The Direct3D 12 back end's memos of what a draw asked before (RX_D3D12_MEMOS, gpu/d3d12/d3d_shader.cpp): program_for's
memo of the programs asked for (bit 1) and the texture answers kept by texture id (bit 2) give what asking anew gives.

program_for found a draw's program by reading its stages' codes, making its key and looking the key's variants up in a map,
for each draw; texture_answer copied the texture id's registration out twice for each answer a variant is checked against.
program_for, its memo (Asked, asked_slot, asked_same, asked_keep) and texture_answer are cut out of the source and run
here on stand-ins: programs of each kind (graphics, compute, mesh, and one asked both as a graphics and a compute program),
by serial, two of them in one slot of the memo; keys that read the formats of four of the sixteen vertex attributes (not
their offsets and streams, as graphics_key) and every colour target's type; variants translated anew as the textures'
answers change, some failing, some made on a worker a while.
  - 30,000 asks, each asked with the memo on and off in turn (either first): the same program, or none, each time, and the
    memo found most of them, among them asks whose attributes differ from the last ask's in their offsets and streams alone;
  - 200,000 texture answers as texture ids are registered anew (another target or format, or the same again), with ids
    4,096 apart sharing a slot and the handles' sampler bits changing: each the registration's answer; none kept while the
    lookups take their locks (RX_D3D12_LOCKED_LOOKUPS=1);
  - each check of a memo taken out in turn (the serial, the vertex attributes, the colour targets' types, the kind, a
    failed variant, the texture id, the registration's version): the run fails.

    python -I -B tests/test_d3d12_memos.py [--cxx clang++]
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
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.cpp"
PROGRAM_FOR = "const Program* program_for(const State& s, bool compute, const uint8_t color_types[8]) {"
TEXTURE_ANSWER = "uint8_t texture_answer(uint32_t handle) {"
ANSWER_COUNTS = "std::atomic<int64_t> st_answers_memo{0}, st_answers_asked{0};"
# (each memo's checks, taken out in turn: (what, the part it is in, the text, what it becomes); the run must fail)
BROKEN = [
    ("the serial unchecked", "asked", "if (a.serial != s.prog.serial || !a.variants) return false;", "if (!a.variants) return false;"),
    ("the vertex attributes unchecked", "asked", "same_formats(a.vattr, s.vattr)", "true"),
    ("the formats unchecked", "asked", "if (x.fmt != y.fmt) return false;", ""),
    ("the colour targets' types unchecked", "asked", "if (!ct || std::memcmp(a.ct, ct, sizeof a.ct)) return false;",
     "if (!ct) return false;"),
    ("the kind unchecked", "asked", "if (compute) return a.kind == 1;", "if (compute) return true;"),
    ("a failed variant passed over", "program_for",
     "for (auto& p : *asked->variants) {\n                if (program_made(*p) && p->failed) return nullptr;\n",
     "for (auto& p : *asked->variants) {\n"),
    ("the texture id unchecked", "answer", "e.id == id && e.version == version", "e.version == version"),
    ("the registration's version unchecked", "answer", "e.id == id && e.version == version", "e.id == id"),
]

HARNESS = r"""
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <random>
#include <unordered_map>
#include <vector>

namespace Shader {
enum class TextureType : uint8_t { Color1D, ColorArray1D, Color2D, ColorArray2D, Color3D, ColorCube, ColorArrayCube, Buffer,
                                   Color2DRect };
}

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

std::atomic<int> memos_now{0};   // (d3d_draw.cpp's RX_D3D12_MEMOS)

// ---- what program_for reads (d3d_internal.h's State, d3d_shader.h's Code and Program: the parts the cut reads)
struct Prog {
    uint64_t serial = 0;
};
typedef struct { uint32_t fmt : 8, offset : 19, stream : 5; } nvn_va_st;   // (gpu/render/rx_nvn.h)
struct State {
    Prog prog;
    bool has_prog = true;
    uint32_t vattr[16]{};
};
struct Code {
    int stage = 0;
    bool header_only = false;
    uint64_t key = 0;
};
struct Program {
    uint64_t key = 0;
    bool compute = false, failed = false, making = false;
    uint32_t answer = 0;   // (what the bound textures answered when it was translated: still_valid's)
    bool fails = false;    // (made on a worker: failed once it is made)
    long id = 0;
};
std::mutex shader_mu;
std::unordered_map<uint64_t, std::vector<Code>> codes;   // (the programs, by serial)
long codes_asked = 0;
const std::vector<Code>& codes_of(const State& s) {
    codes_asked++;
    return codes[s.prog.serial];
}
// (a key reads the formats of the first four vertex attributes and every colour target's type)
uint64_t graphics_key(const Code& vs, const Code* fs, const uint32_t vattr[16], const uint8_t color_types[8]) {
    uint64_t k = vs.key * 31 + (fs ? fs->key : 7);
    for (int i = 0; i < 4; i++) k = k * 1000003 + (vattr[i] & 0xFFu);
    for (int i = 0; i < 8; i++) k = k * 131 + color_types[i];
    return k;
}
uint64_t mesh_key(const Code* task, const Code& mesh, const Code* fs, const Code* prim, const uint8_t color_types[8]) {
    uint64_t k = mesh.key * 37 + (task ? task->key : 3) * 7 + (fs ? fs->key : 5) + (prim ? prim->key : 11) * 13;
    for (int i = 0; i < 8; i++) k = k * 131 + color_types[i];
    return k ^ 0x5bd1e995ull;
}
std::unordered_map<uint64_t, std::vector<std::unique_ptr<Program>>> programs;
void progcache_load(uint64_t, std::vector<std::unique_ptr<Program>>&) {}
void progcache_save(const Program&) {}
bool program_made(const Program& p) { return !p.making; }
std::unordered_map<uint64_t, uint32_t> answer_now;   // (by serial: what its draws' textures answer now)
bool still_valid(const State& s, const Program& p) { return p.answer == answer_now[s.prog.serial]; }
std::mt19937 work(77);
long translated = 0;
std::vector<Program*> on_workers;
void made_now(Program& p) {   // (the translation's front end here; a back half that fails, or one left to a worker)
    p.answer = answer_now[0];
    p.id = ++translated;
    const uint32_t r = work() % 100;
    p.fails = r < 4;
    p.making = r >= 50;
    p.failed = p.making ? false : p.fails;
    if (p.making) on_workers.push_back(&p);
}
void translate_into(Program& p, const State& s, const Code*, const Code*, const Code*, const uint8_t[8]) {
    answer_now[0] = answer_now[s.prog.serial];
    made_now(p);
}
void translate_mesh_into(Program& p, const State& s, const Code*, const Code&, const Code*, const Code*, const uint8_t[8]) {
    answer_now[0] = answer_now[s.prog.serial];
    made_now(p);
}
void workers_step() {   // (some of the back halves made: failed now, if they fail)
    for (size_t i = 0; i < on_workers.size();)
        if (work() % 3 == 0) {
            on_workers[i]->failed = on_workers[i]->fails, on_workers[i]->making = false;
            on_workers[i] = on_workers.back(), on_workers.pop_back();
        } else {
            i++;
        }
}

// ---- gpu/d3d12/d3d_shader.cpp, cut: the memo and program_for
@@ASKED@@
@@PROGRAM_FOR@@

// ---- what texture_answer reads: each texture id's registration, its version, the lookups' locks
struct Reg {
    bool ok = false;
    uint8_t type = 0;
    bool integer = false;
};
std::vector<Reg> regs(1u << 20);
std::vector<uint32_t> versions(1u << 20);
uint32_t texture_version(int id) { return id >= 0 && id < (1 << 20) ? versions[(size_t)id] : 0; }
bool locked = false;
bool lookups_locked() { return locked; }
long registrations_read = 0;
Shader::TextureType handle_texture_type(uint32_t handle) {
    registrations_read++;
    const Reg& r = regs[handle & 0xFFFFF];
    return handle && r.ok ? (Shader::TextureType)r.type : Shader::TextureType::Color2D;
}
bool handle_is_integer(uint32_t handle) {
    registrations_read++;
    const Reg& r = regs[handle & 0xFFFFF];
    return handle && r.ok && r.integer;
}

// ---- gpu/d3d12/d3d_shader.cpp, cut
@@ANSWER_COUNTS@@
@@TEXTURE_ANSWER@@

// ---- the checks
void program_memo() {
    std::mt19937 rng(4242);
    std::vector<uint64_t> serials;
    std::vector<int> kinds;   // (0 graphics, 1 compute, 2 mesh, 3 asked both ways)
    const auto add = [&](uint64_t serial, int kind) {
        std::vector<Code>& c = codes[serial];
        if (kind == 0 || kind == 3) c.push_back({0, false, serial * 3}), c.push_back({1, false, serial * 5});
        if (kind == 1 || kind == 3) c.push_back({5, false, serial * 7});
        if (kind == 2) {
            c.push_back({7, false, serial * 11}), c.push_back({1, false, serial * 13});
            if (serial % 2) c.push_back({6, false, serial * 17});
            if (serial % 3 == 0) c.push_back({1, true, serial * 19});   // (a per-primitive output map)
        }
        serials.push_back(serial), kinds.push_back(kind);
        answer_now[serial] = 1;
    };
    for (uint64_t s = 1; s <= 36; s++) add(s, (int)(s % 4));
    // (two more of their kinds in the slots of serial 4, a graphics program, and serial 5, a compute one: the memo's slots)
    int paired = 0;
    for (uint64_t s = 1000; s < 2000000 && paired < 2; s++)
        if (asked_slot(s) == asked_slot(4 + (uint64_t)paired)) add(s, paired ? 1 : 0), paired++;
    CHECK(paired == 2, "no serial shares a slot of the memo with serial 4 or 5 (%d found)", paired);
    // (the second: the first's formats at other offsets and streams; the fmt is a word's low 8 bits here, as with clang)
    const uint32_t vattrs[5][16] = {{1, 2, 3, 4},
                                    {1 | 40u << 8, 2 | 1u << 27, 3 | 7u << 8 | 2u << 27, 4},
                                    {1, 2, 3, 5},
                                    {9, 2, 3, 4},
                                    {1, 2, 3, 4, 0, 0, 0, 0, 0, 0, 6}};
    const uint8_t types[3][8] = {{0}, {1, 0, 2}, {0, 0, 0, 0, 0, 0, 0, 1}};
    long same = 0, none = 0;
    const int64_t memo0 = st_programs_memo.load();
    for (long i = 0; i < 30000; i++) {
        const size_t k = rng() % 8 ? rng() % 12 : rng() % serials.size();   // (mostly a hot few)
        State s;
        s.prog.serial = serials[k];
        std::memcpy(s.vattr, vattrs[rng() % 10 ? rng() % 2 : rng() % 5], sizeof s.vattr);
        const uint8_t* ct = types[rng() % 6 ? 0 : rng() % 3];
        const bool compute = kinds[k] == 1 || (kinds[k] == 3 && rng() % 2);
        if (rng() % 100 < 3) answer_now[s.prog.serial]++;   // (its textures answer otherwise now)
        if (rng() % 4 == 0) workers_step();
        const bool memo_first = rng() % 2;
        memos_now = memo_first ? 7 : 0;
        const Program* a = program_for(s, compute, ct);
        memos_now = memo_first ? 0 : 7;
        const Program* b = program_for(s, compute, ct);
        const Program* with = memo_first ? a : b;
        const Program* without = memo_first ? b : a;
        CHECK(with == without, "ask %ld (serial %llu, %s): the memo gave program %ld, asking anew %ld", i,
              (unsigned long long)s.prog.serial, compute ? "compute" : "graphics or mesh", with ? with->id : -1L,
              without ? without->id : -1L);
        same += with == without;
        none += !without;
    }
    const int64_t found = st_programs_memo.load() - memo0;
    CHECK(found > 15000, "the memo found %lld of 30,000 asks", (long long)found);
    // (serial 4, a graphics program, asked again with its attributes at other offsets and streams: the memo finds it)
    {
        memos_now = 7;
        State s;
        s.prog.serial = 4;
        const uint8_t none[8]{};
        std::memcpy(s.vattr, vattrs[0], sizeof s.vattr);
        const Program* a = program_for(s, false, none);
        const int64_t before = st_programs_memo.load();
        std::memcpy(s.vattr, vattrs[1], sizeof s.vattr);
        const Program* b = program_for(s, false, none);
        CHECK(st_programs_memo.load() == before + 1 && a == b,
              "serial 4 asked with its attributes at other offsets and streams: the memo found it %lld times, program %ld then %ld",
              (long long)(st_programs_memo.load() - before), a ? a->id : -1L, b ? b->id : -1L);
    }
    printf("30,000 asks: the same program each time %ld times (none %ld), the memo found %lld; %ld translated\n", same, none,
           (long long)found, translated);
}

void answer_memo() {
    std::mt19937 rng(99);
    std::vector<int> ids;
    for (int i = 0; i < 48; i++) ids.push_back(1 + i * 37);
    for (int i = 0; i < 8; i++) ids.push_back(ids[(size_t)i] + 4096);   // (in the slots of the first eight)
    for (int id : ids) regs[(size_t)id] = {true, (uint8_t)(rng() % 9), rng() % 2 == 0}, versions[(size_t)id] = 1;
    memos_now = 7;
    const auto want = [](uint32_t h) {
        const Reg& r = regs[h & 0xFFFFF];
        return (uint8_t)((r.ok ? r.type : (uint8_t)Shader::TextureType::Color2D) | (r.ok && r.integer ? 0x80 : 0));
    };
    const int64_t memo0 = st_answers_memo.load();
    for (long i = 0; i < 200000; i++) {
        if (rng() % 100 < 2) {   // (registered anew: another target or format, or the same again)
            const int id = ids[rng() % ids.size()];
            if (rng() % 2) regs[(size_t)id] = {rng() % 8 != 0, (uint8_t)(rng() % 9), rng() % 2 == 0};
            versions[(size_t)id]++;
        }
        const uint32_t h = (uint32_t)ids[rng() % 6 ? rng() % 10 : rng() % ids.size()] | (rng() % 4) << 20;
        const uint8_t got = texture_answer(h);
        CHECK(got == want(h), "answer %ld (texture id %u, version %u): %#x, its registration answers %#x", i, h & 0xFFFFF,
              versions[h & 0xFFFFF], got, want(h));
    }
    CHECK(texture_answer(0) == 0xFF, "no handle: %#x", texture_answer(0));
    const int64_t found = st_answers_memo.load() - memo0;
    CHECK(found > 150000, "the memo kept %lld of 200,000 answers", (long long)found);
    locked = true;   // (RX_D3D12_LOCKED_LOOKUPS=1: each answer read from the registration)
    const long read0 = registrations_read;
    for (int i = 0; i < 1000; i++) texture_answer((uint32_t)ids[0]);
    CHECK(registrations_read - read0 == 2000, "with the lookups' locks: %ld registrations read for 1,000 answers",
          registrations_read - read0);
    locked = false;
    printf("200,000 answers: the memo kept %lld\n", (long long)found);
}
}  // namespace d3d

int main() {
    d3d::program_memo();
    d3d::answer_memo();
    if (d3d::bad) return 1;
    printf("PASS: the memos give what asking anew gives\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = SHADER.read_text(encoding="utf-8")
    parts = {
        "asked": between(src, "struct Asked {", "std::atomic<int64_t> st_translated{0}"),
        "program_for": block(src, PROGRAM_FOR),
        "answer": block(src, TEXTURE_ANSWER),
    }
    if src.count(ANSWER_COUNTS) != 1:
        print("FAIL: d3d_shader.cpp has %d of %r: one" % (src.count(ANSWER_COUNTS), ANSWER_COUNTS))
        return 1

    def code_of(cut):
        return (HARNESS.replace("@@ASKED@@", cut["asked"]).replace("@@PROGRAM_FOR@@", cut["program_for"])
                .replace("@@ANSWER_COUNTS@@", ANSWER_COUNTS).replace("@@TEXTURE_ANSWER@@", cut["answer"]))

    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-memos-") as temporary:
        folder = Path(temporary)

        def build(name, code, quiet=False):
            (folder / (name + ".cpp")).write_text(code, encoding="utf-8")
            exe = folder / (name + ".exe")
            command = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                       "-Wno-unused-parameter", "-Wno-missing-field-initializers", str(folder / (name + ".cpp")), "-o",
                       str(exe)] + static
            if quiet:
                return exe if subprocess.run(command, capture_output=True, timeout=300).returncode == 0 else None
            return exe if run(command) == 0 else None

        exe = build("memos_test", code_of(parts))
        if not exe:
            print("FAIL: program_for and texture_answer do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a memo gave another than asking anew gives")
            return 1
        for k, (what, part, check, instead) in enumerate(BROKEN):
            if parts[part].count(check) != 1:
                print("FAIL: %s has %d of %r (%s): one" % (part, parts[part].count(check), check, what))
                return 1
            broken = dict(parts)
            broken[part] = parts[part].replace(check, instead)
            exe = build("broken_%d" % k, code_of(broken), quiet=True)
            if not exe:
                print("FAIL: the memo with %s does not build" % what)
                return 1
            if subprocess.run([str(exe)], capture_output=True, timeout=300).returncode == 0:
                print("FAIL: the memo with %s passes: the check does not catch it" % what)
                return 1
            print("ok: the memo with %s fails" % what)
    print("PASS: program_for's memo and the texture answers' give what asking anew gives, each of their checks needed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
