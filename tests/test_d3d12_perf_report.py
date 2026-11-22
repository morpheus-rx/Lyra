"""The performance statistics on the Direct3D 12 back end (docs/d3d12.md section 2, Overlay): the launcher's Send performance
statistics tick turns on gpu/vk/perf_report.cpp, built into longshot_d3d12.dll with its sender, fed by vk_fps.cpp's frames and
what d3d_menu.cpp answers for this back end. Before, d3d_menu.cpp stood in for it (perf_report_init false): a run on Direct3D 12
sent nothing, and its summaries could not have been told from the Vulkan back end's.

Read from the sources:
- build.py builds perf_report.cpp, perf_curl.cpp and perf_os_win.cpp with the menu, and d3d_menu.cpp defines none of the
  summary's own functions;
- d3d_api.cpp exports mkwvk_close_asked (host/rx_backend.c looks it up by name), which writes the last summary;
- device_ok writes the last summary once, with the lost device, and measures nothing after it;
- the swapchain made (either way) and its buffers resized are counted: the summary's swapchain_recreated;
- menu_frame puts the replay's phases in (perf_phases) at each present.

Built here and run, cut out of the sources with stand-ins:
- read_machine (perf_report.cpp) with each back end's perf_renderer (vk_main.cpp's, d3d_menu.cpp's), then summary_json:
  Vulkan in a release's folder says release true; Direct3D 12 says renderer "Direct3D 12" and release false;
- driver_label (d3d_menu.cpp): the driver as its maker numbers it, so that the relay's label (its major.minor after the
  driver's words, Longshot-api telemetry/perf summary.go majorMinor, ported below) tells drivers apart, and names them as the
  Vulkan back end's driver names do (NVIDIA 581.57, Intel Corporation 101.9175). Windows' 32.0.101.9175 was "32.0" for every
  driver of a maker;
- work_add and work_add_n (d3d_replay.cpp): time in place is a run's own, not a worker's, nor a job's that job_wait
  (d3d_jobs.cpp) runs for the wait that times it;
- perf_phases (d3d_menu.cpp): the phases from the work's totals, the workers' front ends left out, and the video memory's
  allowance crossed: one event and one line a crossing.

    python -I -B tests/test_d3d12_perf_report.py [--cxx clang++]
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
VK = ROOT / "gpu" / "vk"


def read(path):
    return path.read_text(encoding="utf-8")


def wiring(fails):
    build = read(D3D12 / "build.py")
    shared = re.search(r"MENU_VK = \(([^)]*)\)", build)
    names = re.findall(r'"([\w.]+)"', shared.group(1)) if shared else []
    for f in ("perf_report.cpp", "perf_curl.cpp", "perf_os_win.cpp"):
        if f not in names:
            fails.append("build.py: MENU_VK has no %s: the performance summary is not built into the DLL" % f)
    menu = read(D3D12 / "d3d_menu.cpp")
    for own in (r"std::atomic<bool> perf_measure", r"bool perf_report_init\(", r"void perf_frame\(", r"void perf_event\(",
                r"void perf_report_final\("):
        if re.search(own, menu):
            fails.append("d3d_menu.cpp: %s of its own beside perf_report.cpp's" % own.replace("\\", ""))
    api = read(D3D12 / "d3d_api.cpp")
    if not re.search(r'extern "C" __declspec\(dllexport\) void mkwvk_close_asked\(void\) \{ mkwvk::perf_report_final\(-1\); \}',
                     api):
        fails.append("d3d_api.cpp: no mkwvk_close_asked export writing the last summary: a closed window's frames are lost")
    lost = block(read(D3D12 / "d3d_device.cpp"), "bool device_ok(HRESULT hr, const char* what) {")
    once = lost[lost.find("if (!dev.lost.exchange(true)) {"):]
    once = once[:once.find("\n        }\n")]
    if "mkwvk::perf_report_final(mkwvk::perf_report::kDeviceLost);" not in once or \
            "mkwvk::perf_measure.store(false" not in once:
        fails.append("d3d_device.cpp device_ok: a lost device does not write the last summary once and stop measuring")
    present = read(D3D12 / "d3d_present.cpp")
    made = block(present, "bool swap_make(UINT w, UINT h) {")
    resized = block(present, "bool swap_resize(UINT w, UINT h, DXGI_FORMAT f) {")
    if made.count("menu_swapchain_made();") != 2 or resized.count("menu_swapchain_made();") != 1:
        fails.append("d3d_present.cpp: a swapchain made (XeSS-FG's or DXGI's) or resized is not counted")
    frame = block(menu, "void menu_frame(")
    if "perf_phases();" not in frame:
        fails.append("d3d_menu.cpp menu_frame: the replay's phases are not put in at each present")
    return menu


def cut_named(text, marker, old, new):
    return block(text, marker).replace(old, new, 1)


HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>

#include "perf_report.h"
#include "status_line.h"
#include "vk_fps.h"

// ---- read_machine (perf_report.cpp) with each back end's perf_renderer ----
namespace mkwvk {
namespace bug_report {
std::string system_text() { return "Test CPU (8 threads), 32.0 GB, Windows 11 (build 26100)"; }
}
struct {
    struct {
        char deviceName[256];
    } props;
} dev = {{"Test GPU"}};
std::string driver_text() { return "Test 1.2"; }
namespace {
namespace pr = perf_report;
pr::Machine machine;
std::string game_source, stamp_source;
double vram_total_gb() { return 12; }
bool use_d3d12 = false;
@@D3D12_RENDERER@@
@@VK_RENDERER@@
}  // namespace
PerfRenderer perf_renderer() { return use_d3d12 ? d3d12_renderer() : vulkan_renderer(); }
namespace {
@@READ_MACHINE@@
}  // namespace

void machine_case(const char* name, bool d3d12, const char* version, const char* stamp) {
    machine = {}, game_source.clear(), stamp_source = stamp, use_d3d12 = d3d12;
    read_machine(version);
    const std::string j = pr::summary_json(machine, true, 1, "Title and intro", nullptr, {});
    const size_t r = j.find("\"renderer\":"), rel = j.find("\"release\":");
    std::printf("machine %s: %s %s %s\n", name, machine.renderer.c_str(), machine.release ? "release" : "development",
                r != std::string::npos && rel != std::string::npos
                    ? (j.substr(r, j.find(',', r) - r) + " " + j.substr(rel, j.find(',', rel) - rel)).c_str() : "?");
}

// ---- driver_label (d3d_menu.cpp) ----
@@DRIVER_LABEL@@

// ---- the replay's phases (d3d_menu.cpp perf_phases), with stand-ins for this back end's totals ----
enum ProfPhase { PROF_SUBMIT, PROF_PRESENT, PROF_DRAW, PROF_DESC, PROF_TEXGET, PROF_UPLOAD, PROF_PIPE, PROF_PROGRAM, PROF_CMDS,
                 PROF_DISPATCH, PROF_MEMSYNC, PROF_QSUBMIT, PROF_SLOTWAIT, PROF_COUNT };
int64_t prof_ns[PROF_COUNT];
uint64_t vram_used = 0, vram_allowed = 0;
int events[perf_report::kEvents];
bool vram_usage(uint64_t* used, uint64_t* budget, uint64_t*) {
    *used = vram_used, *budget = vram_allowed;
    return true;
}
void perf_event(int e) { events[e]++; }
}  // namespace mkwvk

namespace phases {
namespace d3d {
enum Work { kWorkFront, kWorkCacheRead, kWorkPresent, kWorkUpload, kWorkCollect, kWorkPoolOpen, kWorkRingWait, kWorkSlotWait,
            kWorkN };
struct WorkTotals {
    int64_t ns[kWorkN]{}, in_replay[kWorkN]{};
    int64_t replay = 0;
};
WorkTotals totals;
WorkTotals work_totals() { return totals; }
int lines = 0;
void logf(const char*, ...) { lines++; }
@@PERF_PHASES@@
}  // namespace d3d
}  // namespace phases

// ---- the work's time in place (d3d_replay.cpp work_add, work_add_n; d3d_jobs.cpp job_wait) ----
namespace replay {
namespace d3d {
enum Work { kWorkFront, kWorkN };
struct {
    int64_t ns[kWorkN]{}, n[kWorkN]{}, amount[kWorkN]{}, longest[kWorkN]{};
} work;
struct {
    int64_t ns[kWorkN]{}, n[kWorkN]{}, amount[kWorkN]{}, in_replay[kWorkN]{};
} work_sums;
std::mutex work_mu, jobs_mu;
thread_local int pin_depth = 0;
struct Job {
    std::atomic<int> state{0};
    std::function<void()> run;
};
using JobRef = std::shared_ptr<Job>;
std::deque<JobRef> queue;
std::condition_variable done_cv;
bool job_done(const JobRef& j) { return !j || j->state.load() == 2; }
void run_here(Job& j) {
    j.run();
    j.state.store(2);
}
bool job_run_in_wait();
@@RAN_IN_WAIT@@
@@JOB_WAIT@@
@@JOB_RUN_IN_WAIT@@
@@WORK_ADD@@
@@WORK_ADD_N@@
}  // namespace d3d
}  // namespace replay

int main() {
    mkwvk::machine_case("vulkan-release", false, "nightly-745-a2dc5385 (source 0123abcd)", "0123abcd");
    mkwvk::machine_case("vulkan-dev", false, "abc1234-dirty (source 0123abcd)", "ffff0000");
    mkwvk::machine_case("d3d12-release-folder", true, "nightly-745-a2dc5385 (source 0123abcd)", "0123abcd");
    const struct { unsigned vendor; const char* version; } drivers[] = {
        {0x10de, "32.0.15.8157"}, {0x10de, "31.0.15.5222"}, {0x8086, "32.0.101.9175"}, {0x8086, "32.0.101.8136"},
        {0x1002, "32.0.21025.10016"}, {0x5143, "31.0.101.2111"}, {0x8086, "not a version"}, {0x10de, "32.0.15"}};
    for (const auto& d : drivers) std::printf("driver %04x %s: %s\n", d.vendor, d.version, mkwvk::driver_label(d.vendor, d.version).c_str());

    {   // (the phases at a present: each from its totals, a worker's front ends not among the programs')
        namespace d = phases::d3d;
        d::totals.replay = 100;
        d::totals.ns[d::kWorkPresent] = 3, d::totals.ns[d::kWorkUpload] = 5, d::totals.ns[d::kWorkFront] = 1000;
        d::totals.in_replay[d::kWorkFront] = 7, d::totals.in_replay[d::kWorkCacheRead] = 11;
        d::totals.ns[d::kWorkCollect] = 13, d::totals.ns[d::kWorkPoolOpen] = 17;
        d::totals.ns[d::kWorkRingWait] = 19, d::totals.ns[d::kWorkSlotWait] = 23;
        mkwvk::vram_used = 11, mkwvk::vram_allowed = 10;   // (over from the start)
        d::perf_phases();
        std::printf("phases:");
        for (int p = 0; p < mkwvk::PROF_COUNT; p++) std::printf(" %lld", (long long)mkwvk::prof_ns[p]);
        std::printf("\n");
        const int over = mkwvk::perf_report::kVramOverBudget;
        std::printf("vram: after 1 present %d\n", mkwvk::events[over]);
        for (int i = 1; i < 60; i++) d::perf_phases();
        std::printf("vram: over at the 60th %d (%d line)\n", mkwvk::events[over], d::lines);
        for (int i = 0; i < 60; i++) d::perf_phases();
        std::printf("vram: still over at the 120th %d\n", mkwvk::events[over]);
        mkwvk::vram_used = 9;
        for (int i = 0; i < 60; i++) d::perf_phases();
        mkwvk::vram_used = 12;
        for (int i = 0; i < 60; i++) d::perf_phases();
        std::printf("vram: under, then over again %d (%d lines)\n", mkwvk::events[over], d::lines);
    }
    {   // (in place: a run's own work, not a worker's, nor a job's run in the wait that times it)
        namespace d = replay::d3d;
        d::work_add(d::kWorkFront, 5, 0);
        std::printf("work: a worker's %lld in place %lld\n", (long long)d::work_sums.ns[0], (long long)d::work_sums.in_replay[0]);
        d::pin_depth = 1;
        d::work_add(d::kWorkFront, 7, 0);
        std::printf("work: a run's %lld in place %lld\n", (long long)d::work_sums.ns[0], (long long)d::work_sums.in_replay[0]);
        auto j = std::make_shared<d::Job>();
        bool said = false;
        j->run = [&] { said = d::job_run_in_wait(), d::work_add(d::kWorkFront, 11, 0); };
        d::queue.push_back(j);
        d::job_wait(j);
        std::printf("work: a job run in its wait %lld in place %lld (said so %d, after %d)\n", (long long)d::work_sums.ns[0],
                    (long long)d::work_sums.in_replay[0], (int)said, (int)d::job_run_in_wait());
        d::work_add_n(d::kWorkFront, 2, 13, 7, 0);
        std::printf("work: a run's batch %lld in place %lld\n", (long long)d::work_sums.ns[0], (long long)d::work_sums.in_replay[0]);
        d::pin_depth = 0;
    }
    return 0;
}
"""

EXPECTED_HARNESS = """machine vulkan-release: Vulkan release "renderer":"Vulkan" "release":true
machine vulkan-dev: Vulkan development "renderer":"Vulkan" "release":false
machine d3d12-release-folder: Direct3D 12 development "renderer":"Direct3D 12" "release":false
driver 10de 32.0.15.8157: NVIDIA 581.57
driver 10de 31.0.15.5222: NVIDIA 552.22
driver 8086 32.0.101.9175: Intel Corporation 101.9175
driver 8086 32.0.101.8136: Intel Corporation 101.8136
driver 1002 32.0.21025.10016: AMD 21025.10016
driver 5143 31.0.101.2111: 101.2111
driver 8086 not a version: Intel Corporation not a version
driver 10de 32.0.15: NVIDIA 32.0.15
phases: 100 3 0 0 0 5 0 18 0 0 30 0 42
vram: after 1 present 0
vram: over at the 60th 1 (1 line)
vram: still over at the 120th 1
vram: under, then over again 2 (2 lines)
work: a worker's 5 in place 0
work: a run's 12 in place 7
work: a job run in its wait 23 in place 7 (said so 1, after 0)
work: a run's batch 36 in place 20
"""


def major_minor(version):
    """Longshot-api telemetry/perf summary.go majorMinor: the relay's driver label (its Windows and packed cases first)"""
    m = re.match(r"^10\.0\.\d+", version)
    if m:
        return m.group(0)
    if re.match(r"^0x[0-9a-f]+\n?$", version):
        return version
    m = re.match(r"^((?:[^\d\s]\S*\s+)*)(\d+)(?:\.(\d+))?", version)
    if not m:
        return version or "not known"
    return m.group(1) + m.group(2) + ("." + m.group(3) if m.group(3) else "")


def labels(fails, out):
    """The relay's labels of the drivers the harness named: each as the Vulkan back end's name is labelled, two drivers of a
    maker apart. driver_text adds Windows' version and the back end after the label, in brackets"""
    got = dict(re.findall(r"^driver (\w+ [\w. ]+): (.*)$", out, re.M))
    want = {"10de 32.0.15.8157": "NVIDIA 581.57", "8086 32.0.101.9175": "Intel Corporation 101.9175",
            "8086 32.0.101.8136": "Intel Corporation 101.8136", "1002 32.0.21025.10016": "AMD 21025.10016"}
    for key, label in want.items():
        version = key.split(" ", 1)[1]
        text = "%s (%s, Direct3D 12)" % (got.get(key, ""), version)
        if major_minor(text) != label:
            fails.append("driver %s: the relay labels %r as %r, not %r" % (key, text, major_minor(text), label))
    old = {major_minor("Intel %s (Direct3D 12)" % v) for v in ("32.0.101.9175", "32.0.101.8136")}
    if old != {"Intel 32.0"}:
        fails.append("the relay's label of the old driver text: %s (the port of majorMinor is off)" % sorted(old))


def run(cxx, source, fails):
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-perf-") as temporary:
        folder = Path(temporary)
        (folder / "test.cpp").write_text(source, encoding="utf-8")
        exe = folder / "d3d12_perf_test.exe"
        steps = [[cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(VK), str(folder / "test.cpp"), "-o",
                  str(exe)] + (["-static"] if os.name == "nt" else []),   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
                 [str(exe)]]
        out = ""
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=300)
            out = result.stdout.replace("\r\n", "\n")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                return ""
        if out != EXPECTED_HARNESS:
            fails.append("the harness printed\n%s\nnot\n%s" % (out, EXPECTED_HARNESS))
        return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    menu = wiring(fails)
    report = read(VK / "perf_report.cpp")
    jobs = read(D3D12 / "d3d_jobs.cpp")
    replay = read(D3D12 / "d3d_replay.cpp")
    ran = re.search(r"^static thread_local int ran_in_wait = 0;.*$", jobs, re.M)
    if not ran:
        fails.append("d3d_jobs.cpp: no ran_in_wait (job_wait running the job it waits for): not run")
    else:
        source = HARNESS
        for key, text in (
                ("@@D3D12_RENDERER@@", cut_named(menu, "PerfRenderer perf_renderer() {", "perf_renderer", "d3d12_renderer")),
                ("@@VK_RENDERER@@", cut_named(read(VK / "vk_main.cpp"), "PerfRenderer perf_renderer() {", "perf_renderer",
                                              "vulkan_renderer")),
                ("@@READ_MACHINE@@", block(report, "void read_machine(const char* version) {")),
                ("@@DRIVER_LABEL@@", block(menu, "std::string driver_label(uint32_t vendor, const std::string& version) {")),
                ("@@PERF_PHASES@@", block(menu, "void perf_phases() {")),
                ("@@RAN_IN_WAIT@@", ran.group(0)),
                ("@@JOB_WAIT@@", block(jobs, "void job_wait(const JobRef& j) {")),
                ("@@JOB_RUN_IN_WAIT@@", block(jobs, "bool job_run_in_wait() {")),
                ("@@WORK_ADD@@", block(replay, "void work_add(Work kind, int64_t ns, int64_t amount) {")),
                ("@@WORK_ADD_N@@", block(replay, "void work_add_n(Work kind, int64_t n, int64_t ns, int64_t longest, "
                                                 "int64_t amount) {"))):
            source = source.replace(key, text)
        out = run(args.cxx, source, fails)
        if out:
            labels(fails, out)
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: Direct3D 12 runs send the performance summary, named as theirs, with this back end's phases and events")


if __name__ == "__main__":
    main()
