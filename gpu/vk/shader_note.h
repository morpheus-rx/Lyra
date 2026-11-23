/* (longshot) The corner note of a shader preparation that runs beside the game (vk_menu.cpp menu_shader_progress: the
   Direct3D 12 back end's RX_D3D12_PREPARE, d3d_prepare.cpp): what it shows now. Plain functions: tests/test_shader_note.py
   checks them. */
#pragma once

#include <cstdint>
#include <cstdio>

namespace mkwvk::shader_note {

constexpr int64_t kShownAfter = 8000000000LL;   // (ns the note says "Shaders prepared" once it is done)

enum State { kNone = 0, kPreparing = 1, kPrepared = 2 };

/// What the note shows at now (prof_now's ns): preparing while total is above 0, its percent in *pct, floored and never 100
/// before done reaches total (the last programs' back halves still being made); prepared until `until` once it is done (total
/// 0 then); else nothing
inline State state(int64_t done, int64_t total, int64_t until, int64_t now, int* pct) {
    if (total > 0) {
        const int64_t d = done < 0 ? 0 : done > total ? total : done;
        int p = (int)(d * 100 / total);
        if (p >= 100 && d < total) p = 99;
        *pct = p;
        return kPreparing;
    }
    *pct = 100;
    return until > now ? kPrepared : kNone;
}

/// Its second line: "4210 / 38809" (the programs looked at of the game's shader list)
inline int count_text(char* b, size_t n, int64_t done, int64_t total) {
    return snprintf(b, n, "%lld / %lld", (long long)(done < 0 ? 0 : done > total ? total : done), (long long)total);
}

}  // namespace mkwvk::shader_note
