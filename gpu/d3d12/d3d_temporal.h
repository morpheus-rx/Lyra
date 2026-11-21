// (longshot) The temporal upscaler's frame chain on the Direct3D 12 back end (d3d_temporal.cpp; docs/d3d12.md section 9): the
// scene's camera and depth taken at its draws, its colour, depth and motion made at the gameplay upscale, and Intel XeSS
// (d3d_xess.cpp) drawing OoT's gameplay upscale with them
#pragma once

#include "d3d_internal.h"

namespace d3d {

/// (mkwvk_init, after the settings) XeSS asked for (d3d_options.cpp options_xess) and found here: the chain is on, and XeSS's
/// pipelines are built in the background meanwhile. Logged either way
void temporal_start();

/// Whether the chain is on (temporal_start): read by every draw before it calls temporal_note_scene
extern bool temporal_on;

/// XeSS's Native AA is on: the game draws its 3D at the output's size (the host's options 2 and 3, as the Vulkan back end's
/// temporal_full_scale), XeSS anti-aliasing it alone
bool temporal_full_scale();

/// (replay_mu) A draw into colour target color0 (its view's format and the area drawn, width x height) with depth target depth
/// (at level depth_level), its vertex stage's uniform buffer 0 at camera (camera_size bytes): the scene's camera and depth when
/// it is the scene's draw (the largest of the frame, its target the scene's format, the block a perspective camera's)
void temporal_note_scene(const Target* color0, DXGI_FORMAT format, uint32_t width, uint32_t height, Target* depth,
                         uint32_t depth_level, uint64_t camera, uint64_t camera_size);

/// (replay_mu, d3d_draw.cpp upscale_stub) OoT's gameplay upscale, a network that does not run here, drawn by XeSS instead:
/// from in (the network's input, the scene as it samples it) into out (its picture). false: not this time (the reason is
/// logged), the stand-in draws it
bool temporal_upscale(uint64_t program, const nvn_tex& in, const nvn_view* in_view, const nvn_tex& out, const nvn_view* out_view);

/// (any thread: the host's, once a frame) The camera jitter the host gives the game's projection (host/rx_backend.c
/// hos_dlss_jitter_clip): the scene's size and the sequence's length while XeSS draws the upscale; none otherwise
MkwVkJitter temporal_jitter_sample();

}  // namespace d3d
