"""The note over the game while a shader preparation runs beside it (gpu/vk/shader_note.h, vk_menu.cpp menu_shader_progress,
the Direct3D 12 back end's RX_D3D12_PREPARE in gpu/d3d12/d3d_prepare.cpp):

  1. shader_note.h compiled and run: preparing while the list's size is above 0, its percent floored and short of 100 until
     every program is done; "Shaders prepared" for kShownAfter once finished, then nothing; nothing before any start.
  2. vk_menu.cpp draws it over the game, not over the start-up screen or the open menu, and draws a frame for it alone (the
     nothing-shows return leaves it out); menu_shader_progress keeps the finished note's end time.
  3. d3d_prepare.cpp tells it the list's size at the start, each program looked at (short of the last until the back halves
     are made: settle(0) after the loop), the end once done, and takes the note away when nothing can be kept.

No game or GPU.

python -I -B tests/test_shader_note.py [--cxx g++]
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <cstdio>
#include <cstring>
#include "shader_note.h"
using namespace mkwvk::shader_note;
static int failures = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); failures++; } } while (0)
int main() {
    int pct = -1;
    CHECK(state(0, 0, 0, 1000, &pct) == kNone);                                  /* never started */
    CHECK(state(0, 38809, 0, 1000, &pct) == kPreparing && pct == 0);
    CHECK(state(4210, 38809, 0, 1000, &pct) == kPreparing && pct == 10);         /* floored */
    CHECK(state(38808, 38809, 0, 1000, &pct) == kPreparing && pct == 99);        /* the last back halves still to come */
    CHECK(state(38809, 38809, 0, 1000, &pct) == kPreparing && pct == 100);
    CHECK(state(50000, 38809, 0, 1000, &pct) == kPreparing && pct == 100);       /* clamped */
    CHECK(state(-5, 38809, 0, 1000, &pct) == kPreparing && pct == 0);
    CHECK(state(1, 3, 0, 0, &pct) == kPreparing && pct == 33);
    CHECK(state(38809, 0, 1000 + kShownAfter, 1000, &pct) == kPrepared && pct == 100);   /* finished: shown a while */
    CHECK(state(38809, 0, 1000 + kShownAfter, 1000 + kShownAfter, &pct) == kNone);       /* then gone */
    CHECK(kShownAfter >= 3000000000LL && kShownAfter <= 15000000000LL);
    char b[48];
    count_text(b, sizeof b, 4210, 38809);
    CHECK(!std::strcmp(b, "4210 / 38809"));
    count_text(b, sizeof b, 40000, 38809);
    CHECK(!std::strcmp(b, "38809 / 38809"));
    if (failures) return 1;
    std::puts("PASS: shader_note.h");
    return 0;
}
"""


def fail(text):
    raise SystemExit("FAIL: " + text)


def source_checks():
    vk = ROOT / "gpu" / "vk"
    menu = (vk / "vk_menu.cpp").read_text(encoding="utf-8")
    record = block(menu, "void menu_record(VkCommandBuffer cmd, uint32_t index, uint32_t w, uint32_t h, int colour_vision) {",
                   where="gpu/vk/vk_menu.cpp")
    if "start || open ? shader_note::kNone" not in record:
        fail("menu_record: the note shows over the start-up screen or the open menu")
    if "if (!start && !fps && !open && !note) {" not in record:
        fail("menu_record: with only the note to show, nothing is drawn (the nothing-shows return)")
    if record.find("draw_shader_note(c, note, note_pct);") < record.find("if (fps) draw_fps(c, open);"):
        fail("menu_record: the note is not drawn, or drawn under the FPS counter")
    setter = block(menu, "void menu_shader_progress(int64_t done, int64_t total, bool finished) {", where="gpu/vk/vk_menu.cpp")
    for need in ("note_until.store(prof_now() + shader_note::kShownAfter", "note_total.store(finished ? 0 : total"):
        if need not in setter:
            fail("menu_shader_progress: " + need)
    if "i18n::tr(st == shader_note::kPreparing ? \"Preparing shaders\" : \"Shaders prepared\")" not in menu:
        fail("draw_shader_note: its words are not in the menu's language")
    i18n = (vk / "menu_i18n.h").read_text(encoding="utf-8")
    for text in ("Preparing shaders", "Shaders prepared"):
        if i18n.count('{"%s", "' % text) != 13:
            fail("menu_i18n.h: %r is not in each of the 13 translated tables" % text)
    prep = (ROOT / "gpu" / "d3d12" / "d3d_prepare.cpp").read_text(encoding="utf-8")
    run = block(prep, "void run() {", where="gpu/d3d12/d3d_prepare.cpp")
    steps = ["menu_prepare_progress(0, total, false);",
             "menu_prepare_progress(std::min((int64_t)c.looked, total - 1), total, false);",
             "settle(0);", "menu_prepare_progress(total, total, true);"]
    at = [run.find(s) for s in steps]
    if -1 in at or at != sorted(at):
        fail("d3d_prepare.cpp run: the note's start, each program, the last back halves, the end: %s" % dict(zip(steps, at)))
    stop = run[run.index("if (stopped) {"):]
    if "menu_prepare_progress(0, 0, false);" not in stop[:stop.index("return;")]:
        fail("d3d_prepare.cpp run: the note stays when nothing can be kept")
    ui = (ROOT / "gpu" / "d3d12" / "d3d_menu.cpp").read_text(encoding="utf-8")
    hand = block(ui, "void menu_prepare_progress(int64_t done, int64_t total, bool finished) {", where="gpu/d3d12/d3d_menu.cpp")
    if "mkwvk::menu_shader_progress(done, total, finished);" not in hand:
        fail("d3d_menu.cpp: menu_prepare_progress does not hand the progress to the menu's note")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default="g++")
    a = p.parse_args()
    source_checks()
    with tempfile.TemporaryDirectory(prefix="shader-note-") as tmp:
        cpp, exe = Path(tmp) / "note.cpp", Path(tmp) / "note"
        cpp.write_text(FIXTURE, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "gpu" / "vk"), str(cpp), "-o",
                        str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print("PASS: the shader preparation's note over the game")


if __name__ == "__main__":
    main()
