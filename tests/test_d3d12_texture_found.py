"""The Direct3D 12 back end's sampled textures (gpu/d3d12/d3d_texture.cpp texture_srv): a texture a draw took before is
not looked up again in the render targets and the sampled textures while neither changed, and every draw gets the
texture or render target those hold for it.

Each draw looked each of its textures up in the render targets at its address (target_sampled) and in the sampled
textures by its key (sampled), though draws take the same textures over and over: standing still in Castle Town's market
those lookups took 4.9 % of the replay threads' time on the CPU, most of it waiting for memory.
  - texture_srv, target_sampled, key_of and the key's hash are cut out of the source and run here on stand-ins that count
    the lookups: 24 textures, each alone at its address, and 4 render targets, each the only one at its address, taken
    100 times each in turn, are looked up a tenth as often as taking each looks it up;
  - 30,000 takes of 64 textures at 24 addresses, with render targets made and let go there now and then, of their shape
    or another, one or two at an address, targets drawn into, textures let go, the CPU writing their storage and the
    GPU copying into them: after each, the view made is of what the maps hold for it (the newest render target of its
    shape at its address; else none when targets of another shape hold its storage and nothing wrote it since; else its
    texture), and a target taken is marked used at this present;
  - 40,000 textures, more than the table that keeps what was found has room for, taken twice: each gets its own;
  - render targets made (target_for) and let go (target_free) and textures let go (textures_frame) are the maps' only
    changes, and each makes what was found go (found_gen);
  - with RX_D3D12_MEMOS' bit 4 (texture_srv keeps what each texture id found, while the id's registration and found_gen
    stand): the 30,000 takes again by texture id, ids registered anew now and then, each take still getting what the maps
    hold; an id registered anew as another texture gets that one; two ids in one memo slot each get their own; an id's
    texture let go and made again gets the new one, the id at its version. The memo cut with its found_gen, its version or
    its id unchecked fails (found_gen's by that last case: the 30,000 takes catch it or not as the key's hash orders the
    maps).

    python -I -B tests/test_d3d12_texture_found.py [--cxx clang++]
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
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
TEXTURE_SRV = ("bool texture_srv(const nvn_tex* t, const nvn_view* v, D3D12_SRV_DIMENSION dim, D3D12_CPU_DESCRIPTOR_HANDLE at, "
               "int id,\n                 uint32_t version) {")
# (RX_D3D12_MEMOS: the memo's checks, each taken out in turn: the check must fail without it)
MEMO_BROKEN = [
    ("found_gen unchecked", "memo->gen == found_gen", "true"),
    ("registration's version unchecked", "memo->version == version", "true"),
    ("id unchecked", "memo->id == id", "true"),
]
CHANGES = [   # (the functions that change the maps, what each changes, and what makes what was found go)
    ("Target* target_for(const nvn_tex* t) {", "targets[", "a render target made"),
    ("void target_free(Target* y) {", "targets.erase(", "a render target let go"),
    ("void textures_frame(int64_t present) {", "sampled.erase(", "a texture let go"),
]

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <random>
#include <unordered_map>
#include <vector>

// (the D3D12 and NVN parts the cut reaches, as their headers name them)
typedef unsigned UINT;
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R16G16B16A16_TYPELESS = 9, DXGI_FORMAT_R16G16B16A16_FLOAT = 10,
                   DXGI_FORMAT_R11G11B10_FLOAT = 26, DXGI_FORMAT_R8G8B8A8_TYPELESS = 27, DXGI_FORMAT_R8G8B8A8_UNORM = 28,
                   DXGI_FORMAT_R9G9B9E5_SHAREDEXP = 67 };
enum D3D12_SRV_DIMENSION { D3D12_SRV_DIMENSION_TEXTURE2D = 4 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_DEPTH_READ = 0x20,
                             D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80 };
struct D3D12_CPU_DESCRIPTOR_HANDLE { size_t ptr; };
struct ID3D12Resource { long id; };
template <class T> struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
enum { NVN_TEXTURE_TARGET_2D = 1, NVN_TEXTURE_TARGET_3D = 2, NVN_TEXTURE_TARGET_2D_ARRAY = 5, NVN_TEXTURE_TARGET_RECTANGLE = 7,
       NVN_TEXTURE_TARGET_CUBEMAP = 8, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY = 9, NVN_TEXTURE_TARGET_BUFFER = 10 };
enum { NVN_FORMAT_RGBA8 = 0x25, NVN_FORMAT_RGBA16F = 0x30, NVN_FORMAT_R11G11B10F = 0x40, NVN_FORMAT_RGB9E5F = 0x41 };
struct nvn_texdesc {
    int target = NVN_TEXTURE_TARGET_2D, format = 0;
    uint32_t width = 0, height = 0, depth = 1, levels = 1;
    int samples = 1;
    uint32_t stride = 0;
};
struct nvn_texlayout {
    uint32_t layers = 1, tileH = 4, tileD = 0;
    uint64_t size = 0;
};
struct nvn_tex {
    uint64_t gpu = 0;
    nvn_texdesc d;
    nvn_texlayout L;
};
struct nvn_view {
    bool set_format = false;
    int format = 0;
};
bool nvn_tex_is_linear(const nvn_texdesc*) { return false; }
struct Host {
    uint32_t tex_linear_stride(const nvn_texdesc*) { return 0; }
} the_host, *host = &the_host;

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
void logf(const char*, ...) {}
struct Dev {
    bool lost = false;
} dev;
long st_refused = 0;

// ---- formats, views and states: what texture_srv calls of d3d_texture.cpp, as stand-ins
DXGI_FORMAT family(DXGI_FORMAT f) {
    switch (f) {
    case DXGI_FORMAT_R8G8B8A8_UNORM: case DXGI_FORMAT_R8G8B8A8_TYPELESS: return DXGI_FORMAT_R8G8B8A8_TYPELESS;
    case DXGI_FORMAT_R16G16B16A16_FLOAT: case DXGI_FORMAT_R16G16B16A16_TYPELESS: return DXGI_FORMAT_R16G16B16A16_TYPELESS;
    default: return f;
    }
}
struct SampleFormat {
    DXGI_FORMAT res = DXGI_FORMAT_UNKNOWN, view = DXGI_FORMAT_UNKNOWN;
    uint8_t widen = 0;   // (what key_of reads of the upload: none of these formats is widened or decoded)
    bool astc = false;
};
SampleFormat sample_format(int f) {
    SampleFormat s;
    s.view = f == NVN_FORMAT_RGBA8 ? DXGI_FORMAT_R8G8B8A8_UNORM : f == NVN_FORMAT_RGBA16F ? DXGI_FORMAT_R16G16B16A16_FLOAT
           : f == NVN_FORMAT_R11G11B10F ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_UNKNOWN;
    s.res = family(s.view);
    return s;
}
UINT mapping(const nvn_texdesc&, const nvn_view*, const SampleFormat&) { return 0x1688; }
void view_levels(uint32_t levels, const nvn_view*, uint32_t* first, uint32_t* count) { *first = 0, *count = levels; }
struct SrvCache {};
constexpr D3D12_RESOURCE_STATES kSampled = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
constexpr D3D12_RESOURCE_STATES kDepthSampled =
    (D3D12_RESOURCE_STATES)(D3D12_RESOURCE_STATE_DEPTH_READ | D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);

// ---- the render targets (d3d_internal.h's Target, what the cut reads of it) and the maps, counting their lookups
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    uint64_t used = 0, used_present = 0, upload_gen = 0;
    Ref<ID3D12Resource> res;
    uint32_t levels = 1;
    bool e5 = false, castable = false;
    SrvCache srvs;
};
Target* draw_depth = nullptr;
uint32_t draw_depth_level = 0;
bool draw_depth_sampled = false;
uint64_t targets_now = 0, use_count = 0, found_gen = 1;
template <class K, class V, class H = std::hash<K>>
struct Counted : std::unordered_map<K, V, H> {
    typedef std::unordered_map<K, V, H> Base;
    long lookups = 0;
    typename Base::iterator find(const K& k) { return lookups++, Base::find(k); }
    V& operator[](const K& k) { return lookups++, Base::operator[](k); }
};
Counted<uint64_t, std::vector<std::unique_ptr<Target>>> targets;
void target_refresh(Target*, const nvn_tex*, const SampleFormat&) {}
void target_level_state(Target*, uint32_t, uint32_t, D3D12_RESOURCE_STATES) {}
std::unordered_map<uint64_t, bool> cpu_wrote;   // (by address: what storage_written_since answers)
bool storage_written_since(uint64_t gpu, uint64_t, uint64_t) {
    const auto it = cpu_wrote.find(gpu);
    return it != cpu_wrote.end() && it->second;
}
const ID3D12Resource* given = nullptr;   // (what the last take made a view of; null: refused)
bool make_srv(ID3D12Resource* res, DXGI_FORMAT, UINT, const nvn_view*, D3D12_SRV_DIMENSION, D3D12_CPU_DESCRIPTOR_HANDLE, SrvCache*) {
    given = res;
    return true;
}
void refused(const char*, const nvn_tex*, D3D12_SRV_DIMENSION) { given = nullptr; }
// (no draw's colour targets noted here: the view as it is. tests/test_d3d12_colour_sampled.py runs the source's)
const nvn_view* colour_view(const Target*, const nvn_view* v, uint32_t, uint32_t*, nvn_view*) { return v; }

// ---- gpu/d3d12/d3d_texture.cpp, cut: the key and its hash
@@KEY@@;
@@KEY_HASH@@;

// ---- the sampled textures (d3d_texture.cpp's Tex, what the cut reads of it)
struct Tex {
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;
    uint64_t gpu_wrote = 0;
    SrvCache srvs;
};
Counted<Key, std::unique_ptr<Tex>, KeyHash> sampled;
std::atomic<int> memos_now{0};   // (d3d_draw.cpp's RX_D3D12_MEMOS: 4 texture_srv's memo by texture id)
@@FOUND@@
std::vector<std::unique_ptr<ID3D12Resource>> resources;
ID3D12Resource* new_resource() {
    resources.push_back(std::make_unique<ID3D12Resource>(ID3D12Resource{(long)resources.size()}));
    return resources.back().get();
}
Tex* tex_make(const nvn_tex*, const SampleFormat&, std::unique_ptr<Tex>& slot) {
    slot = std::make_unique<Tex>();
    slot->res.p = new_resource();
    return slot.get();
}
void tex_used(Tex*) {}
bool tex_refresh(Tex*) { return true; }
void transition(ID3D12Resource*, D3D12_RESOURCE_STATES& state, D3D12_RESOURCE_STATES to) { state = to; }

// ---- gpu/d3d12/d3d_texture.cpp, cut
@@KEY_OF@@
@@TARGET_SAMPLED@@
@@TEXTURE_SRV_DECL@@;   // (d3d_internal.h's, its defaults: texture_view gives the id and version, the RGB9E5 call neither)
@@TEXTURE_SRV@@

// ---- the checks
nvn_tex tex_at(uint64_t gpu, uint32_t w, uint32_t h, int format) {
    nvn_tex t;
    t.gpu = gpu, t.d.width = w, t.d.height = h, t.d.format = format, t.L.size = (uint64_t)w * h * 8;
    return t;
}
void take(const nvn_tex& t, int id = -1, uint32_t version = 0) {   // (an id: texture_view's, the memo asked)
    given = nullptr;
    texture_srv(&t, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, D3D12_CPU_DESCRIPTOR_HANDLE{0x1000}, id, version);
}
// (the maps' changes, each as the source makes it: what was found goes. Those let go are kept here, not freed: what was found
// of one, kept past it, then gives its resource, not freed memory)
std::vector<std::unique_ptr<Target>> gone_targets;
std::vector<std::unique_ptr<Tex>> gone_textures;
Target* make_target(const nvn_tex& t) {   // (target_for)
    auto x = std::make_unique<Target>();
    x->gpu = t.gpu, x->d = t.d, x->format = sample_format(t.d.format).view, x->used = ++use_count, x->res.p = new_resource();
    auto& at = targets.Base::operator[](t.gpu);
    at.push_back(std::move(x));
    found_gen++;
    return at.back().get();
}
void free_target(Target* y) {   // (target_free)
    const auto it = targets.Base::find(y->gpu);
    auto& at = it->second;
    for (auto& x : at)
        if (x.get() == y) gone_targets.push_back(std::move(x));
    at.erase(std::remove_if(at.begin(), at.end(), [](const std::unique_ptr<Target>& x) { return !x; }), at.end());
    if (at.empty()) targets.Base::erase(it);
    found_gen++;
}
void let_go(const Key& k) {   // (textures_frame)
    const auto it = sampled.Base::find(k);
    gone_textures.push_back(std::move(it->second));
    sampled.Base::erase(it);
    found_gen++;
}
// What a take of t gets, from the maps as they are: the newest render target at its address of its shape and family; else,
// with render targets of another shape there, none, unless the GPU copied into its texture since or the CPU wrote its storage;
// else its texture
const ID3D12Resource* expect(const nvn_tex& t, const Target** rt) {
    *rt = nullptr;
    const SampleFormat tf = sample_format(t.d.format);
    const auto it = targets.Base::find(t.gpu);
    const Target* best = nullptr;
    if (it != targets.Base::end())
        for (const auto& x : it->second)
            if (x->d.width == t.d.width && x->d.height == t.d.height && family(x->format) == tf.res && (!best || x->used > best->used))
                best = x.get();
    if (best) return *rt = best, best->res.get();
    const auto s = sampled.Base::find(key_of(&t, tf.res));
    if (it != targets.Base::end() && !it->second.empty()) {
        const Target* newest = nullptr;
        for (const auto& x : it->second)
            if (!newest || x->used > newest->used) newest = x.get();
        const bool copied = s != sampled.Base::end() && s->second && s->second->gpu_wrote > newest->used;
        if (!copied && !storage_written_since(t.gpu, t.L.size, newest->upload_gen)) return nullptr;
    }
    return s == sampled.Base::end() || !s->second ? nullptr : s->second->res.get();
}
void took(const char* what, long i, const nvn_tex& t) {
    const Target* rt = nullptr;
    const ID3D12Resource* want = expect(t, &rt);
    CHECK(given == want, "%s, take %ld (a %ux%u texture at %#llx): a view of resource %ld, the maps hold %ld for it", what, i,
          t.d.width, t.d.height, (unsigned long long)t.gpu, given ? given->id : -1L, want ? want->id : -1L);
    if (rt)
        CHECK(rt->used_present == targets_now, "%s, take %ld: the render target taken is not marked used at present %llu", what,
              i, (unsigned long long)targets_now);
}

void again() {   // (24 textures, each alone at its address, and 4 render targets, each alone at its own, taken 100 times each)
    std::vector<nvn_tex> ts;
    for (int i = 0; i < 24; i++) ts.push_back(tex_at(0x10000000ull + (uint64_t)i * 0x100000, 256, 256, NVN_FORMAT_RGBA8));
    for (int i = 0; i < 4; i++) {
        ts.push_back(tex_at(0x40000000ull + (uint64_t)i * 0x1000000, 1920, 1080, NVN_FORMAT_RGBA16F));
        make_target(ts.back());
    }
    const long l0 = targets.lookups + sampled.lookups;
    for (int round = 0; round < 100; round++)
        for (const nvn_tex& t : ts) take(t), took("28 textures taken 100 times each", round, t);
    const long n = targets.lookups + sampled.lookups - l0;
    const long each = 24 * 100 * 3 + 4 * 100;   // (target_sampled's, the other shapes' and sampled's lookups; a target's one)
    CHECK(n * 10 <= each, "28 textures taken 100 times each: looked up %ld times (looking each up at each take: %ld)", n, each);
    printf("28 textures taken 100 times each: looked up %ld times (at each take: %ld)\n", n, each);
}

void model(bool by_id) {   // (30,000 takes of 64 textures at 24 addresses, the maps changing now and then)
    std::mt19937 rng(9001);
    std::vector<uint32_t> versions(64, 1);   // (by_id: each texture's id is its index, registered anew now and then)
    const auto chance = [&](int per_mille) { return (int)(rng() % 1000) < per_mille; };
    std::vector<nvn_tex> ts;
    const uint32_t shapes[3][2] = {{256, 256}, {512, 512}, {1920, 1080}};
    for (int a = 0; a < 24; a++)
        for (int k = 0; k < 3; k++)
            if (ts.size() < 64)
                ts.push_back(tex_at(0x60000000ull + (uint64_t)a * 0x2000000, shapes[(a + k) % 3][0], shapes[(a + k) % 3][1],
                                    k == 2 ? NVN_FORMAT_RGBA16F : NVN_FORMAT_RGBA8));
    std::vector<Target*> made;
    int near = 0;
    for (long i = 0; i < 30000; i++) {
        if (chance(15)) made.push_back(make_target(ts[rng() % ts.size()]));   // (of a texture's shape at its address)
        if (chance(5)) {   // (of another shape there)
            nvn_tex o = ts[rng() % ts.size()];
            o.d.width = 640, o.d.height = 360;
            made.push_back(make_target(o));
        }
        if (chance(15) && !made.empty()) {
            const size_t j = rng() % made.size();
            free_target(made[j]);
            made.erase(made.begin() + (long)j);
        }
        if (chance(40) && !made.empty()) made[rng() % made.size()]->used = ++use_count;   // (drawn into)
        if (chance(10) && !sampled.empty()) {
            auto it = sampled.Base::begin();
            std::advance(it, (long)(rng() % sampled.size()));
            let_go(it->first);
        }
        if (chance(30)) cpu_wrote[ts[rng() % ts.size()].gpu] ^= true;
        if (chance(20) && !sampled.empty()) {   // (the GPU copied into one)
            auto it = sampled.Base::begin();
            std::advance(it, (long)(rng() % sampled.size()));
            if (it->second) it->second->gpu_wrote = ++use_count;
        }
        if (chance(30)) targets_now++;
        if (chance(100)) near = (int)(rng() % ts.size());
        if (by_id && chance(20)) versions[rng() % ts.size()]++;   // (registered anew, as it was)
        const size_t k = chance(800) ? (near + rng() % 6) % ts.size() : rng() % ts.size();
        const nvn_tex& t = ts[k];
        if (by_id) take(t, (int)k, versions[k]);
        else take(t);
        took(by_id ? "30,000 takes by texture id, the memo on" : "30,000 takes", i, t);
    }
}

void rebind() {   // (the memo: an id registered anew as another texture; two ids in one slot of the memo)
    // (each alone at an address of its own, past model's: kept by the memo, as tex_found keeps it)
    const nvn_tex a = tex_at(0x90000000ull, 256, 256, NVN_FORMAT_RGBA8), b = tex_at(0x91000000ull, 128, 128, NVN_FORMAT_RGBA16F);
    const nvn_tex c = tex_at(0x92000000ull, 64, 64, NVN_FORMAT_RGBA8);
    for (int round = 0; round < 3; round++) {
        take(a, 7, 1), took("id 7 as its first texture", round, a);
        take(b, 7, 2), took("id 7 registered anew as another texture", round, b);
        take(a, 7, 3), took("id 7 registered anew as the first again", round, a);
        take(c, 7 + 4096, 3), took("an id in id 7's slot of the memo, at its version", round, c);
        take(a, 7, 3), took("id 7 after an id in its slot", round, a);
    }
    // (an id's texture let go and made again: the id at its version gets the new one, what was found going with found_gen)
    const nvn_tex d = tex_at(0x93000000ull, 32, 32, NVN_FORMAT_RGBA8);
    for (int round = 0; round < 3; round++) {
        take(d, 9, 1), took("id 9", round, d);
        let_go(key_of(&d, sample_format(d.d.format).res));
        take(d, 9, 1), took("id 9 at its version, its texture let go and made again", round, d);
    }
}

void crowd() {   // (40,000 textures, more than the table keeps, taken twice: each gets its own)
    std::vector<nvn_tex> ts;
    for (int i = 0; i < 40000; i++) ts.push_back(tex_at(0x100000000ull + (uint64_t)i * 0x10000, 64 + i % 7 * 32, 64, NVN_FORMAT_RGBA8));
    for (int round = 0; round < 2; round++)
        for (size_t i = 0; i < ts.size(); i++) take(ts[i]), took("40,000 textures taken twice", (long)i, ts[i]);
}
}  // namespace d3d

int main() {
    d3d::again();
    d3d::model(false);
    d3d::crowd();
    d3d::memos_now = 4;
    d3d::model(true);
    d3d::rebind();
    if (d3d::bad) return 1;
    printf("PASS: a texture taken again is not looked up again, and each take gets what the maps hold for it\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def changes_tell(src):
    """The maps' changes: each in its function, the only one of its kind, and each makes what was found go"""
    ok = True
    for marker, change, what in CHANGES:
        if src.count(change) != 1:
            print("FAIL: d3d_texture.cpp has %d of %r (%s): one, in its function, makes what was found go" % (src.count(change), change,
                                                                                                           what))
            ok = False
            continue
        body = block(src, marker)
        if change not in body or "found_gen++" not in body:
            print("FAIL: %s (%s) does not make what texture_srv found go (found_gen)" % (marker.split("(")[0], what))
            ok = False
    for gone in ("targets.clear(", "sampled.clear("):
        if gone in src:
            print("FAIL: d3d_texture.cpp empties a map (%r) without telling what was found" % gone)
            ok = False
    return ok


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = TEXTURE.read_text(encoding="utf-8")
    found = between(src, "struct TexFound {", "uint64_t tex_bytes = 0;") if "struct TexFound {" in src else ""
    srv = block(src, TEXTURE_SRV)
    declared = between(INTERNAL.read_text(encoding="utf-8"), "bool texture_srv(", ";")

    def code_of(texture_srv):
        code = HARNESS
        for k, v in (("@@KEY@@", block(src, "struct Key {")), ("@@KEY_HASH@@", block(src, "struct KeyHash {")),
                     ("@@FOUND@@", found), ("@@KEY_OF@@", block(src, "Key key_of(const nvn_tex* t, DXGI_FORMAT fam) {")),
                     ("@@TARGET_SAMPLED@@", block(src, "Target* target_sampled(const nvn_tex* t, DXGI_FORMAT fam) {")),
                     ("@@TEXTURE_SRV_DECL@@", declared), ("@@TEXTURE_SRV@@", texture_srv)):
            code = code.replace(k, v)
        return code

    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-texture-found-") as temporary:
        folder = Path(temporary)

        def build(name, code, quiet=False):
            (folder / (name + ".cpp")).write_text(code, encoding="utf-8")
            exe = folder / (name + ".exe")
            command = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                       "-Wno-unused-parameter", "-Wno-missing-field-initializers", str(folder / (name + ".cpp")), "-o",
                       str(exe)] + static
            if quiet:
                return exe if subprocess.run(command, capture_output=True, timeout=300).returncode == 0 else None
            return exe if run(command) == 0 else None

        exe = build("texture_found_test", code_of(srv))
        if not exe:
            print("FAIL: texture_srv does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a texture taken again is looked up again, or a take gets another than the maps hold for it")
            return 1
        for k, (what, check, instead) in enumerate(MEMO_BROKEN):
            if srv.count(check) != 1:
                print("FAIL: texture_srv's memo has %d of %r (%s): one" % (srv.count(check), check, what))
                return 1
            broken = build("broken_%d" % k, code_of(srv.replace(check, instead)), quiet=True)
            if not broken:
                print("FAIL: texture_srv with its memo's %s does not build" % what)
                return 1
            if subprocess.run([str(broken)], capture_output=True, timeout=300).returncode == 0:
                print("FAIL: texture_srv's memo with its %s passes: the check does not catch it" % what)
                return 1
            print("ok: the memo with its %s fails" % what)
    if not changes_tell(src):
        return 1
    print("PASS: texture_srv keeps what it found while the maps stand, and each take gets what they hold for it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
