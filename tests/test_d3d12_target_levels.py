"""The Direct3D 12 back end draws every level of a texture's chain of mips, also where a texture of the same shape but fewer
levels was drawn before (gpu/d3d12/d3d_texture.cpp: same, target_for, target_view, target_sampled; docs/d3d12.md section 8.8).

OoT's depth of field draws a chain of 3 levels of its half-size picture (960 x 540 R11G11B10F): level 0, then levels 1 and 2
through views of them, and its last pass samples the chain. Its storage is in a scratch heap, where a texture of the same
shape and format but 1 or 2 levels was drawn before. target_for found a render target by its storage's address, format,
size, depth and samples, not its levels: the texture of 3 levels took the target of 1, target_view left the draws into
levels 1 and 2 out ("a view of level 1 of a render target of 1 (960x540): what is drawn into it is left out"), and the far
parts of the picture, which read those levels, read what was never drawn there: the brown wall behind a shop's close-up of
an item, the dark sky between the Deku Tree meadow's leaves. The Vulkan back end keys its images by their levels as well
(gpu/vk/vk_texture.cpp, Key).

same, target_sampled, target_slices (with array_target and target_layers), target_for's lookup and its count of the levels,
and target_view are cut out of the source and run here on stand-ins for D3D12's views and heaps (no D3D12, no GPU, no game):
  - a texture of 3 levels at the storage of a target of 1 of its shape: a target of its own, of 3 levels; its levels 1 and 2
    drawn into, each through a view of that level of its resource, none left out; the texture of 1 level still takes its
    own target, and its level 1 is still left out; a texture of 0 levels takes the target of 1;
  - the same where a target of 2 levels was: level 2 of 3 drawn into;
  - asked again, each texture takes its own target: none made twice; a texture of more levels than its size has, its
    target the levels it has, asked again: the same target;
  - a sampled texture takes the target of its levels at its address, though one of other levels was used since; of levels
    no target there has, the newest of the others, as before; of two of its levels (a format of its family), the newest;
    one of another size, samples or family, or 3D where the target is not, none; the target taken stamped as used.
Broken variants (the levels not compared, as before; a texture of 0 levels not counted as 1, in the lookup or in the
sampling; the sampled texture's levels not preferred; of its levels, the oldest taken) must fail, once the program passes.

    python -I -B tests/test_d3d12_target_levels.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"

PROGRAM = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

// ---- NVN's (gpu/render/rx_nvn.h, gpu/render/nvn_api.h): what the cuts read
enum { NVN_TEXTURE_TARGET_1D = 0, NVN_TEXTURE_TARGET_2D = 1, NVN_TEXTURE_TARGET_3D = 2, NVN_TEXTURE_TARGET_1D_ARRAY = 3,
       NVN_TEXTURE_TARGET_2D_ARRAY = 4, NVN_TEXTURE_TARGET_2D_MULTISAMPLE = 5, NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY = 6,
       NVN_TEXTURE_TARGET_RECTANGLE = 7, NVN_TEXTURE_TARGET_CUBEMAP = 8, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY = 9 };
enum { NVN_FORMAT_R8 = 0x1, NVN_FORMAT_RGBA8 = 0x25, NVN_FORMAT_DEPTH32F = 0x34, NVN_FORMAT_RGBA8_SRGB = 0x38,
       NVN_FORMAT_R11G11B10F = 0x3f };
struct nvn_texdesc {
    int target, format, flags, samples;
    uint32_t width, height, depth, levels, stride;
};
struct nvn_texlayout {
    uint64_t size, layer_size;
    uint32_t align, layers, bpb;
    unsigned tileH, tileD;
};
struct nvn_tex {
    nvn_texdesc d;
    nvn_texlayout L;
    uint64_t gpu;
};
struct nvn_view {
    uint8_t set_levels : 1, set_layers : 1, set_format : 1, set_target : 1, set_swizzle : 1, pad0 : 3;
    uint8_t base_level, nlevels, target;
    uint16_t min_layer, nlayers;
    uint16_t format;
    uint8_t swz[4];
    uint8_t pad1[2];
};

// ---- D3D12's: the formats, views and heaps target_view makes and takes
typedef unsigned UINT;
typedef size_t SIZE_T;
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R11G11B10_FLOAT = 26, DXGI_FORMAT_R8G8B8A8_TYPELESS = 27,
                   DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB = 29, DXGI_FORMAT_R32_TYPELESS = 39,
                   DXGI_FORMAT_D32_FLOAT = 40, DXGI_FORMAT_R8_TYPELESS = 60, DXGI_FORMAT_R8_UNORM = 61 };
struct D3D12_CPU_DESCRIPTOR_HANDLE {
    SIZE_T ptr;
};
enum D3D12_RTV_DIMENSION { D3D12_RTV_DIMENSION_UNKNOWN, D3D12_RTV_DIMENSION_TEXTURE2D, D3D12_RTV_DIMENSION_TEXTURE2DMS,
                           D3D12_RTV_DIMENSION_TEXTURE2DARRAY, D3D12_RTV_DIMENSION_TEXTURE2DMSARRAY,
                           D3D12_RTV_DIMENSION_TEXTURE3D };
enum D3D12_DSV_DIMENSION { D3D12_DSV_DIMENSION_UNKNOWN, D3D12_DSV_DIMENSION_TEXTURE2D, D3D12_DSV_DIMENSION_TEXTURE2DMS,
                           D3D12_DSV_DIMENSION_TEXTURE2DARRAY, D3D12_DSV_DIMENSION_TEXTURE2DMSARRAY };
struct D3D12_RENDER_TARGET_VIEW_DESC {   // (its union's members side by side: each view reads its own)
    DXGI_FORMAT Format;
    D3D12_RTV_DIMENSION ViewDimension;
    struct { UINT MipSlice; } Texture2D;
    struct { UINT FirstArraySlice, ArraySize; } Texture2DMSArray;
    struct { UINT MipSlice, FirstArraySlice, ArraySize; } Texture2DArray;
    struct { UINT MipSlice, FirstWSlice, WSize; } Texture3D;
};
struct D3D12_DEPTH_STENCIL_VIEW_DESC {
    DXGI_FORMAT Format;
    D3D12_DSV_DIMENSION ViewDimension;
    struct { UINT MipSlice; } Texture2D;
    struct { UINT FirstArraySlice, ArraySize; } Texture2DMSArray;
    struct { UINT MipSlice, FirstArraySlice, ArraySize; } Texture2DArray;
};
struct ID3D12Resource {
    int unused = 0;
};
template <class T> struct Ref {
    std::unique_ptr<T> p;
    T* get() const { return p.get(); }
};
struct MadeView {   // (a view the device was asked for, by its handle)
    const ID3D12Resource* res;
    bool depth;
    D3D12_RENDER_TARGET_VIEW_DESC rv;
    D3D12_DEPTH_STENCIL_VIEW_DESC dv;
};
std::unordered_map<SIZE_T, MadeView> made_views;
struct Device {
    void CreateRenderTargetView(ID3D12Resource* r, const D3D12_RENDER_TARGET_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
        MadeView m{};
        m.res = r, m.depth = false, m.rv = *d;
        made_views[h.ptr] = m;
    }
    void CreateDepthStencilView(ID3D12Resource* r, const D3D12_DEPTH_STENCIL_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
        MadeView m{};
        m.res = r, m.depth = true, m.dv = *d;
        made_views[h.ptr] = m;
    }
};
struct {
    Device* dev;
    bool lost;
} dev = {new Device, false};
// (gpu/d3d12/d3d_recorder.h's, with the recorder off: the view made at once)
void view_rtv(ID3D12Resource* r, const D3D12_RENDER_TARGET_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateRenderTargetView(r, d, h);
}
void view_dsv(ID3D12Resource* r, const D3D12_DEPTH_STENCIL_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateDepthStencilView(r, d, h);
}
struct ViewHeap {   // (d3d_device.cpp's: a handle each, never given twice)
    SIZE_T first, next;
    bool alloc(D3D12_CPU_DESCRIPTOR_HANDLE* h) {
        h->ptr = first + next++;
        return true;
    }
};
ViewHeap rtv_heap = {0x10000, 1}, dsv_heap = {0x20000, 1};

int left_out = 0;   // (target_view's "left out" lines)
void logf(const char* fmt, ...) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (strstr(b, "left out")) left_out++;
    printf("  log: %s\n", b);
}
bool env_on(const char*) { return false; }
DXGI_FORMAT dxgi_format(int nvn_format, bool* depth, bool* stencil) {
    *depth = *stencil = false;
    switch (nvn_format) {
    case NVN_FORMAT_R8: return DXGI_FORMAT_R8_UNORM;
    case NVN_FORMAT_RGBA8: return DXGI_FORMAT_R8G8B8A8_UNORM;
    case NVN_FORMAT_RGBA8_SRGB: return DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
    case NVN_FORMAT_R11G11B10F: return DXGI_FORMAT_R11G11B10_FLOAT;
    case NVN_FORMAT_DEPTH32F: *depth = true; return DXGI_FORMAT_D32_FLOAT;
    default: return DXGI_FORMAT_UNKNOWN;
    }
}
DXGI_FORMAT family(DXGI_FORMAT f) {
    switch (f) {
    case DXGI_FORMAT_R8G8B8A8_UNORM:
    case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB: return DXGI_FORMAT_R8G8B8A8_TYPELESS;
    case DXGI_FORMAT_D32_FLOAT: return DXGI_FORMAT_R32_TYPELESS;
    case DXGI_FORMAT_R8_UNORM: return DXGI_FORMAT_R8_TYPELESS;
    default: return f;
    }
}

// ---- d3d_internal.h's: a render target, and an attachment of it
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool depth = false, stencil = false;
    Ref<ID3D12Resource> res;
    uint32_t levels = 1;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    uint64_t used = 0, size = 0, used_present = 0;
    std::vector<std::pair<uint64_t, D3D12_CPU_DESCRIPTOR_HANDLE>> views;
};
struct Attachment {
    Target* t = nullptr;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    uint32_t level = 0;
};

std::unordered_map<uint64_t, std::vector<std::unique_ptr<Target>>> targets;
uint64_t use_count = 0, targets_now = 0;
int made = 0;   // (the targets target_for made)

@SLICES@

@SAME@

@SAMPLED@

// (target_for: its own lookup, cut; then, for none found, a new target of the texture's description as it makes one, its
// levels counted as it counts them (cut), its resource and own view here stand-ins, put at its address)
@LOOKUP@    bool depth = false, stencil = false;
    const DXGI_FORMAT format = dxgi_format(t->d.format, &depth, &stencil);
    if (format == DXGI_FORMAT_UNKNOWN) return nullptr;
    auto x = std::make_unique<Target>();
    x->gpu = t->gpu, x->size = t->L.size, x->d = t->d, x->format = format, x->depth = depth, x->stencil = stencil;
    const bool volume = t->d.target == NVN_TEXTURE_TARGET_3D && !depth;
    const UINT samples = (UINT)std::max(t->d.samples, 1);
@LEVELS@    x->res.p = std::make_unique<ID3D12Resource>();
    if (!(depth ? dsv_heap : rtv_heap).alloc(&x->view)) return nullptr;
    x->used = ++use_count;
    x->used_present = targets_now;
    made++;
    auto& at = targets[t->gpu];
    at.push_back(std::move(x));
    return at.back().get();
}

@VIEW@

// ---- the checks
int failures = 0;
#define CHECK(c) do { if (!(c)) { printf("check failed, line %d: %s\n", __LINE__, #c); failures++; } } while (0)

nvn_tex tex(uint64_t gpu, int format, uint32_t w, uint32_t h, uint32_t levels, int target = NVN_TEXTURE_TARGET_2D,
            int samples = 0, uint32_t depth = 1) {
    nvn_tex t{};
    t.gpu = gpu;
    t.d.target = target, t.d.format = format, t.d.samples = samples;
    t.d.width = w, t.d.height = h, t.d.depth = depth, t.d.levels = levels;
    t.L.size = (uint64_t)w * h * 8;   // (its storage's bytes: the layout's, which the lookup does not read)
    return t;
}
/// A draw into level l of t, as NOP_SET_RT binds it: target_view(target_for(t), a view of that level)
Attachment draw_into(const nvn_tex& t, uint8_t l) {
    nvn_view v{};
    v.set_levels = 1, v.base_level = l, v.nlevels = 1;
    return target_view(target_for(&t), &v);
}
/// The level of x's resource the view a draws into was made of (-1: no such view of x's resource)
int view_level(const Attachment& a, const Target* x) {
    if (a.view.ptr == x->view.ptr) return 0;   // (the target's own: its whole first level)
    const auto it = made_views.find(a.view.ptr);
    if (it == made_views.end() || it->second.res != x->res.get() || it->second.depth ||
        it->second.rv.ViewDimension != D3D12_RTV_DIMENSION_TEXTURE2D)
        return -1;
    return (int)it->second.rv.Texture2D.MipSlice;
}

int main() {
    const DXGI_FORMAT r11 = family(DXGI_FORMAT_R11G11B10_FLOAT), rgba8 = family(DXGI_FORMAT_R8G8B8A8_UNORM);
    // (the shop's close-up: the depth of field's chain of 3 levels where a texture of 1 level of its shape was drawn)
    const uint64_t A = 0x100000000ull;
    const nvn_tex one = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 1), three = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 3);
    Target* t1 = target_for(&one);
    CHECK(t1 && t1->levels == 1 && made == 1);
    const Attachment a0 = draw_into(three, 0), a1 = draw_into(three, 1), a2 = draw_into(three, 2);
    Target* t3 = a0.t;
    CHECK(t3 && t3 != t1 && made == 2);   // (a target of its own)
    if (!t3 || t3 == t1) {
        printf("FAIL: the texture of 3 levels took the target of 1 at its storage\n");
        return 1;
    }
    CHECK(t3->levels == 3 && t3->d.levels == 3);
    CHECK(a1.t == t3 && a1.level == 1 && a2.t == t3 && a2.level == 2);   // (its levels 1 and 2 drawn into)
    CHECK(left_out == 0);
    CHECK(view_level(a0, t3) == 0 && view_level(a1, t3) == 1 && view_level(a2, t3) == 2);
    CHECK(a1.view.ptr != a2.view.ptr);
    CHECK(target_for(&one) == t1 && target_for(&three) == t3 && made == 2);   // (asked again: each its own)
    CHECK(!draw_into(one, 1).t && left_out == 1);   // (the texture of 1 level: still none of level 1)
    const nvn_tex zero = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 0);
    CHECK(target_for(&zero) == t1 && made == 2);   // (0 levels: 1)

    // (the meadow: a chain of 3 levels where a texture of 2 was drawn)
    const uint64_t B = 0x200000000ull;
    const nvn_tex two = tex(B, NVN_FORMAT_R11G11B10F, 960, 540, 2), three_b = tex(B, NVN_FORMAT_R11G11B10F, 960, 540, 3);
    Target* t2 = target_for(&two);
    CHECK(t2 && t2->levels == 2 && made == 3);
    const Attachment b2 = draw_into(three_b, 2);
    CHECK(b2.t && b2.t != t2 && b2.t->levels == 3 && b2.level == 2 && made == 4);
    if (b2.t) CHECK(view_level(b2, b2.t) == 2);
    const Attachment b1 = draw_into(two, 1);
    CHECK(b1.t == t2 && b1.level == 1 && view_level(b1, t2) == 1 && left_out == 1);

    // (more levels than its size has: the target the levels it has, the same one asked again)
    const uint64_t C = 0x300000000ull;
    const nvn_tex many = tex(C, NVN_FORMAT_R8, 960, 540, 12);
    Target* tm = target_for(&many);
    CHECK(tm && tm->levels == 10 && target_for(&many) == tm && made == 5);

    // (sampled: the target of its levels, though one of other levels was used since)
    target_for(&one);
    CHECK(target_sampled(&three, r11) == t3);
    target_for(&three);
    CHECK(target_sampled(&one, r11) == t1);
    CHECK(target_sampled(&zero, r11) == t1);   // (0 levels: 1)
    const nvn_tex five = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 5);
    CHECK(target_sampled(&five, r11) == t3);   // (levels none there has: the newest of the others)
    target_for(&one);
    CHECK(target_sampled(&five, r11) == t1);
    const nvn_tex half = tex(A, NVN_FORMAT_R11G11B10F, 480, 270, 3), ms = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 3,
                                                                                NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 4);
    const nvn_tex vol = tex(A, NVN_FORMAT_R11G11B10F, 960, 540, 3, NVN_TEXTURE_TARGET_3D, 0, 4);
    CHECK(!target_sampled(&half, r11) && !target_sampled(&ms, r11) && !target_sampled(&vol, r11) &&
          !target_sampled(&three, rgba8));
    // (two of its levels, of one family: the newest of them, not the newer one of other levels)
    const uint64_t E = 0x500000000ull;
    const nvn_tex u = tex(E, NVN_FORMAT_RGBA8, 256, 256, 1), s = tex(E, NVN_FORMAT_RGBA8_SRGB, 256, 256, 1),
                  u3 = tex(E, NVN_FORMAT_RGBA8, 256, 256, 3);
    Target* tu = target_for(&u);
    Target* ts = target_for(&s);
    Target* tu3 = target_for(&u3);
    CHECK(tu && ts && tu3 && tu != ts && tu3 != tu && tu3 != ts && made == 8);
    CHECK(target_sampled(&u, rgba8) == ts);
    target_for(&u);
    CHECK(target_sampled(&s, rgba8) == tu);
    CHECK(target_sampled(&u3, rgba8) == tu3);
    targets_now = 7;   // (a use: stamped)
    CHECK(target_sampled(&three, r11) == t3 && t3->used_present == 7);

    if (failures) {
        printf("FAIL: %d checks\n", failures);
        return 1;
    }
    printf("ok\n");
    return 0;
}
"""

# (what each is cut from, the text the fix has, what a broken variant has instead)
BROKEN = [
    ("the levels not compared, as before", "same", " && std::max(1u, a.levels) == std::max(1u, b.levels)", ""),
    ("a texture of 0 levels not counted as 1 in the lookup", "same", "std::max(1u, a.levels) == std::max(1u, b.levels)",
     "a.levels == b.levels"),
    ("the sampled texture's levels not preferred", "sampled", "const bool its_levels = std::max(1u, x->d.levels) == levels;",
     "const bool its_levels = levels > 0;"),
    ("a sampled texture of 0 levels not counted as 1", "sampled", "const uint32_t levels = std::max(1u, t->d.levels);",
     "const uint32_t levels = t->d.levels;"),
    ("of the sampled texture's levels, the oldest taken", "sampled", "its_levels == best_levels && x->used > best->used",
     "its_levels == best_levels && x->used < best->used"),
]


def cuts(texture):
    making = block(texture, "Target* target_for(const nvn_tex* t) {", where=TEXTURE)
    return {
        "slices": "\n".join(block(texture, m, where=TEXTURE) for m in (
            "bool array_target(int target) {", "uint32_t target_layers(const nvn_texdesc& d) {",
            "uint32_t target_slices(const nvn_texdesc& d) {")),
        "same": block(texture, "bool same(const nvn_texdesc& a, const nvn_texdesc& b) {", where=TEXTURE),
        "sampled": block(texture, "Target* target_sampled(const nvn_tex* t, DXGI_FORMAT fam) {", where=TEXTURE),
        "lookup": between(making, "Target* target_for(const nvn_tex* t) {\n", "    bool depth = false, stencil = false;\n",
                          where=TEXTURE),
        "levels": between(making, "    uint32_t full = 1;\n", "    rd.MipLevels = ", where=TEXTURE),
        "view": block(texture, "Attachment target_view(Target* t, const nvn_view* v) {", where=TEXTURE),
    }


def program(c):
    return (PROGRAM.replace("@SLICES@", c["slices"]).replace("@SAME@", c["same"]).replace("@SAMPLED@", c["sampled"])
            .replace("@LOOKUP@", c["lookup"]).replace("@LEVELS@", c["levels"]).replace("@VIEW@", c["view"]))


def run(cxx, c, tmp, name):
    """Build the program with these cuts and run it: (None when it does not build, else whether it passed; its output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(program(c), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    return r.returncode == 0, r.stdout + r.stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = parser.parse_args()
    c = cuts(TEXTURE.read_text(encoding="utf-8"))
    problems = []
    with tempfile.TemporaryDirectory(prefix="d3d12-target-levels-") as tmp:
        passed, out = run(args.cxx, c, tmp, "target_levels")
        print(out.strip())
        if passed is None:
            problems.append("the program does not build")
        elif not passed:
            problems.append("the program fails")
        else:   # (the variants check the checks: only once the program passes)
            for i, (what, part, old, new) in enumerate(BROKEN):
                if c[part].count(old) != 1:
                    problems.append("the broken variant %r no longer applies: update the test" % what)
                    continue
                broken = dict(c)
                broken[part] = c[part].replace(old, new)
                bpassed, bout = run(args.cxx, broken, tmp, "broken%d" % i)
                if bpassed is None:
                    problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
                elif bpassed:
                    problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: a texture's levels are drawn into where a texture of its shape but fewer levels was drawn, and a sampled "
              "texture takes the target of its levels; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
