"""A row made to take a restart once the game runs (vk_menu.cpp menu_row_takes_restart): Frame generation's, where the
replay's queue's global priority follows it (vk_main.cpp create_device).

The real restart_init, row_restart_value, restart_changed and menu_row_takes_restart from gpu/vk/vk_menu.cpp, with
gpu/vk/menu_restart.h's State and gpu/vk/menu/framegen.cpp's framegen_restart_value, are compiled over a few rows of the
fixture's own. Each case is a run of its own (restart_init runs once a process):
- the row gets a slot (and menu_row_takes_restart says so: vk_main.cpp holds frame generation's kind then), its start value
  the one its restart_value gives, so the frame generation the game started with, and
  any multiplier that runs with the same priority, says nothing; Off or Auto against 2x and up says Restart needed;
- asked again, it keeps its slot;
- a value no row has changes nothing, and gets no slot;
- with every slot of menu_restart.h's kMax taken, the row gets none: it does not say it takes a restart (Row::restart, what
  the control bridge reports), as nothing would follow its value, menu_row_takes_restart says so, and the log too.

    python -I -B tests/test_menu_row_takes_restart.py [--cxx clang++]
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from menu_model_fixture import menu_model_prelude  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <cassert>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include "gpu/vk/menu_restart.h"
namespace menu_restart = mkwvk::menu_restart;
constexpr int kMax = menu_restart::kMax;
struct Row { int tab; const char* name; int* value; bool restart = false; const menu::Setting* setting = nullptr; };
struct { int output_res, game_lang, framegen, other; int filler[kMax + 2]; } opts;
struct Out { uint32_t w = 0, h = 0; };
Out output_at(int) { return {}; }
namespace i18n { int game_lang_index() { return 0; } }
static char logged[256];
void logf(const char* format, ...) {
    va_list args;
    va_start(args, format);
    vsnprintf(logged, sizeof logged, format, args);
    va_end(args);
}
constexpr int kMaxRows = kMax + 4;
Row rows[kMaxRows];
FRAMEGEN
MENU
int main(int argc, char** argv) {
    assert(argc == 3);
    const int start = atoi(argv[1]), fillers = atoi(argv[2]);   /* (frame generation as the game started; rows already
                                                                   taking a restart) */
    static menu::Setting fg;   /* (the row as gpu/vk/menu/framegen.cpp describes it: no restart of its own) */
    fg.key = "frame_generation";
    fg.restart_value = framegen_restart_value;
    int n = 0;
    rows[n++] = {0, "Frame generation and latency", nullptr};   /* (a heading: no value) */
    for (int k = 0; k < fillers; k++) rows[n++] = {0, "Filler", &opts.filler[k], true};
    Row& row = rows[n++];
    row = {0, "Frame generation", &opts.framegen};
    row.setting = &fg;
    rows[n++] = {0, "Other", &opts.other};
    opts.framegen = start;
    opts.other = 5;
    const bool took = menu_row_takes_restart(&opts.framegen);
    const int room = fillers + 1 < kMax;   /* (the fillers' slots and the Mods tab's, restart_init's) */
    const int slot = restart_slot_of(row);
    int fail = 0;
#define CHECK(c)                                                                                                              \
    do {                                                                                                                      \
        if (!(c)) {                                                                                                           \
            fprintf(stderr, "FAIL: frame generation at %d at the start, %d rows before it: %s\n", start, fillers, #c);       \
            fail = 1;                                                                                                         \
        }                                                                                                                     \
    } while (0)
    CHECK(restart_state.n == fillers + 1 + room);
    CHECK(took == (room == 1));   /* (what vk_main.cpp holds frame generation's kind on: vk_framegen.h framegen_hold) */
    CHECK(row.restart == (room == 1));   /* (Row::restart: the control bridge's restart, the menu's After restart) */
    CHECK(room ? slot == fillers + 1 && !strcmp(restart_names[slot], "Frame generation") : slot == -1);
    CHECK(room ? !logged[0] : strstr(logged, "Frame generation: no room for one more row that takes a restart") != nullptr);
    for (int v = 0; v <= 8; v++) {
        opts.framegen = v;
        CHECK(restart_changed(row) == (room && (v >= 2) != (start >= 2)));
    }
    opts.framegen = start;
    for (int k = 0; k < fillers; k++) CHECK(!restart_changed(rows[1 + k]));
    CHECK(menu_row_takes_restart(&opts.framegen) == (room == 1));   /* (asked again: the same slot, nothing more) */
    CHECK(restart_state.n == fillers + 1 + room && restart_slot_of(row) == slot);
    CHECK(!menu_row_takes_restart(&opts.output_res));   /* (a value no row has) */
    CHECK(restart_state.n == fillers + 1 + room && !rows[n - 1].restart);
    return fail;
}
"""


def between(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()

    menu = (ROOT / "gpu/vk/vk_menu.cpp").read_text(encoding="utf-8")
    module = (ROOT / "gpu/vk/menu/framegen.cpp").read_text(encoding="utf-8")
    kmax = int(re.search(r"constexpr int kMax = (\d+);", (ROOT / "gpu/vk/menu_restart.h").read_text(encoding="utf-8")).group(1))
    framegen = re.search(r"^int framegen_restart_value\(int v\) \{.*\}\n", module, re.M)
    assert framegen, "gpu/vk/menu/framegen.cpp: no framegen_restart_value"
    # (the restart state, its rows' slots, restart_init, row_restart_value and restart_changed; then menu_row_takes_restart)
    menu_part = between(menu, "namespace mr = menu_restart;", "void restart_values(int* now) {") + \
        between(menu, "bool menu_row_takes_restart(const int* value) {", "bool menu_is_open()")
    # (start at Off, Auto, 2x, 3x, 8x with room; the last slot left; none left)
    cases = [(s, 3) for s in (0, 1, 2, 3, 8)] + [(3, kmax - 2), (0, kmax - 2), (3, kmax - 1), (1, kmax - 1)]
    with tempfile.TemporaryDirectory(prefix="menu-row-takes-restart-") as tmp:
        work = Path(tmp)
        source, exe = work / "fixture.cpp", work / "fixture.exe"
        source.write_text(menu_model_prelude(ROOT) + FIXTURE.replace("FRAMEGEN", framegen.group(0)).replace("MENU", menu_part),
                          encoding="utf-8")
        subprocess.run([args.cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I" + str(ROOT), str(source), "-o", str(exe)],
                       check=True)
        failed = [c for c in cases if subprocess.run([str(exe), str(c[0]), str(c[1])], cwd=work).returncode]
    if failed:
        raise SystemExit("FAIL: menu_row_takes_restart: %d of %d cases (frame generation at the start, rows before it): %s" %
                         (len(failed), len(cases), failed))
    print("PASS: menu_row_takes_restart: Frame generation's slot, its start value by its restart_value (Off and Auto against 2x "
          "and up), asked again or for no row nothing more; with no slot left it does not say it takes a restart (%d cases, "
          "kMax %d)" % (len(cases), kmax))


if __name__ == "__main__":
    main()
