#pragma once

#include <cstdint>

namespace mkwvk {
void fog_settings_init();
void fog_settings_tick(int64_t now);
void fog_settings_flush();
bool fog_settings_authoritative();
}
