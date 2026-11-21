// (tests/test_upload_all_or_nothing.py cuts gpu/vk/vk_texture.cpp's staging(), upload_cmd(), overlaps(), LevelGeo,
// upload_never() and upload_inner() into this file: the CPU upload's copies into the image, recorded only once every
// source of the upload is read and staged)
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <span>
#include <string>
#include <thread>
#include <utility>
#include <vector>

// (gpu/vk/cxx_escape.h's fork_join, which upload_inner's conversion workers go through since #2170: the parts one after
// another here; the fixture checks what an upload records, not its threads)
namespace mkwvk::cxx_escape {
template <class F> void fork_join(const char*, unsigned n, F&& part, void (*start)() = nullptr) {
    for (unsigned t = 0; t < n; t++) {
        if (start && t) start();
        part(t);
    }
}
}  // namespace mkwvk::cxx_escape

namespace fixture {
[[noreturn]] void die(const std::string& why) {
    std::fprintf(stderr, "FAIL: %s\n", why.c_str());
    std::exit(1);
}
void require(bool ok, const std::string& why) {
    if (!ok) die(why);
}
std::string joined(const std::vector<std::string>& lines) {
    std::string s;
    for (const std::string& l : lines) s += "\n    " + l;
    return lines.empty() ? std::string(" (nothing)") : s;
}

// ---- staging()'s allocator: each arena a host vector, its buffer handle its allocation ----
struct VmaAllocation_T {
    std::vector<uint8_t> bytes;
    size_t index = 0;   // (the arenas in the order made: 0, 1, 2)
};
using VmaAllocation = VmaAllocation_T*;
std::vector<std::unique_ptr<VmaAllocation_T>> allocations;
// (the production 16 MB, smaller: a layer of 768 KB takes an arena of its own, two of 128 KB share one)
constexpr uint64_t kModelArena = 1u << 20;
int arenas_left = 1 << 30;   // (how many more arenas create_buffer makes: the staging failure's)
bool create_buffer(uint64_t n, VkBufferUsageFlags, bool, VkBuffer& b, VmaAllocation& a, void** map) {
    if (arenas_left <= 0) return false;
    arenas_left--;
    allocations.push_back(std::make_unique<VmaAllocation_T>());
    a = allocations.back().get();
    a->bytes.assign(n, 0xEE);
    a->index = allocations.size() - 1;
    b = reinterpret_cast<VkBuffer>(a);
    *map = a->bytes.data();
    return true;
}
void destroy_buffer(VkBuffer, VmaAllocation) {}
VmaAllocation_T* arena_of(VkBuffer b) {
    for (auto& a : allocations)
        if (reinterpret_cast<VkBuffer>(a.get()) == b) return a.get();
    die("a copy from a buffer staging() never made");
}
uint64_t rec_value = 1, completed_value = 0;
struct { VkPhysicalDeviceProperties props{}; } dev;
void flush_mapped_range(VmaAllocation, uint64_t, uint64_t) {}
void logf(const char*, ...) {}
enum LogLevel : int { log_error, log_warn, log_info, log_debug, log_trace };
void logf_at(LogLevel, const char*, ...) {}
std::atomic<uint64_t> st_arena_makes{0};
std::atomic<int64_t> st_arena_make_ns{0};

// ---- the texture, and what the upload records ----
struct nvn_texdesc {
    uint32_t format = 0, stride = 0;
    bool linear = false;
};
bool nvn_tex_is_linear(const nvn_texdesc* d) { return d->linear; }
struct Texture {
    uint32_t id = 7;
    uint64_t gpu = 0, guest_size = 0, first_seen = 0, blocks_hash = 0;
    uint32_t width = 1, height = 1, depth = 1, levels = 1, layers = 1;
    int nvn_format = 0, block_w = 1, block_h = 1, bpb = 4;
    bool astc = false, bc = false, uploaded = false, sparse = false;
    VkImageType type = VK_IMAGE_TYPE_2D;
    VkSampleCountFlagBits samples = VK_SAMPLE_COUNT_1_BIT;
    VkImageAspectFlags aspect = VK_IMAGE_ASPECT_COLOR_BIT;
    VkFormat format = VK_FORMAT_R8G8B8A8_UNORM;
    struct { uint64_t layer_size = 0; } L;
    nvn_texdesc d{};
    VkSparseImageMemoryRequirements sparse_req{};
    VkImage image = VK_NULL_HANDLE;
};
const VkImage kImage = reinterpret_cast<VkImage>(uintptr_t(0x1A6E));
constexpr uint64_t kBase = 0x100000;   // (the storage's GPU address)

std::vector<std::string> cmds;    // (the upload command buffer's commands, in order)
std::vector<std::string> binds;   // (the sparse bind batches made, in order)
std::vector<std::string> queued;  // (the sparse binds queued, not made yet)
struct Copied {
    VkBuffer buffer;
    VkBufferImageCopy r;
};
std::vector<Copied> copied;
VkCommandBuffer up_cmd = reinterpret_cast<VkCommandBuffer>(uintptr_t(0xC0));
bool up_used = false;
void full_barrier(VkCommandBuffer cmd, const char* = nullptr) {
    require(cmd == up_cmd, "a barrier outside the upload command buffer");
    cmds.push_back("barrier");
}
void checkpoint_mark(VkCommandBuffer cmd, uint64_t key, char kind) {
    require(cmd == up_cmd, "a checkpoint outside the upload command buffer");
    char s[64];
    std::snprintf(s, sizeof s, "mark %c %#llx", kind, (unsigned long long)key);
    cmds.push_back(s);
}
std::string region(size_t arena, uint64_t offset, uint32_t w, uint32_t h, uint32_t layer) {
    char s[160];
    std::snprintf(s, sizeof s, "[arena %zu at %llu, %u x %u: level 0 layer %u y 0, %u x %u x 1]", arena,
                  (unsigned long long)offset, w, h, layer, w, h);
    return s;
}
void vkCmdCopyBufferToImage(VkCommandBuffer cmd, VkBuffer buffer, VkImage image, VkImageLayout layout, uint32_t n,
                            const VkBufferImageCopy* r) {
    require(cmd == up_cmd && image == kImage && layout == VK_IMAGE_LAYOUT_GENERAL, "a copy elsewhere than the image");
    std::string s = "copy";
    for (uint32_t i = 0; i < n; i++) {
        const VkBufferImageCopy& c = r[i];
        require(c.imageSubresource.mipLevel == 0 && c.imageSubresource.layerCount == 1 && c.imageOffset.y == 0 &&
                    c.bufferRowLength == c.imageExtent.width && c.bufferImageHeight == c.imageExtent.height &&
                    c.imageExtent.depth == 1, "a region this fixture does not make");
        s += " " + region(arena_of(buffer)->index, c.bufferOffset, c.imageExtent.width, c.imageExtent.height,
                          c.imageSubresource.baseArrayLayer);
        copied.push_back({buffer, c});
    }
    cmds.push_back(s);
}
void texture_resident_queue(Texture*, uint32_t level, uint32_t layer, uint32_t x, uint32_t y, uint32_t, uint32_t) {
    char s[64];
    std::snprintf(s, sizeof s, " L%u/%u(%u,%u)", level, layer, x, y);
    queued.push_back(s);
}
void texture_resident_flush(Texture* t) {   // (vk_texture.cpp's: nothing for an image not sparse, or nothing queued)
    if (!t || !t->sparse || queued.empty()) return;
    std::string s = "bind";
    for (const std::string& q : queued) s += q;
    binds.push_back(s);
    queued.clear();
}

// ---- guest memory, and a page of it not readable as submitted ----
std::vector<uint8_t> guest;
int reads = 0, fail_read = 0;   // (fail_read: the guest_bytes call, 1 on, that gives nullptr)
const uint8_t* guest_bytes(uint64_t gpu, uint64_t n, std::vector<uint8_t>&) {
    reads++;
    require(gpu >= kBase && gpu - kBase <= guest.size() && n <= guest.size() - (gpu - kBase), "a read past the storage");
    if (reads == fail_read) return nullptr;
    return guest.data() + (gpu - kBase);
}
struct Host {
    const uint8_t* gpu_ptr(uint64_t gpu, uint64_t* avail) {
        if (gpu < kBase || gpu - kBase >= guest.size()) return nullptr;
        *avail = guest.size() - (gpu - kBase);
        return guest.data() + (gpu - kBase);
    }
    bool gpu_read(uint64_t gpu, void* dst, uint64_t n) {
        if (gpu < kBase || gpu - kBase > guest.size() || n > guest.size() - (gpu - kBase)) return false;
        std::memcpy(dst, guest.data() + (gpu - kBase), n);
        return true;
    }
    uint32_t tex_linear_stride(const nvn_texdesc*) { return 0; }
};
Host host_obj;
Host* host = &host_obj;

// ---- the rest of upload_inner's world: the other routes not taken, the CPU's unswizzle an identity ----
using u32 = uint32_t;
#define PROF(x)
uint64_t frame_no = 1;
int64_t st_uploads, st_bytes, st_unswizzle_bytes, st_unswizzle_ns;
enum UpRoute { UP_ASTC, UP_GPU, UP_CPU, UP_COUNT };
thread_local int up_route = UP_CPU;
using Ranges = std::vector<std::pair<uint64_t, uint64_t>>;
bool reuse_upload(Texture&, uint64_t) { return false; }
bool upload_astc_gpu(Texture&, uint64_t, const Ranges*) { return false; }
bool memory_has_shadow(uint64_t, uint64_t) { return false; }
bool upload_unswizzle_gpu(Texture&, uint64_t, const Ranges*) { return false; }
bool upload_all_zero(Texture&, uint64_t, const Ranges*, bool) { return false; }
struct FormatInfo { VkFormat format; };
FormatInfo vk_format(int) { return {VK_FORMAT_R8G8B8A8_UNORM}; }
VkFormat widened(VkFormat f, int* from) {
    *from = 0;
    return f;
}
uint32_t widen_alpha(VkFormat) { return 0xFF; }
void widen_rows(uint8_t*, const uint8_t*, size_t, int, int, uint32_t) { die("no widened format here"); }
bool env_on(const char*) { return false; }
void helper_thread_start() {}
void unswizzle_upload(std::span<uint8_t> dest, std::span<const uint8_t> src, uint32_t, uint32_t, uint32_t, uint32_t,
                      uint32_t, uint32_t) {
    require(src.size() >= dest.size(), "an unswizzle past its source");
    std::memcpy(dest.data(), src.data(), dest.size());   // (the layout is not this fixture's subject: texels as they are)
}
namespace Tegra::Texture {
void UnswizzleTexture(std::span<uint8_t>, std::span<const uint8_t>, u32, u32, u32, u32, u32, u32, u32) {}
namespace ASTC {
void DecompressSerial(std::span<const uint8_t>, u32, u32, u32, u32, u32, std::span<uint8_t>) { die("no ASTC here"); }
}  // namespace ASTC
}  // namespace Tegra::Texture

/* STAGING */

LevelGeo level_geo(const Texture& tex, uint32_t level) {   // (one level; a GOB row 8 blocks high, as the identity unswizzle reads it)
    require(level == 0, "one level in this fixture");
    LevelGeo g{};
    g.w = g.tw = tex.width, g.h = g.th = tex.height, g.d = g.td = 1;
    g.swizzled = ((uint64_t)g.tw * tex.bpb + 63) / 64 * ((g.th + 7) / 8) * 512;
    return g;
}

/* UPLOAD */

Texture tex;
void make(uint32_t layers, uint32_t w, uint32_t h, bool linear, bool sparse) {
    tex = Texture{};
    tex.gpu = kBase, tex.image = kImage;
    tex.width = w, tex.height = h, tex.layers = layers;
    tex.L.layer_size = (uint64_t)w * h * 4;
    tex.guest_size = tex.L.layer_size * layers;
    tex.d.linear = linear, tex.d.stride = linear ? w * 4 : 0;
    tex.sparse = sparse;
    tex.sparse_req.formatProperties.imageGranularity = {256, 128, 1};
    tex.sparse_req.imageMipTailFirstLod = 1;
    guest.resize(tex.guest_size);
    for (size_t i = 0; i < guest.size(); i++) guest[i] = (uint8_t)(1 + (i * 7 + i / tex.L.layer_size * 37) % 251);
}
void recording() {   // (a recording begun: texture_begin_recording's up_used)
    cmds.clear(), binds.clear(), copied.clear();
    up_used = false, reads = 0, fail_read = 0;
}
void next_recording() {   // (the retry, frames on: what read the arenas before done with)
    completed_value = rec_value++;
    recording();
}
/// Every layer copied once, each copy reading staging that holds that layer's texels
void whole_once(const char* what) {
    std::vector<int> seen(tex.layers, 0);
    for (const Copied& c : copied) {
        const VmaAllocation_T* a = arena_of(c.buffer);
        const uint32_t layer = c.r.imageSubresource.baseArrayLayer;
        require(layer < tex.layers, std::string(what) + ": a copy into a layer the texture does not have");
        const uint64_t n = (uint64_t)c.r.bufferRowLength * c.r.bufferImageHeight * 4;
        require(c.r.bufferOffset + n <= a->bytes.size() &&
                    !std::memcmp(a->bytes.data() + c.r.bufferOffset, guest.data() + layer * tex.L.layer_size, n),
                std::string(what) + ": a copy reads staging that does not hold its layer's texels");
        seen[layer]++;
    }
    for (uint32_t l = 0; l < tex.layers; l++)
        require(seen[l] == 1, std::string(what) + ": layer " + std::to_string(l) + " copied " + std::to_string(seen[l]) +
                                  " times, not once:" + joined(cmds));
}
/// What b5a9c737 records for an upload that cannot fail: each arena's copies, in the order staged, after a checkpoint
std::vector<std::string> expected_cmds(uint32_t w, uint32_t h, std::vector<std::vector<uint32_t>> per_arena) {
    std::vector<std::string> e{"barrier"};
    for (size_t a = 0; a < per_arena.size(); a++) {
        e.push_back("mark u 0x100000");
        std::string s = "copy";
        uint64_t at = 0;
        for (uint32_t layer : per_arena[a]) {
            s += " " + region(a, at, w, h, layer);
            at += ((uint64_t)w * h * 4 + 63) & ~63ull;   // (staging's alignment: the atom, 64 here)
        }
        e.push_back(s);
    }
    return e;
}
/// The sparse binds of whole layers, one batch for each list of layers
std::vector<std::string> expected_binds(uint32_t w, uint32_t h, std::vector<std::vector<uint32_t>> batches) {
    std::vector<std::string> e;
    if (!tex.sparse) return e;
    for (const auto& layers : batches) {
        std::string s = "bind";
        for (uint32_t layer : layers)
            for (uint32_t y = 0; y < h; y += 128)
                for (uint32_t x = 0; x < w; x += 256) s += " L0/" + std::to_string(layer) + "(" + std::to_string(x) + "," + std::to_string(y) + ")";
        e.push_back(s);
    }
    return e;
}
void same(const std::vector<std::string>& got, const std::vector<std::string>& want, const std::string& what) {
    require(got == want, what + ": recorded" + joined(got) + "\n  wanted" + joined(want));
}
void print_trace() {
    for (const std::string& c : cmds) std::printf("cmd %s\n", c.c_str());
    for (const std::string& b : binds) std::printf("sparse %s\n", b.c_str());
}

int run(int argc, char** argv) {
    require(argc == 4, "arguments: case linear|block sparse|plain");
    const std::string test = argv[1];
    const bool linear = std::string(argv[2]) == "linear", sparse = std::string(argv[3]) == "sparse";
    dev.props.limits.nonCoherentAtomSize = 64;
    if (test.rfind("ordinary-", 0) == 0) {   // (an upload that cannot fail: what it records, the commands b5a9c737 records)
        const uint32_t n = test == "ordinary-one" ? 1 : test == "ordinary-two" ? 2 : 3;
        const uint32_t w = n == 1 ? 256 : 512, h = n == 1 ? 128 : 384;
        make(n == 1 ? 2 : n, w, h, linear, sparse);
        recording();
        require(upload_inner(tex, nullptr), test + ": the upload failed");
        print_trace();
        std::vector<std::vector<uint32_t>> per = n == 1 ? std::vector<std::vector<uint32_t>>{{0, 1}}
                                                       : n == 2 ? std::vector<std::vector<uint32_t>>{{0}, {1}}
                                                                : std::vector<std::vector<uint32_t>>{{0}, {1}, {2}};
        same(cmds, expected_cmds(w, h, per), test);
        same(binds, expected_binds(w, h, per), test + " (sparse binds)");
        require(allocations.size() == per.size(), test + ": not the arenas expected");
        whole_once(test.c_str());
    } else if (test == "read-fails" || test == "read-fails-third" || test == "staging-fails" || test == "staging-fails-third") {
        // (the upload crosses into another arena, then a source is not readable as submitted, or the next arena cannot be
        // made: nothing of the image is written. The binds queued before are made, as before: not left for another texture.
        // staging-fails: the second arena, before any crossing)
        const bool staging_fails = test.rfind("staging-fails", 0) == 0;
        const uint32_t layers = test.ends_with("-third") ? 3 : 2;
        make(layers, 512, 384, linear, sparse);
        recording();
        if (staging_fails) arenas_left = (int)layers - 1;
        else fail_read = (int)layers;
        require(!upload_inner(tex, nullptr), test + ": the upload did not fail");
        require(cmds.empty() && copied.empty(),
                test + ": the failed upload recorded into the upload command buffer (texture_touch keeps its upload_gen, "
                       "and the image is sampled with these copies in it until the retry):" + joined(cmds));
        std::vector<std::vector<uint32_t>> before;
        for (uint32_t l = 0; l + 1 < layers; l++) before.push_back({l});
        same(binds, expected_binds(512, 384, before), test + " (the binds queued before the failure)");
        require(queued.empty(), test + ": sparse binds left queued for another texture's flush");
        // (tried again: every source readable, every arena there; the arenas of the failed try reused)
        next_recording();
        arenas_left = 1 << 30;
        require(upload_inner(tex, nullptr), test + ": the retry failed");
        print_trace();
        std::vector<std::vector<uint32_t>> per;
        for (uint32_t l = 0; l < layers; l++) per.push_back({l});
        same(cmds, expected_cmds(512, 384, per), test + " (the retry)");
        require(allocations.size() == layers, test + ": the retry did not stage into the arenas there");
        whole_once((test + " (the retry)").c_str());
    } else {
        die("unknown case " + test);
    }
    return 0;
}
}  // namespace fixture
int main(int argc, char** argv) { return fixture::run(argc, argv); }
