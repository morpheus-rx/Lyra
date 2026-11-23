"""Frame generation turned on or off in the menu waits for a restart where its row takes one (vk_main.cpp create_device:
with the Debug tab's Game queue priority row at Low and NVIDIA's driver on Windows the replay's queue's global priority
follows frame generation at the start, and the device keeps it, device_policy.h replay_queue_priority).

The row said Restart needed when it went from a fixed multiplier (2x and up) to Off or Auto, or back, but the frames
changed at once: turned Off from 2x, the game ran without frame generation at the priority made for it until the restart,
and turned to 2x from Off, with made frames at the driver's own priority, which is the uneven pacing the low one fixed.

The real framegen_capped, framegen_now, framegen_wanted and framegen_on (gpu/vk/vk_framegen.cpp), the line of
vk_main.cpp's create_device that makes the row take a restart, and gpu/vk/menu/framegen.cpp's framegen_restart_value
(what the restart compares: a fixed multiplier, or Off and Auto) are compiled with stand-ins for the menu's
menu_row_takes_restart (whether the row got a slot), DLSS FG's runtime's most made frames and the device. Each case starts
the game at one value, then sets the row to others and checks the multiplier that runs (framegen_now) and whether the
interpolation runs (framegen_on):
- 2x at the start, the row taking a restart: Off or Auto keep the last fixed multiplier running; 3x and 8x run at once;
- Off at the start: a fixed multiplier keeps it off; Auto runs at once, and so does Off again;
- Auto at the start: Off at once, a fixed multiplier keeps Auto;
- DLSS FG's runtime still caps the multiplier that runs (8x saved, 6x made);
- the row taking no restart (the Game queue priority row at Off, as by default, another driver, or the switch's
  RX_VK_QUEUE_PRIORITY=0), or no slot left for it in the menu
  (menu_restart.h kMax): each change at once, as before.

    python -I -B tests/test_framegen_hold.py [--cxx clang++]
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import between  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
struct { int framegen; } opts;
struct { bool offscreen = false; } dev;
struct { bool failed = false; } fg;
static int most = 0;        /* (DLSS FG's runtime's most made frames: 0 when it does not make them) */
static int slot_left = 1;   /* (the menu had a slot for the row: menu_row_takes_restart's answer) */
int dlss_fg_most() { return most; }
bool menu_row_takes_restart(const int* value) { return value == &opts.framegen && slot_left; }
RESTART_VALUE
CAPPED
WANTED
int main(int argc, char** argv) {
    if (argc < 5) return 2;
    opts.framegen = atoi(argv[1]);   /* (as the options file had it at the start) */
    const bool fg_restart = atoi(argv[2]) != 0;   /* (the replay's queue's level follows frame generation here) */
    slot_left = atoi(argv[3]);
    most = atoi(argv[4]);
    START
    int fail = 0;
    for (int i = 5; i < argc; i++) {   /* (each: the row set to a value, then the multiplier and on/off that run) */
        int menu = 0, now = 0, on = 0;
        if (sscanf(argv[i], "%d:%d:%d", &menu, &now, &on) != 3) return 2;
        opts.framegen = menu;
        const int ran = framegen_now();
        const bool runs = framegen_on();
        if (ran != now || runs != (on != 0)) {
            fprintf(stderr, "FAIL: started at %s, row set to %d: runs %d (on %d), expected %d (on %d)\n", argv[1], menu, ran,
                    (int)runs, now, on);
            fail = 1;
        }
    }
    return fail;
}
"""

# (name; start, the row takes a restart, a slot left, DLSS FG's most; then "row:multiplier that runs:interpolation on")
CASES = [
    ("2x at the start, turned off and back", 2, 1, 1, 0, ["2:2:1", "0:2:1", "3:3:1", "0:3:1", "1:3:1", "8:8:1", "2:2:1"]),
    ("Off at the start, turned on", 0, 1, 1, 0, ["2:0:0", "1:1:1", "4:1:1", "0:0:0", "3:0:0"]),
    ("Auto at the start", 1, 1, 1, 0, ["0:0:0", "2:0:0", "1:1:1", "6:1:1"]),
    ("8x at the start, DLSS FG's runtime making 6x at most", 8, 1, 1, 5, ["8:6:1", "0:6:1", "3:3:1", "0:3:1"]),
    ("the row takes no restart", 2, 0, 1, 0, ["0:0:0", "3:3:1", "1:1:1", "2:2:1"]),
    ("no slot left in the menu for the row", 2, 1, 0, 0, ["0:0:0", "3:3:1", "1:1:1"]),
    ("Off at the start, the row takes no restart", 0, 0, 1, 0, ["2:2:1", "0:0:0"]),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()

    framegen = (ROOT / "gpu/vk/vk_framegen.cpp").read_text(encoding="utf-8")
    main_cpp = (ROOT / "gpu/vk/vk_main.cpp").read_text(encoding="utf-8")
    module = (ROOT / "gpu/vk/menu/framegen.cpp").read_text(encoding="utf-8")
    restart_value = re.search(r"^int framegen_restart_value\(int v\) \{.*\}\n", module, re.M)
    assert restart_value, "gpu/vk/menu/framegen.cpp: no framegen_restart_value"
    capped = between(framegen, "int framegen_capped(int framegen, int dlss_most) {", "FgMaker framegen_maker() {",
                     where="gpu/vk/vk_framegen.cpp")
    wanted = between(framegen, "bool framegen_wanted(int menu_value, int allow) {", "void framegen_idle(bool recorded) {",
                     where="gpu/vk/vk_framegen.cpp")
    start = between(main_cpp, "if (fg_restart && menu_row_takes_restart", "\n", where="gpu/vk/vk_main.cpp")
    # (with no slot left for the row, the device keeps the start's level while frame generation changes at once: the log
    # says so, so a run where the level and frame generation disagree can be read)
    after = between(main_cpp, start, ";\n", where="gpu/vk/vk_main.cpp")[len(start):]
    if not re.match(r"\s*else if \(fg_restart\)\s*logf\(\"vk: frame generation's row has no slot left", after):
        raise SystemExit("FAIL: create_device: where frame generation's row takes no restart for want of a slot, the log does "
                         "not say that the replay's queue keeps its level while frame generation changes at once")
    source_text = FIXTURE.replace("RESTART_VALUE", restart_value.group(0)).replace("CAPPED", capped) \
        .replace("WANTED", wanted).replace("START", start)
    with tempfile.TemporaryDirectory(prefix="framegen-hold-") as tmp:
        work = Path(tmp)
        source, exe = work / "fixture.cpp", work / "fixture.exe"
        source.write_text(source_text, encoding="utf-8")
        subprocess.run([args.cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", str(source), "-o", str(exe)], check=True)
        failed = []
        for name, *setup, steps in CASES:
            if subprocess.run([str(exe)] + [str(v) for v in setup] + steps, cwd=work).returncode:
                failed.append(name)
    if failed:
        raise SystemExit("FAIL: frame generation turned on or off where its row takes a restart: %d of %d cases: %s" %
                         (len(failed), len(CASES), "; ".join(failed)))
    print("PASS: frame generation turned on or off waits for the restart where its row takes one (a fixed multiplier "
          "against Off and Auto), changes within either at once, DLSS FG's cap still on it; with no restart or no slot, each "
          "change at once (%d cases)" % len(CASES))


if __name__ == "__main__":
    main()
