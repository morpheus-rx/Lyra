// (longshot) Intel Xe Low Latency (XeLL) on the Direct3D 12 back end (d3d_xell.cpp; docs/d3d12.md section 9)
#pragma once

#include <cstdint>

namespace d3d {

/// One of Intel's libraries (file: "libxell.dll", ...) loaded from where XeSS's is looked for (xess_rules.h library_dirs:
/// RX_VK_XESS_DIR, the executable's folder, the game folder), its own folder first in the search for the libraries it loads:
/// its HMODULE, or null (who says whose in the log, as where it was looked for)
void* intel_library(const char* file, const char* who);

/// Whether one of Intel's libraries is where intel_library looks for it: nothing loaded, nothing logged
bool intel_library_found(const char* file);

/// What XeLL does this run (RX_D3D12_XELL; XeSS Frame Generation asks for kReduce, d3d_xefg.cpp)
enum class XellMode { kOff, kReduce, kMarkers };

/// (present_start: the device made, before the swapchain) XeLL in mode: Intel's libxell.dll loaded and its context made on this
/// device, its sleep mode set (kReduce: latency reduction on; kMarkers: off, the frames' markers and reports alone). kOff, or
/// no library or context (logged): nothing of XeLL's is called from then on. Once: a later call keeps the first's outcome
void xell_start(XellMode mode);

/// (present_stop: a start that failed, after xefg_stop) XeLL's context destroyed: nothing of XeLL's is called from then on
void xell_stop();

/// XeLL's context (xell_context_handle_t, for XeSS Frame Generation's xefgSwapChainSetLatencyReduction): null without one
void* xell_context();

/// Whether XeLL paces the frames (its latency reduction on): the swapchain's waitable object is not waited for then, as Intel's
/// guide asks of other frame pacing
bool xell_paces();

/// The id of the frame being made, its markers' and the present's (XeSS-FG's present id is the same): 0 before XeLL's first
/// sleep, or without XeLL
uint32_t xell_frame();

/// (present, at its start: the presentation thread) The frame's simulation ends and its submission starts
void xell_present_begins();
/// (present, replay_mu: the frame's last list sent) The frame's submission ends
void xell_submitted();
/// (present, replay_mu) Around the swapchain's Present
void xell_present_starts();
void xell_present_ends();
/// (present, at its end, replay_mu not held) XeLL's sleep until it wants the next frame begun, then that frame's simulation
/// start and input sample; every 600 frames its reports averaged in the log
void xell_sleep();

}  // namespace d3d
