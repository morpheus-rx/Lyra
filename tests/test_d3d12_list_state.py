"""The Direct3D 12 back end's draw state set again only when it changes (gpu/d3d12/d3d_draw.cpp; docs/d3d12.md section 4.3):
set_pso and set_topology record SetPipelineState and IASetPrimitiveTopology only when the open list has another one, and
the view cache (cached_view, raw_uav, cbv_at, null_srv, null_uav) makes a view once in a CPU-only heap and copies it where a
table wants it.

They are cut out of the source and compiled with stand-ins: a command list that records what is set on it, and a device
whose descriptors are kept by handle as what made them (the kind, the resource and the generation it was made in, the
description), copied as they are by CopyDescriptorsSimple. It checks:
  - the pipeline and the topology set once while the list has them, again after the list's send (flushes) and after
    list_state_lost, and each change set;
  - every view the cache gives is the view made in place would be: a storage buffer's (resource, first element, count) and a
    uniform buffer's (address, size), over 20,000 keys that take each other's slots; a view of a resource made again in the
    next list (the resource there may be another), made once a list while the key stays; a null view made once for good;
  - RX_D3D12_VIEW_CACHE=0: each view made in place, none copied.
Then broken variants must fail: the pipeline kept past the list's send, list_state_lost forgetting the pipeline or the
topology, a view of a resource kept for good, a slot taken as its key's without comparing the key, the storage view's or the
uniform view's key without its size.

    python -I -B tests/test_d3d12_list_state.py [--cxx clang++] [-v]
"""
import argparse
import concurrent.futures
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"

HARNESS = r'''
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

[[noreturn]] __attribute__((format(printf, 1, 2))) void fail(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    std::printf("FAIL: ");
    std::vprintf(fmt, a);
    std::printf("\n");
    va_end(a);
    std::fflush(stdout);
    std::exit(1);
}

// ---------------------------------------------------------------- D3D12: what the cut code uses of it
typedef unsigned int UINT;
typedef uint64_t UINT64;
typedef size_t SIZE_T;
typedef long HRESULT;
typedef uint64_t D3D12_GPU_VIRTUAL_ADDRESS;
struct D3D12_CPU_DESCRIPTOR_HANDLE { SIZE_T ptr; };
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_R32_TYPELESS = 39, DXGI_FORMAT_R32_FLOAT = 41,
                   DXGI_FORMAT_R32_UINT = 42 };
enum D3D12_SRV_DIMENSION { D3D12_SRV_DIMENSION_UNKNOWN, D3D12_SRV_DIMENSION_BUFFER, D3D12_SRV_DIMENSION_TEXTURE1D,
                           D3D12_SRV_DIMENSION_TEXTURE1DARRAY, D3D12_SRV_DIMENSION_TEXTURE2D, D3D12_SRV_DIMENSION_TEXTURE2DARRAY,
                           D3D12_SRV_DIMENSION_TEXTURE2DMS, D3D12_SRV_DIMENSION_TEXTURE2DMSARRAY, D3D12_SRV_DIMENSION_TEXTURE3D,
                           D3D12_SRV_DIMENSION_TEXTURECUBE, D3D12_SRV_DIMENSION_TEXTURECUBEARRAY };
enum D3D12_UAV_DIMENSION { D3D12_UAV_DIMENSION_UNKNOWN, D3D12_UAV_DIMENSION_BUFFER, D3D12_UAV_DIMENSION_TEXTURE1D,
                           D3D12_UAV_DIMENSION_TEXTURE1DARRAY, D3D12_UAV_DIMENSION_TEXTURE2D, D3D12_UAV_DIMENSION_TEXTURE2DARRAY,
                           D3D12_UAV_DIMENSION_TEXTURE3D = 8 };
enum D3D12_BUFFER_UAV_FLAGS { D3D12_BUFFER_UAV_FLAG_NONE = 0, D3D12_BUFFER_UAV_FLAG_RAW = 1 };
enum D3D12_DESCRIPTOR_HEAP_TYPE { D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER };
enum D3D12_DESCRIPTOR_HEAP_FLAGS { D3D12_DESCRIPTOR_HEAP_FLAG_NONE = 0 };
enum D3D_PRIMITIVE_TOPOLOGY { D3D_PRIMITIVE_TOPOLOGY_UNDEFINED = 0, D3D_PRIMITIVE_TOPOLOGY_POINTLIST = 1,
                              D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST = 4, D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP = 5 };
typedef D3D_PRIMITIVE_TOPOLOGY D3D12_PRIMITIVE_TOPOLOGY;
constexpr UINT D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING = 0x1688;
struct D3D12_DESCRIPTOR_HEAP_DESC { D3D12_DESCRIPTOR_HEAP_TYPE Type; UINT NumDescriptors; D3D12_DESCRIPTOR_HEAP_FLAGS Flags; UINT NodeMask; };
struct D3D12_CONSTANT_BUFFER_VIEW_DESC { D3D12_GPU_VIRTUAL_ADDRESS BufferLocation; UINT SizeInBytes; };
struct D3D12_BUFFER_UAV { UINT64 FirstElement; UINT NumElements; UINT StructureByteStride; UINT64 CounterOffsetInBytes; UINT Flags; };
struct D3D12_TEX_ARRAY { UINT MipSlice, FirstArraySlice, ArraySize, PlaneSlice; };
struct D3D12_TEX3D_UAV { UINT MipSlice, FirstWSlice, WSize; };
struct D3D12_UNORDERED_ACCESS_VIEW_DESC {
    DXGI_FORMAT Format;
    D3D12_UAV_DIMENSION ViewDimension;
    union {
        D3D12_BUFFER_UAV Buffer;
        D3D12_TEX_ARRAY Texture1DArray;
        D3D12_TEX_ARRAY Texture2DArray;
        D3D12_TEX3D_UAV Texture3D;
    };
};
struct D3D12_MIPS { UINT MostDetailedMip, MipLevels, FirstArraySlice, ArraySize, NumCubes; };
struct D3D12_SHADER_RESOURCE_VIEW_DESC {
    DXGI_FORMAT Format;
    D3D12_SRV_DIMENSION ViewDimension;
    UINT Shader4ComponentMapping;
    union {
        D3D12_MIPS Texture1D, Texture1DArray, Texture2D, Texture2DArray, Texture2DMSArray, Texture3D, TextureCube, TextureCubeArray;
    };
};

struct ID3D12PipelineState { int id; };
struct ID3D12Resource { int generation; };   // (a resource let go and another made at its address: a new generation)
struct ID3D12DescriptorHeap { SIZE_T start; };

// (each descriptor kept by its handle as what made it; a copy copies that)
std::map<SIZE_T, std::string> descriptors;
int64_t made = 0, copies = 0;
std::string view_name(const char* kind, const void* r, int generation, uint64_t x, uint64_t y, uint64_t z) {
    char b[160];
    std::snprintf(b, sizeof b, "%s %p g%d %llx %llx %llx", kind, r, generation, (unsigned long long)x, (unsigned long long)y,
                  (unsigned long long)z);
    return b;
}
struct Device {
    SIZE_T next_heap = 1ull << 40;
    HRESULT CreateDescriptorHeap(const D3D12_DESCRIPTOR_HEAP_DESC* d, ID3D12DescriptorHeap** out) {
        *out = new ID3D12DescriptorHeap{next_heap};
        next_heap += (SIZE_T)d->NumDescriptors * 64 + (1ull << 30);
        return 0;
    }
    void CreateConstantBufferView(const D3D12_CONSTANT_BUFFER_VIEW_DESC* c, D3D12_CPU_DESCRIPTOR_HANDLE at) {
        made++;
        descriptors[at.ptr] = view_name("cbv", nullptr, 0, c->BufferLocation, c->SizeInBytes, 0);
    }
    void CreateUnorderedAccessView(ID3D12Resource* r, ID3D12Resource*, const D3D12_UNORDERED_ACCESS_VIEW_DESC* u,
                                   D3D12_CPU_DESCRIPTOR_HANDLE at) {
        made++;
        if (!r)
            descriptors[at.ptr] = view_name("null uav", nullptr, 0, u->ViewDimension, u->Format, u->Buffer.Flags);
        else
            descriptors[at.ptr] = view_name("uav", r, r->generation, u->Buffer.FirstElement, u->Buffer.NumElements,
                                            (uint64_t)u->Format << 8 | u->Buffer.Flags);
    }
    void CreateShaderResourceView(ID3D12Resource* r, const D3D12_SHADER_RESOURCE_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE at) {
        made++;
        descriptors[at.ptr] = view_name("null srv", r, 0, d->ViewDimension, d->Format, d->Texture2D.MipLevels);
    }
    void CopyDescriptorsSimple(UINT n, D3D12_CPU_DESCRIPTOR_HANDLE to, D3D12_CPU_DESCRIPTOR_HANDLE from, D3D12_DESCRIPTOR_HEAP_TYPE) {
        if (n != 1) fail("CopyDescriptorsSimple of %u descriptors", n);
        const auto it = descriptors.find(from.ptr);
        if (it == descriptors.end()) fail("a copy from a slot nothing was made in");
        copies++;
        descriptors[to.ptr] = it->second;
    }
};
struct {
    Device* dev = new Device;
} dev;
// (gpu/d3d12/d3d_recorder.h's, with the recorder off: the view made at once)
void view_cbv(const D3D12_CONSTANT_BUFFER_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateConstantBufferView(d, h);
}
void view_uav(ID3D12Resource* r, ID3D12Resource* counter, const D3D12_UNORDERED_ACCESS_VIEW_DESC* d,
              D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateUnorderedAccessView(r, counter, d, h);
}
void view_srv(ID3D12Resource* r, const D3D12_SHADER_RESOURCE_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    dev.dev->CreateShaderResourceView(r, d, h);
}
void view_copy(UINT n, D3D12_CPU_DESCRIPTOR_HANDLE dst, D3D12_CPU_DESCRIPTOR_HANDLE src, D3D12_DESCRIPTOR_HEAP_TYPE t) {
    dev.dev->CopyDescriptorsSimple(n, dst, src, t);
}
template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    T** put() { return &p; }
};
#define IID_PPV_ARGS(pp) (pp)
bool device_ok(HRESULT hr, const char*) { return hr == 0; }
void name_object(void*, const char*, ...) {}
D3D12_CPU_DESCRIPTOR_HANDLE cpu_start(ID3D12DescriptorHeap* h) { return {h->start}; }
int env_int(const char* name, int otherwise) {
    const char* e = std::getenv(name);
    return e && *e ? std::atoi(e) : otherwise;
}

struct ID3D12GraphicsCommandList {
    std::vector<std::string> calls;
    void SetPipelineState(ID3D12PipelineState* p) { calls.push_back("pso " + std::to_string(p->id)); }
    void IASetPrimitiveTopology(D3D12_PRIMITIVE_TOPOLOGY t) { calls.push_back("topology " + std::to_string((int)t)); }
};

// ---------------------------------------------------------------- the list's state, as d3d_draw.cpp keeps it
uint64_t flushes = 0;
uint64_t heaps_set_at = ~0ull, graphics_root_at = ~0ull, compute_root_at = ~0ull, mesh_root_at = ~0ull;
UINT view_step = 64;
struct {
    uint64_t list = ~0ull;
} bound_targets;
@trackers@
@set_pso@
@set_topology@
void list_state_lost() @list_state_lost@

// ---------------------------------------------------------------- the view cache
@view_cache@
@null_srv_make@
@null_srv@
@null_uav@

// ---------------------------------------------------------------- the checks
#define CHECK(c, ...) \
    do {              \
        if (!(c)) fail(__VA_ARGS__); \
    } while (0)

SIZE_T ring = 1ull << 20;   // (the shader-visible ring's next slot: each view wanted goes to a slot of its own)
D3D12_CPU_DESCRIPTOR_HANDLE next_slot() { return {ring += 64}; }
// (what the view made in place would be)
std::string direct(const char* kind, ID3D12Resource* r, uint64_t x, uint64_t y, uint64_t z) {
    return view_name(kind, r, r ? r->generation : 0, x, y, z);
}

void check_pso() {
    ID3D12GraphicsCommandList l;
    ID3D12PipelineState a{1}, b{2};
    set_pso(&l, &a), set_pso(&l, &a), set_pso(&l, &b), set_pso(&l, &b), set_pso(&l, &a);
    set_topology(&l, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST), set_topology(&l, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    const std::vector<std::string> first = {"pso 1", "pso 2", "pso 1", "topology 4"};
    CHECK(l.calls == first, "one list: %zu calls, not set once a change (the pipeline 1, 1, 2, 2, 1; the topology twice)", l.calls.size());
    l.calls.clear();
    flushes++;   // (the list sent: the next one has none)
    set_pso(&l, &a), set_topology(&l, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    CHECK(l.calls.size() == 2, "the pipeline or the topology kept past the list's send (%zu calls)", l.calls.size());
    l.calls.clear();
    list_state_lost();   // (the menu or XeSS set their own)
    set_pso(&l, &a);
    CHECK(l.calls.size() == 1, "the pipeline kept past list_state_lost");
    set_topology(&l, D3D_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    CHECK(l.calls.size() == 2, "the topology kept past list_state_lost");
    set_topology(&l, D3D_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
    CHECK(l.calls.size() == 3 && l.calls.back() == "topology 5", "a new topology not set");
}

D3D12_UNORDERED_ACCESS_VIEW_DESC raw_desc(uint64_t first, UINT n) {
    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
    u.Format = DXGI_FORMAT_R32_TYPELESS;
    u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
    u.Buffer.FirstElement = first;
    u.Buffer.NumElements = n;
    u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
    return u;
}

void check_views(bool cached) {
    static ID3D12Resource pools[8];
    for (int i = 0; i < 8; i++) pools[i].generation = 1;
    // (1) storage views over many keys, each wanted twice in a list: every one the view made in place would be
    for (int round = 0; round < 2; round++) {
        flushes++;
        for (int k = 0; k < 20000; k++)
            for (int twice = 0; twice < 2; twice++) {
                ID3D12Resource* r = &pools[k % 8];
                const D3D12_UNORDERED_ACCESS_VIEW_DESC u = raw_desc((uint64_t)k * 64, 16 + k % 3);
                const D3D12_CPU_DESCRIPTOR_HANDLE at = next_slot();
                raw_uav(r, u, at);
                const std::string want = direct("uav", r, u.Buffer.FirstElement, u.Buffer.NumElements,
                                                (uint64_t)u.Format << 8 | u.Buffer.Flags);
                CHECK(descriptors[at.ptr] == want, "storage view %d (list %d) is not the one made in place: %s, not %s", k, round,
                      descriptors[at.ptr].c_str(), want.c_str());
            }
    }
    // (2) the same element of a buffer with another size; a uniform buffer's address with another size
    flushes++;
    const D3D12_CPU_DESCRIPTOR_HANDLE s1 = next_slot(), s2 = next_slot();
    raw_uav(&pools[0], raw_desc(4, 16), s1);
    raw_uav(&pools[0], raw_desc(4, 32), s2);
    CHECK(descriptors[s2.ptr] == direct("uav", &pools[0], 4, 32, (uint64_t)DXGI_FORMAT_R32_TYPELESS << 8 | 1),
          "a storage view of another size took the first one's: %s", descriptors[s2.ptr].c_str());
    const D3D12_CPU_DESCRIPTOR_HANDLE c1 = next_slot(), c2 = next_slot(), c3 = next_slot();
    cbv_at(0x10000, 256, c1);
    cbv_at(0x10000, 512, c2);
    cbv_at(0, 256, c3);
    CHECK(descriptors[c1.ptr] == direct("cbv", nullptr, 0x10000, 256, 0), "a uniform view: %s", descriptors[c1.ptr].c_str());
    CHECK(descriptors[c2.ptr] == direct("cbv", nullptr, 0x10000, 512, 0), "a uniform view of another size took the first one's: %s",
          descriptors[c2.ptr].c_str());
    CHECK(descriptors[c3.ptr] == direct("cbv", nullptr, 0, 0, 0), "a null uniform view has a size: %s", descriptors[c3.ptr].c_str());
    // (3) a view of a resource made once a list while its key stays, and made again in the next list: another resource there
    flushes++;
    int64_t m0 = made;
    for (int i = 0; i < 5; i++) raw_uav(&pools[1], raw_desc(1 << 20, 8), next_slot());
    CHECK(made - m0 == (cached ? 1 : 5), "five views of one key in a list: %lld made, not %d", (long long)(made - m0), cached ? 1 : 5);
    pools[1].generation = 2;   // (let go after the list's send, another made at its address)
    flushes++;
    const D3D12_CPU_DESCRIPTOR_HANDLE again = next_slot();
    raw_uav(&pools[1], raw_desc(1 << 20, 8), again);
    CHECK(descriptors[again.ptr] == direct("uav", &pools[1], 1 << 20, 8, (uint64_t)DXGI_FORMAT_R32_TYPELESS << 8 | 1),
          "a view of a resource kept past its list: %s", descriptors[again.ptr].c_str());
    // (4) null views: made once for good, the same in every list
    m0 = made;
    for (int list = 0; list < 3; list++) {
        flushes++;
        const D3D12_CPU_DESCRIPTOR_HANDLE a = next_slot(), b = next_slot(), c = next_slot();
        null_srv(a, D3D12_SRV_DIMENSION_TEXTURE2D, DXGI_FORMAT_R8G8B8A8_UNORM);
        null_uav(b, D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_TYPELESS, true);
        null_uav(c, D3D12_UAV_DIMENSION_TEXTURE2D, DXGI_FORMAT_R32_UINT, false);
        CHECK(descriptors[a.ptr] == direct("null srv", nullptr, D3D12_SRV_DIMENSION_TEXTURE2D, DXGI_FORMAT_R8G8B8A8_UNORM, 1),
              "a null SRV: %s", descriptors[a.ptr].c_str());
        CHECK(descriptors[b.ptr] == direct("null uav", nullptr, D3D12_UAV_DIMENSION_BUFFER, DXGI_FORMAT_R32_TYPELESS, 1),
              "a null raw UAV: %s", descriptors[b.ptr].c_str());
        CHECK(descriptors[c.ptr] == direct("null uav", nullptr, D3D12_UAV_DIMENSION_TEXTURE2D, DXGI_FORMAT_R32_UINT, 0),
              "a null typed UAV: %s", descriptors[c.ptr].c_str());
    }
    CHECK(made - m0 == (cached ? 3 : 9), "null views over three lists: %lld made, not %d", (long long)(made - m0), cached ? 3 : 9);
    if (!cached) CHECK(copies == 0, "RX_D3D12_VIEW_CACHE=0: %lld views copied", (long long)copies);
}

int main(int argc, char** argv) {
    const bool cached = argc < 2 || std::strcmp(argv[1], "off") != 0;
    check_pso();
    check_views(cached);
    std::printf("list state: the pipeline and topology set once a change; views %s: %lld made, %lld copied\n",
                cached ? "through the cache" : "made in place (RX_D3D12_VIEW_CACHE=0)", (long long)made, (long long)copies);
    return 0;
}
'''

BROKEN = [
    ("the pipeline kept past the list's send", "set_pso", "if (pso_at == flushes && pso_set == pso) {", "if (pso_set == pso) {"),
    ("list_state_lost forgetting the pipeline", "list_state_lost", "mesh_root_at = pso_at = topology_at = ~0ull;",
     "mesh_root_at = topology_at = ~0ull;"),
    ("list_state_lost forgetting the topology", "list_state_lost", "mesh_root_at = pso_at = topology_at = ~0ull;",
     "mesh_root_at = pso_at = ~0ull;"),
    ("a view of a resource kept for good", "view_cache", "e.list = for_good ? kKeptForGood : flushes;", "e.list = kKeptForGood;"),
    ("a slot taken as its key's without comparing the key", "view_cache",
     "if (!(e.k == key && (e.list == flushes || e.list == kKeptForGood))) {",
     "if (!(e.list == flushes || e.list == kKeptForGood)) {"),
    ("the storage view's key without its size", "view_cache", "const ViewKey k{1 | (uint64_t)u.Buffer.NumElements << 8,",
     "const ViewKey k{1,"),
    ("the uniform view's key without its size", "view_cache", "cached_view({2, c.BufferLocation, c.SizeInBytes}",
     "cached_view({2, c.BufferLocation, 0}"),
]


def cuts_of():
    draw = DRAW.read_text(encoding="utf-8")
    lost = block(draw, "void list_state_lost() {")
    return {
        "trackers": between(draw, "ID3D12PipelineState* pso_set = nullptr;", "uint64_t copied_at"),
        "set_pso": block(draw, "void set_pso(ID3D12GraphicsCommandList* l, ID3D12PipelineState* pso) {"),
        "set_topology": block(draw, "void set_topology(ID3D12GraphicsCommandList* l, D3D12_PRIMITIVE_TOPOLOGY t) {"),
        "list_state_lost": lost[lost.index("{"):],
        "view_cache": between(draw, "constexpr uint32_t kCachedViews", "void null_srv_make("),
        "null_srv_make": block(draw, "void null_srv_make("),
        "null_srv": block(draw, "void null_srv(D3D12_CPU_DESCRIPTOR_HANDLE at, D3D12_SRV_DIMENSION dim, DXGI_FORMAT f) {"),
        "null_uav": block(draw, "void null_uav(D3D12_CPU_DESCRIPTOR_HANDLE at, D3D12_UAV_DIMENSION dim, DXGI_FORMAT f, bool raw) {"),
    }


def edited(text, edit):
    """text with a broken variant's edit: None when the edit no longer applies"""
    old, new = edit
    return text.replace(old, new) if text.count(old) == 1 else None


def run(command, env=None, timeout=300):
    try:
        r = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 1, "timed out after %d s" % timeout
    return r.returncode, (r.stdout + r.stderr).strip()


def check(cxx, folder, cuts, name, modes=("on", "off")):
    """(what is wrong, the model's lines): a build error, the first failing check, or none"""
    source = folder / (name + ".cpp")
    source.write_text(re.sub(r"@(\w+)@", lambda m: cuts[m.group(1)], HARNESS), encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-Wno-unused-const-variable", "-Wno-unused-variable",
                   str(source), "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (llvm-mingw's runtime: a DLL off PATH)
    if rc:
        return "it does not build:\n" + out[:3000], ""
    lines = []
    for mode in modes:
        env = dict(os.environ)
        env.pop("RX_D3D12_VIEW_CACHE", None)
        if mode == "off":
            env["RX_D3D12_VIEW_CACHE"] = "0"
        rc, out = run([str(exe), mode], env=env)
        if rc:
            return (out[out.index("FAIL:"):][:1500] if "FAIL:" in out else "exit %d without failing a check: %s" % (rc, out[-1500:])), ""
        lines.append(out.splitlines()[-1] if out else "")
    return None, "; ".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="the model's counts and each broken variant's failure")
    args = p.parse_args()
    cuts = cuts_of()
    failed = []
    with tempfile.TemporaryDirectory(prefix="d3d12-list-state-") as temporary:
        folder = Path(temporary)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(len(BROKEN) + 1, os.cpu_count() or 4))) as pool:
            base = pool.submit(check, args.cxx, folder, cuts, "state")
            variants = []
            for i, (what, key, *edit) in enumerate(BROKEN):
                changed = edited(cuts[key], edit)
                if changed is None:
                    failed.append("the broken variant %r no longer applies (its text is not in the source once): update the test" % what)
                    continue
                variants.append((what, pool.submit(check, args.cxx, folder, dict(cuts, **{key: changed}), "broken%d" % i, ("on",))))
            problem, line = base.result()
            if problem:
                failed.append("the list state: " + problem)
            elif args.verbose:
                print(line)
            for what, future in variants:
                found, _ = future.result()
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found.startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found))
                elif not found.startswith("FAIL:"):
                    failed.append("the broken variant %r ended without failing a check: %s" % (what, found))
                elif args.verbose:
                    print("%s: %s" % (what, found.splitlines()[0][:300]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: the pipeline and topology are set once a change in a list, and every view the view cache gives is the view made "
          "in place; %d broken variants fail" % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
