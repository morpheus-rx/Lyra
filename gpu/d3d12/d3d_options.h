// (longshot) The player's settings on Direct3D 12 (d3d_options.cpp): longshot_options.ini read through the Insert menu's own
// rows, and the host's option() answered from them as the Vulkan back end answers it. No Direct3D and no menu types here:
// d3d_api.cpp, built with the back end's own flags, includes it.
#pragma once

#include <cstdint>
#include <string>

namespace d3d {

/// What options_load read: the file's lines, the menu's rows among them, and the hold toggles on
struct OptionsRead {
    bool file = false;   // (the file was there)
    int lines = 0;       // (its key=value lines)
    int rows = 0;        // (those that are the menu's rows, each set from it)
    int toggles = 0;     // (the buttons with toggle_<name>=1: Hold to toggle)
};
/// The options from path (nullptr, "" or no such file: every row's default), once, before the host asks for any. tier:
/// Auto (this PC)'s memory tier for this PC (auto_settings.h choose; 0 not known), the Shadow resolution's Auto with no
/// preset's tier in the file
OptionsRead options_load(const char* path, int tier);
/// The host's option(id) (MkwVkRenderer.option, gpu/vk/vk_api.h): any thread
int options_answer(int id);
/// This GPU, for the answers the Vulkan back end takes from its device policy (device_policy.h): HOS_OPT_NATIVE_ZSTD,
/// 2 (the zstd decode keeps its virtual core) on an Intel integrated GPU, else 1; 0 until it is told
void options_gpu(bool intel_integrated);
/// The host's option_set(id, value): the mouse's sensitivity (7, the - and = keys) kept for this run, not saved; what plays
/// the controller used last (HOS_OPT_VIBRATION_STATUS)
void options_set(int id, int value);
/// One line of what the host gets for the rows that cost the GPU or that a player sees at once, for the log
std::string options_summary();
/// Intel XeSS asked for: the Upscaler row's Intel XeSS or its Native AA, or RX_VK_XESS=1 / 2 over the row (0: never), as the
/// Vulkan back end reads them (xess_rules.h env_mode)
bool options_xess();
/// Its Native AA asked for: the row's Intel XeSS Native AA, or RX_VK_XESS=2 (and up) over the row (the render size then the
/// output's: the anti-aliasing alone)
bool options_xess_native();

}  // namespace d3d
