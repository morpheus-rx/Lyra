"""The ASTC textures the Direct3D 12 back end decodes on the GPU go to the decoder in runs of layers, pushed as the Vulkan
back end pushes them.

gpu/d3d12/d3d_texture.cpp's upload_astc copies an ASTC texture's storage, as the game laid it out, into the upload ring a run of
layers at a time (kAstcRunBytes at most), and has the GPU's decoder (the Vulkan back end's: Eden's astc_decoder.comp) decode
each level of the run's layers (astc_decode, gpu/d3d12/d3d_draw.cpp); astc_fits says which textures it takes
(docs/d3d12.md section 8.3). They are cut out of the source with level_geo and run here on stand-ins for the host's layout, the
ring and the decoder, which keep what each run was given:
  - a 2D texture: one run of its levels, each with its offset, its groups of 8 x 8 blocks, and its push block: every push
    constant the decoder declares (its source, gpu/vk/host_shaders/astc_decoder.comp, read here), in its order, as
    gpu/vk/vk_texture.cpp upload_astc_gpu gives it (the block's size, the layer stride, a row of GOBs' bytes, the x shift,
    the block height and its mask, the Switch 2's tiling, the blocks across and down). A push constant the decoder gains
    that this check does not know fails it: the Vulkan back end's value for it goes in VULKAN_PUSH;
  - a 2D array of 90 layers: runs of 32 MB at most, each layer once and in order, each run its layers' stride apart and as
    long as the last one's levels, read from where the run's first layer is;
  - a cube's 6 faces: one run;
  - astc_fits: not a linear texture, nor a 3D one, nor one with a level at an offset that is not a multiple of 16, nor a layer
    of more than 32 MB of levels, nor an array whose layers are closer than their levels, nor a format that is not ASTC;
  - a ring with no room, or a decoder that takes no views: upload_astc says so.
It checks what the decoder is given, not the decoder: no GPU, no shader.

    python -I -B tests/test_d3d12_astc_gpu.py [--cxx clang++]
"""
import argparse
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"   # (astc_decode: the views the decoder writes through)
# The decoder's output image's format (astc_decoder.comp's BINDING_OUTPUT_IMAGE layout) and the UAV format D3D12 must view the
# texture in for it: a typed UAV whose type differs from the shader's (a float view for a uimage, or the other way) writes
# nothing the texture keeps
OUTPUT_VIEW = {"rgba8": "DXGI_FORMAT_R8G8B8A8_UNORM", "rgba8ui": "DXGI_FORMAT_R8G8B8A8_UINT"}
VK_TEXTURE = ROOT / "gpu" / "vk" / "vk_texture.cpp"   # (astc_nvn_srgb: which formats the Vulkan back end decodes as sRGB)
SHADER = ROOT / "gpu" / "vk" / "host_shaders" / "astc_decoder.comp"   # (the decoder: ASTC_DECODER_COMP_SPV is built from it)

# What gpu/vk/vk_texture.cpp upload_astc_gpu gives each of the decoder's push constants (its AstcPush), for one level, in
# the harness's terms: tw and th, the level's blocks across and down; t, its block height (log2 GOBs); stride, the bytes
# from a layer to the next; gobs_x and x_shift, as upload_astc_gpu works them out; astc_nvn_srgb, vk_texture.cpp's own (cut)
VULKAN_PUSH = {
    "block_dims": ["(uint32_t)host->bw", "(uint32_t)host->bh"],
    "layer_stride": ["(uint32_t)stride"],
    "block_size": ["gobs_x << x_shift"],
    "x_shift": ["x_shift"],
    "block_height": ["t"],
    "block_height_mask": ["(1u << t) - 1"],
    "native_tiling": ["1u"],
    "blocks_x": ["tw"],
    "blocks_y": ["th"],
    "srgb": ["astc_nvn_srgb(x.d.format) ? 1u : 0u"],
}
WORDS = {"uint": 1, "uvec2": 2}

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

namespace d3d {

struct ID3D12Resource {};
%(astc_level)s;
%(run_bytes)s;

enum : int { NVN_TEXTURE_TARGET_1D, NVN_TEXTURE_TARGET_2D, NVN_TEXTURE_TARGET_3D, NVN_TEXTURE_TARGET_1D_ARRAY,
             NVN_TEXTURE_TARGET_2D_ARRAY, NVN_TEXTURE_TARGET_2D_MULTISAMPLE, NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY,
             NVN_TEXTURE_TARGET_RECTANGLE, NVN_TEXTURE_TARGET_CUBEMAP, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY };
struct nvn_texdesc {
    int target = NVN_TEXTURE_TARGET_2D;
    int format = 0;
    uint32_t width = 1, height = 1, depth = 1, levels = 1;
    bool linear = false;
};
struct nvn_texlayout {
    uint64_t size = 0, layer_size = 0;
};
bool nvn_tex_is_linear(const nvn_texdesc* d) { return d->linear; }

// The host's layout of a block-linear texture, a model of NVN's: each level's block height (log2 GOBs) the largest, 16 GOBs
// at most, that its rows of blocks need; the levels one after another
struct Host {
    int bw = 8, bh = 8, bpb = 16;
    int odd_level = -1;   // (a level put 8 bytes on: an offset that is not a multiple of 16)
    int fmt_bpb(int, int* w, int* h) { return *w = bw, *h = bh, bpb; }
    unsigned tile_h(const nvn_texdesc* d, uint32_t level) {
        const uint32_t th = (std::max(1u, d->height >> level) + bh - 1) / bh;
        unsigned t = 4;
        while (t > 0 && (8u << (t - 1)) >= th) t--;
        return t;
    }
    uint64_t swizzled(const nvn_texdesc* d, uint32_t level) {
        const uint64_t tw = (std::max(1u, d->width >> level) + bw - 1) / bw, th = (std::max(1u, d->height >> level) + bh - 1) / bh;
        const unsigned t = tile_h(d, level);
        return (tw * bpb + 63) / 64 * ((th + (8ull << t) - 1) >> (3 + t)) * (512ull << t);
    }
    uint64_t tex_level_offset(const nvn_texdesc* d, uint32_t level) {
        uint64_t at = 0;
        for (uint32_t k = 0; k < level; k++) at += swizzled(d, k);
        return at + ((int)level == odd_level ? 8 : 0);
    }
    void tex_level_tiles(const nvn_texdesc* d, uint32_t level, unsigned* h, unsigned* dd) { *h = tile_h(d, level), *dd = 0; }
    uint64_t chain(const nvn_texdesc* d) { return tex_level_offset(d, d->levels); }
} the_host;
Host* host = &the_host;

%(level_geo_struct)s;
%(level_geo)s

// (gpu/vk/vk_texture.cpp's: the NVN ASTC formats decoded in the sRGB mode)
%(nvn_srgb)s

// What upload_astc reaches: its timing, the guest memory it reads, the ring, the decoder
int64_t work_clock() { return 0; }
enum Work { kWorkUpload, kWorkAstcGpu };
void work_add(Work, int64_t, int64_t = 0) {}
std::atomic<int64_t> st_upload_bytes{0};
struct Read {
    uint64_t gpu, n, held;
};
std::vector<Read> reads;
const uint8_t* guest_span(uint64_t gpu, uint64_t n, uint64_t held, std::vector<uint8_t>& scratch) {
    reads.push_back({gpu, n, held});
    scratch.assign(n, 0);
    return scratch.data();
}
ID3D12Resource ring_res, tex_res;
std::vector<uint8_t> ring(40u << 20);
bool ring_full = false, decoder_refuses = false;
uint8_t* ring_upload(uint64_t n, uint64_t, ID3D12Resource** buffer, uint64_t* offset) {
    if (ring_full || n > ring.size()) return nullptr;
    *buffer = &ring_res, *offset = 0;
    return ring.data();
}
struct Run {
    uint64_t bytes;
    uint32_t layer0, layers;
    std::vector<AstcLevel> levels;
};
std::vector<Run> runs;
bool astc_decode(ID3D12Resource* res, ID3D12Resource* buf, uint64_t offset, uint64_t bytes, uint32_t layer0, uint32_t layers,
                 const std::vector<AstcLevel>& levels) {
    if (res != &tex_res || buf != &ring_res || offset) return false;
    runs.push_back({bytes, layer0, layers, levels});
    return !decoder_refuses;
}
struct Res {
    ID3D12Resource* get() const { return &tex_res; }
};
struct Tex {
    nvn_texdesc d{};
    nvn_texlayout L{};
    uint64_t gpu = 0x100000000ull;
    uint32_t levels = 1, layers = 1;
    Res res;
};

%(astc_stride)s
%(astc_fits)s
%(upload_astc)s

}  // namespace d3d

using namespace d3d;

static int fails = 0;
static void check(bool ok, const char* what) {
    if (!ok) fails++, std::printf("FAIL: %%s\n", what);
}

static Tex texture(int target, uint32_t w, uint32_t h, uint32_t levels, uint32_t layers, uint64_t layer_size) {
    Tex x;
    x.d.target = target, x.d.width = w, x.d.height = h, x.d.levels = levels;
    x.levels = levels, x.layers = layers;
    x.L.layer_size = layer_size;
    x.L.size = layers > 1 ? layer_size * layers : std::max(layer_size, host->chain(&x.d));
    return x;
}

// A run's levels as gpu/vk/vk_texture.cpp upload_astc_gpu pushes them (its tail0 is 0: the texture keeps the storage's first
// level): each of the decoder's push constants, in its order (the check fills them in from the shader and VULKAN_PUSH); and
// each level's offset and groups of 8 x 8 blocks. What differs is printed
static bool pushed_as_vulkan(const Tex& x, const Run& r, uint64_t stride) {
    bool ok = r.levels.size() == x.levels;
    for (uint32_t level = 0; ok && level < x.levels; level++) {
        const AstcLevel& a = r.levels[level];
        const uint32_t tw = (std::max(1u, x.d.width >> level) + host->bw - 1) / host->bw;
        const uint32_t th = (std::max(1u, x.d.height >> level) + host->bh - 1) / host->bh;
        const unsigned t = host->tile_h(&x.d, level);
        const uint32_t gobs_x = (tw * 16 + 63) >> 6, x_shift = 9 + t;
        const uint32_t push[] = {%(push_words)s};
        static const char* const names[] = {%(push_names)s};
        const size_t words = sizeof push / sizeof push[0], given = sizeof a.push / sizeof a.push[0];
        if (given != words) {
            std::printf("  the push block has %%zu words; the decoder takes %%zu:", given, words);
            for (size_t i = given; i < words; i++) std::printf(" %%s", names[i]);
            std::printf("%%s\n", given < words ? " never pushed" : "");
            return false;
        }
        for (size_t i = 0; i < words; i++)
            if (a.push[i] != push[i]) {
                std::printf("  level %%u: push word %%zu (%%s) is %%u, the Vulkan back end pushes %%u\n", level, i, names[i],
                            a.push[i], push[i]);
                ok = false;
            }
        ok = ok && a.level == level && a.offset == host->tex_level_offset(&x.d, level) && a.groups[0] == (tw + 7) / 8 &&
             a.groups[1] == (th + 7) / 8;
    }
    return ok;
}

int main() {
    // a 2D texture: 1024 x 1024 in 8 x 8 blocks, 11 levels
    {
        Tex x = texture(NVN_TEXTURE_TARGET_2D, 1024, 1024, 11, 1, 0);
        const uint64_t chain = host->chain(&x.d);
        check(astc_fits(x.d, x.L, x.levels, x.layers), "a 2D ASTC texture in block-linear storage is decoded on the GPU");
        runs.clear(), reads.clear();
        check(upload_astc(&x), "a 2D texture's upload is made");
        check(runs.size() == 1 && runs[0].layer0 == 0 && runs[0].layers == 1 && runs[0].bytes == chain,
              "a 2D texture is one run of its levels' bytes");
        check(runs.size() == 1 && pushed_as_vulkan(x, runs[0], chain),
              "each level's offset, groups and push block are the Vulkan back end's");
        check(reads.size() == 1 && reads[0].gpu == x.gpu && reads[0].n == chain && reads[0].held == x.L.size,
              "a 2D texture's storage is read from its start, as far as its levels go");
        // (an sRGB ASTC format and a linear one beside it: the decoder's sRGB mode as the Vulkan back end sets it)
        for (int format : {0x8D, 0x87, 0x94, 0x86, 0x79, 0x95}) {
            x.d.format = format;
            runs.clear(), reads.clear();
            const bool made = upload_astc(&x);
            const bool srgb = format >= 0x87 && format <= 0x94;
            check(made && runs.size() == 1 && pushed_as_vulkan(x, runs[0], chain) &&
                      runs[0].levels[0].push[sizeof runs[0].levels[0].push / sizeof(uint32_t) - 1] == (srgb ? 1u : 0u),
                  srgb ? "an sRGB ASTC format is decoded in the sRGB mode, as on the Vulkan back end"
                       : "a linear ASTC format is not decoded in the sRGB mode");
        }
    }
    // a 2D array: 1365 x 1365 in 8 x 8 blocks, 11 levels, 90 layers 64 KB apart past their levels
    {
        const Tex probe = texture(NVN_TEXTURE_TARGET_2D_ARRAY, 1365, 1365, 11, 90, 0);
        const uint64_t chain = host->chain(&probe.d);
        const uint64_t stride = (chain + 0x1FFFF) & ~0xFFFFull;
        Tex x = texture(NVN_TEXTURE_TARGET_2D_ARRAY, 1365, 1365, 11, 90, stride);
        check(astc_fits(x.d, x.L, x.levels, x.layers), "a 2D array is decoded on the GPU");
        runs.clear(), reads.clear();
        check(upload_astc(&x), "a 2D array's upload is made");
        uint32_t next = 0;
        bool in_order = runs.size() > 1, sized = true, pushed = true, read_right = reads.size() == runs.size();
        for (size_t i = 0; i < runs.size(); i++) {
            const Run& r = runs[i];
            in_order &= r.layer0 == next && r.layers > 0;
            next = r.layer0 + r.layers;
            sized &= r.bytes == (uint64_t)(r.layers - 1) * stride + chain && r.bytes <= kAstcRunBytes;
            sized &= i + 1 == runs.size() || r.bytes + stride > kAstcRunBytes;   // (each run as long as the decoder takes)
            pushed &= pushed_as_vulkan(x, r, stride);
            if (read_right)
                read_right &= reads[i].gpu == x.gpu + r.layer0 * stride && reads[i].n == r.bytes &&
                              reads[i].held == x.L.size - r.layer0 * stride;
        }
        check(in_order && next == 90, "an array's layers are decoded in runs, each layer once and in order");
        check(sized, "a run is its layers, a stride apart, to the last one's levels: 32 MB at most, and no shorter than needed");
        check(pushed, "an array's levels are pushed with the layers' stride");
        check(read_right, "each run is read from its first layer");
    }
    // a cube: 256 x 256 in 4 x 4 blocks, 9 levels, 6 faces
    {
        host->bw = host->bh = 4;
        const Tex probe = texture(NVN_TEXTURE_TARGET_CUBEMAP, 256, 256, 9, 6, 0);
        const uint64_t chain = host->chain(&probe.d);
        Tex x = texture(NVN_TEXTURE_TARGET_CUBEMAP, 256, 256, 9, 6, (chain + 511) & ~511ull);
        check(astc_fits(x.d, x.L, x.levels, x.layers), "a cube is decoded on the GPU");
        runs.clear(), reads.clear();
        check(upload_astc(&x) && runs.size() == 1 && runs[0].layers == 6, "a cube's 6 faces are one run");
    }
    // what astc_fits leaves to the CPU
    {
        Tex x = texture(NVN_TEXTURE_TARGET_2D, 512, 512, 10, 1, 0);
        x.d.linear = true;
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "a linear texture is decoded on the CPU");
        x = texture(NVN_TEXTURE_TARGET_3D, 64, 64, 1, 1, 0);
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "a 3D texture is decoded on the CPU");
        x = texture(NVN_TEXTURE_TARGET_2D, 512, 512, 10, 1, 0);
        host->odd_level = 3;
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "a level at an offset that is not a multiple of 16 is decoded on the CPU");
        host->odd_level = -1;
        x = texture(NVN_TEXTURE_TARGET_2D, 8192, 8192, 1, 1, 0);
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "a layer of more than 32 MB of levels is decoded on the CPU");
        x = texture(NVN_TEXTURE_TARGET_2D_ARRAY, 512, 512, 10, 4, 4096);
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "an array whose layers are closer than their levels is decoded on the CPU");
        host->bpb = 8;
        x = texture(NVN_TEXTURE_TARGET_2D, 512, 512, 10, 1, 0);
        check(!astc_fits(x.d, x.L, x.levels, x.layers), "a format of 8-byte blocks is not ASTC's: not the GPU's decoder's");
        host->bpb = 16;
    }
    // no room in the ring; a decoder that takes no views
    {
        Tex x = texture(NVN_TEXTURE_TARGET_2D, 256, 256, 9, 1, 0);
        runs.clear();
        ring_full = true;
        check(!upload_astc(&x) && runs.empty(), "with no room in the ring the upload is not made, and nothing is decoded");
        ring_full = false;
        decoder_refuses = true;
        check(!upload_astc(&x), "a decoder that takes no views fails the upload");
        decoder_refuses = false;
    }
    if (!fails) std::printf("ok: ASTC textures go to the GPU's decoder in runs of layers, pushed as the Vulkan back end pushes\n");
    return fails ? 1 : 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def output_view_problem(shader):
    """None when astc_decode views the level in the format the decoder's output image is declared in, else what differs"""
    m = re.search(r"layout\(binding = BINDING_OUTPUT_IMAGE, (\w+)\)", shader)
    if not m or m.group(1) not in OUTPUT_VIEW:
        return "the decoder's output image's format is not one this check knows (%s): put its view in OUTPUT_VIEW" % (
            m.group(1) if m else "none read")
    decode = block(DRAW.read_text(encoding="utf-8"), "bool astc_decode(")
    want = OUTPUT_VIEW[m.group(1)]
    got = re.search(r"\bo\.Format = (\w+);", decode)
    if not got or got.group(1) != want:
        return "astc_decode views the level as %s, but the decoder writes %s: view it as %s" % (
            got.group(1) if got else "nothing read", m.group(1), want)
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = TEXTURE.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    words, names = [], []
    start = "\nBEGIN_PUSH_CONSTANTS\n"   # (the block itself: the #define lines above it name it too)
    for line in between(SHADER.read_text(encoding="utf-8"), start, "END_PUSH_CONSTANTS")[len(start):].splitlines():
        if not line.strip():
            continue
        m = re.fullmatch(r"UNIFORM\(\d+\) (\w+) (\w+);", line.strip())
        if not m or m.group(1) not in WORDS:
            print("FAIL: %s's push block has a line this check does not read: %r" % (SHADER.name, line))
            return 1
        if m.group(2) not in VULKAN_PUSH or len(VULKAN_PUSH[m.group(2)]) != WORDS[m.group(1)]:
            print("FAIL: the decoder takes the push constant %s %s, which this check does not know: put what"
                  " gpu/vk/vk_texture.cpp upload_astc_gpu gives it in VULKAN_PUSH" % (m.group(1), m.group(2)))
            return 1
        words += VULKAN_PUSH[m.group(2)]
        names += [m.group(2)] * WORDS[m.group(1)]
    if not words:
        print("FAIL: no push constants read from %s" % SHADER.name)
        return 1
    problem = output_view_problem(SHADER.read_text(encoding="utf-8"))
    if problem:
        print("FAIL: " + problem)
        return 1
    code = HARNESS % {
        "push_words": ", ".join(words),
        "push_names": ", ".join('"%s"' % n for n in names),
        "astc_level": block(internal, "struct AstcLevel {"),
        "run_bytes": between(internal, "constexpr uint64_t kAstcRunBytes", ";"),
        "level_geo_struct": block(src, "struct LevelGeo {"),
        "level_geo": block(src, "LevelGeo level_geo("),
        "nvn_srgb": block(VK_TEXTURE.read_text(encoding="utf-8"), "bool astc_nvn_srgb(int nvn) {"),
        "astc_stride": block(src, "uint64_t astc_stride("),
        "astc_fits": block(src, "bool astc_fits("),
        "upload_astc": block(src, "bool upload_astc(Tex* x) {"),
    }
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-astc-gpu-") as temporary:
        folder = Path(temporary)
        (folder / "astc_gpu_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_astc_gpu_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                str(folder / "astc_gpu_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: upload_astc and astc_fits do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: an ASTC texture does not go to the GPU's decoder as it should")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
