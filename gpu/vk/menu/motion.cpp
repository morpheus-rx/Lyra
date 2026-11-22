// The Insert menu's motion controls (#1633): on the Controls tab, the row that opens the Motion page; on that page, the
// gyroscope's aiming, sensitivity, inversion and dead zone, Recalibrate gyro (host/pad_sdl.c) and custom gyro aiming
// (host/gyro_aim.c: Motion style and, while it is Custom, its own rows).
#include "menu_module.h"

#include <cstdio>
#include <string>

namespace mkwvk {

namespace {
MODULE_HINTS(hn_gyro, 0, "The sticks alone aim.",
             "Switch Pro controllers and pads in Switch mode, DualSense and DualShock 4. The value says whether the "
             "connected pad has a gyroscope.")
const char* tx_deadzone(int v) {
    static const char* t[] = {"Low", "Standard", "High"};
    return t[v < 0 ? 0 : v > 2 ? 2 : v];
}
const char* tx_gyro_aim(int v) { return v == 1 ? "Custom" : "Original"; }
const char* tx_gyro_space(int v) {
    static const char* t[] = {"Player space", "World space", "Local yaw", "Local roll", "Local yaw + roll", "Laser pointer"};
    return t[v < 0 ? 0 : v > 5 ? 5 : v];
}
const char* tx_gyro_scope(int v) { return v == 1 ? "When the game allows" : "Always"; }
const char* tx_tenths(int v) {   // (a value in tenths, as 1.5)
    static char s[32];
    snprintf(s, sizeof s, "%d.%d", v / 10, v % 10);
    return s;
}
/// The Recalibrate gyro row's cell: what host/pad_sdl.c last said of the press (HOS_OPT_GYRO_CALIBRATION, vk_menu.cpp
/// menu_option_set)
const char* gyro_calibration_cell() {
    static const char* const t[] = {"Start", "Set it down", "Done", "No motion controller"};
    const int v = opts.gyro_calibration;
    return t[v < 0 || v > 3 ? 0 : v];
}
bool custom_gyro() { return opts.gyro_aim == 1; }   // (the custom gyro's own rows show while Motion style is Custom)
} // namespace

MENU_MODULE(motion) {
    menu::tab("controls")
        .row({.key = "@Motion",
              .label = "Motion",
              .help = "Motion controls: aiming with the controller's gyroscope, its sensitivity and its inverts.",
              .kind = menu::Kind::Page,
              .opens = "motion"}, menu::before("@Controls").order(210));
    menu::page("motion")
        .row({.key = "motion_controls",
              .label = "Motion controls",
              .help = "Aims and looks with the controller's gyroscope where the game uses motion, as on the Switch. Works with Switch Pro "
                      "controllers and pads in Switch mode, DualSense and DualShock 4. Shown beside it: whether the connected pad has one.",
              .value = &opts.gyro,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .text = [](int v) { return std::string(motion_gyro_text(v)); },
              .hint = hn_gyro}, menu::order(10))
        .row({.key = "motion_sensitivity_x",
              .label = "Motion sensitivity X",
              .help = "How far the aim moves left and right for a given turn of the controller. 100% is the console's own.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_sens_x,
              .lo = 10, .hi = 600,
              .step = 10,
              .preset_exempt = true,
              .text = menu_text::percent}, menu::order(20))
        .row({.key = "motion_sensitivity_y",
              .label = "Motion sensitivity Y",
              .help = "How far the aim moves up and down for a given tilt of the controller. 100% is the console's own.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_sens_y,
              .lo = 10, .hi = 300,
              .step = 10,
              .preset_exempt = true,
              .text = menu_text::percent}, menu::order(30))
        .row({.key = "invert_motion_x",
              .label = "Invert motion X",
              .help = "Turns the motion aim's left and right around.",
              .kind = menu::Kind::Toggle,
              .value = &opts.gyro_inv_x,
              .lo = 0, .hi = 1,
              .preset_exempt = true}, menu::order(40))
        .row({.key = "invert_motion_y",
              .label = "Invert motion Y",
              .help = "Turns the motion aim's up and down around.",
              .kind = menu::Kind::Toggle,
              .value = &opts.gyro_inv_y,
              .lo = 0, .hi = 1,
              .preset_exempt = true}, menu::order(50))
        .row({.key = "motion_deadzone",
              .label = "Motion deadzone",
              .help = "How slow a turn counts as none, the console's three settings: Standard is its own. High steadies a pad that jitters "
                      "when held still; Low keeps the smallest movements. Original motion style only: Custom has its Gyro dead zone.",
              .value = &opts.gyro_deadzone,
              .lo = 0, .hi = 2,
              .preset_exempt = true,
              .shown = [] { return !custom_gyro(); },
              .text = [](int v) { return std::string(tx_deadzone(v)); }}, menu::order(60))
        // (host/pad_sdl.c sees the press count change at its next reading and says back how it goes: menu_option_set)
        .row({.key = "recalibrate_gyro",
              .label = "Recalibrate gyro",
              .help = "Learns the controller's gyro drift again, for when the aim creeps by itself. Press it, then set the controller "
                      "down on a flat surface for about three seconds. Longshot also learns the drift by itself whenever the "
                      "controller rests still.",
              .kind = menu::Kind::Action,
              .choices = {"Start", "Set it down", "Done", "No motion controller"},   // (the cell's widest)
              .text = [](int) { return std::string(gyro_calibration_cell()); },
              .on_activate = [] { opts.gyro_recalibrate++, opts.gyro_calibration = 1; },
              .verb = "Start"}, menu::order(70))
        // (custom gyro aiming, host/gyro_aim.c: the rows after Motion style show while it is Custom)
        .row({.key = "motion_style",
              .label = "Motion style",
              .help = "Original: the game's own gyro aiming. Custom: an alternative gyro that turns the camera like a mouse, with no "
                      "dead zone, for a much smoother result, in the gyro space of your choice.",
              .value = &opts.gyro_aim,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .text = [](int v) { return std::string(tx_gyro_aim(v)); }}, menu::order(80))
        .row({.key = "gyro_active",
              .label = "Gyro active",
              .help = "Custom: Always turns the camera with the gyro at all times. When the game allows turns it only while the game "
                      "aims an item, where the game's own gyro aiming would be on.",
              .value = &opts.gyro_aim_scope,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_gyro_scope(v)); }}, menu::order(90))
        .row({.key = "gyro_space",
              .label = "Gyro space",
              .help = "Custom: how turning the controller turns the camera. Player space works the same however the controller is "
                      "held. World space follows the real vertical exactly. Local yaw turns with the controller flat like a dial, "
                      "local roll by tilting it like a wheel, local yaw + roll with both. Laser pointer aims where the controller "
                      "points, with no dead zone or tightening.",
              .value = &opts.gyro_aim_space,
              .lo = 0, .hi = 5,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_gyro_space(v)); }}, menu::order(100))
        .row({.key = "horizontal_sensitivity",
              .label = "Horizontal sensitivity",
              .help = "Custom: degrees the camera turns left or right for each degree the controller turns. The game's camera "
                      "sensitivity options scale it as well.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_aim_sens_x,
              .lo = 1, .hi = 100,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_tenths(v)); }}, menu::order(110))
        .row({.key = "vertical_sensitivity",
              .label = "Vertical sensitivity",
              .help = "Custom: degrees the camera turns up or down for each degree the controller tilts. The game's camera "
                      "sensitivity options scale it as well.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_aim_sens_y,
              .lo = 1, .hi = 100,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_tenths(v)); }}, menu::order(120))
        .row({.key = "gyro_dead_zone",
              .label = "Gyro dead zone",
              .help = "Custom: ignores small, slow movements so the camera stays still while the controller is held still. 0 is off.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_aim_deadzone,
              .lo = 0, .hi = 100,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_tenths(v)); }}, menu::order(130))
        .row({.key = "gyro_tightening",
              .label = "Gyro tightening",
              .help = "Custom: softens very slow movements to smooth out hand shake, without slowing normal aiming. 0 is off.",
              .kind = menu::Kind::Slider,
              .value = &opts.gyro_aim_tighten,
              .lo = 0, .hi = 100,
              .preset_exempt = true,
              .shown = custom_gyro,
              .text = [](int v) { return std::string(tx_tenths(v)); }}, menu::order(140))
        .row({.key = "touchpad_pauses_gyro",
              .label = "Touchpad pauses gyro",
              .help = "Custom: touch the touchpad (DualSense, DualShock 4) to pause the gyro.",
              .kind = menu::Kind::Toggle,
              .value = &opts.gyro_aim_touch,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .shown = custom_gyro}, menu::order(150));
}

} // namespace mkwvk
