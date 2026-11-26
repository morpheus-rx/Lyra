"""The Direct3D 12 back end closes the pools it opened in place once the game freed them, and their page views come free for
the pools opened after (gpu/d3d12/d3d_memory.cpp open_pool, pages_map, pools_present; gpu/d3d12/d3d_draw.cpp page_view,
page_view_free; RX_D3D12_KEEP_RETIRED; docs/d3d12.md section 5).

Each pool opened in place takes a raw view per 512 MB at a page view slot of its own (page_view), and guest memory's page
table points each of its pages into it; there are kPoolViewsMax (8,192) slots. Pools were never closed, so in a long session
the slots ran out: in a 21-minute run of 40 teleports between Castle Town's market and Hyrule Field (2026-11-25, B580)
33,644 pools were held, all 8,192 views were taken by present ~25,800, and a pool opened after that had none: a pointer into
it read 0 ("the page table has no view left for pool ..."). The pools held also made each opening slower (0.45 to 6.31 ms),
the market's loads longer (3.2 to 11.2 s) and the system memory DXGI counts larger (8.5 to 28.5 GB). And a pool made again at
its start a little larger, within the 64 KB the one opened there was rounded to, was not mapped again: its new pages read 0,
or pointed into a pool opened over them before, which was kept so far, and now closes.

The pools' code (d3d_memory.cpp from "the pools opened in place" to ub_update, with pools_refresh and pool_of) and the page
views' (d3d_draw.cpp page_view and what it keeps) are cut out of the sources and run with stand-ins: the device (heaps opened
from guest addresses, buffers placed in them, each knowing its guest range and whether it was released), the timeline (the
values sent, the GPU's completed one up to 2 behind), the shader-visible heap (each slot's view as last written), the host's
pool table and clock, the system memory DXGI counts, and d3d_draw.cpp's pool_closing and pool_closed (a live copy or a VRAM
mirror not given up yet holds one closing pool in five for a few presents). A model plays a game a present a second: about
25 pools freed and 25 made a second once 1,000 are held, 30,000 in all, some made again at the start of one freed (no larger,
or larger) or over part of it, some grown at their start, a frame in ten with no draws (the present sees the pools freed
before any look). The draws open the pools as they do (pools_open_all, and inplace_buffer for a few views). It checks:
  - each 4 KB page of every pool the game has points through the page table into a view, of a buffer not released, over the
    page's bytes, after the draws and after each present (before the fix: 0 once all 8,192 views were made, and before
    that where a pool was made again a little larger);
  - a pool's buffer is released (its heap after it) only once its pool was out of use for 30 s (2 s while the system memory
    DXGI counts is past 85 % of its budget; at once with RX_D3D12_KEEP_RETIRED=0), once the GPU passed every list open
    while it was in use or an entry pointed into it, and with no entry pointing into it; never with RX_D3D12_KEEP_RETIRED=1;
  - pool_closing is asked only then too, and pool_closed only once the GPU passed the list open when pool_closing let it go;
  - a page view's slot is taken again only after a null view was written in it, no entry pointing at it then, and once the
    GPU passed the list open when it was written (a list in flight may hold the old view in a GPU cache line);
  - each pool the game has is kept from being decommitted (inplace_covers), and a closed pool's pages no longer are; 64 frees
    a present, 1 to 32 pages anywhere (every 8th from below the pools' window, where none is, into it), are kept exactly
    where a buffer not released is; and inplace_covers, which the host asks on the game's threads at each free, walks at
    most 4 of the pools opened in a call (it walked them all, the retired ones too: before the fix up to 1,703 in a call
    with the wait, all 4,768 held with RX_D3D12_KEEP_RETIRED=1);
  - a closed pool's pages stay kept from being decommitted until its heap is released: a heap opened in place holds its pages,
    the host's MEM_DECOMMIT of those the game frees is refused under it (docs/d3d12.md section 5), and they kept the game's
    bytes where it reads zeros when it takes them again (before the fix: the counts went first, the heap a moment after);
  - a pool made again at the start of one not closed yet, no larger, opens no heap (it is taken back); any other opens one;
  - the views come free: past 8,192 openings slots are taken again, and the pools held stay near those in use and those freed
    in the last 30 s.
It runs with RX_D3D12_KEEP_RETIRED unset (the wait), =0 (at once), =1 (kept, as before: 6,000 pools, fewer than the page
views), and unset under memory pressure. Broken variants of the fix must fail,
each for its reason (with the fix not in the source, they are noted and passed over). It does not model threads, the
recorder (tests/test_d3d12_page_views_made.py), the twin's mirrors, or the GPU's own reads.

    python -I -B tests/test_d3d12_pool_views_free.py [--cxx clang++]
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
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"
VK = ROOT / "gpu" / "vk"

HEAD = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <shared_mutex>
#include <string>
#include <utility>
#include <vector>
#if defined(__x86_64__) || defined(_M_X64) || defined(__i386__)
#include <immintrin.h>   // (page_view's _mm_sfence)
#else
static inline void _mm_sfence() {}
#endif
#include "page_table_census.h"
#include "retired_give_back.h"   // (the fix's: when a retired pool closes)

typedef unsigned long DWORD;
typedef size_t SIZE_T;
typedef unsigned UINT;
typedef long HRESULT;
#define S_OK ((HRESULT)0)
#define FAILED(h) ((HRESULT)(h) < 0)
#define SUCCEEDED(h) ((HRESULT)(h) >= 0)
#define IID_PPV_ARGS(pp) (pp)
enum : DWORD { MEM_COMMIT = 0x1000, MEM_RESERVE = 0x2000, MEM_FREE = 0x10000, PAGE_READWRITE = 0x04 };
struct MEMORY_BASIC_INFORMATION {
    void* BaseAddress;
    void* AllocationBase;
    DWORD AllocationProtect;
    SIZE_T RegionSize;
    DWORD State, Protect, Type;
};
SIZE_T VirtualQuery(const void* q, MEMORY_BASIC_INFORMATION* mi, SIZE_T) {   // (the guest window's pages: all committed)
    *mi = {};
    mi->BaseAddress = const_cast<void*>(q), mi->RegionSize = (SIZE_T)1 << 40, mi->State = MEM_COMMIT, mi->Protect = PAGE_READWRITE;
    return sizeof *mi;
}
void* VirtualAlloc(void* q, SIZE_T, DWORD, DWORD) { return q; }

// (the device: each heap and buffer knows its guest range and whether it was released; the model's notes on a buffer beside)
struct ID3D12Resource;
struct ID3D12Heap {
    uint64_t lo = 0, hi = 0;
    bool released = false;
    ID3D12Resource* placed = nullptr;
};
struct D3D12_RANGE {
    SIZE_T Begin, End;
};
struct ID3D12Resource {
    uint64_t lo = 0, hi = 0;
    ID3D12Heap* heap = nullptr;
    bool released = false;
    uint64_t pool_lo = 0;         // (the pool it was opened for)
    int64_t used_ms = -1;         // (when a pool the game has last used it)
    uint64_t used_value = 0;      // (the open list's value then)
    uint64_t pointed_value = 0;   // (the open list's value when an entry last pointed into it)
    int asked = 0, hold = 0;      // (pool_closing asked; the presents a live copy or a mirror still holds it)
    bool closing = false, closed = false;   // (pool_closing let it go, and pool_closed came)
    uint64_t closing_value = 0;
    HRESULT Map(unsigned, const D3D12_RANGE*, void** out) {
        *out = nullptr;
        return S_OK;
    }
    uint64_t GetGPUVirtualAddress() const { return lo; }
};
struct ID3D12Device13;
template <class T> void on_release(T*) {}
void on_release(ID3D12Resource* b);
void on_release(ID3D12Heap* h);
template <class T> struct Ref {
    T* p = nullptr;
    Ref() = default;
    Ref(const Ref&) = delete;
    Ref& operator=(const Ref&) = delete;
    ~Ref() { reset(); }
    T** put() {
        reset();
        return &p;
    }
    T* get() const { return p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
    void reset() {
        if (p) on_release(p);
        p = nullptr;
    }
};
enum { D3D12_RESOURCE_DIMENSION_BUFFER = 1, D3D12_TEXTURE_LAYOUT_ROW_MAJOR = 1, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS = 0x4,
       D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER = 0x10, D3D12_RESOURCE_STATE_COMMON = 0 };
struct D3D12_RESOURCE_DESC {
    int Dimension;
    uint64_t Alignment, Width;
    unsigned Height;
    unsigned short DepthOrArraySize, MipLevels;
    int Format;
    struct {
        unsigned Count, Quality;
    } SampleDesc;
    int Layout, Flags;
};
static uint8_t* const guest = reinterpret_cast<uint8_t*>((uintptr_t)1 << 20);   // (never read: an address is its offset)
static std::deque<ID3D12Heap> heaps;
static std::deque<ID3D12Resource> buffers;
static std::vector<ID3D12Resource*> alive;   // (buffers not released)
static int64_t heaps_opened = 0;
struct ID3D12Device13 {
    HRESULT OpenExistingHeapFromAddress1(const void* p, SIZE_T n, ID3D12Heap** out) {
        heaps.emplace_back();
        ID3D12Heap* h = &heaps.back();
        h->lo = (uint64_t)(static_cast<const uint8_t*>(p) - guest), h->hi = h->lo + n;
        heaps_opened++;
        *out = h;
        return S_OK;
    }
};
struct ID3D12Device {
    HRESULT QueryInterface(ID3D12Device13** out) {
        static ID3D12Device13 d13;
        *out = &d13;
        return S_OK;
    }
    HRESULT CreatePlacedResource(ID3D12Heap* h, uint64_t, const D3D12_RESOURCE_DESC* rd, int, void*, ID3D12Resource** out) {
        buffers.emplace_back();
        ID3D12Resource* b = &buffers.back();
        b->lo = h->lo, b->hi = h->lo + rd->Width, b->heap = h, h->placed = b;
        alive.push_back(b);
        *out = b;
        return S_OK;
    }
};
// (the timeline: the last value sent, and the GPU's completed one behind it)
struct Fence {
    uint64_t done = 0;
    uint64_t GetCompletedValue() const { return done; }
};
static Fence the_fence;
static ID3D12Device the_device;
struct Dev {
    ID3D12Device* dev;
    Fence* fence;
    uint64_t signaled = 0;
    bool lost = false;
} dev{&the_device, &the_fence};
struct Host {
    std::vector<std::array<uint64_t, 2>> table;   // (start, size)
    uint32_t gen = 1;
    int gpu_pools(uint64_t (*out)[2], int max) {
        for (int i = 0; i < (int)table.size() && i < max; i++) out[i][0] = table[i][0], out[i][1] = table[i][1];
        return (int)table.size();
    }
    uint32_t maps_generation() { return gen; }
    uint8_t* guest_base() { return guest; }
    uint64_t guest_size() { return 1ull << 40; }
};
static Host host_object;
static Host* host = &host_object;

// (the shader-visible heap: each slot's view as last written)
typedef uint64_t D3D12_GPU_VIRTUAL_ADDRESS;
struct D3D12_CPU_DESCRIPTOR_HANDLE {
    SIZE_T ptr;
};
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R32_TYPELESS = 39 };
enum D3D12_UAV_DIMENSION { D3D12_UAV_DIMENSION_UNKNOWN = 0, D3D12_UAV_DIMENSION_BUFFER = 1 };
enum D3D12_BUFFER_UAV_FLAGS { D3D12_BUFFER_UAV_FLAG_NONE = 0, D3D12_BUFFER_UAV_FLAG_RAW = 1 };
struct D3D12_BUFFER_UAV {
    uint64_t FirstElement;
    UINT NumElements;
    UINT StructureByteStride;
    uint64_t CounterOffsetInBytes;
    D3D12_BUFFER_UAV_FLAGS Flags;
};
struct D3D12_UNORDERED_ACCESS_VIEW_DESC {
    DXGI_FORMAT Format;
    D3D12_UAV_DIMENSION ViewDimension;
    D3D12_BUFFER_UAV Buffer;
};
struct View {
    ID3D12Resource* buf = nullptr;
    uint64_t first = 0, words = 0;
    bool raw = false;
};
static void slot_written(uint64_t slot, ID3D12Resource* r, const View& v);   // (the model's checks)

namespace d3d {
static bool verbose = false;
void logf(const char* f, ...) {
    if (!verbose) return;
    va_list a;
    va_start(a, f);
    vprintf(f, a);
    va_end(a);
    putchar('\n');
}
bool env_on(const char* name) {
    const char* e = getenv(name);
    return e && *e && strcmp(e, "0") != 0;
}
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}
int64_t clock_ns = 0;
int64_t work_clock() { return clock_ns; }
template <class... A> void name_object(const void*, const char*, A...) {}
bool diag_maps_pools() { return false; }   // (RenderDoc is not in the process)
enum Work { kWorkPoolOpen };
void work_add(Work, int64_t, int64_t = 0) {}
bool lookups_locked() { return false; }
struct VaSpan {
    uint64_t lo, hi;
    std::string what;
};
// (d3d_draw.cpp's and d3d_present.cpp's, the model's: below)
bool pool_closing(ID3D12Resource* buf);
void pool_closed(ID3D12Resource* buf);
bool system_memory_use(uint64_t* used, uint64_t* budget);
void mirror_pages_range(uint64_t, uint64_t) {}   // (no twin here)

static const D3D12_CPU_DESCRIPTOR_HANDLE view_cpu{1 << 20};
static const UINT view_step = 32;
void view_uav(ID3D12Resource* r, ID3D12Resource*, const D3D12_UNORDERED_ACCESS_VIEW_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) {
    const uint64_t slot = (h.ptr - view_cpu.ptr) / view_step;
    const View v{r, d->Buffer.FirstElement, d->Buffer.NumElements,
                 d->Format == DXGI_FORMAT_R32_TYPELESS && d->ViewDimension == D3D12_UAV_DIMENSION_BUFFER &&
                     (d->Buffer.Flags & D3D12_BUFFER_UAV_FLAG_RAW) != 0};
    slot_written(slot, r, v);
}
namespace rec {
void settle() {}   // (no recorder here: each view is made as it is written)
}  // namespace rec

uint64_t* pages_cpu = nullptr;          // (the page table)
uint64_t pool_views_used = 0;
uint64_t* mirror_pages_cpu = nullptr;   // (no twin)
std::vector<uint64_t> pages_shadow;     // (the table as the CPU wrote it)

// ---- gpu/d3d12/d3d_draw.cpp, cut
%(draw)s

// ---- opened_all, the pools opened in place (the retired ones too), as a std::vector whose iterators count the pools they pass
int64_t opened_steps = 0;
template <class T>
struct CountedVec {
    std::vector<T> v;
    struct iterator {
        using iterator_category = std::forward_iterator_tag;
        using value_type = T;
        using difference_type = std::ptrdiff_t;
        using pointer = T*;
        using reference = T&;
        typename std::vector<T>::iterator i;
        T& operator*() const { return *i; }
        T* operator->() const { return &*i; }
        iterator& operator++() {
            opened_steps++;
            ++i;
            return *this;
        }
        iterator operator++(int) {
            iterator was = *this;
            ++*this;
            return was;
        }
        bool operator==(const iterator& o) const { return i == o.i; }
        bool operator!=(const iterator& o) const { return i != o.i; }
    };
    iterator begin() { return {v.begin()}; }
    iterator end() { return {v.end()}; }
    void push_back(T&& x) { v.push_back(std::move(x)); }
    void erase(iterator it) { v.erase(it.i); }
    size_t size() const { return v.size(); }
    bool empty() const { return v.empty(); }
};

// ---- gpu/d3d12/d3d_memory.cpp, cut
%(pool)s;
%(pools)s
%(pools_refresh)s
%(pool_of)s
constexpr uint64_t kVirtualBase = 1ull << 40;
%(memory)s
}  // namespace d3d
"""

MODEL = r"""
// ---------------------------------------------------------------- the model
using namespace d3d;

static std::mt19937_64 rng(2511);
static uint64_t rnd(uint64_t n) { return n ? rng() % n : 0; }
static int64_t now_ms() { return clock_ns / 1000000; }
struct Kind {
    int64_t n = 0;
    std::string first;
};
static std::map<std::string, Kind> fails;
static void fail(const char* what, const char* f, ...) {
    Kind& k = fails[what];
    if (k.n++) return;
    char b[256];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    k.first = b;
}

static int pools_wanted = 30000;
static bool kept = false, at_once = false, pressure = false;
static int64_t released_n = 0, early_n = 0, nulls_n = 0, reuses_n = 0, holds_n = 0, pages_checked = 0, no_draw_n = 0;
static std::vector<ID3D12Resource*> released_now;
static int64_t covers_asked = 0, covers_most = 0;   // (inplace_covers: its calls, the most pools opened one call walked)

constexpr uint64_t kBase = mkwvk::kPageWindows[0].base, kSpacing = 256ull << 10, kRoom = 0x3F000;
constexpr int kSpots = 4096;
static_assert(mkwvk::kPageWindows[0].first == 0 && kSpots * kSpacing <= mkwvk::kPageWindows[0].bytes);
static uint64_t spot_lo(int k) { return kBase + (uint64_t)k * kSpacing; }
struct Spot {
    uint64_t lo = 0, hi = 0;           // (the pool the game has there; hi 0: none)
    uint64_t was_lo = 0, was_hi = 0;   // (the one it freed there last)
};
static Spot spots[kSpots];
static std::vector<int> recent;   // (places freed lately)
static int live_n = 0, made_n = 0;

static std::vector<View> slot_view(kPoolViews + kPoolViewsMax);
static std::vector<ID3D12Resource*> slot_owner(kPoolViews + kPoolViewsMax);   // (the buffer of its last view)
static std::vector<uint64_t> slot_null(kPoolViews + kPoolViewsMax);          // (the open list's value at its null view since)

static uint64_t entry(uint64_t p) { return pages_cpu[(p - kBase) >> 12]; }
/// An entry over [lo, hi) that points into a view of b (slot: only at that slot)
static bool points_into(const ID3D12Resource* b, uint64_t lo, uint64_t hi, int64_t slot = -1) {
    for (uint64_t p = lo; p < hi; p += 4096) {
        const uint64_t e = entry(p);
        if (e && slot_view[e >> 32].buf == b && (slot < 0 || (int64_t)(e >> 32) == slot)) return true;
    }
    return false;
}

static void slot_written(uint64_t slot, ID3D12Resource* r, const View& v) {
    if (slot < kPoolViews || slot >= slot_view.size()) {
        fail("a view written outside the page views' slots", "slot %llu", (unsigned long long)slot);
        return;
    }
    if (!r) {   // (given back)
        nulls_n++;
        if (ID3D12Resource* o = slot_owner[slot]; o && points_into(o, o->lo, o->hi, (int64_t)slot))
            fail("a page view's slot given back while the page table still points at it", "slot %llu", (unsigned long long)slot);
        slot_null[slot] = dev.signaled + 1;
        slot_view[slot] = View{};
        return;
    }
    if (slot_owner[slot]) {   // (taken again)
        reuses_n++;
        if (!slot_null[slot])
            fail("a page view's slot taken again with no null view written in it since its pool's view", "slot %llu",
                 (unsigned long long)slot);
        else if (the_fence.done < slot_null[slot])
            fail("a page view's slot taken again before the GPU passed the list its null view was written in",
                 "slot %llu: null view at %llu, the GPU at %llu", (unsigned long long)slot, (unsigned long long)slot_null[slot],
                 (unsigned long long)the_fence.done);
    }
    slot_owner[slot] = r, slot_null[slot] = 0;
    slot_view[slot] = v;
}

/// (as a pool starts closing, and as its buffer is released) the wait and the timeline: the release also waits for the lists that
/// may read an entry pointing into it (its entries go as it starts closing)
static void check_out_of_use(const ID3D12Resource* b, const char* what, bool released) {
    const int64_t idle = now_ms() - b->used_ms;
    char k[160];
    if (kept) {
        snprintf(k, sizeof k, "%s with RX_D3D12_KEEP_RETIRED=1, which keeps them", what);
        fail(k, "pool %#llx", (unsigned long long)b->pool_lo);
    } else if (!at_once && idle < (pressure ? 2000 : 30000)) {
        snprintf(k, sizeof k, "%s too soon after its last use", what);
        fail(k, "pool %#llx: %lld ms after", (unsigned long long)b->pool_lo, (long long)idle);
    }
    if (the_fence.done < b->used_value) {
        snprintf(k, sizeof k, "%s before the GPU passed a list that used it", what);
        fail(k, "pool %#llx: used at %llu, the GPU at %llu", (unsigned long long)b->pool_lo, (unsigned long long)b->used_value,
             (unsigned long long)the_fence.done);
    }
    if (released && the_fence.done < b->pointed_value) {
        snprintf(k, sizeof k, "%s before the GPU passed a list that may read an entry pointing into it", what);
        fail(k, "pool %#llx: pointed into at %llu, the GPU at %llu", (unsigned long long)b->pool_lo,
             (unsigned long long)b->pointed_value, (unsigned long long)the_fence.done);
    }
}

void on_release(ID3D12Resource* b) {
    if (b->released) {
        fail("a buffer released twice", "pool %#llx", (unsigned long long)b->pool_lo);
        return;
    }
    b->released = true, released_n++;
    alive.erase(std::find(alive.begin(), alive.end(), b));
    released_now.push_back(b);
    if (now_ms() - b->used_ms < 30000) early_n++;
    check_out_of_use(b, "a pool opened in place closed", true);
    if (points_into(b, b->lo, b->hi))
        fail("a pool opened in place closed while the page table points into it", "pool %#llx", (unsigned long long)b->pool_lo);
    if (!b->closing || !b->closed)
        fail("a pool opened in place closed without pool_closing and pool_closed", "pool %#llx", (unsigned long long)b->pool_lo);
    if (b->heap->released) fail("a heap released before the buffer placed in it", "pool %#llx", (unsigned long long)b->pool_lo);
}
void on_release(ID3D12Heap* h) {
    if (h->released) fail("a heap released twice", "heap %#llx", (unsigned long long)h->lo);
    h->released = true;
    if (h->placed && !h->placed->released) fail("a heap released before the buffer placed in it", "heap %#llx", (unsigned long long)h->lo);
    // (a closed pool's heap holds its pages until here: the host's MEM_DECOMMIT of those the game frees is refused under it, and
    // they would keep the game's bytes where it reads zeros when it takes the pages again. So they stay covered until now)
    if (h->placed && h->placed->closed && !inplace_covers(h->lo, h->hi))
        fail("a closed pool's pages left to the host's decommit before its heap is released (inplace_covers)", "heap %#llx",
             (unsigned long long)h->lo);
}

namespace d3d {
bool pool_closing(ID3D12Resource* b) {
    if (b->released) fail("pool_closing asked of a buffer released", "pool %#llx", (unsigned long long)b->pool_lo);
    check_out_of_use(b, "a pool opened in place closing", false);
    if (!b->asked++) b->hold = rnd(5) == 0 ? 1 + (int)rnd(4) : 0;   // (a live copy or a mirror holds it a few presents)
    if (b->hold > 0) {
        b->hold--, holds_n++;
        return false;
    }
    b->closing = true, b->closing_value = dev.signaled + 1;
    return true;
}
void pool_closed(ID3D12Resource* b) {
    if (!b->closing) fail("pool_closed with no pool_closing before", "pool %#llx", (unsigned long long)b->pool_lo);
    else if (the_fence.done < b->closing_value)
        fail("pool_closed before the GPU passed the list open when pool_closing let it go", "pool %#llx",
             (unsigned long long)b->pool_lo);
    b->closed = true;
}
bool system_memory_use(uint64_t* used, uint64_t* budget) {
    if (!pressure) return false;
    uint64_t held = 0, live = 0;
    for (const ID3D12Resource* b : alive) held += b->hi - b->lo;
    for (const Spot& s : spots)
        if (s.hi) live += ((s.hi + 0xFFFF) & ~0xFFFFull) - (s.lo & ~0xFFFFull);
    *used = held, *budget = live * 100 / 80;   // (the pools in use alone at 80 % of it: those retired push it past 85 %)
    return true;
}
}  // namespace d3d

static void mark_used(ID3D12Resource* b) {
    b->used_ms = now_ms(), b->used_value = dev.signaled + 1;
    b->closing = b->closed = false;   // (taken back: closing again later is asked again)
    b->asked = 0;
}

/// inplace_covers, its walk over the pools opened counted
static bool covers(uint64_t lo, uint64_t hi) {
    const int64_t before = opened_steps;
    const bool r = inplace_covers(lo, hi);
    covers_asked++, covers_most = std::max(covers_most, opened_steps - before);
    return r;
}

/// Each page of every pool the game has, through the page table
static void check_pools(const char* when) {
    for (int k = 0; k < kSpots; k++) {
        const Spot& s = spots[k];
        if (!s.hi) continue;
        for (uint64_t p = s.lo & ~0xFFFull; p < s.hi; p += 4096) {
            const uint64_t e = entry(p);
            pages_checked++;
            if (!e) {
                fail(pool_views_used < kPoolViewsMax ?
                         "a page of a pool the game has reads 0 through the page table, page views left to make" :
                         "a page of a pool the game has reads 0 through the page table, all page views made",
                     "%s: page %#llx, %lld page views made", when, (unsigned long long)p, (long long)pool_views_used);
                continue;
            }
            const uint64_t slot = e >> 32;
            const View& v = slot < slot_view.size() ? slot_view[slot] : View{};
            if (!v.buf) {
                fail("a page of a pool the game has points at a page view slot with no view", "%s: page %#llx, slot %llu", when,
                     (unsigned long long)p, (unsigned long long)slot);
                continue;
            }
            if (v.buf->released) {
                fail("a page of a pool the game has points into a buffer released", "%s: page %#llx", when, (unsigned long long)p);
                continue;
            }
            if (!v.raw || v.buf->lo + v.first * 4 + (e & 0xFFFFFFFFull) != p) {
                fail("a page of a pool the game has points elsewhere than its own bytes", "%s: page %#llx", when,
                     (unsigned long long)p);
                continue;
            }
            mark_used(v.buf);
        }
    }
}

/// Pools the game has with no buffer not released at their start that holds them: each opens a heap
static int64_t wanting_heaps() {
    int64_t n = 0;
    for (const Spot& s : spots) {
        if (!s.hi) continue;
        const uint64_t end = (s.hi + 0xFFFF) & ~0xFFFFull;
        bool held = false;
        for (const ID3D12Resource* b : alive)
            if (b->pool_lo == s.lo && b->hi >= end) held = true;
        n += !held;
    }
    return n;
}

static void game_step() {
    if (live_n >= 950) {   // (freed: about 25 a second)
        for (int i = 0, n = 20 + (int)rnd(11); i < n; i++) {
            int k;
            do k = (int)rnd(kSpots);
            while (!spots[k].hi);
            Spot& s = spots[k];
            s.was_lo = s.lo, s.was_hi = s.hi, s.lo = s.hi = 0;
            live_n--;
            recent.push_back(k);
        }
        if (recent.size() > 100) recent.erase(recent.begin(), recent.begin() + (std::ptrdiff_t)(recent.size() - 100));
    }
    for (int i = 0; i < 2 && live_n; i++) {   // (made again larger at its start: the old one never seen gone)
        int k;
        do k = (int)rnd(kSpots);
        while (!spots[k].hi);
        if (spots[k].hi + 0x10000 <= spot_lo(k) + kRoom) spots[k].hi += 0x10000;
    }
    while (live_n < 1000 && made_n < pools_wanted) {
        int k;
        if (!recent.empty() && rnd(3) == 0) {   // (where one was freed lately)
            const size_t j = rnd(recent.size());
            k = recent[j];
            recent.erase(recent.begin() + (std::ptrdiff_t)j);
            if (spots[k].hi) continue;
            Spot& s = spots[k];
            const uint64_t n = (s.was_hi - s.was_lo) >> 12;
            switch (rnd(8)) {
                case 0:   // (over part of it, from another start)
                    s.lo = ((s.was_lo & ~0xFFFFull) == spot_lo(k) ? spot_lo(k) + 0x10000 : spot_lo(k)) + (rnd(4) << 12);
                    s.hi = s.lo + ((4 + rnd(41)) << 12);
                    break;
                case 1:   // (again at its start, larger)
                    s.lo = s.was_lo, s.hi = std::max(s.was_hi, std::min(spot_lo(k) + kRoom, s.was_hi + ((1 + rnd(16)) << 12)));
                    break;
                default:   // (again at its start, the same or smaller)
                    s.lo = s.was_lo, s.hi = rnd(2) ? s.was_hi : s.was_lo + ((n - rnd(n)) << 12);
                    break;
            }
        } else {
            do k = (int)rnd(kSpots);
            while (spots[k].hi);
            Spot& s = spots[k];
            s.lo = spot_lo(k) + (rnd(2) ? 0x10000 : 0) + (rnd(4) << 12);
            s.hi = s.lo + ((4 + rnd(41)) << 12);
        }
        live_n++, made_n++;
    }
    host->table.clear();
    for (const Spot& s : spots)
        if (s.hi) host->table.push_back({s.lo, s.hi - s.lo});
    host->gen++;
}

int main() {
    verbose = getenv("MODEL_VERBOSE") != nullptr;
    if (const char* n = getenv("MODEL_POOLS")) pools_wanted = atoi(n);
    pressure = getenv("MODEL_PRESSURE") != nullptr;
    const char* keep = getenv("RX_D3D12_KEEP_RETIRED");
    kept = keep && !strcmp(keep, "1"), at_once = keep && !strcmp(keep, "0");
    std::vector<uint64_t> table(mkwvk::kPageWindows[0].bytes >> 12);
    pages_cpu = table.data();
    pages_shadow.assign(table.size(), 0);
    int64_t steps = 0;
    for (; made_n < pools_wanted || steps < 60; steps++) {
        clock_ns += 1000000000;
        dev.signaled += 1 + rnd(3);
        the_fence.done = std::max(the_fence.done, dev.signaled - rnd(3));
        game_step();
        const bool draws = steps == 0 || rnd(10) != 0;   // (a frame in ten draws nothing: its present sees pools freed unlooked)
        if (draws) {
            const int64_t want = wanting_heaps(), before = heaps_opened, made_before = (int64_t)buffers.size();
            pools_open_all();
            for (int i = 0; i < 4; i++) {   // (a few storage buffers viewed where they are)
                int k;
                do k = (int)rnd(kSpots);
                while (!spots[k].hi);
                const uint64_t a = spots[k].lo + (rnd((spots[k].hi - spots[k].lo) >> 4) << 4);
                uint64_t off = 0, avail = 0;
                ID3D12Resource* r = inplace_buffer(a, &off, &avail);
                if (!r || r->released || r->lo + off != a || r->hi - a != avail)
                    fail("a view in a pool the game has is not given its buffer opened in place", "address %#llx",
                         (unsigned long long)a);
                else mark_used(r);
            }
            for (size_t i = (size_t)made_before; i < buffers.size(); i++)   // (each new buffer's pool: the one at its start)
                for (const Spot& s : spots)
                    if (s.hi && (s.lo & ~0xFFFFull) == buffers[i].lo) buffers[i].pool_lo = s.lo;
            if (heaps_opened - before != want)
                fail(heaps_opened - before < want ? "a pool the game made opened no heap" :
                     "a pool made again at the start of one not closed, no larger, opened a heap (it is not taken back)",
                     "step %lld: %lld heaps opened, %lld wanted", (long long)steps, (long long)(heaps_opened - before),
                     (long long)want);
            check_pools("after the draws");
        } else {
            no_draw_n++;
        }
        for (ID3D12Resource* b : alive)   // (a list open now may read an entry that points into it)
            if (points_into(b, b->lo, b->hi)) b->pointed_value = dev.signaled + 1;
        released_now.clear();
        pools_present(steps + 1);
        if (draws) {
            check_pools("after the present");
            for (const Spot& s : spots)
                if (s.hi && !covers(s.lo, s.hi))
                    fail("a pool the game has is not kept from being decommitted (inplace_covers)", "pool %#llx",
                         (unsigned long long)s.lo);
        }
        for (const ID3D12Resource* b : released_now) {
            bool under = false;
            for (const ID3D12Resource* o : alive) under = under || (o->lo < b->hi && b->lo < o->hi);
            if (!under && covers(b->lo, b->hi))
                fail("a closed pool's pages are still kept from being decommitted (inplace_covers)", "pool %#llx",
                     (unsigned long long)b->pool_lo);
        }
        for (const ID3D12Resource* b : alive)
            if (b->closing && points_into(b, b->lo, b->hi))
                fail("the page table still points into a pool closing", "pool %#llx", (unsigned long long)b->pool_lo);
        for (int i = 0; i < 64; i++) {   // (the game's frees, 1 to 32 pages anywhere, every 8th from up to 1 MB below the window the
                                         // pools are in, where none is, into it: kept where a buffer not released is, only there)
            const uint64_t lo = i % 8 ? kBase + (rnd(kSpots * kSpacing >> 12) << 12) : kBase - ((1 + rnd(16)) << 16);
            const uint64_t hi = (i % 8 ? lo : kBase) + ((1 + rnd(32)) << 12);
            bool under = false;
            for (const ID3D12Resource* b : alive) under = under || (b->lo < hi && lo < b->hi);
            if (covers(lo, hi) != under)
                fail(under ? "pages under a pool opened in place not kept from being decommitted (inplace_covers)" :
                             "pages under no pool opened in place kept from being decommitted (inplace_covers)",
                     "%#llx-%#llx", (unsigned long long)lo, (unsigned long long)hi);
        }
    }
    if (covers_most > 4)
        fail("inplace_covers walks the pools opened, the retired ones too: its cost on the game's threads grows with them",
             "%lld pools walked in one call (%lld calls)", (long long)covers_most, (long long)covers_asked);
    const int64_t held = (int64_t)alive.size();
    if (kept) {
        if (nulls_n) fail("a page view given back with RX_D3D12_KEEP_RETIRED=1, which keeps the pools", "%lld", (long long)nulls_n);
    } else {
        if (reuses_n < (made_n - (int64_t)kPoolViewsMax) / 2)
            fail("the page views do not come free", "%lld pools made, %lld page views made, %lld taken again", (long long)made_n,
                 (long long)pool_views_used, (long long)reuses_n);
        if (held > 2500)
            fail("the pools held grow", "%lld buffers held with %d pools the game has", (long long)held, live_n);
        if ((at_once || pressure) && !early_n)
            fail(at_once ? "with RX_D3D12_KEEP_RETIRED=0 no pool closed before 30 s" : "under pressure no pool closed before 30 s",
                 "%lld closed", (long long)released_n);
    }
    for (const auto& [what, k] : fails) std::printf("FAIL: %s: %lld times, the first: %s\n", what.c_str(), (long long)k.n, k.first.c_str());
    const bool little = pages_checked < 1000000 || (!kept && (released_n < made_n / 2 || holds_n < 100)) || no_draw_n < 10;
    std::printf("%s: %d pools made over %lld presents (%lld without draws), %lld heaps opened, %lld closed (%lld within 30 s of "
                "their last use), %lld held at the end; %lld page views made, %lld given back, %lld taken again; %lld closings "
                "held by a live copy or a mirror; %lld pages checked\n",
                little ? "FAIL: the model ran too little" : "model", made_n, (long long)steps, (long long)no_draw_n,
                (long long)heaps_opened, (long long)released_n, (long long)early_n, (long long)held, (long long)pool_views_used,
                (long long)nulls_n, (long long)reuses_n, (long long)holds_n, (long long)pages_checked);
    std::fflush(stdout);
    std::_Exit(fails.empty() && !little ? 0 : 1);   // (no static destructors: they would release what is held)
}
"""

# (name, config, the cut, its text, the broken text, what the model must say)
BROKEN = [
    ("pools closed before the GPU passed the list open as their entries went", "wait", "memory",
     "if (o->closed_at && o->closed_at <= done) {", "if (o->closed_at) {", "before the GPU passed"),
    ("pools closed without the wait", "wait", "memory",
     "retired_give_back::due(mode, (uint64_t)std::max<int64_t>(0, now - o->retired_ms), 30000, 2000, want > 0)", "true",
     "too soon after its last use"),
    ("a closing pool's entries left in the page table", "wait", "memory", "            pages_unmap(*o);\n", "",
     "the page table still points into a pool closing"),
    ("a closed pool's page views not given back", "wait", "memory", "if (v >= 0) page_view_free(v);", "if (v >= 0) (void)v;",
     "reads 0 through the page table"),
    ("a page view's slot taken again before the GPU passed its null view", "wait", "draw",
     "if (c.first > done) pool_views_cooling[kept++] = c;", "if (false) pool_views_cooling[kept++] = c;",
     "before the GPU passed the list its null view was written in"),
    ("a page view's slot given back with no null view written in it", "wait", "draw",
     "    view_uav(nullptr, nullptr, &u, {view_cpu.ptr + (SIZE_T)slot * view_step});", "",
     "with no null view written in it"),
    ("a pool made again at the start of one not closed opened again", "wait", "memory",
     "if (back->pool_lo != lo || back->hi < end) continue;", "continue;", "it is not taken back"),
    ("a pool the game freed left settled for pools_open_all", "wait", "memory", "if (!unsettled.empty()) {", "if (false) {",
     "reads 0 through the page table"),
    ("RX_D3D12_KEEP_RETIRED not read", "kept", "memory",
     'retired_give_back::mode(v && *v, env_on("RX_D3D12_KEEP_RETIRED"), true, false)',
     "retired_give_back::mode(false, false, true, false)", "with RX_D3D12_KEEP_RETIRED=1"),
    ("a pool made again at its start within what is opened there not mapped again", "wait", "memory",
     "            pages_map(*at, p.lo, p.hi);\n", "", "reads 0 through the page table"),
    ("a pool opened left out of the counts inplace_covers reads", "wait", "memory", "    cover.add(raw->lo, raw->hi, 1);\n", "",
     "pages under a pool opened in place not kept from being decommitted"),
    ("a pool closed left in the counts inplace_covers reads", "wait", "memory",
     "        for (const std::unique_ptr<Opened>& g : gone) cover.add(g->lo, g->hi, -1);\n", "",
     "pages under no pool opened in place kept from being decommitted"),
    ("a closed pool's pages left out of the counts before its heap is released", "wait", "memory",
     "    for (const std::unique_ptr<Opened>& g : gone) g->buf.reset(), g->heap.reset();\n", "",
     "before its heap is released"),
    ("the last 64 KB of the pages freed not looked at", "wait", "memory", "e = ((hi - 1) >> 16) + 1", "e = hi >> 16",
     "pages under a pool opened in place not kept from being decommitted"),
    ("a GB with no counts ending the look", "wait", "memory", "                c |= 0x3FFF;   // (none in this GB: the next)",
     "                return false;", "pages under a pool opened in place not kept from being decommitted"),
]

# (name, the environment, pools made)
CONFIGS = {
    "wait": ("RX_D3D12_KEEP_RETIRED unset: closed after the wait", {}, 30000),
    "at once": ("RX_D3D12_KEEP_RETIRED=0: closed as soon as the GPU passed them", {"RX_D3D12_KEEP_RETIRED": "0"}, 30000),
    "pressure": ("RX_D3D12_KEEP_RETIRED unset, the system memory DXGI counts past 85 % of its budget", {"MODEL_PRESSURE": "1"},
                 30000),
    "kept": ("RX_D3D12_KEEP_RETIRED=1: kept, as before (fewer pools than page views)", {"RX_D3D12_KEEP_RETIRED": "1"}, 6000),
}


def cuts():
    draw = DRAW.read_text(encoding="utf-8")
    memory = MEMORY.read_text(encoding="utf-8")
    constants = re.search(r"^constexpr uint64_t kRecordsView = [^\n]*\n", draw, re.M)
    if not constants:
        raise SystemExit("FAIL: gpu/d3d12/d3d_draw.cpp has no line of the view slots' constants (kRecordsView ... kPoolViewsMax)")
    parts = [constants.group(0), between(draw, "struct PoolView {", "// (RX_D3D12_BLOCKS")]
    for marker in ("uint64_t* page_table() {", "uint64_t* page_table_shadow() {",
                   "int64_t page_view(ID3D12Resource* buf, uint64_t offset, uint64_t bytes) {", "int64_t page_views_used() {"):
        parts.append(block(draw, marker))
    for marker in ("void page_view_free(int64_t slot) {", "int64_t page_views_free() {"):   # (the fix's)
        if marker in draw:
            parts.append(block(draw, marker))
    region = between(memory, "// ---------------------------------------------------------------- the pools opened in place",
                     "void ub_update(")
    declared = "std::vector<std::unique_ptr<Opened>> opened_all;"   # (its walks counted: CountedVec, the harness's)
    if region.count(declared) != 1:
        raise SystemExit("FAIL: gpu/d3d12/d3d_memory.cpp has no %r once: update the test" % declared)
    region = region.replace(declared, "CountedVec<std::unique_ptr<Opened>> opened_all;")
    if "void pools_present(" not in region:   # (before the fix: nothing at a present)
        region += "\nvoid pools_present(int64_t) {}\n"
    return {
        "draw": "\n".join(parts),
        "pool": block(memory, "struct Pool {"),
        "pools": between(memory, "std::shared_mutex pools_mu;", "\n\n"),
        "pools_refresh": block(memory, "void pools_refresh() {"),
        "pool_of": block(memory, "const Pool* pool_of(uint64_t gpu) {"),
        "memory": region,
    }


def build(cxx, parts, folder, name):
    """(the program, or None and why)"""
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    cpp, exe = folder / (name + ".cpp"), folder / (name + ".exe")
    cpp.write_text(HEAD % parts + MODEL, encoding="utf-8")
    r = subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                        "-Wno-unused-variable", "-Wno-unused-const-variable", "-Wno-unused-but-set-variable", "-I", str(VK),
                        str(cpp), "-o", str(exe)] + (["-static"] if os.name == "nt" else ["-pthread"]),
                       creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    return (exe, "") if r.returncode == 0 else (None, r.stdout + r.stderr)


def run(exe, config):
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    _, extra, pools = CONFIGS[config]
    env = {k: v for k, v in os.environ.items() if k not in ("RX_D3D12_KEEP_RETIRED", "MODEL_PRESSURE", "MODEL_POOLS")}
    env.update(extra)
    env["MODEL_POOLS"] = str(pools)
    r = subprocess.run([str(exe)], creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=600, env=env)
    return r.returncode, r.stdout + r.stderr


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    a = p.parse_args()
    parts = cuts()
    problems = []
    with tempfile.TemporaryDirectory(prefix="d3d12-pool-views-free-") as tmp, \
            concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(len(BROKEN) + 1, os.cpu_count() or 4))) as pool:
        folder = Path(tmp)
        variants = []
        for i, (name, config, cut, old, new, says) in enumerate(BROKEN):
            if parts[cut].count(old) != 1:
                variants.append((name, config, says, None, "its text is %s in the %s cut" %
                                 ("not" if not parts[cut].count(old) else "more than once", cut)))
                continue
            variants.append((name, config, says, pool.submit(build, a.cxx, dict(parts, **{cut: parts[cut].replace(old, new)}),
                                                             folder, "broken%d" % i), None))
        exe, why = build(a.cxx, parts, folder, "real")
        if not exe:
            print(why)
            raise SystemExit("FAIL: the pools' and the page views' code does not build with the stand-ins")
        source_fails = False
        for config, (said, _, _) in CONFIGS.items():
            code, out = run(exe, config)
            print("%s:\n  %s" % (said, out.strip().replace("\n", "\n  ")))
            if code:
                source_fails = True
                problems.append("the source as it is, %s: the model's checks fail (above)" % said)
        for name, config, says, job, missing in variants:
            if missing:
                if source_fails:
                    print("note: broken variant %r: %s; the fix is not in the source, which fails as it is" % (name, missing))
                else:
                    problems.append("broken variant %r: %s" % (name, missing))
                continue
            broken, why = job.result()
            if not broken:
                problems.append("broken variant %r does not build:\n%s" % (name, why[-3000:]))
                continue
            code, out = run(broken, config)
            if code == 0:
                problems.append("broken variant %r passes" % name)
            elif says not in out:
                problems.append("broken variant %r fails, but not with %r:\n%s" % (name, says, out))
    for f in problems:
        print("FAIL: " + f)
    if problems:
        raise SystemExit(1)
    print("ok: the pools the game freed close after the wait and the GPU, their page views come free, the pools held stay "
          "near those in use; %d broken variants fail, each for its reason" % len(BROKEN))


if __name__ == "__main__":
    main()
