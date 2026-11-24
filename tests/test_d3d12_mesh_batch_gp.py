"""A mesh batch's members read the guest page table unless one must search, as the batch is recorded (RX_D3D12_GP_TABLE=3
and 4; gpu/d3d12/d3d_draw.cpp, the mesh draw's take and mesh_batch_emit; docs/d3d12.md section 3.8).

A mesh draw that may join a batch (mesh_batchable: no stage of its program writes memory) used to search whenever one of its
stages bound a clean live copy, as the push block was made, though the copy was the pool's bytes and no member of a batch
writes memory. Each mesh draw of a batch then drew with the search's programs (S): in Castle Town's market about 21 mesh draws
a frame, and the costliest mesh stage took 177 us against 121 us with the table alone (the B580). The members now keep their
clean copies, and mesh_batch_emit looks at them again: a copy written by the time the batch is recorded makes that member search,
and, as before, one member that searches makes them all.

The rule's functions and push_block (as tests/test_d3d12_gp_table_rule.py cuts them), the mesh draw's rule after its push block,
its member's search and clean copies, and mesh_batch_emit's choice are cut out of the source and run with stand-ins for the live
copies, the list's switches, the pipelines and the members:
  - two members, each binding a clean copy that stays clean: both draw with the table's programs (T), nothing counted;
  - the same, one copy written before the batch is recorded: both draw with S, counted once as a batch's clean copy;
  - a member whose copy was written before its push block (its own rule): both draw with S;
  - a member alone with a clean copy: T;
  - RX_D3D12_GP_TABLE_DRAWS=2: T even with the copy written by then; =1: S;
  - =3: the pushed word's bit 0 set in every member's push block when one searches, clear when none does; no pipeline taken.
Then the same with mesh_batch_emit's look at the clean copies broken (the written check gone, the members' copies not kept):
each must fail.

    python -I -B tests/test_d3d12_mesh_batch_gp.py [--cxx clang++]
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
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
CENSUS = ROOT / "gpu" / "vk" / "page_table_census.h"

HARNESS = r"""
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <utility>
#include <vector>
#include "@@census@@"

namespace Shader::Backend::SPIRV {
constexpr uint32_t RESCALING_LAYOUT_DOWN_FACTOR_OFFSET = 4, RENDERAREA_LAYOUT_OFFSET = 16, GUEST_PAGES_PUSH_OFFSET = 32;
}  // namespace Shader::Backend::SPIRV

namespace d3d {

int mode = 4;   // (RX_D3D12_GP_TABLE)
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
    bool mesh = true;
};
const void* pages_cpu = nullptr;
void pools_open_all() {}
bool mirror_pages_on() { return false; }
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

@@why@@;
@@rule@@ gp_rule;
int64_t st_gp_searching = 0;
@@decides@@
@@per_draw@@
@@two@@
@@note@@
@@reset@@
@@live_copy@@
@@push_search@@
@@push_searches@@
@@push_block@@

// (the pipelines: T's and S's, told apart by their ids)
struct ID3D12PipelineState {
    int id;
};
ID3D12PipelineState t_draw{1}, t_cs{2}, s_draw{11}, s_cs{12};
struct PsoRef {
    ID3D12PipelineState* p = nullptr;
    ID3D12PipelineState* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
struct Pipe {
    PsoRef pso;
};
Pipe s_pipe{{&s_draw}}, s_cpipe{{&s_cs}};
int waited = 0;
void pipe_wait(const Pipe&) { waited++; }

struct MeshMember {
    const Program* p = nullptr;
    ID3D12PipelineState* pso = nullptr;
    ID3D12PipelineState* cs[2]{};
    uint32_t push[kPushWords]{};
    bool search = false;
    Pipe* spipe = nullptr;
    Pipe* scpipe[2]{};
    std::vector<std::pair<uint64_t, uint64_t>> clean;
};
std::vector<MeshMember> ms;
Program program;

// a mesh draw's take: its notes, its push block, the rule after it, its member as it joins (d3d_draw.cpp, cut)
void join(void (*notes)()) {
    gp_reset();
    if (notes) notes();
    const Program* p = &program;
    struct {
        uint32_t width = 1920, height = 1080;
    } tg;
    const bool batchable = true;
    uint32_t push[kPushWords];
@@join@@
    Pipe* spipe = mode == 4 ? &s_pipe : nullptr;
    Pipe* scpipe[2] = {mode == 4 ? &s_cpipe : nullptr, nullptr};
    static MeshMember x;
    x = MeshMember();
    x.p = p, x.pso = &t_draw, x.cs[0] = &t_cs;
    std::memcpy(x.push, push, sizeof push);
@@member@@
    ms.push_back(x);
}

// mesh_batch_emit's choice (cut)
void emit() {
@@emit@@
}

}  // namespace d3d

using namespace d3d;

int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; std::printf("FAIL: " __VA_ARGS__); std::printf("\n"); } } while (0)

static const uint64_t kIn = 0x1000000000ull + 0x10000, kIn2 = kIn + 0x2000;   // (in the table's first window)

uint64_t word_of(const uint32_t* push) {
    uint64_t w;
    std::memcpy(&w, reinterpret_cast<const uint8_t*>(push) + Shader::Backend::SPIRV::GUEST_PAGES_PUSH_OFFSET, 8);
    return w;
}

void start() {
    ms.clear();
    gp_rule.draws = gp_rule.searched = 0;
    for (int64_t& v : gp_rule.by) v = 0;
    live.v = {{kIn, kIn + 0x1000, false}, {kIn2, kIn2 + 0x1000, false}};
}

// the batch's members: each drawn with S (search) or T, and the count as a batch's clean copy
void expect(const char* what, bool search, int64_t batch_count) {
    for (size_t i = 0; i < ms.size(); i++) {
        const MeshMember& x = ms[i];
        if (mode == 4) {
            CHECK(x.pso == (search ? &s_draw : &t_draw) && x.cs[0] == (search ? &s_cs : &t_cs), "=4, %s: member %zu draws with %s",
                  what, i, x.pso == &s_draw ? "the search's programs" : "the table's programs");
        } else {
            CHECK(x.pso == &t_draw && x.cs[0] == &t_cs, "=3, %s: member %zu took another pipeline", what, i);
            CHECK(((word_of(x.push) & 1) != 0) == search, "=3, %s: member %zu's word's bit 0 %s", what, i,
                  (word_of(x.push) & 1) ? "set" : "clear");
        }
    }
    CHECK(gp_rule.by[kGpBatch] == batch_count, "=%d, %s: %lld counted as a batch's clean copy, not %lld", mode, what,
          (long long)gp_rule.by[kGpBatch], (long long)batch_count);
}

void cases() {
    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    join([] { gp_live_copy(false, false, false, kIn2, kIn2 + 64); });
    emit();
    expect("two members whose clean copies stay clean", false, 0);

    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    join([] { gp_live_copy(false, false, false, kIn2, kIn2 + 64); });
    live.v[0].dirty = true;   // (written before the batch is recorded)
    emit();
    expect("a member's clean copy written before the batch is recorded", true, 1);

    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    live.v[1].dirty = true;
    join([] { gp_live_copy(false, false, true, kIn2, kIn2 + 64); });   // (its own rule: a copy written before)
    emit();
    expect("a member whose copy was written before its push block", true, 0);

    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    emit();
    expect("a member alone with a clean copy", false, 0);

    start();
    join(nullptr);
    join(nullptr);
    emit();
    expect("two members with no live copy", false, 0);

    switches.gp_draws = 2;
    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    live.v[0].dirty = true;
    emit();
    expect("RX_D3D12_GP_TABLE_DRAWS=2, the copy written by then", false, 0);
    switches.gp_draws = 1;
    start();
    join([] { gp_live_copy(false, false, false, kIn, kIn + 64); });
    join(nullptr);
    emit();
    expect("RX_D3D12_GP_TABLE_DRAWS=1", true, 0);
    switches.gp_draws = 0;
}

int main() {
    static int dummy;
    pages_cpu = &dummy;
    program.stages.resize(2);
    mode = 4;
    cases();
    mode = 3;
    cases();
    if (!fails) std::printf("ok: a mesh batch's members read the page table unless one must search as the batch is recorded\n");
    return fails ? 1 : 0;
}
"""

# (what, part, old, new): mesh_batch_emit's look at the clean copies broken
BROKEN = [
    ("the written check gone", "emit", "r && r->dirty", "r && r->lo == 1"),
    ("the members' clean copies not kept", "member", "x.clean = gp_rule.clean;", ""),
]


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def build_and_run(cxx, parts, folder, name):
    code = HARNESS
    for k, v in parts.items():
        code = code.replace("@@%s@@" % k, v)
    src = folder / f"{name}.cpp"
    exe = folder / f"{name}.exe"
    src.write_text(code, encoding="utf-8")
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-unused-variable", "-Wno-unused-but-set-variable", str(src), "-o", str(exe)] + static)
    if rc:
        return None, out
    return run([str(exe)])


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
        "per_draw": block(src, "bool gp_per_draw(const Program&) {"),
        "two": block(src, "bool gp_two(const Program&) {"),
        "note": block(src, "void gp_note(GpWhy why) {"),
        "reset": block(src, "void gp_reset() {"),
        "live_copy": block(src, "void gp_live_copy(bool written, bool stores, bool dirty, uint64_t lo, uint64_t hi) {"),
        "push_search": block(src, "void gp_push_search(uint32_t* push) {"),
        "push_searches": block(src, "bool gp_push_searches(const uint32_t* push) {"),
        "push_block": block(src, "bool push_block(const Program& p, uint32_t width, uint32_t height, uint32_t out[kPushWords]) {"),
        "join": between(src, "    bool search = push_block(*p, tg.width, tg.height, push);\n",
                        "    // (RX_D3D12_GP_TABLE=4: S's pipelines, where S's code is not T's."),
        "member": between(src, "            x.search = search, x.spipe = spipe,", "            x.indirect = indirect,"),
        "emit": between(src, "    if (gp_decides()) {   // (RX_D3D12_GP_TABLE=3 and 4: side by side", "    Barriers br;\n"),
    }
    fails = []
    with tempfile.TemporaryDirectory(prefix="d3d12-mesh-batch-gp-") as temporary:
        folder = Path(temporary)
        rc, out = build_and_run(args.cxx, parts, folder, "batch_gp")
        print(out)
        if rc is None:
            fails.append("the rule and mesh_batch_emit's choice do not build")
        elif rc:
            fails.append("a mesh batch's members search where the table gives their bindings")
        else:
            for i, (what, part, old, new) in enumerate(BROKEN):
                if parts[part].count(old) != 1:
                    fails.append(f"broken variant {what!r}: {old!r} not found once in {part}")
                    continue
                rc, out = build_and_run(args.cxx, dict(parts, **{part: parts[part].replace(old, new)}), folder, f"broken{i}")
                if rc is None:
                    fails.append(f"broken variant {what!r} does not build: {out[:300]}")
                elif rc == 0:
                    fails.append(f"broken variant {what!r} passes")
                else:
                    print(f"ok: broken ({what}) fails")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("PASS: a mesh batch's members choose the table or the search as the batch is recorded")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
