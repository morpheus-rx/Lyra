// (longshot) The player's settings on Direct3D 12 (docs/d3d12.md §2, Settings): longshot_options.ini, in the user folder
// (host/options_path.c), read through the Insert menu's own rows, so each row's key, limits and default are the ones the
// Vulkan back end's menu saves and reads (gpu/vk/menu/*.cpp and the model, built into this DLL for their keys and limits
// alone: MENU_LAYOUT_ONLY, build.py's menu set, which builds this file too). The host's option() is answered from them as the
// Vulkan back end answers it (vk_replay.cpp's option; vk_menu.cpp menu_init and the helpers it asks): the game's rows as the
// file has them, the renderer's own as this back end runs (no Insert menu, HDR, upscaler or render thread here). Read once,
// before the host asks for any, and never written: saving comes with the Insert menu on Direct3D 12. No Direct3D in it:
// tests/test_d3d12_options.py builds it with the menu's modules and runs it, with no game.
#include "d3d_options.h"

#include "compat/longshot_env.h"
#include "menu/controller.h"   // (vibration_status_cache: what plays the controller used last, as the host wrote it back)
#include "menu_module.h"
#include "upscaler_rows.h"
#include "vk_api.h"            // (HOS_OPT_*, HOS_SW_*)
#include "xess_rules.h"        // (env_mode: RX_VK_XESS)

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace mkwvk {
Options opts;   // (the rows' values: vk_menu.h's Options, its defaults the rows' own)

// ---- what modules ask the renderer (menu_module.h): asked by the rows' texts and hooks, which the Insert menu runs. There is
// none here yet, so nothing asks them: each says what this back end has, which is none of the Vulkan back end's ----
const char* hdr_sdr_hint(int, int) { return nullptr; }
const char* display_vsync_env() { return nullptr; }
bool display_filter_needed() { return false; }
const char* display_upscale_text(int) { return ""; }
const char* menu_dlss_why_text(int) { return ""; }
bool crt_native_pq() { return false; }
const char* motion_gyro_text(int v) { return v ? "On" : "Off"; }
void menu_row_top(const int*, int) {}
int upscaler() { return upscaler_rows::GAME; }   // (the game's own network, as the back end runs it)
unsigned upscalers_available() { return upscaler_rows::bit(upscaler_rows::GAME); }
void env_release(const int*) {}
void weak_laptop_apply() {}
bool laptop_applied = false;
void bug_report_save() {}
void menu_restart_game() {}
void menu_quit_game() {}
const char* menu_version() { return ""; }
void menu_redraw() {}
bool menu_on_tab(const char*) { return false; }
void menu_rumble_test() {}
namespace i18n {
int lang_count() { return 0; }
const char* lang_name(int) { return ""; }
int game_lang_count() { return 0; }
const char* game_lang_name(int) { return ""; }
}  // namespace i18n
// ---- end of what modules ask the renderer ----
// (the HUD rows packed as the host asks for them: menu/widescreen.cpp, built here too; vk_menu.h declares them past
// MENU_LAYOUT_ONLY)
void menu_sync_hud_placement();
int menu_hud_option(int id);
}  // namespace mkwvk

namespace d3d {
namespace {

using mkwvk::opts;
namespace menu = mkwvk::menu;
namespace ur = mkwvk::upscaler_rows;

bool cheats_env = false;   // (HOS_OOT_CHEATS=1: the debug tools on whatever the Debug tab's row says, vk_menu.cpp cheats_env)
int hearts_env = -1;       // (with them, HOS_OOT_PROTECT_HEARTS=1's heart protection, 1 or 0; without, -1: the host's own)
int auto_tier = 0;         // (Auto (this PC)'s memory tier here: the Shadow resolution's Auto with no preset's tier)
std::atomic<int> mouse_sens{100};   // (the mouse's sensitivity: the file's, then the - and = keys', option_set 7, for the run)
std::atomic<int> native_zstd{0};    // (HOS_OPT_NATIVE_ZSTD: this GPU's default once options_gpu is told, 0 before)

/// The Switch buttons by their toggle_<name> lines: vk_menu.cpp bind_names, its first HOS_SW_N (tests/test_d3d12_options.py
/// keeps the two the same). The - and + buttons are not toggled
const char* const kButtons[HOS_SW_N] = {"a", "b", "x", "y", "ls", "rs", "l", "r", "zl", "zr", "plus", "minus", "left", "up",
                                        "right", "down"};

/// Vibration strength on its steps of 25 (vk_menu.cpp rumble_step: a hand-edited 60 is 50)
int rumble_step(int v) { return (std::min(std::max(v, 25), 200) + 12) / 25 * 25; }
bool cheats_on() { return cheats_env || opts.debug_tools; }
/// A row the Vulkan back end's table has, and so reads from the file (vk_menu.cpp row_table: no line or custom item)
bool saved_kind(menu::Kind k) {
    return k == menu::Kind::Choice || k == menu::Kind::Toggle || k == menu::Kind::Slider || k == menu::Kind::Action;
}
/// The size the host draws the sun's cascades at, HOS_OPT_SHADOW_RES (0 the game's 1600, 1 2200, 2 3072): the row's, or for
/// Auto the one for the card's memory tier, the preset's (memory_budget) or else Auto (this PC)'s (vk_menu.cpp menu_shadow_res)
int shadow_res() {
    if (opts.shadow_res > 0) return std::min(opts.shadow_res, 3) - 1;
    const int tier = opts.budget > 0 ? opts.budget : auto_tier;
    return tier == 1 || tier == 2 ? 0 : tier >= 4 ? 2 : 1;   // (an unknown tier: 2200, the middle)
}
/// The Resolution row's share in percent on the game's own network's steps (0: Auto, the game's dynamic resolution)
int resolution_percent() { return ur::percent(ur::snap_render(ur::GAME, opts.resolution)); }
/// A scale as the twelfth of the output the game draws the 3D at (menu/output.cpp twelfths, fenced from a layout-only build;
/// tests/test_d3d12_options.py runs the two side by side)
int twelfths(float scale) { return std::min(std::max((int)(scale * 12.0f + 0.5f), 1), 12); }
/// The fixed path's scale in 1/10000, HOS_OPT 3 (vk_menu.cpp resolution_scale): the row's share as a twelfth of the output
int resolution_scale() {
    const float s = resolution_percent() / 100.0f;
    return s > 0 ? (int)(twelfths(s) * 10000.0f / 12.0f + 0.5f) : 0;
}

}  // namespace

OptionsRead options_load(const char* path, int tier) {
    OptionsRead read;
    auto_tier = tier;
    const char* cheats = getenv("HOS_OOT_CHEATS");
    cheats_env = cheats && !strcmp(cheats, "1");
    if (cheats_env) {
        const char* hearts = getenv("HOS_OOT_PROTECT_HEARTS");
        hearts_env = hearts && !strcmp(hearts, "1");
    }
    // (the rows as the modules describe them; vk_menu.cpp's own module, the tabs' and sections' order, is not here, so the
    // places build() works out are none of ours: its findings about them are not logged)
    menu::set_log([](const char*) {});
    menu::build();
    bool has_resolution = false, has_vibration = false, has_memory_budget = false, versioned = false;
    int old_dynres = -1;   // (dynamic_resolution=, the row before Resolution: 1 its Auto, 0 the full scale)
    if (FILE* f = path && *path ? fopen(path, "r") : nullptr) {
        read.file = true;
        char line[4096];
        while (fgets(line, sizeof line, f)) {
            if (!strchr(line, '\n') && !feof(f)) {   // (longer than any row's: an audio device's id, skipped whole)
                int c;
                while ((c = fgetc(f)) != '\n' && c != EOF) {}
                continue;
            }
            char* eq = strchr(line, '=');
            if (!eq) continue;
            *eq = 0;
            read.lines++;
            const int v = atoi(eq + 1);
            // (as menu_init: a row by its key, of the kinds its table has, the value held to its limits; the game's language
            // is language.txt's, and the Output resolution the host reads itself, at boot)
            const menu::Setting* s = menu::find(line);
            if (s && s->value && saved_kind(s->kind) && s->value != &opts.game_lang && s->value != &opts.output_res) {
                *s->value = std::min(std::max(v, s->lo), s->hi);
                read.rows++;
            }
            if (!strncmp(line, "toggle_", 7))
                for (int i = 0; i < HOS_SW_N; i++)
                    if (i != HOS_SW_PLUS && i != HOS_SW_MINUS && !strcmp(line + 7, kButtons[i]))
                        opts.hold_toggle = v == 1 ? opts.hold_toggle | (1 << i) : opts.hold_toggle & ~(1 << i);
            if (!strcmp(line, "toggle_sprint")) opts.sprint_toggle = v == 1;   // (vk_menu.cpp bind_names' HOS_KEY_SPRINT)
            has_resolution |= !strcmp(line, "resolution");
            has_vibration |= !strcmp(line, "vibration");
            versioned |= !strcmp(line, "options_version");
            if (!strcmp(line, "dynamic_resolution")) old_dynres = v;
            if (!strcmp(line, "memory_budget")) opts.budget = std::min(std::max(v, 0), 5), has_memory_budget = true;
        }
        fclose(f);
        // (menu_init's upgrades of an older file, those the host's rows go by)
        if (!has_resolution && old_dynres >= 0) opts.resolution = old_dynres ? 0 : 1;
        if (!has_vibration && opts.rumble <= 0) opts.vibration = 2, opts.rumble = 100;   // (Rumble's Off, from before Vibration)
        opts.vibration = std::min(std::max(opts.vibration, 0), 2);
        opts.rumble = rumble_step(opts.rumble);
        if (!versioned) opts.realtime = 1;   // (Real time, the default since: a file from before kept the old one unchosen)
    }
    if (opts.preset > 0 && !has_memory_budget) opts.budget = opts.preset;   // (a file from before memory_budget: its preset's)
    if (opts.preset == mkwvk::kAutoPreset && !has_memory_budget) opts.budget = 0;   // (Auto: this PC's tier)
    // (the environment over the rows, for this run: menu_init's that the host's rows go by)
    if (const char* e = getenv("HOS_REALTIME_STEP")) opts.realtime = !env_value_off(e);
    if (const char* e = getenv("HOS_DYNRES")) opts.resolution = env_value_off(e) ? 1 : 0;
    if (const char* e = getenv("HOS_SKIP_OPENING")) opts.skip_opening = !env_value_off(e);
    mouse_sens.store(opts.mouse_sens, std::memory_order_relaxed);
    for (int i = 0; i < HOS_SW_N; i++) read.toggles += (opts.hold_toggle >> i) & 1;
    mkwvk::menu_sync_hud_placement();   // (the HUD rows packed as the host asks for them, widescreen.cpp: as menu_init)
    return read;
}

// (each id the host asks, on purpose: tests/test_d3d12_options.py finds every one the host asks and every one the Vulkan back
// end answers among these cases)
int options_answer(int id) {
    switch (id) {
    case 0: return opts.realtime;   // (game time follows the clock)
    case 1: return 0;               // (the Insert menu is open: there is none)
    case 2: return opts.resolution == 0;   // (the game's dynamic resolution: Resolution Auto)
    case 3: return resolution_scale();
    case 4: return opts.pad_background;
    case 5: return opts.text_speed;
    case 6: return opts.mouse_native;
    case 7: return mouse_sens.load(std::memory_order_relaxed);
    case 8: return opts.mouse_invert;
    case 9: return opts.rumble;
    case HOS_OPT_TEXT_SIZE: return opts.text_size;
    case 11: return opts.stick_dead_zone;
    case 16: return opts.invert_cam_x;
    case 17: return opts.invert_cam_y;
    case HOS_OPT_GYRO: return opts.gyro;
    case HOS_OPT_GYRO_SENS_X: return opts.gyro_sens_x;
    case HOS_OPT_GYRO_INV_X: return opts.gyro_inv_x;
    case HOS_OPT_GYRO_INV_Y: return opts.gyro_inv_y;
    case HOS_OPT_GYRO_SENS_Y: return opts.gyro_sens_y;
    case HOS_OPT_GYRO_DEADZONE: return opts.gyro_deadzone;
    case HOS_OPT_DLSS_JITTER_W:
    case HOS_OPT_DLSS_JITTER_H:
    case HOS_OPT_DLSS_JITTER_PHASES: return 0;   // (no upscaler's jitter)
    case HOS_OPT_VOLUME: return opts.volume;
    case HOS_OPT_MUTE_BACKGROUND: return opts.mute_background;
    // (the debug tools: those the Debug tab sets (flight, the free camera, an action, Movement speed) as it is left with no
    // menu; heart protection the environment's)
    case HOS_OPT_CHEAT_HEARTS: return hearts_env;
    case HOS_OPT_CHEAT_FLIGHT: return -1;
    case HOS_OPT_CHEAT_ACTION: return 0;
    case HOS_OPT_CHEAT_CAMERA: return 0;
    case HOS_OPT_CHEAT_SPEED: return 100;
    case HOS_OPT_HDR_NATIVE: return 0;   // (no HDR here: the picture is SDR)
    case HOS_OPT_HDR_PEAK: return std::clamp(opts.hdr_peak, 400, 10000);
    case HOS_OPT_HDR_WHITE: return std::clamp(opts.hdr_white, 80, 500);
    case HOS_OPT_DISCORD: return opts.discord != 0;
    case HOS_OPT_SKIP_TITLE: return opts.skip_title != 0;
    case HOS_OPT_DISABLE_CAMERA_CENTERING: return opts.disable_camera_centering;
    case HOS_OPT_PROMPTS: return opts.prompts;
    case HOS_OPT_HDR_TONEMAP: return 0;
    case HOS_OPT_CAMERA_SPEED: return opts.camera_speed;
    case HOS_OPT_WALK_MODE: return opts.walk_mode;
    case HOS_OPT_WALK_SPEED: return opts.walk_speed;
    case HOS_OPT_FOV: return opts.fov;
    case HOS_OPT_SKIP_OPENING: return opts.skip_opening;
    case HOS_OPT_FPS_CAP: return opts.fps_cap;
    case HOS_OPT_HOLD_TOGGLE: return opts.hold_toggle;
    case HOS_OPT_DAMAGE_TAKEN: return cheats_on() ? opts.damage_taken : 1;   // (Normal while the tools are off)
    case HOS_OPT_SHADOW_RES: return shadow_res();
    case HOS_OPT_AUDIO_OUTPUT: return opts.audio_output;
    case HOS_OPT_RENDER_THREAD: return 0;   // (host/nvn_native.c's present poll: no render thread of the Vulkan back end's)
    case HOS_OPT_TRANSITION_AUTOSAVE: return opts.transition_autosave != 0;
    case HOS_OPT_MOUSE_INVERT_X: return opts.mouse_invert_x;
    case HOS_OPT_VIBRATION: return opts.vibration;
    case HOS_OPT_VIBRATION_STATUS: return mkwvk::vibration_status_cache.load(std::memory_order_relaxed);
    case HOS_OPT_HUD_LAYOUT:
    case HOS_OPT_HUD_HEALTH:
    case HOS_OPT_HUD_BUTTONS:
    case HOS_OPT_HUD_MINIMAP: return mkwvk::menu_hud_option(id);   // (host/hos_wide_ui.c: packed at options_load)
    case HOS_OPT_DS_HD_HAPTICS: return opts.ds_hd_haptics;
    case HOS_OPT_NATIVE_ZSTD: return native_zstd.load(std::memory_order_acquire);   // (host/hos_zstd.c)
    // (Sprint: the row, and its Toggle from toggle_sprint=, which the Vulkan back end asks the host for, where its menu put
    // it; the keys Sprint moves are the menu's hook (menu/sprint.cpp), so with no menu here Sprint stays as the host has it)
    case HOS_OPT_SPRINT: return opts.sprint;
    case HOS_OPT_SPRINT_TOGGLE: return opts.sprint_toggle;
    default: return 0;
    }
}

void options_gpu(bool intel_integrated) { native_zstd.store(intel_integrated ? 2 : 1, std::memory_order_release); }

void options_set(int id, int value) {
    if (id == 7) mouse_sens.store(std::min(std::max(value, 10), 500), std::memory_order_relaxed);
    else if (id == HOS_OPT_VIBRATION_STATUS) mkwvk::vibration_status_cache.store(value, std::memory_order_relaxed);
}

std::string options_summary() {
    static const char* const shadows[] = {"1600 (the game's)", "2200", "3072"};
    char res[40], shadow[64], b[400];
    const int percent = resolution_percent();
    if (percent) snprintf(res, sizeof res, "%d%%", percent);
    else snprintf(res, sizeof res, "Auto (the game's dynamic)");
    if (opts.shadow_res > 0) snprintf(shadow, sizeof shadow, "%s", shadows[shadow_res()]);
    else snprintf(shadow, sizeof shadow, "%s (Auto: tier %d)", shadows[shadow_res()], opts.budget > 0 ? opts.budget : auto_tier);
    snprintf(b, sizeof b,
             "Resolution %s, Shadow resolution %s, Field of view %d%%, Camera speed %d%%, Game speed %s, Text speed %d, "
             "Text size %d, Frame rate cap %d, Volume %d%%",
             res, shadow, opts.fov, opts.camera_speed, opts.realtime ? "Real time" : "Per frame", opts.text_speed, opts.text_size,
             opts.fps_cap, opts.volume);
    return b;
}

bool options_xess() {
    const int env = mkwvk::xess_rules::env_mode(getenv("RX_VK_XESS"));
    return env > 0 || (env < 0 && mkwvk::upscaler_rows::is_xess(opts.dlss));
}

bool options_xess_native() {
    const int env = mkwvk::xess_rules::env_mode(getenv("RX_VK_XESS"));
    return env > 1 || (env < 0 && opts.dlss == mkwvk::upscaler_rows::XESS_AA);
}

}  // namespace d3d
