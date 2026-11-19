// (longshot, #712) The player's Screenshot control, the parts that need no GPU and no window: which file a screenshot is written
// to, whether a gamepad press asks for one, and how long the toast that says it was written stays. gpu/vk/vk_menu.cpp
// screenshot_tick uses them; tests/test_screenshot_button.py compiles this header alone.
#pragma once
#include <cstdint>
#include <cstdio>
#include <string>

namespace mkwvk::screenshot {

/// <game folder>/screenshots/: the PNGs go here, beside logs/ and bug-reports/ (vk_paths.h game_sub_path)
inline constexpr const char* kFolder = "screenshots";

/// Longshot_2026-11-18_21-04-05.png, and Longshot_2026-11-18_21-04-05_2.png for the second in the same second. n counts from 1.
/// Sorted by name the files are in the order they were taken, whatever the locale
inline std::string file_name(int year, int month, int day, int hour, int minute, int second, int n) {
    char b[64];
    if (n <= 1)
        snprintf(b, sizeof b, "Longshot_%04d-%02d-%02d_%02d-%02d-%02d.png", year, month, day, hour, minute, second);
    else
        snprintf(b, sizeof b, "Longshot_%04d-%02d-%02d_%02d-%02d-%02d_%d.png", year, month, day, hour, minute, second, n);
    return b;
}

/// The first name that exists(name) does not say is taken, so a screenshot never replaces another; "" when 999 are (no file is
/// written then)
template <class Exists>
std::string free_name(int year, int month, int day, int hour, int minute, int second, Exists&& exists) {
    for (int n = 1; n <= 999; n++) {
        std::string name = file_name(year, month, day, hour, minute, second, n);
        if (!exists(name)) return name;
    }
    return "";
}

/// Whether a gamepad press asks for a screenshot: pad_press (the inputs that went down since the last tick, 1 << HOS_PAD_*) holds
/// one of the two inputs the control is bound to (-1: none, as host->binding answers). Held down, it asks once
inline bool pad_asked(uint32_t pad_press, int input0, int input1) {
    for (int input : {input0, input1})
        if (input >= 0 && input < 31 && (pad_press >> input & 1)) return true;
    return false;
}

/// Whether a screenshot can be taken now. Not while a binding waits for its key or button (the press is the new binding), while a
/// text is being edited, nor before the game's first frame (there is no picture yet), nor while the last one is still being
/// written (one at a time: a held key or a mashed button makes one picture, not a queue of them)
inline bool may_take(bool listening, bool editing, bool game_running, bool one_in_flight) {
    return !listening && !editing && game_running && !one_in_flight;
}

/// The toast's time on screen after the file is written or has failed, in nanoseconds, and how long its last part fades
inline constexpr int64_t kToastNs = 4'000'000'000LL, kToastFadeNs = 500'000'000LL;

/// The toast's opacity (0 to 1) at now, when it ends at until: 1 until the last fade, then down to 0; 0 once over
inline float toast_alpha(int64_t now, int64_t until) {
    if (now >= until) return 0.0f;
    const int64_t left = until - now;
    return left >= kToastFadeNs ? 1.0f : (float)left / (float)kToastFadeNs;
}

}  // namespace mkwvk::screenshot
