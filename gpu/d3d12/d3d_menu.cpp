// (longshot) The Insert menu on Direct3D 12 (docs/d3d12.md §2): gpu/vk/vk_menu.cpp, its model and modules with their hooks,
// built into this DLL as they are into the Vulkan back end's, and what they ask the renderer, answered here for this one. The
// menu reads and saves longshot_options.ini (menu_init, at mkwvk_init), opens with its key, draws over the swapchain's buffer
// at each present (menu_tick and menu_record, d3d_present.cpp; d3d_ui.cpp draws) and answers the host's option() and the
// control bridge's setting and setting_set (d3d_options.cpp, d3d_api.cpp). What it asks of the renderer: the device (the
// menu's dev, filled from this back end's: its name, vendor, memory, the window's size), this back end's counters for the FPS
// counter, Intel XeSS's state for the Upscaler row; and the Vulkan back end's own engines (DLSS, FSR, Reflex, Anti-Lag, its
// frame generation, the output's trial), which are none here: each says so as a build without them does.
#include "d3d_draw.h"
#include "d3d_options.h"
#include "d3d_temporal.h"
#include "d3d_ui.h"
#include "d3d_xess.h"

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
#include "vk_state.h"
#include "vk_temporal.h"
#include "vk_texture.h"
#include "vk_xess.h"
#include "auto_settings.h"
#include "upscaler_rows.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <thread>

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
std::string driver_text() {
    const uint32_t v = d3d::dev.vendor;
    const char* who = v == 0x8086 ? "Intel " : v == 0x10de ? "NVIDIA " : v == 0x1002 ? "AMD " : "";
    return std::string(who) + d3d::dev.driver + " (Direct3D 12)";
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

// ---- the counters: this back end's, for the FPS counter's Dev lines ----
void draw_stats(int64_t* draws, int64_t* skipped, int64_t* dispatches, int64_t* pipelines) {
    if (draws) d3d::draw_stats(draws, nullptr, nullptr, nullptr);
    if (skipped) *skipped = d3d::draws_skipped();
    if (dispatches) *dispatches = 0;
    if (pipelines) *pipelines = 0;
}
void draw_stats2(int64_t* passes, int64_t* mesh, double* pipeline_ms) {
    if (passes) *passes = 0;
    if (mesh) *mesh = 0;
    if (pipeline_ms) *pipeline_ms = 0;
}
void texture_stats(int64_t* uploads, int64_t* astc_gpu, int64_t* bytes_uploaded) {
    int64_t made = 0, n = 0, mb = 0;
    d3d::texture_stats(&made, &n, &mb, nullptr, nullptr, nullptr);
    if (uploads) *uploads = n;
    if (astc_gpu) *astc_gpu = 0;
    if (bytes_uploaded) *bytes_uploaded = mb << 20;
}
size_t texture_count() {
    int64_t made = 0;
    d3d::texture_stats(&made, nullptr, nullptr, nullptr, nullptr, nullptr);
    return (size_t)made;
}
uint64_t texture_bytes() { return 0; }
void memory_stats(int64_t* mirrors, uint64_t* mirror_mb, int64_t* sync_bytes, int64_t* sync_copies, int64_t* wb_bytes) {
    for (int64_t* p : {mirrors, sync_bytes, sync_copies, wb_bytes})
        if (p) *p = 0;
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
int64_t slot_wait_ns() { return 0; }

// ---- the FPS counter: each present's frame time (d3d::menu_presented), in vk_fps.cpp's ring ----
std::atomic<int> fps_level_now{0};
namespace {
std::mutex ring_mu;
fps_stats::Ring<fps_stats::kRing> ring;
}  // namespace
int64_t fps_clock() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
bool fps_render_thread_on() { return false; }
fps_stats::Summary fps_summary(int64_t now, int64_t window, int64_t low_window) {
    std::lock_guard lk(ring_mu);
    return fps_stats::summarize(ring, now, window, low_window);
}
float fps_graph(int64_t now, int count, fps_stats::Frame* frames, bool* marks, double* scroll) {
    static thread_local int idx[512];
    count = std::min(count, 512);
    float slowest = 0;
    std::lock_guard lk(ring_mu);
    fps_stats::columns(ring, now, fps_stats::kGraphWindow, count, idx, marks, scroll);
    for (int c = 0; c < count; c++) {
        frames[c] = idx[c] >= 0 ? ring.back(idx[c]) : fps_stats::Frame{};
        slowest = std::max(slowest, frames[c].ms);
    }
    return slowest;
}

// ---- the Vulkan back end's engines: none here, each as a build without it says ----
bool dlss_built() { return false; }
void dlss_probe() {}
DlssWhy dlss_why() { return DLSS_NOT_BUILT; }
bool dlss_fg_forced() { return false; }
int dlss_fg_most() { return 0; }
void dlss_fg_probe() {}
int dlss_fg_skip(unsigned* most) {
    if (most) *most = 0;
    return FG_SKIP_NOT_BUILT;
}
int dlss_fg_unavailable() { return FG_SKIP_NOT_BUILT; }
bool fsr4_built() { return false; }
void fsr4_probe() {}
FsrWhy fsr4_why() { return FSR_NOT_BUILT; }
namespace fsr3 {
bool supported() { return false; }
}  // namespace fsr3
bool fsr3_wanted() { return false; }
namespace fsr3fi {
uint32_t frames_wanted() { return 0; }
}  // namespace fsr3fi
bool reflex_available() { return false; }
bool antilag_available() { return false; }
int framegen_capped(int framegen, int dlss_most) {   // (vk_framegen.cpp's rule)
    return framegen >= 2 && dlss_most > 0 ? std::min(framegen, dlss_most + 1) : framegen;
}
FgMaker framegen_maker() { return FgMaker::None; }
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
int shot_ask_next(const char* path, void (*done)(void* ctx, int64_t present, int ok), void* ctx) {
    return d3d::shot(path, -1, done, ctx);
}

// ---- Intel XeSS (d3d_xess.cpp, d3d_temporal.cpp): the Upscaler row's Intel XeSS and its Native AA ----
namespace {
std::atomic<int> xess_known{-1};   // (-1 not asked yet, else XessWhy)
}  // namespace
bool xess_built() { return true; }   // (Intel's library is loaded at run time: d3d_xess.cpp)
/// Asked once, on a thread of its own (Intel's library loaded and a context made: not on the present's thread); XeSS already
/// drawing is a yes at once
void xess_probe() {
    if (d3d::temporal_on) return xess_known.store(XESS_OK);
    static std::once_flag once;
    std::call_once(once, [] {
        std::thread([] { xess_known.store(d3d::xess_probe() ? XESS_OK : XESS_NO_LIBRARY); }).detach();
    });
}
XessWhy xess_why() {
    if (d3d::temporal_on) return XESS_OK;
    const int k = xess_known.load();
    if (k < 0) xess_probe();
    return k < 0 ? XESS_NO_LIBRARY : (XessWhy)k;
}
/// What draws the gameplay upscale now: XeSS (or its Native AA) when the chain is on (d3d_temporal.cpp, at the start: a change
/// of the row applies at the next start), else the game's own network
int temporal_mode() {
    if (!d3d::temporal_on) return upscaler_rows::GAME;
    return d3d::options_xess_native() ? upscaler_rows::XESS_AA : upscaler_rows::XESS;
}
bool temporal_off() { return false; }
void temporal_reset_failure() {}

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

namespace {
/// The FPS counter's frame: present to present, while it shows the frame time or more (vk_fps.cpp fps_presented's, without
/// the Breakdown's parts)
void fps_presented() {
    namespace fs = mkwvk::fps_stats;
    static int64_t last_at = 0;
    if (mkwvk::fps_level_now.load(std::memory_order_relaxed) < fs::kFrameTime) {
        last_at = 0;
        return;
    }
    const int64_t now = mkwvk::fps_clock();
    if (last_at && now > last_at) {
        fs::Frame f;
        f.at_ns = now;
        f.ms = (float)((now - last_at) / 1e6);
        std::lock_guard lk(mkwvk::ring_mu);
        mkwvk::ring.push(f);
    }
    last_at = now;
}
}  // namespace

void menu_frame(ID3D12Resource* buffer, D3D12_CPU_DESCRIPTOR_HANDLE view, DXGI_FORMAT format, uint32_t w, uint32_t h,
                uint32_t picture_w, uint32_t picture_h) {
    mkwvk::dev.swap_extent = {w, h};   // (the mouse's place on the buffer: menu_tick maps the window's pixels to it)
    fps_presented();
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
