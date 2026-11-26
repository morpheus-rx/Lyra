#pragma once

#include <cstdint>

namespace mkwvk {
void fog_settings_init(bool has_legacy_rows);
bool fog_settings_tick(int64_t now);
bool fog_settings_flush();
bool fog_settings_authoritative();
}
