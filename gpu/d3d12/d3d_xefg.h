// (longshot) Intel XeSS Frame Generation (XeSS-FG) on the Direct3D 12 back end (d3d_xefg.cpp; docs/d3d12.md section 9)
#pragma once

#include "d3d_internal.h"

namespace d3d {

/// Whether this build has XeSS-FG: Intel's XeSS-FG headers were there when it was built (scripts/fetch.py xefg,
/// LONGSHOT_XEFG_SDK); without them RX_D3D12_XEFG says so in the log and the swapchain is the plain one
bool xefg_built();

/// (present_start, the device made, before the swapchain) Intel's libxess_fg.dll beside the game (or RX_D3D12_XEFG=1: one
/// frame made between two of the game's; =2 and =3 two and three, as far as Intel's library makes on this GPU; =0 none):
/// loaded and its context made on this device, XeLL started for it (latency reduction: XeSS-FG paces the frames through
/// XeLL, and does not run without it), for the most frames this GPU makes, the Frame generation row choosing at each present
/// (xefg_present). false: no frame generation this run (the log says why; nothing when Intel's file is not there). Once
bool xefg_start();

/// (any thread) XeSS-FG this run: 0 not started (the row was Off at the start, no Intel file, or a build without it), 1
/// started (its context made: the row's frames are made while XeSS draws), 2 asked for and failed (the log says why)
int xefg_state();

/// (any thread) The most frames XeSS-FG makes between two of the game's on this GPU (Intel's properties, once started), else
/// 3, RX_D3D12_XEFG's top: the Frame generation row's top is this + 1
int xefg_most();

/// (swap_make, replay_mu) The swapchain made through XeSS-FG's proxy for window, d as the plain one would be made (its flags
/// swap_flags' with xefg_proxy: no frame latency waitable object). false: XeSS-FG off or its proxy not made (logged; frame
/// generation off from then on), the caller makes the plain one
bool xefg_swap_make(HWND window, const DXGI_SWAP_CHAIN_DESC1& d, IDXGISwapChain3** out);

/// (present_stop: a start that failed, our references to its swapchain let go) XeSS-FG's context destroyed, which lets its
/// swapchain go (it may hold the window); no frame generation this run
void xefg_stop();

/// Whether the swapchain is XeSS-FG's proxy
bool xefg_proxy();

/// What the frame generation takes from a frame's gameplay upscale (d3d_temporal.cpp), as XeSS takes them: depth R32F, 0 near
/// to 1 far; motion RG16F in render pixels towards the frame before, the jitter not in it; both at the render size at their
/// top left
struct XefgFrame {
    ID3D12Resource* depth = nullptr;
    ID3D12Resource* motion = nullptr;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;   // (both, from the upscale until the present)
    uint32_t render_w = 0, render_h = 0;
    float projection[16]{};        // the scene camera's (scene_camera.h: row major, clip = M * position, OpenGL depth), jittered
    float view_projection[16]{};   // likewise
    float clip_jitter[2]{};        // the jitter in clip space (scene_camera.h Camera::jitter)
    float jitter[2]{};             // the same in render pixels, x right and y down
    bool reset = false;            // a new history (a cut, a context made)
};

/// The frame's camera without its jitter, as XeSS-FG takes it (xefgSwapChainTagFrameConstants): the view (the projection's
/// inverse times the view-projection) and the projection made Direct3D's (clip z from 0 to w, as the depth is), both in
/// Intel's row-vector order (the transpose of the scene block's). false: the projection is singular, or a result not finite
bool xefg_camera(const XefgFrame& f, float view_rows[16], float projection_rows[16]);

/// (replay_mu, the gameplay upscale) The frame's inputs given to the frame generation, for the frame being made (xell_frame)
void xefg_tag(const XefgFrame& f);

/// (present, replay_mu, before the swapchain's Present) The present's id given; the frame generation on for a frame whose inputs
/// were given (and whose picture's format XeSS-FG takes: picture_ok) while the Frame generation row asks for frames and the
/// Insert menu is closed, as many as the row says (Intel's library asked again only as that changes), else off: the game's
/// frame alone, as before it
void xefg_present(uint32_t id, bool picture_ok);

/// (present, replay_mu, after the swapchain's Present) What the present did, counted; every 600 presents in the log
void xefg_presented();

/// (any thread: the menu's, for the FPS counter and the Frame generation row) XeSS-FG makes frames now: its swapchain made and
/// its frame generation on at the last present
bool xefg_making();

}  // namespace d3d
