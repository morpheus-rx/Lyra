// (longshot) The Direct3D 12 back end's view of the game's memory (docs/d3d12.md, section 5): the memory pools the game made, as
// host/nvdrv.c lists them, and which of their pages the CPU wrote when (the soft write watch: what a texture's upload checks).
// A virtual pool's pages (GPU addresses from 1 TB) are checked through where each is mapped now. For M2 the GPU reads what it
// draws with from copies (d3d_draw.cpp's upload ring); the pools opened in place (OpenExistingHeapFromAddress1, which dxprobe
// measured) come with the storage buffers.
#include "d3d_internal.h"

#include "../vk/page_table_census.h"   // (the page table's windows, as the shaders read it)

#include <algorithm>
#include <array>
#include <chrono>
#include <cstring>
#include <map>
#include <shared_mutex>

namespace d3d {
namespace {

struct Pool {
    uint64_t lo, hi;
};
std::shared_mutex pools_mu;
std::vector<Pool> pools;           // sorted by lo
// (what host/nvdrv.c's maps generation was when the table was read, 0: never: written under pools_mu, read without it)
std::atomic<uint32_t> pools_gen{0};

/// The table again when host/nvdrv.c's changed (pools_mu not held)
void pools_refresh() {
    const uint32_t g = host->maps_generation();
    if (g && g == pools_gen.load(std::memory_order_acquire)) return;
    {
        std::shared_lock lk(pools_mu);
        if (g && g == pools_gen.load(std::memory_order_relaxed)) return;
    }
    std::vector<std::array<uint64_t, 2>> list(8192);
    int n = host->gpu_pools(reinterpret_cast<uint64_t(*)[2]>(list.data()), (int)list.size());
    while (n >= (int)list.size()) {   // (more than it held: again, larger)
        list.resize(list.size() * 2);
        n = host->gpu_pools(reinterpret_cast<uint64_t(*)[2]>(list.data()), (int)list.size());
    }
    std::vector<Pool> next;
    next.reserve(n > 0 ? (size_t)n : 0);
    for (int i = 0; i < n; i++)
        if (list[i][1]) next.push_back({list[i][0], list[i][0] + list[i][1]});
    std::sort(next.begin(), next.end(), [](const Pool& a, const Pool& b) { return a.lo < b.lo; });
    std::unique_lock lk(pools_mu);
    pools.swap(next);
    pools_gen.store(g, std::memory_order_release);
}

const Pool* pool_of(uint64_t gpu) {   // (pools_mu held)
    auto it = std::upper_bound(pools.begin(), pools.end(), gpu, [](uint64_t a, const Pool& p) { return a < p.lo; });
    if (it == pools.begin()) return nullptr;
    --it;
    return gpu >= it->lo && gpu < it->hi ? &*it : nullptr;
}

// The uniform buffer updates the GPU's timeline has not written to memory yet (NOP_UPDATE_UB: the retire thread writes them once
// the GPU passed the work before them, d3d_replay.cpp). The draws' copies read memory with them on top, in the stream's order:
// the game updates a uniform buffer between the draws that read it (UpdateUniformBuffer is a copy in the command buffer)
struct Overlay {
    uint64_t value, dst;
    std::vector<uint8_t> data;   // (a copy: the record it came from goes once its value is replayed)
};
// (replay_mu, as everything that reads or updates them: no lock of their own. The draws read their constant words through
// ub_read 4 bytes at a time, and its lock took about a tenth of the replay thread's time at the save)
std::vector<Overlay> overlays;      // (replay_mu) in the replay's order
uint64_t ub_lo = ~0ull, ub_hi = 0;  // (replay_mu) what the live ones cover
uint64_t pruned_at = 0;             // (replay_mu) the replayed value they were last pruned at

/// Those in memory now gone
void prune() {
    const uint64_t done = replayed_now();
    if (done == pruned_at) return;
    pruned_at = done;
    overlays.erase(std::remove_if(overlays.begin(), overlays.end(), [&](const Overlay& o) { return o.value <= done; }),
                   overlays.end());
    ub_lo = ~0ull, ub_hi = 0;
    for (const Overlay& o : overlays) ub_lo = std::min(ub_lo, o.dst), ub_hi = std::max(ub_hi, o.dst + o.data.size());
}

// The CPU's writes to guest memory, page by page (gpu/vk/vk_memory.cpp memory_collect_written, without its submit-time captures):
// each page the collection finds written is stamped with that collection's generation, and each 2 MB region with the newest of
// its pages', which lets a check skip a large texture's clean regions without looking at their pages. 0: never written. All of it
// under replay_mu: submits collect, draws check
constexpr uint64_t kPageShift = 12, kChunkPages = 1u << 16, kRegionPages = 512, kPages = 1ull << 27;   // (512 GB of guest space)
std::vector<std::unique_ptr<uint32_t[]>> gen_chunks;   // (kPages / kChunkPages, each made when a page in it is first stamped)
std::vector<uint32_t> region_gen;
uint32_t gen_now = 1;
bool watch_absent = false;   // (the host has no write watch: what the CPU writes after a texture's first upload is not seen)

void stamp_page(uint64_t p, uint32_t g) {
    if (p >= kPages) return;
    if (gen_chunks.empty()) gen_chunks.resize(kPages / kChunkPages), region_gen.assign(kPages / kRegionPages, 0);
    auto& c = gen_chunks[p / kChunkPages];
    if (!c) {
        c.reset(new uint32_t[kChunkPages]);
        std::fill(c.get(), c.get() + kChunkPages, 0u);
    }
    c[p % kChunkPages] = g;
    region_gen[p / kRegionPages] = g;
}

}  // namespace

void memory_collect_written() {
    const auto t0 = std::chrono::steady_clock::now();
    uint32_t* pages = nullptr;
    const int64_t n = host->collect_written(&pages);
    if (n < 0 && !watch_absent) {
        watch_absent = true;
        logf("d3d12: the host has no write watch: textures are uploaded once, and what the CPU writes into them later is not seen");
    }
    if (n > 0) {
        const uint32_t g = ++gen_now;
        for (int64_t i = 0; i < n; i++) stamp_page(pages[i], g);
        homes_collected(g - 1);   // (RX_D3D12_HOME_TRACE=size:<hex>)
    }
    if (pages) host->free_pages(pages);
    static double ms;
    static int64_t calls, found;
    const int64_t took = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - t0).count();
    ms += (double)took / 1e6;
    work_add(kWorkCollect, took, std::max<int64_t>(n, 0) << kPageShift);   // (the frame trace's collect_ms)
    found += std::max<int64_t>(n, 0);
    if (++calls % 600 == 0) {   // (what the collection costs a submit)
        logf("d3d12: the CPU's writes collected: %.2f ms a submit, %.1f pages", ms / 600, found / 600.0);
        ms = 0, found = 0;
    }
}

uint32_t memory_generation() { return gen_now; }

bool memory_written_since(uint64_t guest, uint64_t size, uint32_t gen) {
    if (!size || gen_chunks.empty()) return false;
    const uint64_t p0 = guest >> kPageShift, p1 = std::min((guest + size - 1) >> kPageShift, kPages - 1);
    for (uint64_t r = p0 / kRegionPages; r <= p1 / kRegionPages && r < region_gen.size(); r++) {
        if (region_gen[r] <= gen) continue;
        const uint64_t a = std::max(p0, r * kRegionPages), b = std::min(p1, r * kRegionPages + kRegionPages - 1);
        const auto& c = gen_chunks[a / kChunkPages];   // (a region is within one chunk)
        if (!c) continue;
        for (uint64_t p = a; p <= b; p++)
            if (c[p % kChunkPages] > gen) return true;
    }
    return false;
}

void memory_written_runs(uint64_t guest, uint64_t size, uint32_t gen, std::vector<std::pair<uint64_t, uint64_t>>* runs) {
    if (!size || gen_chunks.empty()) return;
    const uint64_t end = guest + size, p0 = guest >> kPageShift, p1 = std::min((end - 1) >> kPageShift, kPages - 1);
    bool open = false;
    uint64_t from = 0;
    const auto close = [&](uint64_t p) {   // (a run that ends before page p)
        if (open) runs->push_back({std::max(from, guest), std::min(p << kPageShift, end)}), open = false;
    };
    for (uint64_t r = p0 / kRegionPages; r <= p1 / kRegionPages && r < region_gen.size(); r++) {
        const uint64_t a = std::max(p0, r * kRegionPages), b = std::min(p1, r * kRegionPages + kRegionPages - 1);
        const auto& c = gen_chunks[a / kChunkPages];   // (a region is within one chunk)
        if (region_gen[r] <= gen || !c) {
            close(a);
            continue;
        }
        for (uint64_t p = a; p <= b; p++) {
            if (c[p % kChunkPages] <= gen) close(p);
            else if (!open) from = p << kPageShift, open = true;
        }
    }
    close(p1 + 1);
}

bool memory_watched() { return !watch_absent; }

// (GPU addresses from 1 TB are NVN's virtual pools': host/nvn_native.c VBASE, each 64 KiB page mapped to guest memory of its own,
// and mapped again as the game moves sparse textures and its transient render targets)
constexpr uint64_t kVirtualBase = 1ull << 40, kVirtualPage = 0x10000;

bool storage_written_since(uint64_t gpu, uint64_t size, uint32_t gen) {
    if (gpu < kVirtualBase) return memory_written_since(gpu, size, gen);
    for (uint64_t at = gpu; at < gpu + size;) {
        const uint64_t next = std::min((at & ~(kVirtualPage - 1)) + kVirtualPage, gpu + size);
        if (const uint64_t g = host->gpu_guest(at); g && memory_written_since(g, next - at, gen)) return true;
        at = next;
    }
    return false;
}

uint64_t storage_mapping(uint64_t gpu, uint64_t size) {
    if (gpu < kVirtualBase || !size) return 0;
    uint64_t h = 0xcbf29ce484222325ull;
    for (uint64_t at = gpu & ~(kVirtualPage - 1); at < gpu + size; at += kVirtualPage) h = (h ^ host->gpu_guest(at)) * 0x100000001b3ull;
    return h;
}

uint32_t vmap_generation() { return host->vmap_generation ? host->vmap_generation() : 0; }

uint64_t pool_start(uint64_t gpu) {
    pools_refresh();
    std::shared_lock lk(pools_mu);
    const Pool* p = pool_of(gpu);
    return p ? p->lo : 0;
}

uint64_t pool_end(uint64_t gpu) {
    pools_refresh();
    std::shared_lock lk(pools_mu);
    const Pool* p = pool_of(gpu);
    return p ? p->hi : 0;
}

void ub_read(uint64_t gpu, void* out, size_t n) {
    if (!host->gpu_read(gpu, out, n)) {
        std::memset(out, 0, n);
        static int logged;
        if (logged++ < 16)
            logf("d3d12: a read of %zu bytes at %#llx for the GPU is not all mapped: zeros", n, (unsigned long long)gpu);
    }
    if (overlays.empty() || gpu >= ub_hi || gpu + n <= ub_lo) return;
    prune();
    for (const Overlay& o : overlays) {
        const uint64_t lo = std::max(gpu, o.dst), hi = std::min<uint64_t>(gpu + n, o.dst + o.data.size());
        if (lo < hi) std::memcpy(static_cast<uint8_t*>(out) + (lo - gpu), o.data.data() + (lo - o.dst), hi - lo);
    }
}

// ---------------------------------------------------------------- the pools opened in place

// (docs/d3d12.md section 5; gpu/vk/vk_memory.cpp import_pool) A game pool's pages opened as a heap (ID3D12Device13::
// OpenExistingHeapFromAddress1) with one buffer placed over them: the GPU reads and writes guest memory itself, so what a shader
// stores reaches later passes, indirect arguments and the CPU, and nothing is copied for it. From the pool's start rounded down to
// 64 KB (a buffer placed in an opened range needs that start) to its end rounded up; the pages there the game never touched are
// only reserved, and are committed first (a range that reaches reserved pages does not open). Pools are opened whole (the game's
// are a few hundred MB together; dxprobe: 7-27 ms for 256 MB) and never closed: a pool made again at the same start with a larger
// size opens again, and the old one stays, as command lists may still use it
namespace {

struct Opened {
    uint64_t lo = 0, hi = 0;   // guest addresses, 64 KB aligned
    Ref<ID3D12Heap> heap;
    Ref<ID3D12Resource> buf;
};
std::shared_mutex opened_mu;                       // (inplace_covers asks on the game's threads)
std::map<uint64_t, Opened*> opened;                // (opened_mu) by the pool's start: the newest
std::vector<std::unique_ptr<Opened>> opened_all;   // (opened_mu) every one, the replaced ones too
std::atomic<uint64_t> opened_gen{1};               // (bumped with each entry of opened: inplace_buffer's last pool)
std::map<uint64_t, uint64_t> open_refused;         // (replay_mu) pool start -> its end, when it did not open
Ref<ID3D12Device13> dev13;
bool dev13_tried = false;
constexpr uint64_t kOpenAlign = 64 * 1024;
uint64_t opening_lo = 0, opening_hi = 0;   // (opened_mu) the pool open_pool opens now, from before its commit to its entry in opened

/// The pages of [p, p + n) that are only reserved, committed (false: part of it is not in the guest window's reserve)
bool commit_reserved(uint8_t* p, uint64_t n) {
    for (uint8_t* q = p; q < p + n;) {
        MEMORY_BASIC_INFORMATION mi{};
        if (VirtualQuery(q, &mi, sizeof mi) != sizeof mi || mi.State == MEM_FREE) return false;
        uint8_t* end = std::min(static_cast<uint8_t*>(mi.BaseAddress) + mi.RegionSize, p + n);
        if (mi.State == MEM_RESERVE && !VirtualAlloc(q, (SIZE_T)(end - q), MEM_COMMIT, PAGE_READWRITE)) return false;
        q = end;
    }
    return true;
}

/// The bytes of [p, p + n) that are not committed (first: where the first such page is, and its state). A heap opened over a page
/// that is not committed leaves the GPU a hole there: a page fault where a shader reads it (the debug layer's error 1112)
uint64_t not_committed(uint8_t* p, uint64_t n, uint8_t** first, DWORD* state) {
    uint64_t bytes = 0;
    for (uint8_t* q = p; q < p + n;) {
        MEMORY_BASIC_INFORMATION mi{};
        if (VirtualQuery(q, &mi, sizeof mi) != sizeof mi) {
            if (!bytes) *first = q, *state = 0;
            return bytes + (uint64_t)(p + n - q);
        }
        uint8_t* end = std::min(static_cast<uint8_t*>(mi.BaseAddress) + mi.RegionSize, p + n);
        if (mi.State != MEM_COMMIT) {
            if (!bytes) *first = q, *state = mi.State;
            bytes += (uint64_t)(end - q);
        }
        q = end;
    }
    return bytes;
}

/// The pool [lo, hi), opened as o, in guest memory's page table (d3d_draw.cpp page_table): each 4 KB page of it in the table's
/// windows points into a raw view of o's buffer, one view per 512 MB of it (a raw view's reach: 2^27 words). A pool opened again
/// larger takes its pages over; the old one's views stay as good, over the same memory
void pages_map(const Opened& o, uint64_t lo, uint64_t hi) {
    uint64_t* t = page_table();
    if (!t) return;
    constexpr uint64_t kReach = 1ull << 29;
    const uint64_t m0 = std::max(lo & ~0xFFFull, o.lo), m1 = std::min((hi + 0xFFF) & ~0xFFFull, o.hi);
    for (uint64_t c = o.lo; c < o.hi; c += kReach) {
        const uint64_t n = std::min(o.hi - c, kReach), c0 = std::max(c, m0), c1 = std::min(c + n, m1);
        if (c0 >= c1 || mkwvk::page_table_outside(c0, c1) == c1 - c0) continue;
        const int64_t h = page_view(o.buf.get(), c - o.lo, n);
        if (h < 0) {
            static bool told;
            if (!told) told = true, logf("d3d12: the page table has no view left for pool %#llx: pointers into it read 0", (unsigned long long)lo);
            return;
        }
        for (const mkwvk::PageWindow& w : mkwvk::kPageWindows) {
            const uint64_t a0 = std::max(c0, w.base), a1 = std::min(c1, w.base + w.bytes);
            if (a0 >= a1) continue;
            const uint64_t first = w.first + ((a0 - w.base) >> 12), count = (a1 - a0 + 0xFFF) >> 12;
            uint64_t* const shadow = page_table_shadow();   // (RX_D3D12_MIRROR_PAGES: its twin's, made from these)
            for (uint64_t i = 0; i < count; i++) {
                const uint64_t e = (uint64_t)h << 32 | (a0 - c + (i << 12));
                t[first + i] = e;
                if (shadow) shadow[first + i] = e;
            }
            mirror_pages_range(a0, a1);
        }
    }
}

/// The pool [lo, hi) opened (replay_mu held; null: it did not, and why is logged)
Opened* open_pool(uint64_t lo, uint64_t hi) {
    if (!dev13_tried) {
        dev13_tried = true;
        if (FAILED(dev.dev->QueryInterface(IID_PPV_ARGS(dev13.put()))))
            logf("d3d12: no ID3D12Device13 in this runtime: guest memory is not opened in place, storage buffers are copies");
    }
    if (!dev13) return nullptr;
    const auto t0 = std::chrono::steady_clock::now();
    auto o = std::make_unique<Opened>();
    o->lo = lo & ~(kOpenAlign - 1);
    o->hi = (hi + kOpenAlign - 1) & ~(kOpenAlign - 1);
    uint8_t* p = host->guest_base() + o->lo;   // (below 1 TB a pool's GPU address is its guest address)
    const char* why = nullptr;
    HRESULT hr = S_OK;
    // (covered from here, before its pages are committed: the host zeroes the pages of it the game frees from now on rather than
    // decommitting them, inplace_covers. The game frees pages beside its pools as they are made, the 64 KB rounding's among them;
    // one decommitted after commit_reserved and before the heap took it was a hole in the heap, and a page fault in a draw later)
    {
        std::unique_lock lk(opened_mu);
        opening_lo = o->lo, opening_hi = o->hi;
    }
    struct Opening {
        ~Opening() {
            std::unique_lock lk(opened_mu);
            opening_lo = 0, opening_hi = 0;
        }
    } opening;
    if (!host->guest_base() || o->hi > host->guest_size()) why = "it is not in the guest window";
    for (int attempt = 0; !why; attempt++) {
        if (!commit_reserved(p, o->hi - o->lo)) {
            why = "its pages did not commit";
            break;
        }
        if (FAILED(hr = dev13->OpenExistingHeapFromAddress1(p, (SIZE_T)(o->hi - o->lo), IID_PPV_ARGS(o->heap.put())))) {
            why = "OpenExistingHeapFromAddress1 refused it";
            break;
        }
        // (a free the host checked before the range was covered may decommit a page after commit_reserved: the heap is opened
        // again over it, committed again)
        uint8_t* first = nullptr;
        DWORD state = 0;
        const uint64_t bytes = not_committed(p, o->hi - o->lo, &first, &state);
        if (!bytes) break;
        static std::atomic<int> holes_told{0};
        if (holes_told++ < 20)
            logf("d3d12: pool %#llx-%#llx: %llu bytes from %#llx were decommitted as it opened (state %#lx): opened again",
                 (unsigned long long)o->lo, (unsigned long long)o->hi, (unsigned long long)bytes,
                 (unsigned long long)(o->lo + (uint64_t)(first - p)), (unsigned long)state);
        o->heap.reset();
        if (attempt >= 3) why = "its pages were decommitted each time it opened";
    }
    if (!why) {
        D3D12_RESOURCE_DESC rd{};
        rd.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        rd.Width = o->hi - o->lo;
        rd.Height = 1, rd.DepthOrArraySize = 1, rd.MipLevels = 1;
        rd.SampleDesc.Count = 1;
        rd.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        rd.Flags = D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        if (FAILED(hr = dev.dev->CreatePlacedResource(o->heap.get(), 0, &rd, D3D12_RESOURCE_STATE_COMMON, nullptr,
                                                      IID_PPV_ARGS(o->buf.put()))))
            why = "no buffer could be placed in it";
    }
    // (RenderDoc in the process: the buffer stays mapped. Its capture takes what the CPU writes into mapped memory at each submit,
    // and a heap opened in place is not mapped otherwise: a capture at the save took none of the game's writes into its pools,
    // mapped 79. Its replay still draws some targets otherwise than the game did: docs/d3d12-tools.md section 6.2)
    if (!why && diag_maps_pools()) {
        void* mapped = nullptr;
        const D3D12_RANGE none{0, 0};
        static bool map_told;
        if (FAILED(hr = o->buf->Map(0, &none, &mapped)) && !map_told)
            map_told = true, logf("d3d12: pool %#llx could not be mapped (%#lx): a RenderDoc capture misses the game's writes into it",
                                  (unsigned long long)lo, (unsigned long)hr);
    }
    const auto took = std::chrono::steady_clock::now() - t0;
    const double ms = std::chrono::duration<double, std::milli>(took).count();
    work_add(kWorkPoolOpen, std::chrono::duration_cast<std::chrono::nanoseconds>(took).count(), (int64_t)(o->hi - o->lo));
    static int told;
    if (why) {
        open_refused[lo] = hi;
        if (told++ < 32)
            logf("d3d12: pool %#llx (%.1f MB) is not opened in place: %s (%#lx); its storage buffers are copies",
                 (unsigned long long)lo, (double)(hi - lo) / 1048576.0, why, (unsigned long)hr);
        return nullptr;
    }
    if (told++ < 32)
        logf("d3d12: pool %#llx (%.1f MB) opened in place in %.1f ms", (unsigned long long)lo, (double)(hi - lo) / 1048576.0, ms);
    name_object(o->heap.get(), "guest pool %#llx-%#llx, opened in place", (unsigned long long)o->lo, (unsigned long long)o->hi);
    name_object(o->buf.get(), "guest pool %#llx-%#llx", (unsigned long long)o->lo, (unsigned long long)o->hi);
    pages_map(*o, lo, hi);
    std::unique_lock lk(opened_mu);
    Opened* raw = o.get();
    opened[lo] = raw;
    opened_gen.fetch_add(1, std::memory_order_release);
    opened_all.push_back(std::move(o));
    return raw;
}

}  // namespace

ID3D12Resource* inplace_buffer(uint64_t gpu, uint64_t* offset, uint64_t* avail) {
    static const bool off = env_on("RX_D3D12_NO_INPLACE");
    if (off || gpu >= kVirtualBase || dev.lost) return nullptr;
    // (the thread's last pools, while the host's maps and the opened pools stay as they were: a view in one of them takes no
    // lock. Three shared locks a view were 3 % of the replay thread's time in Zora's River; RX_D3D12_LOCKED_LOOKUPS=1: each
    // takes them. One pool kept was not enough: a draw's views go from pool to pool, and in Castle Town's market the locks of
    // those that missed it were 2-3.7 % of the replay threads' time on the CPU)
    struct Last {
        uint64_t lo = 0, hi = 0;
        Opened* o = nullptr;
    };
    struct Kept {
        uint32_t maps = 0;
        uint64_t opened = 0;
        Last pools[8];
        unsigned next = 0;   // (the one the next miss takes)
    };
    thread_local Kept kept;
    const uint32_t maps = host->maps_generation();
    if (maps && maps == kept.maps && opened_gen.load(std::memory_order_acquire) == kept.opened && !lookups_locked())
        for (const Last& last : kept.pools)
            if (last.o && gpu >= last.lo && gpu < last.hi) {
                *offset = gpu - last.o->lo;
                *avail = last.o->hi - gpu;
                return last.o->buf.get();
            }
    const uint64_t opened_then = opened_gen.load(std::memory_order_acquire);
    pools_refresh();
    uint64_t lo, hi;
    {
        std::shared_lock lk(pools_mu);
        const Pool* p = pool_of(gpu);
        if (!p) return nullptr;
        lo = p->lo, hi = p->hi;
    }
    Opened* o = nullptr;
    {
        std::shared_lock lk(opened_mu);
        if (const auto it = opened.find(lo); it != opened.end() && it->second->hi >= hi) o = it->second;
    }
    if (!o) {
        if (const auto it = open_refused.find(lo); it != open_refused.end() && it->second == hi) return nullptr;
        if (!(o = open_pool(lo, hi))) return nullptr;
    }
    if (kept.maps != maps || kept.opened != opened_then) {   // (the maps or the opened pools changed: none of the kept ones holds)
        kept = Kept{};
        kept.maps = maps, kept.opened = opened_then;
    }
    kept.pools[kept.next++ % 8] = {lo, hi, o};   // (a pool opened just now moved opened_gen past opened_then: the next view looks again)
    *offset = gpu - o->lo;
    *avail = o->hi - gpu;
    return o->buf.get();
}

bool inplace_current(ID3D12Resource* buf, uint64_t lo, uint64_t hi) {
    pools_refresh();
    static std::vector<Pool> in;   // (replay_mu) the game's pools that start in [lo, hi): a buffer starts at its pool's start
    in.clear();                    // rounded down to 64 KB
    {
        std::shared_lock lk(pools_mu);
        for (auto it = std::lower_bound(pools.begin(), pools.end(), lo, [](const Pool& p, uint64_t a) { return p.lo < a; });
             it != pools.end() && it->lo < hi; ++it)
            in.push_back(*it);
    }
    std::shared_lock lk(opened_mu);
    for (const Pool& p : in)   // (as inplace_buffer finds a pool's buffer)
        if (const auto it = opened.find(p.lo); it != opened.end() && it->second->buf.get() == buf && it->second->hi >= p.hi)
            return true;
    return false;
}

void pools_open_all() {
    static const bool off = env_on("RX_D3D12_NO_INPLACE");
    static uint32_t done = 0;
    static bool once = false;
    static int told = 0;
    // (by start, the pools the last look left opened or outside the page table: while a pool's range is the same it stays so, as
    // opened pools are never closed and one opened again at their start is larger, and a look passes over it. The game maps
    // and unmaps memory several times a frame, and the look after each change went over every pool, a shared lock and two
    // lookups each: 4-7.5 % of the replay threads' time on the CPU walking in Castle Town's market)
    static std::vector<Pool> all, settled, next;
    if (off || dev.lost) return;
    const uint32_t g = host->maps_generation();
    if (once && g == done) return;
    once = true, done = g;
    pools_refresh();
    {
        std::shared_lock lk(pools_mu);
        all = pools;
    }
    int made = 0, refused = 0;
    uint64_t bytes = 0;
    next.clear();
    auto s = settled.cbegin();
    for (const Pool& p : all) {
        while (s != settled.cend() && s->lo < p.lo) ++s;
        const bool same = s != settled.cend() && s->lo == p.lo && s->hi == p.hi;
        if (same || p.lo >= kVirtualBase || mkwvk::page_table_outside(p.lo, p.hi) == p.hi - p.lo) {
            next.push_back(p);
            continue;
        }
        bool in = false;
        {
            std::shared_lock lk(opened_mu);
            if (const auto it = opened.find(p.lo); it != opened.end() && it->second->hi >= p.hi) in = true;
        }
        if (!in) {
            if (const auto it = open_refused.find(p.lo); it != open_refused.end() && it->second == p.hi) continue;
            if (!open_pool(p.lo, p.hi)) {
                refused++;
                continue;
            }
            made++, bytes += p.hi - p.lo;
        }
        next.push_back(p);
    }
    settled.swap(next);
    if ((made || refused) && told++ < 16)
        logf("d3d12: page table: %d pools opened in place for it (%.1f MB), %d refused; %lld views of them in all", made,
             (double)bytes / 1048576.0, refused, (long long)page_views_used());
}

void pool_spans(std::vector<VaSpan>& out) {
    std::shared_lock lk(opened_mu);
    char b[96];
    for (const auto& o : opened_all)
        if (o->buf) {
            snprintf(b, sizeof b, "pool %#llx-%#llx opened in place", (unsigned long long)o->lo, (unsigned long long)o->hi);
            out.push_back({o->buf->GetGPUVirtualAddress(), o->buf->GetGPUVirtualAddress() + (o->hi - o->lo), b});
        }
}

bool inplace_covers(uint64_t lo, uint64_t hi) {
    std::shared_lock lk(opened_mu);
    if (lo < opening_hi && opening_lo < hi) {   // (a pool being opened: its pages stay committed from before open_pool commits them)
        static std::atomic<int> told{0};
        if (told++ < 20)
            logf("d3d12: the game frees %#llx-%#llx as pool %#llx-%#llx is opened in place: zeroed, not decommitted",
                 (unsigned long long)lo, (unsigned long long)hi, (unsigned long long)opening_lo, (unsigned long long)opening_hi);
        return true;
    }
    for (const auto& o : opened_all)
        if (lo < o->hi && o->lo < hi) return true;
    return false;
}

void ub_update(uint64_t value, uint64_t dst, uint64_t n, const void* data) {
    if (!n || !data) return;
    const uint8_t* b = static_cast<const uint8_t*>(data);
    prune();
    overlays.push_back({value, dst, std::vector<uint8_t>(b, b + n)});
    ub_lo = std::min(ub_lo, dst), ub_hi = std::max(ub_hi, dst + n);
}

}  // namespace d3d
