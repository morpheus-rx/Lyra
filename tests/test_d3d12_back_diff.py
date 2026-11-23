"""The Direct3D 12 back end's comparison of a home with its shadow (gpu/d3d12/shaders/back_diff.comp) writes to the pool and to
the shadow each block of 256 bytes, from the range's start, where the home differs from the shadow, whole, and nothing else.

A home of the bounce goes back to its pool as far as the views changed it (gpu/d3d12/d3d_draw.cpp back_diffs, docs/d3d12.md
section 5.1): in Zora's River the homes went back whole, 68 MB a frame over PCIe, where the views had changed 1.4 MB in 2.8 MB
of blocks. The shader's own main() is compiled as C++ here and run as the GPU runs it, a thread for each of a group's 256
invocations and a std::barrier for barrier(), on ranges of 1 word to several groups' tiles of 4096 words (tiles inside the
range, the last block or tile partly past the end, and a group past it all), with blocks that differ in one word (the first,
the last, one between) or in all of them. A tile inside the range has a path of its own that only reads, every read before
the compares (the GPU then has them all under way at once). Then back_diffs' dispatch: its count of words and group counts
reach each word once through the shader's index (more than 65535 groups in rows), and its views are the shader's bindings in
order (u0 the home, u1 its shadow, u2 the pool).

back_diff_comp_spv.h names the hash of the back_diff.comp it was made from (its first line), checked against the shader as it
is now with or without glslang; with glslangValidator the shader compiles, and with the version the header names, the rest of
the header is its output byte for byte. --write makes the header: glslang's output with that line on top.

The way a home goes back around it (its shadow kept as its pool has it, its generation) is tests/test_d3d12_bounce_homes.py's.

    python -I -B tests/test_d3d12_back_diff.py [--cxx clang++] [--glslang glslangValidator] [--write]
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
SHADERS = ROOT / "gpu" / "d3d12" / "shaders"
COMP = SHADERS / "back_diff.comp"
HEADER = SHADERS / "back_diff_comp_spv.h"
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
VAR = "BACK_DIFF_COMP_SPV"


def source_line():
    """the header's first line: the shader's hash (line ends as LF, as the checkout has them) and how the header is made"""
    digest = hashlib.sha256(COMP.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return ("// back_diff.comp sha256 %s (tests/test_d3d12_back_diff.py --write: glslangValidator -V --target-env vulkan1.2 "
            "--vn %s)\n" % (digest, VAR)).encode()


def compile_header(glslang, out):
    r = subprocess.run([glslang, "-V", "--target-env", "vulkan1.2", "--vn", VAR, "-o", str(out), str(COMP)],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("back_diff.comp does not compile:\n" + r.stdout + r.stderr)
    return out.read_bytes().replace(b"\r\n", b"\n")


# (GLSL's compute built-ins and the shader's buffers, for its main() compiled as C++: an invocation a thread)
HARNESS = r"""
#include <atomic>
#include <barrier>
#include <cstdint>
#include <cstdio>
#include <random>
#include <thread>
#include <vector>

using uint = uint32_t;
struct uvec3 {
    uint x, y, z;
};
thread_local uvec3 gl_LocalInvocationID, gl_WorkGroupID;
static std::barrier<>* group_barrier;
static void barrier() { group_barrier->arrive_and_wait(); }
static void atomicOr(uint& x, uint v) { std::atomic_ref<uint>(x).fetch_or(v); }
struct Buffer {
    uint* w;
};
static Buffer home, shadow, pool;
static struct {
    uint count;
} pc;
%(shared)s
static void shader_main() %(body)s

constexpr uint kGroup = %(group)s, kTile = %(tile)s;   // (a group's invocations, and the words it compares)

/// gx x gy groups of the shader, one after the other, each as kGroup threads that meet at its barriers
static void dispatch(uint gx, uint gy) {
    for (uint y = 0; y < gy; y++)
        for (uint x = 0; x < gx; x++) {
            std::barrier<> b(kGroup);
            group_barrier = &b;
            std::vector<std::thread> lanes;
            for (uint l = 0; l < kGroup; l++)
                lanes.emplace_back([=] {
                    gl_LocalInvocationID = {l, 0, 0};
                    gl_WorkGroupID = {x, y, 0};
                    shader_main();
                });
            for (std::thread& t : lanes) t.join();
        }
}

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %%s (%%lld, %%lld)\n", what, a, b);
}

int main() {
    std::mt19937_64 rng(5376);
    const uint counts[] = {1, 5, 63, 64, 65, 255, 256, 257, 700, 1024, 1041, 2048 + 64 * 3 + 9, 4095, 4096, 4097,
                           2 * 4096 + 64 * 5 + 3};
    const uint kGuard = 300;   // (words past the range in each buffer: never touched)
    for (int round = 0; round < 4; round++)
        for (uint count : counts) {
            const uint n = count + kGuard;
            std::vector<uint> h(n), s(n), p(n);
            for (uint i = 0; i < n; i++) h[i] = (uint)rng(), p[i] = (uint)rng();
            s = h;
            std::vector<int> differs((count + 63) / 64, 0);   // (each block of the range: how its shadow differs)
            for (size_t k = 0; k < differs.size(); k++) {
                const uint lo = (uint)k * 64, hi = std::min(count, lo + 64);
                switch (differs[k] = (int)(rng() %% 5)) {
                    case 1: s[lo] ^= 1u; break;                                      // (its first word)
                    case 2: s[hi - 1] ^= 0x80000000u; break;                         // (its last word)
                    case 3: s[lo + (uint)(rng() %% (hi - lo))] += 1u; break;         // (one between)
                    case 4: for (uint i = lo; i < hi; i++) s[i] = ~h[i]; break;     // (all of it)
                    default: break;                                                  // (none)
                }
            }
            for (uint i = count; i < n; i++) s[i] = (uint)rng();   // (past the range: the shadow differs, and stays so)
            const std::vector<uint> h0 = h, s0 = s, p0 = p;
            home.w = h.data(), shadow.w = s.data(), pool.w = p.data(), pc.count = count;
            const uint groups = (count + kTile - 1) / kTile;
            dispatch(groups + (round %% 2), 1);   // (odd rounds: a group past the range too)
            for (uint i = 0; i < n; i++) {
                const bool inside = i < count, changed = inside && differs[i / 64] != 0;
                check(h[i] == h0[i], "the home is only read", count, i);
                check(p[i] == (changed ? h0[i] : p0[i]), changed ? "a changed block's word reaches the pool"
                                                                : "a word of an unchanged block or past the range stays in the pool",
                      count, i);
                check(s[i] == (changed ? h0[i] : s0[i]), changed ? "a changed block's word reaches the shadow"
                                                                : "a word of an unchanged block or past the range stays in the shadow",
                      count, i);
            }
        }
    if (fails) return 1;
    std::printf("ok: back_diff.comp\n");
    return 0;
}
"""


def run_shader(cxx, text, fails):
    group = re.search(r"layout\(local_size_x = (\d+)\) in;", text)
    shared = re.search(r"^shared uint changed\[(\d+)\];", text, re.M)
    if not group or not shared:
        fails.append("back_diff.comp: a group of local_size_x invocations, and its blocks' flags in shared memory")
        return
    tile = re.search(r"const uint tile = \(gl_WorkGroupID\.x \+ gl_WorkGroupID\.y \* 65535u\) \* (\d+)u;", text)
    if int(group.group(1)) != 256 or int(shared.group(1)) != 64 or not tile or int(tile.group(1)) != 4096 or \
            "changed[(((k >> 2u) * 256u + lane) * 4u + (k & 3u)) >> 6]" not in text or "for (uint k = 0u; k < 16u; k++) {" not in text:
        fails.append("back_diff.comp: 256 invocations a group, 16 words each in 4 runs of 4, a tile of 4096 words in 64 blocks "
                     "of 64 words (256 bytes)")
        return
    whole = "if (tile + 4096u <= pc.count) {"
    reads = block(text, whole) if whole in text else ""
    if "home.w[tile + ((k >> 2u) * 256u + lane) * 4u + (k & 3u)]" not in reads or "shadow.w[tile + ((k >> 2u) * 256u + lane) * 4u + (k & 3u)]" not in reads or \
            any(x in reads for x in ("!=", "atomicOr", "pool.", "changed", "= w[")):
        fails.append("back_diff.comp: a tile inside the range has a path of its own that reads the home's and the shadow's "
                     "words, every one before the compares, and does nothing else")
    body = block(text, "void main() {")[len("void main() "):]
    src = HARNESS % {"shared": "static uint changed[%s];" % shared.group(1), "body": body, "group": group.group(1),
                     "tile": tile.group(1)}
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-back-diff-") as temporary:
        folder = Path(temporary)
        (folder / "test.cpp").write_text(src, encoding="utf-8")
        exe = folder / "d3d12_back_diff_test.exe"
        steps = [[cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", str(folder / "test.cpp"),
                  "-o", str(exe)] + (["-static"] if os.name == "nt" else ["-pthread"]),
                 [str(exe)]]
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break


def dispatch_checks(text, fails):
    src = DRAW.read_text(encoding="utf-8")
    diffs = block(src, "void back_diffs(ID3D12GraphicsCommandList* l, const std::vector<LiveRange>& out, "
                       "std::vector<uint8_t>& diffed) {")
    if "push[0] = (uint32_t)(n / 4);" not in diffs or not re.search(r"layout\(push_constant\) uniform P \{ uint count; \} pc;",
                                                                     text):
        fails.append("back_diffs: the shader's count (its push block's first word) is the range's words")
    # (its views in the order of the shader's bindings)
    views = [("home_buf.get()", "slot", "binding = 0) buffer Home"), ("shadow_buf.get()", "(slot + 1)", "binding = 1) buffer Shadow"),
             ("pool", "(slot + 2)", "binding = 2) buffer Pool")]
    for res, at, binding in views:
        if "view_uav(%s, nullptr, &u, {view_cpu.ptr + (SIZE_T)%s * view_step});" % (res, at) \
                not in diffs or binding not in text:
            fails.append("back_diffs: the view of %s at %s, the shader's %s" % (res, at, binding))
    if diffs.find("u.Buffer.FirstElement = r.at / 4;") > diffs.find("u.Buffer.FirstElement = r.pool_off / 4;"):
        fails.append("back_diffs: the home's and its shadow's views from the home's place, the pool's from the range's")
    if "l->SetComputeRootDescriptorTable(4, {view_gpu.ptr + slot * view_step});" not in diffs:
        fails.append("back_diffs: the compute root's UAV table (parameter 4) at the set's first view")
    # (its groups: the shader's index reaches each word once)
    g = re.search(r"const uint64_t groups = \(n / 4 \+ (\d+)\) / (\d+);", diffs)
    xy = re.search(r"gx = \(uint32_t\)std::min<uint64_t>\(groups, (\d+)\), gy = \(uint32_t\)\(\(groups \+ (\d+)\) / (\d+)\);",
                   diffs)
    index = re.search(r"const uint tile = \(gl_WorkGroupID\.x \+ gl_WorkGroupID\.y \* (\d+)u\) \* (\d+)u;", text)
    if not g or not xy or not index or "const uint i = tile + ((k >> 2u) * 256u + lane) * 4u + (k & 3u);" not in text:
        fails.append("back_diffs: its group counts, and the shader's index, as this check reads them")
        return
    per, row = int(index.group(2)), int(index.group(1))
    if int(g.group(1)) != per - 1 or int(g.group(2)) != per or int(xy.group(1)) != row or int(xy.group(2)) != row - 1 or \
            int(xy.group(3)) != row:
        fails.append("back_diffs: a tile of %s words a group, in rows of %s: the shader's" % (per, row))
    for words in (1, 4095, 4096, 4097, 65535 * 4096, 65535 * 4096 + 1, 3 * 65535 * 4096 + 77, 1 << 27):
        groups = (words + per - 1) // per
        gx, gy = min(groups, row), (groups + row - 1) // row
        if gx > 65535 or gy > 65535:
            fails.append("back_diffs: %d words take more groups than a dispatch's dimension" % words)
        # (group (x, y) is index x + y * row: with gx == row the indexes are 0 to gx * gy - 1, each once; one row is 0 to gx - 1)
        if (gy == 1 and gx != groups) or (gy > 1 and (gx != row or gx * gy < groups)):
            fails.append("back_diffs: %d words: groups %d x %d do not reach each of its %d groups once" % (words, gx, gy, groups))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cxx", default="c++")
    p.add_argument("--glslang", default="glslangValidator")
    p.add_argument("--write", action="store_true", help="make back_diff_comp_spv.h from back_diff.comp")
    a = p.parse_args()
    if a.write:
        glslang = shutil.which(a.glslang)
        if not glslang:
            raise SystemExit("--write needs %s" % a.glslang)
        with tempfile.TemporaryDirectory(prefix="d3d12-back-diff-") as tmp:
            HEADER.write_bytes(source_line() + compile_header(glslang, Path(tmp) / "out.h"))
        print("wrote %s" % HEADER)
        return
    fails = []
    first, _, body = HEADER.read_bytes().partition(b"\n")
    if first + b"\n" != source_line():
        fails.append("back_diff_comp_spv.h was not made from this back_diff.comp (its first line names another hash or "
                     "command): python -I -B tests/test_d3d12_back_diff.py --write")
    text = COMP.read_text(encoding="utf-8")
    run_shader(a.cxx, text, fails)
    dispatch_checks(text, fails)
    glslang = shutil.which(a.glslang)
    compiled = "its compile not checked (no %s)" % a.glslang
    if glslang:
        with tempfile.TemporaryDirectory(prefix="d3d12-back-diff-") as tmp:
            made = compile_header(glslang, Path(tmp) / "out.h")
        if made.splitlines()[0] != body.splitlines()[0]:
            compiled = "it compiles (glslang %s, the header's is %s: bytes not compared)" % (
                made.splitlines()[0].decode().strip(), body.splitlines()[0].decode().strip())
        elif made != body:
            fails.append("back_diff_comp_spv.h is not back_diff.comp compiled: python -I -B tests/test_d3d12_back_diff.py --write")
        else:
            compiled = "the header is it compiled"
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: back_diff.comp writes the blocks where the home differs from its shadow, whole, and nothing else; %s" % compiled)


if __name__ == "__main__":
    main()
