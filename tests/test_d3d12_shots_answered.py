"""The Direct3D 12 back end's shots (gpu/d3d12/d3d_present.cpp present, shot, shots_take): a shot asked for is answered at
the first present after the one it names that shows a texture of the game's, written when that present has a picture to
copy, and as not written when it has none; only a present of no texture at all leaves it for the next picture.

The control bridge's shots and F9's marks wait in a queue of 16 that the present takes them from (shots_take). The present
took them only when it had a picture it could copy (a colour texture of one sample, in one of the four formats a swapchain
takes as it is): while the game presented a depth or multisampled texture, or a format without a swapchain's (the window
shows black), no shot was answered. The bridge's request timed out instead of failing, and with 16 waiting shot() refused
every new one; the Vulkan back end blits any format into its shots, so it answers them.
  - present's statement that hands the due shots on (std::function<void()> after = ...), shot, the Shot struct and what the
    statement calls of this file's own are cut out of the source and run here, shots_take standing in for the copy (it
    answers the shots it takes as written once the GPU is past the present);
  - 30 presents of a depth texture, a shot asked before each: each is answered at the present after it asks, not written,
    and shot() takes every one; likewise a multisampled texture, an R11G11B10 texture (no swapchain format) and a texture
    of a format that has no render target here;
  - a shot asked for a later present is not answered by an earlier one without a picture;
  - presents of no texture leave a shot waiting, and the first present with a picture writes it (the Vulkan back end's
    rule: a present with no image takes no shot);
  - presents with a picture write the shots asked for them.

    python -I -B tests/test_d3d12_shots_answered.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"
AFTER = "std::function<void()> after = "
SHOT = "int shot(const char* path, int64_t after, void (*done)(void* ctx, int64_t present, int ok), void* ctx) {"
# (the fix's own: a present's shots when it has no picture; cut when the source has it)
UNWRITTEN = "std::function<void()> shots_unwritten("

HARNESS = r"""
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <vector>

// ---- stand-ins: what the cuts read of the back end
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_R11G11B10_FLOAT = 26,
                   DXGI_FORMAT_D32_FLOAT = 40 };
struct nvn_texdesc { int format, samples; uint32_t width, height; };
struct nvn_tex { nvn_texdesc d; uint64_t gpu; };
struct Target { nvn_texdesc d; DXGI_FORMAT format; bool depth; };
struct ID3D12Resource;
namespace mkwvk { struct PresentSourceRect { uint32_t x, y, w, h; }; }
std::mutex replay_mu;
std::atomic<int64_t> presents{0};
static void logf(const char* f, ...) {
    va_list a;
    va_start(a, f);
    std::vprintf(f, a);
    va_end(a);
    std::printf("\n");
}

@@SHOT_STRUCT@@;
std::deque<Shot> shots;   // (replay_mu)

// (the copy's stand-in, as shots_take takes the shots: those asked before this present, written once the GPU is past it)
std::function<void()> shots_take(Target*, const mkwvk::PresentSourceRect&, int64_t number, ID3D12Resource*) {
    std::vector<Shot> taking;
    while (!shots.empty() && shots.front().after < number) taking.push_back(shots.front()), shots.pop_front();
    if (taking.empty()) return nullptr;
    return [taking, number] {
        for (const Shot& s : taking) s.done(s.ctx, number, 1);
    };
}

@@UNWRITTEN@@

@@SHOT@@

// ---- the present's shots, as present() hands them on: its statement cut out of the source
std::vector<std::function<void()>> gpu_after;   // (what retire_add runs once the GPU is past the present)
static void present_shots(const nvn_tex* t, Target* src, bool picture) {
    std::lock_guard<std::mutex> lk(replay_mu);
    const int64_t number = presents.load() + 1;
    const mkwvk::PresentSourceRect r{0, 0, picture ? 64u : 0u, picture ? 64u : 0u};
    ID3D12Resource* drawn_over = nullptr;
    (void)t, (void)src, (void)r, (void)drawn_over;
    @@AFTER@@;
    if (after) gpu_after.push_back(std::move(after));
    presents.store(number);
}
static void gpu_done() {
    for (auto& f : gpu_after) f();
    gpu_after.clear();
}

struct Answer { bool done = false; int64_t present = -1; int ok = -1; };
static std::map<int, Answer> answers;
static void done_cb(void* ctx, int64_t present, int ok) {
    Answer& a = answers[(int)(intptr_t)ctx];
    a.done = true, a.present = present, a.ok = ok;
}
static int next_token;
static int ask(int64_t after) {
    const int token = ++next_token;
    return shot("shot.png", after, done_cb, (void*)(intptr_t)token) ? token : -token;
}

static int failures;
#define CHECK(c, ...) do { if (!(c)) { std::printf("FAIL: "); std::printf(__VA_ARGS__); std::printf("\n"); failures++; } } while (0)

// (a run of presents of one texture: every present asked for by a shot asked just before it)
static void without_picture(const char* what, nvn_tex* t, Target* src) {
    int refused = 0, unanswered = 0, written = 0, late = 0;
    for (int k = 0; k < 30; k++) {
        const int64_t before = presents.load();
        const int token = ask(-1);
        if (token < 0) {
            refused++;
            continue;
        }
        present_shots(t, src, false);
        gpu_done();
        const Answer& a = answers[token];
        if (!a.done) unanswered++;
        else if (a.ok) written++;
        else if (a.present != before + 1) late++;
    }
    CHECK(!refused, "%s: shot() refused %d of 30 shots (16 wait, none answered)", what, refused);
    CHECK(!unanswered, "%s: %d of 30 shots never answered while the game presents it (the bridge times out instead)", what,
          unanswered);
    CHECK(!written, "%s: %d shots written, with no picture to copy", what, written);
    CHECK(!late, "%s: %d shots answered at another present than the one after they asked", what, late);
    // (what still waits is answered by the next picture, so the next case starts with no shot waiting)
    nvn_tex colour{{0, 1, 64, 64}, 0x1000};
    Target picture{colour.d, DXGI_FORMAT_R8G8B8A8_UNORM, false};
    present_shots(&colour, &picture, true);
    gpu_done();
}

int main() {
    nvn_tex depth_t{{0, 1, 64, 64}, 0x1000};
    Target depth_x{depth_t.d, DXGI_FORMAT_D32_FLOAT, true};
    without_picture("a depth texture", &depth_t, &depth_x);
    nvn_tex ms_t{{0, 4, 64, 64}, 0x2000};
    Target ms_x{ms_t.d, DXGI_FORMAT_R8G8B8A8_UNORM, false};
    without_picture("a multisampled texture", &ms_t, &ms_x);
    nvn_tex rgb11_t{{0, 1, 64, 64}, 0x3000};
    Target rgb11_x{rgb11_t.d, DXGI_FORMAT_R11G11B10_FLOAT, false};
    without_picture("an R11G11B10 texture (no swapchain format)", &rgb11_t, &rgb11_x);
    nvn_tex odd_t{{0, 1, 64, 64}, 0x4000};
    without_picture("a texture with no render target of its format", &odd_t, nullptr);

    // (a shot for a later present: not answered by an earlier one without a picture)
    {
        const int64_t now = presents.load();
        const int token = ask(now + 3);
        present_shots(&depth_t, &depth_x, false);
        gpu_done();
        CHECK(!answers[token].done, "a shot for present %lld was answered by present %lld", (long long)(now + 4),
              (long long)(now + 1));
        for (int k = 0; k < 3; k++) present_shots(&depth_t, &depth_x, false), gpu_done();
        CHECK(answers[token].done && !answers[token].ok && answers[token].present == now + 4,
              "a shot for a later present without a picture: not answered at it, as not written");
    }
    // (presents of no texture: the shot waits for the next picture, which writes it)
    {
        const int token = ask(-1);
        for (int k = 0; k < 5; k++) present_shots(nullptr, nullptr, false), gpu_done();
        CHECK(!answers[token].done, "a shot was answered by a present of no texture (the next picture writes it)");
        nvn_tex colour{{0, 1, 64, 64}, 0x5000};
        Target picture{colour.d, DXGI_FORMAT_R8G8B8A8_UNORM, false};
        const int64_t at = presents.load() + 1;
        present_shots(&colour, &picture, true);
        gpu_done();
        CHECK(answers[token].done && answers[token].ok == 1 && answers[token].present == at,
              "a shot waiting through presents of no texture is not written by the next picture");
    }
    // (presents with a picture write theirs)
    {
        nvn_tex colour{{0, 1, 64, 64}, 0x6000};
        Target picture{colour.d, DXGI_FORMAT_R8G8B8A8_UNORM, false};
        int wrong = 0;
        for (int k = 0; k < 20; k++) {
            const int token = ask(-1);
            present_shots(&colour, &picture, true);
            gpu_done();
            if (!answers[token].done || answers[token].ok != 1) wrong++;
        }
        CHECK(!wrong, "%d of 20 shots of presents with a picture not written", wrong);
    }
    std::printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


def run(command):
    print("+", " ".join(str(c) for c in command), flush=True)
    return subprocess.run(command, timeout=600).returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = PRESENT.read_text(encoding="utf-8")
    code = HARNESS
    for k, v in (("@@SHOT_STRUCT@@", block(src, "struct Shot {")), ("@@SHOT@@", block(src, SHOT)),
                 ("@@UNWRITTEN@@", block(src, UNWRITTEN) if UNWRITTEN in src else ""),
                 ("@@AFTER@@", between(src, AFTER, ";"))):
        code = code.replace(k, v)
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-shots-") as temporary:
        folder = Path(temporary)
        (folder / "shots.cpp").write_text(code, encoding="utf-8")
        exe = folder / "shots.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-format-security", str(folder / "shots.cpp"), "-o", str(exe)] + static):
            print("FAIL: present's shots do not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a shot asked while the game presents a texture with no picture to copy waits instead of being "
                  "answered")
            return 1
    print("PASS: each shot is answered at the first present after it that shows a texture, written when it has a picture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
