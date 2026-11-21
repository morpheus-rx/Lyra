// Authored API spies around functions inserted from vk_framegen.cpp by test_upscale_independent.py.
#ifdef _WIN32
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include <mutex>
#include <utility>
#include "vk_present_rect.h"
#include "crt_policy.h"
namespace crt_policy = mkwvk::crt_policy;
using mkwvk::PresentSourceRect;
using mkwvk::present_source_rect;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
using VkImage = uint64_t;
using VkImageView = uint64_t;
using VkSampler = uint64_t;
using VkCommandBuffer = int;
using VkDescriptorType = int;
using VkImageUsageFlags = int;
using VkFormat = int;
constexpr uint64_t VK_NULL_HANDLE = 0;
constexpr int VK_SUCCESS = 0, VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO = 1;
constexpr int VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER = 2, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE = 3;
constexpr int VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE = 4, VK_FILTER_LINEAR = 5, VK_FILTER_NEAREST = 6;
constexpr int VK_FORMAT_R8G8B8A8_UNORM = 7, VK_IMAGE_LAYOUT_GENERAL = 8, VK_IMAGE_ASPECT_COLOR_BIT = 9;
constexpr int VK_FORMAT_A2B10G10R10_UNORM_PACK32 = 10;
constexpr int VK_IMAGE_USAGE_SAMPLED_BIT = 1, VK_IMAGE_USAGE_TRANSFER_DST_BIT = 2;
constexpr int VK_IMAGE_USAGE_STORAGE_BIT = 4, VK_IMAGE_USAGE_TRANSFER_SRC_BIT = 8;
const uint32_t FG_SCALE_COMP_SPV[] = {123}, FG_SCALE_PQ_COMP_SPV[] = {456};
// (gpu/vk/vk_builtin_spv.h's lookup as with RX_VK_SHADER_DIR unset: the compiled-in words themselves)
#define BUILTIN_SPV_ARGS(words) words, sizeof words
struct Img { VkImage image = 0; VkImageView view = 0; };
struct Pipe { uint64_t set = 0, layout = 0, pipe = 0; };
struct VkSamplerCreateInfo {
    int sType, addressModeU = 0, addressModeV = 0, addressModeW = 0;
    float maxLod = 0; int magFilter = 0, minFilter = 0;
};
struct Offset { int x = 0, y = 0, z = 0; };
struct Layers { int aspect = 0, level = 0, first = 0, count = 0; };
struct VkImageBlit { Layers srcSubresource, dstSubresource; Offset srcOffsets[2], dstOffsets[2]; };
struct Extent { uint32_t width = 0, height = 0, depth = 0; };
struct VkImageCopy { Layers srcSubresource; Offset srcOffset; Layers dstSubresource; Offset dstOffset; Extent extent; };
struct { int upscale = 0, sharpness = 0, framegen = 0, crt_filter = 0; } opts;
int framegen_running() { return opts.framegen; }   // (vk_framegen.cpp: the row's value, no change waiting for a restart)
struct SpyMutex {
    bool held = false;
    void lock() { CHECK(!held); held = true; }
    void unlock() { CHECK(held); held = false; }
};
struct { bool push_descriptor = true, offscreen = false; int device = 1; SpyMutex present_mu; } dev;
// Only used by framegen_on and by the original scaler's negative control. No interpolation is initialized.
struct {
    bool init = false, failed = false, thread_started = false;
    Pipe scale; VkSampler linear = 0; Img cropped, scaled;
    uint32_t cropped_w = 0, cropped_h = 0, scaled_w = 0, scaled_h = 0;
} fg;
bool vkCmdPushDescriptorSetKHR = true;
int pipe_calls = 0, sampler_calls = 0, image_calls = 0, dispatches = 0, blits = 0, copies = 0, logs = 0;
int destroyed_pipes = 0, destroyed_layouts = 0, destroyed_sets = 0, waits = 0, flushes = 0;
bool pipe_fail = false, sampler_fail = false, image_fail = false, pq_pipe_fail = false;
uint64_t next_handle = 100;
uint32_t made_w = 0, made_h = 0, dispatched_w = 0, dispatched_h = 0;
int made_usage = 0, made_format = 0, dispatched_mode = -1;
uint64_t dispatched_pipe = 0;
float dispatched_sharp = -1, dispatched_x0 = -1, dispatched_x1 = -1;
int dispatched_side = -1;
int dispatched_crop[4] = {-1, -1, -1, -1};
VkImageView sampled_view = 0;
VkImageBlit last_blit;
VkImageCopy last_copy;
// (fg_scale's pipeline is 3; fg_scale_pq's, the game's own HDR10 picture's, 5)
bool make_pipe(Pipe& p, const uint32_t* code, size_t bytes, std::initializer_list<int> types, uint32_t push) {
    const bool pq = code == FG_SCALE_PQ_COMP_SPV;
    CHECK((pq ? bytes == sizeof FG_SCALE_PQ_COMP_SPV : code == FG_SCALE_COMP_SPV && bytes == sizeof FG_SCALE_COMP_SPV));
    CHECK(types.size() == 3 && push == 36);
    CHECK(*types.begin() == VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER && *(types.begin() + 1) == VK_DESCRIPTOR_TYPE_STORAGE_IMAGE);
    const bool fail = pq ? pq_pipe_fail : pipe_fail;
    ++pipe_calls; p.set = 1; p.layout = 2; p.pipe = fail ? 0 : pq ? 5 : 3; return !fail;
}
int vkCreateSampler(int, const VkSamplerCreateInfo* s, void*, VkSampler* out) {
    CHECK(s->magFilter == VK_FILTER_LINEAR && s->minFilter == VK_FILTER_LINEAR);
    ++sampler_calls; *out = sampler_fail ? 0 : 4; return sampler_fail ? -1 : VK_SUCCESS;
}
void vkDestroyPipeline(int, uint64_t, void*) { ++destroyed_pipes; }
void vkDestroyPipelineLayout(int, uint64_t, void*) { ++destroyed_layouts; }
void vkDestroyDescriptorSetLayout(int, uint64_t, void*) { ++destroyed_sets; }
void queue_flush_locked() { CHECK(dev.present_mu.held); ++flushes; }
void vkDeviceWaitIdle(int) {
    CHECK(dev.present_mu.held); // the real scaler must take the submit lock before waiting
    CHECK(flushes > waits); // upstream batching must be drained before waiting for idle
    ++waits;
}
// vk_replay.cpp's helper (it also takes the present queue's own lock, which this fixture has no queue for): drain, then idle
void device_wait_idle_locked() { queue_flush_locked(); vkDeviceWaitIdle(dev.device); }
void drop_img(Img& i) { i = {}; }
bool make_img(Img& i, uint32_t w, uint32_t h, int format, int usage) {
    CHECK(w && h && (format == VK_FORMAT_R8G8B8A8_UNORM || format == VK_FORMAT_A2B10G10R10_UNORM_PACK32));
    ++image_calls; made_w = w; made_h = h; made_usage = usage; made_format = format;
    if (image_fail) { image_fail = false; i.image = ++next_handle; return false; } // image made, view failed
    i.image = ++next_handle; i.view = ++next_handle; return true;
}
void to_general(int, VkImage image) { CHECK(image); }
void full_barrier(int) {}
void vkCmdBlitImage(int, VkImage src, int, VkImage dst, int, int count, const VkImageBlit* b, int filter) {
    CHECK(src == 11 && dst && count == 1 && filter == VK_FILTER_NEAREST);
    ++blits; last_blit = *b;
}
void vkCmdCopyImage(int, VkImage src, int, VkImage dst, int, int count, const VkImageCopy* c) {
    CHECK(src == 11 && dst && count == 1);
    ++copies; last_copy = *c;
}
void pass(int, const Pipe& p, std::initializer_list<std::pair<VkImageView, VkSampler>> b,
          uint32_t w, uint32_t h, const void* data, uint32_t bytes) {
    CHECK((p.pipe == 3 || p.pipe == 5) && b.size() == 3 && b.begin()->first && b.begin()->second == 4 && bytes == 36);
    CHECK((b.begin() + 2)->first && (b.begin() + 2)->second == 4);
    CHECK((b.begin() + 1)->first && !(b.begin() + 1)->second);
    struct PC { int mode; float sharp; float x0, x1; int side; int crop[4]; } pc;
    std::memcpy(&pc, data, sizeof pc);
    ++dispatches; dispatched_mode = pc.mode; dispatched_sharp = pc.sharp;
    dispatched_side = pc.side; dispatched_x0 = pc.x0; dispatched_x1 = pc.x1;
    std::memcpy(dispatched_crop, pc.crop, sizeof dispatched_crop);
    dispatched_w = w; dispatched_h = h; sampled_view = b.begin()->first; dispatched_pipe = p.pipe;
}
void logf(const char*, ...) { CHECK(dispatches > 0); ++logs; }
// This spy covers the production scaler's routing into CRT, not the shader's pixels/resources.
int crt_calls = 0, crt_after_dispatches = 0;
uint32_t crt_sw = 0, crt_sh = 0, crt_dw = 0, crt_dh = 0;
bool crt_available = true;
VkImageView crt_source = 0;
VkImage record_crt(int, VkImageView src, uint32_t sw, uint32_t sh, uint32_t dw, uint32_t dh, VkImageView& view) {
    ++crt_calls; crt_sw = sw; crt_sh = sh; crt_dw = dw; crt_dh = dh; crt_source = src;
    crt_after_dispatches = dispatches;
    if (!crt_available) return VK_NULL_HANDLE;
    view = 99; return 98;
}
// PRODUCTION_FUNCTIONS
void reset() {
    scale = {}; fg = {}; opts = {}; wide_now = WideSides{}; dev.push_descriptor = true; vkCmdPushDescriptorSetKHR = true;
    pipe_calls = sampler_calls = image_calls = dispatches = blits = copies = waits = flushes = 0;
    destroyed_pipes = destroyed_layouts = destroyed_sets = 0;
    pipe_fail = sampler_fail = image_fail = pq_pipe_fail = false;
    crt_calls = crt_after_dispatches = 0; crt_available = true;
}
VkImage draw(const int* crop = nullptr, uint32_t dw = 2560, uint32_t dh = 1440, bool pq = false) {
    return framegen_scale(1, 12, 11, 2560, 1440, crop, dw, dh, pq);
}
int main() {
    reset(); CHECK(!draw()); CHECK(pipe_calls == 0 && image_calls == 0 && dispatches == 0);
    opts.upscale = 1;
    CHECK(!framegen_scale(1, 0, 11, 2560, 1440, nullptr, 100, 100, false));
    CHECK(!framegen_scale(1, 12, 11, 0, 1440, nullptr, 100, 100, false));
    CHECK(!draw(nullptr, 0));
    const int bad[][4] = {{-1,0,10,10}, {2560,0,10,10}, {0,1440,10,10}};
    for (const auto& crop : bad) CHECK(!draw(crop));
    CHECK(pipe_calls == 0 && image_calls == 0);
    for (int mode : {1, 2, 0}) {
        reset(); opts.upscale = mode; opts.sharpness = mode ? 0 : 37;
        CHECK(!framegen_on() && !fg.init && !fg.thread_started);
        CHECK(draw()); // original FG-off implementation returns null here
        CHECK(pipe_calls == 1 && sampler_calls == 1 && dispatches == 1 && image_calls == 1);
        CHECK(dispatched_mode == mode && dispatched_sharp == (mode ? 0.0f : 0.37f));
        CHECK(dispatched_w == 2560 && dispatched_h == 1440 && sampled_view == 12);
        CHECK(made_usage == (VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT));   // (sampled: the HDR pass reads it)
        CHECK(draw()); CHECK(pipe_calls == 1 && sampler_calls == 1 && image_calls == 1);
        CHECK(!fg.init && !fg.thread_started && !framegen_on());
        opts.upscale = opts.sharpness = 0; CHECK(!draw());
        CHECK(dispatches == 2 && image_calls == 1 && pipe_calls == 1);
    }
    // (ultrawide's menu sides alone run the pass, with the plain copy, and push the middle 16:9's edges)
    reset(); wide_now = WideSides{0.25f, 2}; CHECK(draw());
    CHECK(dispatches == 1 && dispatched_mode == 0 && dispatched_sharp == 0.0f);
    CHECK(dispatched_side == 2 && dispatched_x0 == 0.25f && dispatched_x1 == 0.75f);
    wide_now = WideSides{}; CHECK(!draw()); CHECK(dispatches == 1);
    // (the blurred sides: first the picture at 1/8, then the pass, which reads it)
    reset(); wide_now = WideSides{0.25f, 1}; CHECK(draw());
    CHECK(dispatches == 2 && dispatched_side == 1 && dispatched_x0 == 0.25f && dispatched_x1 == 0.75f);
    CHECK(image_calls == 2);
    reset(); opts.upscale = 1; opts.framegen = std::atoi(std::getenv("RX_VK_FRAMEGEN")) == 0 ? 2 : 0;
    CHECK(!framegen_on()); CHECK(draw()); CHECK(!fg.init && !fg.thread_started);
    reset(); opts.upscale = 1; pipe_fail = true;
    CHECK(!draw() && scale.failed && !fg.failed); CHECK(pipe_calls == 1 && sampler_calls == 0 && dispatches == 0);
    CHECK(destroyed_sets == 1 && destroyed_layouts == 1 && destroyed_pipes == 0);
    pipe_fail = false; CHECK(!draw() && pipe_calls == 1); // cached failure, no per-frame allocation loop
    reset(); opts.upscale = 2; sampler_fail = true;
    CHECK(!draw() && dispatches == 0 && image_calls == 0);
    CHECK(destroyed_sets == 1 && destroyed_layouts == 1 && destroyed_pipes == 1);
    reset(); opts.upscale = 1; dev.push_descriptor = false; CHECK(!draw()); CHECK(pipe_calls == 0);
    reset(); opts.upscale = 1; CHECK(draw());
    image_fail = true; CHECK(!draw(nullptr, 1920, 1080));
    CHECK(scale.scaled_w == 0 && scale.scaled_h == 0 && !scale.scaled.image);
    CHECK(draw()); CHECK(image_calls == 3 && dispatches == 2); // old size must allocate again after failure
    reset(); opts.upscale = 2;
    const int crop[] = {2500, 1400, 100, 100}; CHECK(draw(crop, 1920, 1080));
    CHECK(blits == 0 && copies == 0 && sampled_view == 12 && !scale.cropped.image);
    CHECK(dispatched_crop[0] == 2500 && dispatched_crop[1] == 1400 && dispatched_crop[2] == 60 && dispatched_crop[3] == 40);
    const int resized_crop[] = {0,0,1280,720}; CHECK(draw(resized_crop, 1920, 1080));
    CHECK(blits == 0 && copies == 0 && sampled_view == 12 && !fg.init && !fg.thread_started);
    CHECK(dispatched_crop[0] == 0 && dispatched_crop[1] == 0 && dispatched_crop[2] == 1280 && dispatched_crop[3] == 720);
    CHECK(logs == (std::getenv("RX_VK_UPSCALE_LOG") ? 1 : 0));
    // (Native HDR, pq: the game's PQ picture scaled by fg_scale_pq, made at its first use, into RGB10A2 images; cropped
    // scaling samples src directly through its PQ view with crop UVs, zero scale.cropped copy; the SDR picture's images
    // made again in RGBA8 after it)
    reset(); opts.sharpness = 50;
    CHECK(draw(nullptr, 2560, 1440, true));
    CHECK(pipe_calls == 2 && dispatched_pipe == 5 && image_calls == 1 && made_format == VK_FORMAT_A2B10G10R10_UNORM_PACK32);
    CHECK(draw(nullptr, 2560, 1440, true)); CHECK(pipe_calls == 2 && image_calls == 1 && dispatched_pipe == 5);
    const int pq_crop[] = {160, 90, 2240, 1260};
    CHECK(draw(pq_crop, 2560, 1440, true));
    CHECK(copies == 0 && blits == 0 && sampled_view == 12 && made_format == VK_FORMAT_A2B10G10R10_UNORM_PACK32);
    CHECK(dispatched_crop[0] == 160 && dispatched_crop[1] == 90 && dispatched_crop[2] == 2240 && dispatched_crop[3] == 1260);
    const int waited = waits;
    CHECK(draw(pq_crop, 2560, 1440, false));
    CHECK(dispatched_pipe == 3 && blits == 0 && copies == 0 && made_format == VK_FORMAT_R8G8B8A8_UNORM && waits > waited);
    CHECK(draw(pq_crop, 2560, 1440, true) && dispatched_pipe == 5 && copies == 0 && pipe_calls == 2);
    // (ultrawide's blurred sides: fg_scale_pq writes the 1/8 picture too, so it is RGB10A2 as well)
    reset(); wide_now = WideSides{0.25f, 1}; CHECK(draw(nullptr, 2560, 1440, true));
    CHECK(dispatches == 2 && dispatched_pipe == 5 && image_calls == 2 && made_format == VK_FORMAT_A2B10G10R10_UNORM_PACK32);
    // (fg_scale_pq not made: the game's picture unscaled, said once and not tried again; the SDR picture still scaled)
    reset(); opts.upscale = 1; CHECK(draw()); pq_pipe_fail = true;
    const int logged = logs;
    CHECK(!draw(nullptr, 2560, 1440, true) && pipe_calls == 2 && logs == logged + 1 && dispatches == 1);
    CHECK(!draw(nullptr, 2560, 1440, true) && pipe_calls == 2 && logs == logged + 1);
    CHECK(draw() && dispatched_pipe == 3 && dispatches == 2);
    // CRT is independent of interpolation and window effects when the picture does not need shrinking.
    // Off keeps main's zero-work route at the same size.
    for (int mode = 1; mode <= 4; ++mode) {
        reset(); opts.crt_filter = mode;
        CHECK(draw() == 98 && scale.output_view == 99);
        CHECK(crt_calls == 1 && pipe_calls == 0 && image_calls == 0 && dispatches == 0);
        CHECK(crt_sw == 2560 && crt_sh == 1440 && crt_dw == 2560 && crt_dh == 1440 && crt_source == 12);
        CHECK(draw(nullptr, 3840, 2160) == 98 && crt_dw == 3840 && crt_dh == 2160);
        CHECK(crt_calls == 2 && pipe_calls == 0 && image_calls == 0 && dispatches == 0);
        CHECK(!fg.init && !fg.thread_started);
        opts.crt_filter = 0; CHECK(!draw() && crt_calls == 2);
    }
    // Main's mandatory downscale precedes CRT even with Window scaling filter Off and Sharpness 0.
    // Either source dimension can require it; CRT Off still retains that filtered downscale.
    const uint32_t smaller[][2] = {{1920, 1080}, {1280, 1440}, {2560, 720}};
    for (const auto& size : smaller) for (int mode = 0; mode <= 4; ++mode) {
        reset(); opts.crt_filter = mode;
        const VkImage shrunk = draw(nullptr, size[0], size[1]);
        CHECK(shrunk == (mode ? 98 : scale.scaled.image));
        CHECK(pipe_calls == 1 && image_calls == 1 && dispatches == 1 && made_format == VK_FORMAT_R8G8B8A8_UNORM);
        CHECK(dispatched_mode == 0 && dispatched_sharp == 0 && dispatched_w == size[0] && dispatched_h == size[1]);
        CHECK(sampled_view == 12 && !fg.init && !fg.thread_started);
        CHECK(crt_calls == (mode ? 1 : 0));
        if (mode) {
            CHECK(crt_source == scale.scaled.view && crt_after_dispatches == 1 && scale.output_view == 99);
            CHECK(crt_sw == size[0] && crt_sh == size[1] && crt_dw == size[0] && crt_dh == size[1]);
            crt_available = false;
            CHECK(draw(nullptr, size[0], size[1]) == scale.scaled.image && scale.output_view == scale.scaled.view);
            CHECK(dispatches == 2 && image_calls == 1 && pipe_calls == 1);
        }
    }
    // Shrink is based on the checked crop, not unused pixels in its containing image.
    reset(); CHECK(!draw(resized_crop, 1280, 720));
    CHECK(pipe_calls == 0 && image_calls == 0 && dispatches == 0 && crt_calls == 0);
    opts.crt_filter = 1;
    CHECK(draw(resized_crop, 1280, 720) == 98 && crt_source == scale.cropped.view);
    CHECK(crt_sw == 1280 && crt_sh == 720 && blits == 1 && pipe_calls == 0 && dispatches == 0);
    reset(); opts.crt_filter = 1;
    CHECK(draw(crop, 1920, 1080) == 98 && crt_sw == 60 && crt_sh == 40 && crt_source == scale.cropped.view);
    CHECK(blits == 1 && image_calls == 1 && pipe_calls == 0);
    reset(); opts.crt_filter = 2; opts.sharpness = 50;
    CHECK(draw(nullptr, 1920, 1080) == 98 && dispatches == 1 && crt_source == scale.scaled.view);
    CHECK(crt_sw == 1920 && crt_sh == 1080);
    crt_available = false;
    CHECK(draw() == scale.scaled.image && scale.output_view == scale.scaled.view);
    opts.sharpness = 0; CHECK(!draw());
    reset(); opts.crt_filter = 1;
    CHECK(!draw(nullptr, 2560, 1440, true) && crt_calls == 0 && image_calls == 0 && pipe_calls == 0);
    // Native PQ still bypasses CRT, but shrinking keeps main's 10-bit scale pass.
    const VkImage pq_shrunk = draw(nullptr, 1920, 1080, true);
    CHECK(pq_shrunk == scale.scaled.image && crt_calls == 0);
    CHECK(pipe_calls == 2 && dispatches == 1 && dispatched_pipe == 5 && made_format == VK_FORMAT_A2B10G10R10_UNORM_PACK32);
    opts.sharpness = 50;
    CHECK(draw(nullptr, 1920, 1080, true) && crt_calls == 0 && made_format == VK_FORMAT_A2B10G10R10_UNORM_PACK32);
    std::puts("PASS: production scaler works independently, caches/retries safely, scales Native HDR's picture in 10 bits, "
              "keeps downscaling before CRT, and leaves interpolation uninitialized");
}
