"""The menu screenshot fixture (scripts/screenshots/menu.cpp, built by scripts/screenshots/capture_menu.py) answers each
question the Insert menu's modules ask a back end: every function a back end defines for the menu that a module calls has
a stand-in in the fixture.

capture_menu.py builds the fixture with the Insert menu whole (gpu/vk/vk_menu.cpp, which the fixture includes, the model,
the translations and every module of gpu/vk/menu/ with its hooks), and no back end: what the menu asks of one (a row
shown, a note, a device's name) the fixture answers itself. The Direct3D 12 back end builds the same menu and answers
in gpu/d3d12/d3d_menu.cpp and d3d_options.cpp, which its DLL links, so their definitions list the questions. The modules
gained hooks calling framegen_shown, framegen_note, xell_available, xell_locked and window_filters_shown (the Vulkan
back end's answers in vk_framegen.cpp and vk_replay.cpp, the Direct3D 12 back end's in d3d_menu.cpp), and the fixture
only got framegen_by_shown: it no longer linked, so no guide screenshot could be made.
  - the functions defined at the top level of d3d_menu.cpp and d3d_options.cpp are read from the source; each one a module
    of gpu/vk/menu/ calls that the menu's sources do not define themselves has a definition in the fixture.
A module's rows are all in its table, which the menu draws, so what they call is linked. vk_menu.cpp's own questions (the
FPS counter's, the Debug tab's device rows) are left to the fixture's -Wl,--gc-sections: a capture never reaches them, and
the fixture links without them. The fixture needs SDL2, libpng and the Vulkan headers to build (Linux): this check reads
the sources, so it runs here too.

    python -I -B tests/test_menu_fixture_answers.py
"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "scripts" / "screenshots" / "menu.cpp"
ANSWERS = [ROOT / "gpu" / "d3d12" / "d3d_menu.cpp", ROOT / "gpu" / "d3d12" / "d3d_options.cpp"]
# (what capture_menu.py compiles of the menu besides the fixture: vk_menu.cpp comes in through the fixture's #include)
MENU = [ROOT / "gpu" / "vk" / "vk_menu.cpp", ROOT / "gpu" / "vk" / "vk_menu_i18n.cpp", ROOT / "gpu" / "vk" / "menu_model.cpp"]
MODULES = sorted((ROOT / "gpu" / "vk" / "menu").glob("*.cpp"))
MENU += MODULES

# (a definition at the top level: a type, the name, its parameters and its body's brace, at the start of a line)
TOP_DEFINITION = re.compile(r"^(?![ \t/#}])(?:[\w:<>,\*&]+[ \t]+)+[\*&]*(\w+)[ \t]*\([^;{]*\)[ \t]*(?:const[ \t]*)?\{", re.M)


def without_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def defines(text, name):
    """text defines a function name (at any depth: in a namespace, a one-line stand-in)"""
    return re.search(r"[\w>\*&][ \t\*&]+" + re.escape(name) + r"[ \t]*\([^;{}]*\)[ \t]*(?:const[ \t]*)?\{", text) is not None


def main():
    for f in [FIXTURE] + ANSWERS + MENU[:3]:
        if not f.is_file():
            print("FAIL: %s is missing" % f.relative_to(ROOT))
            return 1
    if len(MODULES) < 5:
        print("FAIL: %d modules in gpu/vk/menu/: the menu's modules are not where this check reads them" % len(MODULES))
        return 1
    asked = []
    for f in ANSWERS:
        asked += [n for n in TOP_DEFINITION.findall(f.read_text(encoding="utf-8")) if n not in asked]
    if len(asked) < 40:
        print("FAIL: only %d definitions read from the Direct3D 12 back end's menu answers: the pattern no longer reads them"
              % len(asked))
        return 1
    menu = {f: without_comments(f.read_text(encoding="utf-8")) for f in MENU}
    fixture = without_comments(FIXTURE.read_text(encoding="utf-8"))
    missing = []
    for name in asked:
        callers = [f for f in MODULES if re.search(r"(?<![\w.>:])" + re.escape(name) + r"[ \t]*\(", menu[f])]
        if not callers:
            continue   # (no module asks it: vk_menu.cpp's own question, or the Direct3D 12 back end's own function)
        if any(defines(text, name) for text in menu.values()):
            continue   # (the menu's own)
        if not defines(fixture, name):
            missing.append((name, callers[0].relative_to(ROOT).as_posix()))
    for name, where in missing:
        print("FAIL: %s, which %s calls and a back end answers (gpu/d3d12/d3d_menu.cpp), has no stand-in in %s"
              % (name, where, FIXTURE.relative_to(ROOT).as_posix()))
    if missing:
        print("FAIL: the menu screenshot fixture does not link: %d of the modules' questions to a back end unanswered"
              % len(missing))
        return 1
    print("PASS: the menu screenshot fixture answers each of the modules' questions to a back end (%d read)" % len(asked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
