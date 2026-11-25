"""The Direct3D 12 back end's VRAM mirrors (gpu/d3d12/d3d_draw.cpp, RX_D3D12_MIRRORS; docs/d3d12.md section 5.2): a copy in
the GPU upload heap of each pool opened in place that a draw's geometry or a read-only storage buffer reads, which the CPU
fills as it is made and into which it copies the pages it wrote as each submit's writes are collected; GPU work still writes
the pools in place, and a read over a page it writes stays there.

The mirrors' code (Mirror, mirrors_wanted, mirror_mark, gpu_wrote, mirror_read, mirror_forget, mirrors_collected,
mirrors_audit, mirrors_make, pool_closing; its map a std::unordered_map whose walks count the nodes they pass and whose
nodes' memory is never handed out again) is cut out of the source with the real write tracking (gpu/d3d12/d3d_memory.cpp: the pages' generations,
memory_collect_written, memory_written_since, memory_written_runs) and env_on and env_int (gpu/d3d12/d3d_device.cpp), over the
real MkwVkHost (gpu/vk/vk_api.h), a stand-in host whose write watch hands back the pages the model's CPU wrote, and a
stand-in device that makes buffers in system memory, with a timeline the GPU passes 64 submits late. A model then runs
3000 submits over four pools: the CPU writes between submits (and some after a submit's collection, before the present),
each submit's collection, GPU work writing a few buffers (marked as recorded, then written in place) and reads at random,
lists that take mirrors or not, a present every few submits. The game frees the second pool at submit 1200 and makes it
again at the same start at 2000 (inplace_current: the same buffer): meanwhile its memory holds other data, which no
collection sees, and no read reaches it. From submit 100 two pools are a pointer table's (RX_D3D12_POINTER_MARKS: marked
apart, never written), and each list keeps their marks or not. It checks:
  - every read that takes a mirror finds there the bytes its pool has, and only in a list that takes mirrors; thousands do;
  - a read over a pointer table's pool takes a mirror only in a list that leaves those marks out, and hundreds do;
  - the freed pool's mirror is given up, its buffer released only once the GPU passed every list that read it, and made
    again when the pool is back;
  - with no GPU upload heaps, no mirror is made and every read stays in place;
  - RX_D3D12_MIRROR_MB caps the mirrors held at once, a pool refused for room is read in place, and the room of a mirror
    given up goes to the pools refused before;
  - the walks over the mirrors (each collection's, each present's, the audit's) pass only the nodes of pools with a mirror
    or wanting one, not those of the thousands of pools read and freed since: in two runs the game also makes about 19,000
    pools over the first megabyte, reads each at once and now and then, frees it 10 to 70 submits later (one in eight 1 to
    4 later) and closes it at once, 600 submits later or never (its node forgotten, pool_closing), or makes it again over
    the same buffer before. The nodes one call's walks pass (the map's steps) stay within twice those held or waiting, no
    walk reaches the node of a pool that closed, the reads of those pools take mirrors with their bytes, with no cap each
    pool the game has, read since it was made (again), has its mirror after a present, and under RX_D3D12_MIRROR_MB=8 the
    pools refused for room are made once there is room and nodes are forgotten while they wait; and no mirror is held for
    a pool the game freed more than 9 presents before (the give-up looks every 8);
  - RX_D3D12_MIRROR_AUDIT=1 logs a write the collections missed (bytes changed under a mirror with no page marked written)
    and nothing in a run with none, the CPU's writes not yet collected at a present and the freed pool's included; and
    says whose it was:
    guest memory changed with no write found, or the mirror changed since the CPU wrote it (GPU work wrote it); and a store
    through a pointer table's pool (what RX_D3D12_POINTER_MARKS=0 bets against) is such a missed write, said to be there.
And the wiring is read from the source: each collection copies into the mirrors (homes_collected), each present makes them
(draws_frame_end), a draw's geometry and a read-only storage buffer ask mirror_read, a storage buffer a stage may store
through (written, or any of a stage that stores global memory) is marked before its view and only another may take a mirror
(but a pointer table's pool in a list that leaves those marks out, which any stage takes there, as Vulkan binds them),
a program's such storage buffers are marked before any of its views (live_prepare), and a live copy going back is marked
(live_back); a pointer table's pools are told apart by their descriptor and marked apart (mark_view).
Then broken variants must fail: the CPU's writes never copied in, a collection read from the wrong generation, GPU work's
pages never marked, a mark short of its last page, a wider mark stopped by a narrower one, gpu_wrote blind to a mark that
starts inside the read or to the one the read starts in, a mirror's marks looked at once only, a read redirected whatever
the list's switch, a pointer table's pools' marks ignored, kept whatever the list's switch, left out of a mirror's marks or
taken for GPU work's own, an audit blind to a pointer table's pool, a mirror filled from the wrong place, mirrors made without GPU upload heaps, the cap ignored, an audit
that never logs, one that never reads the mirrors back, a freed pool's mirror kept, one released while the GPU may read it,
its room never given back, a pool made again never mirrored again, and of the lists the walks pass (mirrors_held,
mirrors_waiting): a collection that walks every node, a pool wanting a mirror left off the waiting list, a mirror made left
out of those held, a pool refused for room dropped from the waiting list, a mirror made or a node dropped still marked
waiting, a pool freed while it waited still made, and a node forgotten left on the waiting list.

    python -I -B tests/test_d3d12_mirrors.py [--cxx clang++] [-v]
"""
import argparse
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

HARNESS = r"""
#include <algorithm>
#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <map>
#include <memory>
#include <random>
#include <set>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#include "vk_api.h"

// ---- the D3D12 of mirrors_make: a device that makes buffers in system memory
typedef long HRESULT;
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
#define FAILED(hr) ((HRESULT)(hr) < 0)
#define IID_PPV_ARGS(pp) 0, reinterpret_cast<void**>(pp)
typedef unsigned UINT;
enum D3D12_FEATURE { D3D12_FEATURE_D3D12_OPTIONS16 = 43 };
struct D3D12_FEATURE_DATA_D3D12_OPTIONS16 {
    int DynamicDepthBiasSupported = 0, GPUUploadHeapSupported = 0;
};
enum D3D12_HEAP_TYPE { D3D12_HEAP_TYPE_DEFAULT = 1, D3D12_HEAP_TYPE_GPU_UPLOAD = 5 };
struct D3D12_HEAP_PROPERTIES {
    D3D12_HEAP_TYPE Type;
};
enum D3D12_RESOURCE_DIMENSION { D3D12_RESOURCE_DIMENSION_UNKNOWN = 0, D3D12_RESOURCE_DIMENSION_BUFFER = 1 };
enum D3D12_TEXTURE_LAYOUT { D3D12_TEXTURE_LAYOUT_UNKNOWN = 0, D3D12_TEXTURE_LAYOUT_ROW_MAJOR = 1 };
enum D3D12_RESOURCE_FLAGS { D3D12_RESOURCE_FLAG_NONE = 0, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS = 4 };
struct DXGI_SAMPLE_DESC {
    UINT Count, Quality;
};
struct D3D12_RESOURCE_DESC {
    D3D12_RESOURCE_DIMENSION Dimension;
    uint64_t Alignment, Width;
    UINT Height;
    uint16_t DepthOrArraySize, MipLevels;
    int Format;
    DXGI_SAMPLE_DESC SampleDesc;
    D3D12_TEXTURE_LAYOUT Layout;
    D3D12_RESOURCE_FLAGS Flags;
};
enum D3D12_HEAP_FLAGS { D3D12_HEAP_FLAG_NONE = 0 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_COMMON = 0 };
struct D3D12_RANGE {
    size_t Begin, End;
};
struct ID3D12Resource;
void released(ID3D12Resource* r);   // (the model's: a mirror's buffer released)
struct ID3D12Resource {
    std::vector<uint8_t> bytes;   // (a mirror's memory)
    uint64_t lo = 0, hi = 0;      // (a pool's guest range)
    bool freed = false, closed = false;   // (a pool the nodes runs made: the game freed it; it closed, its node forgotten)
    int freed_at = 0;                     // (the submit the game freed it at)
    HRESULT Map(UINT, const D3D12_RANGE*, void** p) {
        *p = bytes.data();
        return 0;
    }
    void Release() {
        released(this);
        delete this;
    }
};
template <class T>
struct Ref {
    T* p = nullptr;
    Ref() = default;
    Ref(const Ref&) = delete;
    Ref& operator=(const Ref&) = delete;
    ~Ref() { reset(); }
    T* get() const { return p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
    T** put() {
        reset();
        return &p;
    }
    void reset() {
        delete p;
        p = nullptr;
    }
};
struct FakeDevice {
    bool heaps = true;
    HRESULT CheckFeatureSupport(D3D12_FEATURE, void* data, UINT) {
        static_cast<D3D12_FEATURE_DATA_D3D12_OPTIONS16*>(data)->GPUUploadHeapSupported = heaps;
        return 0;
    }
    HRESULT CreateCommittedResource(const D3D12_HEAP_PROPERTIES* hp, D3D12_HEAP_FLAGS, const D3D12_RESOURCE_DESC* rd,
                                    D3D12_RESOURCE_STATES, const void*, int, void** out) {
        if (hp->Type != D3D12_HEAP_TYPE_GPU_UPLOAD || rd->Dimension != D3D12_RESOURCE_DIMENSION_BUFFER) return -1;
        ID3D12Resource* r = new ID3D12Resource;
        r->bytes.assign(rd->Width, 0xCD);   // (what a mirror holds before it is filled)
        *out = r;
        return 0;
    }
};

struct FakeFence {
    uint64_t done = 0;   // (the timeline value the GPU passed)
    uint64_t GetCompletedValue() const { return done; }
};

namespace d3d {   // (as the source has them: logf is not math.h's)
FakeDevice fake;
FakeFence fence;
struct {
    FakeDevice* dev = &fake;
    FakeFence* fence = &d3d::fence;
    uint64_t signaled = 0;   // (the last value signaled: one a submit)
    bool lost = false;
} dev;
bool ready = true;
std::vector<std::string> logged;
void logf(const char* f, ...) {
    char b[1024];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    logged.push_back(b);
}
void log_long(const std::string& s) { logged.push_back(s); }   // (d3d_device.cpp: a line past a kilobyte in pieces)
template <class... A>
void name_object(ID3D12Resource*, const char*, A...) {}
enum Work { kWorkCollect };   // (d3d_internal.h's: the collections' time, the frame trace's collect_ms)
void work_add(Work, int64_t, int64_t) {}
@env@
struct ListSwitches {
    bool mirrors = false;
    bool pointer_marks = true;
    bool store_marks = true;
    bool back_marks = true;
};
ListSwitches open_list;   // (the open list's switches)
const ListSwitches& list_switches() { return open_list; }

// ---- guest memory and the host's write watch
constexpr uint64_t kGuestBytes = 8u << 20;
std::vector<uint8_t> guest(kGuestBytes);
std::set<uint32_t> watched;   // (the pages the CPU wrote since the watch was last read)
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
uint8_t* host_guest_base(void) { return guest.data(); }
int64_t host_collect_written(uint32_t** pages) {
    *pages = static_cast<uint32_t*>(malloc(sizeof(uint32_t) * (watched.size() + 1)));
    int64_t n = 0;
    for (uint32_t p : watched) (*pages)[n++] = p;
    watched.clear();
    return n;
}
void host_free_pages(uint32_t* pages) { free(pages); }
uint32_t maps_gen = 1;   // (the host's: moved on as the game makes or frees a pool)
uint32_t host_maps_generation(void) { return maps_gen; }

// ---- the game's pools: their buffers opened in place, and whether the game has each now
ID3D12Resource pools[4];
bool alive[4] = {true, true, true, true};
int64_t touched = 0;   // (the times a walk over the mirrors reached the node of a pool that closed: forgotten, mirror_forget)
bool inplace_current(ID3D12Resource* buf, uint64_t, uint64_t) {
    touched += buf->closed;
    for (int i = 0; i < 4; i++)
        if (buf == &pools[i]) return alive[i];
    return !buf->freed;   // (a pool the nodes runs made)
}
uint64_t pool_start(uint64_t gpu) {
    for (int i = 0; i < 4; i++)
        if (alive[i] && gpu >= pools[i].lo && gpu < pools[i].hi) return pools[i].lo;
    return 0;
}
std::map<const ID3D12Resource*, uint64_t> last_read;   // (a mirror's buffer: the timeline value of the last list that read it)
int64_t releases = 0, early = 0;
void note_released(ID3D12Resource* r) {
    releases++;
    if (const auto it = last_read.find(r); it != last_read.end() && fence.done < it->second) early++;
    last_read.erase(r);
}

void mirrors_collected(uint32_t before);
void homes_collected(uint32_t before) { mirrors_collected(before); }   // (its first line, as the source's: checked there)
namespace {
@tracking@
}  // namespace
@collect@
@generation@
@since@
@runs@

// ---- the page table's twin over the mirrors (RX_D3D12_MIRROR_PAGES): none here
void mirror_pages_range(uint64_t, uint64_t) {}
struct Mirror;
void mirror_pages_mirror(ID3D12Resource* pool, const Mirror&, bool) { touched += pool->closed; }
void mirror_pages_due() {}

// ---- the mirrors' map (the source's std::unordered_map): its walks count the nodes they pass (a lookup none), and a node's
// memory is never handed out again, so one forgotten keeps what it held: a walk that still reaches it is told by the
// stand-ins (touched), not by a crash
int64_t node_steps = 0;
template <class T>
struct Kept {
    using value_type = T;
    Kept() = default;
    template <class U>
    Kept(const Kept<U>&) {}
    T* allocate(size_t n) { return static_cast<T*>(::operator new(n * sizeof(T))); }
    void deallocate(T*, size_t) {}
    template <class U>
    bool operator==(const Kept<U>&) const { return true; }
    template <class U>
    bool operator!=(const Kept<U>&) const { return false; }
};
template <class K, class V>
struct NodeMap {
    using Map = std::unordered_map<K, V, std::hash<K>, std::equal_to<K>, Kept<std::pair<const K, V>>>;
    Map map;
    struct iterator {
        typename Map::iterator i;
        auto& operator*() const { return *i; }
        auto* operator->() const { return &*i; }
        iterator& operator++() {
            node_steps++;
            ++i;
            return *this;
        }
        bool operator==(const iterator& o) const { return i == o.i; }
        bool operator!=(const iterator& o) const { return i != o.i; }
    };
    iterator begin() { return {map.begin()}; }
    iterator end() { return {map.end()}; }
    iterator find(const K& k) { return {map.find(k)}; }
    std::pair<iterator, bool> try_emplace(const K& k) {
        const auto [i, fresh] = map.try_emplace(k);
        return {iterator{i}, fresh};
    }
    void erase(iterator it) { map.erase(it.i); }
    bool empty() const { return map.empty(); }
};

// ---- pool_closing's other holders of a pool: no live copies and no homes here
struct LiveRange {
    void* pool;
};
struct {
    std::vector<LiveRange> v;
} live;
struct Home {
    void* pool;
    bool live;
};
struct {
    std::map<uint64_t, Home> m;
    void drop(uint64_t lo) { m.erase(lo); }
} homes;

// ---- the mirrors, as the source has them
@mirrors@
}  // namespace d3d
using namespace d3d;
void released(ID3D12Resource* r) { d3d::note_released(r); }

static int bad = 0;
static void check(bool ok, const char* what, long long a = 0, long long b = 0) {
    if (!ok && bad++ < 20) std::printf("FAIL: %s (%lld, %lld)\n", what, a, b);
}

int main(int argc, char** argv) {
    // argv: GPU upload heaps (0 or 1); the run: model, off (the model, RX_D3D12_MIRRORS=0), cap, audit-clean, audit-miss,
    // audit-gpu
    fake.heaps = atoi(argv[1]) != 0;
    const std::string run = argv[2];
    host_table.guest_base = host_guest_base;
    host_table.collect_written = host_collect_written;
    host_table.free_pages = host_free_pages;
    host_table.maps_generation = host_maps_generation;
    // four pools, 64 KB aligned; a page of the third the model's CPU and GPU never write: the audit's missed write goes there
    const uint64_t ranges[4][2] = {{0x100000, 0x180000}, {0x200000, 0x300000}, {0x300000, 0x340000}, {0x400000, 0x800000}};
    for (int i = 0; i < 4; i++) pools[i].lo = ranges[i][0], pools[i].hi = ranges[i][1];
    const uint64_t quiet = 0x338000;   // (a page of pool 2)
    const uint64_t quiet3 = 0x6f0000;   // (a page of pool 3, a pointer table's: the store through it goes there)
    // the buffers GPU work writes, as the game's few: some each submit
    const uint64_t gpu_buffers[5][2] = {{0x110000, 0x110400}, {0x2ff000, 0x300000}, {0x301234, 0x305678}, {0x400000, 0x480000},
                                        {0x7fff00, 0x800000}};
    std::mt19937_64 rng(2111202601);
    for (uint64_t i = 0; i < kGuestBytes; i++) guest[i] = (uint8_t)rng();
    std::set<uint32_t> pending;   // (the pages the CPU wrote in the freed pool: their marks wait for a collection over them)
    const auto pick = [&](int& which, uint64_t& lo, uint64_t& hi, uint64_t most) {
        which = (int)(rng() % 4);
        const ID3D12Resource& p = pools[which];
        const uint64_t n = 4 + rng() % most;
        lo = p.lo + rng() % (p.hi - p.lo - n);
        hi = lo + n;
    };
    const auto cpu_write = [&](bool watch) {
        int w;
        uint64_t lo, hi;
        pick(w, lo, hi, rng() % 4 ? 300 : 9000);
        if ((lo < quiet + 4096 && quiet < hi) || (lo < quiet3 + 4096 && quiet3 < hi)) return;
        for (uint64_t a = lo; a < hi; a++) guest[a] = (uint8_t)rng();
        if (watch)
            for (uint64_t p = lo >> 12; p <= (hi - 1) >> 12; p++) (alive[w] ? watched : pending).insert((uint32_t)p);
    };
    int64_t reads = 0, taken = 0, gpu_writes = 0, pointer_taken = 0;
    std::set<int> pointer_pools;   // (the pools a pointer table names: marked apart, whole)
    bool missed_made = false;
    // (the nodes runs: pools the game makes over the first megabyte, reads at once and now and then, and frees 10 to 70
    // submits later (one in eight 1 to 4 later, often before a present made its mirror), about 20,000, as its thousands.
    // Each keeps its node of mirrors until it closes (pool_closing, at a present after mirrors_make): at once
    // (RX_D3D12_KEEP_RETIRED=0: its node may still want a mirror), 600 submits later (the wait), or never (=1); or it is
    // made again at its start before it closes (the same buffer: its first read wants a new mirror))
    const bool nodes = run == "nodes" || run == "nodes-cap";
    std::mt19937_64 rng2(2511202602);   // (their own draws: the four pools' model draws as the model run's)
    struct Churn {
        ID3D12Resource* buf;
        int made, frees;    // (the submits it is made (again) at and freed at)
        int closes = -1;    // (freed: the submit it closes from, or is made again at)
    };
    std::deque<ID3D12Resource> churn_bufs;   // (their buffers, never moved)
    std::vector<Churn> churning, closing, coming_back;   // (the game has them; freed, to close; freed, to be made again)
    int64_t churn_reads = 0, churn_taken = 0, forgot = 0, forgot_waiting = 0, refused_then_made = 0, freed_held = 0,
            made_again = 0, unmirrored = 0;
    std::set<const ID3D12Resource*> refused_seen;   // (pools seen refused for room, not made since)
    // (each collection and present: the nodes its walks passed, against twice those with a mirror or wanting one)
    struct {
        int64_t calls = 0, steps = 0, over = 0, worst = 0, worst_bound = 0, most = 0;
    } walks;
    const auto walked = [&](auto&& f) {
        int64_t held = 0, waiting = 0;
        for (const auto& [pool, m] : mirrors.map) held += m.buf.get() != nullptr, waiting += !m.buf.get() && m.wanted && !m.failed;
        walks.most = std::max<int64_t>(walks.most, (int64_t)mirrors.map.size());
        const int64_t before = node_steps;
        f();
        const int64_t steps = node_steps - before, bound = 2 * (held + waiting) + 8;
        walks.calls++, walks.steps += steps;
        if (steps > bound) {
            walks.over++;
            if (steps > walks.worst) walks.worst = steps, walks.worst_bound = bound;
        }
    };
    if (run == "cap") {   // (the second pool mirrored first: the whole room, which the others get once it is given up)
        int64_t n = 0;
        mirror_read(&pools[1], pools[1].lo, pools[1].hi, pools[1].lo, pools[1].lo + 16, &n);
        mirrors_make();
    }
    for (int submit = 0; submit < 3000; submit++) {
        if (submit == 1200) alive[1] = false, maps_gen++;   // (the game frees the second pool)
        if (submit == 2000) {   // (and makes it again at the same start: the marks of what it wrote there meanwhile, collected)
            alive[1] = true, maps_gen++;
            watched.insert(pending.begin(), pending.end());
            pending.clear();
        }
        if (submit == 1999) {
            const auto it = mirrors.find(&pools[1]);
            check(it != mirrors.end() && !it->second.buf.get(), "the freed pool's mirror kept");
            if (run == "cap")
                for (int i : {0, 2}) {
                    const auto o = mirrors.find(&pools[i]);
                    check(o != mirrors.end() && o->second.buf.get(), "the room of a mirror given up not given to a pool refused before",
                          i);
                }
        }
        if (nodes) {
            const auto life = [&] { return rng2() % 8 ? 10 + (int)(rng2() % 60) : 1 + (int)(rng2() % 4); };
            for (int i = (int)(1 + rng2() % 12); i > 0; i--) {   // (pools made: each read at once, below)
                ID3D12Resource& b = churn_bufs.emplace_back();
                const uint64_t n = 4096 * (1 + rng2() % 16);
                b.lo = (rng2() % ((0x100000 - n) >> 12)) << 12, b.hi = b.lo + n;
                churning.push_back({&b, submit, submit + life()});
                maps_gen++;
            }
            size_t kept = 0;
            for (const Churn& c : coming_back) {   // (made again at its start: the same buffer)
                if (c.closes > submit) {
                    coming_back[kept++] = c;
                    continue;
                }
                c.buf->freed = false, maps_gen++, made_again++;
                churning.push_back({c.buf, submit, submit + life()});
            }
            coming_back.resize(kept);
            kept = 0;
            for (const Churn& c : churning) {   // (pools freed: each closes at once, 600 submits later or never, or comes back)
                if (c.frees > submit) {
                    churning[kept++] = c;
                    continue;
                }
                c.buf->freed = true, c.buf->freed_at = submit, maps_gen++;
                const int how = (int)(rng2() % 4);
                if (how == 3) coming_back.push_back({c.buf, c.made, c.frees, submit + 1 + (int)(rng2() % 100)});
                else if (how) closing.push_back({c.buf, c.made, c.frees, how == 1 ? submit : submit + 600});
            }
            churning.resize(kept);
            for (int i = (int)(rng2() % 4); i > 0; i--) {   // (the CPU writing over them: collected at the submit's start)
                const uint64_t lo = rng2() % (0x100000 - 300), hi = lo + 4 + rng2() % 296;
                for (uint64_t a = lo; a < hi; a++) guest[a] = (uint8_t)rng2();
                for (uint64_t p = lo >> 12; p <= (hi - 1) >> 12; p++) watched.insert((uint32_t)p);
            }
        }
        for (int i = (int)(rng() % 4); i > 0; i--) cpu_write(true);
        walked([] { memory_collect_written(); });   // (the submit's start)
        open_list.mirrors = rng() % 5 != 0;
        open_list.pointer_marks = run == "audit-pointer" || rng() % 3 != 0;   // (the audit's: kept, so only it looks there)
        for (int op = (int)(rng() % 24); op > 0; op--) {
            if (rng() % 6 == 0) {   // (GPU work: marked as it is recorded, then written in place)
                if (submit >= 100 && rng() % 4 == 0) {   // (a stage that binds a pointer table's pools: marked apart, not written)
                    const int w = rng() % 2 ? 2 : 3;
                    pointer_mark(pools[w].lo, pools[w].hi);
                    pointer_pools.insert(w);
                    continue;
                }
                const uint64_t* b = gpu_buffers[rng() % 5];
                if (b == gpu_buffers[2] && submit < 1000) continue;   // (one that GPU work starts writing late: a mirror marked after it was read)
                uint64_t lo = b[0] + rng() % 64, hi = std::max(lo + 4, b[1] - rng() % 64);
                if (rng() % 64 == 0) {   // (now and then somewhere else, over or past what is marked)
                    int w;
                    pick(w, lo, hi, 6000);
                    if ((lo < quiet + 4096 && quiet < hi) || (lo < quiet3 + 4096 && quiet3 < hi) || !alive[w]) continue;
                }
                if (!alive[1] && lo < pools[1].hi && pools[1].lo < hi) continue;   // (no GPU work in the freed pool)
                const int set = (int)(rng() % 3);   // (whose mark: a written storage buffer's, a stage's that stores global
                                                    // memory, a live copy's that went back)
                if (set == 0) mirror_mark(lo, hi);
                else if (set == 1) store_mark(lo, hi);
                else back_mark(lo, hi);
                for (uint64_t a = lo; a < hi; a++) guest[a] = (uint8_t)rng();
                gpu_writes++;
                continue;
            }
            int w;
            uint64_t lo, hi;
            pick(w, lo, hi, rng() % 3 ? 2048 : 65536);
            if (!alive[w]) continue;   // (no read reaches a freed pool)
            int64_t n = 0;
            ID3D12Resource* r = mirror_read(&pools[w], pools[w].lo, pools[w].hi, lo, hi, &n);
            reads++;
            if (r != &pools[w] && pointer_pools.count(w)) {   // (over a pointer table's pool, all of it marked apart)
                check(!open_list.pointer_marks, "a read over a pointer table's pool took a mirror in a list that keeps those marks",
                      (long long)lo);
                pointer_taken++;
            }
            if (r == &pools[w]) {
                check(n == 0, "a read in place counted as taking a mirror", (long long)lo);
                continue;
            }
            taken++;
            last_read[r] = dev.signaled + 1;   // (the open list's value)
            check(n == 1, "a read that took a mirror not counted", (long long)lo);
            check(open_list.mirrors, "a read took a mirror in a list that takes none", (long long)lo);
            check(r->bytes.size() == pools[w].hi - pools[w].lo, "a mirror of another size than its pool",
                  (long long)r->bytes.size());
            if (missed_made && ((lo < quiet + 4096 && quiet < hi) || (lo < quiet3 + 4096 && quiet3 < hi)))
                continue;   // (the write no one saw: the audit's)
            if (r->bytes.size() == pools[w].hi - pools[w].lo)
                check(!std::memcmp(r->bytes.data() + (lo - pools[w].lo), guest.data() + lo, hi - lo),
                      "a read took a mirror that differs from its pool", (long long)lo, (long long)(hi - lo));
        }
        for (const Churn& c : churning) {   // (the pools made since that the game has: a new one read, the others now and then)
            if (c.made != submit && rng2() % 3) continue;
            const uint64_t lo = c.buf->lo + rng2() % (c.buf->hi - c.buf->lo - 64), hi = lo + 4 + rng2() % 60;
            int64_t n = 0;
            ID3D12Resource* r = mirror_read(c.buf, c.buf->lo, c.buf->hi, lo, hi, &n);
            churn_reads++;
            if (r == c.buf) continue;
            churn_taken++;
            last_read[r] = dev.signaled + 1;
            check(n == 1 && open_list.mirrors, "a read of a pool made since took a mirror uncounted, or in a list that takes none",
                  (long long)lo);
            check(r->bytes.size() == c.buf->hi - c.buf->lo && !std::memcmp(r->bytes.data() + (lo - c.buf->lo), guest.data() + lo,
                                                                          hi - lo),
                  "a read of a pool made since took a mirror that differs from its pool", (long long)lo, (long long)(hi - lo));
        }
        if (rng() % 3 == 0) cpu_write(true);   // (written after the collection: collected at the next submit)
        if (run == "audit-miss" && submit == 1500 && !missed_made) {   // (a write the watch never saw)
            guest[quiet + 100] ^= 0x5A;
            missed_made = true;
        }
        if (run == "audit-pointer" && submit == 1500 && !missed_made) {   // (a store through a pointer table's pool, in place)
            guest[quiet3 + 100] ^= 0x5A;
            missed_made = true;
        }
        if (run == "audit-gpu" && submit >= 1500 && !missed_made)   // (GPU work writing the mirror, not its pool)
            if (const auto it = mirrors.find(&pools[2]); it != mirrors.end() && it->second.cpu) {
                it->second.cpu[quiet - it->second.lo + 100] ^= 0x5A;
                missed_made = true;
            }
        dev.signaled++;   // (the submit's list sent: the GPU passes it 64 submits later, after the 8 presents a freed
        fence.done = dev.signaled > 64 ? dev.signaled - 64 : 0;   // pool's mirror may wait to be given up)
        if (submit % 5 != 4) continue;
        walked([] { mirrors_make(); });   // (a present: the mirrors, then the pools due closed, d3d_memory.cpp pools_present)
        size_t kept = 0;
        for (const Churn& c : closing) {
            const auto it = mirrors.find(c.buf);
            const bool had = it != mirrors.end(), waiting = had && !it->second.buf.get() && it->second.wanted && !it->second.failed;
            if (c.closes > submit || !pool_closing(c.buf)) {   // (not yet, or its mirror not given up yet)
                closing[kept++] = c;
                continue;
            }
            c.buf->closed = true, forgot += had, forgot_waiting += waiting;
        }
        closing.resize(kept);
        if (run == "nodes")   // (no cap: each pool the game has, read since it was made (again), has its mirror now)
            for (const Churn& c : churning)
                if (const auto it = mirrors.find(c.buf); it == mirrors.end() || !it->second.buf.get()) unmirrored++;
        for (const auto& [pool, m] : mirrors.map) {   // (a pool refused for room, made once there is room)
            if (m.buf.get())   // (and a pool the game freed: its mirror given up at the first give-up since, none made after)
                refused_then_made += (int64_t)refused_seen.erase(pool), freed_held += pool->freed && submit - pool->freed_at > 45;
            else if (m.refused) refused_seen.insert(pool);
        }
    }
    int64_t made = 0, held_all = 0;   // (the bytes of the four pools' mirrors, of all mirrors)
    for (const auto& [pool, m] : mirrors.map)
        if (m.buf.get()) held_all += (int64_t)(m.hi - m.lo);
    for (ID3D12Resource& p : pools)
        if (const auto it = mirrors.find(&p); it != mirrors.end() && it->second.buf.get())
            made += (int64_t)(it->second.hi - it->second.lo);
    const auto logs = [&](const char* text) {
        int64_t n = 0;
        for (const std::string& l : logged) n += l.find(text) != std::string::npos;
        return n;
    };
    const int64_t misses = logs("RX_D3D12_MIRROR_AUDIT: missed:");
    const int64_t by_guest = logs("guest memory changed with no write found"), by_gpu = logs("the mirror changed since the CPU");
    if (!fake.heaps || run == "off") {   // (off: RX_D3D12_MIRRORS=0)
        check(taken == 0 && made == 0, "mirrors made with no GPU upload heaps, or switched off", (long long)taken,
              (long long)made);
    } else if (run == "cap" || run == "nodes-cap") {   // (RX_D3D12_MIRROR_MB=1, =8)
        check(held_all <= (run == "cap" ? 1 << 20 : 8 << 20), "more mirrors held than RX_D3D12_MIRROR_MB lets", (long long)held_all);
        check(taken > 1000, "too few reads took a mirror under the cap", (long long)taken);
        const auto it = mirrors.find(&pools[3]);
        check(run != "cap" || it == mirrors.end() || !it->second.buf.get(), "a pool larger than the cap mirrored");
    } else {
        // (audit-pointer: the lists all keep the pointer tables' marks, so the reads over those two pools stay in place)
        check(taken > (run == "audit-pointer" ? 5000 : 10000), "too few reads took a mirror", (long long)taken,
              (long long)reads);
        check(made == 0x80000 + 0x100000 + 0x40000 + 0x400000, "not every pool read mirrored", (long long)made);
        if (run != "audit-pointer")
            check(pointer_taken > 100, "too few reads over a pointer table's pool took a mirror in lists that leave those marks out",
                  (long long)pointer_taken);
    }
    if (run == "audit-clean" || run == "nodes")
        check(misses == 0 && by_gpu == 0, "the audit found a missed write or a changed mirror in a run with none", (long long)misses,
              (long long)by_gpu);
    if (run == "audit-miss")
        check(misses >= 1 && by_guest == misses && !by_gpu, "the audit missed the write the watch never saw, or took it for GPU work's",
              (long long)misses, (long long)by_guest);
    if (run == "audit-pointer")
        check(missed_made && misses >= 1 && logs("in a pointer table's pool") >= 1 && !by_gpu,
              "the audit missed a store through a pointer table's pool, or did not say it was there", (long long)misses,
              (long long)by_gpu);
    if (run == "audit-gpu")
        check(missed_made && by_gpu >= 1 && misses == 0, "the audit missed GPU work's write into a mirror, or took it for a missed "
              "write of guest memory's", (long long)misses, (long long)by_gpu);
    check(gpu_writes > 1000, "too few GPU writes", (long long)gpu_writes);
    if (fake.heaps && run != "off") check(releases >= 1, "no mirror given up", (long long)releases);
    check(early == 0, "a mirror given up released while the GPU may still read it", (long long)early);
    check(walks.over == 0, "a walk over the mirrors passed the nodes of pools with no mirror and none wanted: the nodes one call's "
          "walks passed, and twice those held or waiting then (+8)", (long long)walks.worst, (long long)walks.worst_bound);
    check(touched == 0, "a walk over the mirrors reached the node of a pool that closed (forgotten)", (long long)touched);
    check(freed_held == 0, "a mirror held for a pool the game freed more than 9 presents before: kept past the give-up, or "
          "made after it", (long long)freed_held);
    if (nodes) {
        check(unmirrored == 0, "a pool read since it was made (again) has no mirror after a present with room", (long long)unmirrored);
        check(made_again > 2000, "too few pools made again over the same buffer", (long long)made_again);
        check(walks.most > 3000, "too few nodes of pools the game freed: the run shows nothing", (long long)walks.most);
        check(forgot > 5000, "too few nodes forgotten as their pools closed", (long long)forgot);
        check(churn_taken > (run == "nodes" ? 100000 : 10000), "too few reads of the pools made since took a mirror",
              (long long)churn_taken, (long long)churn_reads);
        if (run == "nodes-cap") {   // (what the cap adds: nodes that wait, some forgotten meanwhile)
            check(forgot_waiting > 1000, "too few nodes forgotten while they waited for a mirror: the run shows nothing",
                  (long long)forgot_waiting);
            check(refused_then_made > 1000, "too few pools refused for room made once there was room", (long long)refused_then_made);
        }
    }
    if (bad) return 1;
    std::printf("ok: %lld reads, %lld from mirrors (%lld over a pointer table's pool), %lld GPU writes, %lld bytes of mirrors\n",
                (long long)reads, (long long)taken, (long long)pointer_taken,
                (long long)gpu_writes, (long long)made);
    if (nodes)
        std::printf("ok: %zu pools made since (%lld made again), %lld reads of them (%lld from mirrors), %lld nodes at most, %lld "
                    "forgotten (%lld waiting), %lld refused then made; %lld walks passed %lld nodes\n",
                    churn_bufs.size(), (long long)made_again, (long long)churn_reads, (long long)churn_taken, (long long)walks.most,
                    (long long)forgot, (long long)forgot_waiting, (long long)refused_then_made, (long long)walks.calls,
                    (long long)walks.steps);
    return 0;
}
"""

RUNS = [   # (GPU upload heaps, the run, the environment)
    (1, "model", {}),
    (1, "off", {"RX_D3D12_MIRRORS": "0"}),
    (0, "model", {}),
    (1, "model", {"RX_D3D12_MIRRORS": "1"}),
    (1, "model", {"HOS_AB": "RX_D3D12_MIRRORS=1,3,240"}),
    (0, "model", {"RX_D3D12_MIRRORS": "1"}),
    (1, "cap", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_MB": "1"}),
    (1, "audit-clean", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_AUDIT": "1"}),
    (1, "audit-miss", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_AUDIT": "1"}),
    (1, "audit-gpu", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_AUDIT": "1"}),
    (1, "audit-pointer", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_AUDIT": "1"}),
    (1, "nodes", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_AUDIT": "1"}),
    (1, "nodes-cap", {"RX_D3D12_MIRRORS": "1", "RX_D3D12_MIRROR_MB": "8"}),
]

BROKEN = [
    ("the mirrors off unless asked", 'env_int("RX_D3D12_MIRRORS", 1) != 0 ||', 'env_on("RX_D3D12_MIRRORS") ||'),
    ("RX_D3D12_MIRRORS=0 ignored", 'env_int("RX_D3D12_MIRRORS", 1) != 0 ||', "true ||"),
    ("the CPU's writes never copied in", "mirror_fill(m, a, b), mst.synced += (int64_t)(b - a);",
     "(void)a, mst.synced += (int64_t)(b - a);"),
    ("a collection read from the wrong generation", "memory_written_runs(m.lo, m.hi - m.lo, before, &runs);",
     "memory_written_runs(m.lo, m.hi - m.lo, before + 1, &runs);"),
    ("GPU work's pages never marked", "if (!mirrors_wanted() || lo >= hi) return 0;\n    const uint64_t added = mark_pages(gpu_pages",
     "return 0;\n    const uint64_t added = mark_pages(gpu_pages"),
    ("a mark short of its last page", "hi = (hi + 0xFFF) & ~0xFFFull;", "hi = hi & ~0xFFFull;"),
    ("a wider mark stopped by a narrower one", "if (before->second >= hi) return 0;", "if (before->second >= lo) return 0;"),
    ("gpu_wrote blind to a mark that starts inside the read", "return it != gpu_pages.end() && it->first < hi;", "return false;"),
    ("gpu_wrote blind to the mark the read starts in",
     "if (it != gpu_pages.begin() && std::prev(it)->second > lo) return true;\n", ""),
    ("a mirror's marks looked at once only", "if (m.marks != marks_gen)\n        m.marked",
     "if (m.marks == 0)\n        m.marked"),
    ("a read redirected whatever the list's switch", "    if (!list_switches().mirrors) return pool;\n", ""),
    ("a stage's that stores global memory marks ignored",
     "    if (list_switches().store_marks && marked_in(store_pages, lo, hi)) return true;\n", ""),
    ("a live copy's that went back marks ignored",
     "    if (list_switches().back_marks && marked_in(back_pages, lo, hi)) return true;\n", ""),
    ("a mirror's marks blind to the live copies that went back",
     "marked_in(store_pages, lo, hi) || marked_in(back_pages, lo, hi);", "marked_in(store_pages, lo, hi);"),
    ("a pointer table's pools' marks ignored",
     "    if (list_switches().pointer_marks && marked_in(pointer_pages, lo, hi)) return true;\n", ""),
    ("a pointer table's pools' marks kept whatever the list's switch",
     "if (list_switches().pointer_marks && marked_in(pointer_pages, lo, hi))", "if (marked_in(pointer_pages, lo, hi))"),
    ("a mirror's marks blind to a pointer table's pools",
     "m.marked = gpu_marked(m.lo, m.hi) || marked_in(pointer_pages, m.lo, m.hi)", "m.marked = gpu_marked(m.lo, m.hi)"),
    ("a pointer table's pools' marks taken for GPU work's own", "const uint64_t added = mark_pages(pointer_pages, lo, hi);",
     "const uint64_t added = mark_pages(gpu_pages, lo, hi);"),
    ("an audit blind to a pointer table's pool", "if (!known(m, p) || gpu_marked(p, p + 4096) ||",
     "if (!known(m, p) || gpu_wrote(p, p + 4096) ||"),
    ("a mirror filled from the wrong place", "std::memcpy(m.cpu + (a - m.lo), g + a, b - a);",
     "std::memcpy(m.cpu + (a - m.lo), g + a + 16, b - a - 16);"),
    ("mirrors made without GPU upload heaps", "if (!heap || !g) return;", "if ((!heap && false) || !g) return;"),
    ("the cap ignored", "if (held + n > cap) {", "if (held + n > cap && false) {"),
    ("an audit that never logs", "if (told_missed < 40) {", "if (told_missed < 0) {"),
    ("an audit that never reads the mirrors back", "if (page_sum(back, bytes(m, p)) == m.sums[(p - m.lo) >> 12]) return;",
     "if ((void)back, true) return;"),
    ("a freed pool's mirror kept", "if (inplace_current(h.first, m.lo, m.hi)) {", "if (true) {"),
    ("a mirror given up released while the GPU may read it", "if (d.first > done) dying[kept++] = d;",
     "if ((void)done, false) dying[kept++] = d;"),
    ("the room of a mirror given up never back", "held -= m.hi - m.lo, dropped_all++", "dropped_all++"),
    ("a pool made again never mirrored again", "return m.wanted = true, pool;", "return pool;"),
    ("a collection that walks every node",
     "    for (const auto& h : mirrors_held) {\n        Mirror& m = *h.second;\n        runs.clear();",
     "    for (auto& [pool, node] : mirrors) {\n        Mirror& m = node;\n        if (!m.cpu) continue;\n"
     "        runs.clear();"),
    ("a pool wanting a mirror left off the waiting list", "m.waiting = true, mirrors_waiting.push_back({pool, &m});",
     "m.waiting = true;"),
    ("a mirror made left out of those held", "        mirrors_held.push_back(w);\n", ""),
    ("a pool refused for room dropped from the waiting list", "mst.refused++;\n            mirrors_waiting[waits++] = w;",
     "mst.refused++;"),
    ("a mirror made still marked waiting", "        m.waiting = false;\n        D3D12_HEAP_PROPERTIES hp{};",
     "        D3D12_HEAP_PROPERTIES hp{};"),
    ("a node dropped from the waiting list still marked waiting",
     "if (m.buf || !m.wanted || m.failed) {   // (wanted no more: its pool freed)\n            m.waiting = false;",
     "if (m.buf || !m.wanted || m.failed) {   // (wanted no more: its pool freed)"),
    ("a pool freed while waiting still made", "if (m->wanted && !inplace_current(pool, m->lo, m->hi)) m->wanted = false;",
     "if (false && m->wanted && !inplace_current(pool, m->lo, m->hi)) m->wanted = false;"),
    ("a node forgotten left on the waiting list", "    if (m->waiting)\n        mirrors_waiting.erase(",
     "    if (false)\n        mirrors_waiting.erase("),
]

# the wiring, read from the source: (where, what must be there, why)
MARK_VIEW = ("void mark_view(const Stage& st, const Shader::StorageBufferDescriptor& d, uint32_t k, uint64_t lo, uint64_t hi, "
             "uint64_t key) {")
WIRING = [
    ("void homes_collected(uint32_t before) {", "    mirrors_collected(before);", "each collection copies into the mirrors"),
    ("void draws_frame_end() {", "    mirrors_make();", "each present makes the mirrors wanted"),
    ("bool geometry_in_place(", "if (mirrors_wanted()) r = mirror_read(r, addr - at, addr + avail, addr, addr + bytes, &mst.geo);",
     "a draw's indices and vertices ask mirror_read for their own range"),
    ("bool storage_view(", "const bool stored = d.is_written || st.info.stores_global_memory;",
     "a stage that stores global memory may store through any storage buffer it binds"),
    ("bool storage_view(", "if (mirrors_wanted() && viewed == in && (!stored || gpu_pool))\n"
     "                if (ID3D12Resource* m = mirror_read(in, base - offset, base + avail, base, end, &mst.ssbo); m != in) {",
     "only a storage buffer in place no stage may store through asks mirror_read, or a pointer table's pool in a list that "
     "leaves those marks out"),
    ("bool storage_view(", "const bool gpu_pool = d.cbuf_index == 0 && d.cbuf_offset == 0x880 && d.count == 3 && "
     "!list_switches().pointer_marks;", "a pointer table's pool is the GPU's only in a list that leaves those marks out"),
    ("void live_prepare(", "if (!d.is_written && !st.info.stores_global_memory) continue;",
     "a program's storage buffers it may store through are marked, a stage that stores global memory's all of them"),
    ("void live_prepare(", "if (inplace_range(s, st, d, k, &lo, &hi)) mark_view(st, d, k, lo, hi, p.key);",
     "a program's written storage buffers are marked before its views"),
    ("void live_back(", "if (r.dirty) mark_back(r.lo, r.hi);", "a live copy going back is marked"),
    ("void mark_back(uint64_t lo, uint64_t hi) {", "mark_count(kReadGeometry, kMarkBack, back_mark(lo, hi));",
     "a live copy going back is marked as GPU work's own, apart"),
    (MARK_VIEW, "const bool pointers = d.cbuf_index == 0 && d.cbuf_offset == 0x880 && d.count == 3, "
     "stores = st.info.stores_global_memory;",
     "a pointer table's pools are told by their descriptor (c0+0x880, three entries)"),
    (MARK_VIEW, "const uint64_t added = pointers ? pointer_mark(lo, hi) : stores ? store_mark(lo, hi) : mirror_mark(lo, hi);",
     "a pointer table's pools are marked apart, a stage's that stores global memory apart, every other storage buffer as GPU "
     "work's own"),
]


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=600, env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


def build(cxx, folder, cuts, name):
    text = HARNESS
    for key, value in cuts.items():
        text = text.replace("@%s@" % key, value)
    (folder / (name + ".cpp")).write_text(text, encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-I", str(ROOT / "gpu" / "vk"), str(folder / (name + ".cpp")),
                   "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    return exe, (None if rc == 0 else out)


def check(cxx, folder, cuts, name, every=True):
    """What is wrong with the mirrors built from these cuts (none: they do what the docstring says): every run's, or a broken
    variant's up to its first failing run"""
    exe, error = build(cxx, folder, cuts, name)
    if error:
        return ["it does not build:\n" + error[:3000]]
    problems = []
    for heaps, what, env in RUNS:
        e = {k: v for k, v in os.environ.items() if not k.startswith("RX_D3D12_") and k != "HOS_AB"}
        e.update(env)
        rc, out = run([str(exe), str(heaps), what], env=e)
        if rc:
            problems.append("%s, %s, %s: %s" % (what, env, "GPU upload heaps" if heaps else "no GPU upload heaps", out[:800]))
            if not every:
                break
    return problems


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each broken variant's first failure")
    args = p.parse_args()
    draw = DRAW.read_text(encoding="utf-8")
    memory = MEMORY.read_text(encoding="utf-8")
    device = DEVICE.read_text(encoding="utf-8")
    failed = []
    for where, what, why in WIRING:
        body = block(draw, where)
        if what not in body:
            failed.append("the wiring: %s (%r is not in %s)" % (why, what.strip()[:100], where))
    view = block(draw, "bool storage_view(")
    mark, ask = view.find("if (mirrors_wanted() && stored) mark_view(st, d, k, base, end, 0);"), view.find("mirror_read(")
    if mark < 0 or ask < 0 or mark > ask:
        failed.append("the wiring: a storage buffer a stage may store through is marked before a view may take a mirror")
    prepare = block(draw, "void live_prepare(")
    marking = prepare.find("mark_view(st, d, k, lo, hi, p.key)")
    if marking < 0 or marking > prepare.find("const bool takes"):
        failed.append("the wiring: live_prepare marks the program's written storage buffers first")
    mirrors = between(draw, "struct Mirror {", "/// Whether the mirrors are made and kept") + "\n".join(
        block(draw, m) for m in ("bool mirrors_wanted() {", "uint64_t mirror_mark(uint64_t lo, uint64_t hi) {",
                                 "uint64_t pointer_mark(uint64_t lo, uint64_t hi) {", "uint64_t store_mark(uint64_t lo, uint64_t hi) {",
                                 "uint64_t back_mark(uint64_t lo, uint64_t hi) {",
                                 "bool gpu_wrote(uint64_t lo, uint64_t hi) {", "ID3D12Resource* mirror_read(",
                                 "void mirror_forget(", "void mirrors_collected(uint32_t before) {", "void mirrors_audit() {",
                                 "void mirrors_make() {", "bool pool_closing(ID3D12Resource* buf) {"))
    # (the map's walks counted and its nodes kept: the harness's NodeMap)
    mirrors = mirrors.replace("std::unordered_map<ID3D12Resource*, Mirror>", "NodeMap<ID3D12Resource*, Mirror>")
    if "NodeMap<ID3D12Resource*, Mirror> mirrors;" not in mirrors:
        failed.append("the mirrors' map is no longer std::unordered_map<ID3D12Resource*, Mirror> mirrors: update the test")
    cuts = {
        "env": block(device, "bool env_on(const char* name) {") + "\n" + block(device, "int env_int(const char* name, int otherwise) {"),
        "tracking": between(memory, "constexpr uint64_t kPageShift = 12", "}  // namespace"),
        "collect": block(memory, "void memory_collect_written() {"),
        "generation": block(memory, "uint32_t memory_generation() {"),
        "since": block(memory, "bool memory_written_since(uint64_t guest, uint64_t size, uint32_t gen) {"),
        "runs": block(memory, "void memory_written_runs(uint64_t guest, uint64_t size, uint32_t gen,"),
        "mirrors": mirrors,
    }
    with tempfile.TemporaryDirectory(prefix="d3d12-mirrors-") as temporary:
        folder = Path(temporary)
        # (the mirrors and the broken variants built and run at once, each variant up to its first failing run; the
        # variants judged only when the mirrors pass)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, min(len(BROKEN) + 1, os.cpu_count() or 4))) as pool:
            base = pool.submit(check, args.cxx, folder, cuts, "mirrors")
            variants = []
            for i, (what, old, new) in enumerate(BROKEN):
                if cuts["mirrors"].count(old) != 1:
                    failed.append("the broken variant %r no longer applies (%r is not in the source once): update the test"
                                  % (what, old))
                    continue
                variants.append((what, pool.submit(check, args.cxx, folder,
                                                   dict(cuts, mirrors=cuts["mirrors"].replace(old, new)), "broken%d" % i, False)))
            problems = base.result()
            failed += ["the mirrors: " + x for x in problems]
            for what, future in variants:
                if problems:
                    future.cancel()
                    continue
                found = future.result()
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found[0].startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found[0]))
                elif args.verbose:
                    print("%s: %s" % (what, found[0].splitlines()[0][:200]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: every read from a VRAM mirror finds its pool's bytes over CPU writes, collections, GPU writes and a pool freed "
          "and made again; a freed pool's mirror given up once the GPU passed it, its room back; none without GPU upload heaps; "
          "the cap holds; the walks pass only the pools with a mirror or wanting one, among thousands of nodes; the audit finds a "
          "missed write and nothing else; the wiring is in the source; %d broken variants fail"
          % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
