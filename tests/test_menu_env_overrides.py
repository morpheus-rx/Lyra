"""An environment switch over a menu row lasts for its run: longshot_options.ini keeps the player's value.

RX_VK_FRAMEGEN_MULT, RX_VK_PACE, RX_VK_UPSCALE, HOS_REALTIME_STEP, HOS_DYNRES and HOS_OUTPUT_RES are applied to the
rows in menu_init, and so is RX_VK_QUEUE_PRIORITY to the Debug tab's Game queue priority row (a level Low, an off word Off,
read by device_policy.h's queue_priority_switch_row, by parse_queue_priority as the device reads it). They used to be
copied into the rows as if chosen, so the next save (any row changed in the menu) wrote them into the player's options
for good. Compile the menu's real save() and the overrides' part of menu_init with
small stand-ins and check what the file gets. No game or GPU is needed.
"""
import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from menu_model_fixture import menu_model_prelude, output_engine, unbroken  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]


def block(text, start):
    opening = text.index("{", start)
    depth = 0
    for at in range(opening, len(text)):
        depth += text[at] == "{"
        depth -= text[at] == "}"
        if depth == 0:
            return text[start:at + 1]
    raise SystemExit("unterminated block at %d" % start)


def definition(text, name):
    match = re.search(re.escape(name) + r"\([^;{]*\)\s*\{", text)
    if not match:
        raise SystemExit("missing definition: " + name)
    return block(text, match.start())


FIXTURE = r"""
#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <mutex>   // (save() locks since the control bridge, #926)
#include <cerrno>   // (save(): what failed, the options file's mode, its move)
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif
#include <string>
#include "longshot_env.h"   // (gpu/vk/compat: env_value_off, the switches' rule)
#include "hos_wide_size.h"   // (host/: the output sizes the menu accepts, hos_output_size_valid)
#include "display_modes.h"   // (gpu/vk/: the sizes the Output resolution offers)
#include "vk_fsr4.h"
#include "../../game/options.h"   // (the game's option ids: HOS_OPT_SKIP_OPENING, whose row is the game's)
using namespace mkwvk;
namespace mkwvk {
int fsr4_model_env() {
    const char* value = std::getenv("RX_VK_FSR4_MODEL");
    return value && std::strcmp(value, "lite") == 0 ? 1 : -1;
}
Fsr4Model live_model = FSR4_MODEL_AUTO;
void dlss5_publish() {}   // (menu/dlss5.cpp: the renderer told what the DLSS 5 rows hold)
int dlss5_model_env() { return -1; }   // (menu/dlss5.cpp: RX_VK_DLSS_NR_MODEL, unset here)
std::string dlss5_custom_text() { return {}; }   // (menu/dlss5.cpp: the DLSS 5 Custom set's options line, none here)
void dlss5_custom_read(const char*) {}
void fsr4_set_model(Fsr4Model model) { live_model = model; }
}
// (the screen's display modes: HOS_DISPLAY_MODES names them here)
std::vector<display_modes::Size> screen_modes() { return {}; }
void outputs_sync() {}   // (the rows' ends and the Aspect ratio from the sizes read: not what this checks)
// (the main screen: not known here, so no shape is the monitor's and ultrawide= is saved as read)
bool screen_size(uint32_t*, uint32_t*) { return false; }
bool host_screen_size(uint32_t*, uint32_t*) { return false; }
std::string monitor_shape() { return {}; }
int ultrawide_read = 1, aspect_started = -1;
bool aspect_follows_host(int) { return false; }
// (the game's rows' values, game/menu/rows.c: Skip opening's alone is read by the overrides, HOS_SKIP_OPENING)
static int skip_opening_value;
int* menu_game_value(int id) { return id == HOS_OPT_SKIP_OPENING ? &skip_opening_value : nullptr; }
#ifdef _WIN32
static int setenv(const char* name, const char* value, int) { return _putenv_s(name, value); }
#endif

#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %d: %s\n", __LINE__, #x); return 1; } } while (0)
/* OPTIONS */
Options opts;
std::mutex options_save_mu;
/* TABS */
/* ROW */
/* OUTPUTS */
const char* tx(int) { return ""; }
// (the FSR 4 model row is gpu/vk/menu/upscaler.cpp's: saved under its module's key)
const menu::Setting fsr4_model_setting{.key = "fsr4_model", .label = "FSR 4 model", .value = &opts.fsr4_model};
// (the Game queue priority row is gpu/vk/menu/threads.cpp's: saved under its module's key)
const menu::Setting game_queue_setting{.key = "game_queue_priority", .label = "Game queue priority",
                                       .value = &opts.game_queue_priority};
Row rows[] = {
    {TAB_GRAPHICS, "Frame generation", &opts.framegen, 0, 8, 1, tx, ""},
    {TAB_GRAPHICS, "Frame pacing", &opts.pace, 0, 1, 1, tx, ""},
    {TAB_GRAPHICS, "Output resolution", &opts.output_res, 0, 0, 1, tx, ""},   // (its end: the sizes offered, unused here)
    {TAB_GRAPHICS, "Render resolution", &opts.resolution, 0, 6, 1, tx, ""},
    {TAB_GRAPHICS, "Window scaling filter", &opts.upscale, 0, 2, 1, tx, ""},
    {TAB_GRAPHICS, "Sharpness", &opts.sharpness, 0, 100, 10, tx, ""},
    {TAB_GRAPHICS, "FSR 4 model", &opts.fsr4_model, 0, 1, 1, tx, "", nullptr, false, false, -1, false, &fsr4_model_setting},
    {TAB_GAMEPLAY, "Game speed", &opts.realtime, 0, 1, 1, tx, ""},
    {TAB_DEBUG, "Game queue priority", &opts.game_queue_priority, 0, 1, 1, tx, "", nullptr, false, false, -1, false,
     &game_queue_setting},
};
std::string ini_file;
std::string ini_path() { return ini_file; }
std::string mic_want;
int output_pick;
std::string output_want, output_saved_name;   // Playback state used by the real save(); device tests cover selection.
int monitor_pick;
std::string monitor_want, monitor_saved_name; // Monitor selection is saved by identity, not the transient row index.
uint64_t auto_for = 0, auto_tuned = 0;   // (the Quality preset Auto (this PC)'s fingerprints, which save() writes)
#include "gpu_choice.h"   // (the GPU device row saved as the card itself, which save() writes)
namespace gpu_choice = mkwvk::gpu_choice;
std::vector<gpu_choice::Card> gpu_device_cards;
std::string gpu_saved_card;
bool gpu_card_missing = false;
struct { int steps = 0; bool went_down = false; } auto_tuning;   // (and its tuning's steps)
constexpr int HOS_KEY_N = 1, HOS_SW_N = 1, HOS_BIND_PAD = 0, HOS_BIND_KEY = 1, HOS_BIND_SPRINT_AUTO = 2;
constexpr int HOS_KEY_OC_NOTE_L = 1, HOS_KEY_OC_NOTE_X = 1, HOS_KEY_TOGGLE_HUD = 1, HOS_KEY_SPRINT = 1;   /* outside the stub's one row */
const char* const bind_names[1] = {"a"};
struct Host { int (*binding)(int, int, int); } host_value{nullptr}, *host = &host_value;
bool can_bind() { return host->binding != nullptr; }
bool toggle_on(int b) { return ((opts.hold_toggle >> b) & 1) != 0; }   // (the Controls page's Toggle column, as vk_menu.cpp's)
void logf(const char*, ...) {}   // (save()'s line when the file cannot be written)
/* INI_KEY */
/* SAVE */
// (device_policy.h's read of a global priority switch and of the row RX_VK_QUEUE_PRIORITY holds, its own text, over
// VkQueueGlobalPriorityKHR's levels)
namespace mkwvk::policy_rule {
constexpr uint32_t kPriorityLow = 128, kPriorityMedium = 256, kPriorityHigh = 512, kPriorityRealtime = 1024;
/* QUEUE_PRIORITY */
}
namespace mkwvk {
/* QUEUE_SWITCH_ROW */
}
void env_part() {
/* ENV */
}
std::string slurp() {
    std::string text;
    if (FILE* f = std::fopen(ini_file.c_str(), "r")) {
        char line[256];
        while (std::fgets(line, sizeof line, f)) text += line;
        std::fclose(f);
    }
    return text;
}
bool has(const char* line) { return slurp().find(line) != std::string::npos; }

int main(int argc, char** argv) {
    CHECK(argc == 2);
    ini_file = argv[1];
    setenv("HOS_DISPLAY_MODES", "1920x1080,2560x1440", 1);   // (the screen's sizes: the game's own, these, 16:9's common ones)
    FILE* initial = std::fopen(ini_file.c_str(), "w");
    CHECK(initial);
    std::fputs("pad_a=1,17\nkey_a=69,0\ntoggle_a=1\n", initial);
    std::fclose(initial);
    // The player's own: pace off, Per frame, 75%, Bilinear, 3x, a size of their own
    opts.pace = 0, opts.realtime = 0, opts.resolution = 2, opts.upscale = 0, opts.framegen = 3;
    opts.output_res = parse_output("3000x1688");
    CHECK(opts.output_res == custom_index() && custom_index() == 7);   // (2048x1152, 1280x720 to 5120x2880, then the player's)
    setenv("RX_VK_PACE", "1", 1);
    setenv("HOS_REALTIME_STEP", "1", 1);
    setenv("HOS_DYNRES", "1", 1);
    setenv("RX_VK_UPSCALE", "2", 1);
    setenv("RX_VK_FRAMEGEN_MULT", "4", 1);
    setenv("HOS_OUTPUT_RES", "2400x1350", 1);
    setenv("RX_VK_ASTC_RGBA8", "1", 1);
    opts.fsr4_model = 0;
    setenv("RX_VK_FSR4_MODEL", "lite", 1);
    opts.game_queue_priority = 1;   // (the player's Low, the switch's off over it)
    setenv("RX_VK_QUEUE_PRIORITY", "off", 1);
    env_part();
    CHECK(opts.game_queue_priority == 0);
    CHECK(live_model == FSR4_MODEL_LITE);
    CHECK(opts.astc_rgba8 == 1);
    // This run follows the environment
    CHECK(opts.pace == 1 && opts.realtime == 1 && opts.resolution == 0 && opts.upscale == 2 && opts.framegen == 4);
    CHECK(output_at(opts.output_res).w == 2400 && output_at(opts.output_res).h == 1344);
    // An unrelated row changed and saved: the file keeps the player's values
    opts.sharpness = 40;
    save();
    CHECK(has("sharpness=40\n"));
    CHECK(has("fsr4_model=0\n"));
    CHECK(has("pad_a=1,17\n") && has("key_a=69,0\n") && has("toggle_a=1\n"));
    CHECK(has("frame_pacing=0\n"));
    CHECK(has("game_speed=0\n"));
    CHECK(has("resolution=2\n"));
    CHECK(has("upscaling=0\n"));
    CHECK(has("frame_generation=3\n"));
    CHECK(has("output_res=3000x1688\n"));
    CHECK(has("game_queue_priority=1\n"));
    CHECK(opts.pace == 1 && opts.framegen == 4);   // (and the run still has the environment's)
    // The player changes an overridden row: theirs from then on, also when it comes back to the environment's value
    opts.pace = 0;
    save();
    CHECK(has("frame_pacing=0\n"));
    opts.pace = 1;
    save();
    CHECK(has("frame_pacing=1\n"));
    opts.framegen = 2;
    save();
    CHECK(has("frame_generation=2\n"));
    CHECK(has("upscaling=0\n"));   // (the others still the player's)
    opts.output_res = parse_output("2560x1440");
    CHECK(opts.output_res == 3 && output_at(3).w == 2560 && output_at(3).h == 1440);
    save();
    CHECK(has("output_res=2560x1440\n"));
    // A preset sets an overridden row to the very value the environment forced: the menu's, saved
    CHECK(has("game_speed=0\n"));
    env_release(&opts.realtime);
    save();
    CHECK(has("game_speed=1\n"));
    host->binding = [](int set, int, int slot) {
        return set == HOS_BIND_PAD ? (slot ? 17 : 1) : (slot ? 0 : 69);
    };
    save();
    CHECK(has("pad_a=1,17\n") && has("key_a=69,0\n") && has("toggle_a=0\n"));
    CHECK(!has("toggle_a=1\n"));   // the old flag must not overwrite the new one on reload
    opts.hold_toggle = 1;
    save();
    CHECK(has("toggle_a=1\n") && !has("toggle_a=0\n"));
    setenv("RX_VK_FSR4_MODEL", "", 1);
    opts.fsr4_model = 1;
    live_model = FSR4_MODEL_AUTO;
    env_part();
    CHECK(live_model == FSR4_MODEL_LITE);
    {   // (the Game queue priority row as RX_VK_QUEUE_PRIORITY holds it, read as device_policy_env reads it: a level Low, an
        // off word Off, and a value the device ignores, or none, holds nothing: the row stays the player's)
        static const char* value;
        const auto get = [](const char*) -> const char* { return value; };
        const char* const low[] = {"low", "LOW", "medium", "high", "realtime"};
        for (const char* v : low) { value = v; CHECK(queue_priority_switch_row(get) == 1); }
        const char* const off[] = {"0", "off", "Off"};
        for (const char* v : off) { value = v; CHECK(queue_priority_switch_row(get) == 0); }
        const char* const none[] = {"", "bogus", "2", "lowest"};
        for (const char* v : none) { value = v; CHECK(queue_priority_switch_row(get) == -1); }
        value = nullptr;
        CHECK(queue_priority_switch_row(get) == -1);
    }
    std::puts("PASS: the environment's rows last for the run; the options file keeps the player's");
}
"""


def fixture(source):
    menu = (source / "gpu" / "vk" / "vk_menu.cpp").read_text(encoding="utf-8")
    header = (source / "gpu" / "vk" / "vk_menu.h").read_text(encoding="utf-8")
    options = re.search(r"struct Options \{.*?\n\};", header, re.S)
    tabs = re.search(r"enum MenuTab \{.*?\};", menu, re.S)
    row = re.search(r"struct Row \{.*?\n\};", menu, re.S)
    if not options or not tabs or not row:
        raise SystemExit("the menu's options, tabs, or row definition is missing")
    helpers_from = menu.index("struct EnvOverride {")
    save = definition(menu, "void save")
    init = definition(menu, "void menu_init")
    env_from = init.index("// (the environment over the saved rows")
    env_to = init.index("restart_init();", env_from)
    env = init[env_from:env_to]
    for name in ("RX_VK_FRAMEGEN_MULT", "RX_VK_PACE", "RX_VK_UPSCALE", "HOS_REALTIME_STEP", "HOS_DYNRES", "HOS_OUTPUT_RES",
                 "RX_VK_ASTC_RGBA8"):
        if '"%s"' % name not in env:
            raise SystemExit("menu_init no longer reads %s with the other overrides" % name)
    if "queue_priority_switch_row(" not in env or "&opts.game_queue_priority" not in env:
        raise SystemExit("menu_init does not hold the Debug tab's Game queue priority row (opts.game_queue_priority) with "
                         "RX_VK_QUEUE_PRIORITY for the run, as the device reads it")
    policy = (source / "gpu" / "vk" / "device_policy.h").read_text(encoding="utf-8")
    queue_priority = (definition(policy, "inline const char* queue_priority_name") + "\n" +
                      definition(policy, "inline bool parse_queue_priority"))
    switch_row = definition(policy, "template <class Get> int queue_priority_switch_row")
    if re.search(r"opts\.\w+\s*=", env):
        raise SystemExit("an environment override is copied into a row as if chosen: use env_override")
    replacements = {
        "/* OPTIONS */": options.group(0),
        "/* TABS */": tabs.group(0),
        "/* ROW */": row.group(0),
        "/* OUTPUTS */": output_engine(source, "dm::Size size_of(Out o)"),   # (the output module's, #1633)
        "/* INI_KEY */": definition(menu, "const char* ini_key"),
        "/* SAVE */": unbroken(menu[helpers_from:menu.index("std::string ini_path() {")]) + save,
        "/* ENV */": env,
        "/* QUEUE_PRIORITY */": queue_priority,
        "/* QUEUE_SWITCH_ROW */": switch_row,
    }
    result = FIXTURE
    for marker, value in replacements.items():
        result = result.replace(marker, value)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="menu-env-") as tmp:
        src = Path(tmp) / "menu_env.cpp"
        exe = Path(tmp) / ("menu_env.exe" if os.name == "nt" else "menu_env")
        src.write_text(menu_model_prelude(args.source) + fixture(args.source), encoding="utf-8")
        if Path(args.cxx).name.lower() in ("cl", "cl.exe", "clang-cl", "clang-cl.exe"):
            command = [args.cxx, "/nologo", "/std:c++20", "/EHsc", "/D_CRT_SECURE_NO_WARNINGS", "/I" + str(args.source / "host"), "/I" + str(args.source / "gpu" / "vk" / "compat"), "/I" + str(args.source / "gpu" / "vk"), str(src),
                       "/Fo" + str(Path(tmp) / "menu_env.obj"), "/Fe" + str(exe)]
        else:
            command = [args.cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-D_CRT_SECURE_NO_WARNINGS", "-I", str(args.source / "host"),
                       "-I", str(args.source / "gpu" / "vk" / "compat"), "-I", str(args.source / "gpu" / "vk"),
                       str(src), "-o", str(exe)]
        subprocess.run(command, cwd=tmp, check=True)
        subprocess.run([str(exe), str(Path(tmp) / "longshot_options.ini")], check=True)


if __name__ == "__main__":
    main()
