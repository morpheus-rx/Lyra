"""The preparation on the Direct3D 12 back end (gpu/d3d12/d3d_prepare.cpp, docs/d3d12.md section 3.5): with
RX_D3D12_PREPARE=1, every program of the game's shader list (longshot_shaders.bin, from nx2/shader_census.py) translated
into the program cache ahead of play, as a draw with nothing bound would translate it.

Cut out of the sources and run on made-up data (no game data):
  - seed_list_read (d3d_prepare.cpp), on shader lists written here: a list of three stages and two programs read with each
    stage's place, and an empty one; a list with another head, more programs or stages than a game has, a stage head, its
    bytes or the programs cut short, a stage larger than a game's, a program of no stages or of nine, or one naming a stage
    past the list's, refused with its reason; and a list read after a refused one read whole;
  - c0's layout for a compute stage translated with nothing bound (d3d_bank.cpp cs_layout, cs_layout_assume,
    cs_assumed_buffer_word): the assumed control section's layout, also where the thread's last program was the blank
    state's (its serial 0, the case an override checked after the thread's copy would miss); the bound program's again once
    it is let go; and the words that begin an entry of its uniform and storage buffer tables (16 of each at the most) as the
    ones that hold buffers' addresses, no other.
And read from the sources: api_start starts the preparation once the swapchain is made, mkwvk_init not; a blank
state's storage buffer question is answered from that layout or counted, before any constant buffer is read; a program
that asked is left to play before its back half is queued (a mesh program's before its native half too); the
preparation's failures are not kept (a mesh program's by either half); prepare_program looks a key up before it parses,
marks the program its own before translating it, makes the key as parse_code does, and a mesh program's as program_for
does; its thread waits with job_wait_for (a program_wait is the replay's, in its counts), and lets a program go once its
native half is made too.

    python -I -B tests/test_d3d12_prepare.py [--cxx clang++]
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
PREPARE = D3D12 / "d3d_prepare.cpp"
PREPARE_H = D3D12 / "d3d_prepare.h"
BANK = D3D12 / "d3d_bank.cpp"
SHADER = D3D12 / "d3d_shader.cpp"
API = D3D12 / "d3d_api.cpp"

PROGRAM = r'''
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>
#ifndef _WIN32
#define _fseeki64 fseeko
#endif

static int failed = 0;
#define CHECK(what, ok, ...) \
    do { \
        if (!(ok)) { \
            std::printf("FAIL: %%s: ", what); \
            std::printf(__VA_ARGS__); \
            std::printf("\n"); \
            failed++; \
        } \
    } while (0)

// (the guest memory the bound program's control section is read from)
struct Host {
    uint64_t base = 0;
    std::vector<uint8_t> bytes;
    bool gpu_read(uint64_t a, void* d, size_t n) const {
        if (a < base || a - base + n > bytes.size()) return false;
        std::memcpy(d, bytes.data() + (a - base), n);
        return true;
    }
};
static Host guest;
static Host* host = &guest;

struct State {
    struct {
        uint64_t serial = 0;
        uint32_t nstage = 0;
        struct {
            uint64_t control = 0;
        } sd[6];
    } prog;
};

namespace cut {
%(stage_struct)s;
%(list_struct)s;
%(read)s

%(layout)s;
%(layout_of)s
thread_local const uint8_t* cs_assumed = nullptr;
%(cs_layout)s
%(assume)s
%(word)s
}  // namespace cut

// ---- the shader list's file, written here
struct Stage {
    uint64_t key;
    uint32_t stage, control, code;
};
static void put(std::vector<uint8_t>& b, const void* p, size_t n) {
    b.insert(b.end(), (const uint8_t*)p, (const uint8_t*)p + n);
}
static void put32(std::vector<uint8_t>& b, uint32_t v) { put(b, &v, 4); }
static std::vector<uint8_t> list_of(const std::vector<Stage>& stages, const std::vector<std::vector<uint32_t>>& programs,
                                    const char* magic = "HKSEED01") {
    std::vector<uint8_t> b;
    put(b, magic, 8);
    put32(b, (uint32_t)programs.size()), put32(b, (uint32_t)stages.size());
    for (const Stage& s : stages) {
        put(b, &s.key, 8), put32(b, s.stage), put32(b, s.control), put32(b, s.code);
        for (uint32_t i = 0; i < s.control + s.code; i++) b.push_back((uint8_t)(s.key + i));
    }
    for (const auto& p : programs) {
        put32(b, (uint32_t)p.size());
        for (const uint32_t i : p) put32(b, i);
    }
    return b;
}
static std::string folder;
static bool read_list(const std::vector<uint8_t>& bytes, cut::SeedList* out) {
    const std::string path = folder + "/longshot_shaders.bin";
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return std::printf("FAIL: %%s not written\n", path.c_str()), failed++, false;
    std::fwrite(bytes.data(), 1, bytes.size(), f);
    std::fclose(f);
    f = std::fopen(path.c_str(), "rb");
    const bool ok = cut::seed_list_read(f, out);
    std::fclose(f);
    return ok;
}
static void refused(const char* what, const std::vector<uint8_t>& bytes, const char* why) {
    cut::SeedList l;
    l.stages.resize(3), l.programs.resize(2);   // (what a read before left: the refused read clears it)
    const bool ok = read_list(bytes, &l);
    CHECK(what, !ok && l.why.find(why) != std::string::npos, "read %%d, why \"%%s\" (want \"%%s\")", ok, l.why.c_str(), why);
}

static void lists() {
    const int before = failed;
    const std::vector<Stage> three = {{0x1111, 0, 0xd8, 300}, {0x2222, 1, 0xd8, 200}, {0x3333, 5, 0xd8, 64}};
    const std::vector<std::vector<uint32_t>> two = {{0, 1}, {2}};
    {
        cut::SeedList l;
        const bool ok = read_list(list_of(three, two), &l);
        CHECK("a list", ok && l.why.empty() && l.stages.size() == 3 && l.programs == two, "read %%d (%%s), %%zu stages",
              ok, l.why.c_str(), l.stages.size());
        int64_t at = 16;
        for (size_t i = 0; ok && i < 3; i++) {
            const cut::SeedStage& s = l.stages[i];
            at += 20;
            CHECK("a list's stage", s.key == three[i].key && s.stage == three[i].stage && s.control_bytes == three[i].control &&
                  s.code_bytes == three[i].code && s.at == at,
                  "stage %%zu: key %%llx stage %%u, %%u + %%u bytes at %%lld (want at %%lld)", i, (unsigned long long)s.key,
                  s.stage, s.control_bytes, s.code_bytes, (long long)s.at, (long long)at);
            at += three[i].control + three[i].code;
        }
    }
    {
        cut::SeedList l;
        CHECK("an empty list", read_list(list_of({}, {}), &l) && l.stages.empty() && l.programs.empty(), "%%s", l.why.c_str());
    }
    refused("another head", list_of(three, two, "HKSEED02"), "HKSEED01");
    {
        std::vector<uint8_t> b = list_of(three, two);
        const uint32_t many = (1u << 20) + 1;
        std::memcpy(b.data() + 8, &many, 4);
        refused("more programs than a game has", b, "more programs or stages");
        b = list_of(three, two);
        std::memcpy(b.data() + 12, &many, 4);
        refused("more stages than a game has", b, "more programs or stages");
    }
    {
        std::vector<uint8_t> b = list_of(three, two);
        b.resize(16 + 20 + 0xd8 + 300 + 10);   // (in the second stage's head)
        refused("a stage's head cut short", b, "its stages cut short");
        b = list_of(three, two);
        b.resize(b.size() - 4 * 5 - 30);   // (in the last stage's bytes: the programs never reached)
        refused("a stage's bytes cut short", b, "cut short");
        b = list_of(three, two);
        b.resize(b.size() - 2);
        refused("the programs cut short", b, "its programs cut short");
    }
    {   // (the first stage's head says so: refused before its bytes are looked for)
        std::vector<uint8_t> b = list_of(three, two);
        const uint32_t control = (1u << 16) + 1, code = (16u << 20) + 1;
        std::memcpy(b.data() + 16 + 12, &control, 4);
        refused("a control section larger than a game's", b, "larger than a game's");
        b = list_of(three, two);
        std::memcpy(b.data() + 16 + 16, &code, 4);
        refused("a code area larger than a game's", b, "larger than a game's");
    }
    refused("a program of no stages", list_of(three, {{0, 1}, {}}), "no stages, or of more than 8");
    refused("a program of nine stages", list_of(three, {{0, 1, 2, 0, 1, 2, 0, 1, 2}}), "no stages, or of more than 8");
    refused("a program's stage past the list's", list_of(three, {{0, 3}}), "past the list's");
    {
        cut::SeedList l;
        (void)read_list(list_of(three, {{0, 3}}), &l);
        const bool ok = read_list(list_of(three, two), &l);
        CHECK("a list after a refused one", ok && l.why.empty() && l.stages.size() == 3 && l.programs == two, "read %%d (%%s)",
              ok, l.why.c_str());
    }
    if (failed == before)
        std::printf("ok: the shader list read with each stage's place, and refused cut short or made wrong, with its reason\n");
}

// ---- c0's layout for a compute stage with nothing bound
static std::vector<uint8_t> control_of(uint8_t ubo, uint8_t ssbo, uint8_t tex, uint8_t img, uint8_t push_words) {
    std::vector<uint8_t> c(0xd8, 0);
    const uint32_t magic = 0x98761234;
    const uint16_t stage = 5;
    std::memcpy(c.data(), &magic, 4), std::memcpy(c.data() + 0x56, &stage, 2);
    c[0xb1] = ubo, c[0xb2] = ssbo, c[0xb3] = tex, c[0xb6] = img, c[0xa9] = push_words;
    return c;
}
static bool same(const cut::CsLayout& a, const cut::CsLayout& b) {
    return a.ubo == b.ubo && a.ssbo == b.ssbo && a.tex == b.tex && a.img == b.img && a.push == b.push;
}
static void layouts() {
    const int before = failed;
    const std::vector<uint8_t> bound = control_of(1, 1, 4, 0, 2), assumed = control_of(2, 3, 5, 1, 5);
    guest.base = 0x10000, guest.bytes = bound;
    State drawn, blank;
    drawn.prog.serial = 7, drawn.prog.nstage = 1, drawn.prog.sd[0].control = guest.base;
    const cut::CsLayout want_bound = cut::cs_layout_of(bound.data() + 0x58), want_assumed = cut::cs_layout_of(assumed.data() + 0x58);
    CHECK("the bound program's layout", same(cut::cs_layout(drawn), want_bound) && want_bound.ssbo == 1, "not its control section's");
    (void)cut::cs_layout(blank);   // (the thread's last program: the blank state's, serial 0, nothing bound)
    cut::cs_layout_assume(assumed.data());
    const cut::CsLayout got = cut::cs_layout(blank);
    CHECK("the assumed layout", same(got, want_assumed), "%%u uniform and %%u storage buffers (want %%u and %%u): the thread's copy "
          "of its last program came first", got.ubo, got.ssbo, want_assumed.ubo, want_assumed.ssbo);
    CHECK("the assumed layout, a bound program's state", same(cut::cs_layout(drawn), want_assumed), "the bound program's");
    // (push 5 words: 0x20 bytes; uniform buffers at 0x30 and 0x40, storage buffers at 0x50 to 0x70, textures from 0x80)
    for (uint32_t o = 0; o < 0x100; o += 4) {
        const bool want = o == 0x30 || o == 0x40 || o == 0x50 || o == 0x60 || o == 0x70;
        CHECK("a buffer table's word", cut::cs_assumed_buffer_word(o) == want, "c0 +%%#x answered %%d", o, !want);
    }
    cut::cs_layout_assume(nullptr);
    CHECK("let go", same(cut::cs_layout(drawn), want_bound), "the assumed layout still read");
    CHECK("let go", !cut::cs_assumed_buffer_word(0x30), "a word answered with no layout assumed");
    const std::vector<uint8_t> wide = control_of(16, 20, 0, 0, 0);
    cut::cs_layout_assume(wide.data());
    const uint32_t last = 0x10 + 16 * 16 + 15 * 16;   // (the 16th storage buffer's entry: the table's 16 at the most)
    CHECK("16 storage buffers at the most", cut::cs_assumed_buffer_word(last) && !cut::cs_assumed_buffer_word(last + 16),
          "+%%#x %%d, +%%#x %%d", last, cut::cs_assumed_buffer_word(last), last + 16, cut::cs_assumed_buffer_word(last + 16));
    cut::cs_layout_assume(nullptr);
    if (failed == before)
        std::printf("ok: a compute stage's c0 laid out from the control section assumed, its buffer tables' entries as "
                    "addresses\n");
}

int main(int argc, char** argv) {
    if (argc < 2) return std::printf("usage: test <folder>\n"), 2;
    folder = argv[1];
    lists();
    layouts();
    return failed ? 1 : 0;
}
'''


def wiring():
    """The preparation's places in the sources that the program above cannot run"""
    problems = []
    api = API.read_text(encoding="utf-8")
    # (api_start, once the swapchain is made: a start that fails leaves no preparation running beside Vulkan,
    # tests/test_d3d12_start_failed.py)
    start = block(api, "int api_start(void* hwnd) {", where=API)
    refused = block(start, "if (!present_start(hwnd)) {", where=API)
    if start.find("prepare_start();") < start.find(refused) + len(refused):
        problems.append("api_start does not start the preparation once the swapchain is made")
    if "prepare_start()" in block(api, "mkwvk_init(", where=API):
        problems.append("mkwvk_init starts the preparation before the start: a start that fails leaves it beside Vulkan")
    shader = SHADER.read_text(encoding="utf-8")
    ask = block(shader, "bool IsCbufStorageBufferPointer(u32 index, u32 offset) override {", where=SHADER)
    blank_at = ask.find("if (blank_state) {")
    if blank_at < 0:
        problems.append("IsCbufStorageBufferPointer has no answer for a blank state")
    else:
        branch = block(ask[blank_at:], "if (blank_state) {", where=SHADER)
        if "cs_assumed_buffer_word(offset)" not in branch or "pointer_questions++;" not in branch:
            problems.append("a blank state's storage buffer question is not answered from c0's layout, or not counted")
        if 0 <= ask.find("ReadCbufValue(") < blank_at or 0 <= ask.find("pointer_answers") < blank_at:
            problems.append("a blank state's storage buffer question reads the constant buffers first")
    into = block(shader, "void translate_into(Program& p, const State& s,", where=SHADER)
    left = into.find("if (p.prepared && pointer_questions)")
    if left < 0 or left > into.find("job_push("):
        problems.append("translate_into queues the back half of a prepared program that asked a storage buffer question")
    back = block(shader, "void translate_back(Program& p, Back& b) {", where=SHADER)
    if "if (!(p.prepared && p.failed)) progcache_save(p);" not in back or back.count("progcache_save(") != 1:
        problems.append("translate_back keeps the preparation's failures")
    # a mesh program: left to play before either half is pushed; its halves keep no prepared failure; its time not the game's
    mesh_into = block(shader, "void translate_mesh_into(Program& p, const State& s,", where=SHADER)
    left = mesh_into.find("if (p.prepared && pointer_questions)")
    if left < 0 or left > mesh_into.find("mesh_native_front(") or left > mesh_into.find("job_push("):
        problems.append("translate_mesh_into pushes a half of a prepared program that asked a storage buffer question")
    catch = mesh_into.rfind("} catch (const std::exception& e) {")   # (the front end's own: the native half's is before it)
    quiet = mesh_into.find("if (p.prepared) return;", catch)
    if not 0 <= catch < quiet < mesh_into.find("logf(", catch) or quiet > mesh_into.find("st_failed++", catch):
        problems.append("translate_mesh_into logs or counts the preparation's failed front end")
    halves = block(shader, "void mesh_half_done(Program& p, std::atomic<int>& halves) {", where=SHADER)
    if "!(p.prepared && p.failed)) progcache_save(p);" not in halves:
        problems.append("mesh_half_done keeps the preparation's failures")
    mesh_back = block(shader, "void translate_mesh_back(Program& p, MeshBack& b) {", where=SHADER)
    if not 0 <= mesh_back.find("mesh_half_done(") < mesh_back.find("if (p.prepared) return;") < mesh_back.find("work_add("):
        problems.append("translate_mesh_back counts the preparation's time as the game's")
    if "if (!p.prepared) st_translated++;" not in mesh_back or "if (!p.prepared) {" not in mesh_back:
        problems.append("translate_mesh_back counts or logs the preparation's translations as the game's")
    prep = block(shader, "Prepared prepare_program(", where=SHADER)
    for before, after, why in (
            ("programs.count(key)", "parse_code(", "a key this run has is not looked up before the stages are parsed"),
            ("progcache_has(key)", "parse_code(", "a key the cache has is not looked up before the stages are parsed"),
            ("p->prepared = true;", "translate_into(", "the program is not marked the preparation's before it is translated"),
            ("p->prepared = true;", "translate_mesh_into(",
             "a mesh program is not marked the preparation's before it is translated")):
        if not 0 <= prep.find(before) < prep.find(after):
            problems.append(why)
    # a mesh program's key: program_for's, with no per-primitive map and float colour outputs; one with a map left to play
    for_mesh = block(shader, "const Program* program_for(const State& s, bool compute, const uint8_t color_types[8]) {",
                     where=SHADER)
    if "mesh_key(stage_code[6], *stage_code[7], stage_code[1], prim, color_types)" not in for_mesh or \
            "mesh_key(by[6] ? &head[6] : nullptr, head[7], fs_head, nullptr, float_outputs)" not in prep or \
            "const Code* fs_head = by[1] ? &head[1] : nullptr;" not in prep:
        problems.append("prepare_program does not make a mesh program's key as program_for does")
    if "for (const int k : {0, 1, 5, 6, 7})" not in prep or prep.count("for (const int k : {0, 1, 5, 6, 7})") != 2:
        problems.append("prepare_program does not key and parse a mesh program's task and mesh stages")
    if "if (by[k] && header_only(k)) return Prepared::kNotOne;" not in prep or "if (compute || mesh) return Prepared::kNoVariant;" \
            not in prep:
        problems.append("prepare_program translates a mesh program with a per-primitive map, or a bone variant of one")
    if "hash_bytes(by[k]->code, ends[k], hash_bytes(by[k]->control, kControlSize))" not in prep or \
            "hash_bytes(area.data(), area.size(), hash_bytes(ctl, kControlSize))" not in block(shader, "Code parse_code(", where=SHADER):
        problems.append("prepare_program does not make a stage's key as parse_code does")
    run = block(PREPARE.read_text(encoding="utf-8"), "void run() {", where=PREPARE)
    if "program_wait(" in run or "job_wait_for(" not in run:
        problems.append("the preparation's thread waits with program_wait, the replay's (its counts)")
    if "if (program_made(**it) && job_done((*it)->mesh_native_making)) {" not in run or \
            "program_made(oldest) ? oldest.mesh_native_making : oldest.making" not in run:
        problems.append("the preparation lets a mesh program go while its native half still writes into it")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    prepare, header, bank = (p.read_text(encoding="utf-8") for p in (PREPARE, PREPARE_H, BANK))
    find(bank, "thread_local const uint8_t* cs_assumed = nullptr;", where=BANK)
    parts = {
        "stage_struct": block(header, "struct SeedStage {", where=PREPARE_H),
        "list_struct": block(header, "struct SeedList {", where=PREPARE_H),
        "read": block(prepare, "bool seed_list_read(FILE* f, SeedList* out) {", where=PREPARE),
        "layout": block(bank, "struct CsLayout {", where=BANK),
        "layout_of": block(bank, "CsLayout cs_layout_of(const uint8_t* c) {", where=BANK),
        "cs_layout": block(bank, "CsLayout cs_layout(const State& s) {", where=BANK),
        "assume": block(bank, "void cs_layout_assume(const uint8_t* control) {", where=BANK),
        "word": block(bank, "bool cs_assumed_buffer_word(uint32_t offset) {", where=BANK),
    }
    problems = wiring()
    for p in problems:
        print("FAIL: " + p)
    with tempfile.TemporaryDirectory(prefix="d3d12-prepare-") as tmp:
        cpp = Path(tmp) / "prepare.cpp"
        cpp.write_text(PROGRAM % parts, encoding="utf-8")
        exe = Path(tmp) / ("prepare.exe" if sys.platform == "win32" else "prepare")
        cmd = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
        if sys.platform == "win32":
            cmd.insert(1, "-static")
        subprocess.run(cmd, check=True)
        r = subprocess.run([str(exe), tmp])
    if not problems and not r.returncode:
        print("ok: the preparation's wiring: started at api_start, a blank state's questions, its failures not kept")
    return 1 if problems or r.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
