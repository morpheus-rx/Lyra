"""The Direct3D 12 back end's memo of the last draws' pipelines (RX_D3D12_MEMOS bit 8, gpu/d3d12/d3d_draw.cpp
graphics_pipeline, PipeAsked): a draw asks for the pipeline its program and state key, and the memo gives what the key's
lookup gives.

graphics_pipeline hashed the draw's whole state into a key (fixed_key's 440 bytes of blend, rasterizer and depth state, the
input elements, the targets' formats) and looked it up in a map for each draw: 3 % of the replay thread's time on the CPU
standing in Castle Town's market, though most draws follow one of the last few with the same program and state. The memo
keeps the last eight draws' pipelines by all the key is made of and compares a draw's whole before the key is hashed.
graphics_pipeline and the memo (PipeAsked, pipe_asked, pipe_keep) are cut out of the source and run here on stand-ins of
the state, against the key's lookup (graphics_pipeline_keyed, here a map by every byte the key is made of):
  - 200,000 asks of states made from a hot few by changing one thing at a time (the program's stages or its search's, a
    blend, rasterizer or depth field, an input element's field, their number, a target's format, the target count, the
    depth format, the sample count), the memo on and off in turn: the same pipeline as the lookup each time, and the memo
    found most of them;
  - each check of the memo taken out in turn (each field compared, and how much of the input elements): the run fails.

    python -I -B tests/test_d3d12_pipe_memo.py [--cxx clang++]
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
MEMO_START = "int64_t st_pipes_memo = 0, st_pipes_asked = 0;"
MEMO_END = "/// graphics_pipeline's: the pipeline by its state key, from the map or made"
WRAPPER = "Pipe* graphics_pipeline(const Program& p, const Fixed& fx, const InputLayout& il, const DXGI_FORMAT rtv[8], UINT nrt,"
# (the memo's checks, taken out in turn: (what, the text, what it becomes); the run must fail)
BROKEN = [
    ("the stages unchecked", "a.sv == sv && ", ""),
    ("the target count unchecked", "a.nrt == nrt && ", ""),
    ("the input elements' number unchecked", "a.n == il.n && ", ""),
    ("the depth format unchecked", "a.dsv == dsv && ", ""),
    ("the sample count unchecked", "a.samples == samples &&", ""),
    ("the targets' formats unchecked", "!std::memcmp(a.rtv, rtv, sizeof a.rtv) && ", ""),
    ("the input elements unchecked", "!std::memcmp(a.e, il.e, sizeof il.e[0] * il.n) &&", ""),
    ("the first input element alone checked", "!std::memcmp(a.e, il.e, sizeof il.e[0] * il.n)",
     "!std::memcmp(a.e, il.e, sizeof il.e[0])"),
    ("the fixed state unchecked", "\n            !std::memcmp(&a.fx, &fx, sizeof fx))", "\n            true)"),
]

HARNESS = r"""
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <random>
#include <string>
#include <vector>

typedef unsigned int UINT;
typedef int BOOL;
enum DXGI_FORMAT : int { DXGI_FORMAT_UNKNOWN = 0 };
enum D3D12_INPUT_CLASSIFICATION : int { PER_VERTEX = 0, PER_INSTANCE = 1 };
struct D3D12_INPUT_ELEMENT_DESC {   // (d3d12.h's, its fields in order: no padding)
    const char* SemanticName;
    UINT SemanticIndex;
    DXGI_FORMAT Format;
    UINT InputSlot;
    UINT AlignedByteOffset;
    D3D12_INPUT_CLASSIFICATION InputSlotClass;
    UINT InstanceDataStepRate;
};

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

std::atomic<int> memos_now{0};   // (RX_D3D12_MEMOS)

// ---- what graphics_pipeline reads (d3d_pipeline.h's Fixed and InputLayout, d3d_shader.h's Stage and Program: the parts read)
struct Fixed {   // (blend, rasterizer and depth state: words standing for their fields)
    BOOL blend_enable[8]{};
    UINT write_mask[8]{};
    UINT cull = 0, fill = 0;
    BOOL depth_enable = 0;
    UINT depth_func = 0, stencil_mask = 0;
    UINT sample_mask = 0xFFFFFFFFu;
    UINT topology_type = 3;
};
struct InputLayout {
    D3D12_INPUT_ELEMENT_DESC e[16]{};
    UINT n = 0;
};
struct Stage {
    int id = 0;
};
struct Program {
    uint64_t key = 0;
    std::vector<Stage> stages, search;
};
struct Pipe {
    long id = 0;
};

// (the key's lookup: a pipeline for each distinct state, by every byte the key is made of)
std::map<std::string, std::unique_ptr<Pipe>> by_state;
long made = 0, looked_up = 0;
Pipe* graphics_pipeline_keyed(const std::vector<Stage>& sv, uint64_t pkey, const Fixed& fx, const InputLayout& il,
                              const DXGI_FORMAT rtv[8], UINT nrt, DXGI_FORMAT dsv, int samples) {
    looked_up++;
    std::string k;
    const auto put = [&k](const void* p, size_t n) { k.append(static_cast<const char*>(p), n); };
    const std::vector<Stage>* at = &sv;
    put(&at, sizeof at), put(&pkey, sizeof pkey), put(&fx, sizeof fx), put(&il.n, sizeof il.n);
    for (UINT i = 0; i < il.n; i++) {
        const D3D12_INPUT_ELEMENT_DESC& e = il.e[i];
        const uint32_t w[6] = {e.SemanticIndex, (uint32_t)e.Format, e.InputSlot, e.AlignedByteOffset, (uint32_t)e.InputSlotClass,
                               e.InstanceDataStepRate};
        put(w, sizeof w);
    }
    put(rtv, sizeof(DXGI_FORMAT) * 8), put(&nrt, sizeof nrt), put(&dsv, sizeof dsv), put(&samples, sizeof samples);
    auto& p = by_state[k];
    if (!p) p = std::make_unique<Pipe>(), p->id = ++made;
    return p.get();
}

// ---- gpu/d3d12/d3d_draw.cpp, cut
@@MEMO@@
@@WRAPPER@@

// ---- the check
const char* const kName = "TEXCOORD";
struct Ask {
    int program = 0;
    bool search = false;
    Fixed fx;
    InputLayout il;
    DXGI_FORMAT rtv[8]{};
    UINT nrt = 1;
    DXGI_FORMAT dsv = DXGI_FORMAT_UNKNOWN;
    int samples = 1;
};

int run() {
    std::mt19937 rng(2468);
    std::vector<Program> programs(6);
    for (size_t i = 0; i < programs.size(); i++) {
        programs[i].key = 0x1000 + i;
        programs[i].stages = {Stage{(int)i * 2}, Stage{(int)i * 2 + 1}};
        if (i % 2) programs[i].search = {Stage{100 + (int)i}};
    }
    // (a hot few states)
    std::vector<Ask> hot(5);
    for (size_t h = 0; h < hot.size(); h++) {
        Ask& a = hot[h];
        a.program = (int)h % 6;
        a.fx.blend_enable[0] = (BOOL)(h % 2), a.fx.write_mask[0] = 15, a.fx.cull = (UINT)h % 3;
        a.il.n = 2 + (UINT)h % 3;
        for (UINT i = 0; i < a.il.n; i++) a.il.e[i] = {kName, i, (DXGI_FORMAT)(2 + i), i, 4 * i, PER_VERTEX, 0};
        a.rtv[0] = (DXGI_FORMAT)(28 + h % 2), a.dsv = (DXGI_FORMAT)(h % 2 ? 40 : 0);
    }
    long same = 0;
    const long found0 = (long)st_pipes_memo;
    for (long i = 0; i < 200000; i++) {
        Ask a = hot[rng() % hot.size()];
        switch (rng() % 64) {   // (mostly as it was; else one thing changed)
        case 0: a.program = (int)(rng() % 6); break;
        case 1: a.search = !a.search; break;
        case 2: a.fx.blend_enable[rng() % 8] ^= 1; break;
        case 3: a.fx.write_mask[rng() % 8] = rng() % 16; break;
        case 4: a.fx.cull = rng() % 3, a.fx.fill = rng() % 2; break;
        case 5: a.fx.depth_enable ^= 1, a.fx.depth_func = rng() % 8; break;
        case 6: a.fx.stencil_mask = rng() % 4, a.fx.sample_mask = rng() % 2 ? 0xFFFFFFFFu : 1u; break;
        case 7: a.fx.topology_type = 1 + rng() % 4; break;
        case 8: a.il.e[rng() % a.il.n].Format = (DXGI_FORMAT)(rng() % 6); break;
        case 9: a.il.e[a.il.n - 1].AlignedByteOffset += 4 * (rng() % 3); break;
        case 10: a.il.e[rng() % a.il.n].InputSlotClass = PER_INSTANCE, a.il.e[0].InstanceDataStepRate = rng() % 2; break;
        case 11: a.il.n = 1 + rng() % 5;   // (more elements or fewer: those past the old number as made)
            for (UINT k = 0; k < a.il.n; k++) a.il.e[k] = {kName, k, (DXGI_FORMAT)(2 + k), k, 4 * k, PER_VERTEX, 0};
            break;
        case 12: a.rtv[rng() % 8] = (DXGI_FORMAT)(rng() % 4 ? 0 : 10 + rng() % 4); break;
        case 13: a.nrt = 1 + rng() % 3; break;
        case 14: a.dsv = (DXGI_FORMAT)(rng() % 2 ? 0 : 40 + rng() % 3); break;
        case 15: a.samples = rng() % 2 ? 1 : 4; break;
        default: break;
        }
        const Program& p = programs[(size_t)a.program];
        const std::vector<Stage>& sv = a.search && !p.search.empty() ? p.search : p.stages;
        memos_now = 15;
        const Pipe* with = graphics_pipeline(p, a.fx, a.il, a.rtv, a.nrt, a.dsv, a.samples, a.search);
        memos_now = 7;   // (bit 8 off: the lookup alone)
        const Pipe* without = graphics_pipeline(p, a.fx, a.il, a.rtv, a.nrt, a.dsv, a.samples, a.search);
        const Pipe* truth = graphics_pipeline_keyed(sv, p.key, a.fx, a.il, a.rtv, a.nrt, a.dsv, a.samples);
        CHECK(with == truth && without == truth, "ask %ld (program %d%s): the memo gave pipeline %ld, the lookup %ld", i, a.program,
              a.search ? ", its search" : "", with ? with->id : -1L, truth ? truth->id : -1L);
        same += with == truth;
    }
    const long found = (long)st_pipes_memo - found0;
    CHECK(found > 100000, "the memo found %ld of 200,000 asks", found);
    printf("200,000 asks: the lookup's pipeline %ld times, the memo found %ld; %ld pipelines\n", same, found, made);
    return bad ? 1 : 0;
}
}   // namespace d3d

int main() { return d3d::run(); }
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=600)
    sys.stdout.write(r.stdout)
    sys.stdout.write(r.stderr)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = DRAW.read_text(encoding="utf-8")
    parts = {"memo": between(src, MEMO_START, MEMO_END), "wrapper": block(src, WRAPPER)}

    def code_of(memo):
        return HARNESS.replace("@@MEMO@@", memo).replace("@@WRAPPER@@", parts["wrapper"])

    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-pipe-memo-") as temporary:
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

        exe = build("pipe_memo", code_of(parts["memo"]))
        if not exe:
            print("FAIL: graphics_pipeline and its memo do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: the memo gave another pipeline than the key's lookup")
            return 1
        for k, (what, check, instead) in enumerate(BROKEN):
            if parts["memo"].count(check) != 1:
                print("FAIL: the memo has %d of %r (%s): one" % (parts["memo"].count(check), check, what))
                return 1
            exe = build("broken_%d" % k, code_of(parts["memo"].replace(check, instead)), quiet=True)
            if not exe:
                print("FAIL: the memo with %s does not build" % what)
                return 1
            if subprocess.run([str(exe)], capture_output=True, timeout=300).returncode == 0:
                print("FAIL: the memo with %s passes: the check does not catch it" % what)
                return 1
            print("ok: the memo with %s fails" % what)
    print("PASS: graphics_pipeline's memo gives the key's lookup's pipeline, each of its checks needed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
