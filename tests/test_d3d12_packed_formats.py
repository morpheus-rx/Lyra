"""The Direct3D 12 back end's sampled packed formats (gpu/d3d12/d3d_texture.cpp sample_format, mapping): each colour
channel a draw samples is read from the bits NVN's format keeps it in, as the Vulkan back end reads it.

NVN's packed formats hold their components from the low bits up, in the order of the name: RGB5A1 has R in bits 0-4, G in
5-9, B in 10-14 and A in bit 15; BGR5A1 has B in bits 0-4 (gpu/vk/vk_formats.cpp, and the Vulkan back end's sampled view
that swaps RGB5A1's and RGB5's R and B, fix #924). The only 5-5-5-1 format DXGI has, B5G5R5A1_UNORM, holds B in bits 0-4:
RGB5A1 sampled through it unswapped reads R from B's bits and B from R's, and RGB5 and BGR5 (no alpha: it reads one) had no
format here at all, so nothing was sampled from them.
  - family, sample_format and mapping are cut out of the source and run here on stand-ins for DXGI's formats; the DXGI
    formats' bit layouts are DXGI's (the low bits first, in the order of the name, as NVN's): for RGBA4, RGB5A1, RGB5,
    RGB565, BGR565, BGR5A1, BGR5, RGBA8, BGRA8 and RGB10A2, each of R, G, B and A, through the texture's swizzle and
    through a view's, as identity, B G R A, A B G R and R R R ONE: the view reads the bits NVN keeps that component in
    (one for the alpha of a format without one), or the swizzle's zero or one;
  - each of these formats has a sampled format (its resource in the view's family).
A1BGR5 (alpha in bit 0) is not checked: DXGI has no format with alpha in the low bits, so it stays out, as the Vulkan back
end leaves it out where the GPU has no R5G5B5A1 to sample.

    python -I -B tests/test_d3d12_packed_formats.py [--cxx clang++]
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
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"

# NVN's formats: each component's (low bit, bits), from the low bits up in the order of the name; None: not in the format
# (alpha then reads one)
NVN = {
    "RGBA4": [(0, 4), (4, 4), (8, 4), (12, 4)],
    "RGB5A1": [(0, 5), (5, 5), (10, 5), (15, 1)],
    "RGB5": [(0, 5), (5, 5), (10, 5), None],
    "RGB565": [(0, 5), (5, 6), (11, 5), None],
    "BGR565": [(11, 5), (5, 6), (0, 5), None],
    "BGR5A1": [(10, 5), (5, 5), (0, 5), (15, 1)],
    "BGR5": [(10, 5), (5, 5), (0, 5), None],
    "RGBA8": [(0, 8), (8, 8), (16, 8), (24, 8)],
    "BGRA8": [(16, 8), (8, 8), (0, 8), (24, 8)],
    "RGB10A2": [(0, 10), (10, 10), (20, 10), (30, 2)],
}
# DXGI's formats a view of these can have: R, G, B and A's (low bit, bits), the low bits first in the order of the name
DXGI = {
    "B4G4R4A4_UNORM": [(8, 4), (4, 4), (0, 4), (12, 4)],
    "B5G5R5A1_UNORM": [(10, 5), (5, 5), (0, 5), (15, 1)],
    "B5G6R5_UNORM": [(11, 5), (5, 6), (0, 5), None],
    "R8G8B8A8_UNORM": [(0, 8), (8, 8), (16, 8), (24, 8)],
    "B8G8R8A8_UNORM": [(16, 8), (8, 8), (0, 8), (24, 8)],
    "R10G10B10A2_UNORM": [(0, 10), (10, 10), (20, 10), (30, 2)],
}

HARNESS = r"""
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "gpu/render/rx_nvn.h"

typedef unsigned int UINT;
enum DXGI_FORMAT { @@DXGI_ENUM@@ };
// (D3D12's, d3d12.h: the values the runtime reads)
enum D3D12_SHADER_COMPONENT_MAPPING {
    D3D12_SHADER_COMPONENT_MAPPING_FROM_MEMORY_COMPONENT_0 = 0, D3D12_SHADER_COMPONENT_MAPPING_FROM_MEMORY_COMPONENT_1 = 1,
    D3D12_SHADER_COMPONENT_MAPPING_FROM_MEMORY_COMPONENT_2 = 2, D3D12_SHADER_COMPONENT_MAPPING_FROM_MEMORY_COMPONENT_3 = 3,
    D3D12_SHADER_COMPONENT_MAPPING_FORCE_VALUE_0 = 4, D3D12_SHADER_COMPONENT_MAPPING_FORCE_VALUE_1 = 5 };
#define D3D12_SHADER_COMPONENT_MAPPING_ALWAYS_SET_BIT_AVOIDING_ZEROMEM_MISTAKES (1 << 12)
#define D3D12_ENCODE_SHADER_4_COMPONENT_MAPPING(Src0, Src1, Src2, Src3) \
    ((((Src0) & 0x7) | (((Src1) & 0x7) << 3) | (((Src2) & 0x7) << 6) | (((Src3) & 0x7) << 9) | \
      D3D12_SHADER_COMPONENT_MAPPING_ALWAYS_SET_BIT_AVOIDING_ZEROMEM_MISTAKES))

@@FAMILY@@

@@SAMPLE_FORMAT_STRUCT@@;

@@SAMPLE_FORMAT@@

@@MAPPING@@

struct Bits { int low, bits; };   // (bits 0: not in the format)
struct NvnCase { const char* name; int format; Bits c[4]; };
struct DxgiCase { DXGI_FORMAT f; Bits c[4]; };
static const NvnCase kNvn[] = { @@NVN_TABLE@@ };
static const DxgiCase kDxgi[] = { @@DXGI_TABLE@@ };

// (what a sampled channel reads: the bits it comes from, or a constant)
struct Read { int what; int low, bits; };   // (what: 0 / 1 a constant, 2 bits)
static bool same(Read a, Read b) { return a.what == b.what && (a.what != 2 || (a.low == b.low && a.bits == b.bits)); }
static void print(Read r) {
    if (r.what < 2) std::printf("%d", r.what);
    else std::printf("bits %d-%d", r.low, r.low + r.bits - 1);
}

// (NVN's: swizzle s of the format's components)
static Read nvn_reads(const NvnCase& n, unsigned s) {
    switch (s) {
    case NVN_TEXTURE_SWIZZLE_ZERO: return {0, 0, 0};
    case NVN_TEXTURE_SWIZZLE_ONE: return {1, 0, 0};
    default: {
        const Bits b = n.c[s - NVN_TEXTURE_SWIZZLE_R];
        if (!b.bits) return s == NVN_TEXTURE_SWIZZLE_A ? Read{1, 0, 0} : Read{0, 0, 0};
        return {2, b.low, b.bits};
    }
    }
}

// (the view's: component k of the mapping, over the DXGI format's components)
static Read view_reads(DXGI_FORMAT f, UINT mapping, int k, bool* known) {
    const UINT m = mapping >> (3 * k) & 7;
    if (m == D3D12_SHADER_COMPONENT_MAPPING_FORCE_VALUE_0) return {0, 0, 0};
    if (m == D3D12_SHADER_COMPONENT_MAPPING_FORCE_VALUE_1) return {1, 0, 0};
    for (const DxgiCase& d : kDxgi)
        if (d.f == f) {
            const Bits b = d.c[m];
            if (!b.bits) return m == 3 ? Read{1, 0, 0} : Read{0, 0, 0};   // (DXGI: a component not in the format)
            return {2, b.low, b.bits};
        }
    *known = false;
    return {0, 0, 0};
}

int main() {
    const unsigned R = NVN_TEXTURE_SWIZZLE_R, G = NVN_TEXTURE_SWIZZLE_G, B = NVN_TEXTURE_SWIZZLE_B, A = NVN_TEXTURE_SWIZZLE_A,
                   ONE = NVN_TEXTURE_SWIZZLE_ONE;
    const unsigned swizzles[][4] = {{R, G, B, A}, {B, G, R, A}, {A, B, G, R}, {R, R, R, ONE}};
    int bad = 0, checked = 0;
    for (const NvnCase& n : kNvn) {
        const SampleFormat f = sample_format(n.format);
        if (f.view == DXGI_FORMAT_UNKNOWN) {
            std::printf("FAIL: NVN %s (%#x) has no sampled format\n", n.name, n.format);
            bad++;
            continue;
        }
        if (f.res != family(f.view)) {
            std::printf("FAIL: NVN %s's resource is not of its view's family\n", n.name);
            bad++;
        }
        for (const auto& sw : swizzles)
            for (int through_view = 0; through_view < 2; through_view++) {
                nvn_texdesc d{};
                nvn_view v{};
                d.swizzle_r = through_view ? R : sw[0], d.swizzle_g = through_view ? G : sw[1];
                d.swizzle_b = through_view ? B : sw[2], d.swizzle_a = through_view ? A : sw[3];
                v.set_swizzle = 1;
                for (int i = 0; i < 4; i++) v.swz[i] = (uint8_t)sw[i];
                const UINT m = mapping(d, through_view ? &v : nullptr, f);
                for (int k = 0; k < 4; k++) {
                    bool known = true;
                    const Read want = nvn_reads(n, sw[k]), got = view_reads(f.view, m, k, &known);
                    checked++;
                    if (!known) {
                        std::printf("FAIL: NVN %s is sampled as a DXGI format the check has no layout of (%d)\n", n.name,
                                    (int)f.view);
                        bad++;
                        break;
                    }
                    if (!same(want, got)) {
                        std::printf("FAIL: NVN %s, swizzle %u %u %u %u (%s), channel %c reads ", n.name, sw[0], sw[1], sw[2],
                                    sw[3], through_view ? "the view's" : "the texture's", "RGBA"[k]);
                        print(got);
                        std::printf(", NVN keeps it in ");
                        print(want);
                        std::printf("\n");
                        bad++;
                    }
                }
            }
    }
    std::printf("%d channels checked, %d wrong\n", checked, bad);
    return bad ? 1 : 0;
}
"""


def run(command):
    print("+", " ".join(str(c) for c in command), flush=True)
    return subprocess.run(command, timeout=600).returncode


def table(rows):
    return ", ".join("{%d, %d}" % b if b else "{0, 0}" for b in rows)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = TEXTURE.read_text(encoding="utf-8")
    cuts = {
        "@@FAMILY@@": block(src, "DXGI_FORMAT family(DXGI_FORMAT f) {"),
        "@@SAMPLE_FORMAT_STRUCT@@": block(src, "struct SampleFormat {"),
        "@@SAMPLE_FORMAT@@": block(src, "SampleFormat sample_format(int f) {"),
        "@@MAPPING@@": block(src, "UINT mapping(const nvn_texdesc& d, const nvn_view* v, const SampleFormat& f) {"),
    }
    # (DXGI's formats as stand-ins: every one the cuts name, each its own value; UNKNOWN is 0, as DXGI's)
    names = sorted((set(re.findall(r"\bDXGI_FORMAT_(\w+)", "".join(cuts.values()))) | set(DXGI)) - {"UNKNOWN"})
    code = HARNESS.replace("@@DXGI_ENUM@@", "DXGI_FORMAT_UNKNOWN = 0, " + ", ".join(
        "DXGI_FORMAT_%s = %d" % (n, k + 1) for k, n in enumerate(names)))
    for k, v in cuts.items():
        code = code.replace(k, v)
    code = code.replace("@@NVN_TABLE@@", ", ".join(
        '{"%s", NVN_FORMAT_%s, {%s}}' % (n, n, table(c)) for n, c in NVN.items()))
    code = code.replace("@@DXGI_TABLE@@", ", ".join(
        "{DXGI_FORMAT_%s, {%s}}" % (n, table(c)) for n, c in DXGI.items()))
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-packed-formats-") as temporary:
        folder = Path(temporary)
        (folder / "packed_formats.cpp").write_text(code, encoding="utf-8")
        exe = folder / "packed_formats.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-missing-field-initializers", "-I", str(ROOT), str(folder / "packed_formats.cpp"), "-o", str(exe)]
               + static):
            print("FAIL: sample_format and mapping do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a sampled packed format reads a channel from bits NVN keeps another in, or is not sampled")
            return 1
    print("PASS: each packed format's channels are sampled from the bits NVN keeps them in")
    return 0


if __name__ == "__main__":
    sys.exit(main())
