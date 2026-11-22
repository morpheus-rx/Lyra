"""The Direct3D 12 back end's live copies that go back to their pools unwritten record nothing, so the open command list is
not asked for them (gpu/d3d12/d3d_draw.cpp, live_prepare and live_back). Asking for it records a mesh batch waiting first
(cmd()'s hook, docs/d3d12.md section 7.2), which ends that batch: at the save spot (2026-11-21, RX_D3D12_MESH_BATCH=8) two
of every three batches ended so, a mesh draw whose stage reads global memory sending back the homes the mesh draw before
it had taken, none of them written.

LiveRange, LiveSet, Home, live_prepare and live_back are cut out of the source and run over stand-ins: a command list that
counts what is recorded on it, cmd() with its hook (a batch waiting is recorded first; the hook itself is read from
gpu/d3d12/d3d_device.cpp), the homes, and a program's stages and storage buffers. It checks:
  - a stage with global memory that holds none of the live copies, all of them homes no view wrote, a batch waiting: no
    list asked for, nothing recorded, the batch still waiting, the copies out of the live set, their homes no longer live
    and busy until the next list has run;
  - a storage buffer over part of an unwritten live copy: the same;
  - a written copy among them: the list asked for once (the batch recorded first), the written copy copied back to its
    pool, the unwritten one not;
  - no batch waiting and nothing written: no list asked for either; a copy a view holds stays live.
Then a broken variant must fail: live_prepare asking for the list whenever a copy goes back, written or not (as before).

    python -I -B tests/test_d3d12_live_clean_back.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <utility>
#include <vector>

#define CHECK(c, ...) do { if (!(c)) { std::printf("FAIL: " __VA_ARGS__); std::printf("\n"); std::exit(1); } } while (0)

typedef int D3D12_RESOURCE_STATES;
enum : int {
    D3D12_RESOURCE_STATE_UNORDERED_ACCESS = 0x8,
    D3D12_RESOURCE_STATE_COPY_DEST = 0x400,
    D3D12_RESOURCE_STATE_COPY_SOURCE = 0x800,
};
struct ID3D12Resource {
    int id;
};
// (what is recorded on the list: copies, and transitions through buffer_use)
struct ID3D12GraphicsCommandList {
    int copies = 0, transitions = 0;
    std::vector<std::pair<ID3D12Resource*, uint64_t>> copied_to;   // (each copy's destination and offset)
    void CopyBufferRegion(ID3D12Resource* dst, uint64_t dst_off, ID3D12Resource*, uint64_t, uint64_t) {
        copies++;
        copied_to.push_back({dst, dst_off});
    }
};

namespace d3d {
struct State {};

// ---- the program's world (stand-ins): its stages and their storage buffers' ranges
constexpr int kCbv = 0, kSrv = 1, kUav = 2;
namespace Shader {
struct StorageBufferDescriptor {
    uint32_t cbuf_index = 0, cbuf_offset = 0, count = 1;
    bool is_written = false;
};
struct Info {
    std::vector<StorageBufferDescriptor> storage_buffers_descriptors;
    bool uses_global_memory = false, stores_global_memory = false;
};
}  // namespace Shader
struct Stage {
    static constexpr uint16_t kNoReg = 0xFFFF;
    Shader::Info info;
    std::vector<uint16_t> ssbo_reg;
    uint32_t count[4]{};
    int nvn_stage = 0;
};
struct Program {
    std::vector<Stage> stages, mesh_cs;
    uint64_t key = 0;
};
// (each view's range: its descriptor's cbuf_offset, 0x1000 bytes from there)
bool inplace_range(const State&, const Stage&, const Shader::StorageBufferDescriptor& d, uint32_t k, uint64_t* lo, uint64_t* hi) {
    *lo = d.cbuf_offset + k * 0x1000ull, *hi = *lo + 0x1000;
    return true;
}

// ---- the command list, cmd() with gpu/d3d12/d3d_device.cpp's hook: a batch waiting is recorded first
ID3D12GraphicsCommandList list_object;
bool mesh_batch_pending = false;
int lists_asked = 0, batches_recorded = 0;
ID3D12GraphicsCommandList* cmd() {
    lists_asked++;
    if (mesh_batch_pending) mesh_batch_pending = false, batches_recorded++;
    return &list_object;
}
void buffer_use(ID3D12GraphicsCommandList* l, ID3D12Resource*, D3D12_RESOURCE_STATES) {
    CHECK(l, "buffer_use with no list");
    l->transitions++;
}
int copied = 0;
void list_copied() { copied++; }

// ---- the rest live_prepare and live_back use (stand-ins)
struct {
    uint64_t signaled = 7;
} dev;
uint32_t memory_generation() { return 5; }
int live_mode() { return 1; }
uint64_t home_trace_size() { return 0; }
void home_trace(const char*, ...) {}
bool traced(uint64_t, uint64_t) { return false; }
bool mirrors_wanted() { return false; }
void mirror_mark(uint64_t, uint64_t) {}
// (the marks: a live copy going back written, a storage buffer a stage may store through; tests/test_d3d12_mirrors.py)
void mark_back(uint64_t, uint64_t) {}
void mark_view(const Stage&, const Shader::StorageBufferDescriptor&, uint32_t, uint64_t, uint64_t, uint64_t) {}
bool diag_aside(const char*) { return false; }
void diag_aside_end() {}
int64_t live_back_bytes = 0;
ID3D12Resource bounce{1}, home_memory{2}, pool{3};
uint64_t take_view[2];

@LIVE_RANGE@;
@LIVE_SET@;
LiveSet live;
@HOME@;
struct {
    std::map<uint64_t, Home> m;
    Home* holding(uint64_t lo, uint64_t hi) {   // (HomeSet's: the home that holds all of [lo, hi))
        auto it = m.upper_bound(lo);
        if (it == m.begin()) return nullptr;
        --it;
        return hi <= it->second.hi ? &it->second : nullptr;
    }
} homes;
bool homes_on() { return false; }   // (no home goes live here: the copies are live from the start)
LiveRange* home_take(ID3D12GraphicsCommandList*, Home&) {
    CHECK(false, "home_take: no home goes live here");
    return nullptr;
}
int backs_all = 0;
void live_back_all(ID3D12GraphicsCommandList*) { backs_all++; }
ID3D12Resource* copy_buf(const LiveRange& r) { return r.buf ? static_cast<ID3D12Resource*>(r.buf) : &bounce; }
void back_census(ID3D12GraphicsCommandList* l, const LiveRange&) { CHECK(l, "back_census with no list"); }
void back_diffs(ID3D12GraphicsCommandList* l, const std::vector<LiveRange>&, std::vector<uint8_t>&) {
    CHECK(l, "back_diffs with no list");   // (none compared with a shadow: each written copy goes back whole)
}
void shadow_copy(ID3D12GraphicsCommandList* l, uint64_t, uint64_t) { CHECK(l, "shadow_copy with no list"); }

// ---- gpu/d3d12/d3d_draw.cpp, cut
@LIVE_BACK@
@LIVE_PREPARE@
}  // namespace d3d
using namespace d3d;

// (a home and its live copy over [lo, lo + 0x1000), written or not)
LiveRange home_copy(uint64_t lo, bool written) {
    homes.m[lo] = Home{lo, lo + 0x1000, &pool, lo, lo, 0, 0, 0, true};
    return LiveRange{lo, lo + 0x1000, &pool, lo, lo, &home_memory, written, false};
}
// (a dispatch's copy in the bounce ring over [lo, lo + 0x1000): written)
LiveRange ring_copy(uint64_t lo) { return LiveRange{lo, lo + 0x1000, &pool, lo, 0x100000 + lo, nullptr, true, false}; }

void reset(bool batch) {
    live.v.clear(), homes.m.clear();
    list_object = ID3D12GraphicsCommandList{};
    mesh_batch_pending = batch;
    lists_asked = batches_recorded = copied = 0;
}

Stage stage(bool global, std::vector<uint32_t> views) {
    Stage st;
    st.info.uses_global_memory = global;
    for (uint32_t at : views) {
        st.info.storage_buffers_descriptors.push_back({0, at, 1, false});
        st.ssbo_reg.push_back((uint16_t)st.ssbo_reg.size());
    }
    st.count[kUav] = (uint32_t)views.size();
    return st;
}

int main() {
    State s;
    // ---- a mesh member's stage with global memory, holding none of the homes the member before it took (none written)
    {
        reset(true);
        live.v = {home_copy(0x10000, false), home_copy(0x20000, false)};
        Program p;
        p.stages = {stage(true, {0x30000})};
        live_prepare(s, p, 0, 0, false);
        CHECK(lists_asked == 0 && batches_recorded == 0 && mesh_batch_pending,
              "a stage with global memory sent back homes no view wrote: the list asked for %%d times, the batch waiting "
              "recorded %%d times (copies going back unwritten record nothing)", lists_asked, batches_recorded);
        CHECK(list_object.copies == 0 && list_object.transitions == 0 && copied == 0, "unwritten copies went back with %%d "
              "copies and %%d transitions recorded", list_object.copies, list_object.transitions);
        CHECK(live.v.empty(), "the unwritten copies a global stage does not hold are still live (%%zu)", live.v.size());
        for (const auto& [lo, h] : homes.m)
            CHECK(!h.live && h.busy == dev.signaled + 1 && h.gen == 0, "the home at %%#llx after its copy went back unwritten: "
                  "live %%d, busy %%llu, generation %%u", (unsigned long long)lo, (int)h.live, (unsigned long long)h.busy, h.gen);
    }
    // ---- a storage buffer over part of an unwritten live copy
    {
        reset(true);
        live.v = {home_copy(0x10000, false)};
        Program p;
        p.stages = {stage(false, {0x10800})};
        live_prepare(s, p, 0, 0, false);
        CHECK(lists_asked == 0 && mesh_batch_pending && live.v.empty() && !homes.m[0x10000].live,
              "a view over part of an unwritten copy: the list asked for %%d times, the batch %%s, %%zu copies live",
              lists_asked, mesh_batch_pending ? "waiting" : "recorded", live.v.size());
    }
    // ---- a written copy among them: the list asked for once, the batch recorded first, only the written copy copied back
    {
        reset(true);
        live.v = {home_copy(0x10000, false), ring_copy(0x40000)};
        Program p;
        p.stages = {stage(true, {0x30000})};
        live_prepare(s, p, 0, 0, false);
        CHECK(lists_asked == 1 && batches_recorded == 1 && !mesh_batch_pending,
              "a written copy going back: the list asked for %%d times, the batch waiting recorded %%d times (once each)",
              lists_asked, batches_recorded);
        CHECK(list_object.copies == 1 && list_object.copied_to[0].first == &pool && list_object.copied_to[0].second == 0x40000,
              "a written copy going back with an unwritten one: %%d copies recorded (the written one to its pool alone)",
              list_object.copies);
        CHECK(live.v.empty() && !homes.m[0x10000].live, "after the copies went back: %%zu live", live.v.size());
    }
    // ---- no batch waiting, nothing written: no list asked for either; a copy a view holds stays live
    {
        reset(false);
        live.v = {home_copy(0x10000, false), home_copy(0x30000, false)};
        Program p;
        p.stages = {stage(true, {0x30000})};
        live_prepare(s, p, 0, 0, false);
        CHECK(lists_asked == 0 && list_object.copies == 0, "no batch waiting, nothing written: the list asked for %%d times",
              lists_asked);
        CHECK(live.v.size() == 1 && live.v[0].lo == 0x30000 && homes.m[0x30000].live && !homes.m[0x10000].live,
              "the copy a view holds stays live, the other goes back (%%zu live)", live.v.size());
    }
    std::printf("ok\n");
    return 0;
}
"""

# (live_prepare's end: what it does with the copies it took out, up to the end of its body)
TAIL = re.compile(r"(        live\.take_unheld\(held, &out\);\n    \}\n)(.*)(\n\}\s*)$", re.S)
# (the broken variant: the list asked for whenever a copy goes back, written or not, as before)
ALWAYS = "    if (!out.empty() && (l || (l = cmd()))) live_back(l, out);"


def hook_in_cmd(device):
    """cmd()'s hook, as the stand-in has it: a batch waiting recorded first"""
    try:
        body = block(device, "ID3D12GraphicsCommandList* cmd() {")
    except Exception:   # (no such function)
        return False
    return "if (mesh_batch_pending) mesh_batch_emit();" in body.split("\n", 2)[1]


def run(cxx, folder, name, code):
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    (folder / (name + ".cpp")).write_text(code, encoding="utf-8")
    exe = folder / (name + ".exe")
    steps = [[cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
              "-Wno-unused-variable", "-Wno-missing-field-initializers", str(folder / (name + ".cpp")), "-o", str(exe)]
             + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
             [str(exe)]]
    for i, command in enumerate(steps):
        r = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=180)
        out = (r.stdout + r.stderr).strip()
        if r.returncode:
            return ("it does not build:\n" if i == 0 else "") + out
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = parser.parse_args()
    fails = []
    src = DRAW.read_text(encoding="utf-8")
    if not hook_in_cmd(DEVICE.read_text(encoding="utf-8")):
        fails.append("gpu/d3d12/d3d_device.cpp: cmd() does not record a batch waiting first, as the stand-in here does")
    prepare = block(src, "void live_prepare(const State& s, const Program& p, uint64_t args, uint64_t args_n, bool all) {")
    pieces = {
        "LIVE_RANGE": block(src, "struct LiveRange {"),
        "LIVE_SET": block(src, "struct LiveSet {"),
        "HOME": block(src, "struct Home {"),
        "LIVE_BACK": block(src, "void live_back(ID3D12GraphicsCommandList* l, std::vector<LiveRange>& out) {"),
    }
    code = HARNESS.replace("%%", "%")
    for name, text in pieces.items():
        code = code.replace("@%s@" % name, text)
    m = TAIL.search(prepare)
    if not m:
        fails.append("live_prepare: no end after its global stages' take_unheld to check (update the test)")
        broken = None
    else:
        broken = prepare[:m.start(2)] + ALWAYS + prepare[m.end(2):]
    with tempfile.TemporaryDirectory(prefix="d3d12-live-clean-back-") as temporary:
        folder = Path(temporary)
        found = run(args.cxx, folder, "test", code.replace("@LIVE_PREPARE@", prepare))
        if found:
            fails.append(found)
        if broken is not None:
            found = run(args.cxx, folder, "broken", code.replace("@LIVE_PREPARE@", broken))
            if not found:
                fails.append("a broken variant passes: live_prepare asking for the list whenever a copy goes back")
            elif not found.startswith("FAIL:"):
                fails.append("the broken variant (the list asked for whenever a copy goes back) fails otherwise than by a "
                             "check:\n" + found[:2000])
    for f in fails:
        print("FAIL: " + f if not f.startswith("FAIL:") else f)
    if fails:
        return 1
    print("ok: live copies that go back unwritten record nothing and ask for no command list (a mesh batch waiting stays "
          "so); a written one asks for it once; the broken variant fails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
