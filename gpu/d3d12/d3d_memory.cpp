// (longshot) The Direct3D 12 back end's view of the game's memory (docs/d3d12.md, section 5): the memory pools the game made, as
// host/nvdrv.c lists them. For M2 the GPU reads what it draws with from copies (d3d_draw.cpp's upload ring); the pools opened in
// place (OpenExistingHeapFromAddress1, which dxprobe measured) come with the storage buffers.
#include "d3d_internal.h"

#include <algorithm>
#include <array>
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

}  // namespace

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
    if (!host->gpu_read(gpu, out, n)) std::memset(out, 0, n);
}

}  // namespace d3d
