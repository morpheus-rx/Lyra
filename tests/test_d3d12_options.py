"""The Direct3D 12 back end answers the host's options as the Vulkan back end does (gpu/d3d12/d3d_options.cpp, docs/d3d12.md
section 2). The Insert menu (gpu/vk/vk_menu.cpp, its model and modules, built into longshot_d3d12.dll whole: d3d_menu.cpp) reads
and saves longshot_options.ini; options_answer gives each id the Vulkan back end's answer (vk_replay.cpp's option): the rows'
values and the menu's own answers. This back end differs on purpose where DIFFERENT says: no HDR (the picture is SDR), no
render thread, the zstd decode's core by its own GPU, and the upscaler's full scale and jitter, which d3d_api.cpp's api_option
answers before options_answer.

Read from the sources:
- every id the host asks (rx_option( in host/) and every id the Vulkan back end answers is a case of options_answer, so a new
  one is answered on purpose;
- each case returns the Vulkan back end's expression for its id (mkwvk:: and spacing aside), or DIFFERENT's for it; for the ids
  d3d_api.cpp answers first, the Vulkan back end's expression is pinned too, so that a change there is mirrored here;
- d3d_api.cpp starts the menu (settings_load's menu_start) before it gives the host the table, the table has option,
  option_set, setting and setting_set, and api_option answers the jitter ids and ids 2 and 3 (temporal_full_scale) before
  options_answer;
- build.py builds the menu whole: vk_menu.cpp, the model, the modules and this back end's own menu files, none with
  MENU_LAYOUT_ONLY.

Built here with stand-ins for the menu's answers (MENU_LAYOUT_ONLY: vk_menu.h's options alone; the stand-ins' declarations
are vk_menu.h's own) and run, no game and no Vulkan:
- DIFFERENT's answers whatever the rows say (HDR on and its native output chosen, Upscaler DLAA);
- answers through the menu: the debug tools' action, the HUD's placement by its id, Sprint's Toggle by the host's binding
  (none without a host);
- HOS_OPT_NATIVE_ZSTD 0 until d3d_api.cpp tells it the GPU (options_gpu), then 2 on an Intel integrated GPU, 1 elsewhere;
- option_set, setting and setting_set reach the menu's own (menu_option_set, menu_setting, menu_setting_set);
- the log's summary: the Resolution row's share or Auto, the Shadow resolution;
- Intel XeSS asked for (options_xess, d3d_temporal.cpp's temporal_start at mkwvk_init): the Upscaler row's Intel XeSS or its
  Native AA, RX_VK_XESS over the row as on the Vulkan back end (0 never, 1 and 2 always); its Native AA (options_xess_native,
  the 3D at the output's size) by the row's Native AA or RX_VK_XESS=2 and up.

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

# The ids this back end answers otherwise than the Vulkan back end, on purpose: {id: (this back end's expression, the Vulkan
# back end's pinned or None, why)}. Pinned: the Vulkan back end's answer is mirrored in d3d_api.cpp's api_option, so a change
# to it fails here until the mirror follows
DIFFERENT = {
    "HOS_OPT_HDR_NATIVE": ("0", None, "no HDR: the picture is SDR"),
    "HOS_OPT_HDR_TONEMAP": ("0", None, "no HDR: the picture is SDR"),
    "HOS_OPT_RENDER_THREAD": ("0", None, "no render thread: host/nvn_native.c's present poll"),
    "HOS_OPT_NATIVE_ZSTD": ("native_zstd.load(std::memory_order_acquire)", None, "this back end's GPU (options_gpu)"),
    "2": ("resolution_auto()", "resolution_auto() && !temporal_full_scale()",
          "XeSS's Native AA: d3d_api.cpp's api_option answers 0 first (temporal_full_scale)"),
    "3": ("resolution_scale()", "(temporal_full_scale() ? 10000 : resolution_scale())",
          "XeSS's Native AA: d3d_api.cpp's api_option answers 10000 first (temporal_full_scale)"),
    "HOS_OPT_DLSS_JITTER_W": ("0", "jitter_option(id)", "XeSS's jitter: d3d_api.cpp's api_option answers it first"),
    "HOS_OPT_DLSS_JITTER_H": ("0", "jitter_option(id)", "XeSS's jitter: d3d_api.cpp's api_option answers it first"),
    "HOS_OPT_DLSS_JITTER_PHASES": ("0", "jitter_option(id)", "XeSS's jitter: d3d_api.cpp's api_option answers it first"),
}

HARNESS = r'''#include "d3d_options.h"
#include "upscaler_rows.h"
#include "vk_api.h"
#include "vk_menu.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

// (the menu's answers: stand-ins, each its own number; vk_menu.cpp defines them in the DLL)
namespace mkwvk {
Options opts;
const MkwVkHost* host;
int set_id = -1, set_value = -1, setting_index = -1, setting_value = -1, scale = 7500;
bool scale_auto = false;
std::string setting_key;
bool menu_is_open() { return true; }
void menu_note_frame(bool, int) {}   // (the FPS counter's: XeSS-FG's made frames, d3d_options.cpp options_note_made_frames)
bool resolution_auto() { return scale_auto; }
int resolution_scale() { return scale; }
void menu_option_set(int id, int value) { set_id = id, set_value = value; }
int menu_setting(int index, MkwVkSetting*) { return setting_index = index, 41; }
int menu_setting_set(const char* key, int value, MkwVkSetting*) { return setting_key = key, setting_value = value, 42; }
int menu_heart_protection() { return 501; }
int menu_player_flight() { return 502; }
int menu_free_camera() { return 503; }
int menu_link_speed() { return 504; }
int menu_transition_autosave() { return 505; }
int menu_hud_option(int id) { return 600 + id; }
int menu_shadow_res() { return 2; }
int menu_damage_taken() { return 507; }
int menu_take_cheat_action() { return 999; }
int menu_vibration_status_option() { return 509; }
const char* display_vsync_env() { return nullptr; }   // (menu_module.h: no V-Sync switch set)
// (the game's rows, gpu/vk/menu/game_rows.cpp: Field of view at 90, a Slider; Discord status at 5, a Toggle's 1)
int game_fov = 90, game_discord = 5;
int* menu_game_value(int id) { return id == HOS_OPT_FOV ? &game_fov : id == HOS_OPT_DISCORD ? &game_discord : nullptr; }
bool menu_game_option(int id, int* out) {
    const int* v = menu_game_value(id);
    if (!v) return false;
    *out = id == HOS_OPT_DISCORD ? *v != 0 : *v;
    return true;
}
}  // namespace mkwvk

namespace {
int bound = -1;
int binding(int what, int, int) { return what == HOS_BIND_SPRINT_TOGGLE ? bound : -2; }
}

int main(int argc, char** argv) {
    using mkwvk::opts;
    if (argc == 3 && !strcmp(argv[1], "xess")) {   // xess <dlss>: XeSS asked for and its Native AA (RX_VK_XESS from the run)
        opts.dlss = atoi(argv[2]);
        printf("xess %d %d\n", d3d::options_xess() ? 1 : 0, d3d::options_xess_native() ? 1 : 0);
        return 0;
    }
    if (argc != 2 || strcmp(argv[1], "answers")) return 1;
    // (the rows' values as far from DIFFERENT's answers as they go: HDR on with its native output, its peak and white)
    opts.hdr = 2, opts.hdr_peak = 1000, opts.hdr_white = 200, opts.dlss = mkwvk::upscaler_rows::DLAA;
    const int ids[] = {HOS_OPT_HDR_NATIVE, HOS_OPT_HDR_TONEMAP, HOS_OPT_RENDER_THREAD, HOS_OPT_DLSS_JITTER_W, HOS_OPT_DLSS_JITTER_H,
                       HOS_OPT_DLSS_JITTER_PHASES, 2, 3, HOS_OPT_CHEAT_ACTION, HOS_OPT_HUD_LAYOUT, HOS_OPT_HUD_MINIMAP,
                       HOS_OPT_HDR_PEAK};   // (the ids' enums are several: no initializer list of one type)
    for (int id : ids)
        printf("answer %d %d\n", id, d3d::options_answer(id));
    mkwvk::scale_auto = true;
    printf("answer auto2 %d\n", d3d::options_answer(2));
    printf("game %d %d %d\n", d3d::options_answer(HOS_OPT_FOV), d3d::options_answer(HOS_OPT_DISCORD),
           d3d::options_answer(HOS_OPT_TEXT_SIZE));
    MkwVkHost h{};
    h.binding = binding;
    mkwvk::host = &h;
    h.version = MKWVK_API_VERSION;   // (d3d_api.cpp takes a host of its own version only)
    for (int b : {0, 1}) {
        bound = b;
        printf("sprint %d %d\n", b, d3d::options_answer(HOS_OPT_SPRINT_TOGGLE));
    }
    mkwvk::host = nullptr;
    printf("sprint none %d\n", d3d::options_answer(HOS_OPT_SPRINT_TOGGLE));
    const int before = d3d::options_answer(HOS_OPT_NATIVE_ZSTD);
    d3d::options_gpu(true);
    const int integrated = d3d::options_answer(HOS_OPT_NATIVE_ZSTD);
    d3d::options_gpu(false);
    printf("zstd %d %d %d\n", before, integrated, d3d::options_answer(HOS_OPT_NATIVE_ZSTD));
    d3d::options_set(7, 250);
    MkwVkSetting s{};
    const int got = d3d::options_setting(3, &s), put = d3d::options_setting_set("field_of_view", 120, &s);
    printf("set %d %d setting %d %d set %s %d %d\n", mkwvk::set_id, mkwvk::set_value, mkwvk::setting_index, got,
           mkwvk::setting_key.c_str(), mkwvk::setting_value, put);
    mkwvk::scale_auto = false;
    printf("summary %s\n", d3d::options_summary().c_str());
    mkwvk::scale_auto = true;
    printf("summary %s\n", d3d::options_summary().c_str());
    return 0;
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


def option_names():
    """{HOS_OPT_ name: id}: the renderer's and the host's (vk_api.h) and the game's (game/options.h, which vk_api.h includes)"""
    return {**enums((VK / "vk_api.h").read_text(encoding="utf-8"), "HOS_OPT_"),
            **enums((ROOT / "game" / "options.h").read_text(encoding="utf-8"), "HOS_OPT_")}


def game_row_ids(names, fails):
    """The option ids of the game's Insert menu rows (game/menu/rows.c .option = X): menu_game_option answers them"""
    rows = (ROOT / "game" / "menu" / "rows.c").read_text(encoding="utf-8")
    out = set()
    for token in re.findall(r"\.option\s*=\s*(\w+)", rows):
        i = id_of(token, names, "game/menu/rows.c", fails)
        if i is not None:
            out.add(i)
    if len(out) < 5:
        fails.append("game/menu/rows.c: %d rows' option ids read; the check reads .option = X" % len(out))
    return out


def id_of(token, names, where, fails):
    if token.isdigit():
        return int(token)
    if token in names:
        return names[token]
    fails.append("%s: an option id %s this check can't read (a number or a HOS_OPT_ name)" % (where, token))
    return None


def norm(expression):
    """An answer's expression as compared: mkwvk:: and the spacing aside"""
    return re.sub(r"\s+", "", re.sub(r"\bmkwvk::", "", expression))


def vulkan_answers(replay, names, fails):
    """{id: expression} of vk_replay.cpp's option lambda: its if (id == X) return ...; lines, its HUD range, and the ternary
    chain of its last return"""
    body = block(replay, "t.option = [](int id) -> int {")
    out = {}
    for m in re.finditer(r"if \(id == (\w+)\)\s*return\s+(.*?);", body, re.S):
        i = id_of(m.group(1), names, "vk_replay.cpp option", fails)
        if i is not None:
            out[i] = m.group(2)
    for m in re.finditer(r"if \(id >= (\w+) && id <= (\w+)\)\s*return\s+(.*?);", body, re.S):
        lo, hi = (id_of(t, names, "vk_replay.cpp option", fails) for t in m.groups()[:2])
        if lo is not None and hi is not None:
            for i in range(lo, hi + 1):
                out[i] = m.group(3)
    chain = re.search(r"return (id == 0 \?.*?);\s*\n", body, re.S)
    if not chain:
        fails.append("vk_replay.cpp option: no last return id == 0 ? ... : 0; this check reads")
        return out
    parts = re.split(r"\s+:\s+(?=id\s*==)", chain.group(1).strip())
    for n, part in enumerate(parts):
        m = re.match(r"((?:id == \w+\s*(?:\|\|\s*)?)+)\?\s*(.*)$", part, re.S)
        if not m:
            fails.append("vk_replay.cpp option's last return: %r is not id == X ? answer" % part[:80])
            continue
        expression = m.group(2).strip()
        if n == len(parts) - 1:
            tail = re.match(r"(.*?)\s*:\s*0$", expression, re.S)
            if not tail:
                fails.append("vk_replay.cpp option's last return does not end in : 0")
                continue
            expression = tail.group(1)
        for token in re.findall(r"id == (\w+)", m.group(1)):
            i = id_of(token, names, "vk_replay.cpp option", fails)
            if i is not None:
                out[i] = expression
    return out


def d3d12_answers(options, names, fails):
    """{id: expression} of d3d_options.cpp options_answer's cases"""
    body = block(options, "int options_answer(int id) {")
    out = {}
    for m in re.finditer(r"((?:\bcase\s+\w+\s*:\s*(?://[^\n]*\n\s*)?)+)return\s+(.*?);", body, re.S):
        for token in re.findall(r"case\s+(\w+)\s*:", m.group(1)):
            i = id_of(token, names, "d3d_options.cpp options_answer", fails)
            if i is not None:
                out[i] = m.group(2)
    if len(re.findall(r"\bcase\s+\w+\s*:", body)) != len(out):
        fails.append("d3d_options.cpp options_answer: %d cases, %d read as case X: return ...;" % (
            len(re.findall(r"\bcase\s+\w+\s*:", body)), len(out)))
    return out


def sources_checks(fails):
    names = option_names()
    options = OPTIONS.read_text(encoding="utf-8")
    mine = d3d12_answers(options, names, fails)
    host = set()
    for path in sorted([*(ROOT / "host").rglob("*"), *(ROOT / "game").rglob("*")]):
        if path.suffix not in (".c", ".h", ".cpp"):
            continue
        for token in re.findall(r"\brx_option\(\s*(\w+)\s*,", path.read_text(encoding="utf-8", errors="replace")):
            if token != "int":
                i = id_of(token, names, path.relative_to(ROOT).as_posix(), fails)
                if i is not None:
                    host.add(i)
    if len(host) < 40:
        fails.append("host/: %d option ids asked; the check reads rx_option(id, otherwise) calls" % len(host))
    games = game_row_ids(names, fails)
    first = "if (int v; mkwvk::menu_game_option(id, &v)) return v;"
    answer = block(options, "int options_answer(int id) {")
    if first not in answer or answer.index(first) > answer.find("switch (id)"):
        fails.append("d3d_options.cpp options_answer does not answer the game's rows (menu_game_option) before its cases")
    for i in sorted(games & set(mine)):
        fails.append("d3d_options.cpp options_answer has a case for option %d, a game row's (game/menu/rows.c): "
                     "menu_game_option answers it" % i)
    if "if (int v; menu_game_option(id, &v)) return v;" not in block((VK / "vk_replay.cpp").read_text(encoding="utf-8"),
                                                                     "t.option = [](int id) -> int {"):
        fails.append("vk_replay.cpp option no longer answers the game's rows through menu_game_option: follow it here")
    mine = {**mine, **{i: "<game row>" for i in games}}
    for i in sorted(host - set(mine)):
        fails.append("the host asks option %d, which d3d_options.cpp options_answer has no case for: answer it on purpose" % i)
    vulkan = vulkan_answers((VK / "vk_replay.cpp").read_text(encoding="utf-8"), names, fails)
    if len(vulkan) < 40:
        fails.append("vk_replay.cpp option: %d ids read; the check reads its if (id == X) return lines and last return" %
                     len(vulkan))
    different = {}
    for key, value in DIFFERENT.items():
        i = id_of(key, names, "DIFFERENT", fails)
        if i is not None:
            different[i] = (key, value)
    for i in sorted(vulkan):
        if i not in mine:
            fails.append("the Vulkan back end answers option %d (%s), which d3d_options.cpp options_answer has no case for" % (
                i, norm(vulkan[i])))
        elif i in different:
            key, (ours, theirs, why) = different[i]
            if norm(mine[i]) != norm(ours):
                fails.append("option %s: d3d_options.cpp answers %s, not %s (%s)" % (key, norm(mine[i]), ours, why))
            if theirs is not None and norm(vulkan[i]) != norm(theirs):
                fails.append("option %s: the Vulkan back end answers %s now, not %s: mirror it in d3d_api.cpp's api_option "
                             "(%s), then here" % (key, norm(vulkan[i]), theirs, why))
        elif norm(mine[i]) != norm(vulkan[i]):
            fails.append("option %d: d3d_options.cpp answers %s, the Vulkan back end %s: the same, or a DIFFERENT entry "
                         "that says why" % (i, norm(mine[i]), norm(vulkan[i])))
    for i in sorted(set(different) - set(vulkan)):
        fails.append("DIFFERENT names %s, which the Vulkan back end no longer answers" % different[i][0])
    api_cpp = (D3D12 / "d3d_api.cpp").read_text(encoding="utf-8")
    init = block(api_cpp, "const MkwVkRenderer* mkwvk_init(const MkwVkHost* host) {")
    if "settings_load();" not in init or init.index("settings_load();") > init.index("return &d3d::table;") or \
            "menu_start();" not in block(api_cpp, "void settings_load() {"):
        fails.append("d3d_api.cpp: mkwvk_init does not start the menu (settings_load's menu_start) before it gives the host "
                     "the table")
    table = block(api_cpp, "const MkwVkRenderer table = {")
    for member in (".option = ", ".option_set = ", ".setting = ", ".setting_set = "):
        if member not in table:
            fails.append("d3d_api.cpp: the renderer's table has no %s" % member.strip(" ="))
    answer = block(api_cpp, "int api_option(int id) {")
    first = answer.find("options_answer(id)")
    for need in ("HOS_OPT_DLSS_JITTER_W", "HOS_OPT_DLSS_JITTER_H", "HOS_OPT_DLSS_JITTER_PHASES", "temporal_full_scale()"):
        at = answer.find(need)
        if at < 0 or first < 0 or at > first:
            fails.append("d3d_api.cpp api_option: %s is not answered before options_answer" % need)
    build = (D3D12 / "build.py").read_text(encoding="utf-8")
    own = re.search(r"MENU_OWN = \(([^)]*)\)", build)
    shared = re.search(r"MENU_VK = \(([^)]*)\)", build)
    if not own or set(re.findall(r'"([\w.]+)"', own.group(1))) != {"d3d_menu.cpp", "d3d_options.cpp", "d3d_ui.cpp"}:
        fails.append("build.py: MENU_OWN is not d3d_menu.cpp, d3d_options.cpp and d3d_ui.cpp")
    if not shared or not {"vk_menu.cpp", "menu_model.cpp"} <= set(re.findall(r'"([\w.]+)"', shared.group(1))):
        fails.append("build.py: MENU_VK lacks vk_menu.cpp or menu_model.cpp: the menu is not built whole")
    if 'os.path.join(VK, "menu")' not in build:
        fails.append("build.py: the menu's modules (gpu/vk/menu) are not built")
    if "MENU_LAYOUT_ONLY" in build:
        fails.append("build.py: MENU_LAYOUT_ONLY: the menu is built for its options alone, not whole")


def stand_in_header(fails):
    """The menu's answers d3d_options.cpp asks for, declared as vk_menu.h declares them (behind MENU_LAYOUT_ONLY there) or
    menu_module.h (the modules' answers, as display_vsync_env), and the host: forced in before d3d_options.cpp, built here with
    MENU_LAYOUT_ONLY"""
    header = (VK / "vk_menu.h").read_text(encoding="utf-8") + (VK / "menu_module.h").read_text(encoding="utf-8")
    used = sorted(set(re.findall(r"\bmkwvk::(\w+)\(", OPTIONS.read_text(encoding="utf-8"))))
    lines = ['#include "vk_api.h"', "namespace mkwvk {", "extern const MkwVkHost* host;"]
    for name in used:
        m = re.search(r"^\s*((?:bool|int\*|int|void|const char\*)\s+%s\([^;]*\);)" % name, header, re.M)
        if not m:
            fails.append("d3d_options.cpp asks mkwvk::%s, which neither vk_menu.h nor menu_module.h declares" % name)
            continue
        lines.append(m.group(1))
    return "\n".join(lines + ["}  // namespace mkwvk", ""])


def behaviour(exe, fails):
    def run(*argv, env=None):
        e = dict(os.environ)
        e.pop("RX_VK_XESS", None)
        if env:
            e.update(env)
        r = subprocess.run([str(exe)] + list(argv), capture_output=True, text=True, encoding="utf-8", env=e, timeout=60)
        if r.returncode:
            fails.append("%s: exit %d %s" % (" ".join(argv), r.returncode, r.stderr.strip()[-300:]))
        return r.stdout.splitlines()

    api = option_names()
    out = run("answers")
    got = {}
    for line in out:
        w = line.split()
        if w[0] == "answer":
            got[w[1]] = int(w[2])
    want = {"HOS_OPT_HDR_NATIVE": 0, "HOS_OPT_HDR_TONEMAP": 0, "HOS_OPT_RENDER_THREAD": 0, "HOS_OPT_DLSS_JITTER_W": 0,
            "HOS_OPT_DLSS_JITTER_H": 0, "HOS_OPT_DLSS_JITTER_PHASES": 0, "2": 0, "3": 7500, "HOS_OPT_CHEAT_ACTION": 999,
            "HOS_OPT_HUD_LAYOUT": 600 + api["HOS_OPT_HUD_LAYOUT"], "HOS_OPT_HUD_MINIMAP": 600 + api["HOS_OPT_HUD_MINIMAP"],
            "HOS_OPT_HDR_PEAK": 1000}
    for key, value in want.items():
        i = str(api.get(key, key))
        if got.get(i) != value:
            fails.append("option %s: %s, not %d" % (key, got.get(i), value))
    if got.get("auto2") != 1:
        fails.append("option 2 with Resolution Auto: %s, not 1 (the game's dynamic resolution)" % got.get("auto2"))
    if "game 90 1 0" not in out:
        fails.append("the game's rows through menu_game_option (Field of view 90, Discord status a Toggle's 1, Text size no "
                     "row here 0): %s, not game 90 1 0" % [line for line in out if line.startswith("game ")])
    sprint = [line for line in out if line.startswith("sprint ")]
    if sprint != ["sprint 0 0", "sprint 1 1",
                  "sprint none 0"]:
        fails.append("Sprint's Toggle by the host's binding, none without a host: %s" % sprint)
    if "zstd 0 2 1" not in out:
        fails.append("HOS_OPT_NATIVE_ZSTD before the GPU is told, on an Intel integrated GPU, on another: %s, not zstd 0 2 1" %
                     [line for line in out if line.startswith("zstd")])
    if "set 7 250 setting 3 41 set field_of_view 120 42" not in out:
        fails.append("option_set, setting and setting_set do not reach the menu's own: %s" %
                     [line for line in out if line.startswith("set ")])
    summaries = [line for line in out if line.startswith("summary ")]
    if len(summaries) != 2 or "Resolution 75%" not in summaries[0] or "Shadow resolution 3072" not in summaries[0] or \
            "Field of view 90%" not in summaries[0] or \
            "Resolution Auto" not in summaries[1]:
        fails.append("the summary: %s" % summaries)
    # (Intel XeSS asked for: the Upscaler row's Intel XeSS (7) or its Native AA (8), RX_VK_XESS over the row: 0 never, 1 and 2
    # always, empty the row's); and its Native AA, the 3D at the output's size (the row's Native AA, or RX_VK_XESS=2 and up)
    for dlss, env, want_xess, native in (("0", None, 0, 0), ("7", None, 1, 0), ("8", None, 1, 1), ("1", None, 0, 0),
                                         ("6", None, 0, 0), ("7", "0", 0, 0), ("8", "0", 0, 0), ("0", "1", 1, 0),
                                         ("8", "1", 1, 0), ("0", "2", 1, 1), ("7", "3", 1, 1), ("7", "", 1, 0),
                                         ("8", "", 1, 1), ("0", "", 0, 0)):
        line = run("xess", dlss, env=None if env is None else {"RX_VK_XESS": env})
        if line != ["xess %d %d" % (want_xess, native)]:
            fails.append("dlss=%s%s: XeSS asked for and its Native AA: %s, not %d %d" % (
                dlss, "" if env is None else ", RX_VK_XESS=" + env, line, want_xess, native))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    sources_checks(fails)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-options-") as temporary:
        folder = Path(temporary)
        (folder / "stand_ins.h").write_text(stand_in_header(fails), encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_options_test.exe"
        compile_ = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                    "-DMENU_LAYOUT_ONLY", "-include", str(folder / "stand_ins.h"), "-I" + str(D3D12), "-I" + str(VK),
                    str(folder / "test.cpp"), str(OPTIONS), "-o", str(exe)] + \
            (["-static"] if os.name == "nt" else [])   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
        result = subprocess.run(compile_, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=900)
        if result.returncode:
            print(result.stdout + result.stderr)
            for f in fails:   # (the sources' failures first: they often say why it does not compile)
                print("FAIL: " + f)
            raise SystemExit("FAIL: d3d_options.cpp and the menu's stand-ins did not compile")
        behaviour(exe, fails)
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the Direct3D 12 back end answers the host's options as the Vulkan back end does, through the menu, but where "
          "DIFFERENT says why")


if __name__ == "__main__":
    main()
