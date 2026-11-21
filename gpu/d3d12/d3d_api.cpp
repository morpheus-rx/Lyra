// (longshot) longshot_d3d12.dll's one export, mkwvk_init, and the renderer table it returns: the seam the Vulkan back end fills
// (gpu/vk/vk_api.h, its version included). host/rx_backend.c loads this DLL in place of longshot_vk.dll when RX_D3D12=1, and
// Vulkan when it does not start. docs/d3d12.md has the plan; M1 is a device, the swapchain, the op stream's CPU-visible
// operations, clears and presents.
//
// The host's option() and option_set() are the player's settings, longshot_options.ini read at mkwvk_init through the Insert
// menu's own rows (d3d_options.cpp), before the host can ask. The members left null are the ones the host checks for null
// (host/rx_backend.c), the control bridge's setting and setting_set among them (no menu here to set a row). Intel XeSS's
// (d3d_temporal.cpp) answers the host's camera jitter, and with its Native AA the 3D's scale.
#include "d3d_draw.h"
#include "d3d_options.h"
#include "d3d_prepare.h"
#include "d3d_temporal.h"

#include "../vk/auto_settings.h"
#include "../vk/switches.h"

#include <cstdlib>
#include <cstring>

namespace d3d {
namespace {

std::string description;

int api_start(void* hwnd) {
    static bool started;
    if (started) return 1;
    mkwvk::switches::report(_environ, [](const char* line) {
        logf("d3d12: %s", strncmp(line, "vk: ", 4) ? line : line + 4);
    });
    if (!present_start(hwnd)) {
        logf("d3d12: the window's swapchain was not made: this back end does not start");
        return 0;
    }
    replay_start();
    started = true;
    logf("d3d12: started on %s (M2: draws with the programs translated to DXIL, sampled textures)", dev.name.c_str());
    return 1;
}
void api_resize(int width, int height) { present_resize(width, height); }
const char* api_describe() { return description.c_str(); }
void api_stats(int64_t* draws, int64_t* skipped, int64_t* pipelines) {
    draw_stats(draws, nullptr, nullptr, nullptr);
    if (skipped) *skipped = draws_skipped();
    if (pipelines) *pipelines = 0;
}
void api_submit(const uint64_t* handles, int n) { submit(handles, n, 0); }
uint64_t api_fence() { return fence_now(); }
uint64_t api_pushed() { return pushed_now(); }
uint64_t api_replayed() { return replayed_now(); }
int api_wait(uint64_t fence, uint64_t timeout_ns) { return wait_for(fence, timeout_ns); }
void api_wait_writebacks_reading(const void*, uint64_t) {}   // (nothing the GPU drew is written back yet)
void api_finish() { finish(); }
void api_present(const nvn_tex* t, const int crop[4]) { present(t, crop); }
void api_register_texture(int id, const nvn_tex* t, const nvn_view* v) { texture_registration(id, t, v); }
void api_register_sampler(int id, const nvn_samp_par* p) { sampler_registration(id, p); }
void api_set_texture_pool_size(int) {}
void api_texture_released(const nvn_tex*) {}
void api_program_released(const nvn_prog* p) { program_released(p); }
// (ReadTexels, WriteTexels: the CPU's copies, after what the GPU's timeline writes before them, as the Vulkan back end)
void api_read_texels(const nvn_tex* t, unsigned level, unsigned layer0, const NVNcopyRegion* r, uint8_t* dst, uint64_t row,
                     uint64_t img) {
    finish();
    texels(t, level, layer0, r, dst, row, img, false);
}
void api_write_texels(const nvn_tex* t, unsigned level, unsigned layer0, const NVNcopyRegion* r, const uint8_t* src,
                      uint64_t row, uint64_t img) {
    finish();
    texels(t, level, layer0, r, const_cast<uint8_t*>(src), row, img, true);
}
// (what a shader stores into a pool opened in place is in guest memory once the GPU passed it, which the game's wait before this
// saw; the rest of what the GPU writes the retire thread writes, in order)
void api_invalidate(uint64_t, uint64_t) {}
// (version 31: what the host asks before it gives up the game thread's virtual core for nvn_invalidate. Nothing here waits:
// done, the core kept)
int api_invalidate_quick(uint64_t, uint64_t) { return 1; }
int api_guest_imported(uint64_t lo, uint64_t hi) { return inplace_covers(lo, hi) ? 1 : 0; }
void api_event_signal(uint64_t gpu, uint32_t value) { event_signal(gpu, value); }
void api_submit_q(const uint64_t* handles, int n, uint64_t queue) { submit(handles, n, queue); }
uint64_t api_fence_q(uint64_t queue) { return fence_of(queue); }
int api_option(int id) {
    // (the camera jitter's scene size and sequence while XeSS draws, as the Vulkan back end's jitter_option; none otherwise)
    if (id == HOS_OPT_DLSS_JITTER_W || id == HOS_OPT_DLSS_JITTER_H || id == HOS_OPT_DLSS_JITTER_PHASES) {
        const MkwVkJitter j = temporal_jitter_sample();
        return (int)(id == HOS_OPT_DLSS_JITTER_W ? j.width : id == HOS_OPT_DLSS_JITTER_H ? j.height : j.phases);
    }
    // (XeSS's Native AA: the 3D at the output's size, not the game's dynamic resolution; the Vulkan back end's
    // temporal_full_scale)
    if ((id == 2 || id == 3) && temporal_full_scale()) return id == 2 ? 0 : 10000;
    return options_answer(id);
}
void api_jitter_sample(MkwVkJitter* out) { *out = temporal_jitter_sample(); }
void api_option_set(int id, int value) { options_set(id, value); }
void api_frame_info(int64_t* presents, int64_t* draws, int* width, int* height) { frame_info(presents, draws, width, height); }
int api_shot(const char* path, int64_t after, void (*done)(void* ctx, int64_t present, int ok), void* ctx) {
    return shot(path, after, done, ctx);
}

const MkwVkRenderer table = {
    .version = MKWVK_API_VERSION,
    .start = api_start,
    .resize = api_resize,
    .describe = api_describe,
    .stats = api_stats,
    .nvn_submit = api_submit,
    .nvn_fence = api_fence,
    .nvn_pushed = api_pushed,
    .nvn_replayed = api_replayed,
    .nvn_wait = api_wait,
    .wait_writebacks_reading = api_wait_writebacks_reading,
    .nvn_finish = api_finish,
    .nvn_present = api_present,
    .nvn_register_texture = api_register_texture,
    .nvn_register_sampler = api_register_sampler,
    .nvn_set_texture_pool_size = api_set_texture_pool_size,
    .nvn_texture_released = api_texture_released,
    .nvn_program_released = api_program_released,
    .nvn_read_texels = api_read_texels,
    .nvn_write_texels = api_write_texels,
    .nvn_invalidate = api_invalidate,
    .guest_imported = api_guest_imported,
    .nvn_event_signal = api_event_signal,
    .option = api_option,
    .nvn_submit_q = api_submit_q,
    .nvn_fence_q = api_fence_q,
    .option_set = api_option_set,
    .jitter_sample = api_jitter_sample,
    .frame_info = api_frame_info,
    .shot = api_shot,
    .nvn_invalidate_quick = api_invalidate_quick,
};

/// The player's settings, once, before the host can ask for one (d3d_options.cpp), with Auto (this PC)'s memory tier for the
/// Shadow resolution's Auto: this card's (auto_settings.h, as the Vulkan back end's menu_auto_for_gpu chooses it)
void settings_load() {
    ::auto_settings::Hardware hw;
    DXGI_ADAPTER_DESC1 ad{};
    if (dev.adapter && SUCCEEDED(dev.adapter->GetDesc1(&ad))) hw.vram_mb = (uint32_t)(ad.DedicatedVideoMemory >> 20);
    D3D12_FEATURE_DATA_ARCHITECTURE arch{};
    hw.integrated = SUCCEEDED(dev.dev->CheckFeatureSupport(D3D12_FEATURE_ARCHITECTURE, &arch, sizeof arch)) && arch.UMA;
    hw.mesh_native = dev.caps.mesh_shaders;
    MEMORYSTATUSEX ms{};
    ms.dwLength = sizeof ms;
    if (GlobalMemoryStatusEx(&ms)) hw.ram_mb = (uint32_t)(ms.ullTotalPhys >> 20);
    const ::auto_settings::Choice choice = ::auto_settings::choose(hw);
    const char* path = host->options_path ? host->options_path() : nullptr;
    const OptionsRead read = options_load(path, choice.tier);
    options_gpu(ad.VendorId == 0x8086 && hw.integrated);   // (device_policy.h native_zstd_keep_core: an Intel integrated GPU)
    if (read.file)
        logf("d3d12: the options file: %d of its %d lines are the menu's rows, read (%d buttons hold-to-toggle); Auto (this PC): %s",
             read.rows, read.lines, read.toggles, choice.why);
    else
        logf("d3d12: no options file: every row's default; Auto (this PC): %s", choice.why);
    logf("d3d12: settings: %s", options_summary().c_str());
}

}  // namespace
}  // namespace d3d

const MkwVkRenderer* mkwvk_init(const MkwVkHost* host) {
    if (!host || host->version != MKWVK_API_VERSION) return nullptr;
    d3d::host = host;
    if (!d3d::device_create()) return nullptr;
    d3d::description = d3d::dev.name + " (Direct3D 12)";
    d3d::settings_load();
    d3d::temporal_start();   // (Intel XeSS, when asked for: its library, a context and its pipelines built meanwhile)
    d3d::prepare_start();    // (RX_D3D12_PREPARE=1: the shader list translated into the program cache, the game going on)
    return &d3d::table;
}
