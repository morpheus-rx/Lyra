// Hide only the ground-mist draws. The game's fluid simulation switch is in game/menu/.
#include "menu_module.h"

#include "menu/fluid_effects.h"

#ifndef MENU_LAYOUT_ONLY
#include <algorithm>
#include <array>
#include <atomic>
#endif

namespace mkwvk {
namespace {

int ground_mist_off = 0;

#ifndef MENU_LAYOUT_ONLY
std::atomic<bool> ground_mist_hidden{false};

// The programs isolated from the current renderer with RX_VK_SKIP_FILE. They draw the low ground mist; leaving them out
// does not stop the fluid manager, so simulated turf and the mist simulation continue normally.
constexpr std::array<uint64_t, 12> ground_mist_programs = {
    0x00f5ab4196271dabULL, 0x18a84e428afff4c9ULL, 0x195ec728a735d906ULL, 0x3c707b6384727e98ULL,
    0x3d233ab7e11fef84ULL, 0x723f07e71cf995b0ULL, 0x94855c598addb0aaULL, 0x974ea2c913cc8443ULL,
    0x9d982359c66d2b1fULL, 0xa63e5cf901bdc56dULL, 0xda7a7ab28b8e73d9ULL, 0xee9308df9930dabbULL,
};

#endif

} // namespace

#ifndef MENU_LAYOUT_ONLY
void sync_ground_mist() { ground_mist_hidden.store(ground_mist_off != 0, std::memory_order_relaxed); }
bool ground_mist_draw_hidden(uint64_t program) {
    return ground_mist_hidden.load(std::memory_order_relaxed) &&
           std::binary_search(ground_mist_programs.begin(), ground_mist_programs.end(), program);
}
#else
void sync_ground_mist() {}
bool ground_mist_draw_hidden(uint64_t) { return false; }
#endif

MENU_MODULE(fluid_effects) {
    menu::tab("graphics")
        .row({.key = "ground_mist_off",
              .label = "Hide ground mist",
              .help = "A visual-only option that hides the low ground-mist effect. Its fluid simulation and simulated turf keep "
                      "running. Applies at once.",
              .kind = menu::Kind::Toggle,
              .value = &ground_mist_off,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .on_change = MENU_HOOK([](int) { sync_ground_mist(); })}, menu::after("fluid_simulation_off"));
}

} // namespace mkwvk
