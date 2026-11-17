// (longshot) The Direct3D 12 back end's draws and dispatches (d3d_draw.cpp, docs/d3d12.md section 4): what the replay asks of
// them. Everything here runs under replay_mu, on the open command list.
#pragma once

#include "d3d_internal.h"

namespace d3d {

/// A draw as the op stream gives it (NOP_DRAW, NOP_DRAW_IDX)
struct DrawArgs {
    int prim = 0;          // NVNdrawPrimitive
    bool indexed = false;
    int itype = 0;         // NVNindexType: 0 u8, 1 u16, 2 u32
    int first = 0, count = 0;
    int base_vertex = 0, base_instance = 0, instances = 1;
    uint64_t ibuf = 0;     // the index buffer's GPU address
};

/// The draw for the bound state into the bound targets; false when it is left out (the caller counts it)
bool draw(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a);
/// A dispatch of the bound compute program (s.grid holds its group counts); false when left out
bool dispatch(const State& s);
/// A dispatch whose group counts the GPU reads at addr (NOP_DISPATCH_INDIRECT): from the pool opened in place there, so what an
/// earlier pass wrote is what it takes. false: left out (the arguments are not in a pool opened in place)
bool dispatch_indirect(const State& s, uint64_t addr);
/// NOP_BARRIER: the GPU's work before it done with its writes before the work after it starts
void barrier();
bool draw_log_on();   // (RX_D3D12_LOG_DRAWS: the frame being logged is recorded now)
/// (d3d_present.cpp, each present) RX_D3D12_LOG_DRAWS_BUSY=<draws>: the draw log takes the frame five presents after the first one
/// that recorded that many draws
void draw_log_present(int64_t number, int64_t frame_draws);
/// (frame_info, the log) draws made, and those left out by why
void draw_stats(int64_t* drawn, int64_t* no_program, int64_t* no_pipeline, int64_t* other);

}  // namespace d3d
