"""The Insert menu's sections: heading rows group a tab's rows (gpu/vk/vk_menu.cpp).

A heading row (Row::heading) is a section's title: draw_options draws it (a gold title and a rule, nothing to click) and
menu_tick's keys step over it. The Graphics tab is grouped as Resolution and upscaling, Frame generation and latency,
Screen, HDR, Accessibility, Post-processing, Detail, and GPU and memory, after the Quality preset that sets rows in all of them. Each section must keep a
row on every PC: a row row_shown can hide (Reflex, Anti-Lag 2, the Upscaler, the DLSS model, HDR's levels) cannot be a
section's only row unless the presenter hides an empty section's heading too. The rows are the menu as built (#1633: vk_menu.cpp's
own and the modules', gpu/vk/menu/, in the model's order: tests/menu_model_fixture.py built_menu compiles and runs it, with no
game); a module's row can be hidden when it has a shown() of its own.

    python -I -B tests/test_menu_sections.py [--cxx g++]
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from menu_model_fixture import built_menu, module_rows  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "g++"]

ROOT = Path(__file__).resolve().parents[1]
PAGES = {"TAB_GRAPHICS": "graphics", "TAB_AUDIO": "audio", "TAB_GAMEPLAY": "gameplay", "TAB_CONTROLS": "controls",
         "TAB_NFC": "nfc", "TAB_MODS": "mods", "TAB_DEBUG": "debug", "TAB_MOTION": "motion", "TAB_SPEAKER": "controller_speaker", "TAB_FPS_DEV": "fps_details", "TAB_PAGE": "controls_page"}
PAGES["TAB_FOG"] = "fog_settings"

GRAPHICS = [
    ("Resolution and upscaling", ["Aspect ratio", "Output resolution", "Profile", "Upscaler", "DLSS model", "Render resolution", "Sharpness"]),
    ("Frame generation and latency", ["Frame generation", "Frame generation by", "Game frame rate cap",
                                      "NVIDIA Reflex", "AMD Anti-Lag 2"]),
    ("Screen", ["Fullscreen", "Fullscreen monitor", "V-Sync", "Window scaling filter", "CRT filter", "CRT lines", "Ultrawide menus"]),
    ("HDR", ["HDR", "HDR paper white", "HDR peak brightness", "HDR contrast", "HDR tone mapper"]),
    ("Accessibility", ["Colour vision correction"]),
    ("Post-processing", ["ReShade preset", "Compare ReShade Preset", "User preset file", "Rescan ReShade presets"]),
    ("Detail", ["Anisotropic filtering", "Shadow resolution"]),
    ("GPU and memory", ["GPU device"]),
]


def function(text, marker):
    start = text.index(marker)
    depth = 0
    for at in range(text.index("{", start), len(text)):
        depth += text[at] == "{"
        depth -= text[at] == "}"
        if depth == 0:
            return text[start:at + 1]
    raise SystemExit("unterminated: " + marker)


def check_heading_behavior(cxx, menu):
    """Run row_shown over the Fog page's conditional-section shape, not only its source tokens."""
    fixture = r'''
#include <array>
#include <cstdio>
namespace menu { struct Setting { bool (*shown)(); }; }
struct Options { int damage_taken = 0, framegen_by = 0, framegen = 0; } opts;
struct Row { int tab; int* value; int cheat; bool heading; const menu::Setting* setting; };
bool show_custom = false;
bool custom_shown() { return show_custom; }
bool never_shown() { return false; }
const menu::Setting custom_setting{custom_shown}, hidden_heading{never_shown};
int value = 0;
enum { TAB_FOG };
Row rows[] = {
    {TAB_FOG, nullptr, -1, true, nullptr},
    {TAB_FOG, &value, -1, false, &custom_setting},
    {TAB_FOG, &value, -1, false, &custom_setting},
    {TAB_FOG, nullptr, -1, true, nullptr},
    {TAB_FOG, &value, -1, false, nullptr},
    {TAB_FOG, nullptr, -1, true, &hidden_heading},
    {TAB_FOG, &value, -1, false, nullptr},
};
bool cheats_on() { return false; }
const std::array<int, 7>& row_order(int) {
    static const std::array<int, 7> order{0, 1, 2, 3, 4, 5, 6};
    return order;
}
// FUNCTIONS
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %d: %s\n", __LINE__, #x); return 1; } } while (0)
int main() {
    // A named Fog preset hides every manual row: its heading must disappear, and must not borrow the next section's row.
    CHECK(!row_shown(0));
    CHECK(row_shown(3));
    // A module may also condition the heading itself.
    CHECK(!row_shown(5));
    show_custom = true;
    CHECK(row_shown(0) && row_shown(1));
    return 0;
}
'''.replace("// FUNCTIONS", function(menu, "bool row_condition_shown(int i) {") + "\n" +
            function(menu, "bool row_shown(int i) {"))
    with tempfile.TemporaryDirectory(prefix="menu-sections-") as tmp:
        source = Path(tmp) / "menu_sections.cpp"
        exe = Path(tmp) / ("menu_sections.exe" if os.name == "nt" else "menu_sections")
        source.write_text(fixture, encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", str(source), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    menu = (ROOT / "gpu" / "vk" / "vk_menu.cpp").read_text(encoding="utf-8")
    pages, diags = built_menu(args.cxx)
    if diags:
        raise SystemExit("FAIL: the menu as built has diagnostics: %s" % diags)
    rows = [(tab, it.label, it.value, it.heading, it.shown) for tab, page in PAGES.items() for it in pages.get(page, [])]
    if len(rows) < 40:
        raise SystemExit("FAIL: the menu's rows were not found (%d rows read)" % len(rows))

    # The values the row condition can hide, and a module's row with a shown() of its own.
    hidable = set(re.findall(r"&opts\.\w+", function(menu, "bool row_condition_shown(int i) {")))
    # (#1633: a module's row with a shown() in its source: one asking the renderer is a MENU_HOOK, absent from the layout-only
    # build the rows above come from: the Upscaler's, Reflex's)
    module_shown = {row["label"].strip('"') for row in module_rows() if "shown" in row and "label" in row}
    if ("&opts.dlss" not in hidable and "Upscaler" not in module_shown) or not (module_shown or any(shown for *_, shown in rows)):
        raise SystemExit("FAIL: row_shown, or a module's shown(), no longer reads as expected (the Upscaler, HDR's levels)")

    tabs = {}
    for tab, name, value, heading, shown in rows:
        tabs.setdefault(tab, []).append((name, "(shown)" if shown or name in module_shown else value, heading))
    hidable.add("(shown)")
    for tab, entries in tabs.items():
        for i, (name, value, heading) in enumerate(entries):
            if not heading:
                continue
            section = []
            for later in entries[i + 1:]:
                if later[2]:
                    break
                section.append(later)
            if not section:
                raise SystemExit("FAIL: %s: the section %r has no rows" % (tab, name))
            # A fully conditional section is valid: row_shown suppresses its heading when every row below it is hidden.

    shown = function(menu, "bool row_shown(int i) {")
    if not all(token in shown for token in ("rows[i].heading", "row_order(rows[i].tab)", "row_condition_shown(section_row)")):
        raise SystemExit("FAIL: row_shown no longer suppresses a section heading when all of its rows are hidden")
    check_heading_behavior(args.cxx, menu)

    graphics = tabs.get("TAB_GRAPHICS", [])
    if not graphics or graphics[0][0] != "Quality preset" or graphics[0][2]:
        raise SystemExit("FAIL: the Graphics tab does not start with the Quality preset")
    titles = [name for name, _, heading in graphics if heading]
    want = [title for title, _ in GRAPHICS]
    if titles != want:
        raise SystemExit("FAIL: the Graphics tab's sections are %r, not %r" % (titles, want))
    section_of, current = {}, None
    for name, value, heading in graphics:
        if heading:
            current = name
        elif current:
            section_of[name] = current
    for title, members in GRAPHICS:
        for name in members:
            if section_of.get(name) != title:
                raise SystemExit("FAIL: Graphics: %r is under %r, not %r" % (name, section_of.get(name), title))

    # the heading rows are drawn as titles and stepped over by the keys (no code of their own per tab)
    draw = function(menu, "void draw_options(ui::Ctx& c) {")
    if "if (r.heading) {" not in draw:
        raise SystemExit("FAIL: draw_options no longer draws heading rows as titles")
    tick = function(menu, "void menu_tick() {")
    if "while (heading_at(selected));" not in tick:
        raise SystemExit("FAIL: menu_tick's keys no longer step over heading rows")
    print("menu sections: OK (%d headings; Graphics in %d sections)" % (sum(r[3] for r in rows), len(titles)))


if __name__ == "__main__":
    main()
