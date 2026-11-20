"""The CPU texture uploads' kernels (gpu/vk/asm/texture.S) are byte for byte what they stand for in gpu/vk/vk_texture.cpp.

lsasm_unswizzle and lsasm_swizzle against suyu's own Tegra::Texture::UnswizzleTexture / SwizzleTexture
(gpu/third_party/suyu/video_core/textures/decoders.cpp, built here as the reference), stride_alignment 0: a row of
ceil(width * bytes / 64) GOBs, as the hardware lays it out and level_geo sizes it (1, a log2 to suyu, aligns to 2 blocks
and differs for the 3-, 6- and 12-byte formats' odd widths: shown here too). Every bytes-per-block a format has (1, 2, 3,
4, 6, 8, 12, 16), widths across and off the GOB's 64 bytes, heights across and off its 8 rows and the GOB blocks, block
heights 0-5, and 3D surfaces with block depths. The swizzled side ends at a guard page where suyu's reads end, so a read
past them faults; the linear side and the swizzled padding are compared whole, so a stray write shows.

Cut from vk_texture.cpp and run here: widen_rows, whose three alphas the kernel appends (UNORM8 0xFF, half 1.0, float
1.0) go to lsasm_widen_rows and every other one to its own loop, against that loop (also cut from it), the source at a
guard page; and flush_finish's swizzle of a write-back, against the SwizzleTexture(..., 1) it was, for every bytes per
block a write-back has (1, 2, 4, 8, 16: flushable() keeps the widened 3-, 6- and 12-byte formats out), odd widths too.
unswizzle_upload's call is tests/test_texture_tile_upload.py's. Each at the SSE2 and AVX2 levels, in the Windows and
System V conventions (tests/asm_kit.py).

python -I -B tests/test_asm_texture.py --cxx <compiler>
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asm_kit
from srccut import block, between

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

FIXTURE = r'''
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <span>
#include <vector>
#include "gpu/vk/asm/texture.h"
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif

namespace Tegra::Texture {   // (decoders.h's declarations: its headers want C++23 of g++, the fixture is C++20)
void UnswizzleTexture(std::span<uint8_t> output, std::span<const uint8_t> input, uint32_t bytes_per_pixel, uint32_t width,
                      uint32_t height, uint32_t depth, uint32_t block_height, uint32_t block_depth, uint32_t stride_alignment);
void SwizzleTexture(std::span<uint8_t> output, std::span<const uint8_t> input, uint32_t bytes_per_pixel, uint32_t width,
                    uint32_t height, uint32_t depth, uint32_t block_height, uint32_t block_depth, uint32_t stride_alignment);
}

// ---- cut from gpu/vk/vk_texture.cpp ----
/* LEVEL_GEO */
// (widen_rows's own loop, what it does for an alpha the kernel does not append)
void widen_rows_c(uint8_t* dst, const uint8_t* src, size_t texels, int from, int to, uint32_t alpha) {
/* WIDEN_LOOP */
}
static unsigned widen_kernel_calls;
static void counted_widen_rows(uint8_t* dst, const uint8_t* src, size_t texels, int from) {
    ++widen_kernel_calls;
    lsasm_widen_rows(dst, src, texels, from);
}
#define lsasm_widen_rows counted_widen_rows
/* WIDEN_ROWS */
#undef lsasm_widen_rows
struct FlushPart { uint64_t at; LevelGeo g; };   // (flush_finish's Flush::Part and Texture, what its swizzle reads of them)
struct FlushTex { int bpb; };
static void flush_swizzle(std::vector<uint8_t>& sw, const void* map, const FlushPart& p, const FlushTex& t) {
/* FLUSH_SWIZZLE */
}
// ----

static uint8_t* region;   // (deterministic bytes, a no-access page right after region[region_n - 1])
static size_t region_n;
static void make_region(size_t n) {
    region_n = n;
#ifdef _WIN32
    region = (uint8_t*)VirtualAlloc(nullptr, n + 4096, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    DWORD old;
    if (!region || !VirtualProtect(region + n, 4096, PAGE_NOACCESS, &old)) std::exit(2);
#else
    region = (uint8_t*)mmap(nullptr, n + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (region == MAP_FAILED || mprotect(region + n, 4096, PROT_NONE)) std::exit(2);
#endif
    uint64_t x = 0x9E3779B97F4A7C15ull;
    for (size_t i = 0; i < n; i++) {
        x ^= x << 13, x ^= x >> 7, x ^= x << 17;
        region[i] = (uint8_t)(x >> 24);
    }
}
static const uint8_t* at_end(size_t n, size_t slack) { return region + region_n - n - slack; }

// (one past the last swizzled byte suyu's loops touch: each line's last byte is its farthest, the deposits keep order)
static uint64_t pdep_x(uint64_t x) { return (x & 15) | ((x >> 4) & 1) << 6 | ((x >> 5) & 1) << 8; }
static uint64_t pdep_y(uint64_t y) { return (y & 1) << 4 | ((y >> 1) & 1) << 5 | ((y >> 2) & 1) << 7; }
static uint64_t extent(const LsasmTexShape& s) {
    const uint64_t W = (uint64_t)s.width * s.bytes_per_block;
    if (!W || !s.height || !s.depth) return 0;
    const uint64_t gobs = (W + 63) >> 6;
    const unsigned bh = s.block_height, bd = s.block_depth;
    const uint64_t block = gobs << (9 + bh + bd), slice = ((s.height + (8ull << bh) - 1) >> (3 + bh)) * block;
    uint64_t end = 0;
    for (uint64_t z = 0; z < s.depth; z++)
        for (uint64_t y = 0; y < s.height; y++) {
            const uint64_t at = (z >> bd) * slice + ((z & ((1u << bd) - 1)) << (9 + bh)) + (y >> (3 + bh)) * block +
                                (((y >> 3) & ((1u << bh) - 1)) << 9) + pdep_y(y) + (((W - 1) >> 6) << (9 + bh + bd)) +
                                pdep_x((W - 1) & 63);
            if (at + 1 > end) end = at + 1;
        }
    return end;
}

static unsigned cases;
static void fail(const char* what, const LsasmTexShape& s, const std::vector<uint8_t>& want, const std::vector<uint8_t>& got) {
    size_t i = 0;
    while (i < want.size() && want[i] == got[i]) i++;
    std::fprintf(stderr, "FAIL %s: bpp %u %ux%ux%u block %u/%u: byte %zu of %zu: want %02x got %02x\n", what,
                 s.bytes_per_block, s.width, s.height, s.depth, s.block_height, s.block_depth, i, want.size(), want[i], got[i]);
    std::exit(1);
}
static void check(const LsasmTexShape& s) {
    const unsigned k = cases++;
    const size_t W = (size_t)s.width * s.bytes_per_block, out = W * s.height * s.depth, span = extent(s);
    const size_t slack = k % 3 ? k % 61 : 0, off = 1 + k % 63;   // (the swizzled side flush against the guard a third of the time)
    const uint8_t* swz = at_end(span, slack);
    std::vector<uint8_t> want(out + 128, 0xA5), got(out + 128, 0xA5);
    Tegra::Texture::UnswizzleTexture(std::span<uint8_t>(want.data() + off, out), std::span<const uint8_t>(swz, span),
                                     s.bytes_per_block, s.width, s.height, s.depth, s.block_height, s.block_depth, 0);
    lsasm_unswizzle(got.data() + off, swz, &s);
    if (want != got) fail("unswizzle", s, want, got);
    const uint8_t* lin = at_end(out, slack);
    std::vector<uint8_t> want_s(region + 7, region + 7 + span + 128), got_s = want_s;   // (the padding: bytes to keep)
    Tegra::Texture::SwizzleTexture(std::span<uint8_t>(want_s.data() + off, span), std::span<const uint8_t>(lin, out),
                                   s.bytes_per_block, s.width, s.height, s.depth, s.block_height, s.block_depth, 0);
    lsasm_swizzle(got_s.data() + off, lin, &s);
    if (want_s != got_s) fail("swizzle", s, want_s, got_s);
}

// flush_finish's swizzle, as cut, against the SwizzleTexture(..., 1) it was: the same bytes, the padding kept
static unsigned flushes;
static void check_flush(uint32_t bpb, uint32_t w, uint32_t h, uint32_t d, unsigned bh, unsigned bd) {
    const unsigned k = flushes++;
    LevelGeo g{};
    g.w = g.tw = w, g.h = g.th = h, g.d = g.td = d, g.tile_h = bh, g.tile_d = bd;
    const uint64_t gobs_x = ((uint64_t)w * bpb + 63) / 64, rows_y = (h + (8ull << bh) - 1) >> (3 + bh);
    g.swizzled = gobs_x * rows_y * ((d + (1ull << bd) - 1) >> bd) * (512ull << (bh + bd));   // (level_geo's)
    const size_t n = (size_t)w * h * d * bpb, at = 16 * (k % 5);
    const uint8_t* map = at_end(n + at, k % 7);
    std::vector<uint8_t> want(region + 3, region + 3 + g.swizzled + 128), got = want;
    Tegra::Texture::SwizzleTexture(std::span<uint8_t>(want.data(), want.size()), std::span<const uint8_t>(map + at, n), bpb, w,
                                   h, d, bh, bd, 1);
    flush_swizzle(got, map, FlushPart{at, g}, FlushTex{(int)bpb});
    if (want != got) fail("flush_finish's swizzle", LsasmTexShape{bpb, w, h, d, bh, bd}, want, got);
}

int main() {
    make_region(48u << 20);
    static const uint32_t bpps[] = {1, 2, 3, 4, 6, 8, 12, 16};
    static const uint32_t widths[] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23,
                                      24, 25, 31, 32, 33, 43, 47, 63, 64, 65, 100, 127, 128, 129, 200};
    static const uint32_t heights[] = {0, 1, 2, 3, 5, 7, 8, 9, 15, 16, 17, 24, 33, 40, 64, 65, 130};
    for (uint32_t bpp : bpps)
        for (uint32_t w : widths)
            for (uint32_t h : heights)
                for (uint32_t bh = 0; bh <= 5; bh++) check({bpp, w, h, 1, bh, 0});
    const unsigned flat = cases;
    static const uint32_t widths3[] = {1, 3, 16, 17, 33, 64, 65, 130};
    static const uint32_t heights3[] = {1, 4, 8, 9, 17, 33};
    static const uint32_t depths[] = {0, 1, 2, 3, 5, 8};
    for (uint32_t bpp : bpps)
        for (uint32_t w : widths3)
            for (uint32_t h : heights3)
                for (uint32_t d : depths)
                    for (uint32_t bd = 0; bd <= 3; bd++)
                        for (uint32_t bh : {0u, 1u, 3u}) check({bpp, w, h, d, bh, bd});
    // (the uploads' big ones: RGBA8 and BC at their usual block height, a frame, an odd widened width)
    check({4, 2048, 2048, 1, 4, 0});
    check({16, 512, 512, 1, 4, 0});
    check({4, 1920, 1080, 1, 4, 0});
    check({8, 1023, 517, 1, 3, 0});
    check({12, 1001, 37, 1, 2, 0});
    check({3, 2047, 129, 1, 5, 0});
    check({16, 64, 64, 32, 2, 2});
    {   // (stride_alignment 1: 12 bytes x 5 wide, 60 bytes, is 2 GOBs a row to suyu against the 1 the hardware and
        // level_geo's sizing have, so past the first GOB-block row it reads the wrong bytes)
        const LsasmTexShape s{12, 5, 20, 1, 0, 0};
        const size_t row = 60, rows = 20;
        std::vector<uint8_t> zero(row * rows), one(row * rows), got(row * rows);
        const std::span<const uint8_t> swz(region, 2 * 512 * 3);   // (what 1 reads: 3 GOB rows of 2)
        Tegra::Texture::UnswizzleTexture(zero, swz, 12, 5, 20, 1, 0, 0, 0);
        Tegra::Texture::UnswizzleTexture(one, swz, 12, 5, 20, 1, 0, 0, 1);
        lsasm_unswizzle(got.data(), region, &s);
        if (std::memcmp(zero.data(), one.data(), row * 8) || !std::memcmp(zero.data() + row * 8, one.data() + row * 8, row * 8) ||
            got != zero) {
            std::fprintf(stderr, "FAIL: 12 x 5 x 20: alignment 1 not the same first GOB row and different after, or the kernel not 0's\n");
            return 1;
        }
        check(s);
        std::printf("stride_alignment: 12 bytes x 5 wide, 20 rows: 1 differs from 0 past the first GOB row; the kernel is 0's\n");
    }
    std::printf("unswizzle, swizzle: %u surfaces (%u 2D, %u 3D and big) as suyu's\n", cases, flat, cases - flat);

    for (uint32_t bpb : {1u, 2u, 4u, 8u, 16u})
        for (uint32_t w : {1u, 3u, 5u, 15u, 16u, 17u, 31u, 33u, 63u, 65u, 129u})
            for (uint32_t h : {1u, 7u, 8u, 9u, 33u})
                for (unsigned bh : {0u, 2u, 4u}) {
                    check_flush(bpb, w, h, 1, bh, 0);
                    check_flush(bpb, w, h, 3, bh, 1);
                }
    std::printf("flush_finish's swizzle: %u write-backs as SwizzleTexture(..., 1) wrote them\n", flushes);

    unsigned widened = 0;
    std::vector<size_t> counts;
    for (size_t n = 0; n <= 70; n++) counts.push_back(n);
    for (size_t n : {127, 128, 129, 1000, 4095, 4096, 65537}) counts.push_back(n);
    struct Alpha { int from; uint32_t alpha; bool kernel; };
    static const Alpha alphas[] = {{3, 0xFF, true},        {3, 0x7F, false},   {3, 1, false},      {6, 0x3C00, true},
                                   {6, 0xFFFF, false},     {6, 0x7FFF, false}, {6, 1, false},      {12, 0x3F800000, true},
                                   {12, 1, false}};
    for (const Alpha& a : alphas) {
        const int from = a.from, to = from == 3 ? 4 : from == 6 ? 8 : 16;
        for (size_t n : counts)
            for (size_t slack : {0, 1, 5}) {
                const uint8_t* src = at_end(n * from, slack);
                const size_t off = 1 + (n + slack) % 31;
                std::vector<uint8_t> want(n * to + 64, 0x5A), got = want, direct = want;
                widen_rows_c(want.data() + off, src, n, from, to, a.alpha);
                const unsigned before = widen_kernel_calls;
                widen_rows(got.data() + off, src, n, from, to, a.alpha);
                if (widen_kernel_calls - before != (a.kernel ? 1u : 0u)) {
                    std::fprintf(stderr, "FAIL widen %d alpha %#x: widen_rows %s the kernel\n", from, a.alpha,
                                 a.kernel ? "did not call" : "called");
                    return 1;
                }
                if (a.kernel) lsasm_widen_rows(direct.data() + off, src, n, from);
                else direct = want;
                if (want != got || want != direct) {
                    const std::vector<uint8_t>& bad = want != got ? got : direct;
                    size_t i = 0;
                    while (want[i] == bad[i]) i++;
                    std::fprintf(stderr, "FAIL widen %d alpha %#x: %zu texels: byte %zu: want %02x got %02x\n", from, a.alpha, n, i,
                                 want[i], bad[i]);
                    return 1;
                }
                widened++;
            }
    }
    std::printf("widen_rows: %u runs (3, 6, 12 bytes, every alpha), the kernel's three as its own loop\n", widened);
    return 0;
}
'''


def suyu_decoders(cxx, work):
    """suyu's decoders.cpp, the reference, as nx2/build.py compiles it (-std=c++23 for g++: its ASSERT puts a static in a
    constexpr function, which clang takes at C++20 and g++ only at 23)"""
    obj = Path(work) / "suyu_decoders.o"
    suyu = asm_kit.ROOT / "gpu" / "third_party" / "suyu"
    subprocess.run([cxx, "-std=c++23", "-O2", "-DNDEBUG", "-march=x86-64", "-I" + str(asm_kit.ROOT / "gpu" / "compat"),
                    "-I" + str(suyu), "-c", str(suyu / "video_core" / "textures" / "decoders.cpp"), "-o", str(obj)], check=True)
    return obj


def fixture():
    """FIXTURE with vk_texture.cpp's pieces cut in"""
    tex = (asm_kit.ROOT / "gpu" / "vk" / "vk_texture.cpp").read_text(encoding="utf-8")
    widen = block(tex, "void widen_rows(")
    finish = block(tex, "bool flush_finish(Flush& f, bool gpu_ok) {")
    return (FIXTURE.replace("/* LEVEL_GEO */", block(tex, "struct LevelGeo {") + ";")
            .replace("/* WIDEN_LOOP */", between(widen, "    const int n = to - from;", "\n}"))
            .replace("/* WIDEN_ROWS */", widen)
            .replace("/* FLUSH_SWIZZLE */", between(finish, "            const LsasmTexShape shape{(uint32_t)t.bpb",
                                                    "            if (!write_back(")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=os.environ.get("CXX") or "g++", help="the C++ compiler (default: CXX, else g++)")
    parser.add_argument("--clang", help="the clang of the cross assembly (default: beside --cxx, else on PATH)")
    args = parser.parse_args()
    if not asm_kit.x86_64():
        print("SKIP: not an x86-64 host")
        return
    text = fixture()
    with tempfile.TemporaryDirectory(prefix="asm-texture-") as tmp:
        ref = suyu_decoders(args.cxx, tmp)
        asm_kit.run_fixture(args.cxx, "asm_texture", text, [asm_kit.ROOT / "gpu/vk/asm/texture.S"], tmp, extra=[str(ref)],
                            clang=args.clang)


if __name__ == "__main__":
    main()
