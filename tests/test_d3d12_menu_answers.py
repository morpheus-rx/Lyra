"""The Direct3D 12 back end answers every question the Insert menu asks of the Vulkan back end's own engines.

gpu/d3d12/build.py builds the Insert menu whole into longshot_d3d12.dll (gpu/vk/vk_menu.cpp, its model, its modules with
their hooks: build.py's MENU_VK and gpu/vk/menu/), and this folder's files built with it (build.py's MENU_OWN: d3d_menu.cpp,
d3d_options.cpp, d3d_ui.cpp) answer what they ask of the parts of the Vulkan back end the DLL does not build: DLSS, FSR 4,
the frame generation, the temporal upscaler, the overlay's drawing. Main's DLSS 5 rows (#2503, #2513: gpu/vk/menu/dlss5.cpp,
and the FPS counter's lines in vk_menu.cpp) ask vk_dlss.cpp's dlss_nr_* functions, which had no answer here: the DLL did
not link.
  - each header of gpu/vk that a source of the menu includes and whose own source (vk_dlss.h: vk_dlss.cpp) the DLL does
    not build is read for the functions it declares at its top level; each of them that a source of the menu calls, and
    that no source of the menu defines itself, has a definition in a MENU_OWN file. A call is the name and its
    parenthesis, not a member's (after . or ->).
The menu's sources and the answers are read as text, comments left out.

    python -I -B tests/test_d3d12_menu_answers.py
"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"
BUILD = ROOT / "gpu" / "d3d12" / "build.py"

# (a definition at the top level: a type, the name, its parameters and its body's brace, at the start of a line;
# tests/test_menu_fixture_answers.py's)
TOP_DEFINITION = re.compile(r"^(?![ \t/#}])(?:[\w:<>,\*&]+[ \t]+)+[\*&]*(\w+)[ \t]*\([^;{]*\)[ \t]*(?:const[ \t]*)?\{", re.M)
# (a declaration at the top level of a header: a type, the name, its parameters, a semicolon; no inline body)
TOP_DECLARATION = re.compile(r"^(?![ \t/#}])((?:[\w:<>,\*&]+[ \t]+)+)[\*&]*(\w+)[ \t]*\([^;{]*\)[ \t]*(?:const[ \t]*)?;", re.M)
INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+"([^"]+)"', re.M)


def without_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def called(name, text):
    """Whether text calls name: the name and its parenthesis, not after . or -> (a member's)"""
    return re.search(r"(?<![\w.>])" + re.escape(name) + r"[ \t]*\(", text) is not None


def tuple_of(text, name):
    """The strings of build.py's NAME = (...) tuple"""
    m = re.search(r"^" + name + r"[ \t]*=[ \t]*\((.*?)\)", text, re.M | re.S)
    if not m:
        sys.exit("FAIL: gpu/d3d12/build.py has no %s tuple" % name)
    return re.findall(r'"([^"]+)"', m.group(1))


def main():
    fails = []
    build = BUILD.read_text(encoding="utf-8")
    built = set(tuple_of(build, "MENU_VK"))   # (gpu/vk's files the DLL builds with the menu)
    sources = [VK / f for f in sorted(built)] + sorted((VK / "menu").glob("*.cpp"))
    for s in sources:
        if not s.is_file():
            fails.append("build.py's MENU_VK names %s, which is not there" % s.relative_to(ROOT).as_posix())
    sources = [s for s in sources if s.is_file()]
    texts = {s: without_comments(s.read_text(encoding="utf-8", errors="replace")) for s in sources}
    defined = set()
    for t in texts.values():
        defined.update(TOP_DEFINITION.findall(t))
    answers = set()
    for f in tuple_of(build, "MENU_OWN"):
        a = BUILD.parent / f
        if not a.is_file():
            fails.append("build.py's MENU_OWN names gpu/d3d12/%s, which is not there" % f)
            continue
        answers.update(TOP_DEFINITION.findall(without_comments(a.read_text(encoding="utf-8"))))
    # (the headers of gpu/vk the menu includes whose own source the DLL does not build)
    headers = set()
    for s, t in texts.items():
        for inc in INCLUDE.findall(t):
            for h in (s.parent / inc, VK / inc):
                if h.is_file() and h.suffix == ".h" and h.resolve().parent == VK.resolve():
                    own = h.with_suffix(".cpp")
                    if own.is_file() and own.name not in built:
                        headers.add(h.resolve())
                    break
    if not any(h.name == "vk_dlss.h" for h in headers):
        fails.append("no source of the menu includes gpu/vk/vk_dlss.h any more: this check reads the wrong headers")
    asked = {}
    for h in sorted(headers):
        for kind, name in TOP_DECLARATION.findall(without_comments(h.read_text(encoding="utf-8", errors="replace"))):
            if re.search(r"\b(inline|static|constexpr|typedef|using|return)\b", kind):
                continue
            asked.setdefault(name, h.name)
    questions = 0
    for name, header in sorted(asked.items()):
        if name in defined:
            continue
        callers = [s.relative_to(ROOT).as_posix() for s, t in texts.items() if called(name, t)]
        if not callers:
            continue
        questions += 1
        if name not in answers:
            fails.append("%s (%s) is asked by %s, and no file of gpu/d3d12 built with the menu answers it: the DLL does not "
                         "link" % (name, header, ", ".join(callers)))
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the Insert menu's %d questions to %d headers of the Vulkan back end's engines have Direct3D 12's answers"
          % (questions, len(headers)))


if __name__ == "__main__":
    main()
