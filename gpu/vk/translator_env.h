// (longshot) The environment the shader translator reads, as the program cache's stamp holds it (vk_shader.cpp
// translator_stamp): which set names it takes, and in what order. A set switch that changes the translation must be held, or a
// program translated without it is used with it; one that changes none must not be, or setting it translates every program
// again and prepares from cold (tests/test_program_stamp_knobs.py holds the two to the translator's reads).
//
// Not a translator source (nx2/translator_files.py): this list changes no translated program, so a change to it moves the stamp
// only for the runs that set a name it takes or leaves, not for every player.
//
//   families: every name that begins with one. RX_VK_GP_, not RX_VK_GP: that took RX_VK_GPL with it, which changes no
//             translation, and switching the stage libraries on threw the whole program cache away (what the libraries are
//             good for is the prepare's second stamp, vk_draw.cpp warmed_stamp). And every other switch the translation reads:
//             the storage buffer pass's (RX_VK_ALL_GLOBAL_PROGS) and the miss log's buffer and block counters
//             (RX_VK_MISS_LOG, RX_VK_BLOCK_PROBE): without them a switch did nothing for the programs already cached
//   held_elsewhere: names a family takes whose value another input of the stamp already holds, left out here.
//             RX_VK_GP_TABLE: what it does is graphics_table_loads, in translator_stamp's flags; by its name too, setting it
//             to its default prepared every shader again
//   names:    the RX_VK_MESH switches the translation reads, one by one. As a family, RX_VK_MESH also took the draw's
//             RX_VK_MESH_ARGS, _CONV, _COUNT_WORD, _FIRST_WORD and _IND_COUNT_WORD and the mesh pipelines' _LANES and _OPT,
//             none of which changes a program: setting one, at any value, threw every cache away
//
// A name that is no longer a switch (switches.def's GONE rows: nothing reads it) is left out though it begins as a family does:
// a run that still sets one keeps the cache of a run that does not. The entries are hashed in name order, not the
// environment's (longshot_env.txt's lines and _putenv's appending set it), so the same switches give the same stamp.
// Plain code with no Vulkan calls: the check compiles it alone.
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstring>
#include <string>
#include <vector>

#include "switches.h"

namespace mkwvk::translator_env {

inline constexpr const char* families[] = {
    "RX_VK_MMA", "RX_VK_NATIVE", "RX_VK_NAN", "RX_VK_TASK_CAP", "RX_VK_NETWORK", "RX_VK_GP_", "RX_VK_FOLLOW", "RX_VK_NO_F16",
    "RX_VK_NO_INVARIANT", "RX_VK_MARKERS", "RX_VK_ALL_GLOBAL_PROGS", "RX_VK_MISS_LOG", "RX_VK_BLOCK_PROBE", "EDEN_",
};
inline constexpr const char* held_elsewhere[] = {
    "RX_VK_GP_TABLE",
};
inline constexpr const char* names[] = {
    "RX_VK_MESH_FB_LAYOUT", "RX_VK_MESH_FIRST", "RX_VK_MESH_GLOBAL_ATTRS", "RX_VK_MESH_NOCULL", "RX_VK_MESH_PAGES",
    "RX_VK_MESH_SHADERS", "RX_VK_MESH_SHARED_WARP", "RX_VK_MESH_SHARED_WARP_CHECK", "RX_VK_MESH_STRICT_FMUL",
};

/// Whether the stamp holds the name (len characters, no '=')
inline bool held(const char* name, size_t len) {
    for (const char* s : held_elsewhere)
        if (std::strlen(s) == len && !std::strncmp(name, s, len)) return false;
    for (const char* f : families) {
        const size_t n = std::strlen(f);
        if (len >= n && !std::strncmp(name, f, n)) return true;
    }
    for (const char* s : names)
        if (std::strlen(s) == len && !std::strncmp(name, s, len)) return true;
    return false;
}

/// The environment's entries the stamp holds, "NAME=value", in name order. env: "NAME=value" entries ended by a nullptr
/// (environ)
inline std::vector<std::string> entries(const char* const* env) {
    std::vector<std::string> out;
    for (const char* const* e = env; e && *e; e++) {
        const char* const eq = std::strchr(*e, '=');
        if (!eq || !held(*e, (size_t)(eq - *e))) continue;
        if (switches::find_gone(std::string(*e, (size_t)(eq - *e)).c_str())) continue;
        out.emplace_back(*e);
    }
    std::sort(out.begin(), out.end(), [](const std::string& a, const std::string& b) {
        return a.compare(0, a.find('='), b, 0, b.find('=')) < 0;
    });
    return out;
}

} // namespace mkwvk::translator_env
