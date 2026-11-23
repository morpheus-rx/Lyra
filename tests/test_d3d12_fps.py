"""The FPS counter on the Direct3D 12 back end (docs/d3d12.md section 2, Overlay): its measurements are the Vulkan back end's
(gpu/vk/vk_fps.cpp, built into longshot_d3d12.dll), fed from this back end's entries, waits and counters.

On its first build into the DLL, d3d_menu.cpp kept a ring of its own, its frames stamped with steady_clock while the menu
(vk_menu.cpp fps_texts) reads them at prof_now(): the Dev lines' "frames since the last time" were always none, their per
frame values "-", and the Breakdown's parts all 0. Now vk_fps.cpp is built in, so the frames and the menu share one clock and
one ring, and d3d_menu.cpp answers only what it asks of the renderer.

Read from the sources:
- build.py builds vk_fps.cpp with the menu, and d3d_menu.cpp defines none of its functions (no second ring, no second clock);
- d3d_api.cpp ends the game's frame at its present (fps_presented, before the present's own work) and times the renderer's
  entries that replay or wait on the game's thread (FpsRender);
- the waits: the game's fence waits by their kind (FpsFenceWait) and the GPU's in them; the present's latency wait the GPU's,
  the present and XeLL's sleep the pacing, a present held for a stopped queue the game's main thread;
- every ring wait d3d_draw.cpp times into kWorkRingWait, and the wait for a command list's slot cmd times into
  kWorkSlotWait (all of them in flight), asks gpu_wait not to time it (slot), and slot_wait_ns, which vk_fps.cpp moves
  from the renderer's time to the GPU's, is kWorkRingWait and kWorkSlotWait: each wait counted once;
- the GPU time: a timestamp at a list's start while the Breakdown shows (cmd), at its end and resolved before it closes
  (cmd_flush), read once the GPU is past it; the Dev line Submits is ExecuteCommandLists' time, put in before the menu's frame.

Built here and run, gpu_wait cut out of d3d_device.cpp (its declaration from d3d_internal.h) with a stand-in fence and
counter: a wait for the GPU is timed once, as the GPU's; a ring's (slot), a fence already passed, or the Breakdown off: none.

    python -I -B tests/test_d3d12_fps.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parent.parent
D3D12 = ROOT / "gpu" / "d3d12"


def read(name):
    return (D3D12 / name).read_text(encoding="utf-8")


def before(fails, text, first, then, what):
    a, b = text.find(first), text.find(then)
    if a < 0 or b < 0 or a > b:
        fails.append(what)


def wiring(fails):
    build = read("build.py")
    shared = re.search(r"MENU_VK = \(([^)]*)\)", build)
    if not shared or "vk_fps.cpp" not in re.findall(r'"([\w.]+)"', shared.group(1)):
        fails.append("build.py: MENU_VK has no vk_fps.cpp: the FPS counter's frames are not the Vulkan back end's measurements")
    menu = read("d3d_menu.cpp")
    for own in (r"int64_t fps_clock\(", r"fps_stats::Summary fps_summary\(", r"float fps_graph\(", r"void fps_presented\(",
                r"std::atomic<int> fps_level_now", r"bool fps_render_thread_on\(", r"fps_stats::Ring<"):
        if re.search(own, menu):
            fails.append("d3d_menu.cpp: %s of its own beside vk_fps.cpp's" % own.replace("\\", ""))
    frame = block(menu, "void menu_frame(")
    before(fails, frame, "mkwvk::prof_ns[mkwvk::PROF_QSUBMIT] = submit_ns();", "mkwvk::menu_tick();",
           "menu_frame: the Dev line Submits (prof_ns[PROF_QSUBMIT]) is not put in before menu_tick")
    slots = block(menu, "int64_t slot_wait_ns() {")
    if not re.search(r"const d3d::WorkTotals (\w+) = d3d::work_totals\(\);\s*return \1\.ns\[d3d::kWorkRingWait\] \+ "
                     r"\1\.ns\[d3d::kWorkSlotWait\];\s*\}$", slots or ""):
        fails.append("d3d_menu.cpp: slot_wait_ns is not the replay's ring waits and its waits for a list's slot (kWorkRingWait "
                     "and kWorkSlotWait)")
    if not re.search(r"int64_t gpu_time_ns\(\) \{ return d3d::gpu_time_total\(\); \}", menu):
        fails.append("d3d_menu.cpp: gpu_time_ns is not d3d_device.cpp's timestamps")

    api = read("d3d_api.cpp")
    present = block(api, "void api_present(const nvn_tex* t, const int crop[4]) {")
    before(fails, present, "mkwvk::fps_presented();", "mkwvk::FpsRender fr;",
           "d3d_api.cpp api_present: the game's frame does not end before the present's own work")
    before(fails, present, "mkwvk::FpsRender fr;", "present(t, crop);", "d3d_api.cpp api_present: the present is not timed")
    for entry in ("void api_submit(const uint64_t* handles, int n) {", "int api_wait(uint64_t fence, uint64_t timeout_ns) {",
                  "void api_finish() {", "void api_read_texels(", "void api_write_texels(",
                  "void api_event_signal(uint64_t gpu, uint32_t value) {",
                  "void api_submit_q(const uint64_t* handles, int n, uint64_t queue) {"):
        if "mkwvk::FpsRender fr;" not in block(api, entry):
            fails.append("d3d_api.cpp %s: the entry is not the renderer's time (FpsRender)" % entry.split("(")[0])

    replay = read("d3d_replay.cpp")
    wait = block(replay, "int wait_for(uint64_t fence, uint64_t timeout_ns) {")
    before(fails, wait, "mkwvk::FpsFenceWait fence_kind(stopped_min.load() > fence);", "done_cv.wait_for(",
           "wait_for: the game's fence wait has no kind (FpsFenceWait)")
    before(fails, wait, "mkwvk::FpsWait fw(mkwvk::fps_gpu_wait_kind());", "done_cv.wait_for(",
           "wait_for: the wait for the retirer is not timed by its kind")
    hold = block(replay, "void present_hold(std::unique_lock<std::mutex>& lk) {")
    before(fails, hold, "mkwvk::FpsWait main_wait(mkwvk::fps_stats::kWaitMain);", "unparked_cv.wait_for(",
           "present_hold: a present held for a stopped queue is not the game's main thread's wait")

    pres = read("d3d_present.cpp")
    body = block(pres, "void present(const nvn_tex* t, const int crop[4]) {")
    for kind, call, what in (("kGpuWait", "WaitForSingleObjectEx(waitable", "the swapchain's latency wait"),
                             ("kPace", "swap->Present(sync, tear ? DXGI_PRESENT_ALLOW_TEARING : 0)", "the present"), ("kPace", "xell_sleep();", "XeLL's sleep")):
        at = body.find(call)
        timer = body.rfind("mkwvk::FpsWait fw(mkwvk::fps_stats::%s);" % kind, 0, at if at >= 0 else 0)
        if at < 0 or timer < 0 or body.count("\n", timer, at) > 1:
            fails.append("present: %s is not timed as %s" % (what, kind))

    draw = read("d3d_draw.cpp")
    sites = [m.start() for m in re.finditer(r"work_add\(kWorkRingWait", draw)]
    if len(sites) < 4:
        fails.append("d3d_draw.cpp: %d ring waits timed into kWorkRingWait, 4 or more expected" % len(sites))
    for at in sites:
        near = draw[draw.rfind("gpu_wait(", 0, at):at]
        if not re.match(r"gpu_wait\((?:[^()]|\([^()]*\))*, true\)", near):
            line = draw.count("\n", 0, at) + 1
            fails.append("d3d_draw.cpp:%d: a ring wait timed into kWorkRingWait is timed by gpu_wait too (no slot)" % line)

    device = read("d3d_device.cpp")
    cmd = block(device, "ID3D12GraphicsCommandList* cmd() {")
    at = cmd.find("work_add(kWorkSlotWait")
    near = cmd[cmd.rfind("gpu_wait(", 0, at):at] if at >= 0 else ""
    if not re.match(r"gpu_wait\((?:[^()]|\([^()]*\))*, true\)", near):
        fails.append("cmd: the wait for a list's slot is not timed into kWorkSlotWait, or gpu_wait times it too (no slot)")
    before(fails, cmd, "gpu_time_read(*x);", "->Reset(", "cmd: a slot's GPU time is not read before it is reset")
    before(fails, cmd, "mkwvk::fps_breakdown_on() && gpu_time_ready()", "D3D12_QUERY_TYPE_TIMESTAMP, 2 * s->index)",
           "cmd: the list's first timestamp is not taken while the Breakdown shows")
    flush = block(device, "uint64_t cmd_flush() {")
    before(fails, flush, "D3D12_QUERY_TYPE_TIMESTAMP, 2 * s->index + 1)", "ResolveQueryData(",
           "cmd_flush: the list's last timestamp is not taken")
    before(fails, flush, "ResolveQueryData(", "->Close()", "cmd_flush: the timestamps are not resolved before the list closes")
    before(fails, flush, "const int64_t t0 = mkwvk::fps_clock();", "ExecuteCommandLists(",
           "cmd_flush: ExecuteCommandLists is not timed (the Dev line Submits)")
    return device


HARNESS = r"""
#include <cstdint>
#include <cstdio>

namespace mkwvk {
bool breakdown = true;
int64_t clock_now = 0;
int calls = 0, last_part = -1;
int64_t total = 0;
inline bool fps_breakdown_on() { return breakdown; }
inline int64_t fps_clock() { return clock_now += 1000; }
inline int fps_gpu_wait_kind() { return 2; }   // (fps_stats::kGpuWait)
inline void fps_wait(int part, int64_t ns) { calls++, last_part = part, total += ns; }
}  // namespace mkwvk

namespace d3d {
struct Fence {
    uint64_t done = 0;
    int waits = 0;
    uint64_t GetCompletedValue() { return done; }
    void SetEventOnCompletion(uint64_t v, void*) { waits++, done = v; }
};
struct {
    Fence* fence = nullptr;
} dev;
@@DECLARATION@@
@@GPU_WAIT@@
}  // namespace d3d

int main() {
    d3d::Fence f;
    d3d::dev.fence = &f;
    d3d::gpu_wait(5);   // (a wait for the GPU)
    printf("plain %d %d %d %lld\n", f.waits, mkwvk::calls, mkwvk::last_part, (long long)mkwvk::total);
    d3d::gpu_wait(9, true);   // (a ring's: its caller times it)
    printf("slot %d %d\n", f.waits, mkwvk::calls);
    d3d::gpu_wait(3);   // (the GPU past it already)
    printf("past %d %d\n", f.waits, mkwvk::calls);
    mkwvk::breakdown = false;
    d3d::gpu_wait(12);   // (the Breakdown off)
    printf("off %d %d\n", f.waits, mkwvk::calls);
    return 0;
}
"""
EXPECTED = "plain 1 1 2 1000\nslot 2 1\npast 2 1\noff 3 1\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    device = wiring(fails)
    internal = read("d3d_internal.h")
    declaration = re.search(r"^void gpu_wait\(uint64_t value, bool slot = false\);$", internal, re.M)
    definition = "void gpu_wait(uint64_t value, bool slot) {"
    if not declaration or definition not in device:
        fails.append("gpu_wait: no slot (a ring's wait, which its caller times) with false the default (a plain wait, the "
                     "GPU's): not run")
    else:
        run(args.cxx, HARNESS.replace("@@DECLARATION@@", declaration.group(0)).replace(
            "@@GPU_WAIT@@", block(device, definition)), fails)
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the FPS counter's frames and parts on Direct3D 12 are the Vulkan back end's, each wait counted once")


def run(cxx, source, fails):
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-fps-") as temporary:
        folder = Path(temporary)
        (folder / "test.cpp").write_text(source, encoding="utf-8")
        exe = folder / "d3d12_fps_test.exe"
        steps = [[cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", str(folder / "test.cpp"), "-o", str(exe)]
                 + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)]]
        out = ""
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
            out = result.stdout
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                return
        if out.replace("\r\n", "\n") != EXPECTED:
            fails.append("gpu_wait: timed\n%s\nnot\n%s" % (out, EXPECTED))


if __name__ == "__main__":
    main()
