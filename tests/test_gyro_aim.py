"""Custom gyro aiming: host/gyro_aim.h's maths with synthetic readings (tests/gyro_aim_test.c), nx2/oot_patches.py's hooks in
the camera input update, and the Motion page's rows reaching the host.

python -I -B tests/test_gyro_aim.py [--cc clang]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

RUN_ALL_ARGS = ["--cc", "gcc"]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nx2"))
import oot_patches  # noqa: E402

failures = []


def check(ok, what):
    if not ok:
        failures.append(what)
        print("FAIL: " + what)


# The camera input update's lines around the hooks, as the lift writes them (before the page marks' pass: _sp after it)
SELECT = ("    { uint64_t _r = ((c->n == c->v) && !c->z) ? c->vreg[1][0] : c->vreg[9][0]; _r &= 0xFFFFFFFFULL; "
          "a64_vset64(c->vreg[1],_r); }\n")
LIFTED = ('#include "a64.h"\n' + oot_patches.GYRO_HEAD +
          "    { uint64_t _r = ((c->n == c->v) && !c->z) ? c->vreg[1][0] : c->vreg[10][0]; _r &= 0xFFFFFFFFULL; "
          "a64_vset64(c->vreg[0],_r); }\n" + SELECT +
          "    { { uint64_t _v=0; memcpy(&_v,&c->vreg[1][0],4); recomp_store32(c,(c->x[20]+1336ULL),_v); } }\n"
          "}\n"   # (a line of the function can start with })
          "L_8039c578:;\n"
          "    { { uint64_t _v=0; memcpy(&_v,&c->vreg[1][0],4); recomp_store32(c,(c->x[20]+1336ULL),_v); } }\n"
          "    { uint64_t _b=c->x[31]; int64_t _o=16; { uint64_t _p0,_p1; recomp_ldp64(c,(_b+_o),&_p0,&_p1); "
          "a64_vset64(c->vreg[9],_p0); a64_vset64(c->vreg[8],_p1); }}\n"
          "    recomp_store32(c,c->x[20] + 1328,c->x[8]);\n"
          "}\nvoid f_8039c5c0(Ctx *__restrict A64_NOESC c) {\n}\n")


def patch_checks():
    out = oot_patches.patch_gyro_aim(LIFTED)
    check(out is not None, "patch_gyro_aim did not patch the camera input update")
    if out is None:
        return
    check(out.count(oot_patches.GYRO_STICK_HOOK) == 1, "the stick hook is not there once")
    check(out.count(oot_patches.GYRO_FLAGS_HOOK) == 1, "the flags hook is not there once")
    check(SELECT + oot_patches.GYRO_STICK_HOOK + "    { { uint64_t _v=0; memcpy(&_v,&c->vreg[1][0],4); recomp_store32(c,(c->x[20]+1336ULL)"
          in out, "the stick hook is not between the select and the first store")
    check(oot_patches.GYRO_FLAGS_HOOK + "    recomp_store32(c,c->x[20] + 1328,c->x[8]);" in out,
          "the flags hook is not right before the flags' last store")
    check(out.count(oot_patches.GYRO_DECL) == 1, "the host calls are not declared once")
    check(oot_patches.patch_gyro_aim(out) == out, "a second run changed a patched file")
    check(oot_patches.patch_gyro_aim("void f_80000000(Ctx *c) {\n}\n") is None, "a file without the function was patched")
    other = LIFTED.replace("vreg[9][0]", "vreg[7][0]")
    check(oot_patches.patch_gyro_aim(other) is None, "a function whose code differs (another build) was patched")
    after = LIFTED.replace("recomp_store32(c,(c->x[20]+1336ULL)", "recomp_store32_sp(c,(c->x[20]+1336ULL)")
    check(oot_patches.patch_gyro_aim(after) is not None, "a file after the page marks' pass was not patched")


def wiring_checks():
    api = (ROOT / "gpu/vk/vk_api.h").read_text(encoding="utf-8")
    check("enum { HOS_OPT_GYRO_AIM = 80, HOS_OPT_GYRO_AIM_SPACE, HOS_OPT_GYRO_AIM_SCOPE, HOS_OPT_GYRO_AIM_DEADZONE, "
          "HOS_OPT_GYRO_AIM_TIGHTEN,\n       HOS_OPT_GYRO_AIM_TOUCH, HOS_OPT_GYRO_AIM_SENS_X, HOS_OPT_GYRO_AIM_SENS_Y };" in api,
          "the options' ids moved")
    replay = (ROOT / "gpu/vk/vk_replay.cpp").read_text(encoding="utf-8")
    for opt, field in (("HOS_OPT_GYRO_AIM", "gyro_aim"), ("HOS_OPT_GYRO_AIM_SPACE", "gyro_aim_space"),
                       ("HOS_OPT_GYRO_AIM_SCOPE", "gyro_aim_scope"), ("HOS_OPT_GYRO_AIM_DEADZONE", "gyro_aim_deadzone"),
                       ("HOS_OPT_GYRO_AIM_TIGHTEN", "gyro_aim_tighten"), ("HOS_OPT_GYRO_AIM_TOUCH", "gyro_aim_touch"),
                       ("HOS_OPT_GYRO_AIM_SENS_X", "gyro_aim_sens_x"), ("HOS_OPT_GYRO_AIM_SENS_Y", "gyro_aim_sens_y")):
        check("if (id == %s) return opts.%s;" % (opt, field) in replay, "the host cannot see " + field)
    header = (ROOT / "gpu/vk/vk_menu.h").read_text(encoding="utf-8")
    for line in ("int gyro_aim = 0;", "int gyro_aim_space = 0;", "int gyro_aim_scope = 0;", "int gyro_aim_deadzone = 0;",
                 "int gyro_aim_tighten = 15;", "int gyro_aim_touch = 1;", "int gyro_aim_sens_x = 20;",
                 "int gyro_aim_sens_y = 20;"):
        check(line in header, "the default changed: " + line)
    menu = (ROOT / "gpu/vk/vk_menu.cpp").read_text(encoding="utf-8")
    module = (ROOT / "gpu/vk/menu/motion.cpp").read_text(encoding="utf-8")   # (the Motion page's rows, #1633)
    # (NX2navi's rows, names and order: Motion style, then its Custom rows)
    order = [("Motion style", "gyro_aim"), ("Gyro active", "gyro_aim_scope"), ("Gyro space", "gyro_aim_space"),
             ("Horizontal sensitivity", "gyro_aim_sens_x"), ("Vertical sensitivity", "gyro_aim_sens_y"),
             ("Gyro dead zone", "gyro_aim_deadzone"), ("Gyro tightening", "gyro_aim_tighten"),
             ("Touchpad pauses gyro", "gyro_aim_touch")]
    rows = {}
    for m in re.finditer(r'\.row\(\{\.key = "(\w+)",(.*?)\}, menu::order\((\d+)\)\)', module, re.S):
        label = re.search(r'\.label = "([^"]+)"', m.group(2))
        if label:
            rows[label.group(1)] = (int(m.group(3)), m.group(2))
    at = [rows[name][0] if name in rows and ".value = &opts.%s," % field in rows[name][1] else -1 for name, field in order]
    check(all(a >= 0 for a in at) and at == sorted(at), "the Motion page's custom gyro rows are not NX2navi's, in its order")
    check("bool custom_gyro() { return opts.gyro_aim == 1; }" in module, "Motion style Custom no longer decides the Custom rows")
    check(all(name in rows and ".shown = custom_gyro" in rows[name][1] for name, _ in order[1:]) and
          ".shown" not in rows.get("Motion style", (0, ".shown"))[1], "the Custom rows are not the ones shown only with Motion style Custom")
    check("Motion deadzone" in rows and ".shown = [] { return !custom_gyro(); }," in rows["Motion deadzone"][1],
          "Motion deadzone shows with Motion style Custom, where it does nothing (Custom has its Gyro dead zone)")
    menu = menu + module   # (the Recalibrate gyro checks read both)
    hid = (ROOT / "host/nn_hid.c").read_text(encoding="utf-8")
    check("&& !hos_gyro_aim_owns_sensor();" in hid, "the game's six-axis sensor does not step aside for the custom gyro")
    pad = (ROOT / "host/pad_sdl.c").read_text(encoding="utf-8")
    check("hos_gyro_aim_feed(rate, up, hos_sdl_pad_touched(pads[pick].gc)" in pad, "the pad thread does not feed the custom gyro")
    recalibrate_checks(api, replay, header, menu, pad)


def recalibrate_checks(api, replay, header, menu, pad):
    """The Recalibrate gyro row (#974): a press counted by the menu, seen by the pad thread as a change of the count, starts
    the filter's learned bias over in its quick learning; what happens is said back to the row"""
    check("enum { HOS_OPT_GYRO_RECALIBRATE = 88, HOS_OPT_GYRO_CALIBRATION };" in api, "the Recalibrate gyro ids moved")
    check("if (id == HOS_OPT_GYRO_RECALIBRATE) return opts.gyro_recalibrate;" in replay, "the host cannot see the presses")
    check("int gyro_recalibrate = 0;" in header and "int gyro_calibration = 0;" in header, "the row's state starts somewhere else")
    recal = menu[menu.find('.key = "recalibrate_gyro"'):]
    recal = recal[:recal.find("}, menu::order(")]
    check(recal != "" and ".kind = menu::Kind::Action," in recal and ".value" not in recal,
          "no Recalibrate gyro row, or it holds a value")
    check(menu.find('.key = "recalibrate_gyro"') < menu.find('.key = "motion_style"') and ".shown" not in recal,
          "Recalibrate gyro is among the Custom rows (hidden with Original, where it applies too)")
    check(".on_activate = [] { opts.gyro_recalibrate++, opts.gyro_calibration = 1; }," in recal,
          "a press of the row is not counted")
    setter = menu[menu.index("void menu_option_set(int id, int value) {"):]
    check(setter.index("if (id == HOS_OPT_GYRO_CALIBRATION) {") < setter.index("\n}\n"), "the host's word is not shown on the row")
    check("gyro_recalibrate=" not in menu and "gyro_calibration=" not in menu, "the row's state is kept in the options file")
    # (the reset after a new pad's filter is made, which sets learned_t from that pad's saved bias, so the press wins)
    fresh = pad.find('hos_log("hid: motion controls from')
    reset = pad.find("motion.learned_t = 0, motion.still_t = 0, pads[pick].has_bias = 0, recalibrating = 1;")
    check(0 <= fresh < reset, "the press's reset is not after the new pad's filter")
    check("if (recal && !read) recalibrating = 0, rx_option_set(HOS_OPT_GYRO_CALIBRATION, 3);" in pad,
          "a press with no motion pad is not said")
    check("if (recalibrating && motion.learned_t >= 2) {" in pad and "rx_option_set(HOS_OPT_GYRO_CALIBRATION, 2);" in pad,
          "the row is not told when the bias is learned again")
    motion = (ROOT / "host/hos_motion.h").read_text(encoding="utf-8")
    check("(m->learned_t < 2 ? 0.25f : 3.0f)" in motion, "the filter's quick learning, which a press restarts, changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    process_flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0

    def run(command):
        result = subprocess.run(command, creationflags=process_flags, capture_output=True,
                                text=True, encoding="utf-8", errors="replace")
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        check(result.returncode == 0, " ".join(command[:1]) + " failed")
        return result.returncode == 0

    temporary = tempfile.TemporaryDirectory(prefix="gyro-aim-")
    folder = Path(temporary.name).resolve()
    try:
        executable = folder / "fixture.exe"
        if run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I" + str(ROOT / "host"),
                str(ROOT / "tests/gyro_aim_test.c"), "-o", str(executable), "-lm"]):
            run([str(executable)])
    finally:
        temporary.cleanup()
    patch_checks()
    wiring_checks()
    if failures:
        print("%d check(s) failed" % len(failures))
        sys.exit(1)
    print("gyro aim: maths, hooks and Motion rows as expected")


if __name__ == "__main__":
    main()
