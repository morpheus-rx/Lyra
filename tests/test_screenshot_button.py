"""The Screenshot control (#712): a key and a gamepad input take a PNG of the game's picture into <game folder>/screenshots/.

Four parts, none of them needing a GPU, a window or the game:

* gpu/vk/screenshot_file.h compiled alone: the file name (Longshot_<date>_<time>.png, _2 for a second in the same second), a
  name that never replaces a file, the gamepad press, when a screenshot may be taken, the toast's fade.
* host/nn_hid.c's binding table compiled alone: Screenshot starts on F12 and the Capture button (SDL's MISC1) and on neither
  while Steam runs the game (Steam takes both for its own screenshots), a gamepad input is one of Screenshot's or of a
  Switch button's and trades places on a change, it reaches the game as no button, a mouse button is refused, a key is one
  control's, and an options file from before the control that gave F12 to another control leaves it without a key.
* vk_menu.cpp's screenshot_tick and its toast compiled against stubs: a bound key or button asks for one picture at the
  picture's own size (shot_ask_native), not while a binding waits for its input, a field has the keyboard or before the first
  frame, one at a time, and the toast says what was written or why not.
* The wiring read from the source: both bind_names copies, the Controls page row, the MISC1 input of host/pad_sdl.c, the
  renderer's version, and the docs.

python -I -B tests/test_screenshot_button.py   (needs a C and a C++ compiler)
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import between, block  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SOURCE = lambda name: (ROOT / name).read_text(encoding="utf-8")  # noqa: E731

HEADER_FIXTURE = r"""
#include <cstdio>
#include <cstdlib>
#include <set>
#include <string>
#include "gpu/vk/screenshot_file.h"
namespace sc = mkwvk::screenshot;
static int fails;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)
int main() {
    CHECK(sc::file_name(2026, 11, 18, 21, 4, 5, 1) == "Longshot_2026-11-18_21-04-05.png");
    CHECK(sc::file_name(2026, 1, 2, 3, 4, 5, 0) == "Longshot_2026-01-02_03-04-05.png");   // (n counts from 1)
    CHECK(sc::file_name(2026, 11, 18, 21, 4, 5, 2) == "Longshot_2026-11-18_21-04-05_2.png");
    CHECK(sc::file_name(2026, 11, 18, 21, 4, 5, 12) == "Longshot_2026-11-18_21-04-05_12.png");
    // sorted by name they are in the order they were taken
    CHECK(sc::file_name(2026, 11, 18, 9, 59, 59, 1) < sc::file_name(2026, 11, 18, 10, 0, 0, 1));
    // a name that is taken is never used
    std::set<std::string> taken;
    auto exists = [&](const std::string& n) { return taken.count(n) != 0; };
    CHECK(sc::free_name(2026, 11, 18, 21, 4, 5, exists) == "Longshot_2026-11-18_21-04-05.png");
    taken.insert("Longshot_2026-11-18_21-04-05.png");
    CHECK(sc::free_name(2026, 11, 18, 21, 4, 5, exists) == "Longshot_2026-11-18_21-04-05_2.png");
    taken.insert("Longshot_2026-11-18_21-04-05_2.png");
    CHECK(sc::free_name(2026, 11, 18, 21, 4, 5, exists) == "Longshot_2026-11-18_21-04-05_3.png");
    CHECK(sc::free_name(2026, 11, 18, 21, 4, 6, exists) == "Longshot_2026-11-18_21-04-06.png");
    CHECK(sc::free_name(2026, 11, 18, 21, 4, 5, [](const std::string&) { return true; }).empty());   // (999 taken: none written)
    // a gamepad press: either slot, none (-1) never, a held input is no press
    CHECK(sc::pad_asked(1u << 21, 21, -1) && sc::pad_asked(1u << 21, -1, 21) && sc::pad_asked(1u << 3, 5, 3));
    CHECK(!sc::pad_asked(1u << 21, -1, -1) && !sc::pad_asked(0, 21, 21) && !sc::pad_asked(1u << 20, 21, 5));
    CHECK(!sc::pad_asked(0xFFFFFFFFu, 31, 99));   // (the touchpad's bit is the menu's; past 30 is no input)
    // when
    CHECK(sc::may_take(false, false, true, false));
    CHECK(!sc::may_take(true, false, true, false) && !sc::may_take(false, true, true, false));
    CHECK(!sc::may_take(false, false, false, false) && !sc::may_take(false, false, true, true));
    // the toast
    CHECK(sc::toast_alpha(0, 4'000'000'000LL) == 1.0f && sc::toast_alpha(3'500'000'000LL, 4'000'000'000LL) == 1.0f);
    CHECK(sc::toast_alpha(3'750'000'000LL, 4'000'000'000LL) > 0.49f && sc::toast_alpha(3'750'000'000LL, 4'000'000'000LL) < 0.51f);
    CHECK(sc::toast_alpha(4'000'000'000LL, 4'000'000'000LL) == 0.0f && sc::toast_alpha(5'000'000'000LL, 4'000'000'000LL) == 0.0f);
    if (!fails) std::printf("PASS\n");
    return fails != 0;
}
"""

BIND_PRELUDE = r"""
#define _CRT_SECURE_NO_WARNINGS
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "vk_api.h"
#include "../../host/hold_toggle.h"
typedef long LONG;
typedef unsigned long DWORD;
typedef int SRWLOCK;
#define SRWLOCK_INIT 0
static void AcquireSRWLockExclusive(SRWLOCK *p) { (void)p; }
static void ReleaseSRWLockExclusive(SRWLOCK *p) { (void)p; }
static void AcquireSRWLockShared(SRWLOCK *p) { (void)p; }
static void ReleaseSRWLockShared(SRWLOCK *p) { (void)p; }
#define VK_LBUTTON 0x01
#define VK_RBUTTON 0x02
#define VK_MBUTTON 0x04
#define VK_XBUTTON1 0x05
#define VK_XBUTTON2 0x06
#define VK_TAB 0x09
#define VK_RETURN 0x0D
#define VK_SHIFT 0x10
#define VK_CONTROL 0x11
#define VK_CAPITAL 0x14
#define VK_SPACE 0x20
#define VK_LEFT 0x25
#define VK_UP 0x26
#define VK_RIGHT 0x27
#define VK_DOWN 0x28
#define VK_F11 0x7A
#define VK_F12 0x7B
static LONG InterlockedExchange(volatile LONG *p, LONG v) { LONG o = *p; *p = v; return o; }
static LONG InterlockedCompareExchange(volatile LONG *p, LONG v, LONG c) { LONG o = *p; if (o == c) *p = v; return o; }
static void Sleep(int ms) { (void)ms; }
static void hos_log(const char *f, ...) { (void)f; }
static const char *ini_dir;
static const char *hos_options_file(void) {
    static char p[600];
    snprintf(p, sizeof p, "%s/longshot_options.ini", ini_dir);
    return p;
}
"""

BIND_MAIN = r"""
static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)
#define KEY(b, s) hos_binding(HOS_BIND_KEY, (b), (s))
#define PAD(b, s) hos_binding(HOS_BIND_PAD, (b), (s))
int main(int argc, char **argv) {
    ini_dir = argv[1];
    const char *which = argv[2];
    if (!strcmp(which, "defaults")) {
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == VK_F12 && KEY(HOS_KEY_SCREENSHOT, 1) == 0);
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_MISC1 && PAD(HOS_KEY_SCREENSHOT, 1) == -1);
        /* the Capture button reaches the game as no button, whatever is bound to what: every Switch button is another input */
        CHECK(bound_pad_buttons(1ULL << HOS_PAD_MISC1) == 0);
        for (int b = 0; b < HOS_SW_N; b++)
            for (int s = 0; s < 2; s++) CHECK(PAD(b, s) != HOS_PAD_MISC1);
        /* F12 is no Switch button's key either */
        for (int b = 0; b < HOS_KEY_N; b++)
            for (int s = 0; s < 2; s++) CHECK(b == HOS_KEY_SCREENSHOT || KEY(b, s) != VK_F12);
        /* Steam takes both for its own screenshots: Reset to defaults under it leaves Screenshot with neither */
        setenv("SteamGameId", "12345", 1);
        hos_bind(HOS_BIND_PAD, -1, 0, 0);
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == 0 && PAD(HOS_KEY_SCREENSHOT, 0) == -1);
        CHECK(KEY(HOS_KEY_WALK, 0) == VK_CAPITAL && PAD(HOS_SW_A, 0) == HOS_PAD_EAST);   /* (only Screenshot's) */
        unsetenv("SteamGameId");
        setenv("SteamAppId", "480", 1);
        hos_bind(HOS_BIND_PAD, -1, 0, 0);
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == 0 && PAD(HOS_KEY_SCREENSHOT, 0) == -1);
        unsetenv("SteamAppId");
        hos_bind(HOS_BIND_PAD, -1, 0, 0);
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == VK_F12 && PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_MISC1);
    } else if (!strcmp(which, "pads")) {
        /* a Switch button takes Capture: Screenshot, which had only it, is left without (it may be), the button has it */
        hos_bind(HOS_BIND_PAD, HOS_SW_A, 1, HOS_PAD_MISC1);
        CHECK(PAD(HOS_SW_A, 1) == HOS_PAD_MISC1 && PAD(HOS_KEY_SCREENSHOT, 0) == -1 && PAD(HOS_KEY_SCREENSHOT, 1) == -1);
        CHECK(bound_pad_buttons(1ULL << HOS_PAD_MISC1) == 1ULL << HOS_SW_A);   /* (so it presses A, and nothing takes a picture) */
        /* Screenshot takes the input of a Switch button that has another: the button keeps its other one */
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 0, HOS_PAD_MISC1);   /* (taken back from A's second input: A has its own) */
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_MISC1 && PAD(HOS_SW_A, 0) == HOS_PAD_EAST);
        CHECK(PAD(HOS_SW_A, 1) == -1);   /* (the second input is empty again, no button took its place) */
        CHECK(bound_pad_buttons(1ULL << HOS_PAD_MISC1) == 0);
        /* a Switch button's only input into Screenshot's first slot: they trade places */
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 0, HOS_PAD_NORTH);   /* (X's only input) */
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_NORTH && PAD(HOS_SW_X, 0) == HOS_PAD_MISC1);
        CHECK(bound_pad_buttons(1ULL << HOS_PAD_NORTH) == 0 && bound_pad_buttons(1ULL << HOS_PAD_MISC1) == 1ULL << HOS_SW_X);
        /* into its empty second slot it would leave the button with none: refused, as it is between the buttons */
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 1, HOS_PAD_SOUTH);   /* (B's only input) */
        CHECK(PAD(HOS_KEY_SCREENSHOT, 1) == -1 && PAD(HOS_SW_B, 0) == HOS_PAD_SOUTH);
        /* an input nobody has is simply taken, and cleared with -1 */
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 1, HOS_PAD_RPADDLE1);
        CHECK(PAD(HOS_KEY_SCREENSHOT, 1) == HOS_PAD_RPADDLE1);
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 0, -1);
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == -1);
        /* the ocarina's note rows share their input, with Screenshot as with the buttons */
        hos_bind(HOS_BIND_PAD, HOS_KEY_OC_NOTE_L, 0, HOS_PAD_RPADDLE1);
        CHECK(PAD(HOS_KEY_OC_NOTE_L, 0) == HOS_PAD_RPADDLE1 && PAD(HOS_KEY_SCREENSHOT, 1) == HOS_PAD_RPADDLE1);
        /* only the inputs there are: not the touchpad's bit, not one past */
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 0, HOS_PAD_N);
        hos_bind(HOS_BIND_PAD, HOS_KEY_SCREENSHOT, 0, 31);
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == -1);
        /* the movement and camera rows and Walk still take no gamepad input */
        hos_bind(HOS_BIND_PAD, HOS_KEY_WALK, 0, HOS_PAD_MISC1);
        CHECK(PAD(HOS_KEY_WALK, 0) == -1);
    } else if (!strcmp(which, "keys")) {
        hos_bind(HOS_BIND_KEY, HOS_KEY_SCREENSHOT, 0, VK_F11);
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == VK_F11);
        /* a mouse button is no screenshot: nobody would see it */
        for (int vk = VK_LBUTTON; vk <= VK_XBUTTON2; vk++) {
            if (vk == 3) continue;
            hos_bind(HOS_BIND_KEY, HOS_KEY_SCREENSHOT, 1, vk);
            CHECK(KEY(HOS_KEY_SCREENSHOT, 1) == 0);
        }
        /* a key is one control's: Screenshot takes E from A, and F11 goes to Walk, leaving Screenshot without */
        hos_bind(HOS_BIND_KEY, HOS_KEY_SCREENSHOT, 1, 'E');
        CHECK(KEY(HOS_KEY_SCREENSHOT, 1) == 'E' && KEY(HOS_SW_A, 0) == 0);
        hos_bind(HOS_BIND_KEY, HOS_KEY_WALK, 0, VK_F11);
        CHECK(KEY(HOS_KEY_WALK, 0) == VK_F11 && KEY(HOS_KEY_SCREENSHOT, 0) == 0);
    } else if (!strcmp(which, "file_f12_taken")) {   /* key_x=123 (F12), no key_screenshot line */
        CHECK(KEY(HOS_SW_X, 0) == VK_F12);
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == 0 && PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_MISC1);
    } else if (!strcmp(which, "file_none")) {   /* a file from before the control that leaves F12 alone */
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == VK_F12 && PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_MISC1);
        CHECK(KEY(HOS_SW_X, 0) == 'Z');
    } else if (!strcmp(which, "file_saved")) {   /* key_screenshot=122,69 and pad_screenshot=17,5 */
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == VK_F11 && KEY(HOS_KEY_SCREENSHOT, 1) == 69);
        CHECK(PAD(HOS_KEY_SCREENSHOT, 0) == HOS_PAD_RPADDLE1 && PAD(HOS_KEY_SCREENSHOT, 1) == HOS_PAD_GUIDE);
    } else if (!strcmp(which, "file_cleared")) {   /* key_screenshot=0,0 and pad_screenshot=-1: the player took both away */
        CHECK(KEY(HOS_KEY_SCREENSHOT, 0) == 0 && PAD(HOS_KEY_SCREENSHOT, 0) == -1);
    } else {
        return 2;
    }
    if (!fails) printf("PASS\n");
    return fails != 0;
}
"""

TICK_FIXTURE = r"""
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <mutex>
#include <string>
#include <vector>
#define _Static_assert static_assert   // (vk_api.h is C: its includes' asserts)
#include "gpu/vk/vk_api.h"
#include "gpu/vk/screenshot_file.h"
#define INVALID_FILE_ATTRIBUTES 0xFFFFFFFFu
static int fails;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)
static int64_t clock_ns = 1000;
static int64_t prof_now() { return clock_ns; }
static std::vector<std::string> logs;
static void logf(const char* f, const char* a) { char b[600]; std::snprintf(b, sizeof b, f, a); logs.push_back(b); }
static int exists_mode = 0;
static unsigned GetFileAttributesA(const char* p) {   // (mode 1: the file of this second is there already: two underscores, none for _2)
    int underscores = 0;
    for (; *p; p++) underscores += *p == '_';
    return exists_mode == 1 && underscores == 2 ? 0 : INVALID_FILE_ATTRIBUTES;
}
static std::string game_sub_path(const char* sub, const char* name) { return std::string("GAME/") + sub + "/" + name; }
static int down[256];
static short GetAsyncKeyState(int vk) { return down[vk & 255] ? (short)0x8000 : 0; }
static int listening = 0;
static void* editing = nullptr;
static std::atomic<bool> startup_on{false};
static std::string asked_path;
static void (*asked_done)(void*, int64_t, int) = nullptr;
static void* asked_ctx = nullptr;
static int asks = 0, accept_ask = 1;
static int shot_ask_native(const char* path, void (*done)(void*, int64_t, int), void* ctx) {
    asks++;
    if (!accept_ask) return 0;
    asked_path = path, asked_done = done, asked_ctx = ctx;
    return 1;
}
static int keys_queued[256];
static int take_key_press(int vk) { int r = keys_queued[vk & 255]; keys_queued[vk & 255] = 0; return r; }
static int binding_key[2] = {0x7B, 0}, binding_pad[2] = {21, -1};
static int binding(int set, int button, int slot) {
    CHECK(button == HOS_KEY_SCREENSHOT);
    return set == HOS_BIND_PAD ? binding_pad[slot] : binding_key[slot];
}
static MkwVkHost host_value;
static MkwVkHost* host = &host_value;
namespace mkwvk {
@@CUT@@
}
using namespace mkwvk;
static void finish(int ok) { asked_done(asked_ctx, 7, ok); asked_done = nullptr; }
static bool toast_text_is(const char* s) { std::lock_guard lk(shot_toast.mu); return !std::strcmp(shot_toast.text, s); }
int main() {
    host_value.version = MKWVK_API_VERSION;
    host_value.binding = binding;
    host_value.take_key_press = take_key_press;
    // nothing pressed: nothing asked
    screenshot_tick(true, 0);
    CHECK(asks == 0 && !shot_toast_visible(clock_ns));
    // F12 pressed in the window: one picture of the game's own size, in the game folder's screenshots/
    keys_queued[0x7B] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 1 && asked_path.rfind("GAME/screenshots/Longshot_", 0) == 0 && asked_path.size() > 4 &&
          asked_path.compare(asked_path.size() - 4, 4, ".png") == 0);
    CHECK(!shot_toast_visible(clock_ns));   // (nothing to say until it is written)
    // another press while the first is being written makes no second picture
    keys_queued[0x7B] = 1;
    screenshot_tick(true, 0);
    screenshot_tick(true, 1u << 21);
    CHECK(asks == 1);
    finish(1);
    CHECK(shot_toast_visible(clock_ns) && shot_toast.ok);
    CHECK(toast_text_is(asked_path.substr(std::strlen("GAME/screenshots/")).c_str()));
    CHECK(shot_toast_visible(clock_ns + mkwvk::screenshot::kToastNs - 1) && !shot_toast_visible(clock_ns + mkwvk::screenshot::kToastNs));
    // the gamepad's input asks as well, once per press (the menu hands this the inputs that went down since the last tick)
    screenshot_tick(true, 1u << 21);
    CHECK(asks == 2);
    finish(0);   // (the file could not be written)
    CHECK(!shot_toast.ok && toast_text_is("Screenshot not saved (see the log)") && shot_toast_visible(clock_ns));
    screenshot_tick(true, 1u << 3);   // (some other input)
    CHECK(asks == 2);
    // not while a binding waits for its key or button, a field has the keyboard, or before the first frame; the press is used up
    listening = 2, keys_queued[0x7B] = 1;
    screenshot_tick(true, 0);
    listening = 0;
    screenshot_tick(true, 0);
    CHECK(asks == 2);   // (the queued press went with the tick: it does not make a picture later)
    editing = &fails, keys_queued[0x7B] = 1;
    screenshot_tick(true, 0);
    editing = nullptr;
    startup_on = true, keys_queued[0x7B] = 1;
    screenshot_tick(true, 0);
    startup_on = false;
    CHECK(asks == 2);
    // the window is behind another one: the key is not ours (the gamepad's inputs are 0 then, the menu reads none)
    keys_queued[0x7B] = 1;
    screenshot_tick(false, 0);
    CHECK(asks == 2);
    // an unbound control asks for nothing
    binding_key[0] = 0, binding_pad[0] = -1;
    keys_queued[0x7B] = 1;
    screenshot_tick(true, 1u << 21);
    CHECK(asks == 2);
    binding_key[0] = 0x7A, binding_pad[0] = 21, binding_key[1] = 'P';
    keys_queued['P'] = 1;   // (the press that chose 'P' on the Controls page: not a picture)
    screenshot_tick(true, 0);
    CHECK(asks == 2);
    keys_queued['P'] = 1;   // (the next press of it is)
    screenshot_tick(true, 0);
    CHECK(asks == 3);   // (the second key)
    finish(1);
    // a second in the same second: the name of the first is taken, the next one is _2
    exists_mode = 1;
    keys_queued['P'] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 4 && asked_path.find("_2.png") != std::string::npos);
    exists_mode = 0;
    finish(1);
    // the renderer will not take it (too many waiting): the toast says so, and the next press is free to try
    accept_ask = 0, keys_queued['P'] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 5 && toast_text_is("Screenshot not saved (busy)") && !shot_toast.ok);
    accept_ask = 1, keys_queued['P'] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 6);
    finish(1);
    // an old host (version 34) has no such control: nothing is asked
    host_value.version = 34, keys_queued['P'] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 6);
    // the keys on a host that queues no presses (Linux): the key's going down, once
    host_value.version = MKWVK_API_VERSION, host_value.take_key_press = nullptr;
    binding_key[1] = 'O', down['O'] = 1;   // (bound while it is down: held, no picture)
    screenshot_tick(true, 0);
    CHECK(asks == 6);
    down['O'] = 0, binding_key[1] = 'P';
    screenshot_tick(true, 0);
    down['P'] = 1;
    screenshot_tick(true, 0);
    screenshot_tick(true, 0);
    CHECK(asks == 7);
    down['P'] = 0;
    screenshot_tick(true, 0);
    finish(1);
    down['P'] = 1;
    screenshot_tick(true, 0);
    CHECK(asks == 8);
    if (!fails) std::printf("PASS\n");
    return fails != 0;
}
"""


def run(cmd, **kw):
    return subprocess.run(cmd, text=True, capture_output=True, timeout=120, **kw)


class ScreenshotButtonTests(unittest.TestCase):
    def test_file_name_and_rules(self):
        cxx = shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            self.skipTest("no C++ compiler")
        with tempfile.TemporaryDirectory(prefix="longshot-shot-file-") as tmp:
            src = Path(tmp) / "f.cpp"
            src.write_text(HEADER_FIXTURE, encoding="utf-8")
            exe = Path(tmp) / "f"
            build = run([cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(src), "-o", str(exe)])
            self.assertEqual(build.returncode, 0, build.stderr)
            out = run([str(exe)])
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_bindings(self):
        cc = shutil.which("gcc") or shutil.which("clang")
        if not cc:
            self.skipTest("no C compiler")
        hid = SOURCE("host/nn_hid.c")
        code = "\n".join([
            between(hid, "static const char *const bind_names[HOS_KEY_N]", "\nvoid hos_bind(int set, int button, int slot, int code) {"),
            block(hid, "\nvoid hos_bind(int set, int button, int slot, int code) {"),
            block(hid, "static uint64_t hud_pad_mask("),
            block(hid, "static uint64_t bound_pad_buttons("),
        ])
        with tempfile.TemporaryDirectory(prefix="longshot-shot-bind-") as tmp:
            tmp = Path(tmp)
            (tmp / "t.c").write_text(BIND_PRELUDE + code + BIND_MAIN, encoding="utf-8")
            exe = tmp / "t"
            build = run([cc, "-std=gnu11", "-Wall", "-Wno-unused-function", "-Wno-unused-variable", "-I", str(ROOT / "gpu" / "vk"),
                         "-I", str(ROOT / "gpu"), str(tmp / "t.c"), "-o", str(exe)])
            self.assertEqual(build.returncode, 0, build.stderr)
            files = {
                "defaults": None,
                "pads": None,
                "keys": None,
                "file_none": "key_x=90,0\n",
                "file_f12_taken": "key_x=123,0\n",
                "file_saved": "key_screenshot=122,69\npad_screenshot=17,5\n",
                "file_cleared": "key_screenshot=0,0\npad_screenshot=-1\n",
            }
            for case, ini in files.items():
                with self.subTest(case=case):
                    folder = tmp / case
                    folder.mkdir()
                    if ini is not None:
                        (folder / "longshot_options.ini").write_text(ini, encoding="utf-8")
                    out = run([str(exe), str(folder), case])
                    self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_tick(self):
        cxx = shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            self.skipTest("no C++ compiler")
        menu = SOURCE("gpu/vk/vk_menu.cpp")
        cut = between(menu, "struct ShotToast {", "void screenshot_tick(") + block(menu, "void screenshot_tick(")
        fixture = TICK_FIXTURE.replace("@@CUT@@", cut)
        with tempfile.TemporaryDirectory(prefix="longshot-shot-tick-") as tmp:
            src = Path(tmp) / "tick.cpp"
            src.write_text(fixture, encoding="utf-8")
            exe = Path(tmp) / "tick"
            build = run([cxx, "-std=c++20", "-Wall", "-Wextra", "-Wno-unused-function", "-I", str(ROOT), str(src), "-o", str(exe)])
            self.assertEqual(build.returncode, 0, build.stderr)
            out = run([str(exe)])
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_wiring(self):
        api = SOURCE("gpu/vk/vk_api.h")
        hid = SOURCE("host/nn_hid.c")
        menu = SOURCE("gpu/vk/vk_menu.cpp")
        pads = SOURCE("host/pad_sdl.c")
        replay = SOURCE("gpu/vk/vk_replay.cpp")
        internal = SOURCE("gpu/vk/vk_internal.h")
        # the interface: the control last, so the saved controls keep their places; the input last; the version bumped
        self.assertRegex(api, r"HOS_KEY_SPRINT,\s+HOS_KEY_SCREENSHOT, HOS_KEY_N \}")
        self.assertRegex(api, r"HOS_PAD_LPADDLE2,\s*HOS_PAD_MISC1,[^\n]*\n\s*HOS_PAD_N \}")
        self.assertGreaterEqual(int(re.search(r"#define MKWVK_API_VERSION (\d+)", api).group(1)), 46)
        # both copies of bind_names name it last (the file's pad_screenshot and key_screenshot lines)
        for source, marker in ((hid, "static const char *const bind_names[HOS_KEY_N]"),
                               (menu, "const char* const bind_names[HOS_KEY_N]")):
            names = re.search(r"\{(.*?)\};", source[source.index(marker):], re.S).group(1)
            listed = re.findall(r'"([a-z_]+)"', names)
            self.assertEqual(listed[-1], "screenshot", marker)
            self.assertEqual(len(listed), 33, marker)
        # the menu saves its pad line, lists its row, and names the input
        self.assertIn("|| i == HOS_KEY_SCREENSHOT) {", between(menu, "if (i < HOS_SW_N || (i >= HOS_KEY_OC_NOTE_L", "toggle_%s"))
        self.assertRegex(menu, r'\{HOS_KEY_SCREENSHOT, "Screenshot"\}')
        self.assertIn("p == HOS_PAD_MISC1", block(menu, "const char* pad_name("))
        self.assertIn('"Capture"', block(menu, "const char* pad_name("))
        # the trigger runs each present from menu_tick with the inputs that went down, and the toast is drawn after the rest
        tick = block(menu, "void menu_tick() {")
        self.assertIn("screenshot_tick(mine, pad_press);", tick)
        record = block(menu, "void menu_record(VkCommandBuffer")
        self.assertLess(record.index("draw_fps(c, open);"), record.index("draw_shot_toast(c);"))
        self.assertIn("!toast", record[: record.index("ui::begin")])
        # the picture is the game's own frame (never the menu or the toast), taken with the native size and never waited for
        self.assertIn("shot_ask_native(", block(menu, "void screenshot_tick("))
        self.assertIn("a.native ? own.w : kShotW", replay)
        self.assertIn("int shot_ask_native(", internal)
        self.assertNotIn("wait", block(replay, "void shot_ask_record(").replace("never waited for", ""))
        # the renderer asks an old host nothing it cannot answer
        self.assertIn("host->version < 35", block(menu, "void screenshot_tick("))
        # Capture is SDL's MISC1
        self.assertRegex(pads, r"hos_sdl_pad_button\(gc, BTN_MISC1\)\) sig \|= 1ULL << HOS_PAD_MISC1;")
        # Steam
        self.assertIn('getenv("SteamGameId")', hid)
        # the docs say where they go
        controls = SOURCE("docs/user/graphics-and-controls.md")
        self.assertIn("**Screenshots:**", controls)
        self.assertIn("`screenshots` folder", controls)

    def test_first_picture_is_not_made_on_the_render_thread(self):
        """The first press of a session made its image and 15 MB buffer inside do_present, under replay_mu: one frame of
        120-200 ms at 1440p (wait_render_ms, three runs of three, and the first version's build too). They are made on a thread
        of their own now, the ask waits in its queue for them, and the present that finds them ready takes the picture."""
        replay = SOURCE("gpu/vk/vk_replay.cpp")
        record = block(replay, "void shot_ask_record(")
        # (the control bridge's kind keeps its way: its asker waits for a file, and RX_VK_SHOT_W x RX_VK_SHOT_H is its own size)
        self.assertRegex(record, r"else if \(ready\) \{\s*ready = shot_ask_init\(")
        self.assertIn("nat_prepare(", record)
        prepare = block(replay, "bool nat_prepare(")
        self.assertIn("std::thread(", prepare)
        self.assertNotIn("create_", prepare[: prepare.index("std::thread(")])
        self.assertIn("shot_ask_make(", prepare[prepare.index("std::thread("):])
        self.assertNotIn("create_", record)
        # (their first use stalled the queue 130-180 ms too, thread or not: made and used once ahead, in the first presents,
        # and kept: nothing lets them go but a new size)
        self.assertIn("nat_warm(cmd, sw, sh, crop)", record)
        warm = block(replay, "void nat_warm(")
        self.assertIn("nat_prepare(", warm)
        self.assertIn("vkCmdClearColorImage(", warm)
        self.assertIn("vkCmdCopyImageToBuffer(", warm)
        self.assertNotIn("shot_ask_idle", replay)


if __name__ == "__main__":
    raise SystemExit(unittest.main(verbosity=1))
