"""A draw takes its targets by reference and their colour types as worked out at their resolution (RX_VK_BIND_CHANGED,
gpu/vk/vk_draw.cpp draw_targets, targets_memo_of).

draw() copied the thread's resolved targets twice (targets(), then bare_targets()) and worked their colour types out
again at every draw. With RX_VK_BIND_CHANGED (on) it takes them by reference (draw_targets) and the colour types from
a memo made again whenever targets() resolves anew (targets_gen). A stale memo or reference is a wrong pipeline, so:

  - draw_targets, draw_targets_copied and targets_memo_of are cut out of the source and run with stand-ins for the
    state, targets() and bare_targets() over random render-target changes and viewports: draw_targets gives what the
    copy gives, and the memo's types are what color_types_of gives for the targets, every time;
  - the source: targets() moves targets_gen when it resolves anew, before it keeps them, and draw() takes the reference
    with the switch on and the copy with it off.

python -I -B tests/test_targets_kept.py [--cxx g++]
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
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
// (what the cut functions read: a state with its render targets' serial and viewport, and the targets they resolve to)
struct NvnState { uint64_t rt_serial = 0; uint32_t rt = 0; float vw = 0; };
struct Targets { int n = 0; uint32_t depth = 0, width = 0, height = 0; uint32_t format[8]{}; };
static bool operator==(const Targets& a, const Targets& b) { return !std::memcmp(&a, &b, sizeof a); }
thread_local uint64_t targets_serial = ~0ull;
thread_local Targets cached_targets;
thread_local uint64_t targets_gen = 0;
static int resolves;
// (as vk_draw.cpp's: resolved again only when the serial moved, the gen moved then)
Targets targets(NvnState& s) {
    if (targets_serial == s.rt_serial) return cached_targets;
    resolves++;
    Targets at;
    at.n = (int)(s.rt % 4), at.depth = s.rt % 3 == 0 ? 0 : s.rt, at.width = s.rt % 5 == 0 ? 0 : 64 + s.rt;
    if (!at.n && !at.depth) at.width = 0;
    for (int i = 0; i < at.n; i++) at.format[i] = (s.rt >> (2 * i)) % 7;
    targets_serial = s.rt_serial;
    targets_gen++;
    cached_targets = at;
    return at;
}
Targets bare_targets(const NvnState& s, Targets at) {
    if (at.n || at.depth || at.width) return at;
    at.width = (uint32_t)s.vw, at.height = (uint32_t)s.vw / 2;
    return at;
}
void color_types_of(const Targets& at, uint8_t types[8]) {
    for (int i = 0; i < 8; i++) types[i] = i < at.n ? (uint8_t)(at.format[i] % 3) : 0;
}
@MEMO@
@CUT@
int main() {
    uint64_t seed = 0x9E3779B97F4A7C15ull;
    auto rnd = [&] { seed ^= seed << 13, seed ^= seed >> 7, seed ^= seed << 17; return seed; };
    NvnState s;
    for (int step = 0; step < 200000; step++) {
        if (rnd() % 7 == 0) s.rt_serial++, s.rt = (uint32_t)(rnd() % 1000);   // (NOP_SET_RT)
        if (rnd() % 11 == 0) s.vw = (float)(rnd() % 4000);                    // (a viewport)
        if (rnd() % 97 == 0) targets_serial = ~0ull;                          // (a new submission: resolved again)
        const Targets& by_ref = draw_targets(s);   // (it resolves the targets itself when the serial moved)
        const Targets got = by_ref;
        uint8_t types[8], memo[8];
        color_types_of(got, types);
        std::memcpy(memo, targets_memo_of(by_ref).types, sizeof memo);
        CHECK(!std::memcmp(types, memo, sizeof types));
        const uint64_t gen = targets_gen;
        const Targets want = bare_targets(s, targets(s));   // (as draw() copied them: resolved, then bare)
        CHECK(targets_gen == gen);   // (draw_targets left nothing to resolve)
        CHECK(got == want);
        CHECK(draw_targets_copied(s) == want);
    }
    CHECK(resolves > 1000);
    std::puts("ok");
    return 0;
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
    resolve = block(draw, "Targets targets(NvnState& s) {")
    need("targets_gen++;" in resolve and resolve.index("targets_serial = s.rt_serial;") < resolve.index("targets_gen++;") <
         resolve.index("cached_targets = at;"), "targets() does not move targets_gen when it resolves anew")
    fn = block(draw, "void draw(VkCommandBuffer cmd, NvnState& s, const DrawArgs& d) {")
    need("const Targets& at = changed_only ? draw_targets(s) : draw_targets_copied(s);" in fn and
         "const bool changed_only = bind_changed_on();" in fn, "draw() does not take its targets by reference with the switch on")
    need("if (changed_only) std::memcpy(types, targets_memo_of(at).types, sizeof types);" in fn and
         "else color_types_of(at, types);" in fn, "draw() does not take the colour types from the memo with the switch on")
    memo = block(draw, "struct TargetsMemo {") + ";\nthread_local TargetsMemo targets_memo;"
    cut = "\n".join(block(draw, m) for m in ("const Targets& draw_targets(NvnState& s) {", "const Targets& draw_targets_copied(NvnState& s) {",
                                             "const TargetsMemo& targets_memo_of(const Targets& at) {"))
    with tempfile.TemporaryDirectory(prefix="targets-kept-") as tmp:
        c = Path(tmp) / "fixture.cpp"
        exe = Path(tmp) / ("fixture.exe" if os.name == "nt" else "fixture")
        c.write_text(FIXTURE.replace("@MEMO@", memo).replace("@CUT@", cut), encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)], check=True, timeout=120)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        print(r.stdout, end="")
        if r.returncode or "ok" not in r.stdout:
            raise SystemExit("FAIL: draw_targets / targets_memo_of")
    print("PASS: a draw's targets by reference and their kept colour types are what the copies gave")


if __name__ == "__main__":
    main()
