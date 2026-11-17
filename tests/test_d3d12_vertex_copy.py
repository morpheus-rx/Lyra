"""The Direct3D 12 back end copies what a draw reads of each vertex stream into its upload ring, from the first vertex the draw
reads, not from the stream's start.

The game draws from large vertex buffers by their base vertex: copied from their start, the streams per vertex cost 7.5 times
what the draws read at the save (9.3 GB in 5 s against 1.2 GB), and the copy was a quarter of the replay thread's time. Now
gpu/d3d12/d3d_draw.cpp stream_copy gives the range: a stream per vertex from the first vertex the draw reads to its last, one
per instance from its start; and draw_one moves the draw's base back by that first vertex (BaseVertexLocation for indexed
draws, StartVertexLocation for the others), so each index still reads its element. The vertex stage's index stays as it was:
SV_VertexID, which no base moves, plus the runtime data's first vertex, which is still the draw's base.

stream_copy is cut out of its source and run on draws made up here: each index's element at the same place as in the stream,
inside the copy; the bound size, kMaxCopy, instanced streams and the edges. The wiring is read from the sources.

    python -I -B tests/test_d3d12_vertex_copy.py [--cxx clang++]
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

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <random>
#include <vector>

constexpr uint64_t kMaxCopy = 64ull << 20;
#include "stream_copy.inc"

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

int main() {
    // a stream per vertex: from the first vertex the draw reads to its last, and what its attributes read past the last's start
    StreamCopy c = stream_copy(32, 0, 16, 1000, 1099, 0, 1, 0);
    check(c.from == 32000 && c.bytes == 99 * 32 + 32, "per vertex, reach within the stride", (long long)c.from, (long long)c.bytes);
    c = stream_copy(12, 0, 28, 5, 9, 0, 1, 0);
    check(c.from == 60 && c.bytes == 4 * 12 + 28, "per vertex, reach past the stride", (long long)c.from, (long long)c.bytes);
    // one per instance: from its start, to the last instance's element (instances 0 count as one)
    c = stream_copy(16, 1, 16, 1000, 1099, 2, 3, 0);
    check(c.from == 0 && c.bytes == 4 * 16 + 16, "per instance", (long long)c.from, (long long)c.bytes);
    c = stream_copy(16, 2, 16, 0, 0, 0, 5, 0);
    check(c.from == 0 && c.bytes == 2 * 16 + 16, "per instance, divisor 2", (long long)c.from, (long long)c.bytes);
    c = stream_copy(16, 1, 16, 0, 0, 0, 0, 0);
    check(c.from == 0 && c.bytes == 16, "per instance, no instances", (long long)c.from, (long long)c.bytes);
    // the bound size: what is past it is not copied, and a first vertex past it copies nothing
    c = stream_copy(16, 0, 16, 10, 19, 0, 1, 200);
    check(c.from == 160 && c.bytes == 40, "bound size", (long long)c.from, (long long)c.bytes);
    c = stream_copy(16, 0, 16, 10, 19, 0, 1, 100);
    check(c.bytes == 0, "first vertex past the bound size", (long long)c.from, (long long)c.bytes);
    // stride 0: every vertex reads the same element
    c = stream_copy(0, 0, 12, 500, 900, 0, 1, 0);
    check(c.from == 0 && c.bytes == 12, "stride 0", (long long)c.from, (long long)c.bytes);
    // edges: a first vertex past the last one, a last one below 0, kMaxCopy
    c = stream_copy(8, 0, 8, 50, 40, 0, 1, 0);
    check(c.from == 320 && c.bytes == 8, "first past last", (long long)c.from, (long long)c.bytes);
    c = stream_copy(8, 0, 8, 3, -5, 0, 1, 0);
    check(c.from == 0 && c.bytes == 8, "last below 0", (long long)c.from, (long long)c.bytes);
    c = stream_copy(64, 0, 16, 0, 4000000, 0, 1, 0);
    check(c.bytes == kMaxCopy, "kMaxCopy", (long long)c.from, (long long)c.bytes);

    // draws made up here, as draw_one makes them: each index's element in the copy is the one in the stream
    std::mt19937_64 rng(12345);
    for (int n = 0; n < 20000; n++) {
        const uint32_t stride = (uint32_t)(rng() % 64) * 4 + 4, reach = (uint32_t)(rng() % 64) + 4;
        const int64_t base = (int64_t)(rng() % 100000) - 2000;
        std::vector<uint32_t> idx(1 + rng() % 40);
        const uint32_t spread = 1 + (uint32_t)(rng() % 5000), low = (uint32_t)(rng() % 50000);
        for (auto& i : idx) i = low + (uint32_t)(rng() % spread);
        uint32_t least = ~0u, largest = 0;
        for (uint32_t i : idx) least = std::min(least, i), largest = std::max(largest, i);
        const int64_t last_vertex = base + largest;
        const int64_t first_vertex = std::clamp<int64_t>(base + least, 0, std::max<int64_t>(last_vertex, 0));
        const StreamCopy s = stream_copy(stride, 0, reach, first_vertex, last_vertex, 0, 1, 0);
        const int64_t moved = base - first_vertex;   // (the draw's BaseVertexLocation)
        for (uint32_t i : idx) {
            const int64_t element = (int64_t)i + base;
            if (element < 0) continue;   // (before the stream: no copy reads it)
            const int64_t at = (int64_t)i + moved;   // (the element the draw reads in the copy)
            check(at >= 0, "an index reads before the copy", element, at);
            check((int64_t)s.from + at * stride == element * (int64_t)stride, "an index reads another element", element, at);
            check((uint64_t)at * stride + std::max(reach, stride) <= s.bytes, "an index reads past the copy", at, (long long)s.bytes);
        }
    }
    if (fails) return 1;
    std::printf("ok: stream_copy\n");
    return 0;
}
"""


def wiring(fails):
    src = DRAW.read_text(encoding="utf-8")
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    up = block(src, "bool upload_vertices(const State& s, uint32_t streams, const DrawArgs& a, int64_t first_vertex, int64_t last_vertex,")
    reads = block(src, "bool read_indices(const State& s, const DrawArgs& a, std::vector<uint32_t>& out, uint32_t* largest, uint32_t* least) {")
    if "read_indices(s, a, indices, &largest, &least)" not in draw:
        fails.append("draw_one: the least index from read_indices")
    if "*least = " not in reads:
        fails.append("read_indices: the least index (a restart index not counted)")
    if not re.search(r"first_vertex\s*=\s*std::clamp<int64_t>\(indexed \? base \+ \(int64_t\)least : \(int64_t\)a\.first, 0,", draw):
        fails.append("draw_one: the first vertex the draw reads, from its base and least index")
    if "upload_vertices(s, il.streams, a, first_vertex, last_vertex, vbv)" not in draw:
        fails.append("draw_one: the streams are copied from the first vertex")
    if not re.search(r"DrawIndexedInstanced\([^;]*\(INT\)\(base - first_vertex\)", draw):
        fails.append("draw_one: an indexed draw's base moves back by the first vertex")
    if not re.search(r"DrawInstanced\([^;]*\(UINT\)\(a\.first - first_vertex\)", draw):
        fails.append("draw_one: a draw's first vertex moves back by the first vertex copied")
    if "rt.first_vertex = (uint32_t)base;" not in draw:
        fails.append("draw_one: the runtime data's first vertex is still the draw's base (the vertex stage's index)")
    if "stream_copy(vs.stride, vs.divisor, reach, first_vertex, last_vertex" not in up or "ub_read(b.address + c.from, q, bytes)" not in up:
        fails.append("upload_vertices: each stream copied as stream_copy says, from c.from")
    return src


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = wiring(fails)
    piece = block(src, "struct StreamCopy {") + ";\n" + block(
        src, "StreamCopy stream_copy(uint32_t stride, uint32_t divisor, uint32_t reach, int64_t first_vertex, int64_t last_vertex,")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-vertex-copy-") as temporary:
        folder = Path(temporary)
        (folder / "stream_copy.inc").write_text(piece + "\n", encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_vertex_copy_test.exe"
        steps = [[args.cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder), str(folder / "test.cpp"),
                  "-o", str(exe)] + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)]]
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=120)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: vertex streams are copied from the first vertex a draw reads")


if __name__ == "__main__":
    main()
