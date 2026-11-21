"""The Direct3D 12 back end reads the player's settings (gpu/d3d12/d3d_options.cpp, docs/d3d12.md section 2): longshot_options.ini
through the Insert menu's own rows (gpu/vk/menu/*.cpp and the model, built for their keys and limits alone, MENU_LAYOUT_ONLY),
and answers the host's option() from them as the Vulkan back end does (vk_replay.cpp's option, vk_menu.cpp menu_init).

Before it, the back end left option() null and the host took its own fallback for every id: the game's dynamic resolution, its
1600-pixel shadows, and every row of the file (field of view, camera speed, hold toggles, button prompts...) at its default.

Built here with the menu's modules and run, no game:
- no file: each answer the rows' defaults give, the Shadow resolution's Auto by the tier given (1 and 2 the game's 1600, 3
  2200, 4 and up 3072, unknown 2200);
- a file: its rows by their keys, each held to its row's limits (the module's own lo and hi); the Resolution row's share as
  the fixed path's scale (100 % 10000, 75 % 7500...; Auto the game's dynamic resolution); the preset's tier (memory_budget)
  for the Shadow resolution's Auto, and Auto (this PC)'s with the preset Auto and no memory_budget; toggle_<button>=1 as the
  hold-toggle bits (not the - and + buttons); Damage taken only with the debug tools on (their row, or HOS_OOT_CHEATS=1, with
  HOS_OOT_PROTECT_HEARTS's heart protection); a line longer than the buffer skipped whole, the next read;
- an older file's upgrades: Real time without options_version, Resolution from dynamic_resolution, Vibration strength on its
  steps of 25 as vk_menu.cpp's rumble_step (cut out and run beside it);
- the environment over the file: HOS_REALTIME_STEP, HOS_DYNRES, HOS_SKIP_OPENING;
- option_set: the mouse's sensitivity (the - and = keys) held to 10..500 and kept; what plays the controller;
- Intel XeSS asked for (options_xess, d3d_temporal.cpp's temporal_start at mkwvk_init): the Upscaler row's Intel XeSS or its
  Native AA, RX_VK_XESS over the row as on the Vulkan back end (0 never, 1 and 2 always); its Native AA (options_xess_native,
  the 3D at the output's size) by the row's Native AA or RX_VK_XESS=2 and up;
- the rows main added since renderer interface 36: the HUD's placement (packed as widescreen.cpp's pack_placement, each held
  to its row's limits), DualSense HD Haptics, Sprint and its Toggle (toggle_sprint=); HOS_OPT_NATIVE_ZSTD 0 until d3d_api.cpp
  tells it the GPU (options_gpu), then 2 on an Intel integrated GPU and 1 elsewhere, as the Vulkan back end's device policy.

Read from the sources: every id the host asks (rx_option( in host/) and every id the Vulkan back end answers is a case of
options_answer, so a new one is answered on purpose; the toggle_ names are vk_menu.cpp's bind_names; d3d_api.cpp loads the
file at mkwvk_init, before the host can ask, and fills option and option_set; build.py builds the modules and this file with
MENU_LAYOUT_ONLY.

    python -I -B tests/test_d3d12_options.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"
D3D12 = ROOT / "gpu" / "d3d12"
OPTIONS = D3D12 / "d3d_options.cpp"

HARNESS = r'''#include "d3d_options.h"
#include "menu_module.h"
#include "upscaler_rows.h"
#include "vk_api.h"   // (HOS_OPT_NATIVE_ZSTD)

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace vk_ref {
#include "rumble_step.inc"
#include "twelfths.inc"
/// vk_menu.cpp resolution_scale, the game's own network the upscaler
int resolution_scale(int v) {
    namespace ur = mkwvk::upscaler_rows;
    const float s = ur::percent(ur::snap_render(ur::GAME, v)) / 100.0f;
    return s > 0 ? (int)(twelfths(s) * 10000.0f / 12.0f + 0.5f) : 0;
}
}

static void answers() {
    for (int id = 0; id < 128; id++) printf("answer %d %d\n", id, d3d::options_answer(id));
}

int main(int argc, char** argv) {
    if (argc >= 4 && !strcmp(argv[1], "load")) {   // load <file|-> <tier> [set <id> <value>]...
        const d3d::OptionsRead r = d3d::options_load(strcmp(argv[2], "-") ? argv[2] : nullptr, atoi(argv[3]));
        printf("read %d %d %d %d\n", r.file ? 1 : 0, r.lines, r.rows, r.toggles);
        for (int i = 4; i + 2 < argc && !strcmp(argv[i], "set"); i += 3) d3d::options_set(atoi(argv[i + 1]), atoi(argv[i + 2]));
        printf("summary %s\n", d3d::options_summary().c_str());
        printf("xess %d\n", d3d::options_xess() ? 1 : 0);
        printf("xess_native %d\n", d3d::options_xess_native() ? 1 : 0);
        answers();
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "rumble")) {   // rumble <file>: each strength through the file, against vk_menu.cpp's
        for (int v : {-5, 0, 10, 24, 25, 36, 37, 38, 50, 60, 62, 63, 99, 100, 187, 188, 199, 200, 250}) {
            mkwvk::opts = mkwvk::Options{};
            FILE* f = fopen(argv[2], "w");
            if (!f) return 2;
            fprintf(f, "options_version=6\nvibration=0\nrumble_strength=%d\n", v);
            fclose(f);
            d3d::options_load(argv[2], 4);
            const mkwvk::menu::Setting* s = mkwvk::menu::find("rumble_strength");
            if (!s) return 3;
            printf("rumble %d %d %d\n", v, d3d::options_answer(9), vk_ref::rumble_step(std::min(std::max(v, s->lo), s->hi)));
        }
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "scales")) {   // scales <file>: each Resolution through the file, against vk_menu.cpp's
        for (int v = -1; v <= mkwvk::upscaler_rows::kValues; v++) {
            mkwvk::opts = mkwvk::Options{};
            FILE* f = fopen(argv[2], "w");
            if (!f) return 2;
            fprintf(f, "options_version=6\nresolution=%d\n", v);
            fclose(f);
            d3d::options_load(argv[2], 4);
            const mkwvk::menu::Setting* s = mkwvk::menu::find("resolution");
            if (!s) return 3;
            printf("scale %d %d %d\n", v, d3d::options_answer(3), vk_ref::resolution_scale(std::min(std::max(v, s->lo), s->hi)));
        }
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "zstd")) {   // zstd: HOS_OPT_NATIVE_ZSTD before the GPU is told, then on each kind
        d3d::options_load(nullptr, 4);
        const int before = d3d::options_answer(HOS_OPT_NATIVE_ZSTD);
        d3d::options_gpu(true);
        const int integrated = d3d::options_answer(HOS_OPT_NATIVE_ZSTD);
        d3d::options_gpu(false);
        printf("zstd %d %d %d\n", before, integrated, d3d::options_answer(HOS_OPT_NATIVE_ZSTD));
        return 0;
    }
    return 1;
}
'''


def enums(text, prefix):
    """{name: value} of the enumerators starting with prefix in text's enum { ... } blocks"""
    out = {}
    for body in re.findall(r"enum\s*\{([^}]*)\}", text):
        value = -1
        for item in re.sub(r"/\*.*?\*/|//[^\n]*", "", body, flags=re.S).split(","):
            item = item.strip()
            if not item:
                continue
            m = re.match(r"(\w+)\s*(?:=\s*(\w+))?$", item)
            if not m:
                continue
            value = (int(m.group(2)) if m.group(2).isdigit() else out.get(m.group(2), -999)) if m.group(2) else value + 1
            if m.group(1).startswith(prefix):
                out[m.group(1)] = value
    return out


def ids_of(tokens, names, where, fails):
    out = set()
    for t in tokens:
        if t.isdigit():
            out.add(int(t))
        elif t in names:
            out.add(names[t])
        else:
            fails.append("%s: an option id %s this check can't read (a number or a HOS_OPT_ name)" % (where, t))
    return out


def sources_checks(fails):
    api = (VK / "vk_api.h").read_text(encoding="utf-8")
    names = enums(api, "HOS_OPT_")
    options = OPTIONS.read_text(encoding="utf-8")
    cases = ids_of(re.findall(r"\bcase\s+(\w+)\s*:", block(options, "int options_answer(int id) {")), names,
                   "d3d_options.cpp options_answer", fails)
    host = set()
    for path in sorted((ROOT / "host").rglob("*")):
        if path.suffix not in (".c", ".h", ".cpp"):
            continue
        tokens = [t for t in re.findall(r"\brx_option\(\s*(\w+)\s*,", path.read_text(encoding="utf-8", errors="replace"))
                  if t != "int"]
        host |= ids_of(tokens, names, path.relative_to(ROOT).as_posix(), fails)
    if len(host) < 40:
        fails.append("host/: %d option ids asked; the check reads rx_option(id, otherwise) calls" % len(host))
    for i in sorted(host - cases):
        fails.append("the host asks option %d, which d3d_options.cpp options_answer has no case for: answer it on purpose" % i)
    replay = (VK / "vk_replay.cpp").read_text(encoding="utf-8")
    vk = ids_of(re.findall(r"\bid == (\w+)", block(replay, "t.option = [](int id) -> int {")), names, "vk_replay.cpp option",
                fails)
    for i in sorted(vk - cases):
        fails.append("the Vulkan back end answers option %d, which d3d_options.cpp options_answer has no case for" % i)
    # (the toggle_ lines' buttons: vk_menu.cpp's names, the Switch buttons' (HOS_SW_*) first)
    switches = enums(api, "HOS_SW_")
    menu = (VK / "vk_menu.cpp").read_text(encoding="utf-8")
    vk_names = re.findall(r'"(\w+)"', re.search(r"const char\* const bind_names\[HOS_KEY_N\] = \{(.*?)\};", menu, re.S).group(1))
    mine = re.search(r"const char\* const kButtons\[HOS_SW_N\] = \{(.*?)\};", options, re.S)
    if not mine or re.findall(r'"(\w+)"', mine.group(1)) != vk_names[:switches["HOS_SW_N"]]:
        fails.append("d3d_options.cpp kButtons are not vk_menu.cpp's bind_names for the Switch's buttons (toggle_<name>)")
    api_cpp = (D3D12 / "d3d_api.cpp").read_text(encoding="utf-8")
    init = block(api_cpp, "const MkwVkRenderer* mkwvk_init(const MkwVkHost* host) {")
    if "settings_load();" not in init or init.index("settings_load();") > init.index("return &d3d::table;") or \
            "options_load(" not in block(api_cpp, "void settings_load() {"):
        fails.append("d3d_api.cpp: mkwvk_init does not load the options (settings_load) before it gives the host the table")
    table = block(api_cpp, "const MkwVkRenderer table = {")
    for member in (".option = ", ".option_set = "):
        if member not in table:
            fails.append("d3d_api.cpp: the renderer's table has no %s" % member.strip(" ="))
    build = (D3D12 / "build.py").read_text(encoding="utf-8")
    if "-DMENU_LAYOUT_ONLY" not in build or '"d3d_options.cpp"' not in build:
        fails.append("build.py: the menu's modules and d3d_options.cpp are not built with MENU_LAYOUT_ONLY")


USER_LIKE = """quality_preset=6
resolution=1
shadow_resolution=0
field_of_view=120
camera_speed=150
text_speed=2
game_speed=1
frame_rate_cap=2
volume=80
button_prompts=2
rumble_strength=60
mouse_sensitivity=250
damage_taken=2
debug_tools=0
walk_speed=60
autosave:=0
pad_a=0
toggle_a=1
toggle_zl=1
toggle_plus=1
toggle_b=0
key_a=65,0
memory_budget=4
options_version=6
"""


class Runner:
    def __init__(self, exe, folder, fails):
        self.exe, self.folder, self.fails, self.n = exe, folder, fails, 0

    def run(self, text, tier=4, env=None, sets=()):
        """The harness on a file of text (None: no file): (read, summary, {id: answer})"""
        self.n += 1
        path = "-"
        if text is not None:
            path = str(self.folder / ("options%d.ini" % self.n))
            Path(path).write_text(text, encoding="utf-8")
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("HOS_", "RX_"))}
        environment.update(env or {})
        command = [str(self.exe), "load", path, str(tier)]
        for i, v in sets:
            command += ["set", str(i), str(v)]
        r = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=environment, timeout=60)
        if r.returncode:
            self.fails.append("the harness exits %d: %s" % (r.returncode, r.stderr.strip()[-400:]))
            return (0, 0, 0, 0), "", {}
        read, summary, answers = None, "", {}
        for line in r.stdout.splitlines():
            cells = line.split(" ", 1)
            if cells[0] == "read":
                read = tuple(int(x) for x in cells[1].split())
            elif cells[0] == "summary":
                summary = cells[1]
            elif cells[0] == "xess":
                answers["xess"] = int(cells[1])
            elif cells[0] == "xess_native":
                answers["xess_native"] = int(cells[1])
            elif cells[0] == "answer":
                i, v = cells[1].split()
                answers[int(i)] = int(v)
        return read, summary, answers

    def expect(self, what, answers, want):
        for i, v in want.items():
            if answers.get(i) != v:
                self.fails.append("%s: option %d answers %s, not %d" % (what, i, answers.get(i), v))


def place(x, y, scale):
    """A HUD group's placement as the host asks it (widescreen.cpp pack_placement; HOS_HUD_DEFAULT_PLACEMENT is 0, 0, 100)"""
    return (x + 16) | ((y + 16) << 6) | (scale << 12)


def behaviour(exe, folder, fails):
    api = (VK / "vk_api.h").read_text(encoding="utf-8")
    o = enums(api, "HOS_OPT_")
    r = Runner(exe, folder, fails)
    # (no file: the rows' defaults; the renderer's own answers)
    read, _, a = r.run(None)
    if read != (0, 0, 0, 0):
        fails.append("no file: read %s, not nothing" % (read,))
    r.expect("no file", a, {0: 1, 1: 0, 2: 1, 3: 0, 5: 0, 7: 100, 9: 100, o["HOS_OPT_FOV"]: 100, o["HOS_OPT_CAMERA_SPEED"]: 100,
                            o["HOS_OPT_SHADOW_RES"]: 2, o["HOS_OPT_PROMPTS"]: 0, o["HOS_OPT_RENDER_THREAD"]: 0,
                            o["HOS_OPT_HDR_NATIVE"]: 0, o["HOS_OPT_HDR_TONEMAP"]: 0, o["HOS_OPT_HDR_PEAK"]: 1000,
                            o["HOS_OPT_HDR_WHITE"]: 200, o["HOS_OPT_DISCORD"]: 1, o["HOS_OPT_DAMAGE_TAKEN"]: 1,
                            o["HOS_OPT_CHEAT_HEARTS"]: -1, o["HOS_OPT_CHEAT_FLIGHT"]: -1, o["HOS_OPT_CHEAT_SPEED"]: 100,
                            o["HOS_OPT_TRANSITION_AUTOSAVE"]: 1, o["HOS_OPT_GYRO"]: 1, o["HOS_OPT_WALK_SPEED"]: 45,
                            o["HOS_OPT_VIBRATION"]: 0, o["HOS_OPT_HOLD_TOGGLE"]: 0, o["HOS_OPT_VOLUME"]: 100,
                            o["HOS_OPT_DLSS_JITTER_W"]: 0, o["HOS_OPT_VIBRATION_STATUS"]: 0,
                            o["HOS_OPT_HUD_LAYOUT"]: 0, o["HOS_OPT_HUD_HEALTH"]: place(0, 0, 100),
                            o["HOS_OPT_HUD_BUTTONS"]: place(0, 0, 100), o["HOS_OPT_HUD_MINIMAP"]: place(0, 0, 100),
                            o["HOS_OPT_DS_HD_HAPTICS"]: 1, o["HOS_OPT_SPRINT"]: 0, o["HOS_OPT_SPRINT_TOGGLE"]: 0,
                            o["HOS_OPT_NATIVE_ZSTD"]: 0})
    for tier, shadow in ((0, 1), (1, 0), (2, 0), (3, 1), (4, 2), (5, 2)):
        _, _, a = r.run(None, tier=tier)
        r.expect("no file, tier %d" % tier, a, {o["HOS_OPT_SHADOW_RES"]: shadow})
    # (a player's file)
    read, summary, a = r.run(USER_LIKE)
    lines = sum(1 for line in USER_LIKE.splitlines() if "=" in line)
    if not read or read[0] != 1 or read[1] != lines or read[3] != 2:
        fails.append("the player's file: read %s, not (1, %d, rows, 2 toggles)" % (read, lines))
    elif read[2] != 16:
        fails.append("the player's file: %d of its lines read as the menu's rows, not 16 (pad_, key_, toggle_, memory_budget and "
                     "options_version are not rows)" % read[2])
    r.expect("the player's file", a, {2: 0, 3: 10000, o["HOS_OPT_SHADOW_RES"]: 2, o["HOS_OPT_FOV"]: 120,
                                      o["HOS_OPT_CAMERA_SPEED"]: 150, 5: 2, 0: 1, o["HOS_OPT_FPS_CAP"]: 2,
                                      o["HOS_OPT_VOLUME"]: 80, o["HOS_OPT_PROMPTS"]: 2, 9: 50, 7: 250,
                                      o["HOS_OPT_DAMAGE_TAKEN"]: 1, o["HOS_OPT_WALK_SPEED"]: 60,
                                      o["HOS_OPT_TRANSITION_AUTOSAVE"]: 0,
                                      o["HOS_OPT_HOLD_TOGGLE"]: (1 << 0) | (1 << 8)})
    for text in ("Resolution 100%", "Shadow resolution 3072 (Auto: tier 4)", "Field of view 120%"):
        if text not in summary:
            fails.append("the player's file: the summary %r has no %r" % (summary, text))
    for res, scale in (("2", 7500), ("3", 6667), ("4", 5000)):
        _, _, a = r.run(USER_LIKE.replace("resolution=1\n", "resolution=%s\n" % res))
        r.expect("resolution=%s" % res, a, {2: 0, 3: scale})
    _, summary, a = r.run(USER_LIKE.replace("resolution=1\n", "resolution=0\n"))
    r.expect("resolution=0", a, {2: 1, 3: 0})
    if "Resolution Auto" not in summary:
        fails.append("resolution=0: the summary %r has no Resolution Auto" % summary)
    _, _, a = r.run(USER_LIKE.replace("shadow_resolution=0", "shadow_resolution=1"))
    r.expect("shadow_resolution=1", a, {o["HOS_OPT_SHADOW_RES"]: 0})
    _, _, a = r.run(USER_LIKE.replace("shadow_resolution=0", "shadow_resolution=2"), tier=1)
    r.expect("shadow_resolution=2", a, {o["HOS_OPT_SHADOW_RES"]: 1})
    # (the rows' limits, from the modules)
    _, _, a = r.run("options_version=6\nfield_of_view=999\ncamera_speed=1\nvolume=-20\nmouse_sensitivity=9000\nwalk_speed=5\n")
    r.expect("past the limits", a, {o["HOS_OPT_FOV"]: 150, o["HOS_OPT_CAMERA_SPEED"]: 50, o["HOS_OPT_VOLUME"]: 0, 7: 500,
                                    o["HOS_OPT_WALK_SPEED"]: 15})
    # (the preset's tier for Auto shadows; Auto (this PC)'s with the preset Auto and no memory_budget)
    _, _, a = r.run("options_version=6\nquality_preset=2\n", tier=5)
    r.expect("quality_preset=2, no memory_budget", a, {o["HOS_OPT_SHADOW_RES"]: 0})
    _, _, a = r.run("options_version=6\nquality_preset=6\n", tier=3)
    r.expect("quality_preset=6, no memory_budget", a, {o["HOS_OPT_SHADOW_RES"]: 1})
    _, _, a = r.run("options_version=6\nquality_preset=0\nmemory_budget=0\n", tier=1)
    r.expect("quality_preset=0, memory_budget=0", a, {o["HOS_OPT_SHADOW_RES"]: 0})
    # (the debug tools)
    _, _, a = r.run(USER_LIKE.replace("debug_tools=0", "debug_tools=1"))
    r.expect("debug_tools=1", a, {o["HOS_OPT_DAMAGE_TAKEN"]: 2, o["HOS_OPT_CHEAT_HEARTS"]: -1, o["HOS_OPT_CHEAT_FLIGHT"]: -1})
    _, _, a = r.run(USER_LIKE, env={"HOS_OOT_CHEATS": "1", "HOS_OOT_PROTECT_HEARTS": "1"})
    r.expect("HOS_OOT_CHEATS=1, HOS_OOT_PROTECT_HEARTS=1", a, {o["HOS_OPT_DAMAGE_TAKEN"]: 2, o["HOS_OPT_CHEAT_HEARTS"]: 1})
    _, _, a = r.run(USER_LIKE, env={"HOS_OOT_CHEATS": "1"})
    r.expect("HOS_OOT_CHEATS=1", a, {o["HOS_OPT_CHEAT_HEARTS"]: 0})
    # (an older file's upgrades)
    _, _, a = r.run("game_speed=0\n")
    r.expect("no options_version", a, {0: 1})
    _, _, a = r.run("options_version=6\ngame_speed=0\n")
    r.expect("options_version=6, game_speed=0", a, {0: 0})
    _, _, a = r.run("options_version=6\ndynamic_resolution=1\n")
    r.expect("dynamic_resolution=1", a, {2: 1, 3: 0})
    _, _, a = r.run("options_version=6\ndynamic_resolution=0\n")
    r.expect("dynamic_resolution=0", a, {2: 0, 3: 10000})
    _, _, a = r.run("options_version=6\ndynamic_resolution=0\nresolution=0\n")
    r.expect("dynamic_resolution=0 and resolution=0", a, {2: 1})
    # (a line past the buffer, skipped whole: the next line read)
    _, _, a = r.run("options_version=6\naudio_output_device_id=" + "x" * 5000 + "\nfield_of_view=90\n")
    r.expect("a long line", a, {o["HOS_OPT_FOV"]: 90})
    # (the environment over the file)
    _, _, a = r.run(USER_LIKE, env={"HOS_REALTIME_STEP": "0", "HOS_DYNRES": "1", "HOS_SKIP_OPENING": "1"})
    r.expect("HOS_REALTIME_STEP=0, HOS_DYNRES=1, HOS_SKIP_OPENING=1", a, {0: 0, 2: 1, 3: 0, o["HOS_OPT_SKIP_OPENING"]: 1})
    _, _, a = r.run(USER_LIKE.replace("resolution=1\n", "resolution=0\n"), env={"HOS_DYNRES": "0"})
    r.expect("HOS_DYNRES=0", a, {2: 0, 3: 10000})
    # (Intel XeSS asked for: the Upscaler row's Intel XeSS (7) or its Native AA (8), RX_VK_XESS over the row: 0 never, 1 and 2
    # always, empty the row's); and its Native AA, the 3D at the output's size (options_xess_native: the row's Native AA, or
    # RX_VK_XESS=2 and up over the row)
    for dlss, env, want, native in (("0", None, 0, 0), ("7", None, 1, 0), ("8", None, 1, 1), ("1", None, 0, 0),
                                    ("6", None, 0, 0), ("7", "0", 0, 0), ("8", "0", 0, 0), ("0", "1", 1, 0), ("8", "1", 1, 0),
                                    ("0", "2", 1, 1), ("7", "3", 1, 1), ("7", "", 1, 0), ("8", "", 1, 1), ("0", "", 0, 0)):
        _, _, a = r.run("options_version=6\ndlss=%s\n" % dlss, env=None if env is None else {"RX_VK_XESS": env})
        if a.get("xess") != want or a.get("xess_native") != native:
            fails.append("dlss=%s%s: XeSS asked for: %s, not %d; its Native AA: %s, not %d" % (
                dlss, "" if env is None else ", RX_VK_XESS=" + env, a.get("xess"), want, a.get("xess_native"), native))
    # (option_set)
    status = o["HOS_OPT_VIBRATION_STATUS"]
    for value, kept in ((600, 500), (5, 10), (150, 150)):
        _, _, a = r.run(USER_LIKE, sets=((7, value), (status, 33)))
        r.expect("option_set(7, %d)" % value, a, {7: kept, status: 33})
    # (the rows main added since renderer interface 36, from a file: the HUD's placement held to its rows' limits)
    _, _, a = r.run("options_version=6\nhud_layout=2\nhud_health_x=5\nhud_health_y=-3\nhud_health_scale=120\n"
                    "hud_minimap_x=40\nhud_minimap_scale=200\ndualsense_hd_haptics=0\nsprint=1\ntoggle_sprint=1\n")
    r.expect("the HUD, DualSense and Sprint rows", a, {
        o["HOS_OPT_HUD_LAYOUT"]: 2, o["HOS_OPT_HUD_HEALTH"]: place(5, -3, 120), o["HOS_OPT_HUD_BUTTONS"]: place(0, 0, 100),
        o["HOS_OPT_HUD_MINIMAP"]: place(15, 0, 125), o["HOS_OPT_DS_HD_HAPTICS"]: 0, o["HOS_OPT_SPRINT"]: 1,
        o["HOS_OPT_SPRINT_TOGGLE"]: 1})
    _, _, a = r.run("options_version=6\ntoggle_sprint=0\n")
    r.expect("toggle_sprint=0", a, {o["HOS_OPT_SPRINT_TOGGLE"]: 0, o["HOS_OPT_HOLD_TOGGLE"]: 0})
    z = subprocess.run([str(exe), "zstd"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if z.returncode or z.stdout.split() != ["zstd", "0", "2", "1"]:
        fails.append("HOS_OPT_NATIVE_ZSTD before the GPU is told, on an Intel integrated GPU, on another: %r (exit %d), not "
                     "zstd 0 2 1" % (z.stdout.strip(), z.returncode))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    sources_checks(fails)
    menu = (VK / "vk_menu.cpp").read_text(encoding="utf-8")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-options-") as temporary:
        folder = Path(temporary)
        (folder / "rumble_step.inc").write_text(block(menu, "int rumble_step(int v) {") + "\n", encoding="utf-8")
        output = (VK / "menu" / "output.cpp").read_text(encoding="utf-8")
        (folder / "twelfths.inc").write_text(block(output, "int twelfths(float scale) {") + "\n", encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_options_test.exe"
        compile_ = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                    "-DMENU_LAYOUT_ONLY", "-I" + str(folder), "-I" + str(D3D12), "-I" + str(VK), str(folder / "test.cpp"),
                    str(OPTIONS), str(VK / "menu_model.cpp")] + [str(m) for m in sorted((VK / "menu").glob("*.cpp"))] + \
            ["-o", str(exe)] + (["-static"] if os.name == "nt" else [])   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
        result = subprocess.run(compile_, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=900)
        if result.returncode:
            print(result.stdout + result.stderr)
            raise SystemExit("FAIL: the options and the menu's modules did not compile")
        behaviour(exe, folder, fails)
        rumble = subprocess.run([str(exe), "rumble", str(folder / "rumble.ini")], capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        seen = 0
        for line in rumble.stdout.splitlines():
            _, v, got, want = line.split()
            seen += 1
            if got != want:
                fails.append("rumble_strength=%s: Vibration strength %s, not %s as vk_menu.cpp's rumble_step" % (v, got, want))
        if rumble.returncode or seen < 19:
            fails.append("the rumble steps: exit %d, %d values" % (rumble.returncode, seen))
        scales = subprocess.run([str(exe), "scales", str(folder / "scales.ini")], capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        seen = 0
        for line in scales.stdout.splitlines():
            _, v, got, want = line.split()
            seen += 1
            if got != want:
                fails.append("resolution=%s: the fixed path's scale %s, not %s as vk_menu.cpp's resolution_scale" % (v, got, want))
        if scales.returncode or seen < 10:
            fails.append("the Resolution scales: exit %d, %d values" % (scales.returncode, seen))
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the Direct3D 12 back end answers the host's options from the player's file through the menu's own rows")


if __name__ == "__main__":
    main()
