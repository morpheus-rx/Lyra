"""Intel XeLL and XeSS Frame Generation on the Direct3D 12 back end (gpu/d3d12/d3d_xell.cpp, d3d_xefg.cpp, docs/d3d12.md
section 9): XeLL's markers and sleep around each present, and the camera XeSS-FG is given.

Cut out of the sources and run against stand-ins for Intel's library (no game, no GPU, no Intel DLL; XeLL's MIT header,
third_party/xess/inc/xell/xell.h, for its types):
  - XeLL's frames (d3d_xell.cpp): nothing called without a context; no marker before the first sleep returned; each id's
    first call its sleep (Intel's rule), then its simulation start and input sample; at the present its simulation end
    and submission start, the submission's end once a frame, the present's start and end, then the next frame's sleep
    with the next id; a frame whose sleep failed unmarked (its present id 0), the one after it marked again; the
    waitable left to XeLL only with its latency reduction on; every kReportEvery frames XeLL's reports averaged in the
    log, a report whose times are out of order left out;
  - XeSS-FG's camera (d3d_xefg.cpp xefg_camera) from a made-up scene block's camera (a turned and moved view, an OpenGL
    perspective, a sub-pixel jitter): the view and projection without the jitter, in Intel's row-vector order, the
    projection's depth Direct3D's (0 at the near plane, 1 at the far one, as the depth XeSS-FG reads); a singular
    projection refused. Broken variants (the jitter left in, the block's order kept, OpenGL's depth kept) must fail.
And read from the sources: present() gives XeLL's markers and XeSS-FG's present id in that order around the swapchain's
Present, skips the swapchain's waitable while XeLL paces, and sleeps after the replay's lock; present_start starts
XeSS-FG (which starts XeLL for itself) before XeLL's own switch and the swapchain; swap_make tries XeSS-FG's proxy before
the plain swapchain, without the frame latency waitable object, and ResizeBuffers keeps the flags it was made with; the
gameplay upscale (d3d_temporal.cpp) gives XeSS-FG the depth and motion after XeSS's execution, in the state they keep
until the present.

    python -I -B tests/test_d3d12_xell_xefg.py [--cxx clang++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
XELL = D3D12 / "d3d_xell.cpp"
XELL_H = D3D12 / "d3d_xell.h"
XEFG = D3D12 / "d3d_xefg.cpp"
XEFG_H = D3D12 / "d3d_xefg.h"
PRESENT = D3D12 / "d3d_present.cpp"
TEMPORAL = D3D12 / "d3d_temporal.cpp"

# (the cut source goes in at each @name@)
PROGRAM = r'''
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <utility>
#include <vector>
#include "xell/xell.h"
#include "dlss_math.h"

static int failed = 0;
#define CHECK(what, ok, ...) \
    do { \
        if (!(ok)) { \
            std::printf("FAIL: %s: ", what); \
            std::printf(__VA_ARGS__); \
            std::printf("\n"); \
            failed++; \
        } \
    } while (0)

// (stand-ins: Windows' module handle, the D3D12 types XefgFrame names, xell_d3d12.h's one function for its type, the log)
typedef void* HMODULE;
struct ID3D12Resource;
typedef int D3D12_RESOURCE_STATES;
constexpr D3D12_RESOURCE_STATES D3D12_RESOURCE_STATE_COMMON = 0;
extern "C" xell_result_t xellD3D12CreateContext(void* device, xell_context_handle_t* out_context);
static std::vector<std::string> logged;

namespace d3d {
static void logf(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
static void logf(const char* fmt, ...) {
    char line[1024];
    va_list a;
    va_start(a, fmt);
    std::vsnprintf(line, sizeof line, fmt, a);
    va_end(a);
    logged.push_back(line);
}

@mode@;
namespace {
@report_every@
@xell_struct@;
@xl@
@result_name@
@mark@
@log_reports@
}  // namespace
@paces@
@frame@
@begins@
@submitted@
@starts@
@ends@
@sleep@

@frame_struct@;
namespace {
@inverse@
}  // namespace
@camera@
}  // namespace d3d

// ---- the stand-in library: what was called, in order ----
static std::vector<std::string> calls;
static uint32_t refuse_sleep = 0;   // (the id whose sleep fails)
static xell_frame_report_t reports[64];
static xell_result_t fake_sleep(xell_context_handle_t, uint32_t id) {
    calls.push_back("sleep " + std::to_string(id));
    return id == refuse_sleep ? XELL_RESULT_ERROR_UNKNOWN : XELL_RESULT_SUCCESS;
}
static xell_result_t fake_marker(xell_context_handle_t, uint32_t id, xell_latency_marker_type_t m) {
    static const char* const names[] = {"sim_start", "sim_end", "submit_start", "submit_end", "present_start",
                                        "present_end", "input"};
    calls.push_back(std::string(names[(int)m]) + " " + std::to_string(id));
    return XELL_RESULT_SUCCESS;
}
static xell_result_t fake_reports(xell_context_handle_t, xell_frame_report_t* out) {
    std::memcpy(out, reports, sizeof reports);
    return XELL_RESULT_SUCCESS;
}

static std::string joined(size_t from) {
    std::string s;
    for (size_t i = from; i < calls.size(); i++) s += (s.empty() ? "" : ", ") + calls[i];
    return s;
}

/// A present's calls in the order d3d_present.cpp makes them (the wiring checks read that order from the source)
static void present() {
    d3d::xell_present_begins();
    d3d::xell_submitted();
    d3d::xell_submitted();   // (a second end of the submission in a frame: not given)
    d3d::xell_present_starts();
    d3d::xell_present_ends();
    d3d::xell_sleep();
}

static void xell_frames() {
    d3d::Xell& x = d3d::xl();
    CHECK("no context", !d3d::xell_paces() && !d3d::xell_frame(), "paces %d, frame %u", (int)d3d::xell_paces(),
          d3d::xell_frame());
    present();
    CHECK("no context", calls.empty(), "called: %s", joined(0).c_str());
    static int handle;
    x.ctx = (xell_context_handle_t)&handle;
    x.mode = d3d::XellMode::kReduce;
    x.sleep = fake_sleep, x.marker = fake_marker, x.reports = fake_reports;
    CHECK("latency reduction", d3d::xell_paces(), "XeLL does not pace the frames");
    // (the first present: its frame had no sleep, so no marker; then the next frame's sleep and start)
    present();
    CHECK("first present", joined(0) == "sleep 1, sim_start 1, input 1", "%s", joined(0).c_str());
    CHECK("first frame", d3d::xell_frame() == 1, "frame %u", d3d::xell_frame());
    size_t at = calls.size();
    present();
    CHECK("a frame", joined(at) == "sim_end 1, submit_start 1, submit_end 1, present_start 1, present_end 1, sleep 2, "
                                   "sim_start 2, input 2", "%s", joined(at).c_str());
    // (a sleep that fails: its frame unmarked, its present id 0; the next one marked again)
    refuse_sleep = 3;
    at = calls.size();
    present();
    CHECK("sleep fails", joined(at) == "sim_end 2, submit_start 2, submit_end 2, present_start 2, present_end 2, sleep 3",
          "%s", joined(at).c_str());
    CHECK("sleep fails", d3d::xell_frame() == 0, "frame %u of an unmarked frame", d3d::xell_frame());
    at = calls.size();
    present();
    CHECK("after a failed sleep", joined(at) == "sleep 4, sim_start 4, input 4", "%s", joined(at).c_str());
    std::vector<uint32_t> seen;   // (Intel's rule: an id's first call its sleep)
    for (const std::string& c : calls) {
        const uint32_t id = (uint32_t)std::stoul(c.substr(c.rfind(' ') + 1));
        if (std::find(seen.begin(), seen.end(), id) != seen.end()) continue;
        seen.push_back(id);
        CHECK("sleep first", c.rfind("sleep ", 0) == 0, "id %u's first call: %s", id, c.c_str());
    }
    x.mode = d3d::XellMode::kMarkers;
    CHECK("markers alone", !d3d::xell_paces(), "XeLL paces with its latency reduction off");
    // (its reports at the frame kReportEvery: three, the third with its simulation ending before it starts, left out)
    reports[0] = {1, 1000000, 5000000, 5000000, 7000000, 8000000, 8500000, 0, 0, 0, 0, 0};   // (7.5 ms: 4, 2, 0.5)
    reports[1] = {2, 2000000, 4000000, 4000000, 8000000, 9000000, 11500000, 0, 0, 0, 0, 0};  // (9.5 ms: 2, 4, 2.5)
    reports[2] = {3, 5000000, 4000000, 4000000, 8000000, 9000000, 9500000, 0, 0, 0, 0, 0};
    logged.clear();
    x.id = d3d::kReportEvery - 1;   // (the next sleep's frame is kReportEvery: its reports read at the sleep after it)
    present();
    CHECK("reports", logged.empty(), "read a frame early: %s", logged.empty() ? "" : logged[0].c_str());
    present();
    bool told = false;
    for (const std::string& l : logged)
        told |= l.find("over its last 2 frames, simulation start to present end 8.5 ms: the simulation 3.0 ms, the "
                       "submission 3.0 ms, the present 1.50 ms") != std::string::npos;
    CHECK("reports", told, "no average of the two reports in the log (%d lines)", (int)logged.size());
}

// ---- XeSS-FG's camera ----
static void mul(const double* a, const double* b, double* out) {   // (row major: out = a * b)
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++) {
            double s = 0;
            for (int k = 0; k < 4; k++) s += a[r * 4 + k] * b[k * 4 + c];
            out[r * 4 + c] = s;
        }
}

static void camera() {
    // (a view turned 30 degrees about y and 10 about x, then moved; an OpenGL perspective: 60 degrees, 16:9, near 1,
    // far 5000; the scene block's order: row major, clip = M * position)
    const double ay = 0.5235987756, ax = 0.1745329252;
    const double ry[16] = {std::cos(ay), 0, std::sin(ay), 0, 0, 1, 0, 0, -std::sin(ay), 0, std::cos(ay), 0, 0, 0, 0, 1};
    const double rx[16] = {1, 0, 0, 0, 0, std::cos(ax), -std::sin(ax), 0, 0, std::sin(ax), std::cos(ax), 0, 0, 0, 0, 1};
    double v[16];
    mul(rx, ry, v);
    v[3] = 3, v[7] = -2, v[11] = -40;
    const double n = 1, f = 5000, t = 1.0 / std::tan(0.5235987756), a = 16.0 / 9.0;
    const double p[16] = {t / a, 0, 0, 0, 0, t, 0, 0, 0, 0, -(f + n) / (f - n), -2 * f * n / (f - n), 0, 0, -1, 0};
    const float jitter[2] = {0.0007f, -0.0004f};   // (in clip space: x and y moved by jitter * w)
    double pj[16], vpj[16];
    std::memcpy(pj, p, sizeof pj);
    for (int c = 0; c < 4; c++) pj[c] += jitter[0] * p[12 + c], pj[4 + c] += jitter[1] * p[12 + c];
    mul(pj, v, vpj);
    d3d::XefgFrame k;
    for (int i = 0; i < 16; i++) k.projection[i] = (float)pj[i], k.view_projection[i] = (float)vpj[i];
    k.clip_jitter[0] = jitter[0], k.clip_jitter[1] = jitter[1];
    float view[16], proj[16];
    CHECK("camera", d3d::xefg_camera(k, view, proj), "refused");
    double worst = 0;   // (the view in Intel's order: the transpose of the block's)
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++) worst = std::max(worst, std::fabs((double)view[r * 4 + c] - v[c * 4 + r]));
    CHECK("view", worst < 2e-3, "off by %g from the view's transpose", worst);
    // (points in front of the camera, through Intel's order: a row vector times the view, then the projection. x, y and
    // w OpenGL's clip without the jitter; the depth Direct3D's, 0 at the near plane and 1 at the far one)
    for (const double z : {-1.0, -10.0, -250.0, -5000.0}) {
        const double eye[4] = {0.3 * -z, -0.2 * -z, z, 1};
        double world[4];   // (v^-1 * eye: v a rotation, then a move)
        for (int r = 0; r < 3; r++)
            world[r] = v[r] * (eye[0] - v[3]) + v[4 + r] * (eye[1] - v[7]) + v[8 + r] * (eye[2] - v[11]);
        world[3] = 1;
        double e[4]{}, clip[4]{}, gl[4]{};
        for (int c = 0; c < 4; c++)
            for (int i = 0; i < 4; i++) e[c] += world[i] * view[i * 4 + c];
        for (int c = 0; c < 4; c++)
            for (int i = 0; i < 4; i++) clip[c] += e[i] * proj[i * 4 + c];
        for (int r = 0; r < 4; r++)
            for (int i = 0; i < 4; i++) gl[r] += p[r * 4 + i] * eye[i];
        const bool same = std::fabs(clip[0] - gl[0]) < 1e-2 && std::fabs(clip[1] - gl[1]) < 1e-2 &&
                          std::fabs(clip[3] - gl[3]) < 1e-2;
        CHECK("clip", same, "z %g: x y w %g %g %g, OpenGL's without the jitter %g %g %g", z, clip[0], clip[1], clip[3],
              gl[0], gl[1], gl[3]);
        const double depth = clip[2] / clip[3], want = (gl[2] / gl[3] + 1) / 2;
        CHECK("depth", std::fabs(depth - want) < 1e-3, "z %g: depth %g, want %g", z, depth, want);
        if (z == -1.0) CHECK("near plane", std::fabs(depth) < 1e-3, "depth %g", depth);
        if (z == -5000.0) CHECK("far plane", std::fabs(depth - 1) < 1e-3, "depth %g", depth);
    }
    d3d::XefgFrame flat;   // (all zeros: no projection)
    CHECK("singular", !d3d::xefg_camera(flat, view, proj), "a singular projection taken");
}

int main() {
    xell_frames();
    camera();
    if (!failed)
        std::printf("ok: XeLL's markers and sleep, frame by frame, and its reports; XeSS-FG's camera, without the jitter, "
                    "in Intel's order, with Direct3D's depth\n");
    return failed ? 1 : 0;
}
'''

# (broken variants: what, the cut, its text, the text put in its place. Each must fail the program)
BROKEN = [
    ("a marker before its frame's sleep returned", "mark", "if (x.ctx && x.marked) x.marker(x.ctx, x.id, m);",
     "if (x.ctx) x.marker(x.ctx, x.id, m);"),
    ("the submission's end given twice a frame", "submitted", "if (x.submitted_id == x.id) return;", ""),
    ("a frame whose sleep failed still marked", "sleep", "c = x.ctx, id = ++x.id, x.marked = false;",
     "c = x.ctx, id = ++x.id;"),
    ("the jitter left in", "camera",
     "mkwvk::dlss_math::unjitter(p, f.clip_jitter), mkwvk::dlss_math::unjitter(vp, f.clip_jitter);", ";"),
    ("the block's order kept", "camera",
     "view_rows[r * 4 + c] = view[c * 4 + r], projection_rows[r * 4 + c] = proj[c * 4 + r];",
     "view_rows[r * 4 + c] = view[r * 4 + c], projection_rows[r * 4 + c] = proj[r * 4 + c];"),
    ("OpenGL's depth kept", "camera",
     "for (int c = 0; c < 4; c++) proj[2 * 4 + c] = 0.5f * (p[2 * 4 + c] + p[3 * 4 + c]);", ""),
]


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def wiring():
    present = PRESENT.read_text(encoding="utf-8")
    temporal = TEMPORAL.read_text(encoding="utf-8")
    problems = []
    body = block(present, "void present(const nvn_tex* t, const int crop[4]) {", where=PRESENT)
    problems += in_order(body, ["xell_present_begins();",
                                "if (const UINT n = waitable && !xell_paces() ? frame_latency() : 0) {", "WaitForSingleObjectEx(waitable",
                                "std::unique_lock<std::mutex> lk(replay_mu);", "const uint64_t gpu = cmd_flush();",
                                "pipes_remade(number);", "xell_submitted();", "xefg_present(xell_frame(),",
                                "xell_present_starts();",
                                "swap->Present(sync, tear ? DXGI_PRESENT_ALLOW_TEARING : 0);", "xell_present_ends();", "xefg_presented();",
                                "retire_add(value, gpu, std::move(after));",
                                "\n    }\n    {\n        mkwvk::FpsWait fw(mkwvk::fps_stats::kPace);", "xell_sleep();"], "present()")
    start = block(present, "bool present_start(void* hwnd) {", where=PRESENT)
    problems += in_order(start, ["xefg_start();", "xell_start(", "swap_make("], "present_start")
    make = block(present, "bool swap_make(UINT w, UINT h) {", where=PRESENT)
    problems += in_order(make, ["d.Flags = swap_flags(true);", "if (xefg_swap_make(window, d, swap.put()))",
                                "waitable = nullptr;", "d.Flags = swap_flags(false);", "CreateSwapChainForHwnd"],
                         "swap_make")
    flags = block(present, "UINT swap_flags(bool proxy) {", where=PRESENT)
    find(flags, "(proxy ? 0 : DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT)", where=PRESENT)
    resize = block(present, "bool swap_resize(UINT w, UINT h, DXGI_FORMAT f) {", where=PRESENT)
    find(resize, "swap_flags(xefg_proxy())", where=PRESENT)
    up = block(temporal, "bool temporal_upscale(", where=TEMPORAL)
    problems += in_order(up, ["const bool drawn = xess_execute(cmd_direct(), f);",
                              "to(s.output, D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE, b);", "flush_barriers(l, b);",
                              "g.state = s.depth.state;", "if (s.motion.state == g.state) xefg_tag(g);"],
                         "temporal_upscale")
    return problems


def run(cxx, parts, tmp, name):
    """Build and run the program with these cuts: (its exit code, None when it does not build; its output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(re.sub(r"@(\w+)@", lambda m: parts[m.group(1)], PROGRAM), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-isystem", str(ROOT / "third_party" / "xess" / "inc"),
           "-I" + str(ROOT / "gpu" / "vk"), str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    xell, xell_h, xefg, xefg_h = (p.read_text(encoding="utf-8") for p in (XELL, XELL_H, XEFG, XEFG_H))
    parts = {
        "mode": block(xell_h, "enum class XellMode {", where=XELL_H),
        "report_every": between(xell, "constexpr int kReportEvery", "\n", where=XELL),
        "xell_struct": block(xell, "struct Xell {", where=XELL),
        "xl": block(xell, "Xell& xl() {", where=XELL),
        "result_name": block(xell, "const char* result_name(xell_result_t r) {", where=XELL),
        "mark": block(xell, "void mark(Xell& x, xell_latency_marker_type_t m) {", where=XELL),
        "log_reports": block(xell, "void log_reports(Xell& x) {", where=XELL),
        "paces": block(xell, "bool xell_paces() {", where=XELL),
        "frame": block(xell, "uint32_t xell_frame() {", where=XELL),
        "begins": block(xell, "void xell_present_begins() {", where=XELL),
        "submitted": block(xell, "void xell_submitted() {", where=XELL),
        "starts": block(xell, "void xell_present_starts() {", where=XELL),
        "ends": block(xell, "void xell_present_ends() {", where=XELL),
        "sleep": block(xell, "void xell_sleep() {", where=XELL),
        "frame_struct": block(xefg_h, "struct XefgFrame {", where=XEFG_H),
        "inverse": block(xefg, "bool inverse(const float* b, double* a) {", where=XEFG),
        "camera": block(xefg, "bool xefg_camera(const XefgFrame& f, float view_rows[16], float projection_rows[16]) {",
                        where=XEFG),
    }
    problems = wiring()
    with tempfile.TemporaryDirectory(prefix="d3d12-xell-xefg-") as tmp:
        rc, out = run(args.cxx, parts, tmp, "xell_xefg")
        print(out.strip())
        if rc is None:
            problems.append("the program does not build")
        elif rc:
            problems.append("the program fails")
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            brc, bout = run(args.cxx, dict(parts, **{part: parts[part].replace(old, new)}), tmp, "broken%d" % i)
            if brc is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif not brc:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: present() marks XeLL's frames and gives XeSS-FG its present id around Present; XeSS-FG's swapchain "
              "tried first, its inputs given after XeSS's execution; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
