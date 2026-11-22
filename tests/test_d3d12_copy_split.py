"""A draw the Direct3D 12 back end records after a copy on the same command list begins a list of its own.

On the Intel Arc B580 (driver 32.0.101.9175, Windows build 29704) a draw recorded after a copy in the same command list faulted
now and then, and the device was lost. In Zora's River it was lost in some runs 190 s into the walk route, each time in the
same draw: the first after the bounce's copies back, at the start of the main pass. With a 256-byte copy before each draw
with global memory (RX_D3D12_COPY_STRESS=2) it was lost in 12 runs of 12, each time in the first draw after such a copy. A
barrier after the copy, the targets bound again or the heaps set again did not help; the list sent after the copy did
(docs/d3d12.md section 6).

gpu/d3d12/d3d_draw.cpp marks each copy it records (list_copied), and a draw's take (take_all) sends the open list first when
it holds a copy since its last draw (copy_split), and takes again on the next list when the take recorded one itself (a
texture's upload). Those are cut out of the source and run here, with live_back (the bounce's copies back), on a stand-in
command list that keeps each list's operations:
  - the bounce's copies back, then a draw: the draw on a list of its own;
  - a draw whose take uploads a texture: the draw, and the tables it took, on the list after the upload's;
  - a draw after a draw with no copy between: the same list;
  - a dispatch after a copy: on the copy's list (the rule is the draws');
  - with RX_D3D12_NO_COPY_SPLIT=1, a draw after a copy on the copy's list, as before.
It checks the rule, not the fault: it does not model the GPU or the driver. Where the source has no list_copied or
copy_split (before the rule), the stand-ins do nothing and the draws go where take_all leaves them.

    python -I -B tests/test_d3d12_copy_split.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import CutError, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"

HARNESS = r"""
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace d3d {

// The command lists the replay sent and the open one (the last): each operation's kind, in order
std::vector<std::vector<std::string>> lists(1);
uint64_t flushes = 0;   // (d3d_draw.cpp's count of the lists sent: rings_flushed adds one at each)
struct ID3D12Resource {};
using D3D12_RESOURCE_STATES = int;
enum : int { D3D12_RESOURCE_STATE_COPY_SOURCE = 1, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_UNORDERED_ACCESS };
struct ID3D12GraphicsCommandList {
    void CopyBufferRegion(ID3D12Resource*, uint64_t, ID3D12Resource*, uint64_t, uint64_t) { lists.back().push_back("copy"); }
} the_list;
ID3D12GraphicsCommandList* cmd() { return &the_list; }
uint64_t cmd_flush() {
    lists.emplace_back();
    return ++flushes;
}

bool env_on(const char* name) {
    const char* e = getenv(name);
    return e && *e && strcmp(e, "0");
}
void logf(const char*, ...) {}

// What live_back reaches beside the list: the bounce's buffers and homes, the traces
ID3D12Resource pool_res, bounce_res;
%(live_range)s;
ID3D12Resource* copy_buf(const LiveRange& r) { return r.buf ? static_cast<ID3D12Resource*>(r.buf) : &bounce_res; }
int64_t live_back_bytes = 0;
void diag_aside(const char*) {}
void diag_aside_end() {}
void buffer_use(ID3D12GraphicsCommandList*, ID3D12Resource*, D3D12_RESOURCE_STATES) {}
bool traced(uint64_t, uint64_t) { return false; }
void home_trace(const char*, ...) {}
bool mirrors_wanted() { return false; }   // (the VRAM mirrors, RX_D3D12_MIRRORS: off here; tests/test_d3d12_mirrors.py has them)
void mirror_mark(uint64_t, uint64_t) {}
void mark_back(uint64_t, uint64_t) {}   // (a live copy going back written, marked: tests/test_d3d12_mirrors.py)
// (the homes' comparison on the GPU, its shadows and RX_D3D12_BACK_CENSUS: none here, each copy goes back whole)
void back_census(ID3D12GraphicsCommandList*, const LiveRange&) {}
void back_diffs(ID3D12GraphicsCommandList*, const std::vector<LiveRange>&, std::vector<uint8_t>&) {}
void shadow_copy(ID3D12GraphicsCommandList*, uint64_t, uint64_t) {}
struct Home {
    uint64_t lo = 0, busy = 0;
    uint32_t gen = 0;
    bool live = false;
};
struct {
    Home* holding(uint64_t, uint64_t) { return nullptr; }
} homes;
struct {
    uint64_t signaled = 0;
} dev;
uint32_t memory_generation() { return 0; }

// What the rule's functions reach: the sampler heap's resets (take_all), the window's counts
struct {
    uint64_t resets = 0;
} samplers;
uint64_t copied_at = ~0ull;
int64_t st_splits = 0, st_splits_bare = 0;
struct OnTheWay { OnTheWay() {} };   // (a list sent on the way, RX_D3D12_KEEP_LIVE: tests/test_d3d12_keep_live.py)
bool mesh_batch_pending = false;   // (d3d_draw.cpp's mesh batches: none here; tests/test_d3d12_mesh_batch.py has them)
void gp_reset() {}   // (RX_D3D12_GP_TABLE=3's per-draw rule, each take's own: tests/test_d3d12_gp_table_rule.py)

%(rule)s
%(live_back)s
%(take_all)s

}  // namespace d3d

using namespace d3d;

static int fails = 0;
static void check(bool ok, const char* what) {
    if (!ok) fails++, std::printf("FAIL: %%s\n", what);
}

// A draw's take, as draw_one makes it: with the draw's flag where take_all has one (2: a stage with global memory)
template <class F>
bool take_draw(F&& take, int draw) {
    if constexpr (requires { take_all(take, draw); }) return take_all(take, draw);
    else return take_all(take);
}

// A draw: its take (which uploads a texture first when `upload`), then the draw on the open list. The list its take ran in last
int draw(bool upload = false, int global = 1) {
    bool uploaded = false;
    int took = -1;
    const bool ok = take_draw(
        [&] {
            if (upload && !uploaded) the_list.CopyBufferRegion(&pool_res, 0, &pool_res, 0, 256), list_copied(), uploaded = true;
            took = (int)lists.size() - 1;
            return true;
        },
        global);
    check(ok, "a draw's take is made");
    lists.back().push_back("draw");
    return took;
}

void dispatch() {
    take_all([] { return true; });
    lists.back().push_back("dispatch");
}

// The bounce's copy of a range goes back to its pool (written: it is copied)
void copy_back() {
    std::vector<LiveRange> out;
    LiveRange r{};
    r.lo = 0x1000, r.hi = 0x2000, r.pool = &pool_res, r.pool_off = 0x1000, r.at = 0;
    out.push_back(r);
    live_back(&the_list, out);
}

// Whether some list holds a draw after a copy with no draw between them
bool draw_after_copy() {
    for (const auto& l : lists) {
        bool copied = false;
        for (const std::string& op : l) {
            if (op == "copy") copied = true;
            if (op == "draw") {
                if (copied) return true;
                copied = false;
            }
        }
    }
    return false;
}

int main(int argc, char** argv) {
    const bool off = argc > 1 && !strcmp(argv[1], "off");   // (RX_D3D12_NO_COPY_SPLIT=1 is set: the draws stay on the copy's list)
    // the bounce's copies back, then a draw
    copy_back();
    draw(false, 2);
    const size_t after_back = lists.size();
    // a draw whose take uploads a texture
    const int took = draw(true);
    const size_t after_upload = lists.size();
    // a draw after a draw
    draw();
    check(lists.size() == after_upload, "a draw after a draw, no copy between, stays on its list");
    // a dispatch after a copy
    copy_back();
    const size_t before_dispatch = lists.size();
    dispatch();
    check(lists.size() == before_dispatch, "a dispatch after a copy stays on the copy's list");
    if (off) {
        check(after_back == 1 && after_upload == 1, "RX_D3D12_NO_COPY_SPLIT=1: no list is sent for a copy");
        check(draw_after_copy(), "RX_D3D12_NO_COPY_SPLIT=1: a draw after a copy is on the copy's list");
    } else {
        check(after_back == 2, "the bounce's copies back go with their list, and the draw after them begins one");
        check(after_upload == 3, "a draw whose take uploads a texture begins the list after the upload's");
        check(took == (int)after_upload - 1, "the draw's tables are taken again on its own list");
        check(!draw_after_copy(), "no list holds a draw after a copy");
    }
    if (!fails) std::printf("ok: %%s\n", off ? "RX_D3D12_NO_COPY_SPLIT=1: the draws on the copies' lists"
                                            : "each draw after a copy on a list of its own");
    return fails ? 1 : 0;
}
"""


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def cut_if_there(src, marker):
    """The block, or "" where the source has none (before the rule: its stand-ins then do nothing)"""
    try:
        return block(src, marker)
    except CutError:
        return ""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = DRAW.read_text(encoding="utf-8")
    rule = "\n".join(cut_if_there(src, m) for m in ("bool copy_split_due() {", "void copy_split(bool global) {"))
    marks = cut_if_there(src, "void list_copied() {")
    rule = (marks or "void list_copied() {}") + "\n" + rule
    code = HARNESS % {
        "live_range": block(src, "struct LiveRange {"),
        "rule": rule,
        "live_back": block(src, "void live_back(ID3D12GraphicsCommandList* l, std::vector<LiveRange>& out) {"),
        "take_all": "template <class F>\n" + block(src, "bool take_all(F&& take"),
    }
    fails = []
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-copy-split-") as temporary:
        folder = Path(temporary)
        (folder / "copy_split_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_copy_split_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", str(folder / "copy_split_test.cpp"), "-o", str(exe)] + static):
            fails.append("the take and the copies back do not build")
        else:
            env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_NO_COPY_SPLIT"}
            if run([str(exe)], env=env):
                fails.append("a draw is recorded after a copy on the same command list")
            if run([str(exe), "off"], env=dict(env, RX_D3D12_NO_COPY_SPLIT="1")):
                fails.append("RX_D3D12_NO_COPY_SPLIT=1 does not keep a draw on its copy's list")
    for f in fails:
        print("FAIL: " + f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
