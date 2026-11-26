// (longshot) The Insert menu on Direct3D 12 (docs/d3d12.md §2): gpu/vk/vk_menu.cpp, its model and modules with their hooks,
// built into this DLL as they are into the Vulkan back end's, and what they ask the renderer, answered here for this one. The
// menu reads and saves longshot_options.ini (menu_init, at mkwvk_init), opens with its key, draws over the swapchain's buffer
// at each present (menu_tick and menu_record, d3d_present.cpp; d3d_ui.cpp draws) and answers the host's option() and the
// control bridge's setting and setting_set (d3d_options.cpp, d3d_api.cpp). What it asks of the renderer: the device (the
// menu's dev, filled from this back end's: its name, vendor, memory, the window's size), this back end's counters for the FPS
// counter (whose measurements, vk_fps.cpp, are built in too), Intel XeSS's state for the Upscaler row; and the Vulkan back
// end's own engines (DLSS, FSR, Reflex, Anti-Lag, its frame generation, the output's trial), which are none here: each says so
// as a build without them does.
#include "d3d_draw.h"
#include "d3d_options.h"
#include "d3d_temporal.h"
#include "d3d_ui.h"
#include "d3d_xefg.h"
#include "d3d_xess.h"
#include "d3d_xell.h"

#include "vk_antilag.h"
#include "vk_draw.h"
#include "vk_dlss.h"
#include "vk_fps.h"
#include "vk_framegen.h"
#include "vk_fsr3.h"
#include "vk_fsr3fi.h"
#include "vk_fsr4.h"
#include "vk_internal.h"
#include "vk_menu.h"
#include "vk_paths.h"
#include "vk_reflex.h"
#include "perf_report.h"
#include "reshade/fx_runtime.h"
#include "status_line.h"
#include "vk_state.h"
#include "vk_temporal.h"
#include "vk_texture.h"
#include "vk_xess.h"
#include "auto_settings.h"
#include "upscaler_rows.h"
#include "xess_rules.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <thread>

namespace d3d {
void shader_stats(int64_t* translated, int64_t* failed);   // (d3d_shader.h's: the programs translated, those that failed)
}

namespace mkwvk {

extern std::recursive_mutex menu_mu;   // (vk_menu.cpp: the rows' values and the file, between the present, the game and the
                                       // control bridge)

// ---- the renderer the menu knows: vk_internal.h's, filled from this back end's (d3d::menu_start) ----
const MkwVkHost* host;
Device dev;   // (props, swap_extent, memory_budget: what the menu reads; device stays null, so the menu asks no Vulkan probe)
int64_t prof_ns[PROF_COUNT];
std::vector<std::string> gpu_device_names;
std::vector<gpu_choice::Card> gpu_device_cards;
std::atomic<bool> present_native_pq{false};   // (no HDR here)

void logf(const char* fmt, ...) {
    char b[2048];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    if (host && host->log) host->log(b);
}

std::string options_path() {
    if (host && host->options_path)
        if (const char* p = host->options_path()) return p;
    return "";
}
HWND app_window() { return d3d::present_window(); }
/// The driver as its maker numbers it, from the user-mode driver's Windows version a.b.c.d (d3d_device.cpp): NVIDIA's 581.57 out
/// of 32.0.15.8157 (the last five digits of c and d), Intel's 101.9175 out of 32.0.101.9175 (c.d), others' c.d. After the
/// maker's name, as the Vulkan back end's driver names itself (NVIDIA 581.57, Intel Corporation 101.9175): the performance
/// summary's driver label, which the relay cuts to its first major.minor after the words (32.0 would be every driver). A
/// version not of four numbers: as it is
std::string driver_label(uint32_t vendor, const std::string& version) {
    unsigned a = 0, b = 0, c = 0, d = 0;
    char end = 0;
    const char* who = vendor == 0x10de ? "NVIDIA" : vendor == 0x8086 ? "Intel Corporation" : vendor == 0x1002 ? "AMD" : "";
    char out[96];
    if (sscanf(version.c_str(), "%u.%u.%u.%u%c", &a, &b, &c, &d, &end) != 4 || c > 99999 || d > 99999)
        snprintf(out, sizeof out, "%s%s%s", who, *who ? " " : "", version.c_str());
    else if (vendor == 0x10de) {
        const unsigned n = (c % 10) * 10000 + d;   // (32.0.15.8157: 58157, 581.57)
        snprintf(out, sizeof out, "NVIDIA %u.%02u", n / 100, n % 100);
    } else {
        snprintf(out, sizeof out, "%s%s%u.%u", who, *who ? " " : "", c, d);
    }
    return out;
}
/// (the log, the bug report, the performance summary) the driver as its maker numbers it, then Windows' version of it
std::string driver_text() {
    return driver_label(d3d::dev.vendor, d3d::dev.driver) + " (" + (d3d::dev.driver.empty() ? "?" : d3d::dev.driver) +
           ", Direct3D 12)";
}
std::string device_name_text() { return d3d::dev.name; }
std::string device_report_text() { return d3d::dev.name + ", " + driver_text(); }
uint64_t device_vram_bytes() {
    DXGI_ADAPTER_DESC1 ad{};
    return d3d::dev.adapter && SUCCEEDED(d3d::dev.adapter->GetDesc1(&ad)) ? (uint64_t)ad.DedicatedVideoMemory : 0;
}
/// The refresh rate of the window's display in mHz, asked again once a second at most (vk_main.cpp's, the same rule)
int display_refresh_mhz() {
    static std::atomic<int> cached{0};
    static std::atomic<int64_t> asked_at{0};
    const int64_t now =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
    const int64_t last = asked_at.load(std::memory_order_relaxed);
    if (last && now - last < 1000) return cached.load(std::memory_order_relaxed);
    asked_at.store(now, std::memory_order_relaxed);
    int mhz = 0;
    MONITORINFOEXW mi{};
    mi.cbSize = sizeof mi;
    DEVMODEW dm{};
    dm.dmSize = sizeof dm;
    if (const HWND w = app_window(); w && GetMonitorInfoW(MonitorFromWindow(w, MONITOR_DEFAULTTONEAREST), &mi) &&
                                     EnumDisplaySettingsW(mi.szDevice, ENUM_CURRENT_SETTINGS, &dm) && dm.dmDisplayFrequency > 1)
        mhz = (dm.dmDisplayFrequency + 1) % 6 == 0 ? (int)((dm.dmDisplayFrequency + 1) * 1000000ull / 1001)
                                                    : (int)dm.dmDisplayFrequency * 1000;
    cached.store(mhz, std::memory_order_relaxed);
    return mhz;
}
unsigned usable_cpus() {
    const unsigned all = std::max(1u, std::thread::hardware_concurrency());
    DWORD_PTR proc = 0, sys = 0;
    if (!GetProcessAffinityMask(GetCurrentProcess(), &proc, &sys) || !proc) return all;
    unsigned n = 0;
    for (uint64_t m = (uint64_t)proc; m; m &= m - 1) n++;
    return n < 64 ? std::clamp(n, 1u, all) : all;
}
unsigned usable_cores() { return std::max(1u, usable_cpus() / 2); }   // (Threaded rendering's Auto only: no render thread here)
bool pools_mirrored() { return false; }

// ---- the counters: this back end's, for the FPS counter (vk_fps.cpp: the Breakdown's; vk_menu.cpp: the Dev lines) ----
void draw_stats(int64_t* draws, int64_t* skipped, int64_t* dispatches, int64_t* pipelines) {
    int64_t drawn = 0;
    d3d::draw_stats(&drawn, nullptr, nullptr, nullptr);
    const int64_t dispatched = d3d::dispatches_recorded();
    if (draws) *draws = drawn - dispatched;   // (d3d_draw.cpp counts a dispatch drawn too)
    if (skipped) *skipped = d3d::draws_skipped();
    if (dispatches) *dispatches = dispatched;
    if (pipelines) {   // (made by the driver from their shaders: not the store's, which it compiles none of)
        const d3d::WorkTotals w = d3d::work_totals();
        *pipelines = w.n[d3d::kWorkPipeline] + w.n[d3d::kWorkCompute];
    }
}
void draw_stats2(int64_t* passes, int64_t* mesh, double* pipeline_ms) {
    d3d::draw_counts(passes, mesh);   // (in the present, replay_mu held: fps_texts in menu_tick)
    if (pipeline_ms) {
        const d3d::WorkTotals w = d3d::work_totals();
        *pipeline_ms = (double)(w.ns[d3d::kWorkPipeline] + w.ns[d3d::kWorkCompute]) / 1e6;
    }
}
/// The draws left out while their program or pipeline was made, and the replay's waits for them
void draw_stats3(int64_t* pending_skips, int64_t* waits, double* wait_ms) {
    const d3d::WorkTotals w = d3d::work_totals();
    if (pending_skips) *pending_skips = w.n[d3d::kWorkLeftPending] + w.n[d3d::kWorkLeftDispatch] + w.n[d3d::kWorkLeftMesh];
    if (waits) *waits = w.n[d3d::kWorkWaitProgram] + w.n[d3d::kWorkWaitPipeline];
    if (wait_ms) *wait_ms = (double)(w.ns[d3d::kWorkWaitProgram] + w.ns[d3d::kWorkWaitPipeline]) / 1e6;
}
void texture_stats(int64_t* uploads, int64_t* astc_gpu, int64_t* bytes_uploaded) {
    int64_t n = 0;
    d3d::texture_stats(nullptr, &n, nullptr, nullptr, nullptr, nullptr);
    const d3d::WorkTotals w = d3d::work_totals();
    if (uploads) *uploads = n;
    if (astc_gpu) *astc_gpu = w.n[d3d::kWorkAstcGpu];
    if (bytes_uploaded) *bytes_uploaded = w.amount[d3d::kWorkUpload];   // (bytes: the GPU's ASTC decodes' among them)
}
size_t texture_count() {
    int64_t made = 0;
    d3d::texture_stats(&made, nullptr, nullptr, nullptr, nullptr, nullptr);
    return (size_t)made;
}
uint64_t texture_bytes() { return 0; }   // (not counted here yet: the Textures line says 0.0 GB)
void memory_stats(int64_t* mirrors, uint64_t* mirror_mb, int64_t* sync_bytes, int64_t* sync_copies, int64_t* wb_bytes) {
    for (int64_t* p : {mirrors, sync_bytes, sync_copies, wb_bytes})   // (no mirrors and no write-backs here: the GPU's writes
        if (p) *p = 0;                                                    // are in guest memory, or the retirer's)
    if (mirror_mb) *mirror_mb = 0;
}
bool vram_usage(uint64_t* used, uint64_t* budget, uint64_t* block_free) {
    if (block_free) *block_free = 0;
    d3d::Ref<IDXGIAdapter3> a3;
    DXGI_QUERY_VIDEO_MEMORY_INFO local{};
    if (!d3d::dev.adapter || FAILED(d3d::dev.adapter->QueryInterface(IID_PPV_ARGS(a3.put()))) ||
        FAILED(a3->QueryVideoMemoryInfo(0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL, &local)))
        return false;
    if (used) *used = local.CurrentUsage;
    if (budget) *budget = local.Budget;
    return true;
}
/// The replay's waits for ring space (d3d_draw.cpp, kWorkRingWait) and for a command list's slot (d3d_device.cpp cmd,
/// kWorkSlotWait): the recording slots' of this back end, inside its entries and timed by the replay, which vk_fps.cpp moves from
/// the renderer's time to the GPU's (gpu_wait leaves them to it)
int64_t slot_wait_ns() {
    const d3d::WorkTotals t = d3d::work_totals();
    return t.ns[d3d::kWorkRingWait] + t.ns[d3d::kWorkSlotWait];
}
int64_t gpu_time_ns() { return d3d::gpu_time_total(); }   // (vk_fps.cpp's: the GPU time, d3d_device.cpp's timestamps)

// ---- the FPS counter's measurements are vk_fps.cpp's, built in: its frames at this back end's present (d3d_api.cpp), its clock
// the one the menu stamps its lines with (prof_now). The launcher's performance summary (perf_report.cpp, the Send performance
// statistics tick) is built in too: it takes the frames, the replay's phases (d3d::perf_phases) and what is answered here ----
PerfRenderer perf_renderer() { return {"Direct3D 12", false}; }   // (no release has this back end: a development build's)
bool framegen_on() { return d3d::xefg_making(); }   // (XeSS-FG making frames: the summary's frame generation)
bool shaders_preparing() { return false; }   // (no start-up screen: RX_D3D12_PREPARE's preparation runs beside the game)
void shader_stats(int64_t* translated, int64_t* failed) { d3d::shader_stats(translated, failed); }
/// The replay's translations in place: Eden's front ends on the replaying thread (kWorkFront inside its runs, a job run in a wait
/// for it left out: that wait counts it), what a draw's program cost it besides its waits for the workers (draw_stats3), as the
/// Vulkan back end's program_pick translating in place
double shader_translate_wait_ms() { return (double)d3d::work_totals().in_replay[d3d::kWorkFront] / 1e6; }
int64_t texture_readback_wait_ns() { return 0; }   // (no read-backs: the GPU's writes are in guest memory already)
int64_t memory_late_wait_ns() { return 0; }        // (no mirror whose write-backs a submit waits for)
int64_t texture_frame_ns() { return d3d::textures_frame_ns(); }   // (each present's texture budget, trims and compaction)
uint64_t texture_destroy_generation() { return (uint64_t)d3d::textures_evicted(); }   // (the textures the budget let go)
bool vram_usage_now(uint64_t* used, uint64_t* budget) { return vram_usage(used, budget, nullptr); }
void take_shown_samples(double& sum_ms, int64_t& count) { sum_ms = 0, count = 0; }   // (no presentation clock here)

// ---- the Vulkan back end's engines: none here, each as a build without it says ----
bool dlss_built() { return false; }
void dlss_probe() {}
DlssWhy dlss_why() { return DLSS_NOT_BUILT; }
// (DLSS 5, NVIDIA's neural rendering after the upscaler: the Vulkan back end's (vk_dlss.cpp), none here, as its build without
// NGX says: not offered, so its rows (menu/dlss5.cpp) stay hidden, and never active, so the FPS counter shows none of its lines)
bool dlss_nr_offered() { return false; }
bool dlss_nr_model_offered() { return false; }
DlssNrStatus dlss_nr_status() { return NR_WAITING; }
dlss_nr::Issue dlss_nr_issue() { return dlss_nr::Issue::not_built; }
void dlss_nr_retry() {}
void dlss_nr_publish(const DlssNrControls&) {}
dlss_nr::MetricsView dlss_nr_metrics() { return {}; }
bool dlss_fg_forced() { return false; }
// (the Frame generation row's top, framegen_capped's: XeSS-FG's most made frames + 1 here, its place on the Vulkan back end
// DLSS FG's; 3 until XeSS-FG says, RX_D3D12_XEFG's own top. The row's FSR 3.1 line needs a 0 here, and FSR 3.1 FG is not)
int dlss_fg_most() { return d3d::xefg_most(); }
void dlss_fg_probe() {}
int dlss_fg_skip(unsigned* most) {
    if (most) *most = 0;
    return FG_SKIP_NOT_BUILT;
}
int dlss_fg_unavailable() { return FG_SKIP_NOT_BUILT; }
bool fsr4_built() { return false; }
void fsr4_probe() {}
FsrWhy fsr4_why() { return FSR_NOT_BUILT; }
int fsr4_model_env() { return -1; }
bool fsr4_lite_available() { return false; }   // (and so no FSR 4 model row)
void fsr4_set_model(Fsr4Model) {}
namespace fsr3 {
bool supported() { return false; }
}  // namespace fsr3
bool fsr3_wanted() { return false; }
namespace fsr3fi {
uint32_t frames_wanted() { return 0; }
}  // namespace fsr3fi
bool reflex_available() { return false; }
bool antilag_available() { return false; }
// (Intel XeLL's row: here where its library is; on while XeSS-FG runs, which paces through it)
bool xell_available() { return d3d::intel_library_found("libxell.dll"); }
const char* xell_locked() {
    return d3d::xefg_state() == 1 ? "On while XeSS Frame Generation runs, which paces the frames through it." : nullptr;
}
bool window_filters_shown() { return false; }   // (the scaling pass has no sharpening and no filter to choose: d3d_present.cpp)
// (the Frame generation row: where XeSS-FG can run; its top what this GPU makes, dlss_fg_most's place in framegen_capped)
bool framegen_shown() { return d3d::xefg_built() && d3d::intel_library_found("libxess_fg.dll"); }
/// (pure: tests/test_d3d12_frame_rows.py) The Frame generation row's note (menu/framegen.cpp kFramegenNotes, -1 none) for its
/// value v, XeSS-FG's state (xefg_state: 0 not started, 1 started, 2 failed) and whether XeSS draws the gameplay upscale now:
/// not started, it applies at the next start (1); failed, why none (2); without XeSS, none made (0); Auto, a fixed one (3)
int framegen_note_for(int v, int fg, bool xess) {
    if (v <= 0) return -1;
    if (fg == 0) return 1;
    if (fg == 2) return 2;
    if (!xess) return 0;
    return v == 1 ? 3 : -1;
}
int framegen_note(int v) {
    const int m = temporal_mode();
    return framegen_note_for(v, d3d::xefg_state(), m == upscaler_rows::XESS || m == upscaler_rows::XESS_AA);
}
int framegen_capped(int framegen, int dlss_most) {   // (vk_framegen.cpp's rule)
    return framegen >= 2 && dlss_most > 0 ? std::min(framegen, dlss_most + 1) : framegen;
}
// (Intel XeSS-FG, the Frame generation row's on this back end: d3d_xefg.cpp. Who makes the frames now, for the FPS counter
// and the row's Auto; the Frame generation by row, whose engines are the Vulkan back end's, is not shown)
FgMaker framegen_maker() { return d3d::xefg_making() ? FgMaker::XeSS : FgMaker::None; }
bool framegen_by_shown() { return false; }
bool output_preview_request(uint32_t, uint32_t) { return false; }   // (no trial of an output: it applies at the next start)
int output_preview_seconds() { return 0; }
bool output_preview_answer(bool) { return false; }
uint64_t output_preview_take_rebuilt_size() { return 0; }
void pipeline_cache_save(bool) {}   // (the program cache saves itself: d3d_progcache.cpp)
std::string state_list_snapshot(bool* present) {
    if (present) *present = false;
    return "";
}
void samplers_changed() {}
void menu_debug_rows(int, int) {}   // (the Vulkan replay's Debug rows: none of them applies here)
// (ReShade's effects, gpu/vk/reshade: the Vulkan back end's. Its rows (menu/reshade.cpp) keep the choice in the options
// file for that back end; here a preset draws nothing, and the row's hint says so)
namespace reshade {
void select(int) {}
void preview_bypass(bool) {}
void preview_select(int, std::string) {}
void preview_end(int) {}
void select_user(std::string) {}
std::vector<std::string> user_presets() { return {}; }
std::string user_selection() { return {}; }
std::string status() { return "ReShade presets are drawn on Vulkan only."; }
}  // namespace reshade
int shot_ask_next(const char* path, void (*done)(void* ctx, int64_t present, int ok), void* ctx) {
    return d3d::shot(path, -1, done, ctx);
}

// ---- Intel XeSS (d3d_xess.cpp, d3d_temporal.cpp): the Upscaler row's Intel XeSS and its Native AA, switched in the game ----
bool xess_built() { return true; }   // (Intel's library is loaded at run time: d3d_xess.cpp)
/// Asked once, on a thread of its own (Intel's library loaded and a context made, not on the present's thread:
/// d3d_temporal.cpp temporal_probe); asked at the start already when the row chose XeSS then; never with RX_VK_XESS=0
void xess_probe() {
    if (xess_rules::env_mode(getenv("RX_VK_XESS")) != 0) d3d::temporal_probe();
}
XessWhy xess_why() {
    if (xess_rules::env_mode(getenv("RX_VK_XESS")) == 0) return XESS_ENV_OFF;   // (not even asked: RX_VK_XESS=0)
    const int here = d3d::temporal_xess_here();
    if (here < 0) d3d::temporal_probe();
    return here == 1 ? XESS_OK : XESS_NO_LIBRARY;   // (being asked: not offered yet)
}
/// What the Upscaler row runs now, as the Vulkan back end's temporal_mode: XeSS or its Native AA when chosen (the row, or
/// RX_VK_XESS over it), here and not failed for good this run; else the game's own. The chain follows it from the next
/// gameplay upscale (d3d_temporal.cpp temporal_follow), so a change of the row is seen in the game at once
int temporal_mode() {
    if (!d3d::options_xess() || !d3d::temporal_xess_runs()) return upscaler_rows::GAME;
    return d3d::options_xess_native() ? upscaler_rows::XESS_AA : upscaler_rows::XESS;
}
/// The row's Off with nothing running over it: the gameplay upscale a plain linear stretch (d3d_draw.cpp upscale_stub), as the
/// Vulkan back end's
bool temporal_off() { return opts.dlss == upscaler_rows::OFF && temporal_mode() == upscaler_rows::GAME; }
/// (the Upscaler row, the Render resolution or the DLSS model changed: vk_menu.cpp set_row) A failed XeSS tried again, as on
/// the Vulkan back end
void temporal_reset_failure() { d3d::temporal_retry(); }

}  // namespace mkwvk

namespace d3d {

void menu_start() {
    mkwvk::host = host;
    // (the menu's device: the adapter's ids and name, integrated or not; DXGI's video memory budget)
    VkPhysicalDeviceProperties& p = mkwvk::dev.props;
    p.vendorID = dev.vendor, p.deviceID = dev.device_id;
    snprintf(p.deviceName, sizeof p.deviceName, "%s", dev.name.c_str());
    D3D12_FEATURE_DATA_ARCHITECTURE arch{};
    const bool uma = dev.dev && SUCCEEDED(dev.dev->CheckFeatureSupport(D3D12_FEATURE_ARCHITECTURE, &arch, sizeof arch)) && arch.UMA;
    p.deviceType = uma ? VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU : VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU;
    mkwvk::dev.memory_budget = true;
    // (the performance summary's present mode: the swapchain's Present(0, 0) in the flip model shows the newest frame at the
    // display's refresh, never torn, waiting for none: Vulkan's mailbox)
    mkwvk::dev.swap_mode = VK_PRESENT_MODE_MAILBOX_KHR;
    mkwvk::gpu_device_names = {dev.name};
    mkwvk::gpu_device_cards = {{dev.vendor, dev.device_id}};
    mkwvk::menu_init();
    mkwvk::menu_set_gpu_count(1);
}

void menu_window_known() {
    // (Auto (this PC)'s hardware, as vk_main.cpp auto_profile has it: the same fingerprint, so that switching back ends does
    // not choose Auto's settings again)
    static bool done;
    if (done) return;
    done = true;
    ::auto_settings::Hardware hw;
    const VkPhysicalDeviceProperties& p = mkwvk::dev.props;
    hw.vendor = p.vendorID == 0x10de ? ::auto_settings::NVIDIA : p.vendorID == 0x1002 ? ::auto_settings::AMD
              : p.vendorID == 0x8086 ? ::auto_settings::INTEL : ::auto_settings::OTHER;
    hw.integrated = p.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU;
    hw.vram_mb = (uint32_t)(mkwvk::device_vram_bytes() >> 20);
    hw.mesh_native = dev.caps.mesh_shaders;
    hw.rtx = hw.vendor == ::auto_settings::NVIDIA && strstr(p.deviceName, "RTX");
    const char* deck = getenv("SteamDeck");
    hw.handheld = deck && atoi(deck) == 1 && hw.integrated;
    // (Intel's library loaded: XeSS drawing. Not the probe (xess_why), which would load the library and make a context at
    // every start for a line of Auto's text)
    hw.xess_ready = temporal_on;
    hw.threads = (int)std::thread::hardware_concurrency();
    MEMORYSTATUSEX m{};
    m.dwLength = sizeof m;
    if (GlobalMemoryStatusEx(&m)) hw.ram_mb = (uint32_t)(m.ullTotalPhys >> 20);
    MONITORINFOEXW mi{};
    mi.cbSize = sizeof mi;
    DEVMODEW dm{};
    dm.dmSize = sizeof dm;
    if (GetMonitorInfoW(MonitorFromWindow(present_window(), MONITOR_DEFAULTTOPRIMARY), &mi) &&
        EnumDisplaySettingsW(mi.szDevice, ENUM_CURRENT_SETTINGS, &dm))
        hw.screen_w = (int)dm.dmPelsWidth, hw.screen_h = (int)dm.dmPelsHeight;
    hw.refresh_hz = (mkwvk::display_refresh_mhz() + 500) / 1000;
    mkwvk::menu_auto_for_gpu(p, hw);
}

void menu_swapchain_made() { mkwvk::dev.swapchain_generation++; }

/// (menu_frame, each present) The replay's phases as the Vulkan back end's prof_ns names them, from this back end's timing
/// (work_totals), for the performance summary's phases and the waits it blames a slow frame on (perf_report.cpp perf_frame):
/// the submits' replay, the present, the texture uploads, the programs picked in place (front ends and the program cache's
/// reads), the memory work at the submits (the CPU's writes collected, the pools opened) and the waits for ring space and a
/// list's slot. The draws, descriptors, texture lookups, commands and dispatches are not timed here: 0, as the pipelines,
/// made on the workers (the replay's waits for them are draw_stats3's, as the Vulkan back end's for its pipelines built
/// behind). And every 60 presents what the driver allows: crossing it is the summary's vram_over_budget, and a line
void perf_phases() {
    const WorkTotals w = work_totals();
    int64_t* p = mkwvk::prof_ns;
    p[mkwvk::PROF_SUBMIT] = w.replay;
    p[mkwvk::PROF_PRESENT] = w.ns[kWorkPresent];
    p[mkwvk::PROF_UPLOAD] = w.ns[kWorkUpload];
    p[mkwvk::PROF_PROGRAM] = w.in_replay[kWorkFront] + w.in_replay[kWorkCacheRead];
    p[mkwvk::PROF_MEMSYNC] = w.ns[kWorkCollect] + w.ns[kWorkPoolOpen];
    p[mkwvk::PROF_SLOTWAIT] = w.ns[kWorkRingWait] + w.ns[kWorkSlotWait];
    namespace sl = mkwvk::status_line;
    static int64_t presents = 0;
    static bool over = false;
    if (++presents % sl::kCheckEvery) return;
    uint64_t used = 0, allowed = 0;
    if (mkwvk::vram_usage(&used, &allowed, nullptr) && sl::crossed(over, used, allowed)) {
        mkwvk::perf_event(mkwvk::perf_report::kVramOverBudget);
        logf("d3d12: over the driver's video-memory allowance (%.1f of %.1f GB)", sl::gb(used), sl::gb(allowed));
    }
}

void menu_prepare_progress(int64_t done, int64_t total, bool finished) {
    mkwvk::menu_shader_progress(done, total, finished);
}

void menu_frame(ID3D12Resource* buffer, D3D12_CPU_DESCRIPTOR_HANDLE view, DXGI_FORMAT format, uint32_t w, uint32_t h,
                uint32_t picture_w, uint32_t picture_h) {
    mkwvk::dev.swap_extent = {w, h};   // (the mouse's place on the buffer: menu_tick maps the window's pixels to it)
    mkwvk::prof_ns[mkwvk::PROF_QSUBMIT] = submit_ns();   // (the FPS counter's Dev line Submits: ExecuteCommandLists' time)
    perf_phases();
    if (picture_w && picture_h) {
        mkwvk::menu_note_present_sizes(picture_w, picture_h, w, h);
        mkwvk::menu_note_frame(true);
    }
    {
        std::lock_guard lk(mkwvk::menu_mu);
        mkwvk::menu_tick();
    }
    ui_target(buffer, view, format);
    mkwvk::menu_record(VK_NULL_HANDLE, 0, w, h, 0);
    ui_target(nullptr, {}, DXGI_FORMAT_UNKNOWN);
    mkwvk::menu_rumble_tick();
}

}  // namespace d3d
