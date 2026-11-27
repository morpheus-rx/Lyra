// The Insert menu's frame and its settings. Drawn with Dear ImGui over the window's image at the last step of a present
// (menu_record; vk_imgui.h, in the game's style: vk_ui_theme.h), so it costs nothing while closed and it never touches the game's
// picture, nor what frame interpolation sees. The FPS counter and the start-up screen are drawn the same way. F1 always
// opens and closes it, Insert too by default; the game gets no keyboard or gamepad input while it is open.
// (longshot) Its body is the menu system mod's settings page (game/mods/menu, TypeScript, the Mods tab system mod's in its
// Mods slot), drawn with the mods' UI: this file draws no row. It keeps the frame (the dimmed game, the banner, the help
// box, the prompts) and gives the hosted tree its keys, the gamepad's (vk_menu_keys.h: the buttons the Switch's A and B are
// bound to confirm and go back) and the mouse's (UI's: vk_ui.cpp ui_tick; the window lets the mouse go while it is open: WM_APP + 8,
// host/display.c and host/posix/display_sdl.c). When the menu mod does not run, the engine's fallback page is hosted
// (longshot-game menu_fallback.rs). The renderer's own rows are its modules' (gpu/vk/menu/*.cpp), declared to the menu
// mod with their state, sets and presses (docs/dev/reference/settings-declarations.md).
// (longshot) The rows that take a restart (Row::restart): closing the menu asks whether to restart now while one is not the
// value the game started with (menu_restart.h, the menu mod's "@ask"): Later keeps the saved settings for the next start and
// is not asked again until they change; Restart now saves and closes the window as the player would, and the game starts
// again (WM_APP + 9: host/hos_relaunch.c).
#include <atomic>
#include <chrono>
#include <cmath>
#include <cerrno>
#include <utility>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <deque>
#include <array>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <system_error>
#include <vector>

#include "vk_paths.h"
#include "vk_menu.h"
#include "menu/settings_apply.h"   // (#2434 f: the modules' appliers, run by menu_settings_apply)
#include "../../host/hos_atomic_file.h"
#include "vk_menu_hit.h"
#include "vk_fps.h"    // (the FPS counter's levels and numbers)
#include "vk_draw.h"   // (pipeline_cache_save: Restart now keeps what was built)
#include "vk_texture.h"   // (the FPS counter's Dev level: texture_count, texture_bytes, texture_stats)
#include "../../game/game.h"   // (the game's: the Debug tab's inventory items, GAME_CHEAT_ITEMS)
#include "vk_progress.h"   // (StartupView, version_text: the start-up screen)
#include "vk_imgui.h"   // (the renderer's side of the overlay: begin, fonts, logo, record)
#include "ui_draw.h"   // ((longshot) MKW_UI_OUT_*: what the hosted page asks
#include "vk_ui.h"     // ((longshot) UI, the mods' UI in Rust: under the menu)
#include "vk_effects.h"   // (the mods' screen effects: a mod's page lists them, each with the player's switch)
#include "vk_ui_theme.h"
#include "vk_menu_keys.h"   // (which gamepad buttons confirm and go back: those A and B are bound to)         // (how it looks: Dear ImGui, vk_imgui.h)
#include "vk_dlss.h"
#include "vk_framegen.h"   // (Frame generation by: who makes the frames now, framegen_maker)
#include "vk_bug_report.h"   // (the Gameplay tab's Bug report: what it writes, and how)
#include "../../host/hos_wide_size.h"   // (the widescreen picture's size, as host/hos_main.c works it out)
#include "../../host/audio_output_devices.h"
#include "monitor_choice.h"
#include "menu/controller.h"   // (the host's report of what plays the controller, which Test vibration shows: #1633)
#include "vk_fsr3.h"      // (the Upscaler row: whether AMD FSR 3.1 runs on this GPU)
#include "vk_fsr3fi.h"    // (the Frame generation row: whether FSR 3.1 makes the frame)
#include "vk_fsr4.h"
#include "vk_xess.h"
#include "vk_temporal.h"
#include "upscale_route.h"   // (the FPS counter footer's record of the gameplay upscale as drawn)
#include "vk_reflex.h"
#include "vk_antilag.h"
#include "upscaler_rows.h"
#include "menu_module.h"   // (#1633: the model, the rows modules describe and the order of every row)
#include "menu/audio.h"   // (the Audio module's, still used here: the options file's lines, set_row, the test's meter)
#include "menu/display.h"   // (the display module's, still used here: the options file's lines, the screen followed)
#include "menu/preset.h"   // (the Quality preset module's, still used here: Auto at the start, its tuning, set_row)
#include "menu/output.h"   // (the output module's, still used here: the options file, the bug report, the pipeline share)
#include "menu/upscaler.h"   // (the upscaler module's, still used here: the pipeline share's line, the bug report)
#include "menu/bindings.h"   // (the Controls page's module, still used here: the grid, the options file, menu_tick)
#include "menu/sprint.h"   // (the Sprint module's, still used here: the Controls page's Reset lays Sprint out again)
#include "menu/pipeline_list.h"   // (Save my pipeline list's, still used here: its worker finished, its line measured)
#include "menu/nfc.h"   // (the NFC module's, still used here: its tags listed when the menu opens, a scan followed)
#include "menu/framegen.h"   // (the frame generation module's, still used here: the pipeline share's line, set_row, row_fixed)
#include "menu/reshade.h"
#include "reshade/fx_runtime.h"   // (reshade::set_split: HOS_OPT_RESHADE_SPLIT)
#include "auto_settings.h"
#include "menu_restart.h"
#include "threaded_rendering.h"   // (the Threaded rendering row's rule, and the one gate over its Auto)
#include "vk_menu_i18n.h"
#include "display_modes.h"   // (the Aspect ratio and Output resolution rows: the screen's sizes and their shapes)
#ifndef LONGSHOT_ENV_H   // (env_on: the switches' one rule)
#include "longshot_env.h"
#endif
#include "pipeline_share.h"   // (Save my pipeline list: the zip for issue 14)
#ifndef _WIN32   // (Save my pipeline list: the desktop's programs. On Windows, shell32 and ole32 are loaded when it is used)
#include <fcntl.h>
#include <spawn.h>
#include <csignal>
#include <cerrno>
#include <pthread.h>
#include <sys/stat.h>   // (save: the options file's mode)
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>
extern char** environ;
#endif
#include "vk_work.h"   // (after the others: counts the commands that do GPU work, for full_barrier)
const char* mkwvk_version();   // (vk_version.cpp: the one renderer file builder/crates/build-compile gives the version to)
#ifndef LONGSHOT_VERSION   // (a test or a screenshot fixture that compiles this file may give its own)
#define LONGSHOT_VERSION mkwvk_version()
#endif

namespace mkwvk {
namespace i18n {
const char* engine(const char* english) {
    if (!english || !host || host->version < 65 || !host->engine_text) return english;   // (version 65's member)
    const char* t = host->engine_text(lang_code(), english);
    return t ? t : english;
}
}  // namespace i18n
int64_t slot_wait_ns();   // (vk_replay.cpp: the replay's waits for a recording slot so far, the FPS counter's Dev line)
int display_refresh_mhz();   // (vk_main.cpp: the window's display, asked once a second at most: the FPS counter's V-Sync target)
HWND app_window();
extern std::atomic<bool> present_native_pq;   // (vk_replay.cpp: the presented picture is Native HDR, bypassing the SDR CRT filters)

Options opts;

namespace {
enum MenuTab {
    TAB_GRAPHICS = 0,
    TAB_AUDIO = 1,
    TAB_GAMEPLAY = 2,
    TAB_CONTROLS = 3,
    TAB_NFC = 4,     // (longshot: the player's NFC tags, held to the game's reader: host/nn_nfp.c)
    TAB_MODS = 5,    // (the Mods tab: the mods-tab system mod's, in the menu mod's mods slot)
    TAB_DEBUG = 6,   // (the game's debug tools, a tab of their own)
    TAB_COUNT = 7,
    TAB_MOTION = TAB_COUNT,   // (longshot: not a tab of the strip, the Motion page that the Controls tab's Motion row
                              // opens: one past the strip's tabs, so a tab added before TAB_COUNT moves it along)
    TAB_SPEAKER = TAB_MOTION + 1,   // (longshot: not a tab either, the Controller speaker page, from the Audio tab)
    TAB_FPS_DEV = TAB_SPEAKER + 1,   // (longshot: not a tab either, the FPS counter's Dev lines page, from the Gameplay tab)
    TAB_RECORDINGS = TAB_FPS_DEV + 1,   // (longshot: nor this, the input recordings to play, from the Debug tab: menu/input_recording.cpp)
    TAB_SIM_TURF = TAB_RECORDINGS + 1,   // (the Simulated turf page, opened by the Graphics tab's row)
    TAB_PAGE = TAB_SIM_TURF + 1   // (longshot: the Controls page's rows, above its grid; no tab shows them)
};

struct Row {
    MenuTab tab;
    const char* name;
    int* value;
    int lo, hi, step;
    const char* (*text)(int v);
    const char* help;   // (shown under the list while the row is selected: what the row is, the same whatever its value)
    // (a line about the value chosen, under the help, or nullptr: hint(v, -1) is the one to show now for v, hint(v, 0),
    // hint(v, 1), ... every one v can have (those that depend on the other rows or on the GPU), until nullptr, so the
    // menu keeps the height of the tallest: measure_help)
    const char* (*hint)(int v, int variant) = nullptr;
    bool restart = false;   // (read once, at the start: a change applies after a restart)
    bool preset_exempt = false;   // (a change here leaves the Quality preset alone: every row apply_preset does not set,
                                  // tests/test_preset_exempt.py)
    bool heading = false;     // (a section's title on its tab, not a row: the selection steps over it)
    const menu::Setting* setting = nullptr;   // (#1633: a row a module describes (menu_model.h): its hooks; nullptr for this
                                              // file's own rows)
};
/// HDR: on, when the swapchain stayed SDR, why (dev.hdr_sdr_why, vk_main.cpp create_swapchain). Variants: each reason
const char* hn_hdr(int v, int variant) {
    static const char* const t[] = {
        "The picture stays SDR: the graphics driver offers no HDR output (no VK_EXT_swapchain_colorspace).",
        "The picture stays SDR: HDR is off for this display in Windows' display settings.",
        ("The picture stays SDR: Windows has HDR on, but the graphics driver offers the game no HDR output. Reinstall the "
         "driver with a clean install, then restart the PC (longshot.magicbean.dev/help)."),
        "The picture stays SDR: the display offers no HDR output. Is HDR on in the display settings?"};
    const int reasons = hdr_sdr_count - 1;   // (every HdrSdrWhy but hdr_sdr_none)
    static_assert(sizeof t / sizeof *t == hdr_sdr_count - 1, "hn_hdr: a line for each HdrSdrWhy but hdr_sdr_none");
    if (variant >= 0) return variant < reasons ? t[variant] : nullptr;
    return v && dev.hdr_sdr_why != hdr_sdr_none ? t[std::clamp((int)dev.hdr_sdr_why, 1, reasons) - 1] : nullptr;
}
// (longshot) Motion controls: the choice, and whether a connected controller has a gyroscope (host/pad_sdl.c). Either can be
// chosen whatever is connected: a pad plugged in later is read when it comes
const char* tx_gyro(int v) {
    const int status = host && host->gyro_status ? host->gyro_status() : -1;
    if (status == 2) return v ? "On (gyro found)" : "Off (gyro found)";
    if (status == 1) return v ? "On (no gyro on this pad)" : "Off (no gyro on this pad)";
    if (status == 0) return v ? "On (no controller)" : "Off (no controller)";
    return v ? "On" : "Off";
}
// (the game's picture and the window it is shown in, as the last present had them: menu_note_present_sizes)
std::atomic<uint64_t> present_sizes{0};
bool filter_needed() {
    const uint64_t v = present_sizes.load(std::memory_order_relaxed);
    return upscaler_rows::filter_needed((unsigned)(v >> 48), (unsigned)(v >> 32) & 0xffff, (unsigned)(v >> 16) & 0xffff,
                                        (unsigned)v & 0xffff);
}
const char* tx_upscale(int v) {
    static const char* t[] = {"Off", "Catmull-Rom", "Lanczos"};
    if ((unsigned)v >= sizeof t / sizeof t[0]) return t[0];   // (a setting past the row: the label, not the next bytes)
    return t[v];
}
// The Upscaler (opts.dlss): what scales the 3D up to the output. DLSS and DLAA only where dlss_why() lets them run, FSR 3.1
// only where vk_fsr3.cpp says it does, FSR 4 and its native AA only where fsr4_why() does, Intel XeSS and its Native AA only
// where xess_why() does, Off (no upscaler: vk_temporal.cpp temporal_off) everywhere; the menu shows (and steps from) what runs,
// and keeps the saved choice for a PC where it can
namespace ur = upscaler_rows;
} // namespace   // (#1633: asked by the modules too, menu_module.h's "what modules ask the renderer")
/// One bit per upscaler that runs here (upscaler_rows.h bit). Each backend caches its own answer, so this costs nothing
unsigned upscalers_available() {
    return ur::bit(ur::GAME) | ur::bit(ur::OFF) | ur::dlss_bits(dlss_why() == DLSS_OK) |
           (fsr3::supported() ? ur::bit(ur::FSR3) : 0u) | ur::fsr4_bits(fsr4_why() == FSR_OK) |
           ur::xess_bits(xess_why() == XESS_OK);
}
/// (FSR 3.1 has inputs of its own; DLSS, FSR 4 and XeSS run on the frame chain they share, temporal_mode; Off is neither)
int upscaler() { return fsr3_wanted() ? (int)ur::FSR3 : temporal_off() ? (int)ur::OFF : temporal_mode(); }
namespace {   // (#1633: the anonymous namespace again, after what the modules ask)
/// Why DLSS and DLAA do not run here (vk_dlss.h DlssWhy), for the Upscaler row and Frame generation by; nullptr for DLSS_OK
const char* dlss_why_text(int why) {
    static const char* const t[DLSS_WHY_COUNT] = {
        nullptr,
        "DLSS and DLAA: not in this build (built without NVIDIA's DLSS SDK, see the readme).",
        "DLSS and DLAA: off for this run (RX_VK_DLSS=0).",
        "DLSS and DLAA: need an NVIDIA RTX GPU.",
        "DLSS and DLAA: need a newer NVIDIA driver.",
        "DLSS and DLAA: DLSS's runtime was not found (the game folder's ngx folder, see the readme).",
        "DLSS and DLAA: NVIDIA's NGX on Linux loads DLSS's runtime only from a folder named in ASCII (see the readme).",
    };
    return why > 0 && why < DLSS_WHY_COUNT ? t[why] : nullptr;
}
constexpr const char* kMicLevelHelp =
    "Shows microphone signal strength, not note recognition.\n\n"
    "- First percentage: incoming peak before gain.\n"
    "- Second percentage: peak after Microphone gain, also shown by the bar.\n\n"
    "At 100% gain they match. Increasing gain also raises noise and can clip the signal.";
namespace dm = display_modes;
/// (#2434 f) The Output resolution's live preview under way: the game asked the renderer for it (MkwVkRenderer.
/// output_preview) and has not answered or seen it end. The rows that change the output's shape or the preview's path
/// wait for it (row_fixed)
bool preview_busy() { return output_preview_seconds() != 0; }
/// A row with nothing else to choose here: shown without its arrows, Left and Right leave it (and the saved value) alone
bool module_locked(const int* value);   // (#1633: a module's row with this value, locked by its own locked(): below)
bool preview_locked(const int* value);
/// (#2434 f) A value the renderer holds now apart from any row's lock: the output's shape and the preview's path while a
/// preview is under way, the window filter where nothing is scaled, Frame generation by with nothing to choose. The
/// appliers ask it (menu_value_held), each with its module's own lock besides (take_setting)
bool held_now(const int* value) {
    if (preview_busy() && (value == &opts.output_res || value == &opts.ultrawide || value == &opts.handheld ||
                           value == &opts.preset || value == &opts.vsync || value == &opts.framegen || value == &opts.hdr ||
                           value == &opts.reflex || value == &opts.dlss)) return true;
    return (value == &opts.upscale && !filter_needed()) ||
           (value == &opts.framegen_by && framegen_by_fixed());   // (its line says why)
}
bool row_fixed(const int* value) {
    // Output and the settings that can change its shape or invalidate the preview path wait for the trial.
    if (held_now(value) || (preview_busy() && preview_locked(value))) return true;
    return module_locked(value);
}
// (longshot) Walk mode: how the Walk key (the Controls page) makes Link walk with the movement keys (host/nn_hid.c walk_held)
// (longshot) Menu size: how large the overlays are drawn (vk_ui_theme.h unit), Medium unless the player chooses Small or Large. It
// was Auto by default, Large in fullscreen at 1080 lines and up while a controller opened the menu: the menu changed size with
// the input that opened it, and the version in its banner no longer fitted. An options file's menu_size=0 (that Auto): Medium
constexpr float kVersionMinPt = 10;   // (the banner's version at Small and Medium: shrunk to fit, no smaller than this, in points)
bool pad_last = false;   // (a controller was the menu's last input: its buttons in the prompts)
int pad_confirm = 0, pad_back = 1;   // (the face buttons that confirm and go back, HOS_PAD_*: menu_keys::confirm_back, each tick)
int pad_paste = 3;   // (longshot: the one that pastes into a text field while it has the keyboard: menu_keys::paste)
std::string gpu_saved_card;           // (the GPU device row's card as the options file saved it, gpu_device_id=: gpu_choice.h)
bool gpu_card_missing = false;        // (that card is not among this run's GPUs: menu_set_gpu_count)
/// (longshot) Who made the made frames lately (vk_framegen.cpp framegen_maker), with Frame generation on; nullptr: none made.
/// One name each, "<engine> FG", on the Frame generation by row and the FPS counter alike; "DLSS FG paused" where DLSS FG
/// showed the game's frames alone (the game's own menus: vk_dlss.cpp dlss_fg_holds)
const char* framegen_maker_name() {
    if (opts.framegen < 1) return nullptr;
    switch (framegen_maker()) {
    case FgMaker::Dlss: return "DLSS FG";
    case FgMaker::Fsr3: return "FSR 3.1 FG";
    case FgMaker::BuiltIn: return "Built-in FG";
    case FgMaker::DlssPaused: return "DLSS FG paused";
    default: return nullptr;
    }
}
/// (the environment's switch for this run, over the row: menu_vsync)
const char* vsync_env() {
    if (env_on("RX_VK_FIFO")) return "RX_VK_FIFO";
    if (env_on("RX_VK_IMMEDIATE")) return "RX_VK_IMMEDIATE";
    return nullptr;
}

// ---- (longshot) text fields: rows whose value is typed (MkwVkHost.take_text: WM_CHAR on Windows, SDL's text input on Linux;
// RX_VK_MENU_SCRIPT's TYPE). A field holds printable ASCII alone, as the menu's glyphs are baked for it (vk_imgui.cpp
// bake_some): full-width digits and x are folded to ASCII, other characters are left out, and allow() can take fewer.
// While editing (menu_tick), keys type into the field only: Left, Right, Home and End move the caret, Backspace and
// Delete remove a character, Ctrl+V and Shift+Insert paste the clipboard's first line (the host does: take_text), Enter sets
// the text (the field's apply, which can refuse it and say why), Esc puts the text back as it was. A controller's confirm and
// back are Enter and Esc, its D-pad moves the caret and cycles characters, its shoulders add and remove a character,
// its paste button (menu_keys::paste) pastes; a click elsewhere is Enter, a right click Esc; closing the menu is Esc too ----
struct TextField {
    char text[64];                     // (NUL-terminated)
    int len = 0, caret = 0;            // (in bytes, a character each: ASCII)
    int max = 63;                      // (the most it holds, below sizeof text)
    bool (*allow)(char c) = nullptr;   // (of the printable ASCII, what it takes; nullptr all of it)
    const char* (*pad_chars)(const TextField&) = nullptr;   // (characters offered at the caret, in cycling order)
};
enum { kTextGoOn, kTextDone, kTextCancel };
/// One input to a field: a character typed (a Unicode code point) or HOS_TEXT_KEY | an editing key (vk_api.h). The text and its
/// caret changed; kTextDone for Enter, kTextCancel for Esc, else kTextGoOn
int text_edit(TextField& f, uint32_t in) {
    f.len = std::clamp(f.len, 0, (int)sizeof f.text - 1), f.caret = std::clamp(f.caret, 0, f.len);
    if (in & HOS_TEXT_KEY) {
        switch (in & ~(uint32_t)HOS_TEXT_KEY) {
        case VK_RETURN: return kTextDone;
        case VK_ESCAPE: return kTextCancel;
        case VK_LEFT: f.caret = std::max(f.caret - 1, 0); break;
        case VK_RIGHT: f.caret = std::min(f.caret + 1, f.len); break;
        case VK_HOME: f.caret = 0; break;
        case VK_END: f.caret = f.len; break;
        case VK_BACK:
            if (f.caret > 0) memmove(f.text + f.caret - 1, f.text + f.caret, (size_t)(f.len - f.caret + 1)), f.caret--, f.len--;
            break;
        case VK_DELETE:
            if (f.caret < f.len) memmove(f.text + f.caret, f.text + f.caret + 1, (size_t)(f.len - f.caret)), f.len--;
            break;
        case VK_UP:
        case VK_DOWN:
        case VK_INSERT: {
            if (!f.pad_chars) break;
            const char* chars = f.pad_chars(f);
            const int n = (int)strlen(chars), key = (int)(in & ~(uint32_t)HOS_TEXT_KEY);
            if (!n) break;
            const char c = f.caret < f.len ? f.text[f.caret] : 0;
            const char* at = c ? strchr(chars, c == 'X' ? 'x' : c) : nullptr;
            const int next = key == VK_INSERT ? 0 : at ? ((int)(at - chars) + (key == VK_UP ? 1 : n - 1)) % n
                                                                      : key == VK_UP ? 0 : n - 1;
            if (key == VK_INSERT || f.caret == f.len) {
                const int caret = f.caret;
                text_edit(f, (uint32_t)chars[next]);
                f.caret = caret;   // (the new character is the one to cycle)
            } else if (!f.allow || f.allow(chars[next])) f.text[f.caret] = chars[next];
            break;
        }
        }
        return kTextGoOn;
    }
    if (in >= 0xff10 && in <= 0xff19) in = '0' + in - 0xff10;
    else if (in == 0xff58) in = 'x';
    if (in < 0x20 || in > 0x7e || f.len >= std::min(f.max, (int)sizeof f.text - 1) || (f.allow && !f.allow((char)in)))
        return kTextGoOn;   // (not printable ASCII, not this field's, or no room: left out)
    memmove(f.text + f.caret + 1, f.text + f.caret, (size_t)(f.len - f.caret + 1));
    f.text[f.caret++] = (char)in;
    f.len++;
    return kTextGoOn;
}
/// A field's text set whole, cut to what it holds, the caret at its end
void text_set(TextField& f, const char* t) {
    snprintf(f.text, sizeof f.text, "%.*s", std::clamp(f.max, 0, (int)sizeof f.text - 1), t ? t : "");
    f.len = f.caret = (int)strlen(f.text);
}

// (#1633) This file's own rows: the core module's (MENU_MODULE(core) below). The menu draws `rows`, these and the rows
// modules describe, in the order the model works out
namespace core {
// (#1633: every other row is a module's, gpu/vk/menu/. What is left here is the core's section headings and the ImGui menu's
// custom section: the rows it draws and presses with its own code until the panels' rework (bespoke_row: the model has them
// as Custom, their label a fallback for another presenter): Custom output size's text field, the Controls row's bindings
// grid, and the Debug tools' panel)
Row rows[] = {
    // Graphics, in sections: a heading row is a section's title (draw_options draws it, the selection steps over it). The
    // Quality preset first, as it sets rows in every section. (Reflex, Anti-Lag 2, the Upscaler and the DLSS model only where
    // they run here; HDR's paper white and peak brightness only with HDR on: row_shown)
    // (the picture's way, top to bottom: the output's size, what fills it from the 3D, the 3D's size, its sharpening; then
    // the frames, and the window it is shown in)
    {TAB_GRAPHICS, "Resolution and upscaling", nullptr, 0, 0, 0, nullptr, nullptr, nullptr, false, true, true},
    {TAB_GRAPHICS, "Custom output size", nullptr, 0, 0, 0, nullptr,   // (longshot: a text field, field_rows)
     "An Output resolution of your own, typed as width x height: your monitor's size, such as 3440x1440, 2560x1080 or "
     "2560x1600. Each side is rounded down to a multiple of 8; a size the Output resolution offers is chosen there. Empty: "
     "none. Docked only. Applies after a restart."},
    // (the output's rows: gpu/vk/menu/output.cpp's, Aspect ratio and Output resolution before Custom output size, Profile after)
    {TAB_GRAPHICS, "Screen", nullptr, 0, 0, 0, nullptr, nullptr, nullptr, false, true, true},
    // (its rows: gpu/vk/menu/display.cpp, crt.cpp and widescreen.cpp)
    // (the HDR section: gpu/vk/menu/hdr.cpp, after Screen)
    // (the GPU and memory section: gpu/vk/menu/gpu.cpp, last. No Mesh shaders row: changing it translated every shader
    // again at the next start, for nothing a player gains. A launch switch now, RX_VK_MESH_SHADERS: gpu/vk/mesh_mode.h)

    // Audio

    // Gameplay

    // Controls (17 rows; Motion opens the 6 TAB_MOTION rows, Controls its page with the 2 TAB_PAGE rows)
    // (with Mouse camera on Native the game's own camera inversion, which turns the right stick around, never reaches
    // the mouse: this row is how its left and right are swapped, in both modes. No line about which way the camera
    // then turns: As the stick turns it as the game turns it for the right stick, which need not be Native's way)
    // (the Controls page's own rows, above its grid: gpu/vk/menu/bindings.cpp's, Layout preset and Button prompts)
    {TAB_CONTROLS, "Controls", nullptr, 0, 0, 0, nullptr,   // (longshot: opens its page)
     "The layout preset, the button prompts, and which gamepad button and which keys press each of the Switch's "
     "buttons."},
    {TAB_DEBUG, "Developer", nullptr, 0, 0, 0, nullptr, nullptr, nullptr, false, true, true},
    // (its rows: gpu/vk/menu/pipeline_list.cpp's Save my pipeline list first, then the features' (framegen.cpp's Frame pacing,
    // threads.cpp, replay_cache.cpp, gpu.cpp's Robust buffers and ASTC as RGBA8, intel.cpp), laptop.cpp's last)
    // (the Gameplay tab's last rows: Bug report, gpu/vk/menu/bug_report.cpp; Restart and Quit, session.cpp)
};
} // namespace core
constexpr int kCoreRows = sizeof core::rows / sizeof core::rows[0];

// ---- (#1633) the rows as drawn: this file's and the modules', through the model (menu_model.h) ----
// rows[i] is core::rows[i] for i < kCoreRows (the same index, so the table's indices stay what they were), then the rows
// modules describe. Each tab's order is the model's (row_order); nothing else changes for this file's rows. Built the first
// time anything asks, never while the DLL starts: a module in another file registers then, in an order nothing promises.
// tests/test_menu_rows_model.py checks it.
const char* (ini_key)(const Row& r);   // (spelled apart from its definition: the checks cut that by its text)
/// The model's page for each MenuTab: the strip's tabs, then the pages a row opens
const char* const kTabIds[TAB_PAGE + 1] = {"graphics", "audio",  "gameplay",    "controls",     "nfc",
                                           "mods",     "debug",  "motion",      "controller_speaker", "fps_details",
                                           "recordings", "sim_turf_settings", "controls_page"};
const char* const kTabLabels[TAB_PAGE + 1] = {"Graphics", "Audio", "Gameplay", "Controls",            "NFC",
                                              "Mods",     "Debug", "Motion",   "Controller speaker",  "FPS counter details",
                                              "Play recording", "Simulated turf", "Controls"};
int page_tab(const char* id);   // (a page's MenuTab by its id: below)
// (rows modules describe, headings included; past it a row is left out, and logged. Every row is a module's: 110 of them
// when the last moved, so room to grow; tests/test_menu_module_slots.py keeps the menu within it)
constexpr int kModuleRowsMax = 256;
constexpr int kMaxRows = kCoreRows + kModuleRowsMax;
std::unordered_map<std::string, int>& core_headings() {   // (a heading row's section id: its index)
    static std::unordered_map<std::string, int> m;
    return m;
}
/// The core's sections, by their heading: ids modules place theirs by, as by a module's (menu_module.h names them)
const char* const kCoreSections[][2] = {{"Resolution and upscaling", "resolution"}, {"Screen", "screen"}, {"Developer", "developer"}};
/// A core row's key in the model: its ini key for a row with a value, a heading's section id, "@" and its name for the rest
const char* core_key(const Row& r) {
    if (r.heading)
        for (const auto& s : kCoreSections)
            if (!strcmp(r.name, s[0])) return s[1];
    static std::deque<std::string> keys;   // (a deque: the keys handed out stay where they are)
    keys.push_back(r.value ? std::string(ini_key(r)) : "@" + std::string(r.name));
    return keys.back().c_str();
}
/// (rows the declarations give kinds of their own: Custom output size's text field (field_rows), the Controls row's
/// bindings grid (its page's BINDINGs). Custom to the model)
bool bespoke_row(const Row& r) {
    return !r.value && (!strcmp(r.name, "Custom output size") || (r.tab == TAB_CONTROLS && !strcmp(r.name, "Controls")));
}
MENU_MODULE(core) {
    core_headings().clear();
    for (int t = 0; t <= TAB_PAGE; t++) {
        menu::PageBuilder b = t < TAB_COUNT ? menu::tab(kTabIds[t], kTabLabels[t], menu::order((t + 1) * 100))
                                            : menu::page(kTabIds[t], kTabLabels[t]);
        for (int i = 0; i < kCoreRows; i++) {
            const Row& r = core::rows[i];
            if (r.tab != t) continue;
            if (r.heading) {
                const char* id = core_key(r);
                core_headings()[id] = i;
                b.heading(id, r.name);
                continue;
            }
            menu::Setting st;
            st.key = core_key(r);
            st.label = r.name;
            st.help = r.help;
            st.kind = r.value ? menu::Kind::Choice : bespoke_row(r) ? menu::Kind::Custom : menu::Kind::Action;
            st.value = r.value;
            st.lo = r.lo, st.hi = r.hi, st.step = r.step;
            st.restart = r.restart;
            st.preset_exempt = r.preset_exempt;
            st.tag = &r;
            b.row(std::move(st));
        }
    }
}
// (a module's row: its text and hint as this file's rows have them, function pointers, one pair a slot)
const menu::Setting* module_settings[kModuleRowsMax];
const char* module_text(int slot, int v) {
    const menu::Setting& s = *module_settings[slot];
    // (a few at once: a caller may hold the lo and the hi ends' texts. Each thread its own: the menu's drawing and the
    // control bridge's thread, bridge_fill, both ask)
    static thread_local std::string said[kModuleRowsMax][4];
    static thread_local int next[kModuleRowsMax];
    if (!s.text && !s.choices.empty()) return s.choices[std::clamp(v - s.lo, 0, (int)s.choices.size() - 1)];
    if (!s.text && s.kind == menu::Kind::Toggle) return v ? "On" : "Off";
    std::string& out = said[slot][next[slot]++ & 3];
    out = s.text ? s.text(v) : std::to_string(v);
    return out.c_str();
}
const char* module_hint(int slot, int v, int variant) {
    const menu::Setting& s = *module_settings[slot];
    return s.hint ? s.hint(v, variant) : nullptr;
}
template <int I> const char* module_text_at(int v) { return module_text(I, v); }
template <int I> const char* module_hint_at(int v, int variant) { return module_hint(I, v, variant); }
template <int... I> constexpr auto module_texts(std::integer_sequence<int, I...>) {
    return std::array<const char* (*)(int), sizeof...(I)>{module_text_at<I>...};
}
template <int... I> constexpr auto module_hints(std::integer_sequence<int, I...>) {
    return std::array<const char* (*)(int, int), sizeof...(I)>{module_hint_at<I>...};
}
std::vector<int>* tab_orders() {
    static std::vector<int> order[TAB_PAGE + 1];
    return order;
}
std::vector<Row>& row_table() {
    static std::vector<Row> table;
    static std::once_flag once;
    std::call_once(once, [] {
        static constexpr auto texts = module_texts(std::make_integer_sequence<int, kModuleRowsMax>{});
        static constexpr auto hints = module_hints(std::make_integer_sequence<int, kModuleRowsMax>{});
        menu::set_log([](const char* line) { logf("menu: %s", line); });
        menu::build();
        table.reserve(kMaxRows);
        table.assign(std::begin(core::rows), std::end(core::rows));
        int slots = 0;
        for (int t = 0; t <= TAB_PAGE; t++) {
            std::vector<int>& order = tab_orders()[t];
            for (const menu::LayoutItem& it : menu::layout(kTabIds[t])) {
                const Row* own = it.setting ? (const Row*)it.setting->tag : nullptr;
                if (own >= core::rows && own < core::rows + kCoreRows) {
                    order.push_back((int)(own - core::rows));
                    continue;
                }
                if (it.heading) {
                    const auto found = core_headings().find(it.key);
                    if (found != core_headings().end()) {
                        order.push_back(found->second);
                        continue;
                    }
                }
                if (it.heading && !it.label) continue;   // (a section with no title)
                const menu::Setting* st = it.setting;
                // (a line is declared as a LINE: the menu mod draws its text, and a meter (lo < hi) as a bar)
                if (st && st->kind != menu::Kind::Choice && st->kind != menu::Kind::Toggle && st->kind != menu::Kind::Slider &&
                    st->kind != menu::Kind::Action && st->kind != menu::Kind::Line &&
                    !(st->kind == menu::Kind::Page && page_tab(st->opens) > TAB_COUNT - 1)) {
                    logf("menu: %s: a %s row, which the Insert menu doesn't draw yet: left out", it.key ? it.key : "(no key)",
                         st->kind == menu::Kind::Page ? "page (one the menu has no tab for)" : "custom");
                    continue;
                }
                if (slots == kModuleRowsMax || (int)table.size() == kMaxRows) {   // (a heading takes a row, not a slot)
                    logf("menu: %s: more than %d rows from modules: left out", it.key ? it.key : "(no key)", kModuleRowsMax);
                    continue;
                }
                Row r{(MenuTab)t, it.label, nullptr, 0, 0, 0, nullptr, nullptr};
                if (it.heading) {
                    r.heading = true;
                } else {
                    module_settings[slots] = st;
                    r.value = st->value;
                    r.lo = st->lo, r.hi = st->hi, r.step = st->step;
                    r.text = texts[slots];
                    r.help = st->help;
                    r.hint = st->hint ? hints[slots] : nullptr;
                    r.restart = st->restart;
                    r.preset_exempt = st->preset_exempt;
                    r.setting = st;
                    slots++;
                }
                order.push_back((int)table.size());
                table.push_back(r);
            }
            // (this file's rows keep their own order: only a place() could move them, and none does)
            int last = -1;
            for (int i : order)
                if (i < kCoreRows) {
                    if (i < last) logf("menu: %s: this file's rows out of their order (%s after %s)", kTabIds[t],
                                       core::rows[i].name, core::rows[last].name);
                    last = i;
                }
        }
    });
    return table;
}
/// The MenuTab of a page by its id (kTabIds), -1 none
int page_tab(const char* id) {
    for (int t = 0; id && t <= TAB_PAGE; t++)
        if (!strcmp(kTabIds[t], id)) return t;
    return -1;
}
/// A module's row with this value, locked now by its own locked() (row_fixed asks: its cases are by value)
bool module_locked(const int* value) {
    if (!value) return false;
    for (const Row& r : row_table())
        if (r.setting && r.value == value && r.setting->locked && r.setting->locked()) return true;
    return false;
}
bool preview_locked(const int* value) {
    if (!value) return false;
    for (const Row& r : row_table())
        if (r.setting && r.value == value && r.setting->key && !strcmp(r.setting->key, "frame_generation_multiplier")) return true;
    return false;
}
/// The rows of a tab (or a page a row opens), in order: their indices in rows
const std::vector<int>& row_order(int t) {
    row_table();
    return tab_orders()[t];
}
/// rows: this file's rows and the modules', as an array (rows[i], for (const Row& r : rows), std::size(rows))
struct RowTable {
    Row& operator[](int i) const { return row_table()[(size_t)i]; }
    Row* begin() const { return row_table().data(); }
    Row* end() const { return row_table().data() + row_table().size(); }
    size_t size() const { return row_table().size(); }
};
RowTable rows;
// ---- end of the rows as drawn ----
std::atomic<bool> transition_autosave_enabled{true};
void sync_transition_autosave() {
    transition_autosave_enabled.store(opts.transition_autosave != 0, std::memory_order_relaxed);
}
int ultrawide_read = 1;   // (ultrawide= as read: the Aspect ratio the Output resolution read with)
/// (longshot) The Aspect ratio and Output resolution rows' ends from the screen's sizes and the player's own (known once the
/// options and HOS_OUTPUT_RES are read), and the Aspect ratio of the size chosen: a size of a shape of its own is that shape,
/// a 16:9 one is the monitor's shape or 16:9, as ultrawide= says (menu_init, before restart_init: what the run starts with)
void outputs_sync() {
    const std::vector<dm::Shape> shapes = output_shapes();
    for (Row& r : rows) {
        if (r.value == &opts.output_res) r.hi = last_choice();
        if (r.value == &opts.ultrawide) r.hi = aspect_last();
    }
    ultrawide_read = std::clamp(opts.ultrawide, 0, 1);
    opts.ultrawide = aspect_started = aspect_of_choice(opts.output_res, ultrawide_read);
    output_started = opts.output_res;
    std::string list;
    for (const dm::Shape& s : shapes) list += (list.empty() ? "" : ", ") + s.name;
    logf("vk: the Output resolution's sizes: %d (%s, with the common sizes of their shapes, and the game's own)%s; shapes %s",
         custom_index(), getenv("HOS_DISPLAY_MODES") ? "HOS_DISPLAY_MODES" : "the screen's modes",
         custom_output.w ? ", and one of the player's own" : "", list.c_str());
}


// ---- the rows that take a restart: their values at the start (menu_init, the GPU's at menu_set_gpu_count) ----
namespace mr = menu_restart;
mr::State restart_state;
int mods_slot = -1;   // (hookshot: the Mods tab's slot in restart_state: its order and switches)
int restart_slot[kMaxRows];          // (a row's slot in restart_state, -1 none)
const char* restart_names[mr::kMax];
/// (longshot) A row's value as a restart compares it: the Output resolution's size itself, so another size of the player's own
/// (Custom output size), on the same choice, is a change too. Mono and Stereo share a channel layout and change live.
int row_restart_value(const Row& r) {
    if (r.setting && r.setting->restart_value) return r.setting->restart_value(*r.value);   // (#1633: a module's row's own)
    if (r.value != &opts.output_res) return *r.value;
    const Out o = output_at(*r.value);
    return (int)(o.w << 16 | o.h);
}
void restart_init() {
    static bool done = false;
    if (done) return;
    done = true;
    opts.game_lang = i18n::game_lang_index();   // (language.txt's, the language the game started in)
    for (int i = 0; i < (int)std::size(rows); i++) {
        restart_slot[i] = rows[i].restart && rows[i].value ? restart_state.add(row_restart_value(rows[i])) : -1;
        if (restart_slot[i] >= 0) restart_names[restart_slot[i]] = rows[i].name;
    }
    mods_slot = restart_state.add(0);   // (hookshot: the Mods tab's order and switches, 0 as the game started)
    if (mods_slot >= 0) restart_names[mods_slot] = "the mods";
}
int restart_slot_of(const Row& r) { return restart_slot[&r - &rows[0]]; }
/// A row that takes a restart, changed from what the game started with (a row past menu_restart.h's kMax has no slot: never)
bool restart_changed(const Row& r) {
    const int slot = restart_slot_of(r);
    return r.value && r.restart && slot >= 0 && row_restart_value(r) != restart_state.start[slot];
}
void restart_values(int* now) {
    for (int i = 0; i < (int)std::size(rows); i++)
        if (restart_slot[i] >= 0) now[restart_slot[i]] = row_restart_value(rows[i]);
    if (mods_slot >= 0) {   // (the mods' order and switches: 0 while they are the start's, else a number for them)
        uint64_t k = 0;
        if (host && host->mods_state) host->mods_state(nullptr, &k);
        now[mods_slot] = (int)(k ^ k >> 32) | (k ? 1 : 0);
    }
}
/// The rows whose value is not the one the game runs with (a bit a slot)
unsigned restart_pending() {
    int now[mr::kMax];
    restart_values(now);
    return restart_state.pending(now);
}
std::mutex options_save_mu;

/// A row on its tab: the debug tools only with them on; a row for what this PC cannot run not at all (Reflex and Anti-Lag 2
/// only where the driver has them, the Upscaler only where more than the game's own runs, the DLSS model only where DLSS
/// runs); HDR's paper white, peak brightness and contrast only with HDR on. A row that comes or goes moves those after it: the
/// selection is a place on its tab (tab_selected), so a row hidden after the selected one leaves the selection where it is,
/// and menu_tick brings back one past the end
bool row_shown(int i) {
    const int* v = rows[i].value;
    return            // (longshot) who makes the frames only with Frame generation on; the CRT raster only with a CRT filter
           (v != &opts.framegen_by || opts.framegen != 0) &&
           // (#1633) a module's row: its own shown()
           (!rows[i].setting || !rows[i].setting->shown || rows[i].setting->shown());
}


std::atomic<bool> open_now{false};
bool menu_refresh = false;
// (a value too long for its row, a GPU's name: the selected row's slides through it, a character a step, resting at
// each end; the other rows end it with "...". The drawing (fit) says how far it can slide, menu_tick moves it)
int marquee_pos = 0, marquee_max = 0;
bool mouse_read = false;   // (the menu has read the mouse since it opened)
void row_sync(const Row& r) {
    if (r.setting && r.setting->sync && r.value) *r.value = r.setting->sync();
}
/// (a scale: the arrows and a click stop at its ends; Rumble strength would go from Off to its strongest)
// (a Slider unless it wraps, as Sharpness; a Choice that says so: tests/test_menu_slider_ends.py. One line: checks read it so)
bool stops_at_ends(const Row& r) { return r.setting && ((r.setting->kind == menu::Kind::Slider && !r.setting->wraps) || r.setting->stops_at_ends); }
/// (the ini's Vibration strength, rumble_strength=, on the menu's steps: 25 to 200, the nearest 25. 0 was Off before the
/// Vibration row, which menu_init turns into Vibration Off)
int rumble_step(int v) { return (std::min(std::max(v, 25), 200) + 12) / 25 * 25; }
std::atomic<bool> menu_inited{false};   // (menu_init ran: a snapshot is applied to the rows from then on)
LsSettings first_now{}, first_at_start{};   // (the snapshot handed over before menu_init: its values over the file's lines)
bool have_first = false;
/// printf into a string, at its end
void appendf(std::string& o, const char* fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    const int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    if ((size_t)n < sizeof buf) {
        o.append(buf, (size_t)n);
        return;
    }
    std::string big((size_t)n + 1, '\0');
    va_start(ap, fmt);
    vsnprintf(big.data(), big.size(), fmt, ap);
    va_end(ap);
    o.append(big.data(), (size_t)n);
}
/// A row's line in longshot_options.ini (and its key over the control bridge, option_get and option_set). (longshot, #1633)
/// Every saved row is a module's, its key its own (Setting.key), as players' files hold it: tests/test_menu_ini_keys.py
/// keeps them as they are, so renaming a row never moves its setting. A row with none (a check's own rows) gets the key
/// made from its label, as before.
const char* ini_key(const Row& r) {
    if (r.setting && r.setting->key) return r.setting->key;   // (#1633: a module's row: its own key)
    if (r.value == &monitor_pick) return "fullscreen_monitor";
    if (r.value == &opts.output_res) return "output_res";   // (host/nn_applet.c reads it at the start)
    if (r.value == &opts.vsync) return "vsync";
    // (rows renamed since their values were first saved keep their keys: an options file from before still loads)
    if (r.value == &opts.audio_output) return "audio_output";
    if (r.value == &opts.resolution) return "resolution";
    if (r.value == &opts.fps_cap) return "frame_rate_cap";   // (host/nn_vi.c reads it at the start, then HOS_OPT_FPS_CAP)
    if (r.value == &opts.upscale) return "upscaling";
    if (r.value == &opts.dlss) return "dlss";   // (as opts.dlss and RX_VK_DLSS)
    if (r.value == &opts.dlss_pre_bloom) return "dlss_pre_bloom";   // (as RX_VK_DLSS_PRE_BLOOM)
    if (r.value == &opts.handheld) return "handheld_profile";   // (the Profile row; host/nn_applet.c reads it at the start)
    if (r.value == &opts.ultrawide) return "ultrawide";   // (the Aspect ratio row; host/hos_main.c reads it at the start)
    // (longshot) Vibration (host/vibration.h), and its strength under the key it had as Rumble strength
    if (r.value == &opts.vibration) return "vibration";
    if (r.value == &opts.rumble) return "rumble_strength";
    static char k[48];
    size_t n = 0;
    for (const char* p = r.name; *p && n + 1 < sizeof k; p++) k[n++] = *p == ' ' ? '_' : (char)tolower(*p);
    k[n] = 0;
    return k;
}
// (longshot) the controls, kept by the host (host/nn_hid.c reads them back from here): pad_<button>, key_<button>
const char* const bind_names[HOS_KEY_N] = {"a", "b", "x", "y", "ls", "rs", "l", "r", "zl", "zr", "plus", "minus",
                                           "left", "up", "right", "down", "move_up", "move_down", "move_left",
                                           "move_right", "cam_up", "cam_down", "cam_left", "cam_right",
                                           "note_l", "note_r", "note_a", "note_y", "note_x", "walk", "toggle_hud",
                                           "sprint"};
bool toggle_on(int button);   // (the Controls page's Toggle column: below, with the page)
// (longshot) the game side's lines of the options file (game/game.h game_options_*; game/crates/longshot-game/src/options.rs):
// every line is handed over as it is read, and the lines the game side read or set are written back from it, not kept
// from the file
/// (#2434 f) The options file's lines that are the renderer's own, as save() last made them: the game writes them from
/// the renderer's status (menu_renderer_status), in their old format. Their own lock: the status is read from any thread,
/// and save() runs under the menu's
struct OwnLines {
    bool known = false;
    int memory_budget = 0, auto_steps = 0;
    bool auto_went_down = false;
    uint64_t auto_for = 0, auto_tuned = 0;
    std::string gpu_device_id, microphone_device, output_id, output_name, monitor_id, monitor_name;
};
std::mutex own_lines_mu;
OwnLines own_lines;
void save() {
    // (one writer at a time: the present's thread, the game's (menu_option_set) and the control bridge's, menu_setting_set)
    std::lock_guard lk(options_save_mu);
    const auto write_lines = [&](std::string& o) {
        for (const Row& r : rows) {
            if (r.setting && r.setting->unsaved) continue;
            if (r.value == &opts.output_res) {   // (the size itself: host/nn_applet.c reads it)
                const Out sz = output_at(*r.value);
                appendf(o, "%s=%ux%u\n", ini_key(r), sz.w, sz.h);
            } else if (r.value == &opts.framegen) {   // (#2434 f: Off, Auto or Fixed, and the Fixed multiplier its own line)
                appendf(o, "%s=%d\n", ini_key(r), std::min(*r.value, 2));
                if (*r.value >= 2) appendf(o, "frame_generation_multiplier=%d\n", *r.value);
            } else if (r.value == &opts.ultrawide) {   // (the Aspect ratio: 1 the monitor's own shape, else 0; output_res holds the rest)
                appendf(o, "%s=%d\n", ini_key(r), aspect_follows_host(*r.value) ? 1 : 0);
            } else if (r.value && r.value != &opts.game_lang && r.value != &output_pick && r.value != &monitor_pick &&
                       r.value != &opts.pad_layout) {   // (the devices by their ids; the Layout preset the game reads back)
                appendf(o, "%s=%d\n", ini_key(r), *r.value);
            }
        }
        // (2: game_speed below 2 was only ever the old default, see menu_init; 3: the mouse's buttons are bindings, see
        // host/nn_hid.c binds_load; 4: Descriptor reuse on by default, see menu_init and vk_draw.cpp desc_slotgen_on; 5: the
        // Menu shortcut "Insert, F1 or Esc" by default, see menu_init; 6: the Aspect ratio's 16:9 from before moves on a
        // screen narrower than 16:9, see menu_init and host/hos_wide_size.h; 7: Sprint's Toggle on by default, see
        // menu_init; 8: Plus is Tab alone, Enter no longer its second key, see host/nn_hid.c binds_load; 9: Frame
        // generation Off, Auto or Fixed, its multiplier its own line: the game's, options_store.rs migrate)
        appendf(o, "options_version=9\n");
        // (#2434 f: the controls' lines, pad_, key_, toggle_ and sprint_auto_bind, and the Layout preset are the game's, from
        // the host's bindings when this line reaches it: settings_now.rs from_renderer)
    };
    // (#2434 d: the game owns the file. Each line is handed to it as made here, and the game writes the file: its own lines
    // and a mod's are the game's, the environment's values are its layer and never a line)
    {
        {   // (the renderer's own lines, for the status the game writes them from: before the lines, whose options_version
            // tells the game they are made)
            std::lock_guard ol(own_lines_mu);
            own_lines.known = true;
            own_lines.memory_budget = opts.budget;
            own_lines.auto_for = auto_for, own_lines.auto_tuned = auto_tuned;
            own_lines.auto_steps = auto_for ? auto_tuning.steps : 0, own_lines.auto_went_down = auto_tuning.went_down;
            own_lines.gpu_device_id = opts.gpu_device > 0 ? gpu_choice::card_id(gpu_device_cards, opts.gpu_device - 1)
                                      : opts.gpu_device == 0 && gpu_card_missing ? gpu_saved_card : std::string();
            own_lines.microphone_device = mic_want;
            own_lines.output_id = output_want, own_lines.output_name = output_want.empty() ? "" : output_saved_name;
            own_lines.monitor_id = monitor_want, own_lines.monitor_name = monitor_want.empty() ? "" : monitor_saved_name;
        }
        std::string o;
        write_lines(o);
        for (size_t at = 0; at < o.size();) {
            size_t end = o.find('\n', at);
            if (end == std::string::npos) end = o.size();
            const std::string line = o.substr(at, end - at);
            const size_t eq = line.find('=');
            at = end + 1;
            if (eq == std::string::npos || eq == 0 || !host || !host->game_options_load) continue;
            const std::string key = line.substr(0, eq);
            // (#2434 f: only what the renderer changed itself goes to the game, set through it: Auto (this PC)'s steps,
            // the first start's preset for the card, Set up for a weak laptop, a preset's rows, a value held here. A
            // line the game has as it is was the game's own. options_version always, last: the game then takes the
            // renderer's own lines (own_lines, the status) and the controls' from the host)
            if (key != "options_version" && host->game_options_value) {
                char had[4096] = {};
                host->game_options_value(key.c_str(), had, sizeof had);
                if (line.compare(eq + 1, std::string::npos, had) == 0) continue;
            }
            host->game_options_load(key.c_str(), line.c_str() + eq + 1);
        }
    }
}

/// (longshot) The Button prompts row: a new face shows at once where the game has every part of the prompts from
/// host/prompts.c, nothing to restart for then; else, as the other restart rows, at the next start
void prompts_at_once(const Row& r) {
    if (r.value == &opts.prompts && host && host->prompts_live &&
        (host->prompts_live() & HOS_PROMPTS_LIVE_ALL) == HOS_PROMPTS_LIVE_ALL)
        restart_state.restart_value(restart_slot_of(r), *r.value);
}


// ---- (longshot) Save my pipeline list (the Debug tab, under Developer): longshot_pipeline_states.bin and the "Submit your pipelines" issue's
// template, filled in from this run, zipped into the Downloads folder (pipeline_share.h; the builders do the same with
// longshot-builder share). Then the report on the clipboard, the folder shown and the issue opened in the browser, where the platform
// has them; never with HOS_HEADLESS (no screen to show them on). Nothing is uploaded: the player attaches the zip ----
// (longshot) Set up for a weak laptop (the Debug tab, integrated graphics: row_shown): Minimum's rows and mip trimming, then
// lighter still. An i3-1115G4's UHD Graphics (2 cores, 4 threads, 16 GB shared) ran Kokiri Forest and the Deku Tree at 3-6 fps
// with 120-200 ms of GPU time a frame on the game's own dynamic resolution, docked at 2048 x 1152
} // namespace   // (#1633: asked by the modules too, menu_module.h's "what modules ask the renderer")
bool laptop_applied = false;
void weak_laptop_apply() {
    apply_preset(1);   // (Minimum: its scaling rows, the handheld profile, its mip trimming on a small or shared GPU)
    opts.dlss = 0;   // (the game's own upscaler: no DLSS or FSR on these GPUs, and the lightest)
    opts.resolution = ur::snap_render(upscaler(), 6);   // (33%: auto_settings.h RES_ULTRA_PERFORMANCE)
    opts.upscale = 0, opts.sharpness = 0;   // (the plain window scale: as Auto's lightest tier, RX_VK_LOW_SPEC)
    opts.framegen = 0;
    opts.intel_compiles = 2, opts.intel_quick = 1;   // (2: one at a time, whatever the row's Auto is on this GPU)
    opts.preset = 0;   // (Custom, Minimum's mip trimming kept: opts.budget)
    samplers_changed();   // (the upscalers' texture LOD bias follows the 3D's share)
    laptop_applied = true;
    menu_refresh = true;
    {   // (the handheld profile and Intel's shader compiles take a restart: asked at the next close, as for a row set by hand)
        int now[mr::kMax];
        restart_values(now);
        restart_state.note(now);
    }
    save();
    logf("menu: Set up for a weak laptop: Render resolution %d%%, the game's own upscaler, plain scale, handheld profile (after a "
         "restart), Minimum's mip trimming", ur::percent(opts.resolution));
}
namespace {   // (#1633: the anonymous namespace again, after what the modules ask)

void set_row(Row& r, int v, int dir, bool keep = true) {
    if (r.value == &output_pick && output_forced()) return;
    // (nothing else to choose: no change, no save. A saved choice that cannot run here is kept)
    if (row_fixed(r.value)) return;
    if (r.setting && r.setting->sync && r.value) *r.value = r.setting->sync();
    const int prev_res = opts.resolution, prev_dlss = opts.dlss;
    // (#1633) a module's row: stepped by its own step_fn
    // (an arrow's step alone, the value one step from the row's: a value set as it is, or a jump, is kept as asked)
    if (r.setting && r.setting->step_fn && dir && v == *r.value + dir * r.step) v = r.setting->step_fn(*r.value, dir);
    // (the scaling rows: only what can run here; the Render resolution row through the Upscaler's own ascending fixed stops)
    // (the Upscaler by engine; the Render resolution's Native is the engine's full-size form: upscaler_rows.h)
    if (r.value == &opts.dlss) v = ur::step_engine(upscaler(), dir, upscalers_available());
    if (r.value == &opts.resolution) {
        int up = upscaler(), res = *r.value;
        if (dir) {
            ur::step_fixed_render(upscaler(), *r.value, dir, &up, &res);
        } else if (v == 0) {
            up = ur::engine(upscaler());
            res = 0;
        } else {
            ur::apply_fixed_stop(upscaler(), *r.value, v, &up, &res);
        }
        if (up != upscaler()) opts.dlss = up;   // (Native in or out: DLAA / DLSS, FSR 4's native AA / FSR 4, XeSS's / XeSS)
        v = res;   // (Native changes the mode, not the saved numeric scale)
    }
    if (r.value == &opts.output_res) {   // (smallest to largest: step_output_choice)
        v = step_output_choice(*r.value, dir);
        if (v == *r.value) return;   // (#2434 f: a preview of it is the game's, settings-host asks it before a set)
    }
    // (longshot) Frame generation by where DLSS FG cannot run: FSR 3.1 FG (0; a 2 is the same) and Built-in FG (1)
    if (r.value == &opts.framegen_by && !framegen_by_dlss_offered()) v = (v % 2 + 2) % 2;
    if (stops_at_ends(r)) v = std::min(std::max(v, r.lo), r.hi);   // (a scale: it stops at its ends)
    if (r.value == &opts.preset) {
        *r.value = v > r.hi ? r.lo : v < r.lo ? r.hi : v;
        apply_preset(*r.value);
    } else {
        *r.value = v > r.hi ? r.lo : v < r.lo ? r.hi : v;   // (Game language: written when the row is left, game_lang_tick)
        // (another shape: the Output resolution moves to one of its sizes, the screen's own when it has that shape)
        if (r.value == &opts.ultrawide) {
            const int out = output_for_aspect(*r.value);
            if (out != opts.output_res) opts.output_res = out;
        }
        if (!r.preset_exempt) {   // (rows no preset sets: the controls, the window, the counter...)
            // (Custom, still the preset it came from in opts.budget: Minimum's mip trimming on a small card stays with it)
            opts.preset = 0; // Custom
        }
    }
    if (r.setting && r.setting->on_change) r.setting->on_change(*r.value);   // (#1633: a module's row's own)
    if (r.value == &opts.transition_autosave) sync_transition_autosave();
    // (longshot: the samplers made again, at once: their anisotropy, and the upscalers' LOD bias, vk_draw.cpp upscale_lod_bias)
    if (r.value == &opts.anisotropy || r.value == &opts.dlss || r.value == &opts.resolution || r.value == &opts.preset ||
        opts.dlss != prev_dlss || opts.resolution != prev_res)
        samplers_changed();
    if (r.value == &opts.dlss || r.value == &opts.resolution || r.value == &opts.dlss_model ||
        (r.value != &opts.preset && (opts.dlss != prev_dlss || opts.resolution != prev_res)))
        temporal_reset_failure();
    prompts_at_once(r);   // (longshot)
    {   // (a row that takes a restart, or a preset that sets one: asked again at the next close)
        int now[mr::kMax];
        restart_values(now);
        restart_state.note(now);
    }
    if (keep) save();
}


// ---- (longshot) the rows that are text fields (text_edit): their fields, what Enter on each sets, the one being edited ----
/// Custom output size: the Output resolution's size of the player's own (custom_output), typed, as output_res= in
/// longshot_options.ini sets it (parse_output: the same rules)
bool output_size_char(char c) { return (c >= '0' && c <= '9') || c == 'x' || c == 'X'; }
const char* output_pad_chars(const TextField& f) {
    // (one separator, after 1 to 5 width digits; partial text is fine until Done)
    if (f.caret < 1 || f.caret > 5 || f.len - f.caret - (f.caret < f.len) > 5) return "0123456789";
    for (int i = 0; i < f.len; i++)
        if (i != f.caret && (f.text[i] == 'x' || f.text[i] == 'X')) return "0123456789";
    return "0123456789x";
}
TextField output_field{{}, 0, 0, 11, output_size_char, output_pad_chars};
/// The field as the setting is: the size of the player's own, or empty
void output_field_show() {
    char t[24] = "";
    if (custom_output.w) snprintf(t, sizeof t, "%ux%u", custom_output.w, custom_output.h);
    text_set(output_field, t);
}
/// "<width>x<height>", each side 1 to 5 digits, nothing else: into *w, *h
bool size_text(const char* t, unsigned* w, unsigned* h) {
    unsigned* side[2] = {w, h};
    for (int k = 0; k < 2; k++) {
        int digits = 0;
        for (*side[k] = 0; *t >= '0' && *t <= '9'; t++, digits++) *side[k] = *side[k] * 10 + (unsigned)(*t - '0');
        const bool end = k ? *t == 0 : *t == 'x' || *t == 'X';   // (the width ends at the x, the height at the text's end)
        if (digits < 1 || digits > 5 || !end) return false;
        t += !k;
    }
    return true;
}
static void apply_custom_output(unsigned w, unsigned h, bool has_size) {
    // (changing the custom size can reorder the shape list: keep the startup and Later choices by shape, not index)
    int aspect_slot = -1;
    for (const Row& r : rows)
        if (r.value == &opts.ultrawide) aspect_slot = restart_slot_of(r);
    const bool follow_host = aspect_follows_host(opts.ultrawide), started_monitor = aspect_started == aspect_monitor_value();
    const std::string started_shape = aspect_shape(aspect_started);
    const bool later = aspect_slot >= 0 && restart_state.later;
    const int declined = later ? restart_state.declined[aspect_slot] : 0;
    const bool declined_monitor = later && declined == aspect_monitor_value();
    const std::string declined_shape = later ? aspect_shape(declined) : std::string();
    const bool start_custom = output_started == custom_index() && custom_output.w;
    const Out started = output_at(output_started);
    if (has_size) opts.output_res = output_choice_of(w, h);
    // (an offered size, including one found on a new screen, or an empty field: no separate custom choice)
    if (opts.output_res != custom_index() || !has_size)
        custom_output = {0, 0}, opts.output_res = output_choice(opts.output_res);
    // (the run's original custom size must still be reachable when returning to its starting shape)
    if (start_custom && (custom_output.w != started.w || custom_output.h != started.h)) {
        output_extras.push_back(started);
        output_started = last_choice();
    }
    aspect_started = started_monitor ? aspect_monitor_value() : aspect_index(started_shape);
    opts.ultrawide = aspect_of_choice(opts.output_res, follow_host);
    for (Row& r : rows) {
        if (r.value == &opts.output_res) r.hi = last_choice();
        if (r.value == &opts.ultrawide) r.hi = aspect_last();
    }
    if (aspect_slot >= 0) restart_state.restart_value(aspect_slot, aspect_started);
    if (later) restart_state.declined[aspect_slot] = declined_monitor ? aspect_monitor_value() : aspect_index(declined_shape);
    menu_refresh = true;
    output_field_show();   // (as taken: each side a multiple of 8)
    int now[mr::kMax];
    restart_values(now);
    restart_state.note(now);
    save();
}

/// Enter on Custom output size: the Output resolution row on the size typed (one it offers, or the player's own), or, emptied,
/// none of the player's own; saved. nullptr when taken, else why not
const char* output_field_apply() {
    if (preview_busy()) {
        output_field_show();
        return nullptr;
    }
    unsigned w = 0, h = 0;
    if (output_field.len) {
        if (!size_text(output_field.text, &w, &h)) return "Type the width, an x, then the height: 3440x1440.";
        w &= ~7u, h &= ~7u;
        if (!hos_output_size_valid(w, h))
            return "Not a size the game can draw: at least 640x360, at most 5120x2880's pixels, from 5:4 to 48:9 in shape.";
    }
    apply_custom_output(w, h, output_field.len != 0);   // (#2434 f: its preview is the game's, asked before the text)
    return nullptr;
}
struct FieldRow {
    const char* name;
    TextField* field;
    const char* (*apply)();
};
const FieldRow field_rows[] = {{"Custom output size", &output_field, output_field_apply}};
/// A row that is a text field (a row with no value, by its name, as is_motion_row): its field and apply; nullptr any other
const FieldRow* field_row(const Row& r) {
    for (const FieldRow& f : field_rows)
        if (!r.value && !strcmp(r.name, f.name)) return &f;
    return nullptr;
}
TextField* editing = nullptr;            // (the field that has the keyboard, menu_tick; nullptr none)
const char* (*edit_apply)() = nullptr;   // (what its Enter sets)
char edit_kept[sizeof TextField::text];  // (its text before: Esc puts it back)
const char* edit_why = nullptr;          // (why Enter did not take its text: the help's line, until the next key)
bool edit_enter_held = false;            // (the Enter that started it is still down: its repeats are not the field's Enter)
void edit_start(TextField& f, const char* (*apply)()) {
    editing = &f, edit_apply = apply, edit_why = nullptr, edit_enter_held = true;
    memcpy(edit_kept, f.text, sizeof edit_kept);
    f.caret = f.len;
}
/// The field lets the keyboard go: done (Enter: its apply takes the text, or says why not and it keeps the keyboard) or not (its
/// text back as it was)
void edit_end(bool done) {
    if (!editing || (done && edit_apply && (edit_why = edit_apply()))) return;
    if (!done) text_set(*editing, edit_kept), edit_why = nullptr;
    editing = nullptr, edit_apply = nullptr;
}

// ---- (longshot) the Controls page: what presses each of the Switch's buttons, a gamepad input and up to two keys ----
struct Control {
    int button;   // HOS_SW_*, or HOS_KEY_* (the stick's and camera's: keys only)
    const char* name;
};
const Control controls[] = {{HOS_SW_A, "A"}, {HOS_SW_B, "B"}, {HOS_SW_X, "X"}, {HOS_SW_Y, "Y"}, {HOS_SW_L, "L"},
                            {HOS_SW_R, "R"}, {HOS_SW_ZL, "ZL"}, {HOS_SW_ZR, "ZR"}, {HOS_SW_PLUS, "Plus"},
                            {HOS_SW_MINUS, "Minus"}, {HOS_SW_LS, "Left stick press"}, {HOS_SW_RS, "Right stick press"},
                            {HOS_SW_UP, "D-pad up"}, {HOS_SW_DOWN, "D-pad down"}, {HOS_SW_LEFT, "D-pad left"},
                            {HOS_SW_RIGHT, "D-pad right"}, {HOS_KEY_MOVE_UP, "Move forward"},
                            {HOS_KEY_MOVE_DOWN, "Move back"}, {HOS_KEY_MOVE_LEFT, "Move left"},
                            {HOS_KEY_MOVE_RIGHT, "Move right"}, {HOS_KEY_CAM_UP, "Camera up"},
                            {HOS_KEY_CAM_DOWN, "Camera down"}, {HOS_KEY_CAM_LEFT, "Camera left"},
                            {HOS_KEY_CAM_RIGHT, "Camera right"}, {HOS_KEY_WALK, "Walk"}, {HOS_KEY_SPRINT, "Sprint"},
                            {HOS_KEY_OC_NOTE_L, "Ocarina note (L)"},
                            {HOS_KEY_OC_NOTE_R, "Ocarina note (R)"}, {HOS_KEY_OC_NOTE_A, "Ocarina note (A)"},
                            {HOS_KEY_OC_NOTE_Y, "Ocarina note (Y)"}, {HOS_KEY_OC_NOTE_X, "Ocarina note (X)"},
                            {HOS_KEY_TOGGLE_HUD, "Toggle HUD"}};
constexpr int kControls = sizeof controls / sizeof controls[0];   // (then "Reset to defaults")
// (the stick's and camera's directions and Walk: keys only; the ocarina's note rows and Sprint take a gamepad input too,
// host/nn_hid.c)
bool keys_only(int i) {
    return i < kControls && ((controls[i].button >= HOS_KEY_MOVE_UP && controls[i].button <= HOS_KEY_CAM_RIGHT) ||
                             controls[i].button == HOS_KEY_WALK);
}
// (the controls with a Toggle column: the Switch's buttons but Plus and Minus (opts.hold_toggle, a bit each), and Sprint
// (opts.sprint_toggle keeps Sprint out of the Switch-button mask and avoids its sign bit))
bool has_toggle(int button) {
    return (button < HOS_SW_N && button != HOS_SW_PLUS && button != HOS_SW_MINUS) || button == HOS_KEY_SPRINT;
}
bool toggle_on(int button) { return button == HOS_KEY_SPRINT ? opts.sprint_toggle != 0 : ((opts.hold_toggle >> button) & 1) != 0; }
// (a control's Toggle as Reset puts it: on for Sprint, off for the buttons)
bool toggle_default(int button) { return button == HOS_KEY_SPRINT; }
void toggle_set(int button, bool on) {
    if (button == HOS_KEY_SPRINT) {
        opts.sprint_toggle = on;
        if (host && host->bind) host->bind(HOS_BIND_SPRINT_TOGGLE, 0, 0, on);
    }
    else opts.hold_toggle = on ? opts.hold_toggle | (1 << button) : opts.hold_toggle & ~(1 << button);
}
// a pad input's name on the controller of the button prompts (the Button prompts row's choice; Auto: the face in use),
// else by its place
const char* pad_name(int p) {
    if (p < 0 || p >= HOS_PAD_N) return "None";
    static const char* paddles[] = {"R4", "L4", "R5", "L5"};
    if (p >= HOS_PAD_RPADDLE1) return paddles[p - HOS_PAD_RPADDLE1];
    static const char* t[HOS_PROMPT_KEYBOARD + 1][HOS_PAD_RPADDLE1] = {   // (by place, then HOS_PROMPT_*; the keyboard's: by place)
        {"Bottom button", "Right button", "Left button", "Top button", "Select / Back", "Home", "Start", "L3", "R3",
         "L1 / LB", "R1 / RB", "D-pad up", "D-pad down", "D-pad left", "D-pad right", "L2 / LT", "R2 / RT"},
        {"B", "A", "Y", "X", "Minus", "Home", "Plus", "L3", "R3", "L", "R", "D-pad up",
         "D-pad down", "D-pad left", "D-pad right", "ZL", "ZR"},
        {"A", "B", "X", "Y", "View", "Xbox", "Menu", "L3", "R3", "LB", "RB", "D-pad up",
         "D-pad down", "D-pad left", "D-pad right", "LT", "RT"},
        {"Cross", "Circle", "Square", "Triangle", "Share", "PS", "Options", "L3", "R3", "L1", "R1", "D-pad up", "D-pad down",
         "D-pad left", "D-pad right", "L2", "R2"},
        {"Cross", "Circle", "Square", "Triangle", "Create", "PS", "Options", "L3", "R3", "L1", "R1", "D-pad up", "D-pad down",
         "D-pad left", "D-pad right", "L2", "R2"},
        {"A", "B", "X", "Y", "View", "Steam", "Menu", "L3", "R3", "L1", "R1", "D-pad up", "D-pad down", "D-pad left",
         "D-pad right", "L2", "R2"}};
    const int face = opts.prompts ? opts.prompts - 1 : host && host->prompt_face ? host->prompt_face() : -1;
    return t[face >= 0 && face < HOS_PROMPT_KEYBOARD ? face + 1 : 0][p];
}
const char* key_name(int vk) {
    static char b[64];
    if ((vk >= 'A' && vk <= 'Z') || (vk >= '0' && vk <= '9')) return b[0] = (char)vk, b[1] = 0, b;
    if (vk >= VK_F1 && vk <= VK_F12) return snprintf(b, sizeof b, "F%d", vk - VK_F1 + 1), b;
    if (vk >= VK_NUMPAD0 && vk <= VK_NUMPAD0 + 9) return snprintf(b, sizeof b, "Num %d", vk - VK_NUMPAD0), b;
    switch (vk) {
    case VK_SPACE: return "Space";
    case VK_SHIFT: return "Shift";
    case VK_CONTROL: return "Ctrl";
    case VK_MENU: return "Alt";
    case VK_TAB: return "Tab";
    case VK_RETURN: return "Enter";
    case VK_BACK: return "Backspace";
    case VK_CAPITAL: return "Caps Lock";
    case VK_UP: return "Up";
    case VK_DOWN: return "Down";
    case VK_LEFT: return "Left";
    case VK_RIGHT: return "Right";
    case VK_HOME: return "Home";
    case VK_END: return "End";
    case VK_PRIOR: return "Page Up";
    case VK_NEXT: return "Page Down";
    case VK_ADD: return "Num +";
    case VK_SUBTRACT: return "Num -";
    case VK_MULTIPLY: return "Num *";
    case VK_DIVIDE: return "Num /";
    case VK_DECIMAL: return "Num .";
    case VK_OEM_1: return ";";
    case VK_OEM_PLUS: return "=";
    case VK_OEM_COMMA: return ",";
    case VK_OEM_MINUS: return "-";
    case VK_OEM_PERIOD: return ".";
    case VK_OEM_2: return "/";
    case VK_OEM_3: return "`";
    case VK_OEM_4: return "[";
    case VK_OEM_5: return "\\";
    case VK_OEM_6: return "]";
    case VK_OEM_7: return "'";
    case VK_LBUTTON: return "Left click";
    case VK_RBUTTON: return "Right click";
    case VK_MBUTTON: return "Middle click";
    case 0x05: return "Mouse 4";   // (VK_XBUTTON1)
    case 0x06: return "Mouse 5";
    }
    return mtext::put(b, sizeof b, "Key %d", vk);   // (a key and its number: the translations' "Key %d")
}
int page = 0;          // 0 the options, 1 the controls, 3 the teleport list, 4 the inventory, 5 the restart question, 6 the



// ---- what is drawn: Dear ImGui over the window's image (vk_imgui.h) in the game's own style (vk_ui_theme.h). Built anew at each
// present while something shows, from the menu's state (menu_tick and menu_record run on the presenting thread, one at a time:
// present_image's lock); nothing at all while nothing shows ----
std::mutex startup_mu;   // (the start-up screen's view, set from its own thread)
StartupView startup;
std::atomic<bool> startup_on{false};
std::atomic<float> startup_fade{0};   // (the start-up screen's fade to black at its end, 0 to 1: startup_fade_to)
std::atomic<int64_t> game_frames{0}, shown_frames{0};
char fps_text[48] = "";
char fps_sub[96] = "";   // (UTF-8: a translation's line can be three bytes a character)
// (the FPS counter's levels past the number, written every half second by menu_tick: the frame time and its 1% low; the
// Breakdown's parts, the GPU's time, the shaders built and draws left out over the graph's 4 s)
char fps_ms_text[24] = "", fps_low_text[24] = "";
double fps_ms_now = 0;   // (the frame time, for its colour)
double fps_rate_now = 0;   // (the number's rate, the game's own with frame generation: its colour)
char fps_part_text[fps_stats::kParts][24];
char fps_gpu_text[24] = "";
char fps_rt_text[fps_stats::kRtParts][24];   // (the render thread's parts, fps_texts)
char fps_gpu_busy_text[24] = "";              // (the GPU's share of the frame)
bool fps_rt_on = false;                       // (a render thread was measured)
char fps_built_text[16] = "", fps_left_text[16] = "";
char fps_dev_text[fps_stats::kDevLines][32];   // (the Dev level's values, fps_texts)
bool fps_vram_over = false;                    // (the VRAM line in red: past what the driver allows)
/// The FPS counter's target frame time, ms: the Game frame rate cap row's (HOS_FPS_MAX over it, as host/nn_vi.c, which follows
/// the row in play), or the display's refresh with V-Sync On and no frame generation when that is slower; 0 for none (Uncapped
/// without V-Sync)
/// The frame rate cap in effect: HOS_FPS_MAX's over the Game frame rate cap row's
int fps_cap_now() {
    static const int env_max = getenv("HOS_FPS_MAX") ? std::max(1, atoi(getenv("HOS_FPS_MAX"))) : 0;
    return fps_stats::cap_rate(opts.fps_cap, env_max);
}
double fps_target_ms() {
    const int cap = fps_cap_now();
    const bool fifo = menu_vsync() == 1 && opts.framegen == 0;
    return fps_stats::target_ms_for(cap, fifo, fifo ? (display_refresh_mhz() + 500) / 1000 : 0);
}
menu_hit::Map hits;      // (the menu's controls as last drawn: the mouse's, menu_tick)

ui::Ctx ui_ctx(uint32_t w, uint32_t h) {
    ui::Ctx c{ImGui::GetForegroundDrawList(), ui::fonts(), 1, (float)w, (float)h, 0, pad_last};
    c.confirm_dot = menu_keys::dot(pad_confirm), c.back_dot = menu_keys::dot(pad_back);
    c.paste_dot = menu_keys::dot(pad_paste);   // (longshot: a text field's Paste)
    c.s = ui::unit((float)h, opts.menu_size, &c.safe);
    ui::set_theme(opts.menu_theme);   // (the Menu theme's palette, before anything is drawn)
    return c;
}
/// The banner's height
float banner_h(const ui::Ctx& c) { return std::max(52 * c.s, c.safe + 36 * c.s); }

std::string mic_help_text(const char* help) {
    // Whole-string lookup: translate each complete paragraph before joining the shared explanation.
    return std::string(help ? i18n::tr(help) : "") + "\n\n" + i18n::tr(kMicLevelHelp);
}
std::string mic_meter_label(int state, int incoming, int adjusted) {
    if (!(state & 1)) return i18n::tr("Test stopped");
    char text[64];
    snprintf(text, sizeof text, "Testing: %d%% -> %d%%", std::clamp(incoming, 0, 1000) / 10, std::clamp(adjusted, 0, 1000) / 10);
    return i18n::tr(text);
}
std::string mic_meter_status(int state) {
    if (!(state & 1)) return i18n::tr("Test stopped");
    std::string text = i18n::tr(!(state & 2) ? "Microphone unavailable" : !(state & 8) ? "Waiting for samples" :
                              (state & 16) ? "Clipping" : "");
    if (state & 4) text += i18n::tr(text.empty() ? "Default fallback" : " (Default fallback)");
    return text;
}
float mic_meter_height(ui::Ctx& c, float width) {
    float status = 0;
    for (int state : {0, 1, 5, 3, 7, 11, 15, 27, 31})
        status = std::max(status, ui::para(c, c.f.body, 16 * c.s, ImVec2(), 0, mic_meter_status(state).c_str(), width, false));
    return 42 * c.s + 8 * c.s + status + 14 * c.s;
}
void mic_help_meter(ui::Ctx& c, ImVec2 a, ImVec2 b);
/// label in room pixels: as it is when it fits; the selected row's slides through it (marquee_pos, marquee_max for menu_tick);
/// another's ends with "..."
/// (UTF-8: the byte offsets where its characters start, and the end; labels are cut and slid a character at a time, never
/// inside one: a microphone's name can be in any script)
std::vector<size_t> char_starts(const std::string& t) {
    std::vector<size_t> at;
    for (size_t i = 0; i < t.size(); i++)
        if (((unsigned char)t[i] & 0xC0) != 0x80) at.push_back(i);
    at.push_back(t.size());
    return at;
}
std::string fit(ui::Ctx& c, ImFont* f, float px, float room, const std::string& label, bool sel) {
    auto width = [&](const std::string& t) { return ui::size_of(f, px, t.c_str()).x; };
    if (width(label) <= room) return label;
    const std::vector<size_t> at = char_starts(label);
    const int chars = (int)at.size() - 1;
    if (sel) {   // (marquee_pos and marquee_max count characters)
        int start = chars;   // (the last start that still shows the label's end)
        while (start > 0 && width(label.substr(at[start - 1])) <= room) start--;
        marquee_max = start;
        const int from = std::min(marquee_pos, marquee_max);
        int end = chars;
        while (end > from + 1 && width(label.substr(at[from], at[end] - at[from])) > room) end--;
        return label.substr(at[from], at[end] - at[from]);
    }
    int end = chars;
    while (end > 1 && width(label.substr(0, at[end]) + "...") > room) end--;
    std::string t = label.substr(0, at[end]);
    while (!t.empty() && t.back() == ' ') t.pop_back();
    return t + "...";
}
/// Keep translated microphone explanations readable in the available help area. Other help keeps its normal size.
float mic_help_font_size(ui::Ctx& c, const char* help, float width, float height) {
    for (float px = 18; px > 14; px -= 0.5f)
        if (!help || ui::para(c, c.f.body, px * c.s, ImVec2(), 0, help, width, false) <= height) return px * c.s;
    return 14 * c.s;
}
/// The help box from (x0, y0) to x1: a title, the help, a line set off by a bar, a gold line at its foot. min_h: its height at
/// least (the tallest help the page can have, so it does not jump)
constexpr float kHelpCentre = -1;   // (help_box's y0: the box centred in its room)
void help_box(ui::Ctx& c, float x0, float x1, float y0, const char* title, const char* help, const char* hint, const char* gold_line,
              float min_h = 0, bool after_restart = false, float y_min = 0, float y_max = FLT_MAX, bool microphone = false) {
    // (y_max: the box ends above it, the prompt strip's top: moved up as far as y_min (under the banner) when it is taller than
    // the room below y0, its reserved height (min_h) given up first, its text cut at its foot only if it still does not fit)
    const float s = c.s, w = x1 - x0 - 48 * s;
    const std::string explanation = microphone ? mic_help_text(help) : "";
    if (microphone) help = explanation.c_str();
    const float meter_h = microphone ? mic_meter_height(c, w) : 0;
    const float hh = hint ? ui::para(c, c.f.body, 16 * s, ImVec2(), 0, hint, w - 18 * s, false) : 0;
    const float note = after_restart ? 30 * s : 0;
    const float fixed = 22 * s + (title ? 32 * s : 0) + note + (gold_line ? 52 * s : 0) + 22 * s;
    const float help_px = microphone ? mic_help_font_size(c, help, w, y_max - y_min - fixed - meter_h - (hint ? 14 * s + hh : 0)) : 18 * s;
    const float th = help ? ui::para(c, c.f.body, help_px, ImVec2(), 0, help, w, false) : 0;
    const float text_h = th + (hint ? 14 * s + hh : 0) + meter_h;
    float body = std::max(min_h, text_h);
    if (y0 < 0) y0 = std::max(y_min, (y_min + y_max - fixed - body) * 0.5f);   // (kHelpCentre: centred between y_min and y_max)
    if (y0 + fixed + body > y_max) y0 = std::max(y_min, y_max - fixed - body);
    if (y0 + fixed + body > y_max) body = std::max(text_h, y_max - y0 - fixed);
    const float y1 = std::min(y0 + fixed + body, y_max);
    ui::box(c, ImVec2(x0, y0), ImVec2(x1, y1));
    c.d->PushClipRect(ImVec2(x0, y0), ImVec2(x1, y1), true);
    float y = y0 + 22 * s;
    if (title) ui::text(c, c.f.heading, 21 * s, ImVec2(x0 + 24 * s, y), ui::kInk, title), y += 32 * s;
    if (after_restart) {   // (this row's change applies at the next start: said here, not in the row, where it would cut the name)
        ui::diamond(c, ImVec2(x0 + 29 * s, y + 10 * s), 4 * s, ui::kGoldHi);
        ui::text_mid(c, c.f.strong, 16 * s, x0 + 42 * s, y + 10 * s, ui::kGoldHi, "Takes effect after a restart");
        y += note;
    }
    if (microphone && mic_testing) {
        mic_help_meter(c, ImVec2(x0 + 24 * s, y), ImVec2(x1 - 24 * s, y + 42 * s));
        y += meter_h;
    }
    if (help) ui::para(c, c.f.body, help_px, ImVec2(x0 + 24 * s, y), ui::kInk, help, w);
    if (hint) {
        const float hy = y + th + 14 * s;
        c.d->AddRectFilled(ImVec2(x0 + 24 * s, hy + 2 * s), ImVec2(x0 + 26.5f * s, hy + hh - 2 * s), ui::kAccent, s);
        ui::para(c, c.f.body, 16 * s, ImVec2(x0 + 40 * s, hy), ui::kSoft, hint, w - 18 * s);
    }
    if (gold_line) {
        y = y0 + 22 * s + (title ? 32 * s : 0) + note + body + 20 * s;
        c.d->AddLine(ImVec2(x0 + 24 * s, y), ImVec2(x1 - 24 * s, y), ui::alpha(ui::kEdge, 0.8f), std::max(1.0f, s));
        ui::diamond(c, ImVec2(x0 + 29 * s, y + 20 * s), 4 * s, ui::kGoldHi);
        ui::text_mid(c, c.f.strong, 16 * s, x0 + 42 * s, y + 20 * s, ui::kGoldHi, gold_line);
    }
    c.d->PopClipRect();
}
/// The menu's column: from the safe margin to about 58% of the width (wide enough for a row at any unit); the help box beside it,
/// or, on a narrow window, over the column's foot (*narrow)
void columns(const ui::Ctx& c, float* x0, float* x1, float* hx0, float* hx1, bool* narrow) {
    const float s = c.s;
    *x0 = c.safe + 6 * s;
    *x1 = std::min(c.w - c.safe, std::max(c.w * 0.585f, *x0 + 560 * s));
    *hx0 = *x1 + 28 * s, *hx1 = c.w - c.safe;
    *narrow = *hx1 - *hx0 < 260 * s;
    if (*narrow) *hx0 = *x0 + 20 * s, *hx1 = *x1 - 20 * s;
}
void column(ui::Ctx& c, float x0, float x1, float top) {
    const float s = c.s;
    c.d->AddRectFilled(ImVec2(x0, top), ImVec2(x1, c.h), ui::kColumn);
    c.d->AddLine(ImVec2(x0, top), ImVec2(x0, c.h), ui::alpha(ui::kEdge, 1), 2 * s);
    c.d->AddLine(ImVec2(x1, top), ImVec2(x1, c.h), ui::alpha(ui::kEdge, 1), 2 * s);
}
ImVec2 name_end(-1, -1);   // (the last name cell's top right: a value cell starting there joins it, in Modern dark one box)
/// (Modern dark) One half of a row's box, the name's (left) or the value's: drawn whole, rounded, past the seam, and cut at it on
/// a whole pixel, so neither half's anti-aliased fringe or edge falls on the seam (no line where the two meet)
void half_box(ui::Ctx& c, ImVec2 a, ImVec2 b, ImU32 fill, bool left) {
    const float s = c.s, r = ui::kRound * s, ext = r + 4 * s;
    const float seam = std::floor((left ? b.x : a.x) + 0.5f);
    if (left) c.d->PushClipRect(ImVec2(std::floor(a.x) - 2, a.y - 2), ImVec2(seam, b.y + 2), true);
    else c.d->PushClipRect(ImVec2(seam, a.y - 2), ImVec2(std::ceil(b.x) + 2, b.y + 2), true);
    const ImVec2 p = left ? a : ImVec2(seam - ext, a.y), q = left ? ImVec2(seam + ext, b.y) : b;
    c.d->AddRectFilled(p, q, fill, r);
    c.d->AddRect(p, q, ui::kEdge, r, 0, std::max(1.0f, s));
    c.d->PopClipRect();
}
/// A value cell's frame. Classic: a dark cell with a fine edge. Modern dark: next to its row's name cell (name_end), the name's
/// box carried on over it (its seam covered), the value in a dark well inset in it; on its own, a rounded dark cell
void value_frame(ui::Ctx& c, ImVec2 a, ImVec2 b, bool sel) {
    const float s = c.s, r = ui::kRound * s, in = 4 * s;
    if (r <= 0) {
        c.d->AddRectFilled(a, b, ui::kCellDark);
        c.d->AddRect(a, b, ui::kEdge, 0, std::max(1.0f, s));
        return;
    }
    if (std::fabs(a.x - name_end.x) < 1 && std::fabs(a.y - name_end.y) < 1) {
        half_box(c, a, b, sel ? ui::kCellNameSel : ui::kCellName, false);
        c.d->AddRectFilled(a + ImVec2(in, in), b - ImVec2(in, in), ui::kCellDark, std::max(0.0f, r - s));
    } else {
        c.d->AddRectFilled(a, b, ui::kCellDark, r);
        c.d->AddRect(a, b, ui::kEdge, r, 0, std::max(1.0f, s));
    }
}
/// A value cell's selection: Classic, the ring around the cell; Modern dark, a crisp ring on its inner well
void value_glow(ui::Ctx& c, ImVec2 a, ImVec2 b) {
    const float s = c.s;
    if (ui::kRound <= 0) return ui::glow(c, a, b);
    c.d->AddRect(a + ImVec2(4 * s, 4 * s), b - ImVec2(4 * s, 4 * s), ui::kOutline, std::max(0.0f, (ui::kRound - 1) * s), 0, std::max(1.0f, 1.75f * s));
}
/// A slider's value cell; a display-only meter omits adjustment arrows and mouse track bounds.
void slider_cell(ui::Ctx& c, ImVec2 a, ImVec2 b, const char* value, int permille, bool sel, float* t0, float* t1, bool adjustable = true) {
    const float s = c.s, mid = (a.y + b.y) * 0.5f, in = 4 * s, px = 18 * s;
    const bool lit = sel && adjustable;
    value_frame(c, a, b, sel);
    if (lit) ui::gold(c, a + ImVec2(in, in), b - ImVec2(in, in));
    const float x0 = a.x + in + 24 * s, x1 = b.x - in - 24 * s, xv = x0 + (x1 - x0) * permille / 1000.0f, ty = b.y - in - 5.5f * s;
    const ImU32 track = lit ? ui::kTrackSel : ui::rgba(255, 255, 255, 40), done = lit ? ui::kGoldInk : ui::kAccent;
    const ImU32 ink = lit ? ui::kGoldInk : (sel && !adjustable) ? ui::kDim : ui::kInk;
    c.d->AddRectFilled(ImVec2(x0, ty - 1.5f * s), ImVec2(x1, ty + 1.5f * s), track, 1.5f * s);
    c.d->AddRectFilled(ImVec2(x0, ty - 1.5f * s), ImVec2(xv, ty + 1.5f * s), done, 1.5f * s);
    ui::diamond(c, ImVec2(xv, ty), 4.5f * s, done);
    const std::string shown = fit(c, c.f.strong, px, b.x - a.x - 2 * in - (adjustable ? 48 : 16) * s, value, sel);
    ui::text_mid_centre(c, c.f.strong, px, (a.x + b.x) * 0.5f, mid - 3 * s, ink, shown.c_str());
    if (adjustable) {
        const ImU32 arrow = lit ? ui::kGoldInk : ui::kDim;
        ui::triangle(c, ImVec2(a.x + in + 11 * s, mid), 9 * s, 0, arrow), ui::triangle(c, ImVec2(b.x - in - 11 * s, mid), 9 * s, 1, arrow);
    }
    if (sel) value_glow(c, a, b);
    *t0 = adjustable ? x0 : 0, *t1 = adjustable ? x1 : 0;
}
/// Read-only live meter in help, with no mouse-hit registration or adjustment arrows.
void mic_help_meter(ui::Ctx& c, ImVec2 a, ImVec2 b) {
    const std::string label = mic_meter_label(mic_test_state, mic_levels[0], mic_levels[1]);
    const std::string status = mic_meter_status(mic_test_state);
    float unused0 = 0, unused1 = 0;
    slider_cell(c, a, b, label.c_str(), std::clamp(mic_levels[1], 0, 1000), false, &unused0, &unused1, false);
    if (!status.empty()) ui::para(c, c.f.body, 16 * c.s, ImVec2(a.x, b.y + 8 * c.s), ui::kSoft, status.c_str(), b.x - a.x);
}

// A report cannot format Options{} as a live list index, or format a hypothetical
// default through a callback that reads the current engine/display (the Output
// resolution, Upscaler, Render resolution, Window scaling filter). The Quality
// preset's is Auto (this PC) at a first start. The other rows a preset sets have
// the built-in defaults only for a Custom player Auto never chose for (auto_for 0);
// else Auto's for this PC, which only apply_auto knows, and running it here would
// change the live options the renderer reads. Keep their current values, but do
// not call them changes or invent a default. GPU 0 and microphone 1 stay stable;
// report_default has the Aspect ratio's, the Game language's and Frame generation by's.
// The DLSS model's depends on RX_VK_DLSS_PRESET, and on the card's memory (CNN (E) under 7 GB).
bool report_default_depends_on_pc(const Row& r) {
    if (r.value == &opts.sharpness || r.value == &opts.pace || r.value == &opts.realtime ||
        r.value == &opts.handheld)
        return opts.preset != 0 || auto_for != 0;
    return r.value == &opts.output_res || r.value == &opts.resolution || r.value == &opts.dlss ||
           r.value == &opts.preset || r.value == &opts.upscale ||
           (r.value == &opts.dlss_model && (dlss_preset_env() || ur::cnn_for_vram(ur::MODEL_K, device_vram_bytes())));
}
// The report's default for row r: the default options' value (fixed), or the one the
// menu knows better. The Aspect ratio's is the monitor's shape, as outputs_sync makes
// it from the default Output resolution and ultrawide=1; the Game language's is
// language.txt's, else the first (the settings table). Frame generation by with nothing to
// choose (framegen_by_fixed) is the run's, whatever is saved: no change of the player's.
int report_default(const Row& r, int fixed) {
    static const Options defaults{};
    if (r.value == &opts.ultrawide) return aspect_of_choice(defaults.output_res, defaults.ultrawide);
    if (r.value == &opts.game_lang) return i18n::game_lang_index();
    if (r.value == &opts.framegen_by && framegen_by_fixed()) return *r.value;
    return fixed;
}
// (longshot) the Gameplay tab's Bug report: the rows not at their defaults, as the menu shows them, for its "Changes from the
// defaults"
std::string changed_rows_text(std::string& pc_options) {
    static const Options defaults{};
    std::string out;
    pc_options.clear();
    for (const Row& r : rows) {
        const char* at = (const char*)r.value;
        if (!r.value || !r.text || r.heading) continue;
        // (a row of the game's settings, a system mod's: its value kept outside opts by the game side, its default the
        // game side's)
        int game_now = 0, game_default = 0;
        const bool game = menu_game_row_values(r.value, &game_now, &game_default);
        if (!game && (at < (const char*)&opts || at >= (const char*)(&opts + 1))) continue;
        const int now = game ? game_now : *r.value;
        const int was = game ? game_default : report_default(r, *(const int*)((const char*)&defaults + (at - (const char*)&opts)));
        const bool depends = !game && report_default_depends_on_pc(r);
        if (!depends && now == was) continue;
        std::string& to = depends ? pc_options : out;
        to += r.name;
        to += ": ";
        // (a microphone chosen by its name, not the name: a device's name can be a person's)
        to += r.value == &opts.mic && *r.value >= 2 ? "a microphone by its name" : mtext::plain(r.text(now));
        if (r.value == &opts.framegen && *r.value >= 2) {
            char mult[16];
            snprintf(mult, sizeof mult, " (%dx)", *r.value);
            to += mult;
        }
        to += depends ? " (default depends on this PC" : " (default: ";
        if (!depends) to += mtext::plain(r.text(was));
        if (restart_changed(r)) to += "; takes effect after a restart";
        to += ")\n";
    }
    return out;
}
/// (the report's picture: the control bridge's kind of shot, of the next present, vk_replay.cpp shot_ask_next: an image and a
/// buffer of its own, 1280x720, copied from the game's frame, which the menu is never drawn into, read back once the GPU is past it)
bool bug_report_picture(const char* path, uint64_t ticket) {
    return shot_ask_next(path, [](void* asked, int64_t, int ok) { bug_report::picture_written((uint64_t)(uintptr_t)asked, ok != 0); },
                         (void*)(uintptr_t)ticket) != 0;
}
} // namespace   // (#1633: asked by the modules too, menu_module.h's "what modules ask the renderer")
/// A or Enter on the Bug report: the report gathered here (the menu's part) and written on a thread of its own
void bug_report_save() {
    if (bug_report::state() == bug_report::kSaving) return;
    if (host && host->log_flush) host->log_flush();   // (the log's queued lines into the file first)
    bug_report::Inputs in;
    bug_report::fill_here(in);
    in.version = LONGSHOT_VERSION;
    in.gpu = device_report_text();
    in.options = changed_rows_text(in.pc_options);
    in.game_dir = game_folder_path();   // (its logs/ and bug-reports/: vk_paths.h)
    in.log = [](const char* line) { logf("%s", line); };
    in.ask_picture = bug_report_picture;
    logf("menu: bug report asked for");
    bug_report::start(std::move(in));
}
namespace {   // (#1633: the anonymous namespace again, after what the modules ask)



// ---- (longshot) the mods in play: what the menu keeps of them now that the Mods tab is the mods-tab system mod's
// (game/mods/mods-tab): each mod's keys (game.h game_mod_keys: a debug page's key opens it, a mod's keys close its focused
// window) and the permission prompt, which opens the menu for the hosted tree to show (game_mod_prompt) ----
int64_t mods_now_ns() { return prof_now(); }
/// The page whose rows the menu system mod read last, and when (mods_now_ns): it reads a page's rows only while it shows the
/// page, so this is the page on screen (menu_on_tab)
std::atomic<int64_t> page_read_ns{0};
std::mutex page_read_mu;
std::string page_read;
/// A Keybind's name of a virtual key ("A", "F5", "Num3", "LShift", ...), nullptr for one it does not name
const char* keybind_name(int vk) {
    static char one[2];
    if ((vk >= 'A' && vk <= 'Z') || (vk >= '0' && vk <= '9')) return one[0] = (char)vk, one[1] = 0, one;
    if (vk >= 0x70 && vk <= 0x87) {
        static char f[4];
        snprintf(f, sizeof f, "F%d", vk - 0x6F);
        return f;
    }
    if (vk >= 0x60 && vk <= 0x69) {
        static char nk[5];
        snprintf(nk, sizeof nk, "Num%d", vk - 0x60);
        return nk;
    }
    switch (vk) {
    case 0x08: return "Backspace";
    case 0x09: return "Tab";
    case 0x0D: return "Enter";
    case 0x10: return "Shift";
    case 0x11: return "Ctrl";
    case 0x12: return "Alt";
    case 0x20: return "Space";
    case 0x21: return "PageUp";
    case 0x22: return "PageDown";
    case 0x23: return "End";
    case 0x24: return "Home";
    case 0x25: return "Left";
    case 0x26: return "Up";
    case 0x27: return "Right";
    case 0x28: return "Down";
    case 0x2E: return "Delete";
    case 0x6A: return "Num*";
    case 0x6B: return "Num+";
    case 0x6D: return "Num-";
    case 0x6E: return "Num.";
    case 0x6F: return "Num/";
    case 0xA0: return "LShift";
    case 0xA1: return "RShift";
    case 0xA2: return "LCtrl";
    case 0xA3: return "RCtrl";
    case 0xA4: return "LAlt";
    case 0xA5: return "RAlt";
    case 0xBA: return ";";
    case 0xBB: return "=";
    case 0xBC: return ",";
    case 0xBD: return "-";
    case 0xBE: return ".";
    case 0xBF: return "/";
    case 0xC0: return "`";
    case 0xDB: return "[";
    case 0xDC: return "\\";
    case 0xDD: return "]";
    case 0xDE: return "'";
    default: return nullptr;
    }
}
/// A key's virtual-key code by the name a Keybind gives it (keybind_name), 0 none
int mod_key_code(const char* name) {
    for (int vk = 0x08; name && *name && vk <= 0xFE; vk++)
        if (const char* n = keybind_name(vk); n && !strcmp(n, name)) return vk;
    return 0;
}
/// The mods' keys as the game side lists them (game_mod_keys): a line a mod with a page, its UI id, its debug page's key
/// ("" none), then its keybind settings' keys, tab-separated
std::vector<std::vector<std::string>> mod_key_lines() {
    std::vector<std::vector<std::string>> out;
    if (!host || !host->mod_keys) return out;
    std::string text(4096, '\0');
    size_t n = host->mod_keys(text.data(), text.size());
    if (n > text.size()) text.assign(n, '\0'), n = host->mod_keys(text.data(), text.size());
    text.resize(strnlen(text.c_str(), text.size()));
    size_t at = 0;
    while (at < text.size()) {
        const size_t end = std::min(text.find('\n', at), text.size());
        std::vector<std::string>& line = out.emplace_back();
        for (size_t f = at; f <= end;) {
            const size_t tab = std::min(text.find('\t', f), end);
            line.push_back(text.substr(f, tab - f));
            f = tab + 1;
        }
        at = end + 1;
    }
    return out;
}
/// (longshot) Each mod's debug page by its key (its Open debug page row), the menu closed: the key opens the page, and
/// closes it again. The keys are read again when the mods with a page change and each time the menu closes (where the
/// player sets one), never a frame: with no key set, a frame costs a string compare
void mods_debug_keys() {
    static bool was_open = false;
    static std::vector<std::pair<std::string, int>> keys;   // (a mod's UI id and its key's virtual-key code)
    const bool open = open_now.load(std::memory_order_relaxed);
    static bool first = true;
    if ((was_open && !open) || first) {
        // (every mod's key set: UI hosts that mod's debug page, if it mounted one)
        keys.clear(), first = false;
        for (const std::vector<std::string>& l : mod_key_lines())
            if (l.size() >= 2)
                if (const int vk = mod_key_code(l[1].c_str())) keys.push_back({l[0], vk});
    }
    was_open = open;
    if (open || keys.empty() || !host->take_key_press || ui_owns_text()) return;
    for (const auto& k : keys)
        if (host->take_key_press(k.second)) ui_debug_toggle(k.first.c_str());
}
/// (longshot) The Mods tab's Open debug page line (mods-tab's edit "debug": renderer_setting_set("@debug:<mod id>", 1)):
/// the menu closes, and UI hosts that mod's debug page in play
std::atomic<bool> close_for_debug{false};
/// (#2434 f) The game holds the menu's close for its question (the restart's): a close the player makes sets close_asked
/// and leaves the menu open; the game's LS_ACTION_CLOSE then closes it (close_wanted, menu_tick)
std::atomic<bool> close_held{false}, close_asked{false}, close_wanted{false};

// ---- (longshot) the Insert menu's body drawn by the mods' UI: the menu system mod's tree (game/mods/menu, TypeScript: its tabs
// and rows from the renderer's declarations, longshot/settings-host) and, in its Mods tab's slot, the Mods tab system mod's
// (game/mods/mods-tab, longshot/mods-host), hosted while the Menu drawn by mods row is on (gpu/vk/menu/mod_ui_menu.cpp), so
// the two drawings can be compared in the game before the old one goes. When a menu system mod does not run (its script did
// not start), UI hosts the engine's fallback page in system/menu's place (engine:menu-fallback,
// game/crates/longshot-game/src/menu_fallback.rs, no mod; game_ui::core::Host's fallback). The menu keeps its frame: the
// banner, opening and closing, the help box, the prompts; the keys go to the page (vk_ui.cpp ui_tick): Back to its "@no"
// or "@back" control (else the menu closes), Enter on its "@close" control closes the menu.
// docs/dev/reference/settings-declarations.md ----
constexpr const char* kHostedMod = "system/menu";
/// The banner's room at either side, for the logo and the version: the hosted page's tab titles keep between
float banner_side(const ui::Ctx& c) { return c.w * 0.25f; }
/// The hosted page's rects for c's window: its body in the menu's column, between the banner and the prompt bar, and its
/// bar, the banner (the page's top Tabs' titles, as the menu's own tabs). Worked out from c's size, unit and margin alone
/// (no draw list, no font), so UI can be asked for the page before the menu is first drawn (menu_host_ask)
void host_rects(const ui::Ctx& c, float body[4], float bar[4]) {
    const float s = c.s, hh = banner_h(c), bar_top = ui::prompt_bar_top(c);
    float cx0, cx1, hx0, hx1;
    bool narrow;
    columns(c, &cx0, &cx1, &hx0, &hx1, &narrow);
    float bottom = std::min(c.h - c.safe, bar_top) - 10 * s;
    if (narrow) bottom = std::min(bar_top, c.h - c.safe) - (bottom - hh) * 0.4f - 16 * s;
    body[0] = cx0 + 24 * s, body[1] = hh + 24 * s, body[2] = cx1 - 24 * s, body[3] = bottom;
    // (the banner's middle, between the logo's and the version's banner_side at either side: the page's top Tabs'
    // titles and their keys' caps, as the menu's own tabs, so neither side's text runs under them)
    const float side = banner_side(c);
    bar[0] = side, bar[1] = 0, bar[2] = c.w - side, bar[3] = hh;
}
/// (longshot) system/menu's page asked of UI for a target w x h while the menu is open and its draw has not asked yet
/// (vk_ui.cpp ui_tick): laid out from the menu's first tick, not after its first draw. Headless the menu is drawn only
/// into a shot (RX_VK_SHOT_MENU), and asked for by the draw alone its first shots said "The menu is starting."
} // namespace   // (vk_ui.cpp asks for it)
void menu_host_ask(uint32_t w, uint32_t h) {
    ui::Ctx c{};
    c.w = menu_hit::column_of((float)w, (float)h).w, c.h = (float)h;   // (the menu's column, as draw_menu lays it out)
    c.s = ui::unit(c.h, opts.menu_size, &c.safe);   // (as ui_ctx)
    float body[4], bar[4];
    host_rects(c, body, bar);
    ui_host(body, bar, kHostedMod, 1);
}
/// (longshot) What is up, for the control bridge's status (MkwVkRenderer.control_state, version 69): a JSON object into out
/// (cap bytes, cut short: "{}"), its length. Any thread: the menu's open flag and UI's snapshot of its last tick
int menu_control_state(char* out, size_t cap) {
    if (!out || !cap) return 0;
    std::string hosted, focus;
    bool window = false;
    ui_control_state(&hosted, &focus, &window);
    const auto str = [](std::string& j, const std::string& t) {
        if (t.empty()) { j += "null"; return; }
        j += '"';
        for (const unsigned char ch : t) {
            if (ch == '"' || ch == '\\') j += '\\', j += (char)ch;
            else if (ch < 0x20) { char e[8]; snprintf(e, sizeof e, "\\u%04x", ch); j += e; }
            else j += (char)ch;
        }
        j += '"';
    };
    std::string j = "{\"menu_open\":";
    j += open_now.load(std::memory_order_relaxed) ? "true" : "false";
    j += ",\"hosted\":", str(j, hosted);
    j += ",\"focus\":", str(j, focus);
    j += ",\"ui_focus\":";
    j += window ? "true" : "false";
    j += '}';
    if (j.size() >= cap) j = cap > 2 ? "{}" : "";
    memcpy(out, j.c_str(), j.size() + 1);
    return (int)j.size();
}
namespace {   // (the anonymous namespace again)
void menu_host_draw(ui::Ctx& c, float cx0, float cx1, float hx0, float hx1, bool narrow, float hh) {
    const float s = c.s, bar_top = ui::prompt_bar_top(c);
    // ((longshot) UI: system/menu's settings page laid out by the game side into the body's rect, from the next present;
    // once it shows, the page is UI's and so is the menu's input: vk_ui.cpp ui_tick)
    float body[4], bar[4];
    host_rects(c, body, bar);
    const float top = body[1], bottom = body[3];
    ui_host(body, bar, kHostedMod, 1);
    if (ui_hosted()) {
        c.d->PushClipRect(ImVec2(cx0, top), ImVec2(cx1, bottom), true);
        ui_draw_hosted(c.d);
        c.d->PopClipRect();
        ui_draw_hosted_bar(c.d);
        const std::string& t2 = ui_help_label();
        const std::string& h2 = ui_help_text();
        const char* hint2 = ui_owns_text() ? "Type it: Enter sets it, Esc puts it back." : nullptr;
        const char* tt = t2.empty() ? nullptr : t2.c_str();
        const char* ht = h2.empty() ? nullptr : h2.c_str();
        if ((tt || ht || hint2) && narrow)
            help_box(c, hx0, hx1, bottom + 8 * s, tt, ht, hint2, nullptr, 0, false, bottom + 8 * s, bar_top - 10 * s);
        else if (tt || ht || hint2)
            help_box(c, hx0, hx1, kHelpCentre, tt, ht, hint2, nullptr, 0, false, hh + 18 * s, bar_top - 12 * s);
        const ui::Prompt typing_list[] = {{ui::kConfirm, "Set"}, {ui::kBack, "Put back"}};
        const ui::Prompt prompt_list[] = {{ui::kUpDown, "Choose"}, {ui::kLeftRight, "Change"}, {ui::kConfirm, "Select"},
                                          {ui::kTabs, "Tabs"}, {ui::kBack, "Back"}};
        if (ui_owns_text()) ui::prompt_bar(c, typing_list, 2);   // (the text field's prompt bar)
        else ui::prompt_bar(c, prompt_list, 5);
    }
}

void draw_options(ui::Ctx& c) {
    const float s = c.s, hh = banner_h(c);
    ui::banner(c, hh);
    const float ty = hh * 0.5f + s;
    // (the hosted tree's Tabs are drawn on the banner, centred: the logo and the version keep to the sides beside them)
    const float room_each = banner_side(c);
    {   // (the banner's left: the Longshot logo and its name, a little larger than the tabs' ink; at Small and Medium smaller
        // until it fits, at Large at its size or not at all, as the version)
        const float room = room_each - 60 * s - c.safe, px = 24 * s;
        float aspect = 1;
        ImTextureData* logo = ui::logo(&aspect);
        const auto width = [&](float p) {
            return (logo ? p * 1.25f * aspect + 10 * s : 0) + ui::size_of(c.f.heading, p, "Longshot").x;
        };
        const float fit = ui::fit_px(px, opts.menu_size == 3 ? px : 14 * s, 0.5f * s, room, width);
        if (fit > 0) {
            float lx = c.safe;
            if (logo) {
                const float lh = fit * 1.25f;
                c.d->AddImage(logo->GetTexRef(), ImVec2(lx, ty - lh * 0.5f), ImVec2(lx + lh * aspect, ty + lh * 0.5f));
                lx += lh * aspect + 10 * s;
            }
            ui::text_mid(c, c.f.heading, fit, lx, ty, ui::kBannerInk, "Longshot");
        }
    }
    {   // (which build, at the banner's right, so a report can say it without opening the log: as players see it, version_text,
        // "v3.0.0-rc.1" or "Nightly 46 · 434712bb"; the log and the bug report keep the whole name. Under it, a development
        // run's own name for what it tests, LONGSHOT_BUILD_NAME (dev.py queue run --desc), when the run sets one; draw_startup shows it too)
        const std::string ver = version_text(LONGSHOT_VERSION);
        const char* named = getenv("LONGSHOT_BUILD_NAME");
        const std::string name = named ? named : "";
        const float room = room_each - 60 * s - c.safe, px = 15 * s, right = c.w - c.safe;
        const auto width = [&](float p) { return ui::size_of(c.f.body, p, ver.c_str()).x; };
        // (still too long, as a source build's "v2.0.11-821-g7b81752-dirty": at Small and Medium smaller
        // until it fits, on half-point steps, 10 points at the least; at Large, the size for a TV across the room, at its size
        // or not at all)
        const float fit = ui::fit_px(px, opts.menu_size == 3 ? px : kVersionMinPt * s, 0.5f * s, room, width);
        const auto name_width = [&](float p) { return ui::size_of(c.f.body, p, name.c_str()).x; };
        const float name_fit = name.empty() ? 0 : ui::fit_px(13 * s, opts.menu_size == 3 ? 13 * s : kVersionMinPt * s, 0.5f * s, room, name_width);
        const float vy = name_fit > 0 ? ty - 8 * s : ty;
        if (fit > 0) ui::text_mid_right(c, c.f.body, fit, right, vy, ui::kBannerInk, ver.c_str());
        if (name_fit > 0) ui::text_mid_right(c, c.f.body, name_fit, right, ty + 9 * s, ui::alpha(ui::kBannerInk, 0.8f), name.c_str());
    }
    float cx0, cx1, hx0, hx1;
    bool narrow;
    columns(c, &cx0, &cx1, &hx0, &hx1, &narrow);
    column(c, cx0, cx1, hh);
    if (ui_hosted()) {
        menu_host_draw(c, cx0, cx1, hx0, hx1, narrow, hh);
        return;
    }
    {   // ((longshot) UI's page asked for before it first shows, at the rects it shows in)
        float body[4], bar[4];
        host_rects(c, body, bar);
        ui_host(body, bar, kHostedMod, 1);
    }
    // (no tree yet: the engine mounts the fallback's as soon as the menu's system mods are found not to run)
    ui::text_mid(c, c.f.body, 18 * s, cx0 + 44 * s, hh + 60 * s, ui::kSoft, i18n::engine("The menu is starting."));
    const ui::Prompt prompt_list[] = {{ui::kBack, i18n::engine("Close")}};
    ui::prompt_bar(c, prompt_list, 1);
}














void draw_menu(ui::Ctx& c);
/// The menu's text sizes at this window's unit, baked ahead by vk_imgui.cpp a few a frame: the first open then draws with no
/// glyphs to make (it took 2.6 ms at 1080p)
float prebaked[2] = {0, 0};   // (the unit and the width prebake last did)
/// The menu's unit now for a window w x h: whether prebake has not done it yet
bool prebake_needed(uint32_t w, uint32_t h) {
    float m = 0;
    return ui::unit((float)h, opts.menu_size, &m) != prebaked[0] || (float)w != prebaked[1];
}
void prebake(const ui::Ctx& c) {
    if (c.s == prebaked[0] && c.w == prebaked[1]) return;
    prebaked[0] = c.s, prebaked[1] = c.w;
    static const float points[] = {12, 12.5f, 13, 13.6f, 14, 14.28f, 14.5f, 15, 15.5f, 16, 16.5f, 17, 18, 18.5f, 19, 20, 21, 23, 24};
    constexpr int n = sizeof points / sizeof points[0];
    float px[n];
    for (int i = 0; i < n; i++) px[i] = points[i] * c.s;
    ui::prebake(px, n);
}

float menu_ox = 0;   // (the menu's column's left edge in the window: more than 0 only on a window wider than 16:9)
/// The menu: the game dimmed across the whole window, the pages in a column as wide as a 16:9 screen of this height, in the
/// middle (a window of 16:9 or narrower: the whole of it). The pages draw from 0 as on 16:9; their vertices and clip
/// rectangles are moved over after, and menu_tick moves the mouse back by menu_ox before it tests the hits
void draw_menu(ui::Ctx& c) {
    if (reshade_menu::comparing()) {
        menu_ox = 0;
        reshade_menu::draw_comparison(c, hits);
        return;
    }
    c.d->AddRectFilled(ImVec2(0, 0), ImVec2(c.w, c.h), ui::kShade);   // (the game behind, dimmed)
    ui::Ctx k = c;
    const menu_hit::Column col = menu_hit::column_of(c.w, c.h);   // (the mouse's too: menu_tick's and ui_tick's to_column)
    k.w = col.w, menu_ox = col.ox;
    const int vtx0 = c.d->VtxBuffer.Size, cmd0 = c.d->CmdBuffer.Size;
    hits.clear(0, 0, k.w, k.h);
    draw_options(k);   // (the restart question too: the hosted tree draws it, "@ask")
    if (menu_ox <= 0) return;
    for (int i = vtx0; i < c.d->VtxBuffer.Size; i++) c.d->VtxBuffer[i].pos.x += menu_ox;
    // (a clip rectangle of the column's: moved with it; the whole window's (the dim's, and the draw list's own) stays, as it
    // holds the column wherever it is)
    for (int i = std::max(0, cmd0 - 1); i < c.d->CmdBuffer.Size; i++) {
        ImVec4& r = c.d->CmdBuffer[i].ClipRect;
        if (r.x <= 0 && r.z >= c.w) continue;
        r.x += menu_ox, r.z += menu_ox;
    }
    // (the draw list's current header, for whatever is drawn next: the window's again after the pages' pops)
}


/// (the FPS counter's lines past the number) Text with a soft shadow: a thin dark outline, lighter than the number's, and a
/// darker copy a step down, so it reads over sand and sky as over a dungeon. Digits on even steps (tabular: the widest
/// digit's advance), so a changing value does not shift
struct Tab {
    ImFont* font;
    float px, digit;
    Tab(ImFont* f, float size) : font(f), px(size), digit(0) {
        char d[2] = {0, 0};
        for (char k = '0'; k <= '9'; k++) d[0] = k, digit = std::max(digit, ui::size_of(f, size, d).x);
    }
    static bool dig(char c) { return c >= '0' && c <= '9'; }
    /// Each piece of t: a digit alone (in its even cell), or a run of what is not one (drawn whole). fn(begin, end, x, width)
    template <class Fn>
    float pieces(const char* t, float x, Fn fn) const {
        const float x0 = x;
        for (const char* q = t; *q;) {
            const char* e = q + 1;
            if (!dig(*q))
                while (*e && !dig(*e)) e++;
            const float w = dig(*q) ? digit : font->CalcTextSizeA(px, FLT_MAX, 0, q, e).x;
            fn(q, e, x, w);
            x += w, q = e;
        }
        return x - x0;
    }
    float width(const char* t) const { return pieces(t, 0, [](const char*, const char*, float, float) {}); }
    /// Each piece five times under itself (a faint copy at each diagonal step, a darker one a step down) and once in col: a
    /// dozen strings make a few hundred quads' worth of glyphs, not a glyph each ten times
    void draw(ImDrawList* d, float x, float y, ImU32 col, const char* t, float s) const {
        const float o = std::max(1.0f, s);
        const int a = std::max(200, (int)((col >> IM_COL32_A_SHIFT) & 0xff));
        const ImU32 shade = ui::rgba(0, 0, 0, a * 210 / 255), faint = ui::rgba(0, 0, 0, a * 160 / 255);
        pieces(t, x, [&](const char* q, const char* e, float px0, float w) {
            if (*q == ' ' && e == q + 1) return;
            const float gx = px0 + (dig(*q) ? (w - font->CalcTextSizeA(px, FLT_MAX, 0, q, e).x) * 0.5f : 0);
            static const float dx[4] = {-1, 1, -1, 1}, dy[4] = {-1, -1, 1, 1};
            for (int k = 0; k < 4; k++) d->AddText(font, px, ImVec2(gx + dx[k] * o * 0.8f, y + dy[k] * o * 0.8f), faint, q, e);
            d->AddText(font, px, ImVec2(gx, y + o), shade, q, e);
            d->AddText(font, px, ImVec2(gx, y), col, q, e);
        });
    }
};

/// The processor's name without its marks, clock and core count: "Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz" is "Intel Core
/// i7-8700K", "AMD Ryzen 5 5600X 6-Core Processor" is "AMD Ryzen 5 5600X"
static std::string hardware_cpu_name(std::string t) {
    for (const char* mark : {"(R)", "(TM)", "(tm)"})
        for (size_t at; (at = t.find(mark)) != std::string::npos;) t.erase(at, strlen(mark));
    if (const size_t at = t.find(" @ "); at != std::string::npos) t.erase(at);
    while (!t.empty() && t.back() == ' ') t.pop_back();
    const auto drop_end = [&](const char* w) {
        const size_t n = strlen(w);
        if (t.size() > n && t.compare(t.size() - n, n, w) == 0) t.erase(t.size() - n);
    };
    drop_end(" Processor");
    drop_end(" CPU");
    if (const size_t sp = t.rfind(' '); sp != std::string::npos && t.size() > 5 && t.compare(t.size() - 5, 5, "-Core") == 0) t.erase(sp);
    std::string out;
    for (char ch : t)
        if (ch != ' ' || (!out.empty() && out.back() != ' ')) out += ch;
    while (!out.empty() && out.back() == ' ') out.pop_back();
    return out;
}

/// The GPU's name without its marks and the driver's note in brackets at its end, which the driver line says:
/// "AMD Radeon RX 6750 XT (RADV NAVI22)" is "AMD Radeon RX 6750 XT", "Intel(R) Arc(tm) A770 Graphics (DG2)" "Intel Arc A770 Graphics"
static std::string hardware_gpu_name(std::string t) {
    for (const char* mark : {"(R)", "(TM)", "(tm)"})
        for (size_t at; (at = t.find(mark)) != std::string::npos;) t.erase(at, strlen(mark));
    while (!t.empty() && t.back() == ' ') t.pop_back();
    if (const size_t open = t.rfind(" ("); open != std::string::npos && open > 0 && !t.empty() && t.back() == ')') t.erase(open);
    return t;
}

static_assert(sizeof opts.fps_dev_show / sizeof *opts.fps_dev_show == fps_stats::kDevLines + 2,
              "a details page toggle for each Dev line and the footer's CPU, GPU and driver, and render lines");

/// Whether the FPS counter's footer shows its render lines (Dev, or the version and hardware at every level, with the Render
/// lines row on): vk_temporal.cpp and vk_draw.cpp note the gameplay upscale's sizes only then
/// The FPS counter's footer lines under the driver: the gameplay upscale as it was last drawn (upscale_route.h, published by
/// whichever path drew it, within the last half second), with the Upscaler and Render resolution rows for what was asked for
static void fps_render_lines(std::string out[2]) {
    upscale_route::Sample r;
    const bool drawn = upscale_route::latest(&r, fps_stats::kSecond / 2);
    upscale_route::footer_lines(drawn ? &r : nullptr, std::clamp(upscaler(), 0, ur::kUpscalers - 1), opts.resolution, out);
}

/// The FPS counter's scale (pixels per point): the menu's with Auto; else a fixed one, Small, Medium and Large the counter's
/// size in a 720p, 1080p and 1440p window at the Medium menu size, at most what Auto gives at the Large menu size
float fps_scale(const ui::Ctx& c) {
    if (opts.fps_size < 1 || opts.fps_size > 3) return c.s;
    static const float fixed[] = {1.0f, 1.5f, 2.0f};
    return std::min(fixed[opts.fps_size - 1], c.h / 720.0f * 1.3f);
}

/// The FPS counter, in the corner the FPS counter position row chooses (the safe area's; under the banner at the top right
/// while the menu is open, unless it fits beside the menu's column on a very wide window). The number as it always looked:
/// green outlined bold, "FPS" small beside it, the frame generation line under them, no plate.
/// Past FPS (the row's levels, fps_stats.h), a tidy column under it, aligned to the same edge, with the same soft-shadowed
/// text and no plate either: the frame time (green, amber or red against the cap's) and the 1% low; the graph of the last
/// 4 s, a thin line over a soft fill, one column a frame span with its slowest frame (a stutter never falls between two), a
/// faint dashed line at the cap's frame time, red ticks over frames past twice it; the Breakdown, where the time goes
/// stacked in the graph's columns, its legend with the values, the GPU's time and the stutters' causes (their columns get a
/// red tick too). Dev adds the renderer's own numbers, and at the foot the version, the CPU, GPU and driver.
void draw_fps(ui::Ctx& c, bool under_banner) {
    namespace fs = fps_stats;
    int level = fs::level_of(opts.show_fps);
    const float s = fps_scale(c), big = 28 * s, small = 13 * s, label = 12 * s;
    const ImU32 green = ui::rgba(72, 255, 110), ink = ui::kInkBright, dim = ui::kSoft, soft = ui::kInk;
    const Tab num(c.f.strong, big), tab(c.f.strong, small), lab(c.f.strong, label);
    const float nw = num.width(fps_text), lw = ui::size_of(c.f.strong, small, "FPS").x;
    const float sw = fps_sub[0] ? tab.width(fps_sub) : 0;
    const float gw = (fs::level_of(opts.show_fps) >= fs::kBreakdown ? 280 : 208) * s;   // (the column's width from the graph on; wider with the lanes)
    // (while the menu is open: the top right under the banner, the number and the frame time only, unless the window is so much
    // wider than 16:9 that the column fits beside the menu's, in its own corner)
    const bool beside = menu_ox >= (level >= fs::kGraph ? gw : nw + lw) + 2 * c.safe + 8 * s;
    int corner = std::clamp(opts.fps_corner, 0, 3);
    if (under_banner && !beside) corner = 0, level = std::min(level, (int)fs::kFrameTime);
    const bool left = corner & 1, bottom = corner >= 2;
    // (the column's height, to anchor it at the bottom)
    const float row = 17 * s, gh = 50 * s, lh = 16 * s;
    float h = 32 * s + (fps_sub[0] ? row : 0);
    if (level >= fs::kFrameTime && fps_ms_text[0]) h += row;
    if (level >= fs::kGraph) h += 8 * s + gh + 4 * s;
    const bool rt_lane = fps_render_thread_on();   // (no render thread, threaded rendering off: no lane, no legend section)
    if (level >= fs::kBreakdown) h += (rt_lane ? 36 * s + 6 * lh : 0) + 10 * s + 11 * lh + 12 * s;   // (the render lane, the legend's rows)
    // (the Dev lines the details page leaves on, laid out by their width: VRAM on a row of its own, the rest two to a row while the
    // name and the value fit in half the column, a row of their own when not ("2089, 3.9 GB"). A line that went wide stays wide
    // until it fits with room to spare: its value changes every half second, and it would jump between the two)
    struct DevRow { int a, b; };   // (b: the right half's line; -1 a row of its own, -2 the left half alone)
    static DevRow dev_layout[fs::kDevLines];
    static bool dev_wide[fs::kDevLines];
    int dev_shown = 0, dev_rows = 0;
    if (level >= fs::kDev) {
        const float room = gw * 0.5f - 8 * s;
        int pending = -1;
        for (int i = 0; i < fs::kDevLines; i++) dev_shown += opts.fps_dev_show[i] != 0;
        if (opts.fps_dev_show[fs::kVram]) dev_layout[dev_rows++] = {fs::kVram, -1};
        for (int g : fs::kDevGrid) {
            if (!opts.fps_dev_show[g]) continue;
            const float need = lab.width(fs::dev_short(g)) + tab.width(fps_dev_text[g]) + 8 * s;
            dev_wide[g] = need > room || (dev_wide[g] && need > room * 0.85f);
            if (dev_wide[g]) dev_layout[dev_rows++] = {g, -1};
            else if (pending < 0) pending = g;
            else dev_layout[dev_rows++] = {pending, g}, pending = -1;
        }
        if (pending >= 0) dev_layout[dev_rows++] = {pending, -2};
    }
    if (level >= fs::kDev && dev_shown) h += 6 * s + dev_rows * lh;
    // (the footer, under everything: the version, the CPU, the GPU and its driver, what the counter ran on: at Dev, or at every
    // level with Version and hardware at every level; the CPU, GPU and driver, and render rows turn theirs off)
    const bool footer = level >= fs::kDev || opts.fps_version_always;
    // (the footer's lines, by their toggles: 0 the version, 1 the CPU, 2-3 the GPU and its driver, 4-5 the render size and the
    // upscaler (fps_render_lines))
    int foot_lines[6], foot = 0;
    if (footer) {
        foot_lines[foot++] = 0;
        if (opts.fps_dev_show[fs::kDevLines]) foot_lines[foot++] = 1, foot_lines[foot++] = 2, foot_lines[foot++] = 3;
        if (opts.fps_dev_show[fs::kDevLines + 1]) foot_lines[foot++] = 4, foot_lines[foot++] = 5;
    }
    if (foot) h += 6 * s + foot * lh;
    // (a column taller than the window gives up the footer's last lines first, the render lines, then the hardware's: the
    // counter's own numbers keep their place at either anchor)
    while (foot > 1 && h > c.h - 2 * c.safe) foot--, h -= lh;
    const bool render_lines = std::find(foot_lines, foot_lines + foot, 4) != foot_lines + foot;
    const float edge = left ? c.safe : c.w - c.safe;
    const float top = bottom ? c.h - c.safe - h : under_banner && page != 5 && !beside ? banner_h(c) + 10 * s : c.safe;
    // (x for a width at the column's edge)
    const auto at = [&](float w) { return left ? edge : edge - w; };
    // (the number's colour: at FPS the classic green whatever the rate, the counter as it always was; from Frame time on
    // green at the cap's rate, amber under it, red under two thirds of it, as the frame time beside it)
    const double target = fps_target_ms();   // (0: none, Uncapped: the colours against the console's 60, no line)
    const ImU32 grade_col[3] = {green, ui::rgba(255, 200, 60), ui::rgba(255, 95, 80)};
    const ImU32 num_col = level >= fs::kFrameTime && fps_rate_now > 0 ? grade_col[fs::rate_grade(fps_rate_now, target)] : green;
    {   // (the number and "FPS", as they always looked: outlined, the number's digits on even steps)
        const float x = at(nw + 4 * s + lw), o = std::max(1.0f, s);
        for (int dy = -1; dy <= 1; dy++)
            for (int dx = -1; dx <= 1; dx++)
                if (dx || dy) {
                    float gx = x;
                    char one[2] = {0, 0};
                    for (const char* q = fps_text; *q; q++) {
                        one[0] = *q;
                        const float adv = ui::size_of(c.f.strong, big, one).x;
                        c.d->AddText(c.f.strong, big, ImVec2(gx + (num.digit - adv) * 0.5f + dx * o, top + dy * o), ui::rgba(0, 0, 0, 230), one);
                        gx += num.digit;
                    }
                    c.d->AddText(c.f.strong, small, ImVec2(x + nw + 4 * s + dx * o, top + 14 * s + dy * o), ui::rgba(0, 0, 0, 230), "FPS");
                }
        float gx = x;
        char one[2] = {0, 0};
        for (const char* q = fps_text; *q; q++) {
            one[0] = *q;
            const float adv = ui::size_of(c.f.strong, big, one).x;
            c.d->AddText(c.f.strong, big, ImVec2(gx + (num.digit - adv) * 0.5f, top), num_col, one);
            gx += num.digit;
        }
        c.d->AddText(c.f.strong, small, ImVec2(x + nw + 4 * s, top + 14 * s), num_col, "FPS");
    }
    float y = top + 32 * s;
    if (fps_sub[0]) tab.draw(c.d, at(sw), y, soft, fps_sub, s), y += row;
    if (level >= fs::kFrameTime && fps_ms_text[0]) {   // ("16.7 ms" coloured by its distance from the cap's frame time, "1% low 20.1 ms" beside it)
        const ImU32 ms_col = grade_col[fps_ms_now > 0 ? fs::rate_grade(1000.0 / fps_ms_now, target) : 0];
        const float mw = tab.width(fps_ms_text), gap = 10 * s, low_w = tab.width(fps_low_text);
        const float x = at(mw + gap + low_w);
        tab.draw(c.d, x, y, ms_col, fps_ms_text, s);
        tab.draw(c.d, x + mw + gap, y, soft, fps_low_text, s);
        y += row;
    }
    if (foot) {   // (the footer, at the column's foot: the version, as the banner says it; at Dev the CPU, the GPU, its driver. A line
        // too long for the column's width loses its end)
        static std::string cpu, gpu, drv, fit[6], fit_lines[2];
        static const std::string ver = std::string("Longshot ") + version_text(LONGSHOT_VERSION);
        static float fit_w = 0;
        if (gpu.empty()) cpu = hardware_cpu_name(bug_report::cpu_name()), gpu = hardware_gpu_name(device_name_text()), drv = driver_text(), fit_w = 0;
        const auto shorten = [&](std::string t, float room) {
            if (lab.width(t.c_str()) <= room) return t;
            while (!t.empty() && lab.width((t + "...").c_str()) > room) {
                t.pop_back();
                while (!t.empty() && ((unsigned char)t.back() & 0xC0) == 0x80) t.pop_back();
            }
            while (!t.empty() && t.back() == ' ') t.pop_back();
            return t + "...";
        };
        if (fit_w != gw) {
            fit_w = gw;
            fit[0] = shorten(ver, gw);
            fit[1] = shorten(cpu.empty() ? "-" : cpu, gw);
            fit[2] = shorten(gpu.empty() ? "-" : gpu, gw);
            fit[3] = shorten(drv.empty() ? "-" : drv, gw);
            fit[4] = shorten(fit_lines[0], gw), fit[5] = shorten(fit_lines[1], gw);
        }
        if (render_lines) {   // (the render size and the upscaler change in play: made again when their text does)
            upscale_route::want();   // (the drawing paths publish what they drew while this shows)
            static int64_t render_at = 0;
            const int64_t now_at = fps_clock();
            if (!render_at || now_at < render_at || now_at - render_at >= fs::kSecond / 4) {
                render_at = now_at;
                std::string now[2];
                fps_render_lines(now);
                if (now[0] != fit_lines[0] || now[1] != fit_lines[1])
                    fit_lines[0] = now[0], fit_lines[1] = now[1], fit[4] = shorten(now[0], gw), fit[5] = shorten(now[1], gw);
            }
        }
        float fy = top + h - foot * lh;
        for (int i = 0; i < foot; i++) {
            const std::string& t = fit[foot_lines[i]];
            lab.draw(c.d, at(lab.width(t.c_str())), fy + 1 * s, soft, t.c_str(), s), fy += lh;
        }
    }
    if (level < fs::kGraph) return;
    // (the graph)
    constexpr int kCols = 64;   // (wider columns, the lanes' parts readable)
    static fs::Frame col[kCols];
    static bool mark[kCols];
    // (the columns from the ring at most 60 times a second: at the cap Uncapped's 1000 fps, 4 s of frames each present cost
    // more than the drawing; a 4 s graph moves a column every 40 ms)
    static double topms = 0, scroll = 0;
    static int64_t graph_at = 0;
    if (const int64_t now = fps_clock(); now - graph_at >= fs::kSecond / 60 || now < graph_at) {
        graph_at = now;
        (void)fps_graph(now, kCols, col, mark, &scroll);   // (fixed slots, scrolled by how far into the newest one now is)
        static float ms[kCols];   // (the scale from the usual frame, not the slowest: a spike past the top is drawn at it, and marked)
        int k = 0;
        for (int i = 0; i < kCols; i++)
            if (col[i].ms > 0) ms[k++] = col[i].ms;
        // (up at once, down slowly, so the whole graph does not rescale with each frame that scrolls out: 0.5% a 60th of a second,
        // whatever the frame rate the counter is drawn at)
        const double want = fs::graph_top(target, fs::typical_ms(ms, k));
        static int64_t decayed_at = 0;
        const double ticks = decayed_at && now > decayed_at ? std::min(60.0, (now - decayed_at) / (fs::kSecond / 60.0)) : 1.0;
        decayed_at = now;
        topms = want >= topms ? want : std::max(want, topms * std::pow(0.995, ticks));
    }
    const bool parts = level >= fs::kBreakdown;
    const float x0 = at(gw), x1 = x0 + gw, gy0 = y + 8 * s, gy1 = gy0 + gh;
    const float cw = gw / kCols, py = (float)(gh / topms);
    const float thin = std::max(1.0f, 1.75f * s);
    const ImU32 line_col = ui::rgba(130, 240, 150), fill_top = ui::rgba(120, 225, 140, 80), fill_bot = ui::rgba(120, 225, 140, 0);
    // (the floor: a faint line; the cap's frame time: a dashed one, its value at the inner end. The dashes are drawn last, over
    // the columns and the line, with a dark line under them: in view over any part's colour)
    c.d->AddLine(ImVec2(x0, std::floor(gy1) + 0.5f), ImVec2(x1, std::floor(gy1) + 0.5f), ui::rgba(255, 255, 255, 60), std::max(1.0f, s));
    const auto cap_line = [&](float ty) {
        const float dash = 4 * s, gap = 3 * s, w = std::max(1.0f, 1.25f * s);
        c.d->AddLine(ImVec2(x0, ty + w), ImVec2(x1, ty + w), ui::rgba(0, 0, 0, 140), w);
        for (float x = x0; x < x1; x += dash + gap)
            c.d->AddLine(ImVec2(x, ty), ImVec2(std::min(x + dash, x1), ty), ui::rgba(255, 255, 255, 230), w);
    };
    const float cap_y = target > 0 ? std::floor(gy1 - (float)target * py) + 0.5f : -1;   // (Uncapped without V-Sync: no line)
    {
        // (the scale's two values outside the graph, on its inner side: the cap's frame time at its line, the top at the top)
        char t[16];
        if (target > 0) {
            const float ty = cap_y;
            snprintf(t, sizeof t, "%.1f", target);
            lab.draw(c.d, left ? x1 + 5 * s : x0 - 5 * s - lab.width(t), ty - label * 0.55f, ui::rgba(235, 235, 235), t, s);
        }
        snprintf(t, sizeof t, topms < 10 ? "%.1f" : "%.0f", topms);
        lab.draw(c.d, left ? x1 + 5 * s : x0 - 5 * s - lab.width(t), gy0 - label * 0.55f, ui::rgba(200, 200, 200), t, s);
    }
    // (the soft fill: a column each, fading down; then the line over it, broken where a column had no frame, a faint dark line
    // under it for the bright scenes. with the Breakdown, each column its frame's parts stacked instead of the fill, and
    // with a render thread a lane under the graph on the same time axis, the render thread's frame)
    static ImVec2 pts[kCols];
    const auto yv = [&](float ms) { return std::max(gy0, gy1 - ms * py); };
    const auto cx_of = [&](int i) { return x0 + (i + 0.5f - (float)scroll) * cw; };   // (scrolled smoothly)
    // (the parts' colours, one meaning in every lane: blue the game's work, red the waits for the GPU, purple the render thread,
    // grey the pacing and idle; the lighter shade of a family its smaller part)
    static const ImU32 part_col[fs::kParts] = {ui::rgba(96, 160, 232), ui::rgba(160, 200, 245), ui::rgba(246, 150, 130),
                                                ui::rgba(120, 120, 120), ui::rgba(168, 132, 230), ui::rgba(232, 72, 60),
                                                ui::rgba(56, 108, 196)};
    static const char* const names[fs::kParts] = {"Game", "Renderer", "GPU present", "Pacing", "Render thread", "GPU fence",
                                                  "Game's main thread"};
    static const bool part_waits[fs::kParts] = {false, false, true, false, true, true, true};   // (under the legend's "Waiting on")
    static const int order[fs::kParts] = {fs::kGame, fs::kRender, fs::kWaitMain, fs::kWaitRender, fs::kWaitGpu, fs::kGpuWait,
                                          fs::kPace};
    static const ImU32 rt_col[fs::kRtParts] = {ui::rgba(168, 132, 230), ui::rgba(232, 72, 60), ui::rgba(110, 110, 110)};
    static const char* const rt_names[fs::kRtParts] = {"Recording", "GPU slot", "Idle"};
    const auto alpha = [](ImU32 c, int a) { return (c & 0x00FFFFFF) | ((ImU32)a << 24); };
    c.d->PushClipRect(ImVec2(x0, gy0 - 8 * s), ImVec2(x1, gy1 + 1), true);
    if (parts)
        for (int i = 0; i < kCols; i++) {
            if (col[i].ms <= 0) continue;
            const float l = cx_of(i) - cw * 0.5f + 0.5f, r = l + cw - 0.5f;   // (a hairline between columns)
            float yb = gy1;
            for (int o = 0; o < fs::kParts && yb > gy0; o++) {
                const float hgt = col[i].part[order[o]] * py;
                if (hgt <= 0) continue;
                const float yt = std::max(gy0, yb - hgt);
                c.d->AddRectFilled(ImVec2(l, yt), ImVec2(r, yb), alpha(part_col[order[o]], 190));
                yb = yt;
            }
        }
    // (the columns with a frame, joined across those without: a slow stretch has fewer frames than columns)
    int n = 0;
    for (int i = 0; i < kCols; i++)
        if (col[i].ms > 0) pts[n++] = ImVec2(cx_of(i), yv(col[i].ms));
    if (n >= 2 && !parts) {   // (the fill: a quad under each segment, its colour at the line fading to nothing at the floor)
        const ImVec2 uv = ImGui::GetFontTexUvWhitePixel();
        c.d->PrimReserve((n - 1) * 6, (n - 1) * 4);
        for (int k = 0; k + 1 < n; k++) {
            const ImDrawIdx i0 = (ImDrawIdx)c.d->_VtxCurrentIdx;
            c.d->PrimWriteVtx(pts[k], uv, fill_top);
            c.d->PrimWriteVtx(pts[k + 1], uv, fill_top);
            c.d->PrimWriteVtx(ImVec2(pts[k + 1].x, gy1), uv, fill_bot);
            c.d->PrimWriteVtx(ImVec2(pts[k].x, gy1), uv, fill_bot);
            c.d->PrimWriteIdx(i0), c.d->PrimWriteIdx((ImDrawIdx)(i0 + 1)), c.d->PrimWriteIdx((ImDrawIdx)(i0 + 2));
            c.d->PrimWriteIdx(i0), c.d->PrimWriteIdx((ImDrawIdx)(i0 + 2)), c.d->PrimWriteIdx((ImDrawIdx)(i0 + 3));
        }
    }
    if (n == 1) pts[n++] = ImVec2(pts[0].x + 1, pts[0].y);
    if (n >= 2) {
        static ImVec2 under[kCols];
        for (int k = 0; k < n; k++) under[k] = ImVec2(pts[k].x, pts[k].y + std::max(1.0f, s));
        c.d->AddPolyline(under, n, ui::rgba(0, 0, 0, 150), ImDrawFlags_None, thin + std::max(1.0f, s));
        c.d->AddPolyline(pts, n, line_col, ImDrawFlags_None, thin);
    }
    if (cap_y > gy0) cap_line(cap_y);
    // (red ticks: spikes, frames past twice the cap's and half again the graph's usual (a steady slow stretch is not a row of
    // them), and with the Breakdown the frames that built shaders or left draws out. A frame's tick is decided once, the first
    // time a column shows it, and kept while it scrolls by: decided again at every drawing from the columns on screen, a frame
    // near the line went on and off as others scrolled in and out and the scale settled)
    float usual = 0;
    {
        int k = 0;
        for (int i = 0; i < kCols; i++)
            if (col[i].ms > 0) usual += col[i].ms, k++;
        usual = k ? usual / k : 0;
    }
    static std::unordered_map<int64_t, bool> spike_of;   // (a frame's at_ns: its tick)
    if (spike_of.size() > 4 * kCols) {   // (the frames past the window's left end)
        int64_t oldest = INT64_MAX;
        for (int i = 0; i < kCols; i++)
            if (col[i].ms > 0) oldest = std::min(oldest, col[i].at_ns);
        for (auto it = spike_of.begin(); it != spike_of.end();) it = it->first < oldest ? spike_of.erase(it) : std::next(it);
    }
    for (int i = 0; i < kCols; i++) {
        if (col[i].ms <= 0) continue;
        auto [it, fresh] = spike_of.try_emplace(col[i].at_ns, false);
        if (fresh)   // (no target: past half again the usual)
            it->second = (col[i].ms > 2 * target && col[i].ms > 1.5f * usual) || col[i].ms > topms;
        if (it->second || (parts && mark[i])) {
            const float cx = cx_of(i);
            c.d->AddCircleFilled(ImVec2(cx, gy0 - 3 * s), 2.2f * s, ui::rgba(0, 0, 0, 120));
            c.d->AddCircleFilled(ImVec2(cx, gy0 - 3 * s), 1.6f * s, ui::rgba(240, 100, 85));
        }
    }
    c.d->PopClipRect();
    if (!parts) return;
    // (longshot) the render thread's lane: its frame in ms on the frame graph's scale (its own height), the work and the waits
    // stacked and idle left empty, so a column's height is what the render thread spent of the frame; the cap's line and the
    // top's value beside it, as the frame graph's
    const float lane_gap = 6 * s, rh = rt_lane ? 30 * s : 0;
    const float ry0 = gy1 + (rt_lane ? lane_gap : 0), ry1 = ry0 + rh, rpy = (float)(rh / topms);
    if (rt_lane) {
        const auto scale_label = [&](const char* t, float ty, ImU32 col_) {
            lab.draw(c.d, left ? x1 + 5 * s : x0 - 5 * s - lab.width(t), ty - label * 0.55f, col_, t, s);
        };
        c.d->AddLine(ImVec2(x0, std::floor(ry1) + 0.5f), ImVec2(x1, std::floor(ry1) + 0.5f), ui::rgba(255, 255, 255, 60), std::max(1.0f, s));
        {
            char t[16];
            if (target > 0) {
                const float ty = std::floor(ry1 - (float)target * rpy) + 0.5f;
                snprintf(t, sizeof t, "%.1f", target);
                scale_label(t, ty, ui::rgba(235, 235, 235));
            }
            snprintf(t, sizeof t, topms < 10 ? "%.1f" : "%.0f", topms);
            scale_label(t, ry0, ui::rgba(200, 200, 200));
        }
        c.d->PushClipRect(ImVec2(x0, ry0), ImVec2(x1, ry1 + 1), true);
        for (int i = 0; i < kCols && fps_rt_on; i++) {
            if (col[i].ms <= 0) continue;
            const float l = cx_of(i) - cw * 0.5f + 0.5f, r = l + cw - 0.5f;
            float yb = ry1;
            for (int k = 0; k < fs::kRtParts && yb > ry0; k++) {
                if (k == fs::kRtIdle) continue;   // (idle: the space above)
                const float hgt = col[i].rt[k] * rpy;
                if (hgt <= 0) continue;
                const float yt = std::max(ry0, yb - hgt);
                c.d->AddRectFilled(ImVec2(l, yt), ImVec2(r, yb), alpha(rt_col[k], 190));
                yb = yt;
            }
        }
        if (target > 0) {   // (over the lane's columns, as the frame graph's)
            const float ty = std::floor(ry1 - (float)target * rpy) + 0.5f;
            if (ty > ry0) cap_line(ty);
        }
        c.d->PopClipRect();
    }
    // (the legend: the frame's parts first, adding up to the frame time shown under the number, then the render thread's to the same
    // span on its own clock, the GPU's beside them; the render thread and the GPU run in parallel with the frame, not after it.
    // The waits under a "Waiting on" sub-heading of their own, which has no value)
    float by = ry1 + 10 * s;
    const float half_w = gw * 0.5f;
    const auto swatch = [&](float sx, ImU32 col) {
        c.d->AddRectFilled(ImVec2(sx, by + lh * 0.5f - 3 * s), ImVec2(sx + 6 * s, by + lh * 0.5f + 3 * s), col, 1.5f * s);
    };
    const auto cell = [&](int column, ImU32 dot, bool indent, const char* name, const char* value, ImU32 value_col) {
        const float cx0 = column < 0 ? x0 : x0 + column * half_w, cx1 = column < 0 ? x1 : cx0 + half_w - (column ? 0 : 8 * s);   // (-1: the whole width)
        float nx = cx0 + (indent ? 10 * s : 0);   // (indent: a part under "Waiting on")
        if (dot) swatch(nx, dot), nx += 10 * s;
        lab.draw(c.d, nx, by + 1 * s, soft, i18n::engine(name), s);
        tab.draw(c.d, cx1 - tab.width(value), by, value_col, value, s);
    };
    const auto header = [&](const char* t, const char* value, ImU32 value_col) {
        lab.draw(c.d, x0, by + 1 * s, ui::rgba(255, 255, 255, 200), i18n::engine(t), s);
        if (value) tab.draw(c.d, x1 - tab.width(value), by, value_col, i18n::engine(value), s);
        by += lh;
    };
    // (a sub-heading over the waits, without a value of its own: the values in the column are the parts, and they add up)
    const auto waiting_on = [&] {
        lab.draw(c.d, x0, by + 1 * s, soft, i18n::engine("Waiting on"), s);
        by += lh;
    };
    for (int o = 0; o < fs::kParts; o++) {   // (the work first, then the waits under their sub-heading, then the pacing)
        if (part_waits[order[o]] && (o == 0 || !part_waits[order[o - 1]])) waiting_on();
        cell(-1, part_col[order[o]], part_waits[order[o]], names[order[o]], fps_part_text[order[o]], ink);
        by += lh;
    }
    if (rt_lane) {
        header("Render thread", "in parallel", dim);
        for (int k = 0; k < fs::kRtParts; k++) {
            const bool waits = k == fs::kRtGpu;
            if (k == fs::kRtGpu) waiting_on();
            cell(-1, rt_col[k], waits, rt_names[k], fps_rt_text[k], ink);
            by += lh;
        }
    }
    header("GPU", "in parallel", dim);
    {
        char busy[48];
        snprintf(busy, sizeof busy, "%s  %s", fps_gpu_text, fps_gpu_busy_text);
        cell(-1, 0, false, "GPU time", busy, ink);
        by += lh;
    }
    c.d->AddLine(ImVec2(x0, std::floor(by + 3 * s) + 0.5f), ImVec2(x1, std::floor(by + 3 * s) + 0.5f), ui::rgba(255, 255, 255, 40), std::max(1.0f, s));
    by += 6 * s;
    const ImU32 red = ui::rgba(240, 100, 85);
    cell(0, 0, false, "Shaders built", fps_built_text, strcmp(fps_built_text, "0") ? red : dim);
    cell(1, 0, false, "Draws left out", fps_left_text, strcmp(fps_left_text, "0") ? red : dim);
    by += lh;
    if (level < fs::kDev || !dev_shown) return;
    // (Dev: the renderer's own numbers, for debugging; those the details page leaves on)
    c.d->AddLine(ImVec2(x0, std::floor(by + 3 * s) + 0.5f), ImVec2(x1, std::floor(by + 3 * s) + 0.5f), ui::rgba(255, 255, 255, 40), std::max(1.0f, s));
    by += 6 * s;
    const auto dev_cell = [&](int column, int i) {
        const bool alarm = (i == fs::kVram && fps_vram_over) || (i == fs::kSkipped && strcmp(fps_dev_text[i], "0") && strcmp(fps_dev_text[i], "-"));
        cell(column, 0, false, fs::dev_short(i), fps_dev_text[i], alarm ? red : ink);
    };
    for (int r = 0; r < dev_rows; r++) {   // (as laid out with the column's height, above)
        const DevRow& d = dev_layout[r];
        dev_cell(d.b == -1 ? -1 : 0, d.a);
        if (d.b >= 0) dev_cell(1, d.b);
        by += lh;
    }
}

/// The start-up screen: the logo, the wordmark, what the start is doing, a bar, on the Menu theme's dark. A little below the middle; what
/// is under the logo at 0.86 of the logo's scale. startup_fade, 0 to 1, darkens it all to black as it ends
/// A start-up screen's text in the menu's language (i18n::engine): its key's translation, filled with its values once
/// (vk_progress.h ProgressText: "%s / %s pipelines" with its counts, "about %d s left" with its seconds)
std::string startup_text(const ProgressText& t) {
    if (t.empty()) return "";
    return fill_format(i18n::engine(t.key.c_str()), t.vars);
}
void draw_startup(ui::Ctx& c) {
    StartupView v;
    {
        std::lock_guard lk(startup_mu);
        v = startup;
    }
    // (in the menu's language: the engine's strings, game/strings)
    const std::string left = startup_text(v.left), right = startup_text(v.right);
    v.title = startup_text(v.title), v.hint = startup_text(v.hint);
    const float s = c.s, w = c.w, h = c.h, cx = w * 0.5f, k = s * 0.86f;   // (k: the scale of what is under the logo)
    c.d->AddRectFilled(ImVec2(0, 0), ImVec2(w, h), ui::kStartBg);
    const float lh = 112 * s, top = h * 0.5f - 176 * s;
    for (int i = 40; i >= 1; i--) c.d->AddCircleFilled(ImVec2(cx, top + lh * 0.5f + 70 * s), h * 0.021f * i, ui::kStartGlow, 128);
    float aspect = 1;
    ImTextureData* logo = ui::logo(&aspect);
    if (logo) c.d->AddImage(logo->GetTexRef(), ImVec2(cx - lh * aspect * 0.5f, top), ImVec2(cx + lh * aspect * 0.5f, top + lh));
    float y = top + lh + 16 * s;
    ui::spaced(c, c.f.heading, 42 * k, ImVec2(cx, y), ui::kWordmark, "LONGSHOT", 6 * k);
    ui::text_centre(c, c.f.body, 14.5f * k, ImVec2(cx, y + 64 * k), ui::kDim, v.version.c_str());
    {   // (under it, as under the menu's version: a development run's name for what it tests, LONGSHOT_BUILD_NAME, so a
        // screenshot or a stream of the first start says which change it is)
        static const std::string run_name = getenv("LONGSHOT_BUILD_NAME") ? getenv("LONGSHOT_BUILD_NAME") : "";
        if (!run_name.empty())
            ui::text_centre(c, c.f.body, 13 * k, ImVec2(cx, y + 82 * k), ui::alpha(ui::kDim, 0.8f), run_name.c_str());
    }
    if (!v.title.empty()) {
        y += 120 * k;
        if (!v.step.empty()) {   // ("STEP 2 OF 2" as "Step 2 of 2")
            std::string step = v.step;
            for (size_t i = 1; i < step.size(); i++) step[i] = (char)tolower((unsigned char)step[i]);
            step = i18n::engine(step.c_str());
            ui::text_centre(c, c.f.body, 15 * k, ImVec2(cx, y), ui::kAccent, step.c_str());
        }
        ui::text_centre(c, c.f.heading, 24 * k, ImVec2(cx, y + 20 * k), ui::kInk, v.title.c_str());
        const float x0 = cx - 270 * k, x1 = cx + 270 * k, by = y + 64 * k;
        float under = by;
        if (v.fraction >= 0) {   // (the bar as a value cell: a dark cell, gold inside, the percentage on it)
            const float bh = 26 * k, in = 4 * k, fx = x0 + in + (x1 - x0 - 2 * in) * (float)std::min(v.fraction, 1.0);
            // (its corners: square in Classic; in Modern dark rounded around the fill's, ui::gold's, the same gap all round)
            const float r = ui::kRound > 0 ? ui::kRound * s + in : 0;
            c.d->AddRectFilled(ImVec2(x0, by), ImVec2(x1, by + bh), ui::kCellDark, r);
            c.d->AddRect(ImVec2(x0, by), ImVec2(x1, by + bh), ui::kEdge, r, 0, std::max(1.0f, s));
            if (fx > x0 + in) ui::gold(c, ImVec2(x0 + in, by + in), ImVec2(fx, by + bh - in));
            // (the percentage in the middle of the whole bar, drawn twice: dark ink where the gold is under it, light where the
            // empty bar is, each clipped to its part, so every letter keeps its contrast as the edge passes through it)
            const float split = std::max(fx, x0 + in);
            c.d->PushClipRect(ImVec2(x0, by), ImVec2(split, by + bh), true);
            ui::text_mid_centre(c, c.f.strong, 15 * k, cx, by + bh * 0.5f, ui::kGoldInk, v.pct.c_str());
            c.d->PopClipRect();
            c.d->PushClipRect(ImVec2(split, by), ImVec2(x1, by + bh), true);
            ui::text_mid_centre(c, c.f.strong, 15 * k, cx, by + bh * 0.5f, ui::kInk, v.pct.c_str());
            c.d->PopClipRect();
            under = by + bh;
        }
        const float px = 16.5f * k;
        ui::text(c, c.f.body, px, ImVec2(v.fraction >= 0 ? x0 : cx - ui::size_of(c.f.body, px, left.c_str()).x * 0.5f, under + 12 * k),
                 ui::kSoft, left.c_str());
        if (!right.empty())
            ui::text(c, c.f.body, px, ImVec2(x1 - ui::size_of(c.f.body, px, right.c_str()).x, under + 12 * k), ui::kSoft, right.c_str());
        if (!v.hint.empty()) ui::text_centre(c, c.f.body, 15.5f * k, ImVec2(cx, by + 92 * k), ui::kDim, v.hint.c_str());
    }
    if (const float f = startup_fade.load(std::memory_order_relaxed); f > 0)   // (the end: to black, the game's first frame next)
        c.d->AddRectFilled(ImVec2(0, 0), ImVec2(w, h), ui::rgba(0, 0, 0, (int)(std::min(f, 1.0f) * 255 + 0.5f)));
}

} // namespace

// (#1633) What modules ask the renderer (menu_module.h): the HDR row's hint, why HDR on stays SDR, which the device
// knows; the Motion controls row's text, which asks the host about the controller; the display rows' (menu/display.cpp)
// V-Sync switch for the run, whether the window needs scaling and a filter's name; whether the game presents Native HDR
// (menu/crt.cpp); Test vibration's press, the host's rumble_test (as a strength change gives)
const char* hdr_sdr_hint(int v, int variant) { return hn_hdr(v, variant); }
const char* display_vsync_env() { return vsync_env(); }
bool display_filter_needed() { return filter_needed(); }
const char* display_upscale_text(int v) { return tx_upscale(v); }
const char* menu_dlss_why_text(int why) { return dlss_why_text(why); }
void menu_row_top(const int* value, int hi) {
    for (Row& r : rows)
        if (r.value == value) r.hi = hi;
}
void menu_save_options() {
    save();
}
void menu_redraw() { menu_refresh = true; }
const char* menu_version() { return LONGSHOT_VERSION; }
/// (as the restart question's Restart now: the window closes, then the game starts again, host/hos_relaunch.c)
void menu_restart_game() {
    logf("menu: restart");
    open_now = false;
    PostMessageA(app_window(), WM_APP + 9, 0, 0);   // (no window, HOS_HEADLESS: the main thread's wait takes it, host/posix/display_sdl.c)
}
void menu_quit_game() {
    if (const HWND window = app_window()) PostMessageA(window, WM_CLOSE, 0, 0);
}
bool menu_on_tab(const char* tab) {
    // (the menu system mod's page on screen: the one whose rows it read in the last half second)
    if (!open_now.load() || page != 0 || mods_now_ns() - page_read_ns.load() > 500000000LL) return false;
    std::lock_guard lk(page_read_mu);
    return page_read == tab;
}
const char* motion_gyro_text(int v) { return tx_gyro(v); }
void menu_rumble_test() {
    if (host && host->rumble_test) host->rumble_test();
}
// (longshot, issue 1113) the input recordings' rows (menu/input_recording.cpp): the host's input_record, input_play and
// input_status (host/input_movie.c)
static const char* input_refused;
static bool input_status_stale = true;   // (a start or a stop: asked again at once)
MenuInputStatus menu_input_status() {
    // (asked by many rows' cells and shown hooks each frame: the host's answer kept for 50 ms, its lock taken once)
    static MenuInputStatus kept;
    static std::chrono::steady_clock::time_point at;
    const auto now = std::chrono::steady_clock::now();
    if (!input_status_stale && now - at < std::chrono::milliseconds(50)) return kept;
    input_status_stale = false, at = now;
    MenuInputStatus s;
    static char why[128];
    if (host && host->input_status) {
        MkwVkInputStatus h{};
        host->input_status(&h);
        s.mode = h.mode, s.started = h.started, s.held = h.held, s.diverged = h.diverged;
        s.frame = h.frame, s.end = h.end, s.syncs = h.syncs, s.largest = h.largest;
        snprintf(s.path, sizeof s.path, "%s", h.path);
        snprintf(why, sizeof why, "%s", h.why);
    }
    s.refused = input_refused ? input_refused : why[0] ? why : nullptr;   // (or why the host gave the last one up)
    kept = s;
    return s;
}
void menu_input_record(int start) {
    if (!host || !host->input_record) return;
    input_refused = nullptr, input_status_stale = true;
    if (!host->input_record(start) && start) input_refused = "A recording or a playback is running: stop it first.";
}
/// The recordings folder's files, newest first, asked of the host at most once a second (the page draws every frame)
const char* menu_input_recording(int index) {
    static std::vector<std::string> files;
    static std::chrono::steady_clock::time_point at;
    static bool have;
    const auto now = std::chrono::steady_clock::now();
    if (!have || now - at > std::chrono::seconds(1)) {
        files.clear();
        char path[1024];
        for (int i = 0; i < 32 && host && host->input_recording && host->input_recording(i, path, sizeof path); i++)
            files.emplace_back(path);
        have = true, at = now;
    }
    return index >= 0 && index < (int)files.size() ? files[index].c_str() : nullptr;
}
static void input_play(int start, int index) {
    if (!host || !host->input_play) return;
    static const int syncs[] = {0, 1, 60, 300};   // (Drift correction: Off, every update, every second, every 5 s)
    const char* path = index >= 0 ? menu_input_recording(index) : nullptr;
    if (start && index >= 0 && !path) return;
    const int r = host->input_play(start, syncs[std::clamp(opts.input_replay_sync, 0, 3)], path);
    input_status_stale = true;
    if (start && r == 1 && open_now.load()) {   // (the game in view while it plays: the menu closes)
        open_now = false;
        menu_refresh = true;
    }
    input_refused = !start || r == 1 ? nullptr
                    : r == -1      ? "That recording could not be played (made from the game's start, or not a recording)."
                    : r == -2      ? "That recording starts on a map no teleport goes to: go there first."
                                   : "A recording or a playback is running: stop it first.";
}
void menu_input_play(int start) { input_play(start, -1); }
void menu_input_play_file(int index) { input_play(1, index); }

void startup_fade_to(float f) { startup_fade.store(f, std::memory_order_relaxed); }

// (longshot) The Upscaler row's one-time questions: NVIDIA's NGX started (dlss_probe), AMD's FSR 4 loaded
// (fsr4_probe), Intel's XeSS context made once (xess_probe), FSR 3.1's GPU check. Asked at the menu's first open, on the
// frame's thread, NGX's start alone holds that frame about 3 s: the game stands still and its sound runs on, out of
// step with a cutscene. So they are asked once on a thread of their own while the start-up screen shows, where nobody waits on
// them; each is locked and asked once (ngx_init, fsr4's load, fsr3::supported's static), so the menu's own calls at its
// open return at once, or wait for the rest of the one under way.
static void probe_upscalers_soon() {
    static std::once_flag once;
    std::call_once(once, [] {
        if (!dev.device) return;
        std::thread([] {
            const auto t0 = std::chrono::steady_clock::now();
            dlss_probe();
            dlss_fg_probe();   // (after DLSS's own answer: whether the Frame generation by row offers DLSS FG)
            fsr4_probe();
            xess_probe();
            (void)fsr3::supported();
            logf("menu: the upscalers asked in the background while the start-up screen shows (%.0f ms)",
                 std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count());
        }).detach();
    });
}

void upscalers_probe_start() { probe_upscalers_soon(); }

void startup_screen(const StartupView* view) {
    if (!view) {
        startup_on.store(false, std::memory_order_release);
        startup_fade.store(0, std::memory_order_relaxed);
        return;
    }
    StartupView v = *view;
    if (v.version.empty()) v.version = version_text(LONGSHOT_VERSION);   // ("v2.0.5"; "v2.0.5 dev" between releases)
    {
        std::lock_guard lk(startup_mu);
        startup = v;
    }
    startup_on.store(true, std::memory_order_release);
    probe_upscalers_soon();
}

static bool first_start = false;   // (menu_init: no options file yet. menu_first_start_for_gpu picks the preset for the card)
static bool start_pass = false;   // (menu::starting: apply_first_snapshot's pass over the appliers)
/// (#2434 d, f) The snapshot the host handed over before the start, over the lines read: the environment's values the game
/// holds for this run (HOS_REALTIME_STEP, RX_VK_PACE, HOS_OUTPUT_RES...). A start pass over the modules' appliers, which
/// take their fields and run no effect (menu_init's own steps follow); the rows no applier takes as a line read sets them.
/// A field that takes a restart: the start's value
static void apply_first_snapshot() {
    struct Field {
        const char* key;
        int now, start;
    };
    const Field fields[] = {
#define LS_FIELD(name, key) {key, first_now.name, first_at_start.name},
        LS_SETTINGS_INTS(LS_FIELD)
#undef LS_FIELD
    };
    for (const Field& f : fields)
        for (Row& r : rows) {
            if (!r.value || r.heading || r.value == &opts.game_lang || (r.setting && r.setting->unsaved) || strcmp(ini_key(r), f.key) ||
                menu::settings_applier_owns(f.key))
                continue;
            *r.value = std::min(std::max(r.restart ? f.start : f.now, r.lo), r.hi);
        }
    start_pass = true;
    for (const menu::SettingsApplier& a : menu::settings_appliers()) a.apply(first_now, first_at_start);
    start_pass = false;
    if (first_at_start.output_res_w > 0 && first_at_start.output_res_h > 0) {
        char size[32];
        snprintf(size, sizeof size, "%dx%d", first_at_start.output_res_w, first_at_start.output_res_h);
        opts.output_res = parse_output(size);
    }
}
void menu_init() {
    static bool done;
    if (done) return;
    done = true;
    bool has_options = false;
    bool has_output = false;   // (an output_res= line: the Output resolution chosen; none: hos_output_default, as the host)
    bool has_memory_budget = false;   // (a file from before memory_budget: its preset's)
    // (#2434 d: the game owns the file, read at its start and moved from older versions there: its lines are read here as
    // they were from the file. Else the file's own, each line whole: a line too long for the buffer is left out)
    std::vector<std::string> file_lines;
    bool has_file = false;
    if (host && host->game_options_key && host->game_options_value) {
        for (int i = 0; const char* k = host->game_options_key(i); i++) {
            char v[4096];
            host->game_options_value(k, v, sizeof v);
            file_lines.push_back(std::string(k) + "=" + v + "\n");
        }
        has_file = !file_lines.empty();
    }
    if (has_file) {
        char line[4096];
        bool has_resolution = false;
        bool has_vibration = false;   // (longshot: an options file from before the Vibration row has no vibration= line)
        bool v2 = false;
        int version = 0;
        int old_dynres = -1;   // (the row before Resolution: 0, the full scale, is its 100%; 1 is Auto)
        bool menu_auto = false;   // (menu_size=0, the Menu size Auto there was before: Medium, not the Small the row's clamp gives)
        for (const std::string& l : file_lines) {
            snprintf(line, sizeof line, "%s", l.c_str());
            char* eq = strchr(line, '=');
            if (!eq) continue;
            *eq = 0;
            // (a file with only the builder's Compile shaders in it, compile_shaders=, which longshot-builder writes into a new
            // folder before the game ever started: still a first start, so Auto (this PC) chooses as it would with no file)
            has_options |= strcmp(line, "compile_shaders") != 0;
            for (Row& r : rows) {
                if (!r.value || r.value == &opts.game_lang || (r.setting && r.setting->unsaved) || strcmp(line, ini_key(r))) continue;
                const int v = atoi(eq + 1);
                *r.value = r.value == &opts.output_res ? parse_output(eq + 1) : std::min(std::max(v, r.lo), r.hi);
            }
            if (!strncmp(line, "toggle_", 7))
                for (int i = 0; i < HOS_KEY_N; i++)
                    if (has_toggle(i) && !strcmp(line + 7, bind_names[i])) {
                        char* end;
                        const long value = strtol(eq + 1, &end, 10);
                        while (*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') end++;
                        toggle_set(i, end != eq + 1 && !*end && value == 1);
                    }
            has_resolution |= !strcmp(line, "resolution");
            has_vibration |= !strcmp(line, "vibration");   // (longshot)
            has_output |= !strcmp(line, "output_res");
            v2 |= !strcmp(line, "options_version");
            if (!strcmp(line, "options_version")) version = atoi(eq + 1);
            if (!strcmp(line, "dynamic_resolution")) old_dynres = atoi(eq + 1);
            if (!strcmp(line, "menu_size") && atoi(eq + 1) == 0) menu_auto = true;
            if (!strcmp(line, "auto_for")) auto_for = strtoull(eq + 1, nullptr, 16);
            if (!strcmp(line, "gpu_device_id")) gpu_saved_card.assign(eq + 1, strcspn(eq + 1, " \t\r\n"));   // (menu_set_gpu_count)
            if (!strcmp(line, "auto_tuned")) auto_tuned = strtoull(eq + 1, nullptr, 16);
            if (!strcmp(line, "auto_steps")) {
                int steps = 0, down = 0;
                if (sscanf(eq + 1, "%d,%d", &steps, &down) == 2)
                    auto_tuning.steps = std::max(steps, 0), auto_tuning.went_down = down != 0;
            }
            if (!strcmp(line, "memory_budget")) opts.budget = std::min(std::max(atoi(eq + 1), 0), 5), has_memory_budget = true;
            if (!strcmp(line, "microphone_device")) {   // (longshot: the microphone, by its name)
                mic_want = mic_key(eq + 1);
            }
            if (!strcmp(line, "audio_output_device_id")) output_want = output_id_key(eq + 1);
            if (!strcmp(line, "audio_output_device_name")) output_saved_name = output_name_key(eq + 1);
            if (!strcmp(line, "fullscreen_monitor_id")) monitor_want = monitor_choice::id_key(eq + 1);
            if (!strcmp(line, "fullscreen_monitor_name")) monitor_saved_name = output_name_key(eq + 1);
        }
        // (the saved microphone by its name, not its place; the host told the row's choice. Off or the default: no list, no SDL
        // audio at the start)
        refresh_outputs();
        if (can_outputs()) host->audio_output_select(output_want.c_str());
        refresh_monitors();
        if (can_monitors()) host->monitor_select(monitor_want.c_str());
        if (!mic_want.empty()) refresh_mics();
        else {
            if (opts.mic >= 2) opts.mic = 1;
            mic_tell_host();
        }
        if (!has_resolution && old_dynres >= 0) opts.resolution = old_dynres ? 0 : 1;
        if (menu_auto) opts.menu_size = 2;
        // (longshot) Rumble strength's Off, from before the Vibration row: Vibration Off, at the strength it had by default
        if (!has_vibration && opts.rumble <= 0) opts.vibration = 2, opts.rumble = 100;
        opts.vibration = std::min(std::max(opts.vibration, 0), 2);
        opts.rumble = rumble_step(opts.rumble);   // (a hand-edited 60: 50, on the arrows' steps)
        // (Game speed is Real time by default now: Per frame played at half speed at 30 fps, the "slow motion" players
        // reported. An options file from before kept the old default whether chosen or not: Real time for it too)
        if (!v2) opts.realtime = 1;
        // (Descriptor reuse is on by default from options_version 4: an older file wrote its 0 whether chosen or not, as
        // the off default it then was; on, it gives fewer stutters and a better 1% low)
        if (version < 4) opts.descriptor_reuse = 1;
        // (Esc opens the menu by default from options_version 5, as a PC game's pause menu: a file from before wrote its
        // Menu shortcut 0, Insert or F1, whether chosen or not, and moves to Insert, F1 or Esc, where Insert and F1 still
        // work. F1 only was chosen: kept)
        if (version < 5 && opts.menu_shortcut == 0) opts.menu_shortcut = 2;
        // (the Aspect ratio from options_version 6: a file from before wrote ultrawide=0, the 16:9 default then, whether
        // chosen or not. On a screen narrower than 16:9 host/hos_main.c starts the game at the monitor's shape for it
        // (host/hos_wide_size.h hos_aspect_on), and the row follows what the host started with: a picture narrower than
        // 16:9 there. On Linux too, where the menu has no screen size of its own. Not with HOS_ASPECT, a debugging switch
        // the host takes instead of the file: the shape it started with is then the switch's, not a move, and the next save
        // would keep a choice the player never made)
        if (version < 6 && opts.ultrawide == 0 && !getenv("HOS_ASPECT") && host && host->aspect_ratio) {
            const float started = host->aspect_ratio();
            if (started > 1.0f && started < 16.0f / 9.0f * 0.99f) opts.ultrawide = 1;
        }
        // (Sprint's Toggle is on by default from options_version 7: a file from before wrote toggle_sprint=0, the held
        // default then, whether chosen or not)
        if (version < 7) opts.sprint_toggle = 1;
    }
    toggle_set(HOS_KEY_SPRINT, opts.sprint_toggle != 0);   // (the host's as loaded: the default with no line)
    first_start = !has_options;
    sync_transition_autosave();
    const char* handheld_env = getenv("HOS_HANDHELD");   // (host/nn_applet.c handheld(): the environment over the file's)
    if (!has_output && !(handheld_env ? !env_value_off(handheld_env) : opts.handheld != 0)) {
        // (none chosen, a new install: the size host/nn_applet.c took at boot, the game's 2560x1440 or the main screen's where
        // it has fewer pixels (a Steam Deck's 1280x800), hos_output_default. Saved from now on, so the two never part.
        // HOS_OUTPUT_RES, below, is over it, as over a chosen one)
        uint32_t sw = 0, sh = 0, w = 0, h = 0;
        host_screen_size(&sw, &sh);   // (not known: 0 x 0, the game's 2560x1440)
        hos_output_default(sw, sh, &w, &h);
        opts.output_res = output_choice_of(w, h);
        logf("vk: the Output resolution: none chosen, %ux%u (the game's 2560x1440, or the screen's where smaller)", w, h);
    }
    // An opt-in profile for 4 GB cards: keep existing options authoritative, but make a first run usable on
    // low-VRAM hardware without requiring the menu to render first.
    if (!has_options && env_on("RX_VK_LOW_SPEC")) {
        apply_preset(1);
        opts.upscale = 0;
        opts.sharpness = 0;
    }
    if (opts.preset > 0 && !has_memory_budget) opts.budget = opts.preset;   // (a file from before memory_budget: its preset's)
    if (opts.preset == kAutoPreset && !has_memory_budget) opts.budget = 0;   // (Auto: its tier's, menu_auto_for_gpu)
    menu_debug_rows(opts.descriptor_reuse, opts.sampler_cache);   // (the Debug rows that apply in play: what was loaded)
    fps_level_now.store(fps_stats::level_of(opts.show_fps), std::memory_order_relaxed);
    output_field_show();   // (longshot: Custom output size, the size of the player's own, as the file has it)
    // (the environment over the saved rows, for this run only: env_override, save. #2434 d: the game's layer, in its
    // snapshot, over the lines read above: the rows take the snapshot's values, and the renderer keeps no layer of its own)
    if (have_first) apply_first_snapshot();
    sync_framegen_target();
    fsr4_set_model(opts.fsr4_model ? FSR4_MODEL_LITE : FSR4_MODEL_AUTO);
    outputs_sync();   // (the Aspect ratio follows the size read)
    restart_init();   // (what this run started with: the rows that take a restart differ from it once changed)
    menu_inited.store(true, std::memory_order_release);
}

/// (longshot) The Quality preset "Auto (this PC)", once the card is chosen (vk_main.cpp pick_device): the profile auto_settings.h
/// picks from the hardware. A first start (no options file yet) starts on it. With Auto on, the profile is applied when the
/// hardware it was chosen for changes (another card, its memory, the screen's size, a build with or without DLSS or FSR 4):
/// the fingerprint is kept in the options file (auto_for=). Changing a row yourself comes back to Custom, and then nothing here
/// touches the settings; the rows no preset sets (the Output resolution) leave it on Auto, and Auto never sets the Output
/// resolution. The VRAM budgets are no preset's: one rule by the card (texture_budget.h, mirror_budget.h). An older or
/// smaller card does not start with the full-size budget, which can lose the device at the first scene.
/// RX_VK_AUTO_PRESET=0: a first start keeps the defaults.
/// RX_VK_AUTO_PRESET_VRAM_MB=<n>: the card's memory taken as n MB, to try the choice for a smaller or larger card
void menu_auto_for_gpu(const VkPhysicalDeviceProperties& props, ::auto_settings::Hardware hw) {
    const bool first = first_start;
    first_start = false;
    if (const char* e = getenv("RX_VK_AUTO_PRESET_VRAM_MB")) hw.vram_mb = (uint32_t)atoll(e);
    auto_choice = ::auto_settings::choose(hw);
    const uint64_t fp = auto_fp = ::auto_settings::fingerprint(hw, props.vendorID, props.deviceID);
    if (first && (!env_int("RX_VK_AUTO_PRESET", 1) || env_on("RX_VK_LOW_SPEC"))) return;   // (off, or chosen already: menu_init)
    char hw_line[200];
    snprintf(hw_line, sizeof hw_line, "%s, %u MB of video memory, %s, screen %dx%d at %d Hz, %u MB of RAM, %d threads",
             props.deviceName, (unsigned)hw.vram_mb, hw.integrated ? "integrated" : "dedicated", hw.screen_w, hw.screen_h,
             hw.refresh_hz, (unsigned)hw.ram_mb, hw.threads);
    if (first) opts.preset = kAutoPreset;
    if (opts.preset != kAutoPreset) {
        logf("vk: Auto (this PC) would be: %s (%s)", auto_choice.why, hw_line);   // (for a bug report: what Auto would choose)
        return;
    }
    // (an options file from the VRAM budget row, set under Auto: memory_budget=0, the preset Auto's tier is again, for Minimum's
    // mip trimming: low_vram_texture_mips)
    if (opts.budget == 0) opts.budget = auto_choice.tier;
    if (fp == auto_for) {
        logf("vk: Auto (this PC): the settings chosen for this PC before (%s)", hw_line);
        return;
    }
    apply_auto();   // (the hardware changed)
    // (a row that takes a restart Auto sets, the Profile (docked), applies at the next start, a first start's too: host/hos_main.c
    // read it at boot, before the device, and this run keeps what menu_init recorded. It is Auto's, not the player's: closing the
    // menu does not ask to restart for it, as after Later. The row still says After restart, and a change of the player's own to
    // any restart row asks again, about all of them)
    {
        int now[mr::kMax];
        restart_values(now);
        if (restart_state.pending(now)) restart_state.choose_later(now);
    }
    save();   // (for the next start: host/nn_applet.c read handheld_profile and output_res once, at boot in host/hos_main.c, before this)
    logf("vk: Auto (this PC): %s: %s (%s)", first ? "first start" : "the hardware changed", auto_choice.why, hw_line);
}

// (the switches read once, at the first present: they are for the whole run, and each present asked twice)
int menu_vsync() { static const int run = env_on("RX_VK_FIFO") ? 1 : env_on("RX_VK_IMMEDIATE") ? 2 : 0; return run ? run : opts.vsync; }
/// (longshot) The Threaded rendering row, resolved once for the run (threaded_rendering.h): the row as the options file had it
/// at the start (menu_init, asked here too: a reader can come before the device is picked), the physical cores among the
/// logical processors the process may run on (usable_cores: its affinity mask, a core's SMT siblings counted once; the
/// logical count where the cores cannot be read) and, for Auto, whether the mode is safe on this run. Known at the start and
/// read here: the capture off (RX_VK_CAPTURE=0: a replay behind the game is right only from the capture),
/// RX_VK_LOW_SPEC, a frame dump (RX_VK_DUMP), a benchmark replay (RX_VK_BENCH), and buffer pools with no mirrors at all
/// (pools_mirrored: an integrated GPU where !f.discrete(), or RX_VK_MIRROR=0), asked last and only when Auto would otherwise
/// pick the threads, since it reads the device. When only mirrors are absent, without_mirrors(c, cores) keeps the recorder
/// thread alone at kAutoRecorderOnlyCores (6) or more physical cores while leaving the render thread off, and turns both off
/// below that threshold. Not known at the start, so not here: one pool refused its mirror or over the
/// mirrors' budget while the game runs (that needs the run-time fallback, which is not written). On is the player's word:
/// nothing is checked for it. Each reader takes its half: menu_render_thread, menu_recorder_thread
static const threaded::Choice& threaded_choice() {
    static const threaded::Choice choice = [] {
        menu_init();
        const unsigned cpus = usable_cpus(), cores = usable_cores();
        const char* capture = getenv("RX_VK_CAPTURE");
        // (vk_memory.cpp capture_on's reading: 0 none, anything else the capture)
        const char* unsafe = capture && atoi(capture) == 0 ? "RX_VK_CAPTURE" :
                             env_on("RX_VK_LOW_SPEC") ? "RX_VK_LOW_SPEC" : getenv("RX_VK_DUMP") ? "RX_VK_DUMP" :
                             getenv("RX_VK_BENCH") ? "RX_VK_BENCH" : nullptr;
        threaded::Choice c = threaded::choose(opts.threaded_rendering, cores, unsafe != nullptr);
        if (threaded::auto_picked(c) && !pools_mirrored()) {
            c = threaded::without_mirrors(c, cores);
            unsafe = "the buffer pools have no mirrors";
        }
        char line[256];
        threaded::describe(line, sizeof line, c, cores, cpus, unsafe);
        logf("vk: Threaded rendering: %s", line);
        return c;
    }();
    return choice;
}
bool menu_render_thread() { return threaded_choice().render_thread; }
bool menu_recorder_thread() { return threaded_choice().recorder_thread; }
bool resolution_auto() { return opts.resolution == 0; }
int resolution_scale() {
    const float s = upscaler_rows::percent(ur::snap_render(upscaler(), opts.resolution)) / 100.0f;
    return s > 0 ? (int)(twelfths(s) * 10000.0f / 12.0f + 0.5f) : 0;   // (the twelfth game_size labels)
}

/// The usable GPUs counted (vk_main.cpp pick_device, gpu_device_cards filled): the row offers them, and a card the options file
/// saved (gpu_device_id=) is found where it is in this run's list, whatever its place was (gpu_choice.h). One not here (taken
/// out, an eGPU unplugged) is Auto for the run, and stays saved (save) until the row is changed. A file from before the card
/// was saved keeps its place (gpu_device=), and saves the card at its next save
void menu_set_gpu_count(int count) {
    if (!gpu_saved_card.empty()) {
        const int at = gpu_choice::menu_of_card(gpu_device_cards, gpu_saved_card);
        gpu_card_missing = at == 0;
        if (at > 0 && at != opts.gpu_device)
            logf("vk: GPU device: the saved card (%s) is %d: %s now, not %d", gpu_saved_card.c_str(), at - 1,
                 gpu_device_names[at - 1].c_str(), opts.gpu_device - 1);
        else if (!at) logf("vk: GPU device: the saved card (%s) is not here: Auto for this run, kept for when it is back", gpu_saved_card.c_str());
        opts.gpu_device = at;
    }
    for (Row& r : rows) {
        if (r.value == &opts.gpu_device) {
            r.hi = count;
            if (opts.gpu_device > count) opts.gpu_device = 0;
        }
    }
    restart_init();
    for (int i = 0; i < (int)std::size(rows); i++)   // (the row's value the game started with, the cards counted)
        if (rows[i].value == &opts.gpu_device) restart_state.restart_value(restart_slot[i], opts.gpu_device);
}

bool menu_is_open() { return open_now.load(std::memory_order_relaxed); }
double menu_target_ms() { return fps_target_ms(); }   // (the performance summary's: perf_report.cpp)
int menu_fps_cap() { return fps_cap_now(); }          // (likewise: its fps_cap label)
bool scene_rgba16f() { return host && host->version >= 73 && host->scene_rgba16f && host->scene_rgba16f() != 0; }
int menu_memory_tier() {
    if (opts.budget > 0) return opts.budget;
    if (opts.preset > 0 && opts.preset < kAutoPreset) return opts.preset;   // (a file with a preset and memory_budget=0)
    return auto_choice.tier;
}
int menu_upscaler_family() {
    static_assert(ur::FAMILY_NONE == HOS_UPSCALER_NONE && ur::FAMILY_DLSS == HOS_UPSCALER_DLSS &&
                  ur::FAMILY_FSR == HOS_UPSCALER_FSR && ur::FAMILY_XESS == HOS_UPSCALER_XESS, "upscaler_rows.h family: vk_api.h's numbers");
    return ur::family(upscaler());
}
int menu_transition_autosave() { return transition_autosave_enabled.load(std::memory_order_relaxed); }
// (longshot) what plays the controller used last, as the host wrote it back (menu_option_set)
int menu_vibration_status_option() { return vibration_status_cache.load(std::memory_order_relaxed); }

void menu_note_present_sizes(uint32_t picture_w, uint32_t picture_h, uint32_t window_w, uint32_t window_h) {
    const auto c = [](uint32_t v) { return (uint64_t)std::min(v, 0xffffu); };
    present_sizes.store(c(picture_w) << 48 | c(picture_h) << 32 | c(window_w) << 16 | c(window_h), std::memory_order_relaxed);
}
void menu_note_frame(bool game_frame, int shown) {
    if (shown) shown_frames.fetch_add(shown, std::memory_order_relaxed);
    if (game_frame) game_frames.fetch_add(1, std::memory_order_relaxed);
}

// The Fullscreen row and F11 are one setting: the row asks the window's thread (host/display.c), F11 shows in the row
void fullscreen_tick() {
    static int applied = 0, settle = 0;
    const HWND main_window = app_window();
    if (!main_window) return;
    static const bool env = getenv("HOS_FULLSCREEN") != nullptr;   // (a test's own choice: the row is left alone)
    if (env) return;
    if (opts.fullscreen != applied) {
        applied = opts.fullscreen;
        settle = 60;
        PostMessageA(main_window, WM_APP + 7, (WPARAM)applied, 0);
        return;
    }
    if (settle > 0) { settle--; return; }
    const int now = !(GetWindowLongA(main_window, GWL_STYLE) & WS_CAPTION);
    if (now != applied) {
        opts.fullscreen = applied = now;
        menu_refresh = true;
        save();
    }
}

/// The FPS counter's lines past the number, four times a second: the game's frame time over the last half second and
/// the 1% low over 10 s; the Breakdown's parts and the GPU's time over the half second, the shaders built and the draws left
/// out over the graph's 4 s
void fps_texts(int64_t now) {
    namespace fs = fps_stats;
    const int level = fs::level_of(opts.show_fps);
    if (level < fs::kFrameTime) return;
    const fs::Summary half = fps_summary(now, fs::kSecond / 2, fs::kLowWindow);
    fs::frame_time_text(fps_ms_text, sizeof fps_ms_text, half.avg_ms);
    fs::low_text(fps_low_text, sizeof fps_low_text, half.low_fps);
    if (!half.frames) fps_ms_text[0] = 0;
    fps_ms_now = half.avg_ms;
    if (level < fs::kBreakdown) return;
    for (int p = 0; p < fs::kParts; p++) fs::frame_time_text(fps_part_text[p], sizeof fps_part_text[p], half.part[p]);
    fs::frame_time_text(fps_gpu_text, sizeof fps_gpu_text, half.gpu_ms);
    for (int k = 0; k < fs::kRtParts; k++) fs::frame_time_text(fps_rt_text[k], sizeof fps_rt_text[k], half.rt[k]);
    fps_rt_on = half.rt[fs::kRtWork] + half.rt[fs::kRtGpu] + half.rt[fs::kRtIdle] > 0;
    snprintf(fps_gpu_busy_text, sizeof fps_gpu_busy_text, "%.0f%%", half.avg_ms > 0 ? std::min(100.0, 100.0 * half.gpu_ms / half.avg_ms) : 0.0);
    const fs::Summary graph = fps_summary(now, fs::kGraphWindow, 0);
    snprintf(fps_built_text, sizeof fps_built_text, "%d", graph.pipelines);
    snprintf(fps_left_text, sizeof fps_left_text, "%d", graph.left_out);
    if (level < fs::kDev) return;
    // (Dev: the renderer's counters since the last time, every half second, by the frames presented in that time)
    static int64_t at = 0, last[8] = {};
    if (at && now - at < fs::kSecond / 2 && now >= at) return;
    int64_t draws = 0, skipped = 0, dispatches = 0, pipelines = 0, passes = 0, mesh = 0, uploads = 0, astc = 0, bytes = 0;
    double pipeline_ms = 0;
    draw_stats(&draws, &skipped, &dispatches, &pipelines);
    draw_stats2(&passes, &mesh, &pipeline_ms);
    texture_stats(&uploads, &astc, &bytes);
    int64_t mirrors = 0, sync_b = 0, sync_c = 0, wb_b = 0;
    uint64_t mirror_mb = 0;
    memory_stats(&mirrors, &mirror_mb, &sync_b, &sync_c, &wb_b);
    const int64_t counts[8] = {draws, dispatches, passes, skipped, bytes, slot_wait_ns(), prof_ns[PROF_QSUBMIT], wb_b};
    const bool first = !at || now < at || now - at > 2 * fs::kSecond;   // (Dev just chosen again: no stretch from before)
    const double seconds = first ? 0 : (double)(now - at) / fs::kSecond;
    const int frames = first ? 0 : fps_summary(now, now - at, 0).frames;
    uint64_t used = 0, allowed = 0;
    const bool known = vram_usage(&used, &allowed) && dev.memory_budget;   // (the status line asks the driver anew: vram_usage_now)
    fps_vram_over = known && allowed && used > allowed;
    fs::vram_line(fps_dev_text[fs::kVram], sizeof fps_dev_text[0], used, allowed, known);
    fs::textures_line(fps_dev_text[fs::kTextures], sizeof fps_dev_text[0], texture_count(), texture_bytes());
    fs::per_frame_line(fps_dev_text[fs::kDraws], sizeof fps_dev_text[0], counts[0] - last[0], frames);
    fs::per_frame_line(fps_dev_text[fs::kDispatches], sizeof fps_dev_text[0], counts[1] - last[1], frames);
    fs::per_frame_line(fps_dev_text[fs::kPasses], sizeof fps_dev_text[0], counts[2] - last[2], frames);
    fs::per_frame_line(fps_dev_text[fs::kSkipped], sizeof fps_dev_text[0], counts[3] - last[3], frames);
    fs::rate_line(fps_dev_text[fs::kUploads], sizeof fps_dev_text[0], counts[4] - last[4], seconds);
    snprintf(fps_dev_text[fs::kPipelines], sizeof fps_dev_text[0], "%lld", (long long)pipelines);
    const auto per_frame = [&](int line, int64_t d, double unit, const char* fmt) {   // (ms or MB a frame; "-" with no frames yet)
        if (frames > 0) snprintf(fps_dev_text[line], sizeof fps_dev_text[0], fmt, d / unit / frames);
        else snprintf(fps_dev_text[line], sizeof fps_dev_text[0], "-");
    };
    per_frame(fs::kSlotWait, counts[5] - last[5], 1e6, "%.2f ms");
    per_frame(fs::kQueueSubmit, counts[6] - last[6], 1e6, "%.2f ms");
    per_frame(fs::kWriteBack, counts[7] - last[7], 1048576.0, "%.1f MB");
    at = now;
    std::memcpy(last, counts, sizeof last);
}

/// A rate over the half-second that just ended. The first call only starts that interval: the frames since launch,
/// divided by one second, were shown as the rate the moment the counter was turned on.
bool fps_take(int64_t now, int64_t shown, int64_t game, int64_t* next, int64_t* last_shown, int64_t* last_game,
              double* shown_rate, double* game_rate) {
    if (now < *next) return false;
    const bool have = *next != 0;
    if (have) {
        const double secs = (now - *next + 500000000) / 1e9;
        *shown_rate = (shown - *last_shown) / secs;
        *game_rate = (game - *last_game) / secs;
    }
    *last_shown = shown;
    *last_game = game;
    *next = now + 500000000;
    return have;
}

// (longshot) the rows' values and the options file, kept apart between menu_tick (the present's thread), menu_option_set
// (the game's) and the control bridge's menu_setting and menu_setting_set (its own thread). Recursive: a setter reached from
// inside menu_tick's frame on the same thread does not lock itself out
std::recursive_mutex menu_mu;

// The native window was rebuilt after Yes. The next valid stock frame supplies the running size.
static void menu_output_rebuilt(uint32_t width, uint32_t height) {
    const Out saved_custom = custom_output;
    output_started = output_choice_of(width, height);
    if (output_started == custom_index() && (saved_custom.w != width || saved_custom.h != height)) {
        output_extras.push_back({width, height});
        custom_output = saved_custom;
        output_started = last_choice();
    }
    for (Row& r : rows) {
        if (r.value != &opts.output_res) continue;
        r.hi = last_choice();
        const int slot = restart_slot_of(r);
        const int running = (int)(width << 16 | height);
        restart_state.restart_value(slot, running);
        if (restart_changed(r)) restart_state.later = false;
        break;
    }
    menu_refresh = true;
}

void menu_option_set(int id, int value) {
    if (id == HOS_OPT_VIBRATION_STATUS) {   // (longshot: what plays the controller used last, host/pad_sdl.c)
        vibration_status_cache.store(value, std::memory_order_relaxed);
        return;
    }
    if (id == HOS_OPT_RESHADE_SPLIT) {   // (a mod's before/after line over the ReShade preset: gfx.setReShadeSplit)
        reshade::set_split(value < 0 || value > 10000 ? -1.0f : float(value) / 10000.0f);
        return;
    }
    if (id == HOS_OPT_OPTIONS_SAVE) {   // (the game side changed a line of its own in the file: written again with it)
        std::lock_guard lk(menu_mu);
        save();
        return;
    }
    if (id != 7) return;
    std::lock_guard lk(menu_mu);   // (the counts above are atomics: the game's thread waits for no menu frame for them)
    opts.mouse_sens = std::min(std::max(value, 10), 500);   // (the keys work while the menu is closed: it shows it when opened)
    save();
}

// ---- (longshot) the control bridge's option_get and option_set (host/control.c, docs/dev/reference/control-bridge.md) ----
// The settings rows (a value, not a heading or a debug tool, shown on this PC: row_shown), found by their key in
// longshot_options.ini (ini_key), which stays the same while rows come and go or are renamed. The bridge calls these from
// its own thread: menu_mu keeps them apart from menu_tick (the present's thread) and from menu_option_set (the game's)
bool bridge_row(int i) { return rows[i].value && !rows[i].heading && (row_shown(i) || rows[i].value == &opts.resolution); }
void bridge_fill(int i, MkwVkSetting* out) {
    static const char* const tabs[] = {"graphics", "audio", "gameplay", "controls", "nfc", "mods", "debug", "motion",
                                       "audio", "gameplay", "debug", "graphics", "controls"};
    static_assert(sizeof tabs / sizeof tabs[0] == TAB_PAGE + 1, "a name for each MenuTab");
    const Row& r = rows[i];
    row_sync(r);
    *out = MkwVkSetting{};
    snprintf(out->key, sizeof out->key, "%s", ini_key(r));
    snprintf(out->name, sizeof out->name, "%s", r.name);
    snprintf(out->tab, sizeof out->tab, "%s", r.tab >= 0 && r.tab <= TAB_PAGE ? tabs[r.tab] : "");
    out->value = *r.value, out->lo = r.lo, out->hi = r.hi, out->step = r.step;
    out->restart = r.restart, out->fixed = row_fixed(r.value);
    snprintf(out->text, sizeof out->text, "%s", r.text ? mtext::plain(r.text(out->value)).c_str() : "");   // (English)
}
// (the Upscaler row's questions, asked before menu_mu is taken: row_shown and row_fixed ask upscalers_available(), which
// waits for the start-up probe (NGX's start, ~3 s) while it runs. Under menu_mu that held menu_tick, and the present with
// it; this way only the bridge's thread waits, and once answered the questions return at once)
static void bridge_probe_first() { (void)upscalers_available(), (void)dlss_why(); }
/// The index-th settings row (an enumeration, for listing them; the index is not a name: rows come and go). 0: past the last
int menu_setting(int index, MkwVkSetting* out) {
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    for (int i = 0, n = 0; i < (int)std::size(rows); i++)
        if (bridge_row(i) && n++ == index) return bridge_fill(i, out), 1;
    return 0;
}
/// A row whose choices are not in the order of their numbers (the output sizes go by width, the Render resolution's slider by
/// size, the Upscaler by engine), walked in the arrows' own order to the value asked for: one way, then the other, each way
/// until at() holds, the row stops at an end (state() unchanged) or it comes round to where that way began. A value none of
/// its steps reach here leaves the row as it was. state(): all a step changes (the Render resolution's Native moves the
/// Upscaler, not the value); step(dir): one arrow press. Stepping towards the number stopped short: from 2048x1152, 1920x1080
/// (3) went on to 5120x1440 (4), and from DLSS Auto any Render resolution stopped at Native, which leaves the value as it was
template <class State, class At, class Step>
bool walk_to(State state, At at, Step step, int limit) {
    const auto start = state();
    for (const int dir : {1, -1}) {
        const auto from = state();
        for (int k = 0; k < limit && !at(); k++) {
            const auto was = state();
            step(dir);
            if (state() == was || state() == from) break;
        }
        if (at()) return true;
    }
    for (int k = 0; k < limit && state() != start; k++) step(1);   // (back where it was: an end-stopped row is at its first)
    return false;
}

/// (longshot) The Quality preset Auto (this PC)'s measured tuning in play (auto_settings.h tune): each of the replay's 120-present
/// windows (vk_replay.cpp), the Render resolution one step lighter while frames are missed with the GPU over 90% of the cap's
/// frame time, or one heavier while the cap holds with the GPU under 50%, up to the best mode that still upscales (never
/// native); at most two steps (kept across restarts, auto_steps=), then done for this PC (auto_tuned=). The CPU holding the
/// frame rate ends it for this run only. Not with Frame generation on (the frames shown are not the game's) nor with another
/// preset. RX_VK_AUTO_TUNE=0: off. Before the tuning, in play (the upscaler has run, NGX has answered): the Render resolution for
/// the upscaler that runs, when it is not the one Auto chose (auto_settings.h resolution_for)
void menu_auto_tune(double gpu_ms, double draws, double fps) {
    static const bool on = env_int("RX_VK_AUTO_TUNE", 1) != 0;
    ::auto_settings::Tuning& tuning = auto_tuning;
    std::lock_guard lk(menu_mu);
    if (opts.preset != kAutoPreset || !auto_for) return;
    if (draws >= 150) {
        const ::auto_settings::Choice& c = auto_choice;
        const int u = upscaler(), v = opts.resolution;
        const int to = ::auto_settings::resolution_for(c, ur::engine(u), v, c.resolution ? ur::snap_render(c.upscaler, c.resolution) : 0);
        if (to && ur::snap_render(u, to) != v) {
            opts.resolution = ur::snap_render(u, to);
            samplers_changed();
            menu_refresh = true;
            tuning.n = 0;   // (the windows gathered were at the other share)
            static const char* const name[ur::kUpscalers] = {"the game's own", "DLSS", "DLAA", "FSR 3.1", "FSR 4", "FSR 4", "Off",
                                                             "XeSS", "XeSS"};
            logf("vk: Auto (this PC): %s runs, not the %s chosen: Render resolution %d%% -> %d%%",
                 name[std::clamp(u, 0, ur::kUpscalers - 1)], name[std::clamp(c.upscaler, 0, ur::kUpscalers - 1)], ur::percent(v),
                 ur::percent(opts.resolution));
            save();
            return;
        }
    }
    if (!on || auto_tuned == auto_for || opts.framegen || tuning.done) return;
    // (the frame time the game runs to: the cap it started with, HOS_FPS_MAX over it, or the display's refresh with V-Sync On;
    // as the FPS counter's line. Uncapped without V-Sync: the display's refresh, else 60)
    const double target = fps_target_ms();
    const int refresh = (display_refresh_mhz() + 500) / 1000;
    const float cap = target > 0 ? (float)(1000.0 / target) : refresh > 0 ? (float)refresh : 60.0f;
    const int u = upscaler(), v = opts.resolution;
    if (ur::full_scale(u) || v == 0) return;   // (Native, or Auto's dynamic share: no steps to measure along)
    // (heavier: up to the best mode that still upscales, past what the profile chose; never native: auto_settings.h best_step)
    const int ceiling = ::auto_settings::best_step(u);
    const int lighter = ur::step(u, v, 1), heavier = ur::step(u, v, -1);
    const bool can_lighter = lighter != 0 && ur::percent(lighter) < ur::percent(v);
    const bool can_heavier = heavier != 0 && ur::percent(heavier) > ur::percent(v) && ur::percent(heavier) <= ur::percent(ceiling);
    const auto verdict = ::auto_settings::tune(tuning, (float)gpu_ms, (float)draws, (float)fps, cap, can_lighter, can_heavier);
    if (verdict == ::auto_settings::WAIT) return;
    if (verdict == ::auto_settings::LIGHTER || verdict == ::auto_settings::HEAVIER) {
        opts.resolution = verdict == ::auto_settings::LIGHTER ? lighter : heavier;
        samplers_changed();   // (the upscalers' texture LOD bias follows the 3D's share, as when the row is set)
        menu_refresh = true;
        logf("vk: Auto (this PC), measured in play: %.0f fps of %.0f, the GPU at %.1f ms a frame of %.1f: Render resolution %d%% -> "
             "%d%%", tuning.fps_mid, cap, tuning.gpu_mid, 1000.0 / cap, ur::percent(v), ur::percent(opts.resolution));
    } else if (verdict == ::auto_settings::CPU_BOUND) {
        // (this run only: early in play pipelines may still be compiling and textures streaming in; the next start measures again)
        logf("vk: Auto (this PC), measured in play: the CPU holds the frame rate (%.0f fps of %.0f, the GPU at %.1f ms a frame of "
             "%.1f): Render resolution %d%% kept for this run", tuning.fps_mid, cap, tuning.gpu_mid, 1000.0 / cap, ur::percent(v));
        return;
    } else {
        auto_tuned = auto_for;
        logf("vk: Auto (this PC), measured in play: settled (%.0f fps of %.0f, the GPU at %.1f ms a frame of %.1f): Render resolution "
             "%d%% kept", tuning.fps_mid, cap, tuning.gpu_mid, 1000.0 / cap, ur::percent(v));
    }
    save();   // (after a step too: its steps, auto_steps=, so a restart before the next verdict keeps the no-seesaw rule)
}

/// The settings row whose ini key is key, set to value as the menu's Left and Right set it (set_row: cut to its range, the
/// Quality preset made Custom unless the row is exempt, a restart noted, kept in the options file). The rows the arrows step
/// through a list of their own (the Upscaler, Render resolution, the output resolution) are walked to value: walk_to. out: the
/// row as it is now. 1 set, 0 no such row, -1 nothing to choose on this PC (row_fixed), -2 none of a list row's steps reach
/// value here (the row and the rest as they were)
int menu_setting_set(const char* key, int value, MkwVkSetting* out) {
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    int i = 0;
    while (i < (int)std::size(rows) && !(bridge_row(i) && !strcmp(ini_key(rows[i]), key))) i++;
    if (i == (int)std::size(rows)) return 0;
    Row& r = rows[i];
    if (row_fixed(r.value)) return bridge_fill(i, out), -1;
    row_sync(r);
    const int want = std::min(std::max(value, r.lo), r.value == &opts.pad_layout ? std::min(r.hi, 3) : r.hi);   // (4: Custom, shown only)
    if (r.value == &opts.output_res && output_choice(want) == want &&
        dm::ratio_name(size_of(output_at(want))) != dm::ratio_name(size_of(output_at(opts.output_res)))) {
        // (a size of another shape: the Aspect ratio moves to it first, as a player would, which takes the Output resolution
        // into that shape's sizes; the walk below goes on from there)
        for (Row& a : rows)
            if (a.value == &opts.ultrawide) set_row(a, aspect_for_choice(want), 1, false);
    }
    if (r.value == &opts.resolution) {
        if (want == 0) {
            set_row(r, 0, 0, true);
        } else {
            int n = 0;
            const int* stops = ur::fixed_steps(upscaler(), n);
            bool reachable = false;
            for (int k = 0; k < n; k++)
                if (stops[k] == want) reachable = true;
            if (!reachable) {
                menu_refresh = true;
                bridge_fill(i, out);
                return -2;
            }
            set_row(r, want, 0, true);
        }
    } else if (r.value == &opts.dlss || r.value == &opts.output_res) {
        // (a value none of the steps reach: everything the steps on the way changed is put back, the Quality preset and the
        // rows the environment holds too)
        const Options opts_was = opts;
        const mr::State restart_was = restart_state;
        if (!walk_to([&] { return std::pair(*r.value, opts.dlss); }, [&] { return *r.value == want; },
                     [&](int dir) { set_row(r, *r.value + dir * r.step, dir, false); }, 64)) {
            opts = opts_was;
            toggle_set(HOS_KEY_SPRINT, opts.sprint_toggle != 0);
            restart_state = restart_was;
            samplers_changed();
            menu_refresh = true;
            bridge_fill(i, out);
            return -2;
        }
        save();
    } else if (want != *r.value) {
        // (Frame generation: the value as asked, dir 0, not an arrow's step from the value shown (set_row: DLSS FG's top))
        set_row(r, want, r.value == &opts.framegen ? 0 : want > *r.value ? 1 : -1);
    }
    menu_refresh = true;
    bridge_fill(i, out);
    return 1;
}

// ---- (longshot, version 57) the menu's settings as declarations (vk_api.h MkwVkSettingDecl; the contract:
// docs/dev/reference/settings-declarations.md): every page's headings and rows as the menu draws them, in its order, for the
// menu system mod (game/mods/menu), which draws them with the mods' UI. Every row is one of the generic kinds: the
// Controls page's grid a BINDING for each control. The renderer keeps each row's effect: a set goes through
// menu_setting_set as the control bridge's does (a binding's here), a press and a typed text through menu_tick
// (settings_decl_tick)
namespace {
/// What a declaration stands for (None: a tab, a page or a heading)
struct DeclTarget {
    enum What : char { None, Row, Binding, ResetBindings, Ask } what = None;
    int index = -1;   // (Row: in rows; Binding: in controls)
};
struct DeclList {
    uint64_t generation = 0;
    int lang = -1;
    std::deque<std::string> strings;                   // (every text a declaration points at: a deque keeps them where they are)
    std::deque<std::vector<const char*>> choices;      // (likewise, the choices' arrays)
    std::vector<MkwVkSettingDecl> decls;
    std::vector<DeclTarget> target;                    // (each declaration's)
    std::unordered_map<std::string, int> by_key;       // (a row's key: its declaration)
    const char* keep(std::string t) { return strings.emplace_back(std::move(t)).c_str(); }
    const char* keep(const char* t) { return keep(std::string(t ? t : "")); }   // (a text id or a hook's: nullptr as "")
};
std::deque<DeclList> decl_lists;   // (the newest last; the one before kept: valid until the generation moves on twice)
std::atomic<uint64_t> decl_generation{0};
struct DeclAsk {
    std::string key, text;
    bool typed = false;   // (a TEXT row's text; else a press)
};
std::vector<DeclAsk> decl_asks;   // (made at menu_tick: settings_decl_tick)
/// A row's default: Options' own for a row of opts, the game side's for a game row, else its lo
int decl_default(const Row& r) {
    static const Options fresh{};
    int now = 0, fallback = 0;
    if (r.value && menu_game_row_values(r.value, &now, &fallback)) return fallback;
    const char* v = (const char*)r.value;
    const char* o = (const char*)&opts;
    if (v >= o && v + sizeof(int) <= o + sizeof opts) return *(const int*)((const char*)&fresh + (v - o));
    return r.lo;
}
int decl_kind(const Row& r) {
    if (r.heading) return MKWVK_SETTING_HEADING;
    if (field_row(r)) return MKWVK_SETTING_TEXT;
    if (!r.setting) return r.value ? MKWVK_SETTING_CHOICE : MKWVK_SETTING_LINK;   // (the Controls row: its page)
    switch (r.setting->kind) {
    case menu::Kind::Toggle: return MKWVK_SETTING_TOGGLE;
    case menu::Kind::Slider: return MKWVK_SETTING_SLIDER;
    case menu::Kind::Action: return MKWVK_SETTING_BUTTON;
    case menu::Kind::Page: return MKWVK_SETTING_LINK;
    case menu::Kind::Line: return MKWVK_SETTING_LINE;
    case menu::Kind::Custom: return MKWVK_SETTING_LINK;   // (the Controls row: its page, whose grid is the bindings)
    default: return MKWVK_SETTING_CHOICE;
    }
}

/// The bindings of a control as BINDING's state text: "pad0\tpad1\tkey0\tkey1\ttoggle", "" a slot it has not
std::string binding_text(int i) {
    const int button = controls[i].button;
    std::string t;
    for (int slot = 0; slot < 2; slot++)
        t += std::string(keys_only(i) ? "" : i18n::tr(pad_name(host->binding(HOS_BIND_PAD, button, slot)))) + "\t";
    for (int slot = 0; slot < 2; slot++) {
        const int k = host->binding(HOS_BIND_KEY, button, slot);
        t += std::string(k ? key_name(k) : i18n::tr("None")) + "\t";
    }
    if (has_toggle(button)) t += i18n::tr(toggle_on(button) ? "On" : "Off");
    return t;
}
/// A control's bindings as they were when the player last reset them (its toggle too)
bool binding_is_default(int i) {
    const int button = controls[i].button;
    return !host->binding_is_default || ((!has_toggle(button) || toggle_on(button) == toggle_default(button)) &&
                                         host->binding_is_default(button));
}
/// An input bound to a control's slot when no other control uses it, or the player said Swap: those that did get the
/// slot's old input. 1 bound, -2 refused, -3 in use (nothing changed: MKWVK_BIND_ASK's question first)
int binding_take(int set, int button, int slot, int code, bool swap) {
    const uint64_t one = set == HOS_BIND_KEY ? HOS_REBIND_ONE_KEY : 0;
    uint64_t conflicts = 0;
    if (host->rebind_control(set, button, slot, code, one, &conflicts)) return 1;
    if (!conflicts) return -2;   // (an input this slot cannot take)
    if (!swap) return -3;
    return host->rebind_control(set, button, slot, code, conflicts | one | HOS_REBIND_SWAP, &conflicts) ? 1 : -3;
}
/// A BINDING value's slot and code (MKWVK_BIND, its flags aside: -1 the code that clears)
void binding_value(int value, int* slot, int* code) {
    const int raw = value & 0xFFFF;
    *slot = (int)((unsigned)value >> 16 & 0xFFu), *code = raw == 0xFFFF ? -1 : raw;
}
/// MKWVK_BIND(slot, code) on control i, MKWVK_BIND_SWAP when the player said Swap to MKWVK_BIND_ASK's question. 1 bound,
/// -2 a slot this control has not, -3 an input another control uses (nothing changed)
int binding_set(int i, int value) {
    int slot, code;
    binding_value(value, &slot, &code);
    const bool swap = value & MKWVK_BIND_SWAP;
    const int button = controls[i].button;
    int done = 1;
    if (slot == 4) {
        if (!has_toggle(button)) return -2;
        toggle_set(button, code > 0);
    } else if (slot == 0 || slot == 1) {
        if (keys_only(i) || code >= HOS_PAD_N) return -2;
        if (code < 0) host->bind(HOS_BIND_PAD, button, slot, -1);
        else done = binding_take(HOS_BIND_PAD, button, slot, code, swap);
        opts.pad_layout = detect_pad_layout();
    } else if (slot == 2 || slot == 3) {
        if (code <= 0) host->bind(HOS_BIND_KEY, button, slot - 2, 0);
        else done = binding_take(HOS_BIND_KEY, button, slot - 2, code, swap);
    } else return -2;
    if (done == 1) save();
    return done;
}
/// MKWVK_BIND_ASK's question for MKWVK_BIND(slot, code) on control i: "F7 is used by Jump." ("" no other control uses it)
std::string binding_question(int i, int slot, int code) {
    if (code < 0 || slot > 3 || (slot < 2 && keys_only(i))) return "";
    const int set = slot < 2 ? HOS_BIND_PAD : HOS_BIND_KEY;
    uint64_t conflicts = 0;
    if (host->rebind_control(set, controls[i].button, slot & 1, code, HOS_REBIND_PROBE, &conflicts) || !conflicts) return "";
    std::string names;   // (the controls' names, each a text of its own: "%s, %s" a pair)
    for (const auto& control : controls) {
        if (!(conflicts >> control.button & 1)) continue;
        names = names.empty() ? mtext::make("%s", mtext::Key{control.name})
                              : mtext::make("%s, %s", mtext::Of{names}, mtext::Key{control.name});
    }
    const mtext::Of input{set == HOS_BIND_PAD ? std::string(pad_name(code)) : std::string(key_name(code))};
    return mtext::make("%s is used by %s.", input, mtext::Of{names});
}
/// A control's help, its binding row's (the old Controls page's): Sprint's says how it starts and what ends a toggled sprint,
/// a paragraph each (each a text of its own: "%s\n\n%s"); "" for the others
std::string binding_help(int button) {
    if (button != HOS_KEY_SPRINT) return "";
    return mtext::make("%s\n\n%s", mtext::Key{"Enable Sprint in the Controls tab to sprint without rolling. With Toggle off, hold the assigned input while moving. "
           "With Toggle on, press it to start or stop. Enabling Sprint moves L3 to Sprint if Sprint has no gamepad input and L3 is "
           "still the primary Switch left-stick-press binding."}, mtext::Key{
           "Toggle for Sprint: On, a press of its key or button starts Sprint and the next ends it; Off, Link sprints only while you "
           "hold it. A toggled sprint ends when Link stops, attacks, targets with ZL, uses an item, talks, swims or climbs; a roll "
           "keeps it, and opening Insert, pausing or losing focus does not end it. On by default."});
}
/// Reset to defaults (the grid's last row, answered yes)
void bindings_reset_all() {
    host->bind(HOS_BIND_PAD, -1, 0, 0);
    opts.pad_layout = 0;
    opts.hold_toggle = 0;
    toggle_set(HOS_KEY_SPRINT, toggle_default(HOS_KEY_SPRINT));
    if (int sprint = 0; menu_game_setting("sprint", &sprint) && sprint) apply_sprint_layout(true);
    save();
}
/// One control's Reset (answered yes): false while another control holds an input its defaults need
bool binding_reset(int i) {
    const int button = controls[i].button;
    if (!host->reset_binding(button)) return false;
    if (has_toggle(button)) toggle_set(button, toggle_default(button));
    opts.pad_layout = detect_pad_layout();
    save();
    return true;
}


void decl_build(DeclList& l) {
    const auto add = [&l](MkwVkSettingDecl d, DeclTarget to) {
        l.decls.push_back(d);
        l.target.push_back(to);
        if (to.what != DeclTarget::None) l.by_key.emplace(d.key, (int)l.decls.size() - 1);   // (a row's key)
    };
    const auto heading = [&](const char* page, const char* key, const char* label) {
        MkwVkSettingDecl d{};
        d.key = key, d.page = page, d.section = "", d.kind = MKWVK_SETTING_HEADING, d.label = l.keep(i18n::tr(label)), d.help = "";
        add(d, {});
        return key;
    };
    for (int t = 0; t <= TAB_PAGE; t++) {
        MkwVkSettingDecl d{};
        d.key = kTabIds[t], d.page = "", d.section = "", d.label = l.keep(i18n::tr(kTabLabels[t])), d.help = "";
        d.kind = t < TAB_COUNT ? MKWVK_SETTING_TAB : MKWVK_SETTING_PAGE;
        add(d, {});
    }
    for (int t = 0; t <= TAB_PAGE; t++) {
        std::unordered_map<std::string, std::string> heading_id;   // (a heading's label: its section's id)
        for (const menu::LayoutItem& it : menu::layout(kTabIds[t]))
            if (it.heading && it.label && it.key) heading_id.emplace(it.label, it.key);
        const char* section = "";
        for (int i : row_order(t)) {
            const Row& r = rows[i];
            MkwVkSettingDecl d{};
            d.page = kTabIds[t];
            d.kind = decl_kind(r);
            d.label = l.keep(i18n::tr(r.name ? r.name : ""));
            d.help = l.keep(r.help ? i18n::tr(r.help) : "");
            if (r.heading) {
                const auto found = heading_id.find(r.name ? r.name : "");
                d.key = section = l.keep(found != heading_id.end() ? found->second : core_key(r));
                d.section = "";
                add(d, {});
                continue;
            }
            d.section = section;
            d.key = l.keep(r.value ? ini_key(r) : r.setting && r.setting->key ? r.setting->key : "@" + std::string(r.name));
            d.lo = r.lo, d.hi = r.hi, d.step = r.step, d.default_value = decl_default(r);
            if (d.kind == MKWVK_SETTING_LINK)
                d.opens = r.setting && r.setting->opens ? r.setting->opens : kTabIds[TAB_PAGE];   // (the Controls row)
            const menu::Setting* st = r.setting;
            if (st && !st->text && (!st->choices.empty() || st->kind == menu::Kind::Toggle)) {
                std::vector<const char*>& c = l.choices.emplace_back();
                if (st->choices.empty()) c = {l.keep(i18n::tr("Off")), l.keep(i18n::tr("On"))};
                for (const char* name : st->choices) c.push_back(l.keep(i18n::tr(name ? name : "")));
                d.choices = c.data(), d.nchoices = (int)c.size();
            }
            if (st && st->verb) d.verb = l.keep(i18n::tr(st->verb));
            if (st && st->confirm) d.confirm = l.keep(i18n::tr(st->confirm));
            if (st && st->unit) d.unit = l.keep(st->unit);   // (a slider's unit: its values' texts the number and it)
            int now = 0, fallback = 0;
            d.flags = (r.restart ? MKWVK_SETTING_RESTART : 0) | (r.preset_exempt ? MKWVK_SETTING_PRESET_EXEMPT : 0) |
                      (stops_at_ends(r) ? MKWVK_SETTING_STOPS_AT_ENDS : 0) | (st && st->wraps ? MKWVK_SETTING_WRAPS : 0) |
                      (st && st->commit_on_release ? MKWVK_SETTING_COMMIT_ON_RELEASE : 0) | (r.hint ? MKWVK_SETTING_HINTS : 0) |
                      (r.value && menu_game_row_values(r.value, &now, &fallback) ? MKWVK_SETTING_GAME : 0) |
                      (st && st->live ? MKWVK_SETTING_LIVE : 0);
            add(d, {DeclTarget::Row, i});
        }
        if (t == TAB_PAGE) {   // (the Controls page's grid, under its rows: a BINDING each, then Reset to defaults)
            const char* grid = heading(kTabIds[t], "bindings", "Controls");
            for (int i = 0; i < kControls; i++) {
                MkwVkSettingDecl d{};
                d.key = l.keep(std::string("bind_") + bind_names[controls[i].button]), d.page = kTabIds[t], d.section = grid;
                d.kind = MKWVK_SETTING_BINDING, d.label = l.keep(i18n::tr(controls[i].name)), d.help = l.keep(binding_help(controls[i].button));
                d.lo = -1, d.hi = HOS_PAD_N - 1, d.step = 1, d.default_value = 1;
                d.confirm = l.keep(mtext::make("Restore the default bindings and toggle for %s?", mtext::Key{controls[i].name}));
                add(d, {DeclTarget::Binding, i});
            }
            MkwVkSettingDecl d{};
            d.key = "@Reset to defaults", d.page = kTabIds[t], d.section = grid, d.kind = MKWVK_SETTING_BUTTON;
            d.label = l.keep(i18n::tr("Reset to defaults")), d.help = "", d.verb = l.keep(i18n::tr("Reset"));
            d.confirm = l.keep(i18n::tr("Restore the default bindings and toggles for all controls?"));
            add(d, {DeclTarget::ResetBindings, -1});
        }
    }
}
/// The newest list, built again when the menu's language changed (menu_mu held)
DeclList& decl_now() {
    const int lang = i18n::lang_now();
    if (decl_lists.empty() || decl_lists.back().lang != lang) {
        DeclList& l = decl_lists.emplace_back();
        l.lang = lang;
        l.generation = decl_generation.load(std::memory_order_relaxed) + 1;
        decl_build(l);
        decl_generation.store(l.generation, std::memory_order_release);
        while (decl_lists.size() > 2) decl_lists.pop_front();
    }
    return decl_lists.back();
}
/// What a declaration's key stands for (menu_mu held): None for no row
DeclTarget decl_target(const char* key) {
    if (!key) return {};
    DeclList& l = decl_now();
    const auto found = l.by_key.find(key);
    if (found == l.by_key.end()) return {};
    return l.target[(size_t)found->second];
}
/// (menu_decl_state: the page of the row read, as the page on screen)
void note_page_read(const char* key) {
    DeclList& l = decl_now();
    const auto found = l.by_key.find(key ? key : "");
    const char* page = found == l.by_key.end() ? nullptr : l.decls[(size_t)found->second].page;
    if (!page || !*page) return;   // (the menu's own question, read on every page: no page of its own)
    std::lock_guard lk(page_read_mu);
    page_read = page;
    page_read_ns = mods_now_ns();
}
/// A text into out: whole, or its English alone when its key and values do not fit (menu_text.h)
void copy_text(char* out, size_t cap, const char* t) {
    if (!cap) return;
    if (t && strlen(t) >= cap) snprintf(out, cap, "%s", mtext::plain(t).c_str());
    else snprintf(out, cap, "%s", t ? t : "");
}
/// Whether a press of what key stands for does something
bool decl_presses(const DeclTarget& to) {
    switch (to.what) {
    case DeclTarget::Row: {
        const Row& r = rows[to.index];
        return r.setting && r.setting->on_activate;
    }
    case DeclTarget::Binding: return host && host->reset_binding;
    case DeclTarget::ResetBindings: return host && host->bind;
    default: return false;
    }
}
/// The presses and texts asked since the last tick, made as the menu's own Activate and Enter make them (menu_mu held)
void settings_decl_tick() {
    std::vector<DeclAsk> asks;
    asks.swap(decl_asks);
    for (const DeclAsk& a : asks) {
        menu_refresh = true;
        if (const menu::Press* p = a.typed ? nullptr : menu::find_press(a.key.c_str())) {
            if (p->confirm) save(), pipeline_cache_save(true);   // (Restart, Quit: as the menu's second press, saved first)
            p->press();
            continue;
        }
        const DeclTarget to = decl_target(a.key.c_str());
        if (to.what == DeclTarget::Binding) {
            if (!binding_reset(to.index)) logf("menu: %s: another control holds an input its defaults need", a.key.c_str());
            continue;
        }
        if (to.what == DeclTarget::ResetBindings) {
            bindings_reset_all();
            continue;
        }
        if (to.what != DeclTarget::Row) continue;
        Row& r = rows[to.index];
        if (a.typed) {
            const FieldRow* f = field_row(r);
            if (!f) continue;
            TextField& field = *f->field;
            snprintf(field.text, sizeof field.text, "%.*s", std::clamp(field.max, 0, (int)sizeof field.text - 1), a.text.c_str());
            field.len = field.caret = (int)strlen(field.text);
            if (const char* why = f->apply()) logf("menu: %s: %s", a.key.c_str(), why);
            continue;
        }
        const menu::Setting* st = r.setting;
        if (!st || !st->on_activate || (st->locked && st->locked())) continue;
        if (st->confirm) save(), pipeline_cache_save(true);   // (Restart, Quit: as the menu's second press, saved first)
        st->on_activate();
    }
}
} // namespace

uint64_t menu_decl_generation() {
    std::lock_guard lk(menu_mu);
    decl_now();
    return decl_generation.load(std::memory_order_acquire);
}
int menu_decl_count() {
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    return (int)decl_now().decls.size();
}
const MkwVkSettingDecl* menu_decl(int i) {
    std::lock_guard lk(menu_mu);
    const DeclList& l = decl_now();
    return i >= 0 && i < (int)l.decls.size() ? &l.decls[(size_t)i] : nullptr;
}
/// (longshot) "@fx:<mod id>": a mod's screen effects as the renderer runs them (vk_effects.h), read-only but for the player's
/// switch: no declaration (they come and go as the mod runs). state.value their count; state.text one line each, tab
/// separated: its point (MKWVK_FX_*), the mod's switch, the player's, its state (MKWVK_FX_WAITING ...), its GPU time a
/// frame in microseconds; state.hint each one's why ("" none), a line each. renderer_setting_set(key, i * 2 + on): effect
/// i's player switch. docs/dev/reference/settings-declarations.md, A mod's screen effects
static bool fx_key(const char* key, std::string* mod) {
    if (!key || strncmp(key, "@fx:", 4) != 0 || !key[4]) return false;
    *mod = key + 4;
    return true;
}
/// menu_decl_state's row read, menu_mu held (an effect's line, fx_key, is not one of these)
int decl_state_locked(const char* key, MkwVkSettingState* out) {
    note_page_read(key);
    const DeclTarget to = decl_target(key);
    if (to.what == DeclTarget::None || !out) return 0;
    *out = MkwVkSettingState{};
    switch (to.what) {
    case DeclTarget::Binding:
        if (!host || !host->binding) return 0;
        out->value = binding_is_default(to.index);
        out->shown = 1;
        copy_text(out->text, sizeof out->text, binding_text(to.index).c_str());
        return 1;
    case DeclTarget::ResetBindings:
        out->shown = host && host->bind;
        return 1;

    default: break;
    }
    const Row& r = rows[to.index];
    row_sync(r);
    out->value = r.value ? *r.value : 0;
    out->shown = row_shown(to.index);
    out->fixed = row_fixed(r.value);
    if (const FieldRow* f = field_row(r)) copy_text(out->text, sizeof out->text, f->field->text);
    else if (r.value) copy_text(out->text, sizeof out->text, r.text ? i18n::tr(r.text(out->value)) : std::to_string(out->value).c_str());
    else if (r.setting && r.setting->kind == menu::Kind::Action && r.setting->text)   // (a module's button's own text: Apply, Stop test)
        copy_text(out->text, sizeof out->text, r.setting->text(0).c_str());
    else if (r.setting && r.setting->kind == menu::Kind::Line && r.setting->slider_current) {   // (a meter: its level, lo to hi)
        out->value = r.setting->slider_current();
        if (r.setting->text) copy_text(out->text, sizeof out->text, r.setting->text(out->value).c_str());
    }
    std::string hint;   // (hint(v, -1) is nullptr for a value with no line: never a std::string made from it)
    if (const char* line = r.hint && r.value ? r.hint(out->value, -1) : nullptr) hint = line;
    // (a row that takes a restart, changed from what the game started with: the old menu's After restart tag, its own
    // paragraph, which the menu mod translates alone)
    if (restart_changed(r))
        hint = hint.empty() ? std::string("Takes effect after a restart")
                            : mtext::make("%s\n\n%s", mtext::Of{hint}, mtext::Key{"Takes effect after a restart"});
    copy_text(out->hint, sizeof out->hint, hint.c_str());
    if (r.setting && r.setting->locked)
        if (const char* why = r.setting->locked()) copy_text(out->locked, sizeof out->locked, i18n::tr(why));
    return 1;
}
int menu_decl_state(const char* key, MkwVkSettingState* out) {
    if (std::string mod; out && fx_key(key, &mod)) {
        *out = MkwVkSettingState{};
        const std::vector<FxSummary> all = fx_effects_of(mod.c_str());
        std::string lines, whys;
        for (const FxSummary& f : all) {
            char line[96];
            snprintf(line, sizeof line, "%d\t%d\t%d\t%d\t%lld\n", f.point, f.on ? 1 : 0, f.player_on ? 1 : 0, f.state,
                     (long long)std::llround(f.gpu_ms * 1000.0));
            lines += line;
            whys += f.why + "\n";
        }
        out->value = (int)all.size(), out->shown = !all.empty();
        copy_text(out->text, sizeof out->text, lines.c_str());
        copy_text(out->hint, sizeof out->hint, whys.c_str());
        return 1;
    }
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    return decl_state_locked(key, out);
}
/// A dialog's words as the old drawing's (draw_confirmation, draw_control_confirmation, draw_ask): its title or its yes
const char* decl_dialog_word(const DeclTarget& to, int which) {
    const bool title = which == MKWVK_TEXT_CONFIRM_TITLE;
    switch (to.what) {
    case DeclTarget::Binding:
        if (which == MKWVK_TEXT_SWAP_TITLE) return "Binding already in use";
        if (which == MKWVK_TEXT_SWAP_YES) return "Rebind";
        return title ? "Reset bindings?" : "Reset";
    case DeclTarget::ResetBindings:
        if (which == MKWVK_TEXT_CONFIRM_TITLE || which == MKWVK_TEXT_CONFIRM_YES) return title ? "Reset bindings?" : "Reset";
        return "";
    default: return "";
    }
}
/// (version 67) n rows' states in one call, under one hold of menu_mu (a page's rows a frame: a call a row cost the
/// script the lock and a crossing each). found[i]: 1 read, 0 no such row (out[i] then zeroed). The rows read
int menu_decl_states(const char* const* keys, int n, MkwVkSettingState* out, int* found) {
    if (!keys || !out || !found || n <= 0) return 0;
    int got = 0;
    bool rest = false;
    for (int i = 0; i < n; i++) {   // (the effects' lines first, outside the menu's lock, as menu_decl_state reads them)
        found[i] = 0;
        out[i] = MkwVkSettingState{};
        if (std::string mod; fx_key(keys[i], &mod)) got += found[i] = menu_decl_state(keys[i], &out[i]);
        else rest = true;
    }
    if (!rest) return got;
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    for (int i = 0; i < n; i++) {
        if (std::string mod; fx_key(keys[i], &mod)) continue;
        got += found[i] = decl_state_locked(keys[i], &out[i]);
    }
    return got;
}
void menu_decl_text(const char* key, int value, char* out, size_t cap) {
    std::lock_guard lk(menu_mu);
    copy_text(out, cap, "");
    if (value == MKWVK_TEXT_LANG_CODE) {   // (any key: the menu's language's code, Auto worked out)
        copy_text(out, cap, i18n::lang_code());
        return;
    }
    const DeclTarget to = decl_target(key);
    if (value >= MKWVK_TEXT_CONFIRM_TITLE && value <= MKWVK_TEXT_SWAP_YES) {
        if (const char* w = decl_dialog_word(to, value); *w) copy_text(out, cap, i18n::tr(w));
        return;
    }
    if (to.what == DeclTarget::Binding) {   // (the name of an input of MKWVK_BIND(slot, code))
        int slot, code;
        binding_value(value, &slot, &code);
        if (value & MKWVK_BIND_ASK) {
            if (host && host->binding && host->rebind_control) copy_text(out, cap, binding_question(to.index, slot, code).c_str());
            return;
        }
        copy_text(out, cap, slot < 2 ? i18n::tr(pad_name(code)) : code > 0 ? key_name(code) : i18n::tr("None"));
        return;
    }
    if (to.what != DeclTarget::Row) return;
    const Row& r = rows[to.index];
    if (r.value) copy_text(out, cap, r.text ? i18n::tr(r.text(value)) : std::to_string(value).c_str());
}
int menu_decl_set(const char* key, int value) {
    if (key && !strncmp(key, "@debug:", 7) && key[7]) {
        if (value != 1) return -2;
        ui_debug_open(key + 7);
        close_for_debug = true;
        return 1;
    }
    if (std::string mod; fx_key(key, &mod)) {   // (a mod's effect's player switch: effect value / 2, on value % 2)
        const std::vector<FxSummary> all = fx_effects_of(mod.c_str());
        if (value < 0 || value / 2 >= (int)all.size()) return -2;
        fx_player_set(all[(size_t)(value / 2)].id, value % 2 != 0);
        return 1;
    }
    {
        std::lock_guard lk(menu_mu);
        const DeclTarget to = decl_target(key);
        if (to.what == DeclTarget::None) return 0;
        menu_refresh = true;
        if (to.what == DeclTarget::Binding) return host && host->binding && host->bind && host->rebind_control ? binding_set(to.index, value) : -1;
        if (to.what != DeclTarget::Row) return 0;
    }
    MkwVkSetting s{};
    return key ? menu_setting_set(key, value, &s) : 0;
}
int menu_decl_press(const char* key) {
    std::lock_guard lk(menu_mu);
    // (#2434 f: a module's button by its key, apart from the rows; else a row's, the bindings' Reset)
    if (!menu::find_press(key) && !decl_presses(decl_target(key))) return 0;
    decl_asks.push_back({key, "", false});
    return 1;
}
int menu_decl_put_text(const char* key, const char* utf8) {
    std::lock_guard lk(menu_mu);
    const DeclTarget to = decl_target(key);
    if (to.what != DeclTarget::Row || !field_row(rows[to.index])) return 0;
    decl_asks.push_back({key, utf8 ? utf8 : "", true});
    return 1;
}
/// (version 74, #2434 f) The game's actions, typed: a button by its key, the menu's question answered, a mod's effect's
/// player switch, a mod's debug page opened in play
int menu_renderer_action(const LsRendererAction* a) {
    if (!a || a->size != sizeof(LsRendererAction) || a->layout != LS_CAPS_LAYOUT) return -2;
    const char* key = a->key ? a->key : "";
    switch (a->kind) {
    case LS_ACTION_PRESS: return *key ? menu_decl_press(key) : 0;
    case LS_ACTION_ANSWER: return 0;   // (#2434 f: the menu's questions are the game's: none waits here)
    case LS_ACTION_EFFECT: {
        if (!*key) return 0;
        const std::vector<FxSummary> all = fx_effects_of(key);
        if (a->value < 0 || a->value >= (int)all.size()) return -2;
        fx_player_set(all[(size_t)a->value].id, a->on != 0);
        return 1;
    }
    case LS_ACTION_DEBUG:
        if (!*key) return 0;
        ui_debug_open(key);
        close_for_debug = true;
        return 1;
    case LS_ACTION_HOLD_CLOSE:
        close_held.store(a->value != 0, std::memory_order_release);
        if (!a->value) close_asked.store(false, std::memory_order_release);
        return 1;
    case LS_ACTION_SAVE_CACHE:
        pipeline_cache_save(true);
        return 1;
    case LS_ACTION_CLOSE:
        close_asked.store(false, std::memory_order_release);
        close_wanted.store(true, std::memory_order_release);
        return 1;
    default: return -2;
    }
}
/// (version 74) A mod's screen effects, as the renderer runs them
int menu_renderer_effects(const char* mod_id, LsEffectStatus* out, int cap) {
    if (!mod_id || !*mod_id) return 0;
    const std::vector<FxSummary> all = fx_effects_of(mod_id);
    for (int i = 0; out && i < cap && i < (int)all.size(); i++) {
        const FxSummary& f = all[(size_t)i];
        LsEffectStatus& e = out[i];
        e = LsEffectStatus{};
        e.point = (uint8_t)std::clamp(f.point, 0, 255);
        e.on = f.on ? 1 : 0;
        e.player_on = f.player_on ? 1 : 0;
        e.state = (uint8_t)std::clamp(f.state, 0, 255);
        e.gpu_us = (uint32_t)std::clamp<long long>(std::llround(f.gpu_ms * 1000.0), 0, UINT32_MAX);
        size_t n = std::min(f.why.size(), sizeof e.why - 1);   // (cut at a character's end)
        while (n > 0 && (static_cast<unsigned char>(f.why[n]) & 0xC0) == 0x80) n--;
        memcpy(e.why, f.why.data(), n);
    }
    return (int)all.size();
}


/// (longshot) The Game language row's choice written to language.txt once the player leaves the row (another row, page or
/// tab, or the menu closed), not at each step on the way to it. When it cannot be written (a read-only folder) the row goes
/// back to what language.txt says, so it never shows a language that was not saved
void game_lang_tick() {
    static const int row = [] {
        for (int i = 0; i < (int)std::size(rows); i++)
            if (rows[i].value == &opts.game_lang) return i;
        return -1;
    }();
    if (row < 0 || opts.game_lang == i18n::game_lang_index()) return;
    if (open_now.load()) return;   // (written as the menu closes: the player may still be choosing)
    if (!i18n::set_game_language(opts.game_lang)) {
        logf("menu: language.txt could not be written: the game language stays %s", i18n::game_lang_code(i18n::game_lang_index()));
        opts.game_lang = i18n::game_lang_index();
        menu_refresh = true;
    }
}

/// (longshot) The screen the window is on, followed while the game runs (every 30 presents): moved to another monitor, or its
/// desktop size changed, the sizes it has that are not offered yet (its modes, its own size, the common sizes of their shapes)
/// join the Output resolution's choices after the player's own, so the numbers chosen keep their sizes; the Aspect ratio row
/// keeps the shape it is at (the list can gain one), and so do the run's start and the restart question's. HOS_DISPLAY_MODES:
/// the list as given
void outputs_follow_screen() {
    static int every = 0;
    static std::string followed_monitor;
    if (++every % 30) return;
    const std::string previous_monitor = followed_monitor;
    const int previous_pick = monitor_pick;
    refresh_monitors();
    const std::string current_monitor = monitor_choice::current_id(fullscreen_monitors);
    if (previous_pick != monitor_pick || previous_monitor != current_monitor) menu_refresh = true;
    if (getenv("HOS_DISPLAY_MODES")) return;
    uint32_t sw = 0, sh = 0;
    if (!screen_size(&sw, &sh) || (sw == outputs_screen.w && sh == outputs_screen.h && previous_monitor == current_monitor)) return;
    outputs_screen = {sw, sh};
    followed_monitor = current_monitor;
    const int slot = [] {
        for (const Row& r : rows)
            if (r.value == &opts.ultrawide) return restart_slot_of(r);
        return -1;
    }();
    // (the shapes the row's values name now: the same shapes after the list grows)
    const bool at_monitor = opts.ultrawide == aspect_monitor_value();
    const std::string now = aspect_shape(opts.ultrawide), started = aspect_shape(aspect_started),
                      restart_from = slot >= 0 ? aspect_shape(restart_state.start[slot]) : std::string();
    std::vector<dm::Size> modes = screen_modes();
    add_screen_size(modes, sw, sh);
    int added = 0;
    for (dm::Size s : dm::with_common(dm::offered(modes))) {
        const int before = last_choice();
        if (s.w == kGameOutput.w && s.h == kGameOutput.h) continue;
        const Out kept = custom_output;
        const int at = output_choice_of(s.w, s.h);
        custom_output = kept;   // (output_choice_of takes a size it does not have as the player's own: not this one)
        if (at == custom_index() && !(kept.w == s.w && kept.h == s.h)) output_extras.push_back({s.w, s.h}), added++;
        (void)before;
    }
    if (added) {
        for (Row& r : rows) {
            if (r.value == &opts.output_res) r.hi = last_choice();
            if (r.value == &opts.ultrawide) r.hi = aspect_last();
        }
        opts.ultrawide = at_monitor && !monitor_shape().empty() ? aspect_index(monitor_shape()) : aspect_index(now);
        aspect_started = aspect_index(started);
        if (slot >= 0) restart_state.restart_value(slot, aspect_index(restart_from));
        menu_refresh = true;
    }
    logf("vk: the window's screen is %ux%u (%s): %d sizes added to the Output resolution's", sw, sh,
         dm::ratio_name({sw, sh}).c_str(), added);
}

void menu_tick() {
    ui_tick();   // ((longshot) the mods' UI first: its input handed over, its newest frame taken; nothing with a host that has no UI)
    std::lock_guard lk(menu_mu);   // (the control bridge's settings: menu_setting_set)
    settings_decl_tick();   // (the Settings system mod's presses and typed texts: menu_decl_press, menu_decl_put_text)
    share_finish();   // (Save my pipeline list's worker, done)
    fullscreen_tick();
    game_lang_tick();
    outputs_follow_screen();
    if (const uint64_t size = output_preview_take_rebuilt_size())
        menu_output_rebuilt((uint32_t)(size >> 32), (uint32_t)size);
    enum { K_N = 18 };
    static bool held[K_N];
    static const int keys[K_N] = {VK_INSERT, VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_ESCAPE, VK_F1,   // (F1: for keyboards without Insert)
                                  VK_RETURN, VK_DELETE, VK_BACK,
                                  'Q', 'E', VK_TAB,   // (the tabs: Q and E, Tab and Shift+Tab)
                                  VK_PRIOR, VK_NEXT, VK_HOME, VK_END, VK_F10};   // (the long lists: a page, the ends)
    HWND fg = GetForegroundWindow();
    DWORD pid = 0;
    if (fg) GetWindowThreadProcessId(fg, &pid);
    const bool mine = pid == GetCurrentProcessId();
    // (the microphone test stops without the focus; RX_VK_MENU_SCRIPT's runs never have it (headless, or an unfocused
    // window), so there it counts as focused: its scripted Enter on Test microphone starts the test as a player's does)
    static const bool menu_scripted = getenv("RX_VK_MENU_SCRIPT") != nullptr;
    struct MicTick { bool focused; ~MicTick() { mic_test_tick(focused); } } mic_tick{mine || menu_scripted};
    bool press[K_N] = {};
    for (int i = 0; i < K_N; i++) {
        const bool down = mine && (GetAsyncKeyState(keys[i]) & 0x8000) != 0;
        const int queued = host && host->take_key_press ? host->take_key_press(keys[i]) : 0;
        // Read both keys even if one is disabled, so old presses cannot toggle the menu after a change.
        // (F1 always opens the menu; Menu shortcut's F1 only leaves Insert to an overlay)
        const bool enabled = keys[i] != VK_INSERT || opts.menu_shortcut != 1;   // (Insert: all but F1 only)
        // (a queued press counts while the window has the focus; the control bridge's always: a test's windowed run)
        press[i] = enabled && (host && host->take_key_press ? mkw_vk_key_press_counts(queued, mine) != 0 : down && !held[i]);
        held[i] = down;
        if (press[i]) pad_last = false;   // (the keys: their names in the prompts)
    }
    // (longshot) the gamepads, by position: Home, or Select and Start together, as Insert; the D-pad as the arrows; the
    // buttons the Switch's A and B are bound to as Enter and Esc, as in the game (vk_menu_keys.h; with the Nintendo layout A
    // is the right face button), not while a binding waits for its button
    static uint32_t pad_held = 0;
    const uint32_t raw = mine && host && host->pad_raw ? host->pad_raw() : 0, pad_press = raw & ~pad_held;
    const uint32_t chord = 1u << HOS_PAD_BACK | 1u << HOS_PAD_START;
    const bool chord_now = (raw & chord) == chord && (pad_held & chord) != chord;
    pad_held = raw;
    if (pad_press) pad_last = true;   // (a controller: its buttons in the prompts)
    {   // (RX_VK_UI_PROMPTS=pad or keys: the prompts for screenshots of test runs, which have no controller and no focus)
        static const char* force = getenv("RX_VK_UI_PROMPTS");
        if (force) pad_last = !strcmp(force, "pad");
    }
    auto pad = [&](int p) { return (pad_press >> p & 1) != 0; };
    // (longshot) a DualShock 4's or DualSense's touchpad click is F1: it opens and closes the menu as the key does
    if (pad(HOS_PAD_TOUCHPAD)) press[6] = true;
    if (host && host->binding)   // (A and B as bound now: the Controls page or the Layout preset can change them)
        menu_keys::confirm_back(host->binding(HOS_BIND_PAD, HOS_SW_A, 0), host->binding(HOS_BIND_PAD, HOS_SW_B, 0), &pad_confirm,
                                &pad_back);
    pad_paste = menu_keys::paste(pad_confirm, pad_back);   // (longshot: a text field's paste, on a button neither is on)
    {   // (the controller's own button for the menu: the Controller menu button row)
        const int menu_pad = opts.pad_menu == 1 ? (int)HOS_PAD_GUIDE : opts.pad_menu == 2 ? (int)HOS_PAD_LPADDLE1
                           : opts.pad_menu == 3 ? (int)HOS_PAD_RPADDLE1 : -1;
        if ((menu_pad >= 0 && pad(menu_pad)) || chord_now) press[0] = true;
    }
    bool repeated[5] = {};   // (longshot: the presses this tick that are a held key's repeats: not the permission prompt's)
    {   // holding an arrow or the D-pad repeats it: after 0.35 s, 12 a second, then 30 a second after 1.5 s held
        static int64_t held_since[5], next_repeat[5];
        const int pads[5] = {0, HOS_PAD_UP, HOS_PAD_DOWN, HOS_PAD_LEFT, HOS_PAD_RIGHT};
        const int64_t t = prof_now();
        for (int i = 1; i <= 4; i++) {
            const bool down = held[i] || (open_now.load() && (raw >> pads[i] & 1));
            if (!down) { held_since[i] = 0; continue; }
            if (!held_since[i]) { held_since[i] = t, next_repeat[i] = t + 350000000LL; continue; }
            if (t >= next_repeat[i] && open_now.load()) {
                if (!press[i]) repeated[i] = true;
                press[i] = true;
                next_repeat[i] = t + (t - held_since[i] > 1500000000LL ? 33000000LL : 83000000LL);
            }
        }
    }
    if (open_now.load()) {
        press[1] |= pad(HOS_PAD_UP), press[2] |= pad(HOS_PAD_DOWN), press[3] |= pad(HOS_PAD_LEFT);
        press[4] |= pad(HOS_PAD_RIGHT), press[5] |= pad(pad_back), press[7] |= pad(pad_confirm);
    }
    bool unscripted[K_N];   // (longshot: the presses before RX_VK_MENU_SCRIPT's: the permission prompt takes only these)
    for (int i = 0; i < K_N; i++) unscripted[i] = press[i];
    std::vector<uint32_t> scripted;   // (longshot: RX_VK_MENU_SCRIPT's typing, for the text field that has the keyboard)
    {   // RX_VK_MENU_SCRIPT (test runs, which never have the focus): timed menu keys, "<seconds>:<INS|UP|DOWN|LEFT|RIGHT|ESC|ENTER|TABL|TABR>,...";
        // and the gamepad's face buttons by position, PADS PADE PADW PADN (bottom, right, left, top), as a controller's press.
        // (longshot) TYPE:<text> types the text up to the next comma, as the keyboard would; while a text field has the
        // keyboard ENTER, ESC, LEFT, RIGHT, HOME, END, BACK (Backspace) and DEL are its keys, and the pad's confirm and back too
        static const char* next = getenv("RX_VK_MENU_SCRIPT");
        static const bool at_confirmation = next && !strncmp(next, "confirm:", 8);
        static int64_t start = at_confirmation ? 0 : prof_now();
        if (at_confirmation && !start && output_preview_seconds() > 0) {
            next += 8;
            start = prof_now();
        }
        double at;
        char key[8];
        int n = 0;
        if (next && start && sscanf(next, "%lf:%7[A-Z]%n", &at, key, &n) == 2 && (prof_now() - start) / 1e9 >= at) {
            static const char* names[] = {"INS", "UP", "DOWN", "LEFT", "RIGHT", "ESC", "", "ENTER", "", "", "TABL", "TABR"};
            static const struct { const char* name; int vk; } edit_keys[] = {
                {"ENTER", VK_RETURN}, {"ESC", VK_ESCAPE}, {"LEFT", VK_LEFT}, {"RIGHT", VK_RIGHT}, {"HOME", VK_HOME},
                {"END", VK_END}, {"BACK", VK_BACK}, {"DEL", VK_DELETE}};
            if (!strcmp(key, "TYPE") && next[n] == ':') {
                const size_t len = strcspn(next + n + 1, ",");
                for (size_t i = 0; i < len; i++) scripted.push_back((unsigned char)next[n + 1 + i]);
                n += (int)len + 1;
            }
            for (const auto& k : edit_keys)
                if (editing && !strcmp(key, k.name)) scripted.push_back(HOS_TEXT_KEY | (uint32_t)k.vk);
            for (int i = 0; i < 12; i++) press[i] |= *names[i] && !strcmp(key, names[i]);
            if (ui_hosted()) {   // ((longshot) UI's hosted page takes its input itself: the script's keys handed to it)
                static const struct { const char* name; uint32_t nav; } navs[] = {
                    {"UP", MKW_UI_NAV_UP}, {"DOWN", MKW_UI_NAV_DOWN}, {"LEFT", MKW_UI_NAV_LEFT}, {"RIGHT", MKW_UI_NAV_RIGHT},
                    {"ENTER", MKW_UI_NAV_CONFIRM}, {"ESC", MKW_UI_NAV_BACK}, {"TABL", MKW_UI_NAV_TAB_PREV},
                    {"TABR", MKW_UI_NAV_TAB_NEXT}, {"PADS", MKW_UI_NAV_CONFIRM}, {"PADE", MKW_UI_NAV_BACK}};
                for (const auto& k : navs)
                    if (!strcmp(key, k.name)) ui_host_nav(k.nav);
            }
            static const char* pads[] = {"PADS", "PADE", "PADW", "PADN"};
            for (int p = 0; p < 4; p++)
                if (!strcmp(key, pads[p]) && open_now.load()) {
                    press[5] |= p == pad_back, press[7] |= p == pad_confirm;
                    if (editing && (p == pad_back || p == pad_confirm))
                        scripted.push_back(HOS_TEXT_KEY | (uint32_t)(p == pad_confirm ? VK_RETURN : VK_ESCAPE));
                    pad_last = true;
                }
            next = next[n] == ',' ? next + n + 1 : nullptr;
        }
    }
    // (longshot) the text field that has the keyboard (editing): what was typed since the last frame, in order, and a paste asked
    // with the controller's paste button; the host is told whether one has it, so that the window takes text only then
    uint32_t typed[64];
    int typed_n = 0;
    const bool pasting = editing && open_now.load() && pad(pad_paste);
    if (host && host->take_text && (editing || !ui_owns_text()))   // (a mod window's field has the keyboard: its own)
        typed_n = host->take_text(!editing ? HOS_TEXT_OFF : pasting ? HOS_TEXT_PASTE : HOS_TEXT_ON, typed, 64);
    if (editing && press[0] && !(pad(HOS_PAD_GUIDE) || chord_now)) press[0] = false;   // (Insert is the field's: Shift+Insert pastes)
    if (editing && (press[0] || press[6])) edit_end(false);   // (F1 or Home: the menu closes, the text as it was)
    // (the keyboard's Enter or Esc that ended an edit, as the menu's own press too: its queued press or its key state can come a
    // frame after the text's, and would open the field again or close the menu. Not taken until both keys are up, 50 ms on)
    static int64_t edit_keys_until = 0;
    if (edit_keys_until && (prof_now() < edit_keys_until || ((GetAsyncKeyState(VK_RETURN) | GetAsyncKeyState(VK_ESCAPE)) & 0x8000)))
        press[5] = press[7] = false;
    else edit_keys_until = 0;
    bool tab_left = press[10] || pad(HOS_PAD_LSHOULDER) || pad(HOS_PAD_LTRIGGER);
    bool tab_right = press[11] || press[12] || pad(HOS_PAD_RSHOULDER) || pad(HOS_PAD_RTRIGGER);
    if (press[12] && (GetAsyncKeyState(VK_SHIFT) & 0x8000)) tab_left = true, tab_right = false;
    bool changed = menu_refresh;
    menu_refresh = false;
    // (longshot) the mouse, while the menu is open: the cursor in the window image's pixels (mx, my), tested against the
    // controls as last drawn (hits, vk_menu_hit.h), whether it moved since the last frame, and its clicks and wheel since then
    MkwVkPointer ptr{};
    int mx = -1, my = -1;
    bool mouse = false, moved = false;
    if (open_now.load() && host && host->pointer) {
        mouse = host->pointer(&ptr) != 0;
        int ix = 0, iy = 0;
        menu_hit::to_image(ptr.x, ptr.y, ptr.width, ptr.height, (int)dev.swap_extent.width, (int)dev.swap_extent.height,
                           &ix, &iy);
        if (mouse) mx = ix - (int)menu_ox, my = iy;   // (the menu's column's pixels as last drawn: draw_menu's column_of)
        static int last_x = -1, last_y = -1;
        moved = mouse && mouse_read && (mx != last_x || my != last_y);   // (not the first read: a cursor resting over the
        last_x = mx, last_y = my, mouse_read = true;                     // menu as it opens leaves the selection alone)
        if (moved) pad_last = false;
        if (!mouse) ptr.pressed = 0, ptr.wheel = 0;
    }
    mods_debug_keys();   // (longshot: a mod's debug page by its key, the Open debug page row's)
    {   // (longshot) the permission prompt (game.h game_mod_prompt): a mod asks, and the menu opens for the hosted tree to show
        // it over every page (the Mods tab system mod's); closed again when it opened for it and the prompt is answered
        static bool prompt_opened_menu = false;
        uint32_t serial = 0;
        if (host && host->mods_state) host->mods_state(&serial, nullptr);
        const bool asking = serial != 0;
        if (asking && !open_now.load()) {
            if (editing) edit_end(false);
            prompt_opened_menu = true, open_now = true, page = 0, changed = true;
        } else if (!asking && prompt_opened_menu) {
            prompt_opened_menu = false;
            if (open_now.load() && page == 0) open_now = false, changed = true;
        }
    }
    // (Menu shortcut "Insert, F1 or Esc", the default: Esc on a closed menu opens it, the keyboard's and RX_VK_MENU_SCRIPT's
    // ESC alone (the gamepad's back is Esc only while it is open, above). The press that opened it does not go back a page
    // below. No control can be bound to Esc, so nothing in play changes; the window gives the captured mouse back on the close)
    // (#2434 f: the game's question answered: the menu closes as the player closed it)
    if (close_wanted.exchange(false, std::memory_order_acq_rel) && open_now.load()) open_now = false, page = 0, changed = true;
    const bool esc_opens = opts.menu_shortcut == 2 && press[5] && !open_now.load();
    if (esc_opens) press[5] = false;
    const bool comparing = open_now.load() && reshade_menu::comparing();
    if (comparing && (press[0] || press[6] || press[17])) {
        press[5] = true;
        press[0] = press[6] = press[17] = false;
    }
    // (#2434 f: closing while the game holds the close (its restart question): the game asks it, the menu stays open)
    if ((press[0] || press[6]) && open_now.load() && close_held.load(std::memory_order_acquire)) {
        close_asked.store(true, std::memory_order_release);
        changed = true;
    } else if (press[0] || press[6] || esc_opens) {
        open_now = !open_now.load(), changed = true;
        page = 0;
        // (the layout row shows the controls as they are: host/nn_hid.c keeps them, the ini's pad_ lines, and a saved
        // layout is not applied over them at start)
        if (open_now.load()) opts.pad_layout = detect_pad_layout();
        // (whether the Upscaler row can offer DLSS, FSR and XeSS here, and Frame generation by DLSS FG: asked once)
        if (open_now.load()) dlss_probe(), dlss_fg_probe(), fsr4_probe(), xess_probe();
        if (open_now.load()) refresh_mics();   // (the microphones as they are now)
        if (open_now.load()) refresh_outputs();
        if (open_now.load()) refresh_monitors();
        if (open_now.load()) refresh_nfc();    // (and the NFC tags of the player's folder)
    }
    if (comparing) {
        const auto click = mouse && (ptr.pressed & HOS_MOUSE_LEFT) ? hits.at((float)mx, (float)my) : menu_hit::Hit{};
        const int horizontal = int(press[4]) - int(press[3]);
        const int vertical = int(press[2] || tab_right) - int(press[1] || tab_left);
        const bool cancel = press[5] || (mouse && (ptr.pressed & HOS_MOUSE_RIGHT));
        changed |= reshade_menu::update_comparison(horizontal, vertical, press[7], cancel, click);
    } else if (open_now.load() && editing) {   // (longshot) a text field has the keyboard: the keys type into it (text_edit), nothing else
        int done = kTextGoOn;
        auto feed = [&](uint32_t in) {
            if (done == kTextGoOn) done = text_edit(*editing, in), edit_why = nullptr, changed = true;
        };
        if (!(GetAsyncKeyState(VK_RETURN) & 0x8000)) edit_enter_held = false;
        for (int i = 0; i < typed_n; i++)
            if (!edit_enter_held || typed[i] != (HOS_TEXT_KEY | VK_RETURN)) feed(typed[i]);
        if (done != kTextGoOn) edit_keys_until = prof_now() + 50000000LL;   // (the keyboard's Enter or Esc: above)
        for (const uint32_t in : scripted) feed(in);
        // (the controller edits without a keyboard; the D-pad's repeats use the existing repeat clock)
        const int pads[] = {HOS_PAD_UP, HOS_PAD_DOWN, HOS_PAD_LEFT, HOS_PAD_RIGHT};
        const int keys[] = {VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT};
        for (int i = 0; i < 4; i++)
            if (pad(pads[i]) || (press[i + 1] && (raw >> pads[i] & 1))) feed(HOS_TEXT_KEY | (uint32_t)keys[i]);
        if (pad(HOS_PAD_RSHOULDER)) feed(HOS_TEXT_KEY | VK_INSERT);
        if (pad(HOS_PAD_LSHOULDER)) feed(HOS_TEXT_KEY | (editing->caret < editing->len ? VK_DELETE : VK_BACK));
        if (pad(pad_confirm)) feed(HOS_TEXT_KEY | VK_RETURN);
        if (pad(pad_back)) feed(HOS_TEXT_KEY | VK_ESCAPE);
        if (mouse && done == kTextGoOn) {   // (a left click sets the text, a right click puts it back; no wheel scrolling)
            if (ptr.pressed & HOS_MOUSE_LEFT) done = kTextDone;
            if (ptr.pressed & HOS_MOUSE_RIGHT) done = kTextCancel;
        }
        if (done != kTextGoOn) edit_end(done == kTextDone), changed = true;
    } else if (open_now.load()) {
        // (the body drawn by the mods' UI: its keys are the page's; the restart question is its "@ask", whose
        // answer is the game's, #2434 f)
        if (ui_hosted()) {
            // ((longshot) UI's page has the input (vk_ui.cpp took it): Back is the menu's only when the page did not
            // take it, or a "@close" control closes the menu)
            const uint32_t asks = ui_take_host_asks();
            for (int k : {1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12}) press[k] = false;   // (not 6, F1: the menu's own)
            press[5] = (asks & (MKW_UI_OUT_BACK | MKW_UI_OUT_CLOSE)) != 0;
            if (close_for_debug.exchange(false)) open_now = false, page = 0;   // (the Mods tab's Open debug page)
            changed = true;
        } else {
            // (no page yet: the menu's keys do nothing but Back)
            for (int k : {1, 2, 3, 4, 7}) press[k] = false;
            if (ptr.pressed & HOS_MOUSE_RIGHT) press[5] = true;   // (as Esc, when the tree did not take it)
        }
        if (press[5] && close_held.load(std::memory_order_acquire)) {
            close_asked.store(true, std::memory_order_release);   // (the game's restart question first)
            changed = true;
        } else if (press[5]) {
            open_now = false;
        }
    }
    {   // (longshot) the window lets the mouse go while the menu is open, or a mod's window has the focus (vk_ui.cpp), and
        // takes it back after (host/display.c): told from here alone for both, so the two never tell the window apart
        static bool told = false;
        const bool now_open = open_now.load();
        const bool free_mouse = now_open || ui_window_focused();   // (not let go and taken back as the menu closes over one)
        if (!now_open) {
            mouse_read = false;
            edit_end(false);   // (longshot: a text field being edited, its text as it was)
        }
        if (free_mouse != told && app_window()) {
            told = free_mouse;
            PostMessageA(app_window(), WM_APP + 8, (WPARAM)free_mouse, (LPARAM)(now_open && esc_opens));
        }
    }
    fps_level_now.store(fps_stats::level_of(opts.show_fps), std::memory_order_relaxed);   // (what vk_fps.cpp measures)
    if (opts.show_fps) {
        static int64_t next = 0, last_game = 0, last_shown = 0;
        const int64_t now = prof_now();
        double shown = 0, game = 0;
        if (fps_take(now, shown_frames.load(), game_frames.load(), &next, &last_shown, &last_game, &shown, &game)) {
            snprintf(fps_text, sizeof fps_text, "%.0f", shown);
            fps_rate_now = opts.framegen >= 1 ? game : shown;   // (the game's own against its cap, with frame generation too)
            // (the game's own rate, "Base", and who makes the frames: DLSS FG, FSR 3.1 FG or Built-in FG, or DLSS FG paused)
            const char* who = framegen_maker_name();
            // (in the menu's language: the engine's strings, game/strings, its key's translation filled once, as the
            // start-up screen's: the counter draws with Tab, past ui::'s translation)
            if (opts.framegen >= 1) {
                const ProgressText sub = who ? ProgressText{"Base %.0f, %s", {std::to_string(std::lround(game)), who}}
                                             : ProgressText{"Base %.0f", {std::to_string(std::lround(game))}};
                snprintf(fps_sub, sizeof fps_sub, "%s", fill_format(i18n::engine(sub.key.c_str()), sub.vars).c_str());
            } else {
                fps_sub[0] = 0;
            }
        }
        static int64_t texts_next = 0;   // (the lines past the number: four times a second, each over the last half second)
        if (now >= texts_next) texts_next = now + fps_stats::kSecond / 4, fps_texts(now);
    }
}

/// (longshot) Once a present: the Vibration strength row changed with the menu open, and the new strength is felt at once,
/// a short buzz, which also shows that the controller vibrates. Whatever changed it: the keys, the mouse
void menu_rumble_tick() {
    static int was = -1;
    if (was >= 0 && opts.rumble != was && menu_is_open() && host && host->rumble_test) host->rumble_test();
    was = opts.rumble;
}
void menu_record(VkCommandBuffer cmd, uint32_t index, uint32_t w, uint32_t h, int colour_vision) {
    const bool start = startup_on.load(std::memory_order_acquire);
    const bool fps = opts.show_fps && !start;   // (no game frames yet: not "0 FPS" over the start-up screen)
    const bool open = open_now.load(std::memory_order_relaxed);
    const bool ui = ui_shown();      // ((longshot) UI's frame: something to draw, or textures to take)
    if (!start && !fps && !open && !ui) {   // (nothing shows: no ImGui frame, no render pass)
        // (but a new window size or Menu size since the last bake: one frame with nothing drawn that bakes the menu's glyphs
        // and measures its page for the new size, so the next open has no hitch whatever was resized while nothing showed)
        if (prebake_needed(w, h) && ui::begin(w, h)) {
            ui::Ctx c = ui_ctx(w, h);
            prebake(c);
            ::mkwvk::rec::boundary(::mkwvk::rec::B_DIRECT);   // (Dear ImGui records into cmd directly, its backend through its own pointers: what this thread recorded through vk_work.h reaches cmd first)
            ui::record(cmd, index, w, h, colour_vision);
            return;
        }
        ui::idle();
        return;
    }
    if (!ui::begin(w, h)) return;
    ui::Ctx c = ui_ctx(w, h);
    prebake(c);   // (the menu's glyphs at this size, before it opens: no hitch then)
    if (start) draw_startup(c);   // (under the menu)
    if (ui) ui_draw(c.d);   // ((longshot) UI: over the game and the start-up screen, under the menu)
    if (open) draw_menu(c);
    if (fps) draw_fps(c, open);
    ::mkwvk::rec::boundary(::mkwvk::rec::B_DIRECT);   // (Dear ImGui records into cmd directly, its backend through its own pointers: what this thread recorded through vk_work.h reaches cmd first)
    ui::record(cmd, index, w, h, colour_vision);
}

void menu_record_image(VkCommandBuffer cmd, VkImage image, VkImageView view, uint32_t w, uint32_t h) {
    const bool open = open_now.load(std::memory_order_relaxed);
    const bool fps = opts.show_fps && !startup_on.load(std::memory_order_acquire);
    ui_shot_size(w, h);
    const bool ui = ui_shown();   // ((longshot) UI's frame, laid out at this size)
    if (!open && !fps && !ui) return;
    if (!ui::begin(w, h)) return;
    ui::Ctx c = ui_ctx(w, h);
    if (ui) ui_draw(c.d);
    if (open) draw_menu(c);
    if (fps) draw_fps(c, open);
    ::mkwvk::rec::boundary(::mkwvk::rec::B_DIRECT);   // (Dear ImGui records into cmd directly, its backend through its own pointers: what this thread recorded through vk_work.h reaches cmd first)
    ui::record_to(cmd, image, view, w, h);
}


bool intel_compiler_row();
int menu_pipeline_list_state();
void menu_caps_reshade(LsCapabilities* out);    // (menu/reshade.cpp, menu/audio.cpp, menu/upscaler.cpp: #2434 f, 4b-2)
void menu_caps_audio(LsCapabilities* out);
void menu_caps_output(LsCapabilities* out);   // (menu/output.cpp: the Aspect ratio's values)
void menu_caps_nfc(LsCapabilities* out);      // (menu/nfc.cpp: the NFC folder's tags)
void menu_caps_upscaler(LsCapabilities* out);   // (menu/pipeline_list.cpp: Save my pipeline list's press, as the status says it)   // (menu/intel.cpp: Intel graphics on Windows, the Intel rows')
// ---- (longshot, #2434 step c) the game's settings as a typed snapshot, and what the renderer alone knows ----
// (vk_api.h version 71: settings_apply, capabilities, renderer_status; game/settings_abi.h, game/settings_caps.h). The game
// owns every setting; until the renderer's rows go (#2434 step f) the rows are still the menu's, and a snapshot sets them as
// the game holds them: no save (the game writes the file), no Quality preset made Custom (the game's preset already set
// its rows), no restart question (the game keeps its own).
namespace menu {
namespace {
std::vector<SettingsApplier>& appliers() {
    static std::vector<SettingsApplier> all;
    return all;
}
} // namespace
int add_settings_applier(const char* name, std::initializer_list<const char*> keys, SettingsApply apply) {
    appliers().push_back({name, std::vector<const char*>(keys), apply});
    return static_cast<int>(appliers().size());
}
const std::vector<SettingsApplier>& settings_appliers() { return appliers(); }
const LsSettings* first_snapshot() { return have_first ? &first_now : nullptr; }
bool starting() { return start_pass; }
namespace {
std::vector<Press>& presses() {
    static std::vector<Press> all;
    return all;
}
} // namespace
int add_press(const char* key, void (*press)(), bool confirm) {
    presses().push_back({key, press, confirm});
    return static_cast<int>(presses().size());
}
std::vector<Lock>& lock_list() {
    static std::vector<Lock> all;
    return all;
}
int add_lock(const char* key, const char* (*why)()) {
    lock_list().push_back({key, why});
    return static_cast<int>(lock_list().size());
}
const std::vector<Lock>& locks() { return lock_list(); }
const Press* find_press(const char* key) {
    for (const Press& p : presses())
        if (key && !strcmp(p.key, key)) return &p;
    return nullptr;
}
bool settings_applier_owns(const char* key) {
    for (const SettingsApplier& a : appliers())
        for (const char* k : a.keys)
            if (!strcmp(k, key)) return true;
    return false;
}
} // namespace menu
bool menu_value_held(const int* value) { return held_now(value); }
// (#2434 f) The core's settings from the game's snapshot: the HDR values the renderer presents with (the hdr system mod's,
// which has no row of the renderer's), and the rows whose effects are the core's own: the samplers made again for the
// filtering and the preset, the transition autosave told to the host, the Button prompts' restart value when the host
// takes them live (a restart row: the start's)
MENU_SETTINGS(core, "hdr", "hdr_paper_white", "hdr_peak_brightness", "hdr_contrast", "anisotropic_filtering",
              "quality_preset", "autosave:", "button_prompts") {
    opts.hdr = std::clamp(now.hdr, 0, 2);
    opts.hdr_white = std::clamp(now.hdr_paper_white, 80, 400);
    opts.hdr_peak = std::clamp(now.hdr_peak_brightness, 400, 4000);
    opts.hdr_contrast = std::clamp(now.hdr_contrast, 50, 200);
    const bool aniso = take_setting(opts.anisotropy, now.anisotropic_filtering, 0, 4);
    const bool preset = take_setting(opts.preset, now.quality_preset, 0, 6);
    if (aniso || preset) samplers_changed();
    if (take_setting(opts.transition_autosave, now.autosave, 0, 1)) sync_transition_autosave();
    if (take_setting(opts.prompts, at_start.button_prompts, 0, 6))
        for (const Row& r : rows)
            if (r.value == &opts.prompts) prompts_at_once(r);
}
namespace {
/// A row's value set from the game's snapshot: the effects of a change, as set_row makes them, without its save, its
/// preset or its restart note
void apply_from_game(Row& r, int v) {
    const int prev_res = opts.resolution, prev_dlss = opts.dlss;
    *r.value = std::min(std::max(v, r.lo), r.hi);
    if (r.setting && r.setting->on_change) r.setting->on_change(*r.value);
    if (r.value == &opts.transition_autosave) sync_transition_autosave();
    if (r.value == &opts.anisotropy || r.value == &opts.dlss || r.value == &opts.resolution || r.value == &opts.preset ||
        opts.dlss != prev_dlss || opts.resolution != prev_res)
        samplers_changed();
    if (r.value == &opts.dlss || r.value == &opts.resolution || r.value == &opts.dlss_model ||
        opts.dlss != prev_dlss || opts.resolution != prev_res)
        temporal_reset_failure();
    prompts_at_once(r);
}
/// The rows' lines handed to the game, which owns the options file (#2434 d): save() hands them over, never writing the
/// file itself once the game owns it
void hand_back_lines() { save(); }
/// A snapshot of this layout: the one game/settings_abi.h was made with
bool snapshot_ok(const LsSettings* s) {
    return s && s->size == sizeof(LsSettings) && s->layout == LS_SETTINGS_LAYOUT;
}
/// A name copied into a fixed field, NUL-ended, cut at a character's end
void put_name(char* out, size_t cap, const std::string& name) {
    size_t n = std::min(name.size(), cap - 1);
    while (n > 0 && (static_cast<unsigned char>(name[n]) & 0xC0) == 0x80) n--;
    memcpy(out, name.data(), n);
    out[n] = 0;
}
} // namespace

int menu_settings_apply(const LsSettings* now, const LsSettings* at_start) {
    if (!snapshot_ok(now) || !snapshot_ok(at_start)) return 0;
    // (#2434 d: the game owns the options file from its first snapshot on. One before menu_init is kept for it: its rows
    // read their lines from the game's then, with this over them)
    if (!menu_inited.load(std::memory_order_acquire)) {
        std::lock_guard lk(menu_mu);
        first_now = *now, first_at_start = *at_start, have_first = true;
        return 1;
    }
    struct Field {
        const char* key;
        int now, start;
    };
    const Field fields[] = {
#define LS_FIELD(name, key) {key, now->name, at_start->name},
        LS_SETTINGS_INTS(LS_FIELD)
#undef LS_FIELD
    };
    bridge_probe_first();
    std::lock_guard lk(menu_mu);
    // (each field's row by its key: a row that takes a restart from the start's snapshot, every other from now's. The sizes
    // and the devices' choices go by their own lists and ids: the game's settings service applies them from step d on)
    for (const Field& f : fields)
        for (Row& r : rows) {
            if (!r.value || r.heading || (r.setting && r.setting->unsaved) || strcmp(ini_key(r), f.key) ||
                menu::settings_applier_owns(f.key))
                continue;
            const int v = r.restart ? f.start : f.now;
            if (*r.value != v && !row_fixed(r.value)) apply_from_game(r, v);
        }
    // (#2434 f: the modules' own appliers, which read their fields from the snapshot and run their effects themselves)
    for (const menu::SettingsApplier& a : menu::settings_appliers()) a.apply(*now, *at_start);
    menu_refresh = true;
    // (what the rows made of it goes back to the game: a value held to what runs here, a layout preset's bindings and
    // prompts, the host's controls; the game takes only what differs, and writes the file itself)
    hand_back_lines();
    return 1;
}

int menu_capabilities(LsCapabilities* out) {
    if (!out) return 0;
    *out = LsCapabilities{};
    out->size = sizeof(LsCapabilities);
    out->layout = LS_CAPS_LAYOUT;
    if (!dev.props.vendorID) return 0;   // (the card not chosen yet)
    bridge_probe_first();
    const unsigned up = upscalers_available();
    const auto has = [&](int upscaler, uint32_t bit) { return (up & ur::bit(upscaler)) ? bit : 0u; };
    uint32_t bits = has(ur::DLSS, LS_CAP_DLSS) | has(ur::DLAA, LS_CAP_DLAA) | has(ur::FSR3, LS_CAP_FSR3) |
                    has(ur::FSR4, LS_CAP_FSR4) | has(ur::FSR4_AA, LS_CAP_FSR4_AA) | has(ur::XESS, LS_CAP_XESS) |
                    has(ur::XESS_AA, LS_CAP_XESS_AA);
    if (framegen_by_dlss_offered()) bits |= LS_CAP_DLSS_FG;
    bits |= LS_CAP_BUILTIN_FG | LS_CAP_FSR3_FG | LS_CAP_FRAMEGEN | LS_CAP_PRESENT_QUEUE | LS_CAP_MICROPHONE;
    if (dev.hdr || (dev.hdr_sdr_why != hdr_sdr_no_extension && dev.hdr_sdr_why != hdr_sdr_driver)) bits |= LS_CAP_HDR;
    if (reflex_available()) bits |= LS_CAP_REFLEX;
    if (antilag_available()) bits |= LS_CAP_ANTI_LAG;
    if (intel_compiler_row()) bits |= LS_CAP_INTEL;
    if (dev.props.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU) bits |= LS_CAP_LAPTOP;   // (Set up for a weak laptop: menu/laptop.cpp laptop_row)
    if (fsr4_why() == FSR_OK && fsr4_lite_available()) bits |= LS_CAP_FSR4_LITE;   // (the FSR 4 model: ur::fsr4_model_shown)
    out->has = bits;
    out->vendor = dev.props.vendorID;
    out->framegen_most = 8;   // (Frame generation's 8x: DLSS FG's own most is the row's line, framegen_capped)
    out->auto_tier = (uint8_t)std::clamp(auto_choice.tier, 0, 5);
    out->auto_upscaler = (uint8_t)std::clamp(auto_choice.upscaler, 0, (int)ur::kUpscalers - 1);   // (the game's Auto, #2434 d)
    out->auto_resolution = (uint8_t)std::clamp(auto_choice.resolution, 0, ur::kValues - 1);
    std::lock_guard lk(menu_mu);
    const std::vector<Out>& sizes = outputs();
    for (size_t i = 1; i < sizes.size() && out->n_sizes < LS_CAPS_SIZES; i++) {   // (after the game's own, outputs()[0])
        LsSize& z = out->sizes[out->n_sizes++];
        z.w = (uint16_t)std::min<uint32_t>(sizes[i].w, UINT16_MAX);
        z.h = (uint16_t)std::min<uint32_t>(sizes[i].h, UINT16_MAX);
        // (as its row's text was made, tx_output_res: the picture it makes, "(native)" the screen's own size)
        bool native = false;
        const Out picture = picture_for((int)i, &native);
        z.picture_w = (uint16_t)std::min<uint32_t>(picture.w, UINT16_MAX);
        z.picture_h = (uint16_t)std::min<uint32_t>(picture.h, UINT16_MAX);
        z.native = native ? 1 : 0;
        z.reduced = 0;   // (the game's own reduced size is outputs()[0], the setting's own choice, not listed here)
    }
    for (size_t i = 0; i < fullscreen_monitors.size() && out->n_monitors < LS_CAPS_NAMES; i++)
        put_name(out->monitors[out->n_monitors++], LS_CAPS_NAME_BYTES, fullscreen_monitors[i].name);
    for (size_t i = 0; i < gpu_device_names.size() && out->n_gpus < LS_CAPS_NAMES; i++)
        put_name(out->gpus[out->n_gpus++], LS_CAPS_NAME_BYTES, gpu_device_names[i]);
    // (#2434 f, 4b-2: what the rows knew alone: the lists, the reasons, Frame generation's ends)
    out->dlss_fg_most = (uint8_t)std::clamp(dlss_fg_most(), 0, 255);
    out->framegen_by_fixed = framegen_by_fixed() ? 1 : 0;
    menu_caps_reshade(out);
    menu_caps_audio(out);
    menu_caps_output(out), menu_caps_nfc(out);
    out->n_menu_langs = 0, out->n_game_langs = 0;   // (the languages by their own names: the Menu language's after Auto)
    for (int i = 0; i < i18n::lang_count() && out->n_menu_langs < LS_CAPS_LANGS; i++)
        snprintf(out->menu_langs[out->n_menu_langs++], LS_CAPS_NAME_BYTES, "%s", i18n::lang_name(i));
    for (int i = 0; i < i18n::game_lang_count() && out->n_game_langs < LS_CAPS_LANGS; i++)
        snprintf(out->game_langs[out->n_game_langs++], LS_CAPS_NAME_BYTES, "%s", i18n::game_lang_name(i));
    menu_caps_upscaler(out);
    // (the settings locked now and why: the modules' lock functions, MENU_LOCK, apart from the rows)
    for (const menu::Lock& lock : menu::locks()) {
        const char* why = lock.why();
        if (!why || out->n_locked >= LS_CAPS_LOCKS) continue;
        LsLocked& l = out->locked[out->n_locked++];
        snprintf(l.key, sizeof l.key, "%s", lock.key);
        snprintf(l.why, sizeof l.why, "%s", why);
    }
    // (moves on when a list or a lock does: the game reads them again)
    uint64_t lists = 1469598103934665603ull;
    const auto mix = [&](const void* p, size_t n) {
        for (size_t i = 0; i < n; i++) lists = (lists ^ ((const unsigned char*)p)[i]) * 1099511628211ull;
    };
    mix(out->reshade_files, sizeof out->reshade_files), mix(out->outputs, sizeof out->outputs), mix(out->mics, sizeof out->mics);
    mix(out->upscaler_why, sizeof out->upscaler_why), mix(out->locked, sizeof out->locked);
    mix(out->aspects, sizeof out->aspects), mix(&out->aspect_monitors, sizeof out->aspect_monitors);
    mix(out->nfc_tags, sizeof out->nfc_tags), mix(&out->n_menu_langs, sizeof out->n_menu_langs);
    out->generation = ((uint64_t)out->n_sizes << 32 ^ (uint64_t)out->n_monitors << 16 ^ out->n_gpus ^ (uint64_t)bits << 40) ^ lists;

    return 1;
}

int menu_renderer_status(LsRendererStatus* out) {
    if (!out) return 0;
    *out = LsRendererStatus{};
    out->size = sizeof(LsRendererStatus);
    out->layout = LS_CAPS_LAYOUT;
    const int family = menu_upscaler_family();
    out->upscaler = family == HOS_UPSCALER_DLSS ? LS_RUNNING_DLSS
                    : family == HOS_UPSCALER_FSR ? LS_RUNNING_FSR
                    : family == HOS_UPSCALER_XESS ? LS_RUNNING_XESS : LS_RUNNING_NONE;
    out->memory_tier = (uint8_t)std::clamp(menu_memory_tier(), 0, 5);
    out->render_thread = (uint8_t)((menu_render_thread() ? 1 : 0) | (menu_recorder_thread() ? 2 : 0));
    // (hdr_native, the rest: vk_replay.cpp renderer_status)
    out->vibration = (uint8_t)std::clamp(menu_vibration_status_option(), 0, 255);
    out->menu_open = menu_is_open() ? 1 : 0;
    // (the menu mod's questions: the renderer still waits on them, the menu mod asks them in its words, #2434 e)
    // (preview_seconds and question: the game's now, settings-host's status, #2434 f)
    out->mic_state = mic_test_state;
    out->mic_levels[0] = std::clamp(mic_levels[0], 0, 1000);
    out->mic_levels[1] = std::clamp(mic_levels[1], 0, 1000);
    snprintf(out->menu_lang, sizeof out->menu_lang, "%s", i18n::lang_code());
    out->close_asked = close_asked.load(std::memory_order_acquire) ? 1 : 0;
    out->pipeline_list = (uint8_t)menu_pipeline_list_state();
    {   // (the options file's lines that are the renderer's own: the game writes them)
        std::lock_guard ol(own_lines_mu);
        out->lines_known = own_lines.known ? 1 : 0;
        out->memory_budget = own_lines.memory_budget;
        out->auto_steps = own_lines.auto_steps, out->auto_went_down = own_lines.auto_went_down ? 1 : 0;
        out->auto_for = own_lines.auto_for, out->auto_tuned = own_lines.auto_tuned;
        const auto put = [](char* to, size_t cap, const std::string& t) { snprintf(to, cap, "%s", t.c_str()); };
        put(out->gpu_device_id, sizeof out->gpu_device_id, own_lines.gpu_device_id);
        put(out->microphone_device, sizeof out->microphone_device, own_lines.microphone_device);
        put(out->audio_output_device_id, sizeof out->audio_output_device_id, own_lines.output_id);
        put(out->audio_output_device_name, sizeof out->audio_output_device_name, own_lines.output_name);
        put(out->fullscreen_monitor_id, sizeof out->fullscreen_monitor_id, own_lines.monitor_id);
        put(out->fullscreen_monitor_name, sizeof out->fullscreen_monitor_name, own_lines.monitor_name);
    }
    return 1;
}

// (#2434 f: the Controls page's Reset to defaults, by its key apart from the rows)
MENU_PRESS(bindings_reset, "bindings_reset", false) { bindings_reset_all(); }

} // namespace mkwvk
