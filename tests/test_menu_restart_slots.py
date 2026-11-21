"""Every Insert menu row that takes a restart has a slot in menu_restart.h's State (kMax of them). Main grew to ten such rows
while kMax was 8: the last two (Audio output, Button prompts) had slot -1, and the menu read start[-1], out of bounds, so the
Button prompts row said "After restart" with nothing changed. Counts the rows that take one against kMax: vk_menu.cpp's own
(its rows[] table), the modules' (gpu/vk/menu/*.cpp, .restart = true), the Mods tab's (restart_init's mods_slot) and those
made to take one while the game runs (menu_row_takes_restart's callers: Frame generation's, vk_main.cpp). Checks too that the
menu asks restart_changed (which skips a row with no slot) rather than indexing start[] itself.

    python -I -B tests/test_menu_restart_slots.py
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"


def main():
    menu = (VK / "vk_menu.cpp").read_text(encoding="utf-8")
    kmax = int(re.search(r"constexpr int kMax = (\d+);", (VK / "menu_restart.h").read_text(encoding="utf-8")).group(1))
    table = menu[menu.index("Row rows[] = {"):]
    table = table[:table.index("\n};")]
    restart = []
    for entry in re.split(r"\n    \{TAB_", table)[1:]:
        name = re.match(r'\w+, "([^"]+)"', entry).group(1)
        flags = re.findall(r"\b(true|false)\b", entry)
        if flags and flags[0] == "true":
            restart.append(name)
    for path in sorted((VK / "menu").glob("*.cpp")):   # (a module's row: its .row({...}), its key first)
        text = path.read_text(encoding="utf-8")
        for at in re.finditer(r"\.restart = true\b", text):
            keys = re.findall(r'\.key = "([^"]+)"', text[:at.start()])
            restart.append(keys[-1] if keys else path.name)
    if "mods_slot = restart_state.add(0);" not in menu:
        raise SystemExit("FAIL: vk_menu.cpp: restart_init no longer gives the Mods tab its slot as this check counts it")
    restart.append("the mods")
    for path in sorted(VK.rglob("*.cpp")):   # (a row made to take a restart while the game runs)
        text = path.read_text(encoding="utf-8")
        restart += ["%s's %s" % (path.name, m) for m in re.findall(r"menu_row_takes_restart\((&[\w.]+)\)", text)]
    if len(restart) > kmax:
        raise SystemExit("FAIL: %d rows take a restart (%s), menu_restart.h kMax is %d" % (len(restart), ", ".join(restart), kmax))
    if re.search(r"restart_state\.start\[restart_slot_of\(", menu):
        raise SystemExit("FAIL: vk_menu.cpp indexes restart_state.start with a slot that can be -1: use restart_changed")
    if "slot >= 0 && row_restart_value(r) != restart_state.start[slot]" not in menu:
        raise SystemExit("FAIL: restart_changed does not skip a row with no slot")
    print("PASS: %d rows take a restart, %d slots" % (len(restart), kmax))


if __name__ == "__main__":
    main()
