"""Intel XeSS's jitter on the Direct3D 12 back end (gpu/d3d12/d3d_temporal.cpp xess_jitter): the camera's jitter, which the
host makes for the render size it was last given (host/rx_backend.c hos_dlss_jitter_clip, gpu/vk/dlss_math.h
dlss_jitter_clip), read back at the size the game drew the frame, as XeSS's execution takes it: in render pixels, each in
[-0.5, 0.5] (xess_d3d12.h). Past that XeSS refuses the frame as an invalid argument, which stopped XeSS for the rest of a run
when the game's dynamic resolution drew a frame larger than the size the jitter was made for.

xess_jitter and kJitterSlack are cut out of the source and compiled with the camera math the host and the back end share
(dlss_math.h), over every phase of the host's Halton sequence (8 to 64 phases) at 2560x1440, 1920x1080, 1280x720 and 953x536:

  - the jitter made for the size drawn: every frame XeSS's (1), at the host's offset in pixels;
  - made for a size 5 % smaller (the dynamic resolution rising a step): every frame XeSS's, some held at the half (2), none
    past it, none moved by more than kJitterSlack;
  - made for half the size drawn: the frames past half a pixel by more than kJitterSlack left to the stand-in (0), the
    others XeSS's within [-0.5, 0.5];
  - made for a larger size (the dynamic resolution falling): every frame XeSS's, within the share of half a pixel;
  - a jitter that is not a number: the stand-in's.
And temporal_upscale gives XeSS the jitter xess_jitter returned, and leaves a frame it refuses to the stand-in before any of
XeSS's work is recorded, telling the host the size drawn.

    python -I -B tests/test_d3d12_xess_jitter.py [--cxx clang++]
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEMPORAL = ROOT / "gpu" / "d3d12" / "d3d_temporal.cpp"

PROGRAM = r'''
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include "gpu/vk/dlss_math.h"

namespace cut {
%(slack)s
%(jitter)s
}  // namespace cut

static int failed = 0;
#define CHECK(what, cond, ...) do { if (!(cond)) { if (failed++ < 20) { std::printf("FAIL %%s: ", what); \
    std::printf(__VA_ARGS__); std::printf("\n"); } } } while (0)

/// A 16:9 perspective projection, row major, as the game's (its w row 0 0 -1 0): what the host's jitter takes
static void projection(float p[16]) {
    for (int i = 0; i < 16; i++) p[i] = 0.0f;
    const float t = 1.0f / std::tan(0.5f * 0.785398f), n = 0.1f, f = 1000.0f;
    p[0] = t * 9.0f / 16.0f, p[5] = t, p[10] = -(f + n) / (f - n), p[11] = -2.0f * f * n / (f - n), p[14] = -1.0f;
}

struct Count { int drawn = 0, held = 0, refused = 0; float worst = 0.0f, moved = 0.0f; };

/// Every frame of two runs of the sequence of `phases`, the host's jitter made for jw x jh, read back at rw x rh
static Count run(unsigned jw, unsigned jh, unsigned rw, unsigned rh, int phases, const char* what) {
    float p[16];
    projection(p);
    Count c;
    for (unsigned frame = 0; frame < 2u * (unsigned)phases; frame++) {
        float clip[2], out[2], truth[2];
        if (!dlss_jitter_clip(p, 0.0f, frame, phases, (float)jw, (float)jh, clip)) {
            CHECK(what, false, "the host made no jitter for a 16:9 perspective projection at %%ux%%u", jw, jh);
            return c;
        }
        mkwvk::dlss_math::jitter_to_pixels(clip, rw, rh, truth);
        const int fit = cut::xess_jitter(clip, rw, rh, out);
        CHECK(what, fit >= 0 && fit <= 2, "an answer of %%d", fit);
        if (!fit) { c.refused++; continue; }
        fit == 2 ? c.held++ : c.drawn++;
        for (int a = 0; a < 2; a++) {
            CHECK(what, out[a] >= -0.5f && out[a] <= 0.5f, "frame %%u (%%d phases, made for %%ux%%u, drawn at %%ux%%u): %%+.4f px "
                  "given to XeSS, past [-0.5, 0.5]", frame, phases, jw, jh, rw, rh, out[a]);
            c.worst = std::max(c.worst, std::fabs(out[a]));
            c.moved = std::max(c.moved, std::fabs(out[a] - truth[a]));
        }
        if (fit == 1)
            CHECK(what, out[0] == truth[0] && out[1] == truth[1], "frame %%u: drawn within half a pixel but moved from "
                  "%%+.4f %%+.4f to %%+.4f %%+.4f", frame, truth[0], truth[1], out[0], out[1]);
        else
            CHECK(what, std::max(std::fabs(truth[0]), std::fabs(truth[1])) > 0.5f, "frame %%u: held though within half a pixel",
                  frame);
    }
    return c;
}

int main() {
    const unsigned sizes[][2] = {{2560, 1440}, {1920, 1080}, {1280, 720}, {953, 536}};
    const int phases[] = {8, 16, 32, 58, 64};
    int held_up = 0, refused_double = 0, drawn_double = 0;
    for (const auto& s : sizes)
        for (int ph : phases) {
            const unsigned w = s[0], h = s[1];
            // (the jitter made for the size drawn: every frame XeSS's, at the host's offset)
            Count same = run(w, h, w, h, ph, "made for the size drawn");
            CHECK("made for the size drawn", same.refused == 0 && same.held == 0,
                  "%%ux%%u, %%d phases: %%d frames held and %%d refused", w, h, ph, same.held, same.refused);
            {
                float p[16], clip[2], out[2], px[2];
                projection(p);
                for (unsigned frame = 0; frame < (unsigned)ph; frame++) {
                    dlss_jitter_clip(p, 0.0f, frame, ph, (float)w, (float)h, clip);
                    cut::xess_jitter(clip, w, h, out);
                    dlss_jitter_pixels(frame, ph, px);
                    CHECK("made for the size drawn", std::fabs(std::fabs(out[0]) - std::fabs(px[0])) < 1e-4f &&
                          std::fabs(std::fabs(out[1]) - std::fabs(px[1])) < 1e-4f, "%%ux%%u frame %%u: %%+.5f %%+.5f px, the "
                          "host's offset %%+.5f %%+.5f", w, h, frame, out[0], out[1], px[0], px[1]);
                }
            }
            // (made for a size 5 %% smaller: the dynamic resolution a step up since)
            const unsigned sw = (unsigned)(w * 0.95f), sh = (unsigned)(h * 0.95f);
            Count up = run(sw, sh, w, h, ph, "a step larger than the jitter's size");
            CHECK("a step larger than the jitter's size", up.refused == 0, "%%ux%%u from %%ux%%u, %%d phases: %%d frames left to "
                  "the stand-in", w, h, sw, sh, ph, up.refused);
            CHECK("a step larger than the jitter's size", up.moved <= cut::kJitterSlack + 1e-6f, "moved %%.4f px", up.moved);
            held_up += up.held;
            // (made for half the size drawn)
            Count dbl = run(w / 2, h / 2, w, h, ph, "twice the jitter's size");
            refused_double += dbl.refused, drawn_double += dbl.drawn + dbl.held;
            // (made for a larger size: the dynamic resolution falling)
            Count down = run(w, h, w * 3 / 4, h * 3 / 4, ph, "smaller than the jitter's size");
            CHECK("smaller than the jitter's size", down.refused == 0 && down.held == 0 && down.worst <= 0.375f + 1e-4f,
                  "%%d held, %%d refused, the largest %%.4f px", down.held, down.refused, down.worst);
        }
    CHECK("a step larger than the jitter's size", held_up > 0, "no frame held at the half: the case does not reach the edge");
    CHECK("twice the jitter's size", refused_double > 0 && drawn_double > 0, "%%d refused and %%d drawn", refused_double,
          drawn_double);
    {
        const float nan = std::numeric_limits<float>::quiet_NaN(), inf = std::numeric_limits<float>::infinity();
        const float bad[][2] = {{nan, 0.0f}, {0.0f, nan}, {inf, 0.0f}, {0.0f, -inf}};
        for (const auto& b : bad) {
            float out[2];
            CHECK("not a number", cut::xess_jitter(b, 1920, 1080, out) == 0, "%%f %%f given to XeSS", b[0], b[1]);
        }
    }
    if (failed) return 1;
    std::printf("ok: XeSS is given the camera's jitter within half a pixel at every size and phase count; a step of the "
                "dynamic resolution held at the half (%%d frames), twice the size left to the stand-in (%%d of %%d frames)\n",
                held_up, refused_double, refused_double + drawn_double);
    return 0;
}
'''


def wiring(src):
    """temporal_upscale gives XeSS xess_jitter's jitter, and leaves a frame it refuses to the stand-in before XeSS's work"""
    body = block(src, "bool temporal_upscale(", where=TEMPORAL)
    problems = []
    for text in ("const int fit = xess_jitter(k.cam.jitter, rw, rh, jitter);",
                 "f.jitter[0] = jitter[0], f.jitter[1] = jitter[1];"):
        if text not in body:
            problems.append("temporal_upscale does not read `%s`" % text)
    refused = body.find("if (!fit) {")
    if refused < 0:
        problems.append("temporal_upscale has no `if (!fit) {` for a refused jitter")
    else:
        branch = block(body[refused:], "if (!fit) {", where=TEMPORAL)
        if "return false;" not in branch or "publish(rw, rh," not in branch:
            problems.append("a refused jitter does not leave the frame to the stand-in with the size drawn told to the host")
        for later in ("builtin_dispatch(", "xess_prepare(", "xess_execute("):
            at = body.find(later)
            if at >= 0 and at < refused:
                problems.append("`%s` comes before a refused jitter is turned away" % later)
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    src = TEMPORAL.read_text(encoding="utf-8")
    find(src, "constexpr float kJitterSlack", where=TEMPORAL)
    slack = next(line for line in src.splitlines() if line.startswith("constexpr float kJitterSlack"))
    jitter = block(src, "int xess_jitter(const float clip[2]", where=TEMPORAL)
    problems = wiring(src)
    for p in problems:
        print("FAIL: " + p)
    with tempfile.TemporaryDirectory(prefix="xess-jitter-") as tmp:
        cpp = Path(tmp) / "xess_jitter.cpp"
        cpp.write_text(PROGRAM % {"slack": slack, "jitter": jitter}, encoding="utf-8")
        exe = Path(tmp) / ("xess-jitter.exe" if sys.platform == "win32" else "xess-jitter")
        cmd = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(cpp), "-o", str(exe)]
        if sys.platform == "win32":
            cmd.insert(1, "-static")
        subprocess.run(cmd, check=True)
        r = subprocess.run([str(exe)])
    return 1 if problems or r.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
