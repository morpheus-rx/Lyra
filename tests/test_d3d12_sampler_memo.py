"""The Direct3D 12 back end's memo of each stage's last sampler table (RX_D3D12_MEMOS bit 16, gpu/d3d12/d3d_draw.cpp
stage_samplers, SampAsked): a stage's draw asks for the sampler table of its registers' samplers, and the memo gives what
describing them and asking sampler_table gives.

stage_tables looked up and described each sampler a stage binds and hashed the table for each draw: 3 % of the replay
thread's time on the CPU standing in Castle Town's market, though half its draws bind the same textures as their stage's
last. stage_samplers, its memo, sampler_key and samplers_of are cut out of the source and run here on stand-ins: sampler
registrations that change (their generation moves), a heap that goes round (samplers.resets), the border mode switched,
stages sharing a slot of the memo:
  - 300,000 asks of a few stages' tables, each with the memo on and off in turn (either first): the same table each time,
    and the memo found most of them;
  - each check of the memo taken out in turn (the registrations' generation, the heap's round, the border mode, the
    registers' keys): the run fails. (Two stages in one slot share what they are made of or are told apart by their keys.)

    python -I -B tests/test_d3d12_sampler_memo.py [--cxx clang++]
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
MEMO_START = "int64_t st_samps_memo = 0, st_samps_asked = 0;"
STAGE_SAMPLERS = "uint32_t stage_samplers(const Stage& st, const std::vector<uint32_t>& keys, std::vector<D3D12_SAMPLER_DESC>& samps) {"
# (the memo's checks, taken out in turn: (what, the text, what it becomes); the run must fail)
BROKEN = [
    ("the registrations' generation unchecked", " && a->gen == gen", ""),
    ("the heap's round unchecked", " && a->round == samplers.resets", ""),
    ("the border mode unchecked", " && a->border == border", ""),
    ("the registers' keys unchecked", " && a->keys == keys)", ")"),
]

HARNESS = r"""
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <random>
#include <vector>

typedef unsigned int UINT;
enum D3D12_FILTER : int { D3D12_FILTER_MIN_MAG_MIP_LINEAR = 0x15, D3D12_FILTER_COMPARISON_MIN_MAG_MIP_LINEAR = 0x95 };
enum D3D12_COMPARISON_FUNC : int { D3D12_COMPARISON_FUNC_NEVER = 1, D3D12_COMPARISON_FUNC_LESS_EQUAL = 4 };
struct D3D12_SAMPLER_DESC {   // (the fields the cut writes, and two standing for the rest)
    D3D12_FILTER Filter;
    int AddressU;
    float MipLODBias;
    UINT MaxAnisotropy;
    D3D12_COMPARISON_FUNC ComparisonFunc;
    float BorderColor[4];
};

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

std::atomic<int> memos_now{0};   // (RX_D3D12_MEMOS)
struct Stage {
    int id = 0;
};
// (the samplers' registrations: by id, each one's parameters, and their generation, which each change moves)
struct nvn_samp_par {
    int address = 0, aniso = 0;
};
std::map<int, nvn_samp_par> regs;
uint64_t gen_now = 1;
uint64_t sampler_generation() { return gen_now; }
bool sampler_of(int id, nvn_samp_par* p) {
    const auto it = regs.find(id);
    if (it == regs.end()) return false;
    *p = it->second;
    return true;
}
void sampler_desc(const nvn_samp_par& p, bool compare, uint32_t, D3D12_SAMPLER_DESC* out) {
    *out = {compare ? D3D12_FILTER_COMPARISON_MIN_MAG_MIP_LINEAR : D3D12_FILTER_MIN_MAG_MIP_LINEAR, p.address, 0.0f,
            (UINT)p.aniso, compare ? D3D12_COMPARISON_FUNC_LESS_EQUAL : D3D12_COMPARISON_FUNC_NEVER, {0, 0, 0, 0}};
}
D3D12_SAMPLER_DESC default_sampler() {
    return {D3D12_FILTER_MIN_MAG_MIP_LINEAR, 1, 0.0f, 1, D3D12_COMPARISON_FUNC_NEVER, {0, 0, 0, 0}};
}
int border_now = 0;
int border_mode() { return border_now; }
// (the heap: a table of each distinct list of descriptions in the heap's round, the border mode applied as sampler_table
// applies it; a round ends as the heap fills)
struct Samplers {
    uint64_t resets = 0;
} samplers;
std::map<std::vector<uint8_t>, uint32_t> tables;
uint32_t next = 0;
uint32_t sampler_table(const D3D12_SAMPLER_DESC* d, uint32_t n) {
    std::vector<uint8_t> k(reinterpret_cast<const uint8_t*>(d), reinterpret_cast<const uint8_t*>(d + n));
    k.push_back((uint8_t)border_now);
    const auto it = tables.find(k);
    if (it != tables.end()) return it->second;
    if (next + n > 2048) tables.clear(), next = 0, samplers.resets++;
    const uint32_t first = next;
    next += n;
    tables[k] = first;
    return first;
}

// ---- gpu/d3d12/d3d_draw.cpp, cut
@@MEMO@@
@@STAGE_SAMPLERS@@

// ---- the check
int run() {
    std::mt19937 rng(1357);
    for (int id = 0; id < 40; id++) regs[id] = {id % 5, id % 3};
    std::vector<Stage> stages(12);
    for (size_t i = 0; i < stages.size(); i++) stages[i].id = (int)i;
    // (each stage's usual textures: a key a register, some shadows', some with no texture)
    std::vector<std::vector<uint32_t>> usual(stages.size());
    for (size_t i = 0; i < stages.size(); i++) {
        usual[i].resize(1 + i % 6);
        for (size_t r = 0; r < usual[i].size(); r++)
            usual[i][r] = sampler_key(r % 4 == 3 ? 0u : (uint32_t)(((i * 7 + r) % 40) << 20 | (r + 1)), (r + i) % 5 == 0);
    }
    std::vector<D3D12_SAMPLER_DESC> samps, own;
    long same = 0;
    const long found0 = (long)st_samps_memo;
    for (long i = 0; i < 300000; i++) {
        const size_t k = rng() % stages.size();
        std::vector<uint32_t> keys = usual[k];
        if (rng() % 4 == 0) keys[rng() % keys.size()] = sampler_key((uint32_t)(rng() % 44) << 20 | 5, rng() % 2);   // (another)
        if (rng() % 500 == 0) regs[(int)(rng() % 40)].address = (int)(rng() % 5), gen_now++;   // (a registration changed)
        if (rng() % 3000 == 0) border_now = (int)(rng() % 3);
        if (rng() % 2000 == 0) tables.clear(), next = 0, samplers.resets++;   // (the heap went round)
        const bool memo_first = rng() % 2;
        memos_now = memo_first ? 31 : 15;
        const uint32_t a = stage_samplers(stages[k], keys, samps);
        memos_now = memo_first ? 15 : 31;
        const uint32_t b = stage_samplers(stages[k], keys, samps);
        // (what the table must be: the keys described and asked of the heap)
        samplers_of(keys, own);
        const uint32_t truth = sampler_table(own.data(), (uint32_t)own.size());
        const uint32_t with = memo_first ? a : b, without = memo_first ? b : a;
        CHECK(with == truth && without == truth, "ask %ld (stage %zu): the memo gave table %u, asking anew %u, the heap holds it at %u", i,
              k, with, without, truth);
        same += with == truth;
    }
    const long found = (long)st_samps_memo - found0;
    CHECK(found > 100000, "the memo found %ld of 300,000 asks", found);
    printf("300,000 asks: the heap's table %ld times, the memo found %ld; heap rounds %llu\n", same, found,
           (unsigned long long)samplers.resets);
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
    memo = between(src, MEMO_START, "/// A stage's sampler table for its sampler registers' keys")
    func = block(src, STAGE_SAMPLERS)

    def code_of(f):
        return HARNESS.replace("@@MEMO@@", memo).replace("@@STAGE_SAMPLERS@@", f)

    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-sampler-memo-") as temporary:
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

        exe = build("sampler_memo", code_of(func))
        if not exe:
            print("FAIL: stage_samplers and its memo do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: the memo gave another sampler table than asking anew")
            return 1
        for k, (what, check, instead) in enumerate(BROKEN):
            if func.count(check) != 1:
                print("FAIL: stage_samplers has %d of %r (%s): one" % (func.count(check), check, what))
                return 1
            exe = build("broken_%d" % k, code_of(func.replace(check, instead)), quiet=True)
            if not exe:
                print("FAIL: the memo with %s does not build" % what)
                return 1
            if subprocess.run([str(exe)], capture_output=True, timeout=300).returncode == 0:
                print("FAIL: the memo with %s passes: the check does not catch it" % what)
                return 1
            print("ok: the memo with %s fails" % what)
    print("PASS: stage_samplers' memo gives the table asking anew gives, each of its checks needed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
