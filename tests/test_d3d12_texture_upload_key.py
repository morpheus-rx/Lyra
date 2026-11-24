"""The Direct3D 12 back end's sampled textures (gpu/d3d12/d3d_texture.cpp key_of): a texture held for one upload does not
answer for a texture at its storage and shape whose upload is another, and one upload is held once.

A texture no render target holds is kept by its key: its storage, shape, layout and DXGI format family. Uploads within one
family can differ: ASTC is decoded to RGBA8 for the block size of its format, and a 3-component format is widened to 4.
At the same storage and shape, a texture made for one answered for the other: at the save's spot an ASTC 5x5 texture
answered five draws of an ASTC 8x6 sRGB texture, its texels decoded for 5x5 blocks (a count of the replay's lookups, a
diagnosis that was not kept).
  - family, sample_format, the key, its hash and key_of are cut out of the source and run here on rx_nvn.h's textures:
    two textures of one storage, shape and layout whose uploads differ have keys of their own: ASTC 5x5 and ASTC 8x6 sRGB,
    ASTC 4x4 and ASTC 8x8, ASTC 4x4 and RGBA8 (decoded and not, one family), RGB8 and RGBA8, RGB32F and RGBA32F and RGB8
    and ASTC 4x4 (widened and not);
  - two whose uploads are the same have one key, the view taking the format: RGBA8 and its sRGB twin, RGBX8 and RGBA8,
    RGB8 and RGB8SN, ASTC 6x6 and its sRGB twin (decoded alike: the decoder has no sRGB, and the Vulkan back end shares
    them too, gpu/vk/vk_texture.cpp format_class), BC7 and its sRGB twin, and DEPTH32F and R32F (a depth format sampled as
    the colour format of its bits);
  - the sampled textures as d3d_texture.cpp holds them, by key: 1,000 lookups of ASTC 5x5 and ASTC 8x6 sRGB in turn make
    two textures, and each lookup gets the one made for its own format: none is made again back and forth;
  - another storage, shape or layout is another key, as before.
Render targets are found by their address, size, samples and family (target_sampled), not by this key: they are not
changed by it.

    python -I -B tests/test_d3d12_texture_upload_key.py [--cxx clang++]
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

HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <unordered_map>
#include "gpu/render/rx_nvn.h"

enum DXGI_FORMAT { @@DXGI_ENUM@@ };
struct Host {
    uint32_t tex_linear_stride(const nvn_texdesc*) { return 2048; }
} the_host, *host = &the_host;

@@FAMILY@@

@@SAMPLE_FORMAT_STRUCT@@;

@@SAMPLE_FORMAT@@

@@KEY@@;
@@KEY_HASH@@;

@@KEY_OF@@

static int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; std::printf("FAIL: "); std::printf(__VA_ARGS__); std::printf("\n"); } } while (0)

// (a 512x512 2D texture of 10 levels, block-linear, at one storage: the save's ASTC textures' shape)
static nvn_tex texture(int format) {
    nvn_tex t;
    std::memset(&t, 0, sizeof t);
    t.gpu = 0x80040000ull;
    t.d.target = NVN_TEXTURE_TARGET_2D, t.d.format = format, t.d.samples = 1;
    t.d.width = 512, t.d.height = 512, t.d.depth = 1, t.d.levels = 10;
    t.L.layers = 1, t.L.tileH = 4, t.L.tileD = 0, t.L.size = 1 << 20;
    return t;
}
static Key key(const nvn_tex& t) { return key_of(&t, sample_format(t.d.format).res); }
static Key key(int format) { return key(texture(format)); }

struct Pair {
    const char* a;
    int fa;
    const char* b;
    int fb;
};

int main() {
    static const Pair apart[] = {
        {"ASTC 5x5", NVN_FORMAT_RGBA_ASTC_5x5, "ASTC 8x6 sRGB", NVN_FORMAT_RGBA_ASTC_8x6_SRGB},
        {"ASTC 4x4", NVN_FORMAT_RGBA_ASTC_4x4, "ASTC 8x8", NVN_FORMAT_RGBA_ASTC_8x8},
        {"ASTC 4x4", NVN_FORMAT_RGBA_ASTC_4x4, "RGBA8", NVN_FORMAT_RGBA8},
        {"RGB8", NVN_FORMAT_RGB8, "RGBA8", NVN_FORMAT_RGBA8},
        {"RGB32F", NVN_FORMAT_RGB32F, "RGBA32F", NVN_FORMAT_RGBA32F},
        {"RGB8", NVN_FORMAT_RGB8, "ASTC 4x4", NVN_FORMAT_RGBA_ASTC_4x4},
    };
    static const Pair together[] = {
        {"RGBA8", NVN_FORMAT_RGBA8, "RGBA8 sRGB", NVN_FORMAT_RGBA8_SRGB},
        {"RGBX8", NVN_FORMAT_RGBX8, "RGBA8", NVN_FORMAT_RGBA8},
        {"RGB8", NVN_FORMAT_RGB8, "RGB8SN", NVN_FORMAT_RGB8SN},
        {"ASTC 6x6", NVN_FORMAT_RGBA_ASTC_6x6, "ASTC 6x6 sRGB", NVN_FORMAT_RGBA_ASTC_6x6_SRGB},
        {"BC7", NVN_FORMAT_BPTC_UNORM, "BC7 sRGB", NVN_FORMAT_BPTC_UNORM_SRGB},
        {"DEPTH32F", NVN_FORMAT_DEPTH32F, "R32F", NVN_FORMAT_R32F},
    };
    int pairs = 0;
    for (const Pair& p : apart) {
        pairs++;
        CHECK(sample_format(p.fa).res == sample_format(p.fb).res && sample_format(p.fa).res != DXGI_FORMAT_UNKNOWN,
              "%s and %s are not sampled in one format family (the check would check nothing)", p.a, p.b);
        CHECK(!(key(p.fa) == key(p.fb)),
              "%s and %s at one storage and shape have one key: a texture held for one's upload answers for the other", p.a,
              p.b);
    }
    for (const Pair& p : together) {
        pairs++;
        CHECK(key(p.fa) == key(p.fb), "%s and %s at one storage and shape have keys of their own: one upload is held twice",
              p.a, p.b);
    }

    // (the sampled textures, as d3d_texture.cpp's `sampled` holds them by key: the format each was made for)
    std::unordered_map<Key, int, KeyHash> held;
    int made = 0, other = 0;
    for (int i = 0; i < 1000; i++) {
        const int f = i & 1 ? NVN_FORMAT_RGBA_ASTC_8x6_SRGB : NVN_FORMAT_RGBA_ASTC_5x5;
        const auto [it, fresh] = held.try_emplace(key(f), f);
        made += fresh ? 1 : 0;
        other += it->second != f ? 1 : 0;
    }
    CHECK(other == 0, "ASTC 5x5 and ASTC 8x6 sRGB looked up in turn at one storage: %d of 1,000 lookups get the texture made "
          "for the other's upload", other);
    CHECK(made == 2, "ASTC 5x5 and ASTC 8x6 sRGB looked up in turn at one storage: %d textures made, not one for each", made);

    // (another storage, shape or layout: another key)
    const nvn_tex a = texture(NVN_FORMAT_RGBA8);
    nvn_tex b = a;
    b.gpu += 0x100000;
    CHECK(!(key(a) == key(b)), "two textures at different storage have one key");
    b = a, b.d.width = 256;
    CHECK(!(key(a) == key(b)), "two textures of different widths have one key");
    b = a, b.L.tileH = 3;
    CHECK(!(key(a) == key(b)), "two textures of different block heights have one key");
    b = a, b.d.levels = 9;
    CHECK(!(key(a) == key(b)), "two textures of different levels have one key");
    std::printf("%d pairs of formats and 1,000 lookups checked, %d wrong\n", pairs, bad);
    return bad ? 1 : 0;
}
"""


def run(command):
    print("+", " ".join(str(c) for c in command), flush=True)
    return subprocess.run(command, timeout=600).returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = TEXTURE.read_text(encoding="utf-8")
    cuts = {
        "@@FAMILY@@": block(src, "DXGI_FORMAT family(DXGI_FORMAT f) {"),
        "@@SAMPLE_FORMAT_STRUCT@@": block(src, "struct SampleFormat {"),
        "@@SAMPLE_FORMAT@@": block(src, "SampleFormat sample_format(int f) {"),
        "@@KEY@@": block(src, "struct Key {"),
        "@@KEY_HASH@@": block(src, "struct KeyHash {"),
        "@@KEY_OF@@": block(src, "Key key_of(const nvn_tex* t, DXGI_FORMAT fam) {"),
    }
    # (DXGI's formats as stand-ins: every one the cuts name, each its own value; UNKNOWN is 0, as DXGI's)
    names = sorted(set(re.findall(r"\bDXGI_FORMAT_(\w+)", "".join(cuts.values()))) - {"UNKNOWN"})
    code = HARNESS.replace("@@DXGI_ENUM@@", "DXGI_FORMAT_UNKNOWN = 0, " + ", ".join(
        "DXGI_FORMAT_%s = %d" % (n, k + 1) for k, n in enumerate(names)))
    for k, v in cuts.items():
        code = code.replace(k, v)
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-texture-upload-key-") as temporary:
        folder = Path(temporary)
        (folder / "upload_key.cpp").write_text(code, encoding="utf-8")
        exe = folder / "upload_key.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-missing-field-initializers", "-I", str(ROOT), str(folder / "upload_key.cpp"), "-o", str(exe)]
               + static):
            print("FAIL: key_of and sample_format do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a sampled texture held for one upload answers for another at its storage and shape, or one upload "
                  "is held twice")
            return 1
    print("PASS: each upload has a key of its own at a storage and shape, and one upload one key")
    return 0


if __name__ == "__main__":
    sys.exit(main())
