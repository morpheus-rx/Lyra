"""The Direct3D 12 back end makes the back half of each translation (SPIR-V, then Mesa's DXIL) and its pipelines on worker
threads while the replay goes on, and leaves a draw out meanwhile only by the Vulkan back end's rule.

At a first visit to an area the game's thread stood still for 80 to 120 s: each translation and pipeline was made where a draw
first needed it, one at a time, and Mesa's DXIL was 93% of a translation's time. gpu/d3d12/d3d_jobs.cpp runs jobs on
RX_D3D12_WORKERS threads, each once: oldest first on a worker, or on the thread that waits for one no worker has started.
draw_one leaves a draw out while its program's back half or its pipeline is made only when no stage writes memory and its
targets hold an earlier frame's picture (may_leave_out, as RX_VK_PIPE_SKIP=1); every other draw, dispatch and mesh draw waits.

d3d_jobs.cpp is built whole with a logging stub and run for 0, 1, 3 and 8 workers: each job runs once, what it wrote is there
once job_wait returns or job_done says so, a wait runs a job no worker has started on its own thread while every worker is
busy, one worker takes the jobs oldest first, and with none a push runs its job at once. may_leave_out and what it asks are cut
out of d3d_draw.cpp and run on programs and targets made up here, RX_D3D12_PIPE_SKIP=0 among them. The wiring is read from the
sources: what the replay reads of a program or a pipeline only once it is made, and what marks a target drawn.

    python -I -B tests/test_d3d12_workers.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"

# (the jobs' declarations are cut from the real header, so the pool is built against what the back end sees)
JOBS_HEADER = r"""
#pragma once
#include <atomic>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <mutex>
#ifdef _WIN32
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#define GetCurrentThread() 0
#define SetThreadPriority(t, p) ((void)(t), (void)(p))
#define THREAD_PRIORITY_BELOW_NORMAL 0
#endif
namespace d3d {
inline void logf(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    vfprintf(stderr, fmt, a);
    va_end(a);
    fputc('\n', stderr);
}
inline int env_int(const char* name, int otherwise) {
    const char* v = getenv(name);
    return v && *v ? atoi(v) : otherwise;
}
%(declarations)s
}  // namespace d3d
"""

JOBS_HARNESS = r"""
#include "d3d_internal.h"
#include <chrono>
#include <condition_variable>
#include <random>
#include <thread>
#include <vector>

using namespace d3d;
static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

int main() {
    const int want = env_int("RX_D3D12_WORKERS", -1);
    CHECK(job_done(nullptr), "a null job is done");
    job_wait(nullptr);
    CHECK(job_workers() == -1, "no workers before the first push");
    const std::thread::id main_id = std::this_thread::get_id();
    // (1) each job runs once, and what it wrote is there once a wait returns or job_done says so; waits taken at random
    {
        const int n = 3000;
        std::vector<int> ran(n, 0), value(n, 0);
        std::vector<JobRef> jobs(n);
        std::mt19937 rng(1234);
        for (int i = 0; i < n; i++) {
            const int spin = (int)(rng() % 2000);
            jobs[i] = job_push([&ran, &value, i, spin] {
                volatile int x = 0;
                for (int k = 0; k < spin; k++) x = x + k;
                ran[i]++;
                value[i] = i * 7 + 1;   // (plain stores: job_done and job_wait carry them to the reader)
            });
            if (i == 0) CHECK(job_workers() == want, "%d workers started (want %d)", job_workers(), want);
            if (want == 0) CHECK(job_done(jobs[i]) && ran[i] == 1, "with no workers a push runs its job at once");
            if (rng() % 3 == 0) {
                const int k = (int)(rng() % (unsigned)(i + 1));
                job_wait(jobs[k]);
                CHECK(job_done(jobs[k]), "done once waited for");
                CHECK(ran[k] == 1 && value[k] == k * 7 + 1, "job %d: what it wrote is there after the wait", k);
            }
            if (rng() % 5 == 0) {
                const int k = (int)(rng() % (unsigned)(i + 1));
                if (job_done(jobs[k])) CHECK(ran[k] == 1 && value[k] == k * 7 + 1, "job %d: done, and what it wrote is there", k);
            }
        }
        for (int i = 0; i < n; i++) job_wait(jobs[i]);
        for (int i = 0; i < n; i++) CHECK(ran[i] == 1 && value[i] == i * 7 + 1, "job %d ran %d times", i, ran[i]);
    }
    // (2) a wait for a job no worker has started runs it here, while every worker is busy with another
    if (want > 0) {
        std::mutex m;
        std::condition_variable cv;
        bool release = false;
        int blocked = 0;
        std::vector<JobRef> blockers;
        for (int i = 0; i < want; i++)
            blockers.push_back(job_push([&] {
                std::unique_lock<std::mutex> lk(m);
                blocked++;
                cv.notify_all();
                cv.wait(lk, [&] { return release; });
            }));
        {
            std::unique_lock<std::mutex> lk(m);
            const bool all = cv.wait_for(lk, std::chrono::seconds(20), [&] { return blocked == want; });
            CHECK(all, "every worker took a blocker (%d of %d)", blocked, want);
        }
        std::thread::id where;
        JobRef x = job_push([&where] { where = std::this_thread::get_id(); });
        auto returned = std::make_shared<std::atomic<bool>>(false);
        std::thread([returned] {   // (a wait that queues behind the busy workers never returns: told, not hung)
            for (int i = 0; i < 2000 && !returned->load(); i++) std::this_thread::sleep_for(std::chrono::milliseconds(10));
            if (returned->load()) return;
            fprintf(stderr, "FAIL: a wait for a job no worker has started waited behind the busy workers instead of running it\n");
            fflush(stderr);
            std::_Exit(1);
        }).detach();
        job_wait(x);
        *returned = true;
        CHECK(job_done(x) && where == main_id, "a job no worker started runs on the thread that waits for it");
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        for (const JobRef& b : blockers) job_wait(b);
    }
    // (3) one worker: oldest first (watched with job_done, which never runs a job here as a wait would)
    if (want == 1) {
        std::mutex m;
        std::vector<int> order;
        std::vector<JobRef> jobs;
        for (int i = 0; i < 200; i++)
            jobs.push_back(job_push([&m, &order, i] {
                std::lock_guard<std::mutex> lk(m);
                order.push_back(i);
            }));
        const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(20);
        while (!job_done(jobs.back()) && std::chrono::steady_clock::now() < until)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        std::vector<int> seen;
        {
            std::lock_guard<std::mutex> lk(m);
            seen = order;
        }
        bool sorted = seen.size() == 200;
        for (size_t i = 0; sorted && i < seen.size(); i++) sorted = seen[i] == (int)i;
        CHECK(sorted, "one worker runs the jobs in the order they were pushed (%zu run when the last was done)", seen.size());
        for (const JobRef& j : jobs) job_wait(j);
    }
    if (!fails) printf("ok: %d workers\n", want);
    fflush(stdout);
    fflush(stderr);
    std::_Exit(fails ? 1 : 0);   // (the workers wait on the pool's statics, never stopped: no destructors run under them)
}
"""

RULE_HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

typedef unsigned UINT;
struct Desc { bool is_written = false; };
struct Info {
    bool stores_global_memory = false;
    std::vector<Desc> storage_buffers_descriptors, image_buffer_descriptors, image_descriptors;
};
struct Stage { Info info; };
struct Program { std::vector<Stage> stages; };
struct Target { int64_t first_present = -1; };
struct DrawTargets { UINT nrt = 0; Target* ct[8]{}; Target* ds = nullptr; };
static int64_t presents = 0;
void frame_info(int64_t* p, int64_t*, int*, int*) { *p = presents; }
int env_int(const char* name, int otherwise) {
    const char* v = getenv(name);
    return v && *v ? atoi(v) : otherwise;
}
#include "rule.inc"

static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

int main(int argc, char** argv) {
    const bool wait_all = argc > 1;   // (run with RX_D3D12_PIPE_SKIP=0)
    presents = 5;
    Program plain;
    plain.stages.resize(2);
    plain.stages[0].info.storage_buffers_descriptors.resize(2);   // (read, not written)
    plain.stages[1].info.image_descriptors.resize(1);
    Target old_t, new_t, never_t, old_ds;
    old_t.first_present = 3, new_t.first_present = 5, old_ds.first_present = 0;
    DrawTargets old_color, new_color, never_color, depth_only, mixed, gap;
    old_color.nrt = 1, old_color.ct[0] = &old_t;
    new_color.nrt = 1, new_color.ct[0] = &new_t;
    never_color.nrt = 1, never_color.ct[0] = &never_t;
    depth_only.ds = &old_ds;
    mixed.nrt = 2, mixed.ct[0] = &new_t, mixed.ct[1] = &old_t;
    gap.nrt = 2, gap.ct[0] = &new_t;   // (slot 1 unattached)
    if (wait_all) {
        CHECK(!may_leave_out(old_color, plain), "RX_D3D12_PIPE_SKIP=0: no draw is left out");
        CHECK(!may_leave_out(depth_only, plain), "RX_D3D12_PIPE_SKIP=0: no draw is left out");
    } else {
        CHECK(may_leave_out(old_color, plain), "a draw that writes no memory, on a target an earlier frame drew, may be left out");
        CHECK(may_leave_out(depth_only, plain), "on a depth target an earlier frame drew, too");
        CHECK(may_leave_out(mixed, plain), "one target of an earlier frame's picture is enough");
        CHECK(!may_leave_out(new_color, plain), "not on a target this frame first drew");
        CHECK(!may_leave_out(never_color, plain), "not on a target never drawn");
        CHECK(!may_leave_out(gap, plain), "not on new targets with a gap among them");
        DrawTargets none;
        CHECK(!may_leave_out(none, plain), "not with no target at all");
        presents = 3;
        CHECK(!may_leave_out(old_color, plain), "not in the frame the target was first drawn in");
        presents = 5;
        for (int k = 0; k < 4; k++) {
            Program w = plain;
            Info& info = w.stages[1].info;
            if (k == 0) info.stores_global_memory = true;
            if (k == 1) info.storage_buffers_descriptors.resize(3), info.storage_buffers_descriptors[2].is_written = true;
            if (k == 2) info.image_buffer_descriptors.resize(1), info.image_buffer_descriptors[0].is_written = true;
            if (k == 3) info.image_descriptors[0].is_written = true;
            CHECK(!may_leave_out(old_color, w), "a draw that writes memory (case %d) is never left out", k);
            CHECK(!may_leave_out(depth_only, w), "a draw that writes memory (case %d) is never left out", k);
        }
    }
    if (fails) return 1;
    printf("ok: the leave-out rule%s\n", wait_all ? " (RX_D3D12_PIPE_SKIP=0)" : "");
    return 0;
}
"""


def order(text, marks, fails, what):
    """Each mark found after the one before it"""
    at = 0
    for m in marks:
        at = text.find(m, at)
        if at < 0:
            fails.append("%s (not found in this order: %s)" % (what, m))
            return
        at += len(m)


def wiring(fails):
    draw_src = (D3D12 / "d3d_draw.cpp").read_text(encoding="utf-8")
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    replay = (D3D12 / "d3d_replay.cpp").read_text(encoding="utf-8")
    texture = (D3D12 / "d3d_texture.cpp").read_text(encoding="utf-8")
    switches = (ROOT / "gpu" / "vk" / "switches.def").read_text(encoding="utf-8")
    # draw_one: the program and the pipeline read once made; left out meanwhile only when may_leave_out says so
    draw = block(draw_src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    order(draw, ["const Program* p = program_for(s, false, tg.types);", "if (!program_made(*p)) {",
                 "if (skippable()) return left_pending(", "program_wait(*p);", "if (p->failed) return left(",
                 "input_layout(s, p->vertex_inputs, &il);", "Pipe* pipe = graphics_pipeline(", "if (!pipe_made(*pipe)) {",
                 "if (skippable()) return left_pending(", "pipe_wait(*pipe);", "ID3D12PipelineState* pso = pipe->pso.get();"],
          fails, "draw_one: its program, then its pipeline, each waited for unless the draw may be left out, and read once made")
    if "may_skip = may_leave_out(tg, *p) ? 1 : 0;" not in draw:
        fails.append("draw_one: whether it may be left out is may_leave_out's answer")
    if len(re.findall(r"return left_pending\(", draw)) != 2:
        fails.append("draw_one: left out for a program or pipeline being made in two places only")
    # dispatch_one: always waits, then reads
    disp = block(draw_src, "static bool dispatch_one(const State& s, uint64_t indirect = 0) {")
    order(disp, ["const Program* p = program_for(s, true, no_types);", "program_wait(*p)", "!p->failed",
                 "Pipe* pipe = translated ? compute_pipeline(*p) : nullptr;", "pipe_wait(*pipe);", "pipe->pso.get()"],
          fails, "dispatch_one: a dispatch waits for its program and its pipeline before reading them")
    if "left_pending" in disp:
        fails.append("dispatch_one: a dispatch writes memory: never left out for work in progress")
    # mesh_one: its three pipelines pushed, then each waited for before any is read
    mesh = block(draw_src, "static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {")
    first_read = mesh.find("->pso.get()")
    waits = [m.start() for m in re.finditer(r"pipe_wait\(", mesh)]
    if len(waits) != 2 or first_read < 0 or max(waits) > first_read or "left_pending" in mesh:
        fails.append("mesh_one: its pipelines all waited for before one is read, and the draw never left out meanwhile")
    # the pipelines: made on the workers, with nothing of the draw's by reference
    for marker in ("Pipe* graphics_pipeline(const Program& p, const Fixed& fx, const InputLayout& il,",
                   "Pipe* stage_pipeline(const Stage& st, uint64_t key) {"):
        body = block(draw_src, marker)
        if "job_push([pe, d, " not in body or "job_push([&" in body:
            fails.append("%s: made on a worker from copies (no capture by reference)" % marker.split("(")[0])
    if "d.InputLayout = {pe->e, il.n};" not in block(draw_src, "Pipe* graphics_pipeline(const Program& p,"):
        fails.append("graphics_pipeline: the input elements the worker reads are the pipeline's own copy")
    rule = block(draw_src, "bool may_leave_out(const DrawTargets& g, const Program& p) {")
    if 'env_int("RX_D3D12_PIPE_SKIP", 1) == 0' not in rule:
        fails.append("may_leave_out: RX_D3D12_PIPE_SKIP=0 waits for everything")
    # targets: a draw's and the game's clears mark them drawn
    bind = block(draw_src, "void bind_targets(ID3D12GraphicsCommandList* l, const State& s, const DrawTargets& g,")
    if "target_rendered(g.ct[i])" not in bind or "target_rendered(g.ds)" not in bind:
        fails.append("bind_targets: the colour and depth targets a draw writes are marked drawn (target_rendered)")
    for marker in ("void clear_color(Queue& q, const nvn_p_clear_color& c) {", "void clear_ds(Queue& q, const nvn_p_clear_ds& c) {",
                   "void clear_tex(const nvn_p_clear_tex& c) {"):
        body = block(replay, marker)
        cleared = body.find("Clear")
        if not (0 <= body.find("target_rendered(t);") < body.rfind("->Clear")) or cleared < 0:
            fails.append("%s: the target it clears is marked drawn" % marker.split("(")[0])
    marked = block(texture, "void target_rendered(Target* t) {")
    if "t->first_present >= 0) return;" not in marked or "frame_info(&t->first_present" not in marked:
        fails.append("target_rendered: the present a target was first written at, kept once")
    # programs: what the replay reads of one being made
    pf = block(shader, "const Program* program_for(const State& s, bool compute, const uint8_t color_types[8]) {")
    rest = pf[pf.index("if (compute ? !stage_code[5] : !stage_code[0]) return nullptr;"):]
    if "if (program_made(*p) && p->failed) return nullptr;" not in rest or re.search(r"(?<!&& )p->failed\) return nullptr", rest):
        fails.append("program_for: a variant's failed is read only once it is made")
    if "return made->making || !made->failed ? made : nullptr;" not in rest:
        fails.append("program_for: a program just pushed to the workers is returned without reading its failed")
    back = block(shader, "void translate_back(Program& p, Back& b) {")
    for written in (r"\.info\s*=[^=]", r"\.nvn_stage\s*=[^=]", r"\.c1\s*=[^=]", r"\banswers\b", r"\.stages\.(push_back|emplace|resize|clear)"):
        if re.search(written, back):
            fails.append("translate_back: writes what the replay reads while it runs (%s)" % written)
    into = block(shader, "void translate_into(Program& p, const State& s,")
    if "job_push([&" in into or "p.making = job_push([pp, back] { translate_back(*pp, *back); });" not in into:
        fails.append("translate_into: the back half pushed with the program and its own Back, nothing by reference")
    made = block(shader, "bool program_made(const Program& p) {")
    if "return job_done(p.making);" not in made:
        fails.append("program_made: the back half's job is done")
    # the switches
    for name in ("RX_D3D12_WORKERS", "RX_D3D12_PIPE_SKIP"):
        if not re.search(r"^SW\(%s," % name, switches, re.M):
            fails.append("gpu/vk/switches.def: a row for %s" % name)
    return draw_src


def run(command, env=None):
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=300, env=env)
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    draw_src = wiring(fails)
    internal = (D3D12 / "d3d_internal.h").read_text(encoding="utf-8")
    declarations = between(internal, "// ---- d3d_jobs.cpp: the workers ----", "// ---- d3d_present.cpp")
    rule = "\n".join(block(draw_src, marker) for marker in (
        "bool stage_writes_memory(const Stage& st) {", "bool targets_persistent(const DrawTargets& g) {",
        "bool may_leave_out(const DrawTargets& g, const Program& p) {"))
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-workers-") as temporary:
        folder = Path(temporary)
        (folder / "d3d_internal.h").write_text(JOBS_HEADER % {"declarations": declarations}, encoding="utf-8")
        (folder / "jobs.cpp").write_text((D3D12 / "d3d_jobs.cpp").read_text(encoding="utf-8"), encoding="utf-8")
        (folder / "jobs_test.cpp").write_text(JOBS_HARNESS, encoding="utf-8")
        (folder / "rule.inc").write_text(rule + "\n", encoding="utf-8")
        (folder / "rule_test.cpp").write_text(RULE_HARNESS, encoding="utf-8")
        jobs_exe, rule_exe = folder / "d3d12_jobs_test.exe", folder / "d3d12_rule_test.exe"
        common = [args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder)]
        if run(common + [str(folder / "jobs.cpp"), str(folder / "jobs_test.cpp"), "-o", str(jobs_exe)] + static):
            fails.append("the job pool does not build")
        else:
            for workers in ("0", "1", "3", "8"):
                env = dict(os.environ, RX_D3D12_WORKERS=workers)
                if run([str(jobs_exe)], env):
                    fails.append("the job pool with %s workers" % workers)
        if run(common + ["-Wno-unused-parameter", str(folder / "rule_test.cpp"), "-o", str(rule_exe)] + static):
            fails.append("may_leave_out does not build")
        else:
            env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_PIPE_SKIP"}
            if run([str(rule_exe)], env):
                fails.append("the leave-out rule")
            if run([str(rule_exe), "wait-all"], dict(env, RX_D3D12_PIPE_SKIP="0")):
                fails.append("the leave-out rule with RX_D3D12_PIPE_SKIP=0")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: translations' back halves and pipelines are made on the workers, and draws left out by the Vulkan back end's rule")


if __name__ == "__main__":
    main()
