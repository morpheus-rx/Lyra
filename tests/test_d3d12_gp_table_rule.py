"""Each draw's global loads read the guest page table alone unless a binding says they must search, with RX_D3D12_GP_TABLE=3
or 4.

With RX_D3D12_GP_TABLE=3 the translator builds each global load both ways behind one branch on bit 0 of the page table word
the push block carries (spirv_emit_context.cpp table_per_draw). The Direct3D 12 back end sets the bit for a draw whose
bindings are not the table's memory (gpu/d3d12/d3d_draw.cpp gp_rule, docs/d3d12.md section 3.8): storage_view notes each
binding of a stage that loads global memory (gp_live_copy, gp_in_place), and push_block makes the word. With =4 a graphics
or compute program is translated twice, the table alone and the search, and the draw's pipeline chooses by the same rule:
push_block says whether the draw must search, and pushes no bit for such a program; a mesh program's draws still push it.

The rule's functions and push_block are cut out of the source and run with stand-ins for the live copies, the list's switches,
the mirror twin and the page table, against the page table's real windows (gpu/vk/page_table_census.h):
  - RX_D3D12_GP_TABLE=0 and =1: the word is the table's view as before (the twin's on a twin list), bit 0 clear, nothing
    counted, no search said;
  - =3: a draw with nothing noted reads the table alone; a live copy written by the draw, bound by a stage that stores global
    memory, or written before searches; a clean live copy reads the table, unless it is written by the time the push block is
    made, or lies outside the table's windows; a bounce, a range outside the windows, and a pointer table's pool on the other
    side of the mirror twin from the list's table (mirrored on the main table, in place on the twin) search, the same pool on
    its own side does not; no table at all: the word is 1;
  - =4: the same cases, push_block saying each draw's search as =3's bit does, the word's bit 0 clear for a graphics or
    compute program (no table: the word 0) and set as with =3 for a mesh program;
  - gp_decides, gp_per_draw and gp_two: for each mode and kind of program, whether the rule is made, the word's bit chooses,
    or the pipeline does;
  - RX_D3D12_GP_TABLE_DRAWS=1 makes every draw search and =2 none, while the counts still say what the rule said, with =3 and
    =4; the first reason is the one counted; a take begins clean (gp_reset);
  - gp_push_search sets bit 0 of the word alone, and gp_push_searches reads it.
Then the same with the source broken in the ways that matter (the clean copies not looked at again, the switch ignored, a
dirty copy taken as clean, the twin ignored, a clean copy outside the windows taken, no table read as a table, another bit
set, =4 pushing the bit for a graphics program, =4's rule not made, the search not said, =4's mesh programs choosing by
pipeline): each must fail.

    python -I -B tests/test_d3d12_gp_table_rule.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
CENSUS = ROOT / "gpu" / "vk" / "page_table_census.h"

HARNESS = r"""
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <utility>
#include <vector>
#include "%(census)s"

namespace Shader::Backend::SPIRV {
constexpr uint32_t RESCALING_LAYOUT_DOWN_FACTOR_OFFSET = 4, RENDERAREA_LAYOUT_OFFSET = 16, GUEST_PAGES_PUSH_OFFSET = 32;
}  // namespace Shader::Backend::SPIRV

namespace d3d {

int mode = 0;   // (RX_D3D12_GP_TABLE)
int gp_table_mode() { return mode; }
constexpr uint32_t kPushWords = 32;
constexpr uint64_t kPagesView = 3, kMirrorPagesView = 77;
struct Stage {
    struct {
        bool uses_render_area = false;
    } info;
};
struct Program {
    std::vector<Stage> stages;
    bool mesh = false;
};
const void* pages_cpu = nullptr;   // (the page table, when made)
void pools_open_all() {}
bool twin = false;                 // (the list's table: the mirror twin)
bool mirror_pages_on() { return twin; }
struct ListSwitches {
    int gp_draws = 0;
};
ListSwitches switches;
const ListSwitches& list_switches() { return switches; }
struct LiveRange {
    uint64_t lo = 0, hi = 0;
    bool dirty = true;
};
struct LiveSet {
    std::vector<LiveRange> v;
    LiveRange* holding(uint64_t lo, uint64_t hi) {
        for (LiveRange& r : v)
            if (r.lo <= lo && hi <= r.hi) return &r;
        return nullptr;
    }
} live;

%(why)s;
%(rule)s gp_rule;
%(decides)s
%(per_draw)s
%(two)s
%(note)s
%(reset)s
%(live_copy)s
%(in_place)s
%(push_search)s
%(push_searches)s
%(push_block)s

}  // namespace d3d

using namespace d3d;

int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; std::printf("FAIL: " __VA_ARGS__); std::printf("\n"); } } while (0)

static const uint64_t kIn = 0x1000000000ull + 0x10000, kOut = 0x2000000000ull;   // (in the first window; in none)
static const char* const kWhy[] = {"a written copy", "a stage that stores", "a copy written before", "bounced", "a snapshot",
                                   "outside", "a pointer table's pool", "no table", "a batch's clean copy"};

bool mesh_now = false;        // (the draws' program: a mesh program)
bool searched_last = false;   // (what push_block said of the last draw)

const char* side() {   // (the mode and the kind of program, for the messages)
    static char b[32];
    std::snprintf(b, sizeof b, "=%%d%%s", mode, mesh_now ? " (mesh)" : "");
    return b;
}

uint64_t word_of(const uint32_t* push) {
    uint64_t w;
    std::memcpy(&w, reinterpret_cast<const uint8_t*>(push) + Shader::Backend::SPIRV::GUEST_PAGES_PUSH_OFFSET, 8);
    return w;
}

void clear_counts() {
    gp_rule.draws = gp_rule.searched = 0;
    for (int64_t& v : gp_rule.by) v = 0;
}

// a draw: its take (the notes), then its push block; the word, and the counts as one draw's
uint64_t draw(void (*notes)()) {
    gp_reset();
    if (notes) notes();
    Program p;
    p.stages.resize(2);
    p.mesh = mesh_now;
    uint32_t push[kPushWords];
    searched_last = push_block(p, 1920, 1080, push);
    return word_of(push);
}

int reason() {   // (the one reason counted, -1 none; -2 more than one)
    int at = -1;
    for (int i = 0; i < kGpWhys; i++)
        if (gp_rule.by[i]) at = at == -1 && gp_rule.by[i] == 1 ? i : -2;
    return at;
}

void expect(const char* what, void (*notes)(), bool search, int why) {
    clear_counts();
    const uint64_t w = draw(notes);
    const uint64_t table = (twin ? kMirrorPagesView : kPagesView) << 32;
    const bool bit = mode == 3 || mesh_now;   // (=4: a graphics or compute program's pipeline chooses, no bit pushed)
    CHECK((w & ~1ull) == table, "%%s, %%s: the word %%#llx is not the table's view %%#llx", side(), what, (unsigned long long)w,
          (unsigned long long)table);
    CHECK(((w & 1) != 0) == (bit && search), "%%s, %%s: the word's bit 0 %%s", side(), what, (w & 1) ? "set" : "clear");
    CHECK(searched_last == search, "%%s, %%s: %%s", side(), what,
          search ? "reads the table alone, where it must search" : "searches");
    CHECK(gp_rule.draws == 1, "%%s, %%s: %%lld draws counted", side(), what, (long long)gp_rule.draws);
    CHECK(gp_rule.searched == (why >= 0), "%%s, %%s: %%lld counted as searching", side(), what, (long long)gp_rule.searched);
    CHECK(reason() == why, "%%s, %%s: counted as %%s, not %%s", side(), what,
          reason() >= 0 ? kWhy[reason()] : reason() == -1 ? "none" : "several", why >= 0 ? kWhy[why] : "none");
}

// the rule's cases, in the mode and for the kind of program set
void rule_cases() {
    expect("nothing noted", nullptr, false, -1);
    expect("a live copy the draw writes", [] { gp_live_copy(true, false, false, kIn, kIn + 64); }, true, kGpCopyWritten);
    expect("a live copy a stage that stores binds", [] { gp_live_copy(false, true, false, kIn, kIn + 64); }, true, kGpCopyStores);
    expect("a live copy written before", [] { gp_live_copy(false, false, true, kIn, kIn + 64); }, true, kGpCopyDirty);
    expect("a clean live copy", [] { gp_live_copy(false, false, false, kIn, kIn + 64); }, false, -1);
    expect("a clean live copy a later stage writes", [] {
        gp_live_copy(false, false, false, kIn, kIn + 64);
        live.v[0].dirty = true;   // (the fragment stage's written view of it, after the vertex stage's)
    }, true, kGpCopyDirty);
    live.v[0].dirty = false;
    expect("a clean live copy outside the table's windows", [] { gp_live_copy(false, false, false, kOut, kOut + 64); }, true,
           kGpOutside);
    expect("a bounce", [] { gp_in_place(true, kIn, kIn + 64, false, false, false); }, true, kGpBounced);
    expect("in place outside the windows", [] { gp_in_place(false, kOut, kOut + 64, false, false, false); }, true, kGpOutside);
    expect("in place", [] { gp_in_place(false, kIn, kIn + 64, false, false, false); }, false, -1);
    expect("in its mirror", [] { gp_in_place(false, kIn, kIn + 64, false, true, false); }, false, -1);
    expect("a pointer table's pool mirrored, the main table", [] { gp_in_place(false, kIn, kIn + 64, true, true, false); }, true,
           kGpPointerPool);
    expect("a pointer table's pool in place, the twin", [] { gp_in_place(false, kIn, kIn + 64, true, false, true); }, true,
           kGpPointerPool);
    expect("a pointer table's pool in place, the main table", [] { gp_in_place(false, kIn, kIn + 64, true, false, false); }, false,
           -1);
    twin = true;
    expect("a pointer table's pool mirrored, the twin", [] { gp_in_place(false, kIn, kIn + 64, true, true, true); }, false, -1);
    twin = false;
    expect("the first reason counted", [] {
        gp_note(kGpSnapshot);
        gp_live_copy(true, false, false, kIn, kIn + 64);
    }, true, kGpSnapshot);
}

int main() {
    static int dummy;
    pages_cpu = &dummy;
    live.v = {{kIn, kIn + 0x1000, false}, {kOut, kOut + 0x1000, false}};

    // =0 and =1: the word as before
    for (int m : {0, 1}) {
        mode = m;
        for (bool t : {false, true}) {
            twin = t;
            clear_counts();
            const uint64_t w = draw([] { gp_live_copy(true, false, false, kIn, kIn + 64); });
            CHECK(w == ((t ? kMirrorPagesView : kPagesView) << 32), "mode %%d%%s: the word %%#llx", m, t ? " (twin)" : "",
                  (unsigned long long)w);
            CHECK(!searched_last, "mode %%d: push_block says the draw searches", m);
            CHECK(gp_rule.draws == 0, "mode %%d: counted", m);
        }
    }
    twin = false;

    // =3; =4 for a graphics or compute program, and for a mesh program
    mode = 3;
    rule_cases();
    mode = 4;
    rule_cases();
    mesh_now = true;
    rule_cases();
    mesh_now = false;

    // no table: the word is 1 (=4, a graphics or compute program: 0, and push_block says it searches)
    pages_cpu = nullptr;
    mode = 3;
    clear_counts();
    CHECK(draw(nullptr) == 1 && searched_last, "no table: the word is not 1");
    CHECK(gp_rule.by[kGpNoTable] == 1, "no table: not counted");
    mode = 4;
    CHECK(draw(nullptr) == 0 && searched_last, "=4, no table: the word is not 0, or push_block says the draw reads the table");
    mesh_now = true;
    CHECK(draw(nullptr) == 1 && searched_last, "=4 (mesh), no table: the word is not 1");
    mesh_now = false;
    pages_cpu = &dummy;

    // RX_D3D12_GP_TABLE_DRAWS: 1 every draw searching, 2 none; the counts say what the rule said
    mode = 3;
    switches.gp_draws = 1;
    clear_counts();
    CHECK(draw(nullptr) & 1, "RX_D3D12_GP_TABLE_DRAWS=1: a draw reads the table alone");
    CHECK(gp_rule.searched == 0, "RX_D3D12_GP_TABLE_DRAWS=1: counted as the rule's search");
    mode = 4;
    CHECK(draw(nullptr) == kPagesView << 32 && searched_last, "=4, RX_D3D12_GP_TABLE_DRAWS=1: a draw reads the table alone");
    mode = 3;
    switches.gp_draws = 2;
    clear_counts();
    CHECK(!(draw([] { gp_live_copy(true, false, false, kIn, kIn + 64); }) & 1), "RX_D3D12_GP_TABLE_DRAWS=2: a draw searches");
    CHECK(gp_rule.searched == 1, "RX_D3D12_GP_TABLE_DRAWS=2: the rule's search not counted");
    mode = 4;
    draw([] { gp_live_copy(true, false, false, kIn, kIn + 64); });
    CHECK(!searched_last, "=4, RX_D3D12_GP_TABLE_DRAWS=2: a draw searches");
    mode = 3;
    pages_cpu = nullptr;
    CHECK(draw(nullptr) == 1, "RX_D3D12_GP_TABLE_DRAWS=2, no table: the word is not 1");
    pages_cpu = &dummy;
    switches.gp_draws = 0;

    // which way a program's draws choose: the word's bit (=3, and =4's mesh programs) or the pipeline (=4's others)
    for (int m : {0, 1, 3, 4}) {
        mode = m;
        CHECK(gp_decides() == (m == 3 || m == 4), "mode %%d: gp_decides says %%d", m, (int)gp_decides());
        for (bool mesh : {false, true}) {
            Program p;
            p.mesh = mesh;
            CHECK(gp_per_draw(p) == (m == 3 || (m == 4 && mesh)), "mode %%d%%s: gp_per_draw says %%d", m, mesh ? " (mesh)" : "",
                  (int)gp_per_draw(p));
            CHECK(gp_two(p) == (m == 4 && !mesh), "mode %%d%%s: gp_two says %%d", m, mesh ? " (mesh)" : "", (int)gp_two(p));
        }
    }
    mode = 3;

    // a take begins clean
    gp_live_copy(true, false, false, kIn, kIn + 64);
    gp_live_copy(false, false, false, kIn, kIn + 64);
    gp_reset();
    CHECK(!gp_rule.search && gp_rule.why == -1 && gp_rule.clean.empty(), "gp_reset leaves the last take's notes");

    // the word's bit 0, alone
    uint32_t push[kPushWords] = {};
    const uint64_t w = kPagesView << 32;
    std::memcpy(reinterpret_cast<uint8_t*>(push) + Shader::Backend::SPIRV::GUEST_PAGES_PUSH_OFFSET, &w, 8);
    CHECK(!gp_push_searches(push), "gp_push_searches: a clear word searches");
    gp_push_search(push);
    CHECK(gp_push_searches(push) && word_of(push) == (w | 1), "gp_push_search: the word %%#llx", (unsigned long long)word_of(push));
    for (uint32_t i = 0; i < kPushWords; i++)
        if (i != Shader::Backend::SPIRV::GUEST_PAGES_PUSH_OFFSET / 4 && i != Shader::Backend::SPIRV::GUEST_PAGES_PUSH_OFFSET / 4 + 1)
            CHECK(push[i] == 0, "gp_push_search: word %%u changed", i);

    if (!fails) std::printf("ok: each draw's global loads read the page table alone unless a binding says they must search\n");
    return fails ? 1 : 0;
}
"""

# (what, part, old, new): the source broken in a way that matters
BROKEN = [
    ("the clean copies not looked at again", "push_block", "r && r->dirty", "r && r->lo == 1"),
    ("the switch ignored", "push_block", "const int draws = list_switches().gp_draws;", "const int draws = 0;"),
    ("a dirty copy taken as clean", "live_copy", "else if (dirty) gp_note(kGpCopyDirty);", ""),
    ("the twin ignored", "in_place", "mirrored != twin", "mirrored"),
    ("a clean copy outside the windows taken", "live_copy", "else if (mkwvk::page_table_outside(lo, hi)) gp_note(kGpOutside);", ""),
    ("no table read as a table", "push_block", "search = !table ||", "search ="),
    ("another bit set", "push_search", "b[0] |= 1;", "b[0] |= 2;"),
    ("=4 pushing the bit for a graphics program", "per_draw", "(gp_table_mode() == 4 && p.mesh)", "gp_table_mode() == 4"),
    ("=4's rule not made", "decides", " || gp_table_mode() == 4", ""),
    ("the search not said", "push_block", "return search;", "return false;"),
    ("=4's mesh programs choosing by pipeline", "two", " && !p.mesh", ""),
]


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def build_and_run(cxx, parts, folder, name):
    src = folder / f"{name}.cpp"
    exe = folder / f"{name}.exe"
    src.write_text(HARNESS % parts, encoding="utf-8")
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   str(src), "-o", str(exe)] + static)
    if rc:
        return None, out
    rc, out = run([str(exe)])
    return rc, out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = DRAW.read_text(encoding="utf-8")
    parts = {
        "census": CENSUS.as_posix(),
        "why": block(src, "enum GpWhy {"),
        "rule": block(src, "struct GpRule {"),
        "decides": block(src, "bool gp_decides() {"),
        "per_draw": block(src, "bool gp_per_draw(const Program& p) {"),
        "two": block(src, "bool gp_two(const Program& p) {"),
        "note": block(src, "void gp_note(GpWhy why) {"),
        "reset": block(src, "void gp_reset() {"),
        "live_copy": block(src, "void gp_live_copy(bool written, bool stores, bool dirty, uint64_t lo, uint64_t hi) {"),
        "in_place": block(src, "void gp_in_place(bool bounced, uint64_t lo, uint64_t hi, bool pointer_pool, bool mirrored, bool twin) {"),
        "push_search": block(src, "void gp_push_search(uint32_t* push) {"),
        "push_searches": block(src, "bool gp_push_searches(const uint32_t* push) {"),
        "push_block": block(src, "bool push_block(const Program& p, uint32_t width, uint32_t height, uint32_t out[kPushWords]) {"),
    }
    fails = []
    with tempfile.TemporaryDirectory(prefix="d3d12-gp-table-rule-") as temporary:
        folder = Path(temporary)
        rc, out = build_and_run(args.cxx, parts, folder, "gp_rule")
        print(out)
        if rc is None:
            fails.append("the rule and the push block do not build")
        elif rc:
            fails.append("a draw's load path is not as its bindings say")
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                fails.append(f"broken variant {what!r}: {old!r} not found once in {part}")
                continue
            broken = dict(parts, **{part: parts[part].replace(old, new)})
            rc, out = build_and_run(args.cxx, broken, folder, f"broken{i}")
            if rc is None:
                fails.append(f"broken variant {what!r} does not build: {out[:300]}")
            elif rc == 0:
                fails.append(f"broken variant {what!r} passes")
            else:
                print(f"ok: broken ({what}) fails")
    for f in fails:
        print("FAIL: " + f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
