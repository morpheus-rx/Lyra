"""The Direct3D 12 back end's texture views (gpu/d3d12/d3d_texture.cpp make_srv): an SRV made again for the same view of the
same render target or texture is copied from the one made before, and every view a draw takes holds what making it would.

A draw's textures are SRVs written into the shader-visible ring at each draw. Each was made there, 72.5 ns on the B580 where
copying one made before takes 5.9 (dxprobe views): in Castle Town's market, standing still, making them was 7 % of the replay
threads' time on the CPU. A render target or a texture keeps the SRVs made of it now, by the view each was made for, in a
CPU-only heap. make_srv and its store are cut out of the source and run here on a stand-in device whose descriptors remember
the resource and the description they were made of:
  - the same view of the same resource made again is copied, not made again, and holds the same SRV;
  - views that differ in format, component mapping, dimension, levels or layers are each made once and hold their own;
  - two resources' views are kept apart; a view whose dimension does not fit is refused each time and nothing is kept;
  - a view taken again after the ring of views went round is copied from the one kept, not from the ring;
  - more views of one resource than it keeps, and the heap gone round past a view kept, make it again, never an SRV of
    another view or resource.

    python -I -B tests/test_d3d12_srv_cache.py [--cxx clang++]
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
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"

HARNESS = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <vector>

// (the D3D12 parts the cut reaches, as d3d12.h names them)
typedef unsigned UINT;
typedef uint16_t UINT16;
typedef uint64_t UINT64;
typedef size_t SIZE_T;
typedef long HRESULT;
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R11G11B10_FLOAT = 26, DXGI_FORMAT_R8G8B8A8_UNORM = 28,
                   DXGI_FORMAT_R8G8B8A8_UNORM_SRGB = 29, DXGI_FORMAT_R32_FLOAT = 41, DXGI_FORMAT_R9G9B9E5_SHAREDEXP = 67 };
enum D3D12_SRV_DIMENSION { D3D12_SRV_DIMENSION_UNKNOWN = 0, D3D12_SRV_DIMENSION_BUFFER = 1, D3D12_SRV_DIMENSION_TEXTURE1D = 2,
                           D3D12_SRV_DIMENSION_TEXTURE1DARRAY = 3, D3D12_SRV_DIMENSION_TEXTURE2D = 4,
                           D3D12_SRV_DIMENSION_TEXTURE2DARRAY = 5, D3D12_SRV_DIMENSION_TEXTURE2DMS = 6,
                           D3D12_SRV_DIMENSION_TEXTURE2DMSARRAY = 7, D3D12_SRV_DIMENSION_TEXTURE3D = 8,
                           D3D12_SRV_DIMENSION_TEXTURECUBE = 9, D3D12_SRV_DIMENSION_TEXTURECUBEARRAY = 10 };
enum D3D12_RESOURCE_DIMENSION { D3D12_RESOURCE_DIMENSION_BUFFER = 1, D3D12_RESOURCE_DIMENSION_TEXTURE1D = 2,
                                D3D12_RESOURCE_DIMENSION_TEXTURE2D = 3, D3D12_RESOURCE_DIMENSION_TEXTURE3D = 4 };
enum D3D12_DESCRIPTOR_HEAP_TYPE { D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV = 0 };
enum D3D12_DESCRIPTOR_HEAP_FLAGS { D3D12_DESCRIPTOR_HEAP_FLAG_NONE = 0 };
struct D3D12_CPU_DESCRIPTOR_HANDLE { SIZE_T ptr; };
struct DXGI_SAMPLE_DESC { UINT Count, Quality; };
struct D3D12_RESOURCE_DESC {
    D3D12_RESOURCE_DIMENSION Dimension;
    UINT64 Width;
    UINT Height;
    UINT16 DepthOrArraySize, MipLevels;
    DXGI_FORMAT Format;
    DXGI_SAMPLE_DESC SampleDesc;
};
struct D3D12_SHADER_RESOURCE_VIEW_DESC {   // (a struct, not d3d12.h's union: the views compare whole)
    DXGI_FORMAT Format;
    D3D12_SRV_DIMENSION ViewDimension;
    UINT Shader4ComponentMapping;
    struct { UINT MostDetailedMip, MipLevels; } Texture1D, Texture2D, Texture3D, TextureCube;
    struct { UINT MostDetailedMip, MipLevels, FirstArraySlice, ArraySize; } Texture1DArray, Texture2DArray;
    struct { UINT FirstArraySlice, ArraySize; } Texture2DMSArray;
    struct { UINT MostDetailedMip, MipLevels, First2DArrayFace, NumCubes; } TextureCubeArray;
};
struct D3D12_DESCRIPTOR_HEAP_DESC { D3D12_DESCRIPTOR_HEAP_TYPE Type; UINT NumDescriptors; D3D12_DESCRIPTOR_HEAP_FLAGS Flags; UINT NodeMask; };
struct ID3D12Resource { D3D12_RESOURCE_DESC d; };
struct ID3D12DescriptorHeap { SIZE_T start; UINT n; };
template <class T> struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    T** put() { return &p; }
    explicit operator bool() const { return p != nullptr; }
};
#define IID_PPV_ARGS(pp) (pp)
typedef struct {
    uint8_t set_levels : 1, set_layers : 1, set_format : 1, set_target : 1, set_swizzle : 1, pad0 : 3;
    uint8_t base_level, nlevels, target; uint16_t min_layer, nlayers; uint16_t format; uint8_t swz[4]; uint8_t pad1[2];
} nvn_view;

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

// ---- the device: each descriptor slot remembers the resource and the description it was made of
struct Made {
    const ID3D12Resource* res = nullptr;
    D3D12_SHADER_RESOURCE_VIEW_DESC d{};
};
std::map<SIZE_T, Made> slots;
long creates = 0, copies = 0, heaps = 0;
constexpr SIZE_T kHeapStart = SIZE_T(1) << 40, kStep = 64;
struct Device {
    void CreateShaderResourceView(ID3D12Resource* res, const D3D12_SHADER_RESOURCE_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE at) {
        creates++;
        Made m;
        m.res = res, m.d = *d;
        slots[at.ptr] = m;
    }
    void CopyDescriptorsSimple(UINT n, D3D12_CPU_DESCRIPTOR_HANDLE to, D3D12_CPU_DESCRIPTOR_HANDLE from, D3D12_DESCRIPTOR_HEAP_TYPE) {
        copies++;
        CHECK(n == 1, "%%u descriptors copied at once", n);
        const auto it = slots.find(from.ptr);
        CHECK(it != slots.end(), "a copy from a slot nothing was made in");
        if (it != slots.end()) slots[to.ptr] = it->second;
    }
    HRESULT CreateDescriptorHeap(const D3D12_DESCRIPTOR_HEAP_DESC* d, ID3D12DescriptorHeap** out) {
        heaps++;
        CHECK(d->Type == D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV && d->Flags == D3D12_DESCRIPTOR_HEAP_FLAG_NONE,
              "the SRVs kept in a heap of type %%d, flags %%d (a CPU-only CBV, SRV and UAV heap)", (int)d->Type, (int)d->Flags);
        *out = new ID3D12DescriptorHeap{kHeapStart, d->NumDescriptors};
        return 0;
    }
    UINT GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE) { return (UINT)kStep; }
};
Device device_object;
struct {
    Device* dev = &device_object;
    bool lost = false;
} dev;
// (gpu/d3d12/d3d_recorder.h's, with the recorder off: the view made at once)
void view_srv(ID3D12Resource* r, const D3D12_SHADER_RESOURCE_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateShaderResourceView(r, d, h);
}
void view_copy(UINT n, D3D12_CPU_DESCRIPTOR_HANDLE dst, D3D12_CPU_DESCRIPTOR_HANDLE src, D3D12_DESCRIPTOR_HEAP_TYPE t) {
    dev.dev->CopyDescriptorsSimple(n, dst, src, t);
}
bool device_ok(HRESULT hr, const char*) { return hr >= 0; }
void name_object(ID3D12DescriptorHeap*, const char*, ...) {}
D3D12_CPU_DESCRIPTOR_HANDLE cpu_start(ID3D12DescriptorHeap* h) { return {h->start}; }
long descs = 0;
D3D12_RESOURCE_DESC desc_of(ID3D12Resource* r) {
    descs++;
    return r->d;
}

// ---- gpu/d3d12/d3d_internal.h and d3d_texture.cpp, cut
%(srv_cache)s
%(store)s
%(make_srv)s

// ---- the checks
#define MAKE(res, format, map, v, dim, at, kept) %(make_call)s
ID3D12Resource tex2d(uint16_t levels, uint16_t layers) {
    ID3D12Resource r{};
    r.d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    r.d.Width = 256, r.d.Height = 256;
    r.d.DepthOrArraySize = layers, r.d.MipLevels = levels;
    r.d.SampleDesc.Count = 1;
    return r;
}
// (the shader-visible ring's slots: each view a draw takes is written into the next, and the ring goes round, as the
// replay's views ring does: a view kept must not be read back from there)
constexpr SIZE_T kRingStart = 4096, kRingSlots = 256;
SIZE_T ring = 0;
D3D12_CPU_DESCRIPTOR_HANDLE next_at() { return {kRingStart + (ring++ %% kRingSlots) * kStep}; }
// What the view would hold made where it goes, as before (no store): the SRV it must hold
Made reference(ID3D12Resource* res, DXGI_FORMAT f, UINT map, const nvn_view* v, D3D12_SRV_DIMENSION dim, bool* ok) {
    const long c0 = creates, k0 = copies;
    const D3D12_CPU_DESCRIPTOR_HANDLE at{SIZE_T(1) << 50};
    slots.erase(at.ptr);
    *ok = MAKE(res, f, map, v, dim, at, nullptr);
    creates = c0, copies = k0;
    const auto it = slots.find(at.ptr);
    return it == slots.end() ? Made{} : it->second;
}
bool same(const Made& a, const Made& b) { return a.res == b.res && !std::memcmp(&a.d, &b.d, sizeof a.d); }
// A view a draw takes: made at a ring slot of its own, holding what the reference holds
bool take(ID3D12Resource* res, SrvCache* kept, DXGI_FORMAT f, UINT map, const nvn_view* v, D3D12_SRV_DIMENSION dim,
          const char* what) {
    bool want_ok = false;
    const Made want = reference(res, f, map, v, dim, &want_ok);
    const D3D12_CPU_DESCRIPTOR_HANDLE at = next_at();
    slots.erase(at.ptr);   // (what the ring's slot held before is not the view's)
    const bool ok = MAKE(res, f, map, v, dim, at, kept);
    CHECK(ok == want_ok, "%%s: make_srv answered %%d, made where it goes %%d", what, (int)ok, (int)want_ok);
    if (!ok) {
        CHECK(!slots.count(at.ptr), "%%s: refused, and still written", what);
        return false;
    }
    const auto it = slots.find(at.ptr);
    CHECK(it != slots.end() && same(it->second, want), "%%s: the view holds another SRV than the one made where it goes", what);
    return true;
}
nvn_view levels(uint8_t base, uint8_t n) {
    nvn_view v{};
    v.set_levels = 1, v.base_level = base, v.nlevels = n;
    return v;
}
nvn_view layers(uint16_t first, uint16_t n) {
    nvn_view v{};
    v.set_layers = 1, v.min_layer = first, v.nlayers = n;
    return v;
}
constexpr UINT kMap = 0x1688, kSwapped = 0x1062;   // (the identity mapping, and another)

void again() {
    ID3D12Resource r = tex2d(8, 1);
    SrvCache kept;
    const long c0 = creates;
    for (int i = 0; i < 10; i++) take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view again");
    CHECK(creates - c0 == 1, "the same view of a texture taken 10 times: %%ld SRVs made (one, then copies)", creates - c0);
}

void views_apart() {
    ID3D12Resource r = tex2d(8, 6), other = tex2d(8, 6);
    SrvCache kept, kept_other;
    const nvn_view lv = levels(2, 3), lv2 = levels(3, 3), lv3 = levels(2, 4), ly = layers(1, 2), ly2 = layers(1, 3), all{};
    const nvn_view last_level = levels(255, 255), last_layer = layers(65535, 65535);   // (the furthest a view can name)
    struct View { DXGI_FORMAT f; UINT map; const nvn_view* v; D3D12_SRV_DIMENSION dim; const char* what; };
    const View views[] = {
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "the whole texture"},
        {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "another format"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kSwapped, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "another mapping"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "an array view"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURECUBE, "a cube view"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &lv, D3D12_SRV_DIMENSION_TEXTURE2D, "levels 2 to 4"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &lv2, D3D12_SRV_DIMENSION_TEXTURE2D, "levels 3 to 5"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &lv3, D3D12_SRV_DIMENSION_TEXTURE2D, "levels 2 to 5"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &ly, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "layers 1 and 2"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &ly2, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "layers 1 to 3"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &all, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "a view that sets nothing"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &last_level, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "levels from the 255th"},
        {DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &last_layer, D3D12_SRV_DIMENSION_TEXTURE2DARRAY, "layers from the 65,535th"},
    };
    // (the SRVs they are: a view that sets nothing is the whole texture's, as no view is)
    std::vector<Made> distinct;
    for (const View& w : views) {
        bool ok = false;
        const Made m = reference(&r, w.f, w.map, w.v, w.dim, &ok);
        if (ok && std::none_of(distinct.begin(), distinct.end(), [&](const Made& x) { return same(x, m); })) distinct.push_back(m);
    }
    const int n = (int)distinct.size();
    CHECK(n == 12, "the check's 13 views are %%d SRVs (12)", n);
    const long c0 = creates;
    for (int round = 0; round < 3; round++)
        for (const View& w : views) {
            take(&r, &kept, w.f, w.map, w.v, w.dim, w.what);
            take(&other, &kept_other, w.f, w.map, w.v, w.dim, w.what);
        }
    CHECK(creates - c0 <= 2 * (n + 1), "13 views (%%d SRVs) of two textures, each taken 3 times: %%ld SRVs made (%%d, or %%d)", n,
          creates - c0, 2 * n, 2 * (n + 1));
}

void ring_round() {   // (a view kept, then the ring gone round with other views: taken again, it holds its own)
    ID3D12Resource r = tex2d(4, 1);
    SrvCache kept;
    take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view");
    std::vector<ID3D12Resource> others(300, tex2d(1, 1));
    std::vector<SrvCache> kept_others(others.size());
    for (size_t i = 0; i < others.size(); i++)
        take(&others[i], &kept_others[i], DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "another's view");
    const long c0 = creates;
    take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view taken after the ring went round");
    CHECK(creates == c0, "a view taken again after the ring went round: made again");
}

void refused() {
    ID3D12Resource r = tex2d(1, 1);
    SrvCache kept;
    for (int i = 0; i < 3; i++)
        CHECK(!take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE3D, "a 3D view of a 2D texture"),
              "a 3D view of a 2D texture: made");
    const long c0 = creates;
    take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a 2D view after refused ones");
    take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a 2D view after refused ones");
    CHECK(creates - c0 == 1, "a 2D view after refused 3D ones, taken twice: %%ld SRVs made", creates - c0);
}

void many_of_one() {   // (more views of one texture than it keeps: each still holds its own)
    ID3D12Resource r = tex2d(12, 1);
    SrvCache kept;
    std::vector<nvn_view> vs;
    for (uint8_t b = 0; b < 12; b++)
        for (uint8_t n = 1; n <= 3; n++) vs.push_back(levels(b, n));
    for (int round = 0; round < 3; round++)
        for (const nvn_view& v : vs) take(&r, &kept, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, &v, D3D12_SRV_DIMENSION_TEXTURE2D, "one of 36 views");
}

void round_the_heap() {   // (the store goes round: the views kept in the slots written again are made again)
    std::vector<ID3D12Resource> rs(70000, tex2d(1, 1));
    std::vector<SrvCache> kept(rs.size());
    for (size_t i = 0; i < 3; i++) take(&rs[i], &kept[i], DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view");
    for (size_t i = 3; i < rs.size(); i++) take(&rs[i], &kept[i], DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view");
    for (size_t i = 0; i < 3; i++)
        take(&rs[i], &kept[i], DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view kept before the heap went round");
}

void without() {   // (no store given: made where it goes)
    ID3D12Resource r = tex2d(1, 1);
    const long c0 = creates;
    for (int i = 0; i < 3; i++) take(&r, nullptr, DXGI_FORMAT_R8G8B8A8_UNORM, kMap, nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, "a view not kept");
    CHECK(creates - c0 == 3, "a view with nothing to keep it in, taken 3 times: %%ld SRVs made", creates - c0);
}
}  // namespace d3d

int main() {
    d3d::again();
    d3d::views_apart();
    d3d::refused();
    d3d::ring_round();
    d3d::many_of_one();
    d3d::round_the_heap();
    d3d::without();
    if (d3d::bad) return 1;
    printf("PASS: a view made again is copied from the one made before, and each holds the SRV made for it\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = TEXTURE.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    make = block(src, "bool make_srv(ID3D12Resource* res, DXGI_FORMAT format, UINT map, const nvn_view* v, D3D12_SRV_DIMENSION dim,")
    kept = "SrvCache* kept" in make
    if kept:
        consts = "\n".join(m.group(0) for m in re.finditer(r"constexpr (?:uint32_t|size_t) kSrvs\w+ = \d+;", src))
        store = consts + "\n" + block(src, "struct SrvStore {") + " srv_store;\n" + block(src, "bool srv_slot(D3D12_CPU_DESCRIPTOR_HANDLE* out) {")
        cache = block(internal, "struct SrvCache {") + ";"
        call = "make_srv(res, format, map, v, dim, at, kept)"
    else:   # (the commit before: no store, each view made where it goes)
        store = ""
        cache = "struct SrvCache {};"
        call = "((void)(kept), make_srv(res, format, map, v, dim, at))"
    code = HARNESS % {"srv_cache": cache, "store": store, "make_srv": make, "make_call": call}
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-srv-cache-") as temporary:
        folder = Path(temporary)
        (folder / "srv_cache_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_srv_cache_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", "-Wno-missing-field-initializers", str(folder / "srv_cache_test.cpp"), "-o", str(exe)]
               + static):
            print("FAIL: make_srv does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a texture view is made again for a view made before, or holds another SRV than the one made for it")
            return 1
    print("PASS: make_srv copies a view made before for the same view of the same resource, and each holds its own SRV")
    return 0


if __name__ == "__main__":
    sys.exit(main())
