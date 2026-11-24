// (longshot) The one-time preparation on the Direct3D 12 back end (d3d_prepare.cpp; docs/d3d12.md section 3.5): every program
// of the game's shader list translated into the program cache ahead of play
#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

namespace d3d {

/// A stage of the shader list: its key as the list has it, its NVN stage, and where its control section and code area lie in
/// the file (the code area follows the control section)
struct SeedStage {
    uint64_t key = 0;
    uint32_t stage = 0, control_bytes = 0, code_bytes = 0;
    int64_t at = 0;
};
/// The shader list as read: each stage once, and each program's stages (indices into stages)
struct SeedList {
    std::vector<SeedStage> stages;
    std::vector<std::vector<uint32_t>> programs;
    std::string why;   // (what is wrong with a file that does not read)
};

/// The shader list's file (nx2/shader_census.py's <out>), from its start: each stage's place and each program's stages.
/// false: not one, or cut short (why says which)
bool seed_list_read(FILE* f, SeedList* out);

/// (api_start, the swapchain made) RX_D3D12_PREPARE=1: the preparation started on a thread of its own, the game going on
void prepare_start();

}  // namespace d3d
