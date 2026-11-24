// (longshot) Intel XeSS Super Resolution on the Direct3D 12 back end (d3d_xess.cpp; docs/d3d12.md section 9)
#pragma once

#include "d3d_internal.h"

namespace d3d {

/// Whether XeSS can run here: Intel's library loaded and an XeSS context made on this device, once (the first ask; the log
/// says what was found, and why not). (api_start's temporal_start: the swapchain made)
bool xess_probe();

/// (api_start, after xess_probe) A context made for the first frame, its pipelines built by Intel's library in the background
/// meanwhile (xessD3D12BuildPipelines, not blocking): the first frame's Init does not wait for their JIT
void xess_prebuild();

/// (replay_mu) XeSS's context for an output of ow x oh and a render size of rw x rh (native: its Native AA, the render size the
/// output's): made when the one there does not fit, the one before destroyed once the GPU is past it. *in_w x *in_h: the size
/// the inputs are made at, the largest render size this context has had (never past the output). 1: ready; 2: made just now,
/// a new history; 0: not this frame (*why); -1: XeSS fails here (*why)
int xess_prepare(uint32_t rw, uint32_t rh, uint32_t ow, uint32_t oh, bool native, uint32_t* in_w, uint32_t* in_h,
                 const char** why);

/// What XeSS takes for a frame: its inputs in NON_PIXEL_SHADER_RESOURCE, its output in UNORDERED_ACCESS
struct XessFrame {
    ID3D12Resource* color = nullptr;    // RGBA16F, the render size's part at the top left: the colour, LDR, exposure 1
    ID3D12Resource* depth = nullptr;    // R32F: 0 near, 1 far
    ID3D12Resource* motion = nullptr;   // RG16F: render pixels towards the frame before, the jitter not in it
    ID3D12Resource* output = nullptr;   // RGBA16F at the output's size
    uint32_t render_w = 0, render_h = 0;
    float jitter[2]{};                  // render pixels, x right and y down
    bool reset = false;                 // a new history (a cut, a context made)
};

/// (replay_mu) XeSS's passes recorded on l (Intel's library sets its own descriptor heaps, root signature and pipelines on it:
/// the caller sets its own again). false: its execution failed (logged)
bool xess_execute(ID3D12GraphicsCommandList* l, const XessFrame& f);

/// (replay_mu) The preset of the context in use, for the log ("Ultra Quality", ...; "none")
const char* xess_preset_name();

/// (replay_mu) The contexts let go that the GPU is past: destroyed (each gameplay upscale, XeSS failed or not). stop: XeSS
/// fails for good: the context in use let go too (destroyed once the GPU is past the open list), the one made ahead destroyed
void xess_tidy(bool stop);

}  // namespace d3d
