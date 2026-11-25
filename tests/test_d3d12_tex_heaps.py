"""The Direct3D 12 back end's heaps of sampled textures and their compaction (gpu/d3d12/d3d_texture.cpp: tex_place_res,
tex_place, heap_take, heap_give, tex_let_go, tex_heaps_trim, heaps_hold, tex_move, tex_compact; docs/d3d12.md section 8.7;
RX_D3D12_TEX_HEAPS).

Walking through Castle Town's market, a batch of ~30 new textures came every ~90 frames, each a committed resource: a kernel
allocation each, 10-15 ms more in those frames. Now a texture of 8 MB or less is placed in a heap of 64 MB. A texture let go
leaves its range free inside its heap, which the driver still counts: after the field's textures came in, 1.4-1.9 GB were
free inside 65 heaps and the process was past what the driver allows. The emptiest heap's textures are now moved into the
others' free ranges (a copy on the GPU), and the heap, empty, goes.

The heaps and the compaction are cut out of the source and run against a stand-in device and command list that check each
placement and copy as D3D12 would, and against the ranges and resources the GPU may still use (no game, no GPU):
  - a heap is 64 MB, for textures alone, not zeroed; a texture takes the first free range that holds it, 4 KB aligned where
    the device grants that (64 KB when it refuses, also when it refuses with no size), its bytes as the device gives them;
    a new heap only when none has room, in the slot of one that went; past 8 MB, none is placed;
  - a range let go comes back only once the GPU passed the timeline's next value (one value early: not), joined to the free
    ranges it touches: all let go, a heap is one free range again;
  - each present the heaps left empty go but the first; a heap holding a texture never goes;
  - a placement the device refuses gives its range back at once; a heap it refuses places nothing, and the next is asked
    not zeroed again; a runtime that refuses not zeroed is asked once, the heaps made zeroed from then on;
  - the compaction: once the heaps' free bytes, but a heap's worth, come to 256 MB (128 MB when pressed), the heap that holds
    the fewest bytes is emptied, never one whose textures do not all fit in the others (then none is looked at for 100
    presents); its textures go largest first into the fullest heaps' free ranges, 16 a present and 16 MB at most, never into a
    new heap; no new texture is placed in it; each moved one's new resource is the old one's copy (the old one a copy source
    in the same list), its views made again, COPY_DEST, and its old resource and range kept until the GPU passed the list;
    emptied, the heap goes (or stays as the spare); a move the device refuses, or with no list, leaves the texture as it was,
    gives the range back and stops the emptying;
  - 4,000 random makes, draws, lets go (of textures the GPU is past) and presents with the compaction, the GPU behind by a few
    values, now and then a placement refused or no list: after each, used is the textures' and dying ranges' bytes and adds
    up to the heap with the free ranges, which never touch; no texture's or dying range is free; each texture's resource is
    where its books say; no resource is released while a list the GPU has not finished uses it;
  - RX_D3D12_TEX_HEAPS: on unless =0; side 1 of HOS_AB=RX_D3D12_TEX_HEAPS=0 off; a host without ab_value not asked.
Broken variants (no join either side, a range back at once or a value early, the alignment not kept, used not counted, no
spare kept, a new heap each time, a refused placement keeping its range, 4 KB taken where refused, more than 8 MB placed,
not zeroed asked again of a runtime that refused it; a new texture in the heap being emptied, that heap kept being emptied
once empty, an old resource released at once, a heap's worth more counted, the fit tried on the heaps' own books or not at
all, the fullest heaps not first, the emptiest heap not first, no copy, the old views kept, the moved one not COPY_DEST, the
old one no copy source, a moved one let go before its copy, a refused move keeping its range or going on, no limit a
present, a look while stuck) must fail.
And read from the source: tex_make places a texture before it makes a committed one, keeping its heap, range, bytes and
alignment; ~Tex lets a placed texture's range go; tex_refresh always uploads a placed texture (its range holds what was there
before); textures_frame trims the heaps each present, compacts them each present and looks every 10, counts what the
compaction gives back out of the driver's count only while a heap's textures fit in the others, and lets a texture go only
once the GPU ran the copy that moved it; the heaps and the old resources are declared before sampled, so they outlive its
textures at the end.

    python -I -B tests/test_d3d12_tex_heaps.py [--cxx clang++]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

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
#include <deque>
#include <iterator>
#include <map>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace d3d {

int fails = 0;
#define CHECK(c) do { if (!(c)) { printf("check failed, line %d: %s\n", __LINE__, #c); fails++; } } while (0)
__attribute__((format(printf, 1, 2))) int fail_at(const char* fmt, ...) {   // (an expression: `return FAIL(...), value;`)
    if (++fails <= 30) {
        va_list a;
        va_start(a, fmt);
        printf("FAIL: ");
        vprintf(fmt, a);
        printf("\n");
        va_end(a);
    }
    return 0;
}
#define FAIL(...) fail_at(__VA_ARGS__)

// ---- D3D12's types, as the heaps use them
typedef int32_t HRESULT;
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
constexpr HRESULT S_OK = 0, E_INVALIDARG = -2147024809, E_OUTOFMEMORY = -2147024882;
enum D3D12_HEAP_TYPE { D3D12_HEAP_TYPE_DEFAULT = 1, D3D12_HEAP_TYPE_UPLOAD = 2 };
enum D3D12_HEAP_FLAGS { D3D12_HEAP_FLAG_NONE = 0, D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES = 0x44,
                        D3D12_HEAP_FLAG_CREATE_NOT_ZEROED = 0x1000 };
inline D3D12_HEAP_FLAGS operator|(D3D12_HEAP_FLAGS a, D3D12_HEAP_FLAGS b) { return (D3D12_HEAP_FLAGS)((int)a | (int)b); }
struct D3D12_HEAP_PROPERTIES {
    D3D12_HEAP_TYPE Type;
    int CPUPageProperty, MemoryPoolPreference;
    unsigned CreationNodeMask, VisibleNodeMask;
};
struct D3D12_HEAP_DESC {
    uint64_t SizeInBytes;
    D3D12_HEAP_PROPERTIES Properties;
    uint64_t Alignment;
    D3D12_HEAP_FLAGS Flags;
};
#define D3D12_DEFAULT_RESOURCE_PLACEMENT_ALIGNMENT ( 65536 )
#define D3D12_SMALL_RESOURCE_PLACEMENT_ALIGNMENT ( 4096 )
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE = 0x40,
                             D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80, D3D12_RESOURCE_STATE_COPY_DEST = 0x400,
                             D3D12_RESOURCE_STATE_COPY_SOURCE = 0x800 };
constexpr D3D12_RESOURCE_STATES kSampled = (D3D12_RESOURCE_STATES)0xc0;
struct D3D12_RESOURCE_DESC {   // (the stand-in device reads Width as the texture's bytes, MipLevels as how it answers: below)
    int Dimension;
    uint64_t Alignment, Width;
    unsigned Height;
    uint16_t DepthOrArraySize, MipLevels;
    int Format;
    int Flags;
};
bool same_desc(const D3D12_RESOURCE_DESC& a, const D3D12_RESOURCE_DESC& b) {
    return a.Dimension == b.Dimension && a.Alignment == b.Alignment && a.Width == b.Width && a.Height == b.Height &&
           a.DepthOrArraySize == b.DepthOrArraySize && a.MipLevels == b.MipLevels && a.Format == b.Format && a.Flags == b.Flags;
}
struct D3D12_RESOURCE_ALLOCATION_INFO {
    uint64_t SizeInBytes, Alignment;
};
struct D3D12_CLEAR_VALUE;
#define IID_PPV_ARGS(pp) (pp)

template <class T> struct Ref {   // (d3d_internal.h's: released when it goes, never copied)
    T* p = nullptr;
    Ref() = default;
    Ref(const Ref&) = delete;
    Ref& operator=(const Ref&) = delete;
    ~Ref() { reset(); }
    void reset() {
        if (p) p->Release(), p = nullptr;
    }
    T** put() {
        reset();
        return &p;
    }
    T* operator->() const { return p; }
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};

// ---- the stand-in device: heaps and placed resources counted, each placement checked as D3D12 checks it and against the
// ranges the GPU may still read
struct ID3D12Object {
    int refs = 1;
    virtual ~ID3D12Object() = default;
    void Release() {
        if (--refs == 0) delete this;
    }
};
int heaps_live = 0, heaps_created = 0, create_heap_calls = 0, resources_live = 0;
std::vector<D3D12_HEAP_DESC> heap_descs;   // (each CreateHeap asked)
bool old_runtime = false, refuse_heaps = false, refuse_placed = false;
uint64_t gpu_done();
struct ID3D12Heap : ID3D12Object {
    uint64_t size;
    explicit ID3D12Heap(uint64_t s) : size(s) { heaps_live++; }
    ~ID3D12Heap() override { heaps_live--; }
};
struct ID3D12Resource;
struct Placed {
    const ID3D12Resource* r;
    const ID3D12Heap* heap;
    uint64_t at, bytes;
};
std::vector<Placed> placed;   // (the live placed resources)
struct ID3D12Resource : ID3D12Object {   // (holds its heap, as D3D12's placed resources do)
    ID3D12Heap* heap;
    uint64_t at, bytes;
    D3D12_RESOURCE_DESC desc;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COPY_DEST;   // (as made: the stand-in barriers keep it)
    uint64_t gpu_until = 0;                    // (the timeline's value of the last list that reads or writes it)
    const ID3D12Resource* copied_from = nullptr;   // (the resource a copy wrote it from)
    ID3D12Resource(ID3D12Heap* h, uint64_t a, uint64_t n, const D3D12_RESOURCE_DESC& d) : heap(h), at(a), bytes(n), desc(d) {
        h->refs++, resources_live++;
        placed.push_back({this, h, at, bytes});
    }
    ~ID3D12Resource() override {
        if (gpu_until > gpu_done())
            FAIL("a resource released while a list the GPU has not finished uses it (its value %llu, the GPU at %llu)",
                 (unsigned long long)gpu_until, (unsigned long long)gpu_done());
        resources_live--;
        placed.erase(std::find_if(placed.begin(), placed.end(), [&](const Placed& p) { return p.r == this; }));
        heap->Release();
    }
};
struct ID3D12Fence : ID3D12Object {
    uint64_t completed = 0;
    uint64_t GetCompletedValue() { return completed; }
};
struct Dying {   // (the harness's own record: a range let go, not to be placed over before the GPU passed value)
    const ID3D12Heap* heap;
    uint64_t at, bytes, value;
};
std::vector<Dying> dying_model;

// (the device's answer, by MipLevels: 1, 4 KB granted to 64 KB of texels or less; 2, 4 KB refused with the default alignment
// given; 3, 4 KB refused with no size, as some answer. Without 4 KB asked: 64 KB, the bytes rounded up to it)
bool small_ok(const D3D12_RESOURCE_DESC& d) { return d.Width <= 65536 && d.MipLevels < 2; }
D3D12_RESOURCE_ALLOCATION_INFO info_for(const D3D12_RESOURCE_DESC& d) {
    if (d.Alignment == 4096) {
        if (small_ok(d)) return {(d.Width + 4095) / 4096 * 4096, 4096};
        if (d.MipLevels == 3) return {~0ull, 0};
    }
    return {(d.Width + 65535) / 65536 * 65536, 65536};
}
struct ID3D12Device : ID3D12Object {
    HRESULT CreateHeap(const D3D12_HEAP_DESC* d, ID3D12Heap** out) {
        create_heap_calls++;
        heap_descs.push_back(*d);
        if (refuse_heaps) return E_OUTOFMEMORY;
        if (old_runtime && (d->Flags & D3D12_HEAP_FLAG_CREATE_NOT_ZEROED)) return E_INVALIDARG;
        *out = new ID3D12Heap(d->SizeInBytes);
        heaps_created++;
        return S_OK;
    }
    D3D12_RESOURCE_ALLOCATION_INFO GetResourceAllocationInfo(unsigned, unsigned, const D3D12_RESOURCE_DESC* d) {
        return info_for(*d);
    }
    D3D12_RESOURCE_ALLOCATION_INFO* GetResourceAllocationInfo(D3D12_RESOURCE_ALLOCATION_INFO* out, unsigned, unsigned,
                                                              const D3D12_RESOURCE_DESC* d) {   // (MinGW's form)
        *out = info_for(*d);
        return out;
    }
    HRESULT CreatePlacedResource(ID3D12Heap* heap, uint64_t at, const D3D12_RESOURCE_DESC* d, D3D12_RESOURCE_STATES state,
                                 const D3D12_CLEAR_VALUE*, ID3D12Resource** out) {
        if (!heap) return FAIL("placed in no heap"), E_INVALIDARG;
        if (d->Alignment != 0 && !(d->Alignment == 4096 && small_ok(*d)))
            return FAIL("placed with an alignment of %llu the device did not grant", (unsigned long long)d->Alignment), E_INVALIDARG;
        const D3D12_RESOURCE_ALLOCATION_INFO ai = info_for(*d);
        if (at % ai.Alignment) FAIL("placed at %llu, not a multiple of %llu", (unsigned long long)at, (unsigned long long)ai.Alignment);
        if (at + ai.SizeInBytes > heap->size) FAIL("placed past its heap's end");
        if (state != D3D12_RESOURCE_STATE_COPY_DEST) FAIL("placed in a state other than COPY_DEST");
        for (const Placed& p : placed)
            if (p.heap == heap && at < p.at + p.bytes && p.at < at + ai.SizeInBytes)
                FAIL("placed at %llu over a live resource at %llu", (unsigned long long)at, (unsigned long long)p.at);
        for (const Dying& x : dying_model)
            if (x.heap == heap && x.value > gpu_done() && at < x.at + x.bytes && x.at < at + ai.SizeInBytes)
                FAIL("placed at %llu over a range let go that the GPU may still read (its value %llu, the GPU at %llu)",
                     (unsigned long long)at, (unsigned long long)x.value, (unsigned long long)gpu_done());
        if (refuse_placed) return E_OUTOFMEMORY;
        *out = new ID3D12Resource(heap, at, ai.SizeInBytes, *d);
        return S_OK;
    }
};
struct Device {
    Ref<ID3D12Device> dev;
    Ref<ID3D12Fence> fence;
    uint64_t signaled = 0;
} dev;
uint64_t gpu_done() { return dev.fence->completed; }

// ---- the replay's open list, as the compaction records on it: barriers and copies checked
struct ID3D12GraphicsCommandList {
    int copies = 0;
    void CopyResource(ID3D12Resource* dst, ID3D12Resource* src) {
        copies++;
        if (!dst || !src || dst == src) {
            FAIL("a copy of no resource, or into itself");
            return;
        }
        if (src->state != D3D12_RESOURCE_STATE_COPY_SOURCE) FAIL("a copy from a resource not in COPY_SOURCE (%#x)", (unsigned)src->state);
        if (dst->state != D3D12_RESOURCE_STATE_COPY_DEST) FAIL("a copy into a resource not in COPY_DEST (%#x)", (unsigned)dst->state);
        if (!same_desc(dst->desc, src->desc)) FAIL("a copy between resources of other descriptions");
        dst->copied_from = src;
        dst->gpu_until = src->gpu_until = dev.signaled + 1;
    }
} the_list;
bool no_list = false;   // (the device lost: no list opens)
ID3D12GraphicsCommandList* cmd() { return no_list ? nullptr : &the_list; }
int barriers = 0, lists_copied = 0;
void transition(ID3D12Resource* res, D3D12_RESOURCE_STATES& state, D3D12_RESOURCE_STATES to) {   // (d3d_texture.cpp's)
    if (!res || state == to) return;
    if (!cmd()) return;
    if (res->state != state) FAIL("a barrier from %#x, the resource in %#x", (unsigned)state, (unsigned)res->state);
    barriers++;
    res->state = to;
    state = to;
}
void list_copied() { lists_copied++; }
D3D12_RESOURCE_DESC desc_of(ID3D12Resource* r) { return r->desc; }

int device_fails = 0;
bool device_ok(HRESULT hr, const char*) {
    if (SUCCEEDED(hr)) return true;
    device_fails++;
    return false;
}
void logf(const char*, ...) {}
std::vector<std::string> names;
void name_object(ID3D12Object*, const char* fmt, ...) {
    char b[200];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    names.push_back(b);
}

// ---- the host: its A/B
struct MkwVkHost {
    uint32_t version;
    int (*ab_value)(const char* name, int normal);
};
int side = 0, ab_asked = 0;   // (HOS_AB=RX_D3D12_TEX_HEAPS=0: side 1 reads 0)
int ab_fn(const char* name, int normal) {
    ab_asked++;
    return !strcmp(name, "RX_D3D12_TEX_HEAPS") && side ? 0 : normal;
}
MkwVkHost the_host = {36, ab_fn};
const MkwVkHost* host = &the_host;
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}

namespace {
@heaps@

// ---- d3d_texture.cpp's Tex and sampled, as much of them as the compaction takes
struct SrvCache {
    std::vector<int> e;   // (the views made so far)
    uint32_t next = 0;
};
struct Tex {
    uint64_t gpu = 0;
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COPY_DEST;
    SrvCache srvs;
    int32_t heap = -1;
    uint64_t at = 0, span = 0, align = 0;
    uint64_t moved_at = 0;
    ~Tex() {
        if (heap >= 0) tex_let_go((uint32_t)heap, at, span);
    }
};
std::map<int, std::unique_ptr<Tex>> sampled;   // (by the harness's own number)
uint64_t tex_now = 0;

@compact@
}  // namespace

// ---- the harness: textures as tex_make places them, draws, and textures_frame's eviction (of those the GPU is past)
int next_id = 0;
D3D12_RESOURCE_DESC desc(uint64_t bytes, uint16_t answer = 1) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = 3, d.Width = bytes, d.Height = 1, d.DepthOrArraySize = 1, d.MipLevels = answer, d.Format = 28;
    return d;
}
Tex* make(uint64_t bytes, uint16_t answer = 1) {
    auto t = std::make_unique<Tex>();
    uint32_t heap = 99;
    uint64_t at = 99, span = 99, align = 99;
    if (!tex_place_res(desc(bytes, answer), t->res, &heap, &at, &span, &align)) {
        if (t->res) FAIL("a resource kept though tex_place_res said none was placed");
        return nullptr;
    }
    if (!t->res) return FAIL("tex_place_res placed no resource"), nullptr;
    if (tex_draining >= 0 && (int32_t)heap == tex_draining) FAIL("a new texture placed in heap %u, the one being emptied", heap);
    if (align != 4096 && align != 65536) FAIL("a texture placed %llu aligned", (unsigned long long)align);
    const int id = next_id++;
    t->gpu = 0x100000ull * (uint64_t)(id + 1);
    t->heap = (int32_t)heap, t->at = at, t->span = span, t->align = align;
    Tex* x = t.get();
    sampled[id] = std::move(t);
    return x;
}
bool gpu_past(const Tex* x) { return x->res->gpu_until <= gpu_done() && x->moved_at <= gpu_done(); }   // (the eviction's rule)
void let_go(Tex* x) {   // (~Tex: the range let go, then the resource)
    dying_model.push_back({tex_heaps[x->heap].heap.get(), x->at, x->span, dev.signaled + 1});
    for (auto it = sampled.begin(); it != sampled.end(); ++it)
        if (it->second.get() == x) {
            sampled.erase(it);
            return;
        }
    FAIL("let go of a texture not held");
}
std::vector<Tex*> in_heap(int32_t heap) {
    std::vector<Tex*> v;
    for (const auto& [id, x] : sampled)
        if (x->heap == heap) v.push_back(x.get());
    return v;
}
void let_go_heap(int32_t heap) {
    for (Tex* x : in_heap(heap)) let_go(x);
}
void draw(Tex* x) {   // (a draw samples it in the open list)
    transition(x->res.get(), x->state, kSampled);
    x->res->gpu_until = dev.signaled + 1;
}
void gpu_at(uint64_t signaled, uint64_t completed) { dev.signaled = signaled, dev.fence->completed = completed; }
void gpu_catch_up() { gpu_at(dev.signaled + 1, dev.signaled + 1); }   // (the open list sent, the GPU past it)
Tex* last_made() { return sampled.empty() ? nullptr : sampled.rbegin()->second.get(); }

// (whether any of [at, at + n) is in one of a heap's free ranges)
bool in_free(const TexRanges& h, uint64_t at, uint64_t n) {
    auto it = h.free.upper_bound(at);
    if (it != h.free.end() && it->first < at + n) return true;
    return it != h.free.begin() && std::prev(it)->first + std::prev(it)->second > at;
}

// (the heaps' books: used is the textures' and the dying ranges' bytes and makes the heap with the free ranges, which are sorted
// and apart; no texture's or dying range is free; each texture's resource is where its books say, of its bytes, aligned;
// tex_heaps_free their sum; the old resources kept are no texture's)
void check_heaps(const char* when) {
    uint64_t spare = 0;
    for (uint32_t i = 0; i < tex_heaps.size(); i++) {
        const TexHeap& h = tex_heaps[i];
        if (!h.heap) {
            if (!h.free.empty() || h.used) FAIL("%s: heap %u went but keeps its books", when, i);
            continue;
        }
        uint64_t free_bytes = 0, last_end = 0, held = 0;
        bool first = true;
        for (const auto& [at, n] : h.free) {
            if (!n) FAIL("%s: heap %u: an empty free range at %llu", when, i, (unsigned long long)at);
            if (!first && at <= last_end) FAIL("%s: heap %u: free ranges at %llu touch or overlap", when, i, (unsigned long long)at);
            if (at + n > kTexHeapBytes) FAIL("%s: heap %u: a free range past its end", when, i);
            free_bytes += n, last_end = at + n, first = false;
        }
        if (h.used + free_bytes != kTexHeapBytes)
            FAIL("%s: heap %u: used %llu and free %llu do not make the heap", when, i, (unsigned long long)h.used,
                 (unsigned long long)free_bytes);
        for (const auto& [id, x] : sampled)
            if (x->heap == (int32_t)i) held += x->span;
        for (const TexDying& d : tex_dying)
            if (d.heap == i) held += d.bytes;
        if (held != h.used)
            FAIL("%s: heap %u: used %llu, its textures and dying ranges %llu (a range taken by none)", when, i,
                 (unsigned long long)h.used, (unsigned long long)held);
        spare += kTexHeapBytes - h.used;
    }
    for (const auto& [id, x] : sampled) {
        if (x->heap < 0 || (size_t)x->heap >= tex_heaps.size() || !tex_heaps[x->heap].heap) {
            FAIL("%s: a texture's heap %d went", when, x->heap);
            continue;
        }
        const ID3D12Resource* r = x->res.get();
        if (!r || r->heap != tex_heaps[x->heap].heap.get() || r->at != x->at || r->bytes != x->span)
            FAIL("%s: a texture's resource is not where its books say (heap %d at %llu)", when, x->heap, (unsigned long long)x->at);
        if (!x->align || x->at % x->align) FAIL("%s: a texture at %llu, not %llu aligned", when, (unsigned long long)x->at,
                                                (unsigned long long)x->align);
        if (in_free(tex_heaps[x->heap], x->at, x->span))
            FAIL("%s: heap %d: a live texture's range at %llu is free", when, x->heap, (unsigned long long)x->at);
        for (const TexGrave& g : tex_graves)
            if (g.res.get() == r) FAIL("%s: a texture's resource is among the old ones kept", when);
    }
    for (const TexDying& d : tex_dying)
        if (d.heap < tex_heaps.size() && in_free(tex_heaps[d.heap], d.at, d.bytes))
            FAIL("%s: heap %u: a dying range at %llu is free", when, d.heap, (unsigned long long)d.at);
    if (tex_heaps_free() != spare) FAIL("%s: tex_heaps_free %llu, not %llu", when, (unsigned long long)tex_heaps_free(),
                                        (unsigned long long)spare);
}

constexpr uint64_t MB = 1ull << 20;

void scenarios() {
    // (the first texture: a heap of 64 MB made, for textures alone, not zeroed; 4 KB granted)
    Tex* a = make(16384);
    CHECK(a && a->heap == 0 && a->at == 0 && a->span == 16384 && a->align == 4096);
    CHECK(heaps_created == 1 && heap_descs.size() == 1 && heap_descs[0].SizeInBytes == 64 * MB &&
          heap_descs[0].Flags == (D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES | D3D12_HEAP_FLAG_CREATE_NOT_ZEROED) &&
          heap_descs[0].Alignment == 65536 && heap_descs[0].Properties.Type == D3D12_HEAP_TYPE_DEFAULT);
    CHECK(st_tex_placed == 1 && st_tex_heaps_made == 1 && names.size() == 1 && names[0] == "sampled textures' heap 0");
    // (past 64 KB: 64 KB aligned, its bytes rounded as the device gives them; small again: first fit, in the room before)
    Tex* b = make(100000);
    CHECK(b && b->heap == 0 && b->at == 65536 && b->span == 131072 && b->align == 65536);
    Tex* c = make(5000);
    CHECK(c && c->heap == 0 && c->at == 16384 && c->span == 8192);
    // (4 KB refused with the default alignment given, then refused with no size: asked again without, 64 KB)
    Tex* d = make(1000, 2);
    CHECK(d && d->heap == 0 && d->at == 196608 && d->span == 65536 && d->align == 65536);
    Tex* e = make(1000, 3);
    CHECK(e && e->heap == 0 && e->at == 262144 && e->span == 65536);
    // (past 8 MB: not placed, no heap made; 8 MB: placed)
    CHECK(!make(8 * MB + 1) && heaps_created == 1 && st_tex_placed == 5);
    Tex* f = make(8 * MB);
    CHECK(f && f->heap == 0 && f->at == 327680 && f->span == 8 * MB);
    check_heaps("the first textures");
    // (heap 0 filled: six more of 8 MB fit; the next in a new heap)
    int in0 = 0;
    Tex* g = nullptr;
    for (int i = 0; i < 8 && !(g && g->heap == 1); i++) {
        g = make(8 * MB);
        if (g && g->heap == 0) in0++;
    }
    CHECK(in0 == 6 && g && g->heap == 1 && g->at == 0 && heaps_created == 2 && tex_heaps.size() == 2);
    check_heaps("two heaps");
    // (a range let go comes back once the GPU passed the timeline's next value, not before)
    gpu_at(10, 9);
    let_go(f);
    Tex* h = make(8 * MB);
    CHECK(h && h->heap == 1 && h->at == 8 * MB);   // (f's range: the GPU may still read it)
    gpu_at(10, 10);
    Tex* i1 = make(8 * MB);
    CHECK(i1 && i1->heap == 1 && i1->at == 16 * MB);   // (still not: the list open when f went is sent with 11)
    gpu_at(11, 11);
    Tex* j = make(8 * MB);
    CHECK(j && j->heap == 0 && j->at == 327680);   // (back, and first fit)
    check_heaps("a range back");
    // (one value early is not enough, one past it is)
    gpu_at(20, 19);
    let_go(j);
    gpu_at(20, 20);
    Tex* k = make(8 * MB);
    CHECK(k && k->heap == 1 && k->at == 24 * MB);
    gpu_at(21, 21);
    Tex* l = make(8 * MB);
    CHECK(l && l->heap == 0 && l->at == 327680);
    check_heaps("the value's edge");
    // (all of heap 0 let go: one free range again, kept as the spare; all of heap 1 let go: it goes)
    let_go_heap(0);
    gpu_at(22, 22);
    tex_heaps_trim();
    CHECK(tex_heaps[0].heap && tex_heaps[0].used == 0 && tex_heaps[0].free.size() == 1 &&
          tex_heaps[0].free.begin()->first == 0 && tex_heaps[0].free.begin()->second == 64 * MB);
    CHECK(tex_heaps[1].heap && st_tex_heaps_gone == 0);
    let_go_heap(1);
    tex_heaps_trim();
    CHECK(tex_heaps[1].heap && st_tex_heaps_gone == 0);   // (its ranges not back yet: the GPU may still read them)
    gpu_at(23, 23);
    tex_heaps_trim();
    CHECK(tex_heaps[0].heap && !tex_heaps[1].heap && st_tex_heaps_gone == 1 && heaps_live == 1 && tex_dying.empty());
    check_heaps("emptied");
    // (heap 0 filled with eight of 8 MB; the ninth's heap takes the slot that went)
    for (int n = 0; n < 8; n++) {
        Tex* t = make(8 * MB);
        CHECK(t && t->heap == 0 && t->at == (uint64_t)n * 8 * MB);
    }
    Tex* m = make(8 * MB);
    CHECK(m && m->heap == 1 && m->at == 0 && tex_heaps.size() == 2 && heaps_created == 3);
    check_heaps("a slot taken again");
    // (a placement the device refuses: its range back at once)
    {
        const uint64_t used = tex_heaps[1].used;
        const std::map<uint64_t, uint64_t> free = tex_heaps[1].free;
        const int64_t placed_n = st_tex_placed;
        refuse_placed = true;
        CHECK(!make(16384));
        refuse_placed = false;
        CHECK(tex_heaps[1].used == used && tex_heaps[1].free == free && st_tex_placed == placed_n);
        check_heaps("a placement refused");
    }
    // (a heap the device refuses: nothing placed; the next heap asked not zeroed again, in the slot made for the refused one)
    for (int n = 0; n < 7; n++) CHECK(make(8 * MB) && last_made()->heap == 1);
    {
        const int64_t made = st_tex_heaps_made;
        refuse_heaps = true;
        CHECK(!make(8 * MB));
        refuse_heaps = false;
        CHECK(st_tex_heaps_made == made && heaps_created == 3);
        Tex* n = make(8 * MB);
        CHECK(n && n->heap == 2 && n->at == 0 && tex_heaps.size() == 3 && st_tex_heaps_made == made + 1);
        CHECK(heap_descs.back().Flags == (D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES | D3D12_HEAP_FLAG_CREATE_NOT_ZEROED));
        check_heaps("a heap refused");
    }
}

// (one present of the compaction: tex_now counted, every 10th a look; what it did counted)
int chosen = 0, none_fit = 0, stopped = 0;
void present(bool pressed) {
    tex_now++;
    tex_heaps_trim();
    const int32_t was = tex_draining;
    const bool was_stuck = tex_compact_stuck;
    const bool left = was >= 0 && !in_heap(was).empty();
    tex_compact(tex_now % 10 == 0, pressed);
    if (was < 0 && tex_draining >= 0) chosen++;
    if (!was_stuck && tex_compact_stuck) none_fit++;
    if (left && tex_draining < 0 && !in_heap(was).empty()) stopped++;
}

void compaction() {
    gpu_at(1, 1);
    // (eight heaps of eight textures of 8 MB; heaps 1-6 let go of all but their first: 56 MB free in each, 272 MB returnable)
    std::vector<std::vector<Tex*>> t(8);
    for (int n = 0; n < 64; n++) {
        Tex* x = make(8 * MB);
        CHECK(x && x->heap == n / 8 && x->at == (uint64_t)(n % 8) * 8 * MB);
        if (x) t[x->heap].push_back(x);
    }
    for (int h = 1; h <= 6; h++)
        for (int n = 1; n < 8; n++) let_go(t[h][n]);
    gpu_catch_up();
    tex_heaps_trim();
    check_heaps("compaction: the heaps let go of");
    CHECK(tex_heaps_returnable() == 272 * MB && tex_draining == -1);
    // (no look before the 10th present; at it the emptiest heap, the first of six that hold 8 MB, is chosen: its texture is
    // to go to the fullest heaps first)
    tex_now = 0;
    for (int p = 0; p < 9; p++) present(false);
    CHECK(tex_draining == -1);
    present(false);
    CHECK(tex_draining == 1 && !tex_compact_stuck);
    CHECK((tex_drain_order == std::vector<uint32_t>{0, 7, 2, 3, 4, 5, 6}));
    // (a new texture is not placed in it: in the next heap with room)
    Tex* n1 = make(8 * MB);
    CHECK(n1 && n1->heap == 2 && n1->at == 8 * MB);
    // (its texture moved: into heap 2, past the new one; a copy of it, the old one its copy source; its views made again)
    Tex* x = t[1][0];
    draw(x);
    x->srvs.e = {1, 2}, x->srvs.next = 1;
    ID3D12Resource* old = x->res.get();
    const int copies = the_list.copies, lives = resources_live, made = (int)st_tex_heaps_made;
    present(false);
    CHECK(x->heap == 2 && x->at == 16 * MB && x->span == 8 * MB && x->res.get() != old);
    CHECK(x->res && x->res->copied_from == old && old->state == D3D12_RESOURCE_STATE_COPY_SOURCE && the_list.copies == copies + 1);
    CHECK(x->state == D3D12_RESOURCE_STATE_COPY_DEST && x->srvs.e.empty() && x->srvs.next == 0);
    CHECK(x->moved_at == dev.signaled + 1 && !gpu_past(x));
    CHECK(st_tex_moved == 1 && st_tex_moved_bytes == (int64_t)(8 * MB) && st_tex_drained == 1 && st_tex_heaps_made == made);
    CHECK(resources_live == lives + 1 && tex_graves.size() == 1 && tex_graves.front().res.get() == old);   // (the old one kept)
    CHECK(tex_draining == 1 && tex_heaps[1].used == 8 * MB);   // (its range dying: the GPU may still read it)
    check_heaps("compaction: a texture moved");
    present(false);   // (nothing more to move; the GPU not past the copy: all kept)
    CHECK(the_list.copies == copies + 1 && tex_draining == 1 && tex_graves.size() == 1);
    draw(x);   // (the next draw takes the new one from COPY_DEST)
    CHECK(x->state == kSampled && x->res->state == kSampled);
    // (the GPU past the copy: the old one released, its range back, the heap empty and no longer emptied; kept as the spare)
    gpu_catch_up();
    const int64_t gone = st_tex_heaps_gone;
    present(false);
    CHECK(tex_graves.empty() && resources_live == lives && tex_draining == -1);
    CHECK(tex_heaps[1].heap && tex_heaps[1].used == 0 && st_tex_heaps_gone == gone);
    check_heaps("compaction: a heap emptied");
    // (200 MB returnable: under 256 no look chooses a heap; pressed, from 128, one does: of 3-6 the first; its texture into
    // heap 2 again, the fullest after 0 and 7, which are full)
    CHECK(tex_heaps_returnable() == 200 * MB);
    while (tex_now % 10) present(false);
    CHECK(tex_draining == -1 && !tex_compact_stuck);
    for (int p = 0; p < 10; p++) present(true);
    CHECK(tex_draining == 3);
    CHECK((tex_drain_order == std::vector<uint32_t>{0, 7, 2, 4, 5, 6}));
    present(true);
    CHECK(t[3][0]->heap == 2 && t[3][0]->at == 24 * MB && st_tex_moved == 2 && st_tex_drained == 2);
    // (emptied, with heap 1 the spare already: it goes)
    gpu_catch_up();
    present(true);
    CHECK(!tex_heaps[3].heap && st_tex_heaps_gone == gone + 1 && tex_draining == -1 && tex_heaps[1].heap);
    check_heaps("compaction: a heap gone");
    // (a move the device refuses: the texture as it was, its range back, and the heap no longer emptied)
    tex_draining = 4;
    {
        std::vector<std::pair<uint64_t, uint64_t>> need{{8 * MB, 65536}};
        CHECK(heaps_hold(4, need, tex_drain_order));
    }
    Tex* y = t[4][0];
    ID3D12Resource* yres = y->res.get();
    refuse_placed = true;
    present(false);
    refuse_placed = false;
    CHECK(tex_draining == -1 && y->heap == 4 && y->at == 0 && y->res.get() == yres && st_tex_moved == 2);
    check_heaps("compaction: a move refused");
    // (no list: the same)
    tex_draining = 4;
    no_list = true;
    present(false);
    no_list = false;
    CHECK(tex_draining == -1 && y->heap == 4 && y->res.get() == yres && yres->state == D3D12_RESOURCE_STATE_COPY_DEST);
    check_heaps("compaction: no list");
    gpu_catch_up();
    while (!sampled.empty()) let_go(sampled.begin()->second.get());
    gpu_catch_up();
    tex_heaps_trim();
    CHECK(resources_live == 0 && tex_graves.empty());
}

void limits() {   // (16 MB and 16 textures a present at most)
    gpu_at(1, 1);
    std::vector<Tex*> small, big;
    for (int n = 0; n < 40; n++) small.push_back(make(512 * 1024));   // (heap 0, 20 MB)
    for (int n = 0; n < 8; n++) big.push_back(make(8 * MB));          // (five in heap 0, three in heap 1)
    CHECK(small.size() == 40 && small[39] && small[39]->heap == 0 && small[39]->at == 39 * 512 * 1024);
    CHECK(big[4]->heap == 0 && big[5]->heap == 1 && big[7]->heap == 1 && big[7]->at == 16 * MB);
    for (int n = 0; n < 5; n++) let_go(big[n]);
    gpu_catch_up();
    tex_heaps_trim();
    // (heap 1's three of 8 MB: two a present, then one)
    {
        std::vector<std::pair<uint64_t, uint64_t>> need{{8 * MB, 65536}, {8 * MB, 65536}, {8 * MB, 65536}};
        CHECK(heaps_hold(1, need, tex_drain_order) && (tex_drain_order == std::vector<uint32_t>{0}));
    }
    tex_draining = 1;
    tex_now = 1;
    present(false);
    CHECK(st_tex_moved == 2 && st_tex_drained == 0);
    present(false);
    CHECK(st_tex_moved == 3 && st_tex_drained == 1 && big[5]->heap == 0 && big[6]->heap == 0 && big[7]->heap == 0);
    gpu_catch_up();
    present(false);
    CHECK(tex_draining == -1 && tex_heaps[1].heap && !tex_heaps[1].used);   // (the spare)
    check_heaps("limits: 16 MB a present");
    // (heap 0's 43: the three of 8 MB, then 16 a present: 2, 16, 16, 9)
    tex_draining = 0;
    Tex* dest = make(8 * MB);   // (in heap 1, not 0: being emptied)
    CHECK(dest && dest->heap == 1 && dest->at == 0);
    {
        std::vector<std::pair<uint64_t, uint64_t>> need;
        for (const Tex* x : in_heap(0)) need.push_back({x->span, x->align});
        CHECK(need.size() == 43 && heaps_hold(0, need, tex_drain_order) && (tex_drain_order == std::vector<uint32_t>{1}));
    }
    const int64_t before = st_tex_moved;
    const int want[] = {2, 16, 16, 9};
    for (int w : want) {
        const int64_t was = st_tex_moved;
        present(false);
        CHECK(st_tex_moved == was + w);
    }
    CHECK(st_tex_moved == before + 43 && st_tex_drained == 2 && in_heap(0).empty() && in_heap(1).size() == 44);
    check_heaps("limits: 16 a present");
    gpu_catch_up();
    while (!sampled.empty()) let_go(sampled.begin()->second.get());
    gpu_catch_up();
    tex_heaps_trim();
}

void stuck() {   // (no heap whose textures fit in the others: none chosen, and no look for 100 presents)
    gpu_at(1, 1);
    // (eight heaps, each 8, 6, 8, 6, 8, 6, 8, 6, 8 MB; the 6 MB ones let go: holes of 6 MB, 128 MB returnable)
    std::vector<std::vector<Tex*>> t(8);
    for (int h = 0; h < 8; h++)
        for (int n = 0; n < 9; n++) {
            Tex* x = make(n % 2 ? 6 * MB : 8 * MB);
            CHECK(x && x->heap == h);
            if (x) t[h].push_back(x);
        }
    for (auto& in : t)
        for (int n = 1; n < 9; n += 2) let_go(in[n]);
    gpu_catch_up();
    tex_heaps_trim();
    CHECK(tex_heaps_returnable() == 128 * MB);
    tex_now = 9;
    present(true);
    CHECK(tex_now == 10 && tex_draining == -1 && tex_compact_stuck && st_tex_moved == 0);
    check_heaps("stuck");
    // (heaps 6 and 7 down to their first: 6's fits in 7 now, but no look until 100 presents after the last)
    for (int h = 6; h < 8; h++)
        for (int n = 2; n < 9; n += 2) let_go(t[h][n]);
    gpu_catch_up();
    for (int p = 0; p < 99; p++) present(true);
    CHECK(tex_now == 109 && tex_draining == -1 && tex_compact_stuck);
    present(true);
    CHECK(tex_now == 110 && tex_draining == 6 && !tex_compact_stuck);
    CHECK((tex_drain_order == std::vector<uint32_t>{0, 1, 2, 3, 4, 5, 7}));
    present(true);
    CHECK(t[6][0]->heap == 7 && t[6][0]->at == 8 * MB && st_tex_drained == 1);
    check_heaps("stuck no more");
    gpu_catch_up();
    while (!sampled.empty()) let_go(sampled.begin()->second.get());
    gpu_catch_up();
    tex_heaps_trim();
}

void stress() {   // (random makes, draws, lets go and presents, the compaction on, the GPU a few values behind)
    static const uint64_t sizes[] = {1000, 4096, 5000, 16384, 65536, 70000, 300000, 1 * MB, 3 * MB, 5 * MB + 12345, 8 * MB};
    uint64_t seed = 0x9e3779b97f4a7c15ull;
    auto next = [&] { seed = seed * 6364136223846793005ull + 1442695040888963407ull; return (uint32_t)(seed >> 33); };
    for (int step = 0; step < 4000; step++) {
        const uint32_t r = next() % 100;
        refuse_placed = next() % 100 < 2;
        if (sampled.empty() || r < 60) {
            make(sizes[next() % (sizeof sizes / sizeof *sizes)], (uint16_t)(1 + next() % 3));
        } else if (r < 72) {
            auto it = sampled.begin();
            std::advance(it, next() % sampled.size());
            draw(it->second.get());
        } else if (r < 90) {
            auto it = sampled.begin();
            std::advance(it, next() % sampled.size());
            if (gpu_past(it->second.get())) let_go(it->second.get());
        } else {   // (a present: the open list sent, the GPU 0 to 2 values behind; the compaction, pressed or not)
            const uint64_t s = dev.signaled + 1;
            gpu_at(s, std::max(dev.fence->completed, s - std::min<uint64_t>(s, next() % 3)));
            no_list = next() % 100 < 3;
            const int64_t made = st_tex_heaps_made;
            present(next() % 4 != 0);
            no_list = false;
            if (st_tex_heaps_made != made) FAIL("the compaction made a heap");
        }
        if (step % 1000 == 999) {   // (an area left: the GPU past, half the textures let go)
            gpu_catch_up();
            std::vector<Tex*> going;
            for (const auto& [id, x] : sampled)
                if (next() % 2) going.push_back(x.get());
            for (Tex* x : going) let_go(x);
        }
        refuse_placed = false;
        check_heaps("the random run");
        if (fails > 30) return;
    }
    if (st_tex_moved < 10 || st_tex_drained < 5 || !stopped)   // (the run moved textures, emptied heaps, stopped emptying one)
        FAIL("the random run moved %lld textures and emptied %lld heaps (%d chosen, %d looks found none, %d stopped)",
             (long long)st_tex_moved, (long long)st_tex_drained, chosen, none_fit, stopped);
    printf("the random run: %lld textures moved, %lld heaps emptied; %d heaps chosen, %d looks found none, %d emptyings stopped\n",
           (long long)st_tex_moved, (long long)st_tex_drained, chosen, none_fit, stopped);
    // (the GPU past all, all let go: one heap left, of one free range)
    gpu_catch_up();
    while (!sampled.empty()) let_go(sampled.begin()->second.get());
    gpu_catch_up();
    tex_heaps_trim();
    int left = 0;
    for (const TexHeap& h : tex_heaps)
        if (h.heap) {
            left++;
            CHECK(h.used == 0 && h.free.size() == 1 && h.free.begin()->second == kTexHeapBytes);
        }
    CHECK(left == 1 && heaps_live == 1 && resources_live == 0 && placed.empty() && tex_graves.empty());
    check_heaps("the random run's end");
}

void old_runtime_mode() {   // (a runtime that refuses not zeroed: asked once, zeroed from then on)
    old_runtime = true;
    CHECK(make(16384) && create_heap_calls == 2 && heaps_created == 1);
    CHECK(heap_descs[0].Flags == (D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES | D3D12_HEAP_FLAG_CREATE_NOT_ZEROED) &&
          heap_descs[1].Flags == D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES);
    for (int n = 0; n < 8; n++) make(8 * MB);   // (a second heap)
    CHECK(heaps_created == 2 && create_heap_calls == 3 && heap_descs[2].Flags == D3D12_HEAP_FLAG_ALLOW_ONLY_NON_RT_DS_TEXTURES);
    check_heaps("an old runtime");
}

}  // namespace d3d

int main(int argc, char** argv) {
    using namespace d3d;
    const std::string mode = argc > 1 ? argv[1] : "main";
    dev.dev.p = new ID3D12Device;
    dev.fence.p = new ID3D12Fence;
    if (mode == "noab") the_host.ab_value = nullptr;
    if (mode == "main") {
        CHECK(tex_heaps_on());
        side = 1;
        CHECK(!tex_heaps_on());
        side = 0;
        CHECK(tex_heaps_on() && ab_asked == 3);
        scenarios();
        while (!sampled.empty()) let_go(sampled.begin()->second.get());
        gpu_catch_up();
        tex_heaps_trim();
        stress();
    } else if (mode == "compact") {
        compaction();
    } else if (mode == "limits") {
        limits();
    } else if (mode == "stuck") {
        stuck();
    } else if (mode == "off") {   // (RX_D3D12_TEX_HEAPS=0)
        CHECK(!tex_heaps_on());
    } else if (mode == "noab") {   // (a host without ab_value: not asked)
        CHECK(tex_heaps_on() && ab_asked == 0);
    } else if (mode == "oldrt") {
        old_runtime_mode();
    }
    gpu_catch_up();
    sampled.clear();
    tex_graves.clear();
    CHECK(resources_live == 0);
    printf("texture heaps %s: %s\n", mode.c_str(), fails ? "FAILED" : "all passed");
    return fails ? 1 : 0;
}
"""

MODES = (("main", {}), ("compact", {}), ("limits", {}), ("stuck", {}), ("off", {"RX_D3D12_TEX_HEAPS": "0"}), ("noab", {}),
         ("oldrt", {}))

# (what, the cut it is in, the text, what it becomes: each must make the program fail)
BROKEN = [
    ("no join with the range after", "heaps",
     "    if (next != h.free.end() && next->first == at + bytes) bytes += next->second, next = h.free.erase(next);\n", ""),
    ("no join with the range before", "heaps", "if (prev->first + prev->second == at) {",
     "if (prev->first + prev->second == at && false) {"),
    ("a range let go back at once", "heaps", "tex_dying.push_back({heap, at, bytes, dev.signaled + 1});",
     "tex_dying.push_back({heap, at, bytes, 0});"),
    ("a range back a value early", "heaps", "if (d.value <= done) heap_give(", "if (d.value <= done + 1) heap_give("),
    ("the alignment not kept", "heaps", "start = (from + align - 1) & ~(align - 1);", "start = from + 0 * align;"),
    ("used not counted", "heaps", "        h.used += bytes;\n", ""),
    ("no spare heap kept", "heaps", "if (!spare) {", "if (!spare && false) {"),
    ("a new heap for each texture", "heaps",
     "if ((int32_t)i != tex_draining && tex_heaps[i].heap && heap_take(tex_heaps[i], bytes, align, at))",
     "if (false && tex_heaps[i].heap && heap_take(tex_heaps[i], bytes, align, at))"),
    ("a refused placement keeps its range", "heaps",
     "        heap_give(tex_heaps[*heap], *at, ai.SizeInBytes);   // (no texture there: back at once)\n", ""),
    ("4 KB taken where it was refused", "heaps",
     "if (ai.Alignment != D3D12_SMALL_RESOURCE_PLACEMENT_ALIGNMENT || ai.SizeInBytes == ~0ull) {",
     "if (ai.SizeInBytes == ~0ull) {"),
    ("more than 8 MB placed", "heaps", "ai.SizeInBytes > kTexPlacedMax) return false;",
     "ai.SizeInBytes > kTexPlacedMax * 8) return false;"),
    ("not zeroed asked again of a runtime that refused it", "heaps",
     "    not_zeroed = false;   // (refused with it, made without: zeroed from now on)\n", ""),
    ("a new texture in the heap being emptied", "heaps", "if ((int32_t)i != tex_draining && tex_heaps[i].heap",
     "if (tex_heaps[i].heap"),
    ("the heap being emptied kept being emptied once empty", "heaps",
     "    if (tex_draining >= 0 && (!tex_heaps[tex_draining].heap || !tex_heaps[tex_draining].used)) tex_draining = -1;\n", ""),
    ("a moved texture's old resource released at once", "heaps",
     "    while (!tex_graves.empty() && tex_graves.front().value <= done) tex_graves.pop_front();\n", "    tex_graves.clear();\n"),
    ("a heap's worth more counted as returnable", "heaps", "return n > kTexHeapBytes ? n - kTexHeapBytes : 0;", "return n;"),
    ("the fit tried on the heaps' own books", "heaps", "while (r < room.size() && !heap_take(room[r], bytes, align, &at)) r++;",
     "while (r < room.size() && !heap_take(tex_heaps[order[r]], bytes, align, &at)) r++;"),
    ("no fit tried", "heaps", "if (r == room.size()) return false;", "if (r == room.size()) continue;"),
    ("the fullest heaps not first", "heaps", "return tex_heaps[a].used > tex_heaps[b].used; });",
     "return tex_heaps[a].used < tex_heaps[b].used; });"),
    ("the emptiest heap not first", "compact", "return tex_heaps[a].used < tex_heaps[b].used; });",
     "return tex_heaps[a].used > tex_heaps[b].used; });"),
    ("no copy", "compact", "    c->CopyResource(res.get(), x->res.get());\n", ""),
    ("the old views kept", "compact", "    x->srvs.e.clear(), x->srvs.next = 0;   // (views of the old one)\n", ""),
    ("the moved one not COPY_DEST", "compact", "    x->state = D3D12_RESOURCE_STATE_COPY_DEST;\n", ""),
    ("the old one no copy source", "compact", "    transition(x->res.get(), x->state, D3D12_RESOURCE_STATE_COPY_SOURCE);\n", ""),
    ("a moved texture let go before its copy", "compact", "x->moved_at = dev.signaled + 1;", "x->moved_at = 0;"),
    ("a refused move keeps its range", "compact",
     "        heap_give(tex_heaps[heap], at, x->span);   // (no texture there: back at once)\n", ""),
    ("a refused move goes on emptying", "compact", "                tex_draining = -1;\n                return;\n",
     "                return;\n"),
    ("no limit a present", "compact", "n < in.size() && n < kMovesAPresent && bytes < kMoveBytesAPresent",
     "n < in.size() && (n < kMovesAPresent || true) && (bytes < kMoveBytesAPresent || true)"),
    ("a look while stuck", "compact", "(tex_compact_stuck && tex_now < stuck_at + kStuckPresents)",
     "(tex_compact_stuck && tex_now < stuck_at + kStuckPresents && false)"),
]


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def wiring(texture):
    problems = []
    tex = block(texture, "struct Tex {", where=TEXTURE)
    problems += in_order(tex, ["int32_t heap = -1;", "uint64_t at = 0, span = 0, align = 0;", "uint64_t moved_at = 0;",
                               "~Tex() {", "if (heap >= 0) tex_let_go((uint32_t)heap, at, span);"], "struct Tex")
    making = block(texture, "Tex* tex_make(const nvn_tex* t, const SampleFormat& f, std::unique_ptr<Tex>& slot) {", where=TEXTURE)
    problems += in_order(making, [
        "if (tex_heaps_on() && tex_place_res(rd, x->res, &heap, &at, &span, &align)) {",
        "x->heap = (int32_t)heap, x->at = at, x->span = x->bytes = span, x->align = align;", "} else {",
        "CreateCommittedResource(", "x->bytes = ai.SizeInBytes == ~0ull ? 0 : ai.SizeInBytes;\n    }", "tex_bytes += x->bytes;"],
        "tex_make")
    if making.count("CreateCommittedResource(") != 1 or making.count("CreatePlacedResource(") != 0:
        problems.append("tex_make makes a texture's resource in a place this check does not know")
    refresh = block(texture, "bool tex_refresh(Tex* x) {", where=TEXTURE)
    if "if (x->uploaded || x->heap >= 0 || !storage_all_zero(x->gpu, x->L.size)) {" not in refresh:
        problems.append("tex_refresh may leave a placed texture of all-zero storage unwritten (its range holds what was there)")
    frame = block(texture, "void textures_frame(int64_t present) {", where=TEXTURE)
    problems += in_order(frame, [
        "pool_trim(pool_most());", "tex_heaps_trim();", "targets_dead(", "const bool look = tex_now % 10 == 0;",
        "tex_compact(look, known && local.CurrentUsage > local.Budget / 10 * 9);", "if (!budget || !look) return;",
        "tex_compact_stuck ? 0 : tex_heaps_returnable()", "pressed = usage > local.Budget / 20 * 19;",
        "done >= signaled_at[(x->used_frame + 1) % 64] &&\n            done >= x->moved_at)", "sampled.erase(it);"],
        "textures_frame")
    if texture.count("sampled.erase(") != 1:
        problems.append("a sampled texture is let go somewhere other than textures_frame's eviction: it must wait for its move's copy")
    sampled = texture.index("std::unordered_map<Key, std::unique_ptr<Tex>, KeyHash> sampled;")
    for decl in ("std::deque<TexHeap> tex_heaps;", "std::vector<TexDying> tex_dying;", "std::deque<TexGrave> tex_graves;"):
        if not 0 <= texture.find(decl) < sampled:
            problems.append("%r is not declared before sampled: at the end it goes before the textures let go into it" % decl)
    return problems


def run(cxx, cuts, tmp, name):
    """Build the program with these cuts and run each mode: (None when it does not build, else the failing modes; output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(PROGRAM.replace("@heaps@", cuts["heaps"]).replace("@compact@", cuts["compact"]), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    failed, out = [], ""
    for mode, extra in MODES:
        env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_TEX_HEAPS"}
        env.update(extra)
        r = subprocess.run([str(exe), mode], capture_output=True, text=True, env=env)
        out += r.stdout + r.stderr
        if r.returncode:
            failed.append(mode)
    return failed, out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default=os.environ.get("CXX", "g++"))
    args = parser.parse_args()
    texture = TEXTURE.read_text(encoding="utf-8")
    cuts = {"heaps": between(texture, "constexpr uint64_t kTexHeapBytes", "struct Tex {", where=TEXTURE),
            "compact": between(texture, "constexpr uint64_t kCompactFrom", "Key key_of(const nvn_tex* t, DXGI_FORMAT fam) {",
                               where=TEXTURE)}
    problems = wiring(texture)
    with tempfile.TemporaryDirectory(prefix="d3d12-tex-heaps-") as tmp:
        failed, out = run(args.cxx, cuts, tmp, "tex_heaps")
        print(out.strip())
        if failed is None:
            problems.append("the program does not build")
        elif failed:
            problems.append("the program fails in modes " + ", ".join(failed))
        for i, (what, cut, old, new) in enumerate(BROKEN):
            if cuts[cut].count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            bfailed, bout = run(args.cxx, dict(cuts, **{cut: cuts[cut].replace(old, new)}), tmp, "broken%d" % i)
            if bfailed is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif not bfailed:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: sampled textures of 8 MB or less are placed first fit in heaps of 64 MB, 4 KB aligned where granted; a range "
              "let go comes back once the GPU passed the next value, joined; empty heaps go but one; the emptiest heap's "
              "textures are moved into the fullest when the heaps hold enough free, a few a present; %d broken variants fail"
              % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
