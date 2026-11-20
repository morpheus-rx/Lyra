"""A draw's write masks from its program's word (RX_VK_BIND_CHANGED, gpu/vk/vk_draw.cpp write_mask_of).

target_write_mask walked the program's stages for its fragment stage at every target of every draw that worked out its
dynamic state, and at every target in draw_hazards. program_wm_sig already keeps all that function reads of a program
as one word (6 bits a target); write_mask_of makes the mask from that word and the channel mask. Checked:

  - target_write_mask, program_wm_sig and write_mask_of are cut out of the source and run over every target, whether its
    output is stored, the components named (none, some, all, bits past the four) and channel masks: write_mask_of of
    the word is target_write_mask, every time, and 0 past the eighth target and with no fragment stage;
  - dynamic_state and draw_hazards take the masks from the word with the switch on and walk the stages with it off.

python -I -B tests/test_write_mask_word.py [--cxx g++]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <array>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
// (what the functions read of a program and of the state, and nothing else of them)
enum { VK_SHADER_STAGE_VERTEX_BIT = 1, VK_SHADER_STAGE_FRAGMENT_BIT = 0x10 };
struct Info {
    std::array<bool, 8> stores_frag_color{};
    std::array<uint8_t, 8> frag_color_components{};
};
struct Stage {
    int vk_stage = VK_SHADER_STAGE_VERTEX_BIT;
    Info info{};
};
struct Program {
    std::vector<Stage> stages;
    mutable std::atomic<int64_t> wm_sig{-1};
};
struct NvnState {
    struct { uint32_t mask; } chmask{0xffffffffu};
};
@CUT@
int main() {
    const uint8_t components[] = {0, 1, 2, 5, 0xF, 0x10, 0x13, 0xFF};
    const uint32_t masks[] = {0, 0xFFFFFFFFu, 0x12345678u, 0xA5A5A5A5u, 0x0F0F0F0Fu};
    long checked = 0;
    for (int i = 0; i < 8; i++)
        for (int stores = 0; stores < 2; stores++)
            for (const uint8_t c : components)
                for (const uint32_t m : masks) {
                    Program p;
                    p.stages.resize(3);
                    p.stages[1].vk_stage = VK_SHADER_STAGE_FRAGMENT_BIT;
                    // (the other targets hold something else: a mask must come from its own target's bits)
                    for (int k = 0; k < 8; k++) {
                        p.stages[1].info.stores_frag_color[k] = k != i;
                        p.stages[1].info.frag_color_components[k] = (uint8_t)(k * 37);
                    }
                    p.stages[1].info.stores_frag_color[i] = stores != 0;
                    p.stages[1].info.frag_color_components[i] = c;
                    NvnState s;
                    s.chmask.mask = m;
                    const uint64_t made = program_wm_sig(p);
                    for (int t = 0; t < 8; t++, checked++)
                        CHECK(write_mask_of(made, m, t) == target_write_mask(p, s, t));
                    CHECK(write_mask_of(made, m, 8) == 0 && target_write_mask(p, s, 8) == 0);
                }
    Program none;   // (no fragment stage: nothing is written)
    none.stages.resize(2);
    NvnState state;
    for (int t = 0; t < 8; t++)
        CHECK(write_mask_of(program_wm_sig(none), state.chmask.mask, t) == 0 && target_write_mask(none, state, t) == 0);
    std::printf("ok: %ld write masks from the program's word are target_write_mask's\n", checked);
}
"""


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


def compiler(given):
    """The C++ compiler: --cxx, else CXX, else the configured llvm-mingw's clang++ (LONGSHOT_MINGW), else clang++, g++ or c++
    from the path"""
    for c in (given, os.environ.get("CXX")):
        if c:
            return shutil.which(c) or c
    mingw = os.path.join(os.environ.get("LONGSHOT_MINGW", ""), "bin", "clang++.exe")
    if os.environ.get("LONGSHOT_MINGW") and os.path.isfile(mingw):
        return mingw
    for name in ("clang++", "g++", "c++"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("no C++ compiler: give --cxx or set CXX")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", help="the C++ compiler (else CXX, then llvm-mingw's clang++, then clang++, g++ or c++)")
    a = p.parse_args()
    a.cxx = compiler(a.cxx)
    draw = (ROOT / "gpu" / "vk" / "vk_draw.cpp").read_text(encoding="utf-8")
    dyn = block(draw, "void dynamic_state(")
    need("const bool masks_of_word = bind_changed_on();" in dyn and
         "d.wm[i] = masks_of_word ? write_mask_of(wm_sig, s.chmask.mask, i) : target_write_mask(p, s, i);" in dyn,
         "dynamic_state does not take the masks from the program's word with the switch on")
    hazards = block(draw, "uint16_t draw_hazards(")
    need("if (bind_changed_on()) {" in hazards and "write_mask_of(sig, s.chmask.mask, i)" in hazards and
         "target_write_mask(p, s, i)" in hazards, "draw_hazards: the masks are not from the program's word, or =0 no longer walks the stages")
    cut = "\n".join(block(draw, m) for m in ("uint32_t target_write_mask(const Program& p, const NvnState& s, int i) {",
                                             "uint64_t program_wm_sig(const Program& p) {", "uint32_t write_mask_of("))
    with tempfile.TemporaryDirectory(prefix="write-mask-word-") as tmp:
        c = Path(tmp) / "fixture.cpp"
        exe = Path(tmp) / ("fixture.exe" if os.name == "nt" else "fixture")
        c.write_text(FIXTURE.replace("@CUT@", cut), encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)], check=True, timeout=120)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        print(r.stdout, end="")
        if r.returncode or "ok" not in r.stdout:
            raise SystemExit("FAIL: write_mask_of")
    print("PASS: a draw's write masks from its program's word are target_write_mask's")


if __name__ == "__main__":
    main()
