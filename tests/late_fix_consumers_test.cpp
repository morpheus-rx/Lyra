// Production excerpts are inserted by test_late_fix_build.py; no Vulkan device or game data.
#include "gpu/vk/compat/longshot_env.h"
#include <algorithm>
#include <array>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "failed line %d: %s\n", __LINE__, #x); std::exit(1); } } while (0)
using VkBuffer = uint64_t;
using VkDeviceAddress = uint64_t;
using VkCommandBuffer = uint64_t;
using SrwMutex = std::mutex;
constexpr uint64_t VK_NULL_HANDLE = 0, VK_WHOLE_SIZE = UINT64_MAX, kPageShift = 12;
constexpr int VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO = 1,
              VK_STRUCTURE_TYPE_MEMORY_BARRIER_2 = 2, VK_STRUCTURE_TYPE_DEPENDENCY_INFO = 3,
              VK_PIPELINE_BIND_POINT_COMPUTE = 4, VK_SHADER_STAGE_COMPUTE_BIT = 8;
constexpr uint64_t VK_BUFFER_USAGE_STORAGE_BUFFER_BIT = 1, VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT = 2,
                   VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT = 4, VK_PIPELINE_STAGE_2_HOST_BIT = 8,
                   VK_ACCESS_2_SHADER_WRITE_BIT = 16, VK_ACCESS_2_HOST_READ_BIT = 32;
struct VkBufferDeviceAddressInfo { int sType; VkBuffer buffer = 0; };
struct VkMemoryBarrier2 {
    int sType;
    uint64_t srcStageMask = 0, srcAccessMask = 0, dstStageMask = 0, dstAccessMask = 0;
};
struct VkDependencyInfo { int sType; uint32_t memoryBarrierCount = 0; const VkMemoryBarrier2* pMemoryBarriers = nullptr; };
struct Allocation {
    std::vector<uint8_t> cpu, gpu;
    bool dirty = false, host_visible = false, alive = true;
    explicit Allocation(size_t size) : cpu(size), gpu(size) {}
};
using VmaAllocation = Allocation*;
struct { int device = 1; } dev;
SrwMutex pools_mu;
std::mutex shadow_mu;
uint64_t mem_rec_value = 20, mem_completed = 9, mirror_epoch = 1;
std::atomic<uint64_t> mem_rec_part{100}, cap_view_gen{1};
@RECPART@
std::atomic<bool> captures_seen{true};
bool available = true, wait_timeout = false, fail_create = false, mirrors_enabled = false, mirror_upload = true;
bool invalidate_fail = false, wait_error = false, writeback_done = true;
int flushes = 0, invalidations = 0, dispatches = 0, whole_waits = 0, guarded_copies = 0;
uint32_t guest_after_wait = 55, mirror_word = 0;
std::vector<uint8_t> guest_memory(4 * 4096);
std::vector<std::unique_ptr<Allocation>> allocations;
std::map<VkBuffer, VmaAllocation> buffers;
uint64_t next_buffer = 1;
using Commands = std::vector<std::function<void()>>;
Commands recording;
std::map<uint64_t, Commands> submitted;
std::unordered_set<uint64_t> completed_parts, failed_parts;
std::vector<uint64_t> exact_waits;
bool gpu_ordered = false;
void logf(const char*, ...) {}
bool capture_on() { return true; }
bool tex_capture_on() { return true; }
bool mirror_on() { return mirrors_enabled; }
bool overlay_off() { return false; }
bool vk_recording_parts_available() { return available; }
uint64_t vk_timeline_completed() { return mem_completed; }
uint64_t retirement_pin = 10;
uint64_t vk_retirement_value() { return retirement_pin; }
uint32_t word(const std::vector<uint8_t>& bytes, uint64_t offset = 0) {
    uint32_t value;
    std::memcpy(&value, bytes.data() + offset, 4);
    return value;
}
void put(std::vector<uint8_t>& bytes, uint32_t value, uint64_t offset = 0) { std::memcpy(bytes.data() + offset, &value, 4); }
VkBuffer make_buffer(uint64_t size) {
    allocations.push_back(std::make_unique<Allocation>(size));
    buffers[next_buffer] = allocations.back().get();
    return next_buffer++;
}
bool create_buffer(uint64_t size, uint64_t, bool, VkBuffer& buffer, VmaAllocation& allocation, void** map) {
    if (fail_create) return false;
    buffer = make_buffer(size);
    allocation = buffers.at(buffer);
    *map = allocation->cpu.data();
    return true;
}
void destroy_buffer(VkBuffer buffer, VmaAllocation allocation) {
    CHECK(buffers.at(buffer) == allocation && allocation->alive);
    allocation->alive = false;
}
VkDeviceAddress vkGetBufferDeviceAddress(int, const VkBufferDeviceAddressInfo* info) { return info->buffer << 32; }
std::pair<VmaAllocation, uint64_t> address(uint64_t a) { return {buffers.at(a >> 32), a & 0xffffffffu}; }
void flush_mapped_range(VmaAllocation allocation, uint64_t offset, uint64_t size) {
    CHECK(allocation->alive && offset + size <= allocation->cpu.size());
    std::memcpy(allocation->gpu.data() + offset, allocation->cpu.data() + offset, size);
    flushes++;
}
void flush_mapped(VmaAllocation allocation, uint64_t size) { flush_mapped_range(allocation, 0, size); }
bool invalidate_mapped_range_checked(VmaAllocation allocation, uint64_t offset, uint64_t size) {
    if (invalidate_fail) return false;
    CHECK(allocation->alive && offset + size <= allocation->cpu.size());
    CHECK(!allocation->dirty || allocation->host_visible);
    std::memcpy(allocation->cpu.data() + offset, allocation->gpu.data() + offset, size);
    invalidations++;
    return true;
}
bool guarded_copy(void* dst, const void* src, size_t size) {
    guarded_copies++;
    std::memcpy(dst, src, size);
    return true;
}
struct Host {
    uint8_t* guest_base() { return guest_memory.data(); }
    uint64_t guest_size() { return guest_memory.size(); }
    uint64_t gpu_guest(uint64_t gpu) { return gpu; }
    bool gpu_read(uint64_t gpu, void* dst, uint64_t size) {
        CHECK(gpu + size <= guest_memory.size());
        std::memcpy(dst, guest_memory.data() + gpu, size);
        return true;
    }
} host_storage;
Host* host = &host_storage;
struct CapEntry { uint64_t gen = 0; uint32_t slot = 0; };
std::map<uint64_t, CapEntry> entries;
std::map<uint64_t, uint64_t> generations;
CapEntry cap_entry(uint64_t page) { const auto it = entries.find(page); return it == entries.end() ? CapEntry{} : it->second; }
uint64_t page_gen(uint64_t page) { const auto it = generations.find(page); return it == generations.end() ? 0 : it->second; }
@CAPBUF@;
std::map<uint64_t, CapBuf> cap_bufs;
@CAPLIMITS@
uint64_t cap_bytes = 0;
void cap_buf_retire(std::map<uint64_t, CapBuf>::iterator it) {   // (vk_memory.cpp's, the buffer destroyed, not kept as a spare)
    cap_bytes -= it->second.size;
    destroy_buffer(it->second.buffer, it->second.alloc);
    cap_bufs.erase(it);
}
struct SubmittedPage { uint64_t page = UINT64_MAX; uint64_t pgen = 0; uint64_t view = 0; };
SubmittedPage submitted_page;
SubmittedPage& submitted_page_for(uint64_t) { return submitted_page; }
bool submitted_page_reuse(uint64_t page, uint64_t gen, uint64_t view, uint64_t old_page, uint64_t old_gen, uint64_t old_view) {
    return old_view && page == old_page && gen == old_gen && view == old_view;
}
struct ShadowPage { std::unique_ptr<uint8_t[]> b; uint64_t seq = 0; };
std::unordered_map<uint32_t, ShadowPage> shadow;
std::unordered_map<uint32_t, uint32_t> shadow_regions;
std::map<uint64_t, uint64_t> tex_spans;
uint64_t tex_merged_bytes = 0;
std::vector<std::pair<uint64_t, uint64_t>> tex_merged;
uint64_t shadow_seq = 1;
constexpr uint64_t kShadowMax = 8192;
std::atomic<size_t> shadow_n{0};
std::atomic<int64_t> st_overlaid{0}, st_differed{0};
struct Pool {
    enum { MIRROR_ON = 1 };
    uint64_t lo = 4096, hi = 12288, synced_epoch = 0, sync_seg = 0;
    int mstate = MIRROR_ON;
    VkBuffer shadow = 0;
};
std::map<uint64_t, Pool> imported;
struct StampBlock {
    VkBuffer buf = 0; VmaAllocation alloc = nullptr; VkBuffer shadow = 0; uint64_t since = 0, pool = 4096;
};
std::unordered_map<uint64_t, StampBlock> stamp_blocks;
std::vector<uint64_t> stamp_unfilled;
std::unordered_set<uint64_t> late_shadow_pools;
struct DeadStamp { VkBuffer buf; VmaAllocation alloc; uint64_t value; };
std::deque<DeadStamp> dead_stamps;
constexpr uint64_t kStampBlock = 8192;
uint64_t stamp_bytes = 0;
std::unordered_map<uint64_t, int> stamp_pools;
struct DeadShadow { VkBuffer buffer; VmaAllocation alloc; uint64_t value; };
std::deque<DeadShadow> dead_shadows;
@STAMPS_DROP@
@SHADOWS_FREED@
struct SnapPage { uint64_t used = 0; };
std::unordered_map<uint32_t, SnapPage> snap_pages;
@LATEFIX@;
@LATEPAGE@;
std::vector<LateFix> late_fixes;
std::unordered_map<uint32_t, LatePage> late_pages;
std::vector<uint32_t> late_built;
@TABLE@;
constexpr uint64_t kPages = 1ull << 27;
bool msync_batching = false;
void msync_pass_flush() {}
bool late_defer_any() { return false; }
void late_defer_cpu_read(uint32_t, uint64_t, uint32_t, VmaAllocation, uint8_t*) {}
LateFixTable late_fix_tables[16];
int late_fix_next = 0;
struct { uint64_t pipe = 1, layout = 1; } late_fix_pipe;
int64_t st_lf_takes = 0, st_lf_fixed = 0, st_lf_fell[8]{}, st_lf_fixes = 0, st_lf_pages = 0,
        st_lf_cpu_reads = 0, st_lf_no_table = 0, st_lf_moved = 0, st_lf_part_waits = 0, st_lf_part_fell = 0;
struct LateStats {
    int64_t rd_fixed = 0, rd_earlier_rec = 0, rd_not_recorded = 0, rd_this_part = 0, fix_diff_pages = 0, fix_whole_pages = 0,
            sync_pages = 0, sync_known = 0, sync_left_unknown = 0;
} st_lfx;
struct GprofSpan { int items = 0; GprofSpan(VkCommandBuffer, const char*) {} };
VkCommandBuffer upload_command_buffer() { return 1; }
void full_barrier(VkCommandBuffer, const char* = nullptr) { recording.push_back([] { gpu_ordered = true; }); }
void vkCmdFillBuffer(VkCommandBuffer, VkBuffer buffer, uint64_t, uint64_t, uint32_t value) {
    recording.push_back([=] {
        auto allocation = buffers.at(buffer);
        for (uint64_t offset = 0; offset < allocation->gpu.size(); offset += 4) put(allocation->gpu, value, offset);
        gpu_ordered = false;
    });
}
void vkCmdBindPipeline(VkCommandBuffer, int, uint64_t) {}
uint64_t dispatch_table = 0;
uint32_t dispatch_count = 0;
void vkCmdPushConstants(VkCommandBuffer, uint64_t, int, int, uint32_t, const void* pc) {
    std::memcpy(&dispatch_table, pc, 8);
    std::memcpy(&dispatch_count, (const uint8_t*)pc + 8, 4);
}
void vkCmdDispatch(VkCommandBuffer, uint32_t, uint32_t, uint32_t) {
    const uint64_t table = dispatch_table;
    const uint32_t count = dispatch_count;
    dispatches++;
    recording.push_back([=] {
        CHECK(gpu_ordered);
        const auto [allocation, offset] = address(table);
        CHECK(allocation->alive);
        for (uint32_t i = 0; i < count; i++) {
            LateFix fix;
            std::memcpy(&fix, allocation->gpu.data() + offset + i * sizeof(LateFix), sizeof fix);
            const auto [dst, d] = address(fix.dst);
            const auto [src, s] = address(fix.src);
            CHECK(dst->alive && src->alive);
            for (uint32_t k = 0; k < fix.count; k++) {
                bool copy = true;
                if (fix.stamps) {
                    const auto [stamps, t] = address(fix.stamps);
                    CHECK(stamps->alive);
                    copy = word(stamps->gpu, t + 4 * k) > fix.after;
                }
                if (copy) {
                    std::memcpy(dst->gpu.data() + d + 4 * k, src->gpu.data() + s + 4 * k, 4);
                    dst->dirty = true;
                    dst->host_visible = false;
                }
            }
        }
        gpu_ordered = false;
    });
}
void vkCmdPipelineBarrier2(VkCommandBuffer, const VkDependencyInfo* dependency) {
    CHECK(dependency->memoryBarrierCount == 1);
    const VkMemoryBarrier2 barrier = *dependency->pMemoryBarriers;
    recording.push_back([=] {
        if ((barrier.srcStageMask & VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT) &&
            (barrier.srcAccessMask & VK_ACCESS_2_SHADER_WRITE_BIT) &&
            (barrier.dstStageMask & VK_PIPELINE_STAGE_2_HOST_BIT) &&
            (barrier.dstAccessMask & VK_ACCESS_2_HOST_READ_BIT))
            for (const auto& allocation : allocations)
                if (allocation->dirty) allocation->host_visible = true;
    });
}
void complete_part(uint64_t part) {
    for (auto it = submitted.begin(); it != submitted.end() && it->first <= part;) {
        for (const auto& command : it->second) command();
        completed_parts.insert(it->first);
        it = submitted.erase(it);
    }
}
enum class RecPart { done, failed, pending, error };
RecPart vk_recording_part_state(uint64_t part, uint64_t timeout) {
    exact_waits.push_back(part);
    if (failed_parts.count(part)) return RecPart::failed;
    if (wait_error && timeout) return RecPart::error;   // (the wait came back with an error: the part may still run)
    if (wait_timeout || (!submitted.count(part) && !completed_parts.count(part))) return RecPart::pending;
    if (!completed_parts.count(part)) {
        if (!timeout) return RecPart::pending;
        complete_part(part);
    }
    return RecPart::done;
}
void vk_timeline_wait(uint64_t) {   // (the write-back wait: it returns whether or not that write-back is done, writeback_done)
    whole_waits++;
    if (writeback_done) put(guest_memory, guest_after_wait, 4096);
}
@TABLE_GET@
@PUBLISH@
@PART_GUARD@
@CPU@
@SEAL@
@BUSY@
@REAP@
@EMIT@
void mirror_sync(Pool& pool) {
    late_fix_emit();
    pool.synced_epoch = mirror_epoch;
    const auto entry = cap_entry(1);
    const VkBuffer capture = cap_bufs.at(entry.gen).buffer;
    const VkBuffer source = pool.shadow;
    recording.push_back([=] {
        CHECK(gpu_ordered);
        mirror_word = word(buffers.at(capture)->gpu);
        // Mirror presync may overwrite the repair's source shadow with newer CPU data.
        put(buffers.at(source)->gpu, 99);
        gpu_ordered = false;
    });
}
// (what the replay does before anything copies out of a capture's buffer on the GPU: a write-back's, mirror_make's and
// mirror_sync's late_fix_emit, under pools_mu; with a mirror, the sync's copy out of the capture then reads the repair)
void prefix() {
    std::lock_guard lk(pools_mu);
    late_fix_shadows_freed();
    late_fix_reap();
    if (mirrors_enabled) mirror_sync(imported.at(4096));
    else late_fix_emit();
}
@READ_HELPERS@
@READ@
@HAS_SHADOW@
@TEXTURE@

void reset() {
    late_part_wait_failed = 0;
    recording.clear(); submitted.clear(); completed_parts.clear(); failed_parts.clear(); exact_waits.clear();
    retirement_pin = 10; stamp_bytes = 0; cap_bytes = 0;
    cap_bufs.clear(); late_pages.clear(); late_fixes.clear(); late_built.clear(); entries.clear(); generations.clear();
    stamp_blocks.clear(); stamp_unfilled.clear(); dead_stamps.clear(); snap_pages.clear(); imported.clear();
    shadow.clear(); shadow_regions.clear(); late_shadow_pools.clear(); tex_merged.clear(); dead_shadows.clear(); stamp_pools.clear();
    buffers.clear(); allocations.clear(); next_buffer = 1;
    for (auto& table : late_fix_tables) table = {};
    late_fix_next = 0;
    st_lf_takes = st_lf_fixed = st_lf_fixes = st_lf_pages = st_lf_cpu_reads = st_lf_no_table = st_lf_moved = st_lf_part_waits = st_lf_part_fell = 0;
    for (int64_t& f : st_lf_fell) f = 0;
    st_lfx = LateStats{};
    mem_rec_value = 20; mem_completed = 9; mem_rec_part = 100; cap_view_gen++;
    available = true; wait_timeout = false; fail_create = false; mirrors_enabled = false; mirror_upload = true;
    invalidate_fail = false; wait_error = false; writeback_done = true;
    flushes = invalidations = dispatches = whole_waits = guarded_copies = 0;
    guest_after_wait = 55; mirror_word = 0; gpu_ordered = false;
    std::fill(guest_memory.begin(), guest_memory.end(), 0);
    put(guest_memory, 99, 4096);
    submitted_page = {}; shadow_n = 0;
}
VmaAllocation pending(uint32_t gen = 1, bool whole = false) {
    const VkBuffer capture = make_buffer(8192), source = make_buffer(8192), stamps = make_buffer(8192);
    auto allocation = buffers.at(capture);
    put(allocation->cpu, 7); put(allocation->gpu, 7);
    put(allocation->cpu, 77, 4096); put(allocation->gpu, 8, 4096);
    put(buffers.at(source)->gpu, 42); put(buffers.at(stamps)->gpu, 10);
    cap_bufs.emplace(gen, CapBuf{20, capture, allocation, 8192, allocation->cpu.data()});
    entries[1] = {gen, 0}; generations[1] = gen; cap_view_gen++;
    imported[4096].shadow = source;
    if (!stamp_blocks.count(4096)) { stamp_bytes += kStampBlock; stamp_pools[4096]++; }
    stamp_blocks[4096] = {stamps, buffers.at(stamps), source, 1};
    LatePage page;
    page.pool = 4096; page.shadow = source; page.stamp_key = whole ? UINT64_MAX : 4096; page.stamp_buf = stamps;
    page.buffer = capture; page.alloc = allocation; page.slot = allocation->cpu.data(); page.late_value = 10;
    page.cap_value = 20; page.first = late_fixes.size(); page.n = 1;
    late_fixes.push_back({capture << 32, source << 32, whole ? 0 : stamps << 32, 1, 9});
    late_pages[1] = page;
    if (whole) snap_pages[1] = {};
    return allocation;
}
void prefix_with_mirror() { mirrors_enabled = true; prefix(); }
void emit() { std::lock_guard lk(pools_mu); late_fix_emit(); }
void submit(uint64_t part = 100) {
    submitted.emplace(part, std::move(recording)); recording.clear();
    memory_recording_submitted(part);
}
uint32_t read() {
    uint32_t value = 0;
    CHECK(memory_read_as_submitted(4096, &value, 4));
    return value;
}
// (a replay read that fails: the page reported not read, zero in its place, never guest memory's later bytes)
bool unread() {
    uint32_t value = 0x11;
    return !memory_read_as_submitted(4096, &value, 4) && value == 0;
}
// (a texture upload's read that fails: nothing to upload from now; vk_texture.cpp keeps the image and tries again later)
bool texture_unread() {
    std::vector<uint8_t> scratch;
    return memory_as_submitted(4096, guest_memory.data() + 4096, 4, scratch) == nullptr;
}
void reap() { std::lock_guard lk(pools_mu); late_fix_reap(); }
// (a part's vkQueueSubmit2 failed with a recoverable error: its work never runs, and no new repairs are made after it)
void fail_part(uint64_t part) { submitted.erase(part); failed_parts.insert(part); available = false; }
// (take_capture's retirement of the captures it keeps, under pools_mu)
void retire(uint64_t completed) {
    std::lock_guard lk(pools_mu);
@RETIRE@
}
int main() {
    // Repairs and stamp fills are emitted before anything copies out of the capture on the GPU, a write-back's or a mirror
    // sync's, and that copy reads the repaired capture.
    for (bool mirror : {false, true}) {
        reset(); auto capture = pending();
        const VkBuffer extra = make_buffer(4096);
        stamp_blocks[88] = {extra, buffers.at(extra), 0, 0}; stamp_unfilled.push_back(88);
        stamp_bytes += kStampBlock; stamp_pools[4096]++;
        if (mirror) prefix_with_mirror(); else prefix();
        CHECK(late_fixes.empty() && stamp_unfilled.empty() && stamp_blocks[88].since == 21 && dispatches == 1);
        submit(); mem_rec_part = 101;
        const auto table = late_fix_tables[0].alloc->cpu;
        CHECK(read() == 42 && exact_waits == std::vector<uint64_t>{100});
        CHECK(st_lf_part_waits == 1 && st_lfx.rd_fixed == 0);
        CHECK(mem_completed == 9 && mem_rec_value == 20 && word(guest_memory, 4096) == 99);
        CHECK(word(capture->cpu) == 42 && word(capture->gpu) == 42 && word(capture->cpu, 4096) == 77);
        CHECK(late_fix_tables[0].alloc->cpu == table && whole_waits == 0 && invalidations == 1);
        CHECK(read() == 42 && exact_waits.size() == 1);
        if (mirror) CHECK(mirror_word == 42);
    }
    // The observed old-reader failure: completed prefix 11 and current part 12 share logical value 9, done is only 7.
    reset();
    auto same_value_capture = pending();
    mem_rec_value = 9; mem_completed = 7; mem_rec_part = 11;
    retirement_pin = 8;
    cap_bufs.at(1).value = late_pages.at(1).cap_value = 9;
    put(buffers.at(imported.at(4096).shadow)->gpu, 0x55);
    late_pages.at(1).late_value = 8;
    late_fixes[0].after = 7;
    put(buffers.at(stamp_blocks.at(4096).buf)->gpu, 8);
    guest_after_wait = 0xaa;
    put(guest_memory, 0xaa, 4096);
    emit(); submit(11); complete_part(11); mem_rec_part = 12;
    put(same_value_capture->cpu, 0x55);
    const auto immutable_table = late_fix_tables[0].alloc->cpu;
    const auto immutable_capture = same_value_capture->gpu;
    CHECK(read() == 0x55 && guarded_copies == 0 && whole_waits == 0 && mem_completed == 7);
    CHECK(st_lf_part_waits == 1 && st_lfx.rd_fixed == 0 && st_lfx.rd_earlier_rec == 0);
    CHECK(exact_waits == std::vector<uint64_t>{11} && late_fix_tables[0].alloc->cpu == immutable_table);
    CHECK(same_value_capture->gpu == immutable_capture && word(guest_memory, 4096) == 0xaa);
    // Dry/unsubmitted reads cancel either pending fixes or recorded tables before the real wait/copy.
    for (bool recorded : {false, true}) {
        reset(); auto capture = pending();
        if (recorded) emit();
        CHECK(read() == 55 && whole_waits == 1 && exact_waits.empty() && late_pages.empty());
        CHECK(recorded ? (st_lfx.rd_this_part == 1 && st_lfx.rd_not_recorded == 0)
                       : (st_lfx.rd_not_recorded == 1 && st_lfx.rd_this_part == 0));
        CHECK(word(capture->gpu) == 55);
        if (recorded) CHECK(((LateFix*)late_fix_tables[0].map)->count == 0);
        else CHECK(late_fixes[0].count == 0);
        emit(); submit(); complete_part(100);
        CHECK(word(capture->gpu) == 55);
    }
    // A submitted repair waits for its own exact recording, even one that is no longer the current recording.
    {
        reset(); (void)pending(); emit(); submit();
        mem_rec_value = 30;
        CHECK(read() == 42 && st_lfx.rd_earlier_rec == 0 && st_lfx.rd_fixed == 0 && whole_waits == 0);
        CHECK(exact_waits == std::vector<uint64_t>{100});
    }
    // If that exact wait cannot finish, the sealed repair may still run: its submission stays pending, its table and the
    // capture's slot are left as they are and its record kept, and neither consumer is given guest memory, which may already
    // hold the game's later writes: the replay's read says the page was not read, and the texture upload has nothing to
    // upload from now (vk_texture.cpp keeps its image and tries again later). The reaper gives the page back once the part is
    // done, and the page is read from its repaired capture then.
    {
        reset(); auto capture = pending(); emit(); submit(); mem_rec_value = 30; wait_timeout = true;
        const auto table = late_fix_tables[0].alloc->cpu, table_device = late_fix_tables[0].alloc->gpu;
        const auto slot = capture->cpu, slot_device = capture->gpu;
        const int flushed = flushes;
        CHECK(unread() && whole_waits == 0 && guarded_copies == 0 && invalidations == 0 && flushes == flushed);
        CHECK(st_lfx.rd_earlier_rec + st_lfx.rd_this_part == 1 && exact_waits == std::vector<uint64_t>{100});
        tex_merged.push_back({4096, 8192});
        CHECK(texture_unread() && !shadow.count(1) && whole_waits == 0 && invalidations == 0 && flushes == flushed);
        CHECK(submitted.count(100) && !completed_parts.count(100) && late_pages.size() == 1);
        CHECK(((const LateFix*)late_fix_tables[0].map)->count == 1);
        CHECK(late_fix_tables[0].alloc->cpu == table && late_fix_tables[0].alloc->gpu == table_device);
        CHECK(capture->cpu == slot && capture->gpu == slot_device);
        wait_timeout = false; complete_part(100); mem_completed = 20; reap();
        CHECK(late_pages.empty() && word(capture->cpu) == 42 && read() == 42);
    }
    // Nor whatever the page's write-back wait did: one that ran out, with guest memory written by the game since the capture
    // took the page, gives neither consumer those later bytes.
    for (bool texture : {false, true}) {
        reset(); auto capture = pending(); emit(); submit(); wait_timeout = true;
        writeback_done = false; put(guest_memory, 0x66, 4096);
        const auto slot = capture->cpu;
        if (texture) tex_merged.push_back({4096, 8192});
        CHECK(texture ? texture_unread() && !shadow.count(1) : unread());
        CHECK(guarded_copies == 0 && capture->cpu == slot && late_pages.size() == 1);
    }
    {
        reset(); (void)pending(); emit(); submit();
        complete_part(100); mem_completed = 20;
        CHECK(read() == 42 && st_lfx.rd_fixed == 1 && st_lfx.rd_earlier_rec == 0);
    }
    // CPU texture uploads cannot bypass repaired captures even with no CPU texture shadows.
    for (bool submitted_fix : {false, true}) {
        reset(); auto capture = pending();
        tex_merged.push_back({4096, 8192});
        CHECK(shadow_n == 0 && memory_has_shadow(4096, 4));
        if (submitted_fix) { prefix(); submit(); }
        std::vector<uint8_t> scratch;
        const auto data = memory_as_submitted(4096, guest_memory.data() + 4096, 4, scratch);
        uint32_t value; std::memcpy(&value, data, 4);
        CHECK(value == (submitted_fix ? 42u : 55u) && data == scratch.data());
        CHECK(word(capture->cpu) == value && word(guest_memory, 4096) != 42);
        CHECK(shadow_n == 1 && word(capture->cpu) == value);
        cap_bufs.clear();
        scratch.clear();
        uint32_t retained;
        std::memcpy(&retained, memory_as_submitted(4096, guest_memory.data() + 4096, 4, scratch), 4);
        CHECK(retained == value && memory_has_shadow(4096, 4));
    }
    // A sealed repair not shown done is read neither from its slot nor from guest memory, and its slot is left as it is: its
    // exact recording not put where waiters find it, timed out, its wait come back with an error, its submit failed (it never
    // runs), or its page not made visible to the CPU.
    for (int failure = 0; failure < 5; failure++) {
        reset(); auto capture = pending(); emit();
        if (failure == 0) memory_recording_submitted(100); else submit();
        if (failure == 1) wait_timeout = true;
        if (failure == 2) wait_error = true;
        if (failure == 3) fail_part(100);
        if (failure == 4) invalidate_fail = true;
        CHECK(unread() && invalidations == 0 && whole_waits == 0 && guarded_copies == 0);
        CHECK(word(capture->cpu) == 7 && late_pages.size() == 1);
    }
    // The capture is read with pools_mu held: its repair is final before the read and cannot be replaced during it.
    reset(); auto old_capture = pending(); emit(); submit();
    CHECK(read() == 42 && word(old_capture->cpu) == 42 && whole_waits == 0 && exact_waits == std::vector<uint64_t>{100});
    // Two late pages of one exact recording: each page waits for it under pools_mu, and nothing is copied from guest memory.
    reset(); auto old = pending();
    put(old->cpu, 11); put(old->gpu, 11); put(old->cpu, 7, 4096); put(old->gpu, 7, 4096);
    LatePage second = late_pages.at(1);
    late_pages.erase(1); second.slot += 4096; second.offset = 4096; late_pages[2] = second;
    late_fixes[0].dst += 4096;
    entries[2] = {1, 1}; generations[2] = 1;
    emit(); submit();
    std::vector<uint8_t> range(8192);
    CHECK(memory_read_as_submitted(4096, range.data(), range.size()));
    CHECK(!exact_waits.empty() && exact_waits.back() == 100 && whole_waits == 0 && guarded_copies == 0);
    // Logical completion alone is not sufficient after a failed submit of another recording, even during reaping.
    reset(); auto failed_capture = pending(); emit(); submit(); available = false; mem_completed = 30;
    reap();
    CHECK(word(failed_capture->cpu) == 7 && invalidations == 0 && late_pages.size() == 1);
    // A repair whose own part's submit failed never runs, and one whose page the CPU cannot be shown has nothing proven to
    // give: the reaper publishes neither its slot nor a copy of guest memory (no texture shadow), and lets it pin nothing.
    // Its record stays while its capture holds the page, each read of the page failing without asking for its part again.
    for (bool invisible : {false, true}) {
        reset(); failed_capture = pending(); emit(); submit();
        if (invisible) {
            complete_part(100);
            invalidate_fail = true;
        } else {
            fail_part(100);
        }
        mem_completed = 30; tex_merged.push_back({4096, 8192});
        reap();
        CHECK(word(failed_capture->cpu) == 7 && invalidations == 0 && whole_waits == 0 && guarded_copies == 0);
        CHECK(!shadow.count(1) && late_pages.size() == 1 && !late_fix_buffer_pending(cap_bufs.at(1).buffer));
        const size_t asked = exact_waits.size();
        CHECK(unread() && texture_unread() && exact_waits.size() == asked && !shadow.count(1) && word(failed_capture->cpu) == 7);
    }
    // Nor does a later logical signal past a failed repair's value make the replay's read or a texture upload take the
    // unrepaired capture as repaired, or guest memory instead: neither is read, and nothing is published.
    for (bool texture : {false, true}) {
        reset(); auto capture = pending(); emit(); submit(); fail_part(100); mem_completed = 30;
        if (texture) tex_merged.push_back({4096, 8192});
        CHECK(texture ? texture_unread() : unread());
        CHECK(invalidations == 0 && st_lfx.rd_fixed == 0 && whole_waits == 0 && guarded_copies == 0);
        CHECK(!shadow.count(1) && word(capture->cpu) == 7);
    }
    reset(); auto deferred_capture = pending(); emit(); submit(); mem_completed = 20;
    const auto deferred_stamps = stamp_blocks.at(4096);
    dead_stamps.push_back({deferred_stamps.buf, deferred_stamps.alloc, 20});
    reap();   // (logical signal visible, exact recording signal not yet visible)
    CHECK(late_pages.size() == 1 && word(deferred_capture->cpu) == 7 && invalidations == 0 && deferred_stamps.alloc->alive);
    complete_part(100);
    reap();
    CHECK(late_pages.empty() && word(deferred_capture->cpu) == 42 && invalidations == 1 && !deferred_stamps.alloc->alive);
    // Noncoherent visibility survives metadata reaping, and invalidation does not discard unrelated host writes.
    reset(); auto capture = pending(1, true); emit(); submit();
    CHECK(cap_bufs.at(1).last_use == 20 && snap_pages.at(1).used == 20 && late_fix_tables[0].value == 20);
    complete_part(100); CHECK(word(capture->cpu) == 7 && word(capture->gpu) == 42);
    reap(); CHECK(invalidations == 0 && late_pages.size() == 1 && mem_completed == 9);
    mem_completed = 20; reap();
    CHECK(late_pages.empty() && word(capture->cpu) == 42 && word(capture->cpu, 4096) == 77 && read() == 42);
    std::vector<uint8_t> scratch;
    uint32_t texture_value;
    std::memcpy(&texture_value, memory_as_submitted(4096, guest_memory.data() + 4096, 4, scratch), 4);
    CHECK(texture_value == 42);
    // Prefix readiness does not retire whole-value tables, snapshot pins, or source stamp buffers.
    reset(); capture = pending(1, true); emit(); submit();
    const auto stamps = stamp_blocks.at(4096);
    dead_stamps.push_back({stamps.buf, stamps.alloc, 20});
    CHECK(read() == 42 && mem_completed == 9 && late_fix_tables[0].value == 20 && snap_pages.at(1).used == 20);
    late_fix_next = 0; CHECK(late_fix_table_get(32) == nullptr);
    reap(); CHECK(stamps.alloc->alive && dead_stamps.size() == 1);
    mem_completed = 20; reap(); CHECK(!stamps.alloc->alive && dead_stamps.empty());
    // Changed source identities, table exhaustion/allocation failure, absent parts, and completed logical pins use real copies.
    for (int fallback = 0; fallback < 7; fallback++) {
        reset(); capture = pending();
        if (fallback == 0) imported[4096].shadow = make_buffer(8192);
        if (fallback == 1) stamp_blocks[4096].buf = make_buffer(8192);
        if (fallback == 2) late_fix_tables[0].value = 20;
        if (fallback == 3) fail_create = true;
        if (fallback == 4) available = false;
        if (fallback == 5) mem_completed = 20;
        if (fallback == 6) retirement_pin = 21;
        prefix();
        CHECK(dispatches == 0 && whole_waits == 1 && late_pages.empty() && late_fixes.empty());
        CHECK(read() == 55 && word(capture->gpu) == 55);
        CHECK(guarded_copies == 1);
    }
    // Unsafe-value stamp initialization is drained without recording a GPU write with an already-signaled pin.
    reset(); pending();
    mem_rec_value = 9; mem_completed = 7; retirement_pin = 21;   // (logical 20 already signaled/queued)
    cap_bufs.at(1).value = late_pages.at(1).cap_value = 9;
    late_pages.at(1).late_value = 8; late_fixes[0].after = 7;
    put(buffers.at(stamp_blocks.at(4096).buf)->gpu, 8);
    const VkBuffer unfilled = make_buffer(kStampBlock);
    stamp_blocks[88] = {unfilled, buffers.at(unfilled), 0, 0};
    stamp_bytes += kStampBlock; stamp_pools[4096]++; stamp_unfilled.push_back(88);
    prefix();
    CHECK(stamp_unfilled.empty() && !stamp_blocks.count(88) && dead_stamps.size() == 1 && dispatches == 0);
    CHECK(dead_stamps.front().value == 21 && buffers.at(unfilled)->alive && read() == 55);
    mem_completed = 20; reap(); CHECK(buffers.at(unfilled)->alive);
    mem_completed = 21; reap(); CHECK(!buffers.at(unfilled)->alive);
    // A later/resumed capture with the same still-pending logical value needs a fresh prefix preparation.
    reset(); pending(); prefix(); submit(); CHECK(read() == 42);
    mem_rec_part = 101; capture = pending(2); prefix();
    CHECK(dispatches == 2 && late_fixes.empty() && late_pages.at(1).fix_part == 101);
    submit(101); mem_rec_part = 102;
    CHECK(read() == 42 && word(capture->cpu) == 42 && exact_waits.back() == 101 && mem_completed == 9);
    // Capture retirement stays bounded after a recording submit failure. An unread repair on the oldest capture whose part's
    // submit failed pins nothing: that capture retires with the rest, its slot never rewritten, and its record goes with it.
    // One whose part is still pending pins only its own capture, and the later ones past the count and byte limits keep
    // retiring.
    for (bool failed : {true, false}) {
        reset(); auto oldest = pending(); emit(); submit();
        if (failed) fail_part(100);
        cap_bytes = cap_bufs.at(1).size;
        const uint64_t size = kCapBytesMax / 16;
        for (uint64_t gen = 2; gen < 2 + 2 * kKeep; gen++) {
            const VkBuffer buffer = make_buffer(4096);
            cap_bufs.emplace(gen, CapBuf{20 + gen, buffer, buffers.at(buffer), size, buffers.at(buffer)->cpu.data()});
            cap_bytes += size;
            mem_completed = 20 + gen;
            reap();
            retire(mem_completed);
            CHECK(cap_bufs.size() <= kKeep && cap_bytes <= kCapBytesMax);
        }
        CHECK(failed ? late_pages.empty() && word(oldest->cpu) == 7 && !oldest->alive
                     : late_pages.size() == 1 && word(oldest->cpu) == 7 && cap_bufs.count(1) && oldest->alive);
    }
    std::puts("PASS: capture prefix repair, immutable exact-part CPU/texture reads (failed, never guest memory, when not shown "
              "done), cache visibility, fallback and lifetime semantics");
}
