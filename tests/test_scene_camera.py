"""The scene's camera block (gpu/vk/scene_camera.h): what the temporal upscalers read of the uniform buffer OoT's scene draws
take, checked on blocks made here from a known camera (no game data):

- a perspective camera's block gives its view-projection and projection as they are, the jitter as the picture moves
  (-P[0][2], -P[1][2]), and its near and far planes and vertical field of view; an infinite far plane reads as 1e9
- a block whose size at 0x120 is not the target's, or whose projection's w row is not (0, 0, -1, 0) (an orthographic one, a
  HUD's or a shadow map's), is no scene camera; one with no plain perspective (P[1][1] not past 0) keeps its matrices and has
  no planes
- the Vulkan back end's two readers of the block (vk_temporal.cpp temporal_note_scene_draw, vk_fsr3_inputs.cpp
  note_scene_draw) read it at the header's offsets, so the three stay one layout

python -I -B tests/test_scene_camera.py [--cxx g++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

PROGRAM = r'''
#include "gpu/vk/scene_camera.h"
#include <cmath>
#include <cstdio>
#include <cstring>

namespace sc = mkwvk::scene_camera;
static int failed = 0;
#define CHECK(what, cond) do { if (!(cond)) { std::printf("FAIL %s (line %d)\n", what, __LINE__); failed++; } } while (0)

static bool near_eq(float a, float b, float tol) { return std::fabs(a - b) <= tol * (1.0f + std::fabs(b)); }

/// A block as OoT writes it: a view-projection at 0x30, an OpenGL-style projection at 0x70 (row major) of near n, far f (0:
/// infinite), vertical field of view fov and aspect a, its frustum offset by (ox, oy) in its third column, the target's size at
/// 0x120; the rest a pattern that is none of those
static void block(float* c, float n, float f, float fov, float a, float ox, float oy, float w, float h) {
    for (unsigned i = 0; i < sc::kBytes / 4; i++) c[i] = 1000.0f + (float)i;
    for (int i = 0; i < 16; i++) c[0x30 / 4 + i] = 0.5f + (float)i * 0.25f;   // (any matrix: copied as it is)
    float* p = c + 0x70 / 4;
    std::memset(p, 0, 64);
    const float t = 1.0f / std::tan(fov / 2.0f);
    p[0] = t / a, p[2] = ox;
    p[5] = t, p[6] = oy;
    p[10] = f > 0.0f ? -(f + n) / (f - n) : -1.0f;
    p[11] = f > 0.0f ? -2.0f * f * n / (f - n) : -2.0f * n;
    p[14] = -1.0f;
    c[0x120 / 4] = w, c[0x124 / 4] = h;
}

int main() {
    float c[sc::kBytes / 4];
    sc::Camera k;
    // a perspective camera, jittered: everything read back
    block(c, 0.25f, 4000.0f, 1.0f, 16.0f / 9.0f, 0.0004f, -0.0007f, 1920.0f, 1080.0f);
    CHECK("the scene camera's block", sc::parse(c, 1920, 1080, &k));
    CHECK("its view-projection as it is", std::memcmp(k.current, c + 0x30 / 4, 64) == 0);
    CHECK("its projection as it is", std::memcmp(k.projection, c + 0x70 / 4, 64) == 0);
    CHECK("the jitter as the picture moves", k.jitter[0] == -0.0004f && k.jitter[1] == 0.0007f);
    CHECK("near", near_eq(k.near_z, 0.25f, 1e-4f));
    CHECK("far", near_eq(k.far_z, 4000.0f, 1e-2f));
    CHECK("field of view", near_eq(k.fov_y, 1.0f, 1e-5f));
    // an infinite far plane
    block(c, 0.1f, 0.0f, 0.8f, 1.0f, 0.0f, 0.0f, 640.0f, 360.0f);
    CHECK("infinite far: read", sc::parse(c, 640, 360, &k));
    CHECK("infinite far: 1e9", k.far_z == 1e9f && near_eq(k.near_z, 0.1f, 1e-5f));
    // not the target's size: another draw's camera
    block(c, 0.25f, 4000.0f, 1.0f, 1.5f, 0.0f, 0.0f, 1920.0f, 1080.0f);
    CHECK("another width", !sc::parse(c, 1921, 1080, &k));
    CHECK("another height", !sc::parse(c, 1920, 1081, &k));
    // an orthographic projection (w row 0, 0, 0, 1): a HUD's or a shadow map's
    c[0xa8 / 4] = 0.0f, c[0xac / 4] = 1.0f;
    CHECK("orthographic", !sc::parse(c, 1920, 1080, &k));
    for (int i = 0; i < 4; i++) {   // (each word of the w row)
        block(c, 0.25f, 4000.0f, 1.0f, 1.5f, 0.0f, 0.0f, 1920.0f, 1080.0f);
        c[0xa0 / 4 + i] += 0.5f;
        CHECK("the w row, word by word", !sc::parse(c, 1920, 1080, &k));
    }
    // a perspective w row but no plain projection: the matrices, no planes
    block(c, 0.25f, 4000.0f, 1.0f, 1.5f, 0.0f, 0.0f, 800.0f, 600.0f);
    c[0x84 / 4] = -1.0f;
    CHECK("no plain projection: read", sc::parse(c, 800, 600, &k));
    CHECK("no plain projection: no planes", k.near_z == 0.0f && k.far_z == 0.0f && k.fov_y == 0.0f);
    if (failed) return 1;
    std::printf("ok: the scene camera's block read as OoT writes it, and other blocks refused\n");
    return 0;
}
'''

# (the offsets the readers of the block take: the size, the w row, the matrices, the jitter, the planes)
OFFSETS = {"0x120", "0x124", "0xa0", "0xa4", "0xa8", "0xac", "0x30", "0x70", "0x78", "0x88", "0x84", "0x98", "0x9c"}
CORE = OFFSETS - {"0x84", "0x98", "0x9c"}


def function_body(text, name, path):
    m = re.search(r"\n[^\n;]*\b%s\([^)]*\)\s*\{" % re.escape(name), text)
    if not m:
        raise SystemExit("%s: no %s" % (path, name))
    depth, i = 0, m.end() - 1
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[i:j + 1]
    raise SystemExit("%s: %s does not end" % (path, name))


def check_sources():
    header = (ROOT / "gpu" / "vk" / "scene_camera.h").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", header, flags=re.S)
    have = set(re.findall(r"\b(0x[0-9a-f]+) / 4\b", code))
    if have != OFFSETS:
        raise SystemExit("scene_camera.h reads %s, not %s" % (sorted(have), sorted(OFFSETS)))
    if not re.search(r"constexpr uint32_t kBytes = 0x230;", code):
        raise SystemExit("scene_camera.h: the block is not read as far as 0x230")
    for rel, name in (("gpu/vk/vk_temporal.cpp", "temporal_note_scene_draw"), ("gpu/vk/vk_fsr3_inputs.cpp", "note_scene_draw")):
        body = function_body((ROOT / rel).read_text(encoding="utf-8"), name, rel)
        body = re.sub(r"//[^\n]*", "", body)
        used = set(re.findall(r"\b(0x[0-9a-f]+) / 4\b", body)) - {"0x230"}   # (its copy of the block: kBytes)
        # (each takes the block by its size and w row, and its matrices and jitter there; the planes only where it wants them)
        if not CORE <= used or not used <= OFFSETS:
            raise SystemExit("%s %s reads the block at %s; scene_camera.h at %s" % (rel, name, sorted(used), sorted(OFFSETS)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    check_sources()
    with tempfile.TemporaryDirectory(prefix="scene-camera-") as tmp:
        src = Path(tmp) / "scene_camera_test.cpp"
        src.write_text(PROGRAM, encoding="utf-8")
        exe = Path(tmp) / ("scene-camera.exe" if sys.platform == "win32" else "scene-camera")
        cmd = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT), str(src), "-o", str(exe)]
        if sys.platform == "win32":
            cmd.insert(1, "-static")
        subprocess.run(cmd, check=True)
        subprocess.run([str(exe)], check=True)
    print("ok: the Vulkan back end's readers of the block take the header's offsets")


if __name__ == "__main__":
    main()
