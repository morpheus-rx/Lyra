"""The Direct3D 12 back end reads a draw's indices and vertex streams where they are, in the game's pools opened in place, when
those hold all of them as the copies would have them (gpu/d3d12/d3d_draw.cpp geometry_in_place; docs/d3d12.md section 4.1).

geometry_in_place and GeometryPools are cut out of the source and run on stand-ins for the pools, the live copies and the open
list's buffer states; upload_scanned and recut beside them, for the bytes the copy would have put in the upload ring. Then:
  - in place, the index buffer's bytes are the copy's, byte for byte (the game's 16- or 32-bit indices, no restart value the
    copy would change), each stream's view is its bound range in its pool with its stride, and the pools are each listed once;
  - copied instead: 8-bit indices, an index buffer at an address its index size does not divide, a restart value the copy
    changes, no indices, a stream with no bound size, anything outside the pools or past a pool's end, anything under a live
    copy, and every draw with RX_D3D12_COPY_GEOMETRY=1;
  - a stream with no buffer bound gets no view, as the copies leave it;
  - after the take, the pools are still read only when the open list has each in kGeometryRead (a view of the draw's own
    that took one as a UAV, or a state of an earlier list, is not).
And the wiring in draw_one is read from the source: a converted draw is never in place, the pools go to kGeometryRead in the
take before the tables, a draw whose own views took a pool another way copies its geometry after all, and the draw's count
and base are the game's.

    python -I -B tests/test_d3d12_geometry_in_place.py [--cxx clang++]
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
#include <unordered_map>
#include <vector>

typedef unsigned UINT;
typedef uint64_t D3D12_GPU_VIRTUAL_ADDRESS;
enum DXGI_FORMAT { DXGI_FORMAT_R32_UINT = 42, DXGI_FORMAT_R16_UINT = 57 };
typedef int D3D12_RESOURCE_STATES;
constexpr D3D12_RESOURCE_STATES D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER = 0x1,
                                D3D12_RESOURCE_STATE_INDEX_BUFFER = 0x2, D3D12_RESOURCE_STATE_UNORDERED_ACCESS = 0x8;
struct D3D12_INDEX_BUFFER_VIEW {
    D3D12_GPU_VIRTUAL_ADDRESS BufferLocation;
    UINT SizeInBytes;
    DXGI_FORMAT Format;
};
struct D3D12_VERTEX_BUFFER_VIEW {
    D3D12_GPU_VIRTUAL_ADDRESS BufferLocation;
    UINT SizeInBytes;
    UINT StrideInBytes;
};
// a pool opened in place: guest addresses [lo, hi), its buffer's GPU address
struct ID3D12Resource {
    uint64_t lo, hi, va;
    D3D12_GPU_VIRTUAL_ADDRESS GetGPUVirtualAddress() const { return va; }
};
typedef struct { uint64_t address; uint64_t size; } NVNbufferRange;
typedef struct { uint32_t stride, divisor; } nvn_vs_st;

namespace d3d {   // (as the source has them: logf is not math.h's)
struct State {
    nvn_vs_st vstream[16]{};
    NVNbufferRange vbuf[16]{};
    bool restart = false;
    uint32_t restart_index = 0;
};
#include "draw_args.inc"

constexpr uint64_t kGuest = 0x10000000;
static std::vector<uint8_t> guest(4u << 20);   // (the pools' memory: the stand-in GPU reads the index buffer here)
static std::vector<ID3D12Resource> pool_list;
static std::vector<std::pair<uint64_t, uint64_t>> lives;   // (the live copies' ranges)
static bool copy_geometry = false;
ID3D12Resource* inplace_buffer(uint64_t gpu, uint64_t* offset, uint64_t* avail) {
    for (ID3D12Resource& p : pool_list)
        if (gpu >= p.lo && gpu < p.hi) {
            *offset = gpu - p.lo, *avail = p.hi - gpu;
            return &p;
        }
    return nullptr;
}
bool live_over(uint64_t lo, uint64_t hi) {
    for (const auto& r : lives)
        if (r.first < hi && lo < r.second) return true;
    return false;
}
struct BufferUse {
    uint64_t list = ~0ull;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;
};
std::unordered_map<ID3D12Resource*, BufferUse> buffer_uses;
uint64_t flushes = 5;
bool env_on(const char*) { return copy_geometry; }
void logf(const char*, ...) {}
// (the VRAM mirrors, RX_D3D12_MIRRORS: off here, every read in its pool; tests/test_d3d12_mirrors.py has them)
bool mirrors_wanted() { return false; }
struct {
    int64_t geo = 0;
} mst;
int64_t sysmem_reads = 0;   // (RX_D3D12_GPU_TIMES' draws: the reads left in a pool in system memory)
int64_t st_geo_live = 0;    // (rings_line's: the draws' geometry over a live copy)
// (the mirrors' census: counted only)
enum ReadKind { kReadGeometry };
enum ReadWhere { kInMirror, kInPlaceNoMirror };
ReadWhere marked_where(uint64_t, uint64_t) { return kInPlaceNoMirror; }
void read_census(int, int, uint64_t) {}
ID3D12Resource* mirror_read(ID3D12Resource* pool, uint64_t, uint64_t, uint64_t, uint64_t, int64_t*) { return pool; }
static std::vector<uint8_t> ring(8u << 20);
static uint64_t ring_at = 0;
uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {
    ring_at = (ring_at + align - 1) / align * align;
    if (ring_at + n > ring.size()) ring_at = 0;
    *va = ring_at;
    uint8_t* p = ring.data() + ring_at;
    ring_at += n;
    return p;
}
constexpr D3D12_RESOURCE_STATES kGeometryRead = D3D12_RESOURCE_STATE_VERTEX_AND_CONSTANT_BUFFER | D3D12_RESOURCE_STATE_INDEX_BUFFER;

#include "geometry.inc"
}  // namespace d3d
using namespace d3d;

static int fails = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && fails++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

// the bytes the GPU reads at a view's address (a pool's: its guest memory)
static const uint8_t* at_va(uint64_t va) {
    for (const ID3D12Resource& p : pool_list)
        if (va >= p.va && va < p.va + (p.hi - p.lo)) return guest.data() + (p.lo - kGuest) + (va - p.va);
    return nullptr;
}

int main(int argc, char** argv) {
    // (RX_D3D12_COPY_GEOMETRY=1, in a run of its own: the source reads it once)
    copy_geometry = argc > 1 && !std::strcmp(argv[1], "copy");
    // three pools; a gap between the second and third
    pool_list = {{kGuest, kGuest + 0x100000, 0x7000000000ull}, {kGuest + 0x100000, kGuest + 0x180000, 0x7100000000ull},
                 {kGuest + 0x200000, kGuest + 0x400000, 0x7200000000ull}};
    std::mt19937_64 rng(4182026);
    for (size_t i = 0; i < guest.size(); i++) guest[i] = (uint8_t)rng();
    int in_place = 0, copied = 0;
    for (int n = 0; n < 40000; n++) {
        State s;
        DrawArgs a;
        a.indexed = rng() % 4 != 0;
        a.itype = (int)(rng() % 3);
        a.count = (int)(rng() % 9 == 0 ? 0 : 1 + rng() % 3000);
        const uint32_t unit = a.itype == 0 ? 1 : a.itype == 1 ? 2 : 4;
        a.ibuf = kGuest + (rng() % 0x3F0000) / unit * unit + (rng() % 13 == 0 ? 1 : 0);
        s.restart = rng() % 2;
        switch (rng() % 4) {
        case 0: s.restart_index = 0xFFFF; break;
        case 1: s.restart_index = 0xFFFFFFFFu; break;
        case 2: s.restart_index = (uint32_t)(rng() % 0x10000); break;
        default: s.restart_index = 0x10000 + (uint32_t)(rng() % 100); break;
        }
        uint32_t streams = (uint32_t)(rng() % 8);
        if (rng() % 3 == 0) streams |= 1u << (rng() % 16);
        for (int j = 0; j < 16; j++) {
            s.vbuf[j].address = rng() % 10 == 0 ? 0 : kGuest + rng() % 0x3F8000;
            s.vbuf[j].size = rng() % 12 == 0 ? 0 : 16 + rng() % 0x8000;
            s.vstream[j].stride = 4 * (uint32_t)(1 + rng() % 16);
        }
        lives.clear();
        if (rng() % 5 == 0) {
            const uint64_t lo = kGuest + rng() % 0x3F0000;
            lives.push_back({lo, lo + 1 + rng() % 0x4000});
        }
        const uint32_t restart = s.restart ? s.restart_index : ~0u;   // (draw_one's, for a draw not converted)
        D3D12_INDEX_BUFFER_VIEW ibv{};
        D3D12_VERTEX_BUFFER_VIEW vbv[16];
        for (auto& v : vbv) v = {1, 1, 1};
        GeometryPools pools;
        const bool got = geometry_in_place(s, a, streams, restart, &ibv, vbv, &pools);
        // what it must say: every range in a pool, whole, under no live copy; indices the copy keeps as they are
        const auto whole = [&](uint64_t lo, uint64_t bytes) {
            uint64_t off = 0, avail = 0;
            return inplace_buffer(lo, &off, &avail) && avail >= bytes && !live_over(lo, lo + bytes);
        };
        bool want = !copy_geometry;
        if (a.indexed) {
            const uint64_t bytes = (uint64_t)std::max(a.count, 0) * unit;
            want = want && unit != 1 && a.count > 0 && a.ibuf % unit == 0 && whole(a.ibuf, bytes) &&
                   (unit == 4 ? restart == ~0u : restart >= 0xFFFFu);
        }
        for (int j = 0; j < 16; j++)
            if (streams >> j & 1 && s.vbuf[j].address) want = want && s.vbuf[j].size && whole(s.vbuf[j].address, s.vbuf[j].size);
        check(got == want, "in place when, and only when, the pools hold all of it as the copy would", n, got);
        if (!got || !want) {
            copied++;
            continue;
        }
        in_place++;
        std::vector<ID3D12Resource*> touched;
        const auto touch = [&](uint64_t addr) {
            uint64_t off = 0, avail = 0;
            ID3D12Resource* r = inplace_buffer(addr, &off, &avail);
            if (std::find(touched.begin(), touched.end(), r) == touched.end()) touched.push_back(r);
            return r->va + off;
        };
        if (a.indexed) {
            const uint64_t bytes = (uint64_t)a.count * unit;
            check(ibv.BufferLocation == touch(a.ibuf), "the index buffer's view is at its place in its pool", n);
            check(ibv.SizeInBytes == bytes, "the index buffer's view is as long as the draw's indices", n, ibv.SizeInBytes);
            check(ibv.Format == (unit == 4 ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R16_UINT), "the index format", n);
            D3D12_INDEX_BUFFER_VIEW cv{};
            check(upload_scanned(guest.data() + (a.ibuf - kGuest), unit, (uint64_t)a.count, restart, &cv), "upload_scanned", n);
            const uint8_t* gpu = at_va(ibv.BufferLocation);
            check(gpu && !std::memcmp(gpu, ring.data() + cv.BufferLocation, bytes), "the indices in place are the copy's", n);
            check(cv.Format == ibv.Format && cv.SizeInBytes == ibv.SizeInBytes, "the copy's view is the same shape", n);
        }
        for (int j = 0; j < 16; j++) {
            if (!(streams >> j & 1)) {
                check(vbv[j].BufferLocation == 0 && vbv[j].SizeInBytes == 0, "a stream the layout reads not: no view", n, j);
                continue;
            }
            if (!s.vbuf[j].address) {
                check(vbv[j].BufferLocation == 0 && vbv[j].SizeInBytes == 0, "a stream with no buffer: no view", n, j);
                continue;
            }
            check(vbv[j].BufferLocation == touch(s.vbuf[j].address), "a stream's view is at its place in its pool", n, j);
            check(vbv[j].SizeInBytes == s.vbuf[j].size, "a stream's view is its bound size", n, j);
            check(vbv[j].StrideInBytes == s.vstream[j].stride, "a stream's view has its stride", n, j);
        }
        check(pools.n == (int)touched.size(), "each pool listed once", n, pools.n);
        for (int i = 0; i < pools.n; i++)
            check(std::find(touched.begin(), touched.end(), pools.r[i]) != touched.end(), "only the pools it reads", n, i);
        // after the take: still read only while the open list has each in kGeometryRead
        buffer_uses.clear();
        for (int i = 0; i < pools.n; i++) buffer_uses[pools.r[i]] = {flushes, kGeometryRead};
        check(pools.still_read(), "the pools the take put in kGeometryRead are still read", n);
        if (pools.n) {
            buffer_uses[pools.r[pools.n - 1]].state = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
            check(!pools.still_read(), "a pool the draw's own views took as a UAV is not", n);
            buffer_uses[pools.r[pools.n - 1]] = {flushes - 1, kGeometryRead};
            check(!pools.still_read(), "a state of an earlier list is not", n);
            buffer_uses.erase(pools.r[pools.n - 1]);
            check(!pools.still_read(), "a pool with no state is not", n);
        }
    }
    if (copy_geometry)
        check(in_place == 0, "RX_D3D12_COPY_GEOMETRY=1: every draw copied", in_place);
    else
        check(in_place > 3000 && copied > 3000, "both ways were tried", in_place, copied);
    if (fails) return 1;
    std::printf("ok%s: %d draws in place, %d copied, as the rule says\n", copy_geometry ? " (RX_D3D12_COPY_GEOMETRY=1)" : "",
                in_place, copied);
    return 0;
}
"""


def wiring(src, fails):
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    need = {
        "bool in_place = !converted && geometry_in_place(s, a, il.streams, restart, &ibv, vbv, &pools);":
            "draw_one: a draw whose indices the back end makes is never in place",
        "for (int i = 0; i < pools.n; i++) buffer_use(l, pools.r[i], kGeometryRead);\n                return program_tables(s, *p, tables);":
            "draw_one: the take puts the pools in kGeometryRead, then makes the tables",
        "if (taken && !pools.still_read()) {":
            "draw_one: a draw whose own views took a pool another way gives in place up",
        "if (const char* why = read_geometry()) {":
            "draw_one: and then copies its geometry after all",
        "const uint64_t index_count = scanned || in_place ? (uint64_t)a.count : (uint64_t)draw_indices.size();":
            "draw_one: the draw's count is the game's in place",
        "int64_t first_vertex = 0, last_vertex = 0;":
            "draw_one: in place, the draw's base and first vertex are the game's (nothing moved)",
    }
    for text, what in need.items():
        if text not in draw:
            fails.append(what)
    if "if (!in_place)\n        if (const char* why = read_geometry()) return left(st_other, why);" not in draw:
        fails.append("draw_one: a draw that copies reads its indices before the take, as before")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    src = DRAW.read_text(encoding="utf-8")
    wiring(src, fails)
    pieces = [
        block(src, "struct GeometryPools {") + ";",
        block(src, "bool geometry_in_place(const State& s, const DrawArgs& a, uint32_t streams, uint32_t restart, "
                   "D3D12_INDEX_BUFFER_VIEW* ibv,"),
        "template <class T>\n" + block(src, "void recut(const uint8_t* in, uint8_t* out, uint64_t n, uint32_t restart) {"),
        block(src, "bool upload_scanned(const uint8_t* p, uint32_t unit, uint64_t n, uint32_t restart, D3D12_INDEX_BUFFER_VIEW* ibv) {"),
    ]
    args_struct = block(DRAW_H.read_text(encoding="utf-8"), "struct DrawArgs {") + ";\n"
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-geometry-") as temporary:
        folder = Path(temporary)
        (folder / "geometry.inc").write_text("\n\n".join(pieces) + "\n", encoding="utf-8")
        (folder / "draw_args.inc").write_text(args_struct, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_geometry_test.exe"
        steps = [[args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder), str(folder / "test.cpp"),
                  "-o", str(exe)] + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)], [str(exe), "copy"]]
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
    print("ok: a draw's geometry is read in place exactly when the copy would hold the same bytes")


if __name__ == "__main__":
    main()
