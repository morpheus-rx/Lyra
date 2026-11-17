// (longshot) The Direct3D 12 back end's view of the game's memory (docs/d3d12.md, section 5): the memory pools the game made, as
// host/nvdrv.c lists them, and which of their pages the CPU wrote when (the soft write watch: what a texture's upload checks).
// A virtual pool's pages (GPU addresses from 1 TB) are checked through where each is mapped now. For M2 the GPU reads what it
// draws with from copies (d3d_draw.cpp's upload ring); the pools opened in place (OpenExistingHeapFromAddress1, which dxprobe
// measured) come with the storage buffers.
#include "d3d_internal.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstring>
#include <shared_mutex>

namespace d3d {
namespace {

struct Pool {
    uint64_t lo, hi;
};
std::shared_mutex pools_mu;
std::vector<Pool> pools;           // sorted by lo
uint32_t pools_gen = 0;
bool pools_read = false;

/// The table again when host/nvdrv.c's changed (pools_mu not held)
void pools_refresh() {
    const uint32_t g = host->maps_generation();
    {
        std::shared_lock lk(pools_mu);
        if (pools_read && g == pools_gen) return;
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
    pools_gen = g;
    pools_read = true;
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
std::mutex ub_mu;
std::vector<Overlay> overlays;      // (ub_mu) in the replay's order
uint64_t ub_lo = ~0ull, ub_hi = 0;  // (ub_mu) what the live ones cover
uint64_t pruned_at = 0;             // (ub_mu) the replayed value they were last pruned at

/// Those in memory now gone (ub_mu held)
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
    }
    if (pages) host->free_pages(pages);
    static double ms;
    static int64_t calls, found;
    ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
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
    std::lock_guard<std::mutex> g(ub_mu);
    if (overlays.empty() || gpu >= ub_hi || gpu + n <= ub_lo) return;
    prune();
    for (const Overlay& o : overlays) {
        const uint64_t lo = std::max(gpu, o.dst), hi = std::min<uint64_t>(gpu + n, o.dst + o.data.size());
        if (lo < hi) std::memcpy(static_cast<uint8_t*>(out) + (lo - gpu), o.data.data() + (lo - o.dst), hi - lo);
    }
}

void ub_update(uint64_t value, uint64_t dst, uint64_t n, const void* data) {
    if (!n || !data) return;
    const uint8_t* b = static_cast<const uint8_t*>(data);
    std::lock_guard<std::mutex> g(ub_mu);
    prune();
    overlays.push_back({value, dst, std::vector<uint8_t>(b, b + n)});
    ub_lo = std::min(ub_lo, dst), ub_hi = std::max(ub_hi, dst + n);
}

}  // namespace d3d
