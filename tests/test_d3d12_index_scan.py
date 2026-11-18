"""The Direct3D 12 back end reads a draw's 16- and 32-bit indices as the game's buffer has them, and finds their largest and
least in one pass (gpu/d3d12/d3d_draw.cpp scan_indices, index_bounds), then copies them into the upload ring as they are,
or with the restart value changed to D3D12's (upload_scanned, recut). Before, read_indices widened each index into a vector
of 32-bit ones and upload_indices narrowed them again: in Castle Town's market read_indices was a tenth of the replay's
time on the CPU (docs/d3d12.md section 4.1). Indices of 8 bits, and the draws whose indices the back end makes (quads, fans,
loops), still go read_indices' way.

The new functions and the old ones are cut out of the source and run side by side on index buffers made up here (16- and
32-bit, the restart on and off, at 0xFFFF, 0xFFFFFFFF and elsewhere, values at the type's top): the largest and least
index, and the bytes the upload ring gets, must be the same. The wiring in draw_one is read from the source.

    python -I -B tests/test_d3d12_index_scan.py [--cxx clang++]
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
DRAW_H = ROOT / "gpu" / "d3d12" / "d3d_draw.h"

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <random>
#include <vector>

typedef unsigned UINT;
typedef uint64_t D3D12_GPU_VIRTUAL_ADDRESS;
enum DXGI_FORMAT { DXGI_FORMAT_R32_UINT = 42, DXGI_FORMAT_R16_UINT = 57 };
struct D3D12_INDEX_BUFFER_VIEW {
    D3D12_GPU_VIRTUAL_ADDRESS BufferLocation;
    UINT SizeInBytes;
    DXGI_FORMAT Format;
};
namespace d3d {   // (as the source has them: logf is not math.h's)
constexpr uint64_t kMaxCopy = 64ull << 20;
struct State {
    bool restart = false;
    uint32_t restart_index = 0;
};
#include "draw_args.inc"

// guest memory at 0x10000, and the upload ring
constexpr uint64_t kGuest = 0x10000;
static std::vector<uint8_t> guest;
void ub_read(uint64_t gpu, void* out, size_t n) { std::memcpy(out, guest.data() + (gpu - kGuest), n); }
static std::vector<uint8_t> ring(8u << 20);
static uint64_t ring_at = 0;
uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {
    ring_at = (ring_at + align - 1) / align * align;
    if (ring_at + n > ring.size()) ring_at = 0;
    if (!n || n > ring.size()) return nullptr;
    *va = ring_at;
    uint8_t* p = ring.data() + ring_at;
    ring_at += n;
    return p;
}
bool env_on(const char*) { return false; }
void logf(const char*, ...) {}

#include "indices.inc"
}  // namespace d3d
using namespace d3d;

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

int main() {
    std::mt19937_64 rng(20261118);
    int compared = 0;
    for (int n = 0; n < 30000; n++) {
        const int itype = 1 + (int)(rng() % 2);   // (16- and 32-bit: the ones scan_indices takes)
        const uint32_t unit = itype == 1 ? 2 : 4;
        const uint64_t top = itype == 1 ? 0xFFFFull : 0xFFFFFFFFull;
        State s;
        s.restart = rng() % 2;
        switch (rng() % 5) {
        case 0: s.restart_index = 0xFFFF; break;
        case 1: s.restart_index = 0xFFFFFFFFu; break;
        case 2: s.restart_index = (uint32_t)(rng() % 64); break;
        case 3: s.restart_index = (uint32_t)(0x10000 + rng() % 1000); break;
        default: s.restart_index = (uint32_t)(rng() % (top + 1)); break;
        }
        DrawArgs a;
        a.indexed = true;
        a.itype = itype;
        a.count = 1 + (int)(rng() % (rng() % 8 == 0 ? 20000 : 300));
        a.ibuf = kGuest + unit * (rng() % 16);
        guest.assign((size_t)(a.ibuf - kGuest) + (size_t)a.count * unit, 0);
        const uint64_t low = rng() % (top + 1), spread = 1 + rng() % 70000;
        for (int i = 0; i < a.count; i++) {
            uint64_t v = std::min<uint64_t>(top, low + rng() % spread);
            const unsigned pick = (unsigned)(rng() % 16);
            if (pick == 0) v = s.restart_index & top;   // (the restart value, as the type holds it)
            if (pick == 1) v = top;                     // (the type's top: D3D12's cut)
            if (pick == 2 && n % 7 == 0) v = s.restart_index & top;
            std::memcpy(guest.data() + (a.ibuf - kGuest) + (size_t)i * unit, &v, unit);
        }
        if (n % 50 == 0)   // (every index the restart value, or the top: no other)
            for (int i = 0; i < a.count; i++) {
                const uint64_t v = n % 100 == 0 ? (s.restart_index & top) : top;
                std::memcpy(guest.data() + (a.ibuf - kGuest) + (size_t)i * unit, &v, unit);
            }
        // read_indices and upload_indices, as before
        std::vector<uint32_t> out;
        uint32_t big0 = 0, least0 = 0;
        check(read_indices(s, a, out, &big0, &least0), "read_indices refuses", n);
        const uint32_t restart = s.restart ? s.restart_index : ~0u;
        D3D12_INDEX_BUFFER_VIEW v0{};
        check(upload_indices(out, itype == 2, restart, &v0), "upload_indices refuses", n);
        const std::vector<uint8_t> bytes0(ring.begin() + (long)v0.BufferLocation, ring.begin() + (long)(v0.BufferLocation + v0.SizeInBytes));
        // scan_indices and upload_scanned
        const uint8_t* p = nullptr;
        uint32_t big1 = 7, least1 = 7;
        check(scan_indices(s, a, &p, &big1, &least1) && p, "scan_indices refuses", n);
        D3D12_INDEX_BUFFER_VIEW v1{};
        check(upload_scanned(p, unit, (uint64_t)a.count, restart, &v1), "upload_scanned refuses", n);
        const std::vector<uint8_t> bytes1(ring.begin() + (long)v1.BufferLocation, ring.begin() + (long)(v1.BufferLocation + v1.SizeInBytes));
        check(big0 == big1, "the largest index differs", big0, big1);
        check(least0 == least1, "the least index differs", least0, least1);
        check(v0.SizeInBytes == v1.SizeInBytes, "the index buffer's size differs", v0.SizeInBytes, v1.SizeInBytes);
        check(v0.Format == v1.Format, "the index format differs", v0.Format, v1.Format);
        check(bytes0 == bytes1, "the indices in the ring differ", n, a.count);
        compared++;
    }
    // what scan_indices leaves to read_indices: 8-bit indices, none, more than kMaxCopy
    State s;
    DrawArgs a;
    a.indexed = true, a.ibuf = kGuest, a.count = 16;
    guest.assign(64, 1);
    const uint8_t* p = nullptr;
    uint32_t big = 0, least = 0;
    a.itype = 0;
    check(!scan_indices(s, a, &p, &big, &least), "8-bit indices are scan_indices'");
    a.itype = 1, a.count = 0;
    check(!scan_indices(s, a, &p, &big, &least), "no indices are scan_indices'");
    a.count = 16, a.ibuf = 0;
    check(!scan_indices(s, a, &p, &big, &least), "no index buffer is scan_indices'");
    a.ibuf = kGuest, a.itype = 2, a.count = (int)(kMaxCopy / 4 + 1);
    check(!scan_indices(s, a, &p, &big, &least), "more than kMaxCopy is scan_indices'");
    if (fails) return 1;
    std::printf("ok: %d index buffers, the same indices and bounds both ways\n", compared);
    return 0;
}
"""


def wiring(src, fails):
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    if "if (a.indexed && !converted) scan_indices(s, a, &scanned, &largest, &least);" not in draw:
        fails.append("draw_one: the indices of a draw whose indices are the game's go through scan_indices")
    if "if (a.indexed && !scanned && !read_indices(s, a, indices, &largest, &least))" not in draw:
        fails.append("draw_one: read_indices for the others")
    if "scanned ? upload_scanned(scanned, wide ? 4 : 2, (uint64_t)a.count, restart, &ibv)" not in draw:
        fails.append("draw_one: scan_indices' indices go to the ring through upload_scanned")
    if "const uint64_t index_count = scanned || in_place ? (uint64_t)a.count : (uint64_t)draw_indices.size();" not in draw or \
            "DrawIndexedInstanced((UINT)index_count," not in draw:
        fails.append("draw_one: the draw's count is the game's for scanned indices")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = DRAW.read_text(encoding="utf-8")
    wiring(src, fails)
    pieces = [
        block(src, "bool read_indices(const State& s, const DrawArgs& a, std::vector<uint32_t>& out, uint32_t* largest, uint32_t* least) {"),
        block(src, "bool upload_indices(const std::vector<uint32_t>& in, bool wide, uint32_t restart, D3D12_INDEX_BUFFER_VIEW* ibv) {"),
        "template <class T>\n" + block(src, "void index_bounds(const uint8_t* b, size_t n, uint32_t restart, uint32_t* largest, uint32_t* least) {"),
        block(src, "bool scan_indices(const State& s, const DrawArgs& a, const uint8_t** p, uint32_t* largest, uint32_t* least) {"),
        "template <class T>\n" + block(src, "void recut(const uint8_t* in, uint8_t* out, uint64_t n, uint32_t restart) {"),
        block(src, "bool upload_scanned(const uint8_t* p, uint32_t unit, uint64_t n, uint32_t restart, D3D12_INDEX_BUFFER_VIEW* ibv) {"),
    ]
    args_struct = block(DRAW_H.read_text(encoding="utf-8"), "struct DrawArgs {") + ";\n"
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-index-scan-") as temporary:
        folder = Path(temporary)
        (folder / "indices.inc").write_text("\n\n".join(pieces) + "\n", encoding="utf-8")
        (folder / "draw_args.inc").write_text(args_struct, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_index_scan_test.exe"
        steps = [[args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder), str(folder / "test.cpp"),
                  "-o", str(exe)] + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)]]
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=180)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: a draw's indices are scanned in place, the same as read_indices and upload_indices make them")


if __name__ == "__main__":
    main()
