"""The Direct3D 12 back end's draw makes no heap allocation once its buffers have grown: in Castle Town's market operator new
took 3 % of the replay threads' time on the CPU (docs/d3d12.md section 10.1). What a draw allocated each time, in
gpu/d3d12/d3d_draw.cpp:
  - live_prepare, while a live copy is open: the ranges a stage with global memory holds (held) and the copies sent back
    (out), each a vector made for the draw;
  - sampler_table, for a table its heap does not hold yet (each table again once the heaps went round, 8 to 11 times a
    second in the market): a node of an unordered_map, which the heap's turn freed;
  - read_indices and upload_indices (8-bit indices, and the indices the back end makes for quads, fans and loops): the raw
    bytes, the narrowed or recut copy, and draw_one's vectors of indices.

Those functions are cut out of the source and run here under a counting operator new: once to grow what they keep, then
again and again, where they must allocate nothing (and still give the same answers: the copies sent back, the tables, the
indices). draw_one's vectors of indices are read from the source.

    python -I -B tests/test_d3d12_draw_alloc.py [--cxx clang++]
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
DRAW_H = ROOT / "gpu" / "d3d12" / "d3d_draw.h"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <new>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

// (every allocation counted while `counting` is on)
static long news = 0;
static bool counting = false;
void* operator new(size_t n) {
    if (counting) news++;
    if (void* p = std::malloc(n ? n : 1)) return p;
    throw std::bad_alloc();
}
void operator delete(void* p) noexcept { std::free(p); }
void operator delete(void* p, size_t) noexcept { std::free(p); }

// (the D3D12 parts the cuts reach, as d3d12.h lays them out)
typedef unsigned UINT;
typedef size_t SIZE_T;
typedef uint64_t D3D12_GPU_VIRTUAL_ADDRESS;
enum DXGI_FORMAT { DXGI_FORMAT_R32_UINT = 42, DXGI_FORMAT_R16_UINT = 57 };
struct D3D12_INDEX_BUFFER_VIEW {
    D3D12_GPU_VIRTUAL_ADDRESS BufferLocation;
    UINT SizeInBytes;
    DXGI_FORMAT Format;
};
enum D3D12_FILTER { D3D12_FILTER_MIN_MAG_MIP_LINEAR = 0x15 };
enum D3D12_TEXTURE_ADDRESS_MODE { D3D12_TEXTURE_ADDRESS_MODE_WRAP = 1, D3D12_TEXTURE_ADDRESS_MODE_BORDER = 4 };
enum D3D12_COMPARISON_FUNC { D3D12_COMPARISON_FUNC_NEVER = 1 };
struct D3D12_SAMPLER_DESC {
    D3D12_FILTER Filter;
    D3D12_TEXTURE_ADDRESS_MODE AddressU, AddressV, AddressW;
    float MipLODBias;
    unsigned MaxAnisotropy;
    D3D12_COMPARISON_FUNC ComparisonFunc;
    float BorderColor[4];
    float MinLOD, MaxLOD;
};
struct D3D12_CPU_DESCRIPTOR_HANDLE { size_t ptr; };
struct ID3D12GraphicsCommandList {};

namespace d3d {   // (as the source has them: logf is not math.h's)
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
void logf(const char*, ...) {}
bool env_on(const char*) { return false; }
constexpr uint64_t kMaxCopy = 64ull << 20;
struct State {
    bool restart = false;
    uint32_t restart_index = 0;
};
@DRAW_ARGS@;

// ---- guest memory at kGuest, and the upload ring
constexpr uint64_t kGuest = 0x10000;
std::vector<uint8_t> guest(1u << 16);
void ub_read(uint64_t gpu, void* out, size_t n) { std::memcpy(out, guest.data() + (gpu - kGuest), n); }
std::vector<uint8_t> ring(8u << 20);
uint64_t ring_at = 0;
uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {
    ring_at = (ring_at + align - 1) / align * align;
    if (ring_at + n > ring.size()) ring_at = 0;
    if (!n || n > ring.size()) return nullptr;
    *va = ring_at;
    uint8_t* p = ring.data() + ring_at;
    ring_at += n;
    return p;
}

// ---- gpu/d3d12/d3d_draw.cpp, cut: the indices
@INDICES@

// ---- the samplers' heaps (stand-ins: the GPU is always done with a heap the tables go round to)
enum Work { kWorkRingWait };
int64_t work_clock() { return 0; }
void work_add(Work, int64_t, int64_t = 0) {}
std::atomic<int64_t> st_sampler_resets{0};
@SAMPLERS_CONST@
@HEAPS_CONST@
struct Fence {
    uint64_t GetCompletedValue() const { return ~0ull; }
};
Fence fence_object;
struct Device {
    std::vector<D3D12_SAMPLER_DESC> made = std::vector<D3D12_SAMPLER_DESC>((size_t)kSamplerHeaps * kSamplers);
    void CreateSampler(const D3D12_SAMPLER_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE at) { made[at.ptr] = *d; }
};
Device device_object;
struct {
    Device* dev = &device_object;
    Fence* fence = &fence_object;
} dev;
// (gpu/d3d12/d3d_recorder.h's, with the recorder off: the view made at once)
void view_sampler(const D3D12_SAMPLER_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) { dev.dev->CreateSampler(d, h); }
D3D12_CPU_DESCRIPTOR_HANDLE samp_cpu{0};
unsigned samp_step = 1;
void sampler_heap_use(uint32_t k) { samp_cpu.ptr = (size_t)k * kSamplers; }
uint64_t flushes = 0;
uint64_t cmd_flush() { return ++flushes; }
void gpu_wait(uint64_t, bool = false) {}

// ---- gpu/d3d12/d3d_draw.cpp, cut: the sampler tables
@HASH_BYTES@
@BORDER_SEEN@ borders;
@SAMPLES_BORDER@
@BORDER_MODE@
@BORDER_FIX@
@TABLES@ samplers;
@SAMPLER_TABLE@

// ---- live_prepare's world (stand-ins): a program's stages and their storage buffers' ranges, no homes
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
ID3D12GraphicsCommandList list_object;
ID3D12GraphicsCommandList* cmd() { return &list_object; }
int live_mode() { return 1; }
uint64_t home_trace_size() { return 0; }
void home_trace(const char*, ...) {}
struct Home {
    bool live = false;
};
struct {
    std::map<uint64_t, Home> m;
    Home* holding(uint64_t, uint64_t) { return nullptr; }
} homes;
bool homes_on() { return false; }
bool mirrors_wanted() { return false; }   // (the VRAM mirrors, RX_D3D12_MIRRORS: off here; tests/test_d3d12_mirrors.py has them)
void mirror_mark(uint64_t, uint64_t) {}
// (a storage buffer a stage may store through, marked: tests/test_d3d12_mirrors.py)
void mark_view(const Stage&, const Shader::StorageBufferDescriptor&, uint32_t, uint64_t, uint64_t, uint64_t) {}
uint64_t take_view[2];
void home_take(ID3D12GraphicsCommandList*, Home&) {}
int backs_all = 0;
void live_back_all(ID3D12GraphicsCommandList*) { backs_all++; }
// (each view's range: the cbuf_offset of its descriptor, 0x1000 bytes from there)
bool inplace_range(const State&, const Stage&, const Shader::StorageBufferDescriptor& d, uint32_t k, uint64_t* lo, uint64_t* hi) {
    *lo = d.cbuf_offset + k * 0x1000ull, *hi = *lo + 0x1000;
    return true;
}
@LIVE_RANGE@;
@LIVE_SET@;
LiveSet live;
std::vector<std::pair<uint64_t, uint64_t>> sent;   // (live_back's ranges, in order)
void live_back(ID3D12GraphicsCommandList*, std::vector<LiveRange>& out) {
    for (const LiveRange& r : out) sent.push_back({r.lo, r.hi});
}
@LIVE_PREPARE@
}  // namespace d3d
using namespace d3d;

int main() {
    // ---- live_prepare, a live copy open: a vertex stage with global memory and two storage buffers, a fragment stage with one
    {
        State s;
        Program p;
        Stage vs, fs;
        vs.info.uses_global_memory = true;
        vs.info.storage_buffers_descriptors = {{0, 0x10000, 1, false}, {0, 0x20000, 1, false}};
        vs.ssbo_reg = {0, 1};
        vs.count[kUav] = 2;
        fs.nvn_stage = 4;
        fs.info.storage_buffers_descriptors = {{0, 0x30000, 1, false}};
        fs.ssbo_reg = {0};
        fs.count[kUav] = 1;
        p.stages = {vs, fs};
        sent.reserve(1 << 16);
        live.v.reserve(16);
        const LiveRange held{0x10000, 0x11000, nullptr, 0, 0}, part{0x30800, 0x31800, nullptr, 0, 0x1000},
            unheld{0x50000, 0x51000, nullptr, 0, 0x2000};
        // (a round: the copy a view holds stays; one over part of a view, and one no view of the global stage holds, go back)
        const auto round = [&] {
            live.v.clear();
            live.v.push_back(held), live.v.push_back(part), live.v.push_back(unheld);
            sent.clear();
            live_prepare(s, p, 0, 0, false);
            CHECK(live.v.size() == 1 && live.v[0].lo == held.lo, "live_prepare: the copy a view holds stays live (%%zu left)",
                  live.v.size());
            CHECK(sent.size() == 2 && sent[0].first == part.lo && sent[1].first == unheld.lo,
                  "live_prepare: the copy over part of a view and the one no view holds go back (%%zu sent)", sent.size());
        };
        for (int i = 0; i < 4; i++) round();   // (what it keeps, grown)
        news = 0, counting = true;
        for (int i = 0; i < 1000; i++) round();
        counting = false;
        CHECK(news == 0, "live_prepare: %%ld allocations in 1000 draws with a live copy open (none once its buffers have grown)",
              news);
    }
    // ---- sampler_table: 3 tables of 4 samplers more than a heap holds, in turn, so that the heaps go round
    {
        const uint32_t tables = kSamplers / 4 + 3;
        std::vector<std::array<D3D12_SAMPLER_DESC, 4>> t(tables);
        for (uint32_t i = 0; i < tables; i++)
            for (int k = 0; k < 4; k++) {
                D3D12_SAMPLER_DESC& d = t[i][k];
                std::memset(&d, 0, sizeof d);
                d.Filter = D3D12_FILTER_MIN_MAG_MIP_LINEAR;
                d.AddressU = d.AddressV = d.AddressW = D3D12_TEXTURE_ADDRESS_MODE_WRAP;
                d.MaxAnisotropy = 1, d.ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER;
                d.MipLODBias = (float)i, d.MinLOD = (float)k, d.MaxLOD = 1000.0f;
            }
        const auto lap = [&] {
            for (uint32_t i = 0; i < tables; i++) {
                const uint32_t first = sampler_table(t[i].data(), 4);
                const uint32_t again = sampler_table(t[i].data(), 4);   // (the heap holds it now: the same table)
                CHECK(first == again, "sampler_table: a table made just now is not given again (%%u, %%u)", first, again);
                CHECK(first + 4 <= kSamplers, "sampler_table: a table past its heap (%%u)", first);
                for (int k = 0; k < 4; k++) {
                    const D3D12_SAMPLER_DESC& m = device_object.made[samp_cpu.ptr + first + k];
                    CHECK(m.MipLODBias == (float)i && m.MinLOD == (float)k, "sampler_table: table %%u's sampler %%d holds another's",
                          i, k);
                }
            }
        };
        for (int i = 0; i < 3; i++) lap();   // (what it keeps, grown)
        const uint64_t resets = samplers.resets;
        news = 0, counting = true;
        for (int i = 0; i < 20; i++) lap();
        counting = false;
        CHECK(samplers.resets >= resets + 20, "sampler_table: the heaps did not go round (%%llu times)",
              (unsigned long long)(samplers.resets - resets));
        CHECK(news == 0, "sampler_table: %%ld allocations for %%u tables made again, the heaps gone round %%llu times (none)", news,
              20 * tables, (unsigned long long)(samplers.resets - resets));
    }
    // ---- read_indices and upload_indices: 8-bit indices into a vector kept, narrowed to 16 bits with a restart value
    {
        State s;
        s.restart = true, s.restart_index = 0xFE;
        DrawArgs a;
        a.indexed = true, a.itype = 0, a.ibuf = kGuest + 3;
        std::vector<uint32_t> indices;
        const auto draw = [&](int count) {
            a.count = count;
            for (int i = 0; i < count; i++) guest[3 + (size_t)i] = (uint8_t)(i * 7 % 255);
            uint32_t largest = 0, least = 0;
            CHECK(read_indices(s, a, indices, &largest, &least), "read_indices refuses %%d indices", count);
            CHECK(indices.size() == (size_t)count, "read_indices: %%zu indices of %%d", indices.size(), count);
            D3D12_INDEX_BUFFER_VIEW v{};
            CHECK(upload_indices(indices, false, s.restart_index, &v), "upload_indices refuses %%d indices", count);
            CHECK(v.SizeInBytes == (UINT)count * 2 && v.Format == DXGI_FORMAT_R16_UINT, "upload_indices: %%u bytes for %%d",
                  v.SizeInBytes, count);
            for (int i = 0; i < count; i++) {
                uint16_t x;
                std::memcpy(&x, ring.data() + v.BufferLocation + 2 * i, 2);
                const uint32_t want = guest[3 + (size_t)i] == 0xFE ? 0xFFFFu : guest[3 + (size_t)i];
                if (x != want) {
                    CHECK(false, "upload_indices: index %%d is %%u, not %%u", i, x, want);
                    break;
                }
            }
            CHECK(upload_indices(indices, true, s.restart_index, &v) && v.SizeInBytes == (UINT)count * 4,
                  "upload_indices refuses %%d indices widened", count);
        };
        draw(30000);   // (what they keep, grown)
        news = 0, counting = true;
        for (int i = 0; i < 1000; i++) draw(1 + i * 29);
        counting = false;
        CHECK(news == 0, "read_indices and upload_indices: %%ld allocations in 1000 draws (none once their buffers have grown)", news);
    }
    if (bad) return 1;
    std::printf("ok: live_prepare, sampler_table, read_indices and upload_indices allocate nothing once grown\n");
    return 0;
}
"""


def draw_one_kept(src, fails):
    """draw_one's vectors of indices are the thread's, kept from draw to draw (and emptied for each)"""
    draw = block(src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    if not re.search(r"\bthread_local std::vector<uint32_t> indices, made;", draw):
        fails.append("draw_one: its vectors of indices are the thread's, kept from draw to draw")
    elif not re.search(r"\bindices\.clear\(\), made\.clear\(\);", draw):
        fails.append("draw_one: its kept vectors of indices are emptied for each draw")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = parser.parse_args()
    fails = []
    src = DRAW.read_text(encoding="utf-8")
    draw_one_kept(src, fails)
    samplers = re.search(r"constexpr uint32_t kSamplers = \d+;", src)
    heaps = re.search(r"constexpr uint32_t kSamplerHeaps = \d+;", src)
    if not samplers or not heaps:
        print("FAIL: gpu/d3d12/d3d_draw.cpp has no kSamplers or kSamplerHeaps")
        return 1
    pieces = {
        "DRAW_ARGS": block(DRAW_H.read_text(encoding="utf-8"), "struct DrawArgs {"),
        "INDICES": "\n\n".join([
            block(src, "bool read_indices(const State& s, const DrawArgs& a, std::vector<uint32_t>& out, uint32_t* largest, "
                       "uint32_t* least) {"),
            block(src, "bool upload_indices(const std::vector<uint32_t>& in, bool wide, uint32_t restart, D3D12_INDEX_BUFFER_VIEW* "
                       "ibv) {"),
        ]),
        "SAMPLERS_CONST": samplers.group(0),
        "HEAPS_CONST": heaps.group(0),
        "HASH_BYTES": block(src, "uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {"),
        "BORDER_SEEN": block(src, "struct BorderSeen {"),
        "SAMPLES_BORDER": block(src, "bool samples_border(const D3D12_SAMPLER_DESC& d) {"),
        "BORDER_MODE": block(src, "int border_mode() {"),
        "BORDER_FIX": block(src, "void border_fix(D3D12_SAMPLER_DESC& d, int mode) {"),
        "TABLES": block(src, "struct SamplerTables {"),
        "SAMPLER_TABLE": block(src, "uint32_t sampler_table(const D3D12_SAMPLER_DESC* d, uint32_t n) {"),
        "LIVE_RANGE": block(src, "struct LiveRange {"),
        "LIVE_SET": block(src, "struct LiveSet {"),
        "LIVE_PREPARE": block(src, "void live_prepare(const State& s, const Program& p, uint64_t args, uint64_t args_n, bool all) {"),
    }
    code = HARNESS.replace("%%", "%")
    for name, text in pieces.items():
        code = code.replace("@%s@" % name, text)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-draw-alloc-") as temporary:
        folder = Path(temporary)
        (folder / "test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_draw_alloc_test.exe"
        steps = [[args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                  "-Wno-unused-variable", str(folder / "test.cpp"), "-o", str(exe)] + (["-static"] if os.name == "nt" else []),
                 [str(exe)]]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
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
        return 1
    print("ok: a draw allocates nothing once its buffers have grown")
    return 0


if __name__ == "__main__":
    sys.exit(main())
