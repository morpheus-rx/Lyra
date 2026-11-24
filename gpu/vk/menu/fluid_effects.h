#pragma once

#include <cstdint>

namespace mkwvk {

// Publish the visual-only switch after loading its saved value or changing its row.
void sync_ground_mist();

// Asked for every graphics draw. False is one relaxed atomic read; true additionally checks the verified ground-mist
// program list. The simulation switch is deliberately separate and does not affect this visual-only gate.
bool ground_mist_draw_hidden(uint64_t program);

} // namespace mkwvk
