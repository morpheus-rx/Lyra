"""Intel XeSS and XeSS Frame Generation chosen in the game on the Direct3D 12 back end (docs/d3d12.md section 9): the Insert
menu's Upscaler and Frame generation rows, followed while the game runs.

The Upscaler row shows and steps from what runs (vk_menu.cpp upscaler()), and XeSS ran only when the row had chosen it at the
start: a row moved to XeSS in the game started nothing, so it showed the game's own again and stepped from it again, never
reaching XeSS. The Frame generation row was read nowhere: XeSS-FG ran only by RX_D3D12_XEFG, read at the start.

Cut out of the sources (d3d_temporal.cpp, d3d_options.cpp, d3d_menu.cpp, d3d_xefg.cpp and vk_menu.cpp's upscaler() and
upscalers_available()) and run on stand-ins for Intel's libraries and the device (no Windows, no GPU, no Intel DLL), a frame
being what the gameplay upscale's pass does first (d3d_draw.cpp upscale_stub: temporal_follow), an arrow on the Upscaler row
what set_row does (vk_menu.cpp, read from it here: the step from what runs over what can run, then a failed XeSS tried again):
  - the row at the game's own at the start: Intel's library not asked for; the menu's open asks it once, on a thread of its
    own; XeSS offered once found; the arrow to it: shown at once, drawn from the next frame; its Native AA in and out; the
    arrow on to Off: XeSS off, its context let go and its four images too, released once each when the GPU is past them,
    the gameplay upscale a plain stretch; round to the game's own (no stretch), back to Off, back to XeSS, never asked again;
    a XeSS failed for good: the row shows the game's own, the next arrow tries XeSS again;
  - the row at XeSS's Native AA at the start: asked then, on before the first frame;
  - Intel's library not here: a saved XeSS row shows the game's own and the start says so, the arrow goes past XeSS;
  - RX_VK_XESS=0: the library not asked for, not even by the menu's open, and XeSS not offered;
  - the Frame generation row at each present (xefg_present): Off none; 2x one made frame, 3x two, 8x the most the swapchain
    was made for (three), 4x then not set again, Auto one; Intel's count set only as the row changes; none while the Insert
    menu is open, or for a frame no gameplay upscale gave depth and motion for, or a picture format it does not take, again
    after; the FPS counter's maker XeSS FG only while it makes frames, and the made frames counted; Off said in the log;
    an older library without the count's call: on at the number it was made for; the log's report every 600 presents only
    while frames are asked for or made (none at the row's Off);
  - RX_D3D12_XEFG over the row: 2 makes two frames at the row's Off; 0 none at the row's 3x.

    python -I -B tests/test_d3d12_upscaler_live.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
VK = ROOT / "gpu" / "vk"
TEMPORAL = D3D12 / "d3d_temporal.cpp"
OPTIONS = D3D12 / "d3d_options.cpp"
MENU_D3D = D3D12 / "d3d_menu.cpp"
XEFG = D3D12 / "d3d_xefg.cpp"
MENU = VK / "vk_menu.cpp"

# (each run: its name, what it sets; the checks' own environment has neither switch)
RUNS = [("row", {}), ("start", {}), ("absent", {}), ("env-off", {"RX_VK_XESS": "0"}), ("fg", {}),
        ("fg-env2", {"RX_D3D12_XEFG": "2"}), ("fg-env0", {"RX_D3D12_XEFG": "0"})]

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "upscaler_rows.h"
#include "xess_rules.h"
#include "d3d_options.h"

// ---- the menu's own (stand-ins): its options, whether it is open, the FPS counter's made frames; its enums (cut)
namespace mkwvk {
struct Options {
    int dlss = 0, framegen = 0;
};
Options opts;
std::atomic<bool> menu_open{false};
bool menu_is_open() { return menu_open.load(); }
int made_noted = 0;
void menu_note_frame(bool game_frame, int shown) {
    if (!game_frame) made_noted += shown;
}
struct TemporalJitter {};
namespace scene_camera {
struct Camera {
    float m[4]{};
};
}  // namespace scene_camera
@xess_why@
@dlss_why@
@fsr_why@
@fg_maker@
namespace ur = upscaler_rows;
}  // namespace mkwvk

// ---- the back end's, as its headers declare them
namespace d3d {
extern std::atomic<bool> temporal_on;
void temporal_probe();
int temporal_xess_here();
bool temporal_xess_runs();
void temporal_retry();
void temporal_start();
void temporal_follow();
bool temporal_stretch();
bool temporal_full_scale();
bool xefg_making();
void xefg_present(uint32_t id, bool picture_ok);
void xefg_presented();
}  // namespace d3d

// ---- the menu's answers on this back end (d3d_menu.cpp, cut), and what the Upscaler row runs and offers (vk_menu.cpp, cut)
namespace mkwvk {
@xess_probe@
@xess_why_fn@
@temporal_mode@
@temporal_off@
@temporal_reset_failure@
@dlss_why_fn@
@fsr4_why_fn@
@fsr3_supported@
@fsr3_wanted@
@framegen_maker@
@upscalers_available@
@upscaler@
}  // namespace mkwvk

namespace d3d {
// ---- the log, each line kept (any thread: the probe logs from its own)
std::mutex log_mu;
std::vector<std::string> lines;
void logf(const char* f, ...) {
    char b[1024];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    std::lock_guard<std::mutex> lk(log_mu);
    lines.push_back(b);
}
bool said(const char* what) {
    std::lock_guard<std::mutex> lk(log_mu);
    return std::any_of(lines.begin(), lines.end(), [&](const std::string& l) { return l.find(what) != std::string::npos; });
}

// ---- Intel XeSS (d3d_xess.cpp), stood in for: its library here or not, its calls counted
std::atomic<bool> xess_library{true};
std::atomic<int> probes{0}, prebuilds{0}, stops{0};
bool xess_probe() {   // (Intel's library loaded and a context made: it takes a while)
    probes++;
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    return xess_library.load();
}
void xess_prebuild() { prebuilds++; }
void xess_tidy(bool stop) {
    if (stop) stops++;
}

// ---- the device (stand-ins): the chain's images, the open list's fence
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_UNORDERED_ACCESS = 8 };
struct ID3D12Resource {
    int releases = 0;
    unsigned long Release() { return (unsigned long)++releases; }
};
template <class T>
struct Ref {
    T* p = nullptr;
    explicit operator bool() const { return p != nullptr; }
    T* get() const { return p; }
};
struct ID3D12Fence {
    uint64_t done = 0;
    uint64_t GetCompletedValue() const { return done; }
};
struct Device {
    ID3D12Fence* fence = nullptr;
    uint64_t signaled = 0;
} dev;
struct Target;
namespace sc = mkwvk::scene_camera;

// ---- the player's settings (d3d_options.cpp, cut)
using mkwvk::opts;
@options@

// ---- the frame chain's state and its following of the row (d3d_temporal.cpp, cut)
@temporal_on@
@native@
@here@
@retry@
@image@
@scene@
@chain@
@st@
@release_retired@
@let_go@
@stop@
@probe_now@
@temporal_probe@
@temporal_xess_here@
@temporal_xess_runs@
@temporal_retry@
@temporal_start@
@temporal_follow@
@temporal_stretch@
@temporal_full_scale@

// ---- Intel XeSS-FG (d3d_xefg.cpp): its library stood in for, the calls xefg_present and xefg_presented make recorded
typedef void* HMODULE;
typedef struct _xefg_swapchain_handle_t* xefg_swapchain_handle_t;
typedef int xefg_swapchain_result_t;
struct xefg_swapchain_present_status_t {
    uint32_t framesPresented;
    xefg_swapchain_result_t frameGenResult;
    uint32_t isFrameGenEnabled;
};
std::vector<uint32_t> enables, counts, ids;
uint32_t status_frames = 1;   // (shown at the last present: the game's and those made)
xefg_swapchain_result_t xefgSwapChainSetEnabled(xefg_swapchain_handle_t, uint32_t on) {
    enables.push_back(on);
    return 0;
}
xefg_swapchain_result_t xefgSwapChainSetPresentId(xefg_swapchain_handle_t, uint32_t id) {
    ids.push_back(id);
    return 0;
}
xefg_swapchain_result_t xefgSwapChainSetNumInterpolatedFrames(xefg_swapchain_handle_t, uint32_t n) {
    counts.push_back(n);
    return 0;
}
xefg_swapchain_result_t xefgSwapChainGetLastPresentStatus(xefg_swapchain_handle_t, xefg_swapchain_present_status_t* s) {
    *s = {status_frames, 0, status_frames > 1 ? 1u : 0u};
    return 0;
}
// (the struct's other entry points: never called here)
xefg_swapchain_result_t xefgSwapChainD3D12CreateContext(...);
xefg_swapchain_result_t xefgSwapChainD3D12BuildPipelines(...);
xefg_swapchain_result_t xefgSwapChainD3D12InitFromSwapChainDesc(...);
xefg_swapchain_result_t xefgSwapChainD3D12GetSwapChainPtr(...);
xefg_swapchain_result_t xefgSwapChainD3D12TagFrameResource(...);
xefg_swapchain_result_t xefgSwapChainTagFrameConstants(...);
xefg_swapchain_result_t xefgSwapChainSetLatencyReduction(...);
xefg_swapchain_result_t xefgSwapChainGetProperties(...);
xefg_swapchain_result_t xefgSwapChainGetVersion(...);
xefg_swapchain_result_t xefgSwapChainDestroy(...);
xefg_swapchain_result_t xefgSwapChainSetLoggingCallback(...);
const char* result_name(int) { return "(a result)"; }
@report_every@
@xefg_wanted@
@fg@
@fg_fn@
@xefg_present_fn@
@xefg_making_fn@
@xefg_presented_fn@
}  // namespace d3d

// ---- the checks
namespace ur = mkwvk::upscaler_rows;
int bad = 0;
void expect(bool ok, const char* what) {
    if (!ok) printf("FAIL: %s\n", what), bad++;
}

// The Upscaler row's arrow, as vk_menu.cpp set_row steps it (the check reads it there): from what the row shows, which is
// what runs, over what can run here; then a failed XeSS tried again
void arrow(int dir) {
    mkwvk::opts.dlss = ur::step_engine(mkwvk::upscaler(), dir, mkwvk::upscalers_available());
    mkwvk::temporal_reset_failure();
}
// A frame: what the gameplay upscale's pass does first (d3d_draw.cpp upscale_stub)
void frame() { d3d::temporal_follow(); }
// The probe's thread done (5 s at the most)
bool probed() {
    for (int i = 0; i < 1000 && d3d::temporal_xess_here() == 0; i++) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    return d3d::temporal_xess_here() > 0;
}
// The chain's four images, as XeSS's frames made them
d3d::ID3D12Resource made[4];
void images() {
    d3d::Chain& s = d3d::st();
    d3d::Image* im[] = {&s.color, &s.depth, &s.motion, &s.output};
    for (int i = 0; i < 4; i++) im[i]->res.p = &made[i], made[i].releases = 0;
}
bool released_once() {
    return std::all_of(std::begin(made), std::end(made), [](const d3d::ID3D12Resource& r) { return r.releases == 1; });
}

void row() {
    d3d::ID3D12Fence fence;
    d3d::dev.fence = &fence, d3d::dev.signaled = 10;
    mkwvk::opts.dlss = ur::GAME;
    d3d::temporal_start();
    frame();
    expect(d3d::probes == 0 && d3d::temporal_xess_here() < 0, "the row at the game's own at the start: Intel's library asked for");
    expect(!d3d::temporal_on && !d3d::temporal_stretch() && mkwvk::upscaler() == ur::GAME,
           "the row at the game's own: not the stand-in alone, or a stretch");
    // the menu opens (vk_menu.cpp, at each open): XeSS asked once, on a thread of its own, the frames going on meanwhile
    mkwvk::xess_probe();
    mkwvk::xess_probe();
    frame();
    expect(probed() && d3d::temporal_xess_here() == 1, "the menu's open: XeSS not found");
    mkwvk::xess_probe();
    expect(d3d::probes == 1 && d3d::prebuilds == 1, "the menu's opens: Intel's library not asked once, or its context not made ahead once");
    expect(mkwvk::xess_why() == mkwvk::XESS_OK && (mkwvk::upscalers_available() & ur::bit(ur::XESS)),
           "XeSS found: not offered on the Upscaler row");
    // the arrow from the game's own: Intel XeSS, shown at once, drawn from the next frame
    arrow(+1);
    expect(mkwvk::opts.dlss == ur::XESS, "the arrow from the game's own: not Intel XeSS");
    expect(mkwvk::upscaler() == ur::XESS, "Intel XeSS chosen: the row does not show it (and would step from the game's own again)");
    frame();
    expect(d3d::temporal_on && !d3d::temporal_full_scale() && !d3d::temporal_stretch(),
           "Intel XeSS chosen: it does not draw the next gameplay upscale");
    expect(d3d::said("from the next frame (the Upscaler row: Intel XeSS)"), "Intel XeSS chosen: the log does not say so");
    images();
    // its Native AA (the Render resolution row's Native: set_row sets the Upscaler to XeSS's full-size form) and back
    mkwvk::opts.dlss = ur::XESS_AA;
    mkwvk::temporal_reset_failure();
    frame();
    expect(d3d::temporal_on && d3d::temporal_full_scale() && mkwvk::upscaler() == ur::XESS_AA,
           "XeSS's Native AA chosen: not drawn at the output's size, or not shown");
    mkwvk::opts.dlss = ur::XESS;
    mkwvk::temporal_reset_failure();
    frame();
    expect(d3d::temporal_on && !d3d::temporal_full_scale() && mkwvk::upscaler() == ur::XESS, "back to Intel XeSS: not so");
    // the arrow on: Off. XeSS off from the next frame, its context and images let go, the gameplay upscale a plain stretch
    const int stops_before = d3d::stops;
    arrow(+1);
    expect(mkwvk::opts.dlss == ur::OFF, "the arrow from Intel XeSS: not Off");
    frame();
    expect(!d3d::temporal_on && d3d::temporal_stretch() && mkwvk::upscaler() == ur::OFF,
           "Off: XeSS still on, no plain stretch, or the row not at Off");
    expect(d3d::stops == stops_before + 1, "Off: XeSS's context not let go (once)");
    expect(d3d::st().retired.size() == 4 && !made[0].releases, "Off: the chain's four images not let go, held for the GPU");
    expect(d3d::said("off (the Upscaler row): a plain linear stretch"), "Off: the log does not say so");
    fence.done = d3d::dev.signaled + 1;
    frame();
    frame();
    expect(d3d::st().retired.empty() && released_once(), "Off: the images not released once each when the GPU is past them");
    // round to the game's own; back to Off; back to XeSS, Intel's library not asked again
    arrow(+1);
    frame();
    expect(mkwvk::opts.dlss == ur::GAME && !d3d::temporal_on && !d3d::temporal_stretch() && mkwvk::upscaler() == ur::GAME,
           "the arrow from Off: not round to the game's own (the stand-in, no stretch)");
    arrow(-1);
    frame();
    expect(mkwvk::opts.dlss == ur::OFF && d3d::temporal_stretch(), "back from the game's own: not Off");
    arrow(-1);
    frame();
    expect(mkwvk::opts.dlss == ur::XESS && d3d::temporal_on && mkwvk::upscaler() == ur::XESS, "back from Off: not Intel XeSS");
    expect(d3d::probes == 1, "Intel XeSS again: its library asked again");
    // XeSS failed for good (stop, as a refused execution calls it): the stand-in draws and the row shows it; the next arrow tries
    // XeSS again
    images();
    d3d::stop(d3d::st(), "a stand-in's refusal");
    frame();
    frame();
    expect(!d3d::temporal_on && !d3d::temporal_xess_runs() && mkwvk::upscaler() == ur::GAME,
           "XeSS failed for good: still on, or the row not at the game's own (what draws)");
    arrow(+1);
    expect(mkwvk::opts.dlss == ur::XESS, "the arrow from the game's own after the failure: not Intel XeSS");
    frame();
    expect(d3d::temporal_on && d3d::temporal_xess_runs() && mkwvk::upscaler() == ur::XESS && d3d::said("tried again"),
           "the row changed after the failure: XeSS not tried again");
}

void start() {
    mkwvk::opts.dlss = ur::XESS_AA;
    d3d::temporal_start();
    expect(d3d::temporal_on && d3d::temporal_full_scale() && d3d::probes == 1,
           "the row at XeSS's Native AA at the start: not asked then, or not on before the first frame");
    frame();
    mkwvk::xess_probe();
    expect(d3d::temporal_on && mkwvk::upscaler() == ur::XESS_AA && d3d::probes == 1,
           "XeSS's Native AA from the start: not shown, or asked again by the menu's open");
}

void absent() {
    d3d::xess_library = false;
    mkwvk::opts.dlss = ur::XESS;   // (saved on a PC with Intel's library)
    d3d::temporal_start();
    frame();
    expect(!d3d::temporal_on && d3d::temporal_xess_here() == 2 && d3d::said("asked for, not here"),
           "no Intel library, the row at XeSS at the start: XeSS on, or the start does not say it is not here");
    expect(mkwvk::upscaler() == ur::GAME && !d3d::temporal_stretch(), "no Intel library: the row does not show the game's own");
    expect(mkwvk::xess_why() == mkwvk::XESS_NO_LIBRARY && !(mkwvk::upscalers_available() & ur::bit(ur::XESS)),
           "no Intel library: XeSS offered");
    arrow(+1);
    frame();
    expect(mkwvk::opts.dlss == ur::OFF && d3d::temporal_stretch() && d3d::probes == 1,
           "no Intel library: the arrow from the game's own not to Off past XeSS, or the library asked again");
}

void env_off() {
    mkwvk::opts.dlss = ur::XESS;
    d3d::temporal_start();
    mkwvk::xess_probe();
    frame();
    expect(d3d::probes == 0 && d3d::temporal_xess_here() < 0, "RX_VK_XESS=0: Intel's library asked for");
    expect(mkwvk::xess_why() == mkwvk::XESS_ENV_OFF && !(mkwvk::upscalers_available() & ur::bit(ur::XESS)),
           "RX_VK_XESS=0: XeSS offered");
    expect(!d3d::temporal_on && mkwvk::upscaler() == ur::GAME, "RX_VK_XESS=0: XeSS on, or the row not at the game's own");
}

// XeSS-FG's swapchain as xefg_start makes it on this GPU: for three made frames at the most, Intel's count call there or not
d3d::Fg& proxy(bool count_call, uint32_t most) {
    d3d::Fg& g = d3d::fg();
    g.started = g.ok = g.proxy = true;
    g.h = reinterpret_cast<d3d::xefg_swapchain_handle_t>(&g);
    g.enable = d3d::xefgSwapChainSetEnabled, g.present_id = d3d::xefgSwapChainSetPresentId;
    g.status = d3d::xefgSwapChainGetLastPresentStatus;
    g.set_count = count_call ? d3d::xefgSwapChainSetNumInterpolatedFrames : nullptr;
    g.frames = g.count = most;
    return g;
}
uint32_t id = 100;
// A present: its frame's inputs given by the gameplay upscale (xefg_tag) or not, the picture's format one XeSS-FG takes or not
void present(bool tagged = true, bool picture_ok = true) {
    ++id;
    if (tagged) d3d::fg().tagged = id;
    d3d::xefg_present(id, picture_ok);
}

void fg() {
    d3d::Fg& g = proxy(true, 3);
    expect(!d3d::options_framegen_env(), "no RX_D3D12_XEFG: it chooses");
    mkwvk::opts.framegen = 0;
    present();
    expect(d3d::enables.empty() && d3d::counts.empty() && !d3d::xefg_making() && mkwvk::framegen_maker() == mkwvk::FgMaker::None,
           "the row's Off: XeSS-FG on, or the FPS counter names it");
    expect(d3d::ids.size() == 1 && d3d::ids.back() == id, "a present's id not given");
    for (int i = 0; i < d3d::kReportEvery; i++) present(), d3d::xefg_presented();
    expect(!d3d::said("over the game's last"), "the row's Off: the log reports XeSS-FG every 600 frames all the same");
    mkwvk::opts.framegen = 2;   // (2x)
    present();
    expect(d3d::counts == std::vector<uint32_t>{1} && d3d::enables == std::vector<uint32_t>{1}, "2x: not one made frame, on");
    expect(d3d::xefg_making() && mkwvk::framegen_maker() == mkwvk::FgMaker::XeSS, "2x: the FPS counter's maker not XeSS FG");
    present();
    present();
    expect(d3d::counts.size() == 1 && d3d::enables.size() == 1, "the row the same: Intel's count or switch set again");
    mkwvk::opts.framegen = 3;   // (3x)
    present();
    expect(d3d::counts.back() == 2 && d3d::enables.size() == 1, "3x: not two made frames, still on");
    mkwvk::opts.framegen = 8;   // (8x)
    present();
    expect(d3d::counts.back() == 3, "8x: not the most the swapchain was made for (three)");
    mkwvk::opts.framegen = 4;   // (4x)
    present();
    expect(d3d::counts.size() == 3, "4x after 8x: three made frames set again");
    mkwvk::opts.framegen = 1;   // (Auto)
    present();
    expect(d3d::counts.back() == 1, "Auto: not one made frame");
    // the Insert menu open: none made (the menu is not to be made frames of); closed: made again
    mkwvk::menu_open = true;
    present();
    expect(d3d::enables.back() == 0 && !d3d::xefg_making() && d3d::said("(the Insert menu is open)"),
           "the Insert menu open: frames made, or the log does not say why not");
    mkwvk::menu_open = false;
    present();
    expect(d3d::enables.back() == 1 && d3d::xefg_making(), "the Insert menu closed: no frames made again");
    // a frame no gameplay upscale gave depth and motion for; then a picture format XeSS-FG does not take
    present(false);
    expect(d3d::enables.back() == 0 && d3d::said("(no gameplay upscale gave its depth and motion)"),
           "a frame without the gameplay upscale's inputs: frames made, or the log does not say why not");
    present();
    expect(d3d::enables.back() == 1, "the gameplay upscale's inputs again: no frames made again");
    present(true, false);
    expect(d3d::enables.back() == 0, "a picture format XeSS-FG does not take: frames made");
    present();
    expect(d3d::enables.back() == 1, "the picture's format taken again: no frames made again");
    // the FPS counter: the frames shown beside the game's at a present counted
    d3d::status_frames = 3;
    d3d::xefg_presented();
    d3d::status_frames = 1;
    d3d::xefg_presented();
    expect(mkwvk::made_noted == 2, "the FPS counter: a present's two made frames not counted (or one without counted)");
    for (int i = 0; i < d3d::kReportEvery; i++) present(), d3d::xefg_presented();
    expect(d3d::said("over the game's last 600 frames, 2 made between them"), "frames made: the log's report does not count them");
    // Off: none made, said why, the count left as it was
    const size_t n = d3d::counts.size();
    mkwvk::opts.framegen = 0;
    present();
    expect(d3d::enables.back() == 0 && !d3d::xefg_making() && d3d::said("(the Frame generation row: Off)") && d3d::counts.size() == n,
           "the row back at Off: frames made, the log does not say why, or the count set");
    // an older library without the count's call: made for the row's number at the start, on at it
    g.set_count = nullptr, g.frames = g.count = 1;
    mkwvk::opts.framegen = 3;
    present();
    expect(d3d::enables.back() == 1 && d3d::counts.size() == n, "without Intel's count call: not on at its own number");
}

void fg_env(int frames) {
    proxy(true, 3);
    expect(d3d::options_framegen_env(), "RX_D3D12_XEFG set: it does not choose");
    mkwvk::opts.framegen = frames ? 0 : 3;   // (the row the other way)
    present();
    if (frames) {
        expect(d3d::enables == std::vector<uint32_t>{1} && d3d::counts == std::vector<uint32_t>{(uint32_t)frames},
               "RX_D3D12_XEFG=2 at the row's Off: not two made frames");
        mkwvk::opts.framegen = 2;
        present();
        expect(d3d::counts.size() == 1, "RX_D3D12_XEFG=2: the row changed the count");
    } else {
        expect(d3d::enables.empty(), "RX_D3D12_XEFG=0 at the row's 3x: frames made");
    }
}

int main(int argc, char** argv) {
    const std::string run = argc > 1 ? argv[1] : "";
    if (run == "row") row();
    else if (run == "start") start();
    else if (run == "absent") absent();
    else if (run == "env-off") env_off();
    else if (run == "fg") fg();
    else if (run == "fg-env2") fg_env(2);
    else if (run == "fg-env0") fg_env(0);
    else return printf("FAIL: no such run %s\n", run.c_str()), 2;
    return bad ? 1 : 0;
}
"""


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def harness():
    temporal = TEMPORAL.read_text(encoding="utf-8")
    options = OPTIONS.read_text(encoding="utf-8")
    menu_d3d = MENU_D3D.read_text(encoding="utf-8")
    xefg = XEFG.read_text(encoding="utf-8")
    menu = MENU.read_text(encoding="utf-8")
    vk_xess = (VK / "vk_xess.h").read_text(encoding="utf-8")
    vk_dlss = (VK / "vk_dlss.h").read_text(encoding="utf-8")
    vk_fsr4 = (VK / "vk_fsr4.h").read_text(encoding="utf-8")
    vk_framegen = (VK / "vk_framegen.h").read_text(encoding="utf-8")
    option_fns = ["bool options_xess() {", "bool options_xess_native() {", "bool options_upscaler_off() {",
                  "bool options_menu_open() {", "void options_note_made_frames(int n) {", "bool options_framegen_env() {",
                  "int options_framegen() {"]
    cuts = {
        "xess_why": between(vk_xess, "enum XessWhy {", ";") + ";",
        "dlss_why": between(vk_dlss, "enum DlssWhy {", ";") + ";",
        "fsr_why": between(vk_fsr4, "enum FsrWhy {", ";") + ";",
        "fg_maker": between(vk_framegen, "enum class FgMaker {", ";") + ";",
        "xess_probe": block(menu_d3d, "void xess_probe() {"),
        "xess_why_fn": block(menu_d3d, "XessWhy xess_why() {"),
        "temporal_mode": block(menu_d3d, "int temporal_mode() {"),
        "temporal_off": block(menu_d3d, "bool temporal_off() {"),
        "temporal_reset_failure": block(menu_d3d, "void temporal_reset_failure() {"),
        "dlss_why_fn": block(menu_d3d, "DlssWhy dlss_why() {"),
        "fsr4_why_fn": block(menu_d3d, "FsrWhy fsr4_why() {"),
        "fsr3_supported": block(menu_d3d, "namespace fsr3 {"),
        "fsr3_wanted": block(menu_d3d, "bool fsr3_wanted() {"),
        "framegen_maker": block(menu_d3d, "FgMaker framegen_maker() {"),
        "upscalers_available": block(menu, "unsigned upscalers_available() {"),
        "upscaler": block(menu, "int upscaler() { return fsr3_wanted()"),
        "options": "\n".join(block(options, f) for f in option_fns),
        "temporal_on": between(temporal, "std::atomic<bool> temporal_on", "\n"),
        "native": between(temporal, "std::atomic<bool> native", "\n"),
        "here": between(temporal, "std::atomic<int> here", "\n"),
        "retry": between(temporal, "std::atomic<bool> retry", "\n"),
        "image": block(temporal, "struct Image {") + ";",
        "scene": block(temporal, "struct Scene {") + ";",
        "chain": block(temporal, "struct Chain {") + ";",
        "st": block(temporal, "Chain& st() {"),
        "release_retired": block(temporal, "void release_retired(Chain& s) {"),
        "let_go": block(temporal, "void let_go(Chain& s, Image& im) {"),
        "stop": block(temporal, "bool stop(Chain& s, const char* why) {"),
        "probe_now": block(temporal, "void probe_now() {"),
        "temporal_probe": block(temporal, "void temporal_probe() {"),
        "temporal_xess_here": block(temporal, "int temporal_xess_here() {"),
        "temporal_xess_runs": block(temporal, "bool temporal_xess_runs() {"),
        "temporal_retry": block(temporal, "void temporal_retry() {"),
        "temporal_start": block(temporal, "void temporal_start() {"),
        "temporal_follow": block(temporal, "void temporal_follow() {"),
        "temporal_stretch": block(temporal, "bool temporal_stretch() {"),
        "temporal_full_scale": block(temporal, "bool temporal_full_scale() {"),
        "report_every": between(xefg, "constexpr int kReportEvery", "\n"),
        "xefg_wanted": block(xefg, "int xefg_wanted() {"),
        "fg": block(xefg, "struct Fg {") + ";",
        "fg_fn": block(xefg, "Fg& fg() {"),
        "xefg_present_fn": block(xefg, "void xefg_present(uint32_t id, bool picture_ok) {"),
        "xefg_making_fn": block(xefg, "bool xefg_making() {\n    Fg& g = fg();"),
        "xefg_presented_fn": block(xefg, "void xefg_presented() {\n    Fg& g = fg();"),
    }
    code = HARNESS
    for name, cut in cuts.items():
        marker = "@" + name + "@"
        assert code.count(marker) == 1, marker
        code = code.replace(marker, cut)
    return code


def set_row_steps():
    """set_row's Upscaler arrow, as arrow() does it: from upscaler() over upscalers_available(), then temporal_reset_failure;
    and the menu's open asks the upscalers' libraries, XeSS's among them. Problems, [] when none"""
    menu = MENU.read_text(encoding="utf-8")
    body = block(menu, "void set_row(Row& r, int v, int dir, bool keep = true) {")
    problems = []
    if not re.search(r"if \(r\.value == &opts\.dlss\) v = ur::step_engine\(upscaler\(\), dir, upscalers_available\(\)\);", body):
        problems.append("set_row does not step the Upscaler with ur::step_engine(upscaler(), dir, upscalers_available())")
    if not re.search(r"if \(r\.value == &opts\.dlss \|\|[^;{}]*\)\s*temporal_reset_failure\(\);", body):
        problems.append("set_row does not call temporal_reset_failure() when the Upscaler changes")
    if not re.search(r"open_now\.load\(\)\)[^;]*\bxess_probe\(\);", menu):
        problems.append("the menu's open does not ask xess_probe()")
    return problems


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    problems = set_row_steps()
    for problem in problems:
        print("FAIL: " + problem)
    code = harness()
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    failed = bool(problems)
    with tempfile.TemporaryDirectory(prefix="d3d12-upscaler-live-") as temporary:
        folder = Path(temporary)
        (folder / "upscaler_live_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_upscaler_live_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-pthread", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-I", str(VK), "-I", str(D3D12),
                str(folder / "upscaler_live_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: the live upscaler check does not build")
            return 1
        for name, switches in RUNS:
            env = {k: v for k, v in os.environ.items() if k not in ("RX_VK_XESS", "RX_D3D12_XEFG")}
            env.update(switches)
            if run([str(exe), name], env):
                print("FAIL: run %s" % name)
                failed = True
    if failed:
        print("FAIL: the Upscaler or Frame generation row is not followed in the game")
        return 1
    print("PASS: the Upscaler row's XeSS, Native AA and Off followed from the next frame (asked once, let go, tried again), "
          "and the Frame generation row's count and switch at each present, RX_D3D12_XEFG over it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
