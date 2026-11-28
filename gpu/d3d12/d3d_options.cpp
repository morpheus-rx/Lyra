// (longshot) The player's settings on Direct3D 12 (docs/d3d12.md §2, Settings): the host's option() answered from the Insert
// menu's rows as the Vulkan back end answers it (vk_replay.cpp fill_replay_table's option), the rows' values and the menu's
// own answers (the debug tools, the Shadow resolution's Auto, the HUD's placement, Resolution) where it asks them, and this
// back end's where they differ: no HDR (the picture is SDR), no render thread, the zstd decode's core by this GPU. The menu
// (vk_menu.cpp, built into this DLL: d3d_menu.cpp) reads longshot_options.ini at mkwvk_init, before the host can ask, and
// saves it as the player changes a row.
#include "d3d_options.h"

#include "upscaler_rows.h"
#include "vk_api.h"     // (HOS_OPT_*)
#include "menu_module.h"   // (display_vsync_env: the V-Sync switch)
#include "vk_menu.h"
#include "xess_rules.h"   // (env_mode: RX_VK_XESS)

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace d3d {
namespace {

using mkwvk::host;   // (the menu's: d3d_menu.cpp menu_start sets it)
using mkwvk::opts;
std::atomic<int> native_zstd{0};   // (HOS_OPT_NATIVE_ZSTD: this GPU's default once options_gpu is told, 0 before)

}  // namespace

// (each id the host asks, on purpose: tests/test_d3d12_options.py finds every one the host asks and every one the Vulkan back
// end answers among these cases, each case returning the Vulkan back end's expression for it, or the one the check names as
// this back end's own)
int options_answer(int id) {
    // (the game's rows, game/menu/: Field of view, Text speed and size, Skip title screen, Skip opening, Discord status,
    // Ultrawide menus, by their option ids; a Toggle's 0 or 1. As the Vulkan back end answers them: gpu/vk/menu/game_rows.cpp)
    if (int v; mkwvk::menu_game_option(id, &v)) return v;
    // (the controller speaker's sound classes, as the Vulkan back end answers them: HOS_OPT_PAD_SPEAKER_OF, 141 to 152. The
    // count's 9 taken first: no arithmetic of two enums)
    if (id >= HOS_OPT_PAD_SPEAKER_CLASS && id < HOS_OPT_PAD_SPEAKER_CLASS + 9)
        return opts.pad_speaker[id - HOS_OPT_PAD_SPEAKER_CLASS];
    if (id >= HOS_OPT_PAD_SPEAKER_CLASS2 && id < HOS_OPT_PAD_SPEAKER_CLASS2 + (HOS_PAD_SPEAKER_CLASS_OPTIONS - 9))
        return opts.pad_speaker[9 + id - HOS_OPT_PAD_SPEAKER_CLASS2];
    switch (id) {
    case 0: return opts.realtime;   // (game time follows the clock)
    case 1: return mkwvk::menu_is_open();
    case 2: return mkwvk::resolution_auto();   // (the game's dynamic resolution: Resolution Auto)
    case 3: return mkwvk::resolution_scale();
    case 4: return opts.pad_background;
    case 6: return opts.mouse_native;
    case 7: return opts.mouse_sens;
    case 8: return opts.mouse_invert;
    case 9: return opts.rumble;
    case 11: return opts.stick_dead_zone;
    case HOS_OPT_STICK_RANGE: return opts.stick_range;   // (Controls' Stick range: host/nn_hid.c hos_stick_range)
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
    case HOS_OPT_DLSS_JITTER_PHASES: return 0;   // (XeSS's jitter: d3d_api.cpp answers it first)
    case HOS_OPT_VOLUME: return opts.volume;
    case HOS_OPT_MUTE_BACKGROUND: return opts.mute_background;
    // (the debug tools, as the Debug tab sets them: heart protection, flight, the free camera, an action, Movement speed)
    case HOS_OPT_CHEAT_HEARTS: return mkwvk::menu_heart_protection();
    case HOS_OPT_CHEAT_FLIGHT: return mkwvk::menu_player_flight();
    case HOS_OPT_CHEAT_ACTION: return mkwvk::menu_take_cheat_action();
    case HOS_OPT_CHEAT_CAMERA: return mkwvk::menu_free_camera();
    case HOS_OPT_CHEAT_SPEED: return mkwvk::menu_link_speed();
    case HOS_OPT_HDR_NATIVE: return 0;   // (no HDR here: the picture is SDR)
    case HOS_OPT_HDR_PEAK: return std::clamp(opts.hdr_peak, 400, 10000);
    case HOS_OPT_HDR_WHITE: return std::clamp(opts.hdr_white, 80, 500);
    case HOS_OPT_DISABLE_CAMERA_CENTERING: return opts.disable_camera_centering;
    case HOS_OPT_PROMPTS: return opts.prompts;
    case HOS_OPT_HDR_TONEMAP: return 0;
    case HOS_OPT_CAMERA_SPEED: return opts.camera_speed;
    case HOS_OPT_WALK_MODE: return opts.walk_mode;
    case HOS_OPT_WALK_SPEED: return opts.walk_speed;
    case HOS_OPT_FPS_CAP: return opts.fps_cap;
    case HOS_OPT_HOLD_TOGGLE: return opts.hold_toggle;
    case HOS_OPT_DAMAGE_TAKEN: return mkwvk::menu_damage_taken();   // (Normal while the tools are off)
    case HOS_OPT_SHADOW_RES: return mkwvk::menu_shadow_res();
    case HOS_OPT_AUDIO_OUTPUT: return opts.audio_output;
    case HOS_OPT_RENDER_THREAD: return 0;   // (host/nvn_native.c's present poll: no render thread of the Vulkan back end's)
    case HOS_OPT_TRANSITION_AUTOSAVE: return mkwvk::menu_transition_autosave();
    case HOS_OPT_MOUSE_INVERT_X: return opts.mouse_invert_x;
    case HOS_OPT_VIBRATION: return opts.vibration;
    case HOS_OPT_VIBRATION_STATUS: return mkwvk::menu_vibration_status_option();
    case HOS_OPT_HUD_LAYOUT:
    case HOS_OPT_HUD_HEALTH:
    case HOS_OPT_HUD_BUTTONS:
    case HOS_OPT_HUD_MINIMAP: return mkwvk::menu_hud_option(id);   // (host/hos_wide_ui.c)
    case HOS_OPT_DS_HD_HAPTICS: return opts.ds_hd_haptics;
    case HOS_OPT_NATIVE_ZSTD: return native_zstd.load(std::memory_order_acquire);   // (host/hos_zstd.c)
    case HOS_OPT_SPRINT: return opts.sprint;
    case HOS_OPT_SPRINT_TOGGLE:   // (Sprint's Toggle: the Controls page's, which the host keeps with the bindings)
        return host && host->binding ? host->binding(HOS_BIND_SPRINT_TOGGLE, 0, 0) : 0;
    case HOS_OPT_PAD_SPEAKER_VOLUME: return opts.pad_speaker_volume;   // (the controller speaker: host/pad_speaker.c)
    case HOS_OPT_PAD_SPEAKER_SYNC: return opts.pad_speaker_sync;
    case HOS_OPT_PAD_SPEAKER_HEADPHONES: return opts.pad_speaker_headphones;
    case HOS_OPT_PAD_SPEAKER_HEADPHONE_VOLUME: return opts.pad_speaker_headphone_volume;
    default: return 0;
    }
}

void options_gpu(bool intel_integrated) { native_zstd.store(intel_integrated ? 2 : 1, std::memory_order_release); }

void options_set(int id, int value) { mkwvk::menu_option_set(id, value); }
int options_setting(int index, MkwVkSetting* out) { return mkwvk::menu_setting(index, out); }
int options_setting_set(const char* key, int value, MkwVkSetting* out) { return mkwvk::menu_setting_set(key, value, out); }

/// A game row's value (game/menu/rows.c), 0 when the game has no row with this id
static int game_value(int id) {
    const int* v = mkwvk::menu_game_value(id);
    return v ? *v : 0;
}

std::string options_summary() {
    static const char* const shadows[] = {"1600 (the game's)", "2200", "3072"};
    char res[40], b[400];
    const int scale = mkwvk::resolution_scale();
    if (mkwvk::resolution_auto() || !scale) snprintf(res, sizeof res, "Auto (the game's dynamic)");
    else snprintf(res, sizeof res, "%d%%", (scale + 50) / 100);
    const int shadow = std::clamp(mkwvk::menu_shadow_res(), 0, 2);
    snprintf(b, sizeof b,
             "Resolution %s, Shadow resolution %s, Field of view %d%%, Camera speed %d%%, Game speed %s, Text speed %d, "
             "Text size %d, Frame rate cap %d, Volume %d%%",
             res, shadows[shadow], game_value(HOS_OPT_FOV), opts.camera_speed, opts.realtime ? "Real time" : "Per frame",
             game_value(HOS_OPT_TEXT_SPEED), game_value(HOS_OPT_TEXT_SIZE), opts.fps_cap, opts.volume);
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

bool options_upscaler_off() { return opts.dlss == mkwvk::upscaler_rows::OFF; }

bool options_menu_open() { return mkwvk::menu_is_open(); }

void options_note_made_frames(int n) {
    if (n > 0) mkwvk::menu_note_frame(false, n);
}

bool options_framegen_env() {
    static const char* const e = getenv("RX_D3D12_XEFG");
    return e && *e;
}

void options_vsync_present(int row, const char* env, bool tearing, unsigned* sync, bool* tear) {
    if (env) row = !strcmp(env, "RX_VK_FIFO") ? 1 : 2;   // (RX_VK_FIFO: On; RX_VK_IMMEDIATE: Off)
    *sync = row == 1 ? 1u : 0u;
    *tear = row == 2 && tearing;
}

void options_vsync_now(bool tearing, unsigned* sync, bool* tear) {
    options_vsync_present(opts.vsync, mkwvk::display_vsync_env(), tearing, sync, tear);
}

bool options_xell() { return opts.xell != 0; }

int options_framegen() {
    if (options_framegen_env()) return std::clamp(atoi(getenv("RX_D3D12_XEFG")), 0, 3);
    const int v = opts.framegen;   // (0 Off, 1 Auto, 2 2x, 3 3x, ...: XeSS-FG makes a fixed number, Auto one)
    return v <= 0 ? 0 : std::clamp(v - 1, 1, 3);
}

}  // namespace d3d
