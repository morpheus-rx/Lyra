"""The Direct3D 12 back end makes the back half of each translation (SPIR-V, then Mesa's DXIL) and its pipelines on worker
threads while the replay goes on, and leaves draws and dispatches out meanwhile by the Vulkan back end's rules.

At a first visit to an area the game's thread stood still for 80 to 120 s: each translation and pipeline was made where a draw
first needed it, one at a time, and Mesa's DXIL was 93% of a translation's time. gpu/d3d12/d3d_jobs.cpp runs jobs on
RX_D3D12_WORKERS threads, each once: oldest first on a worker (an urgent one, a dispatch's pipeline, ahead), or on the thread
that waits for one no worker has started; job_wait_for waits a while and never runs one. A draw is left out while its program's
back half or its pipeline is made only when no stage writes memory and its targets hold an earlier frame's picture
(may_leave_out, as RX_VK_PIPE_SKIP=1), else it waits. A dispatch waits for its program, and for its pipeline only 50 ms if it
started it (compute_pipe_ready, as the Vulkan back end's dispatch); a mesh draw is left out while its task and mesh stages'
pipelines are made (mesh_pipes_ready, as fallback_pipelines_ready), and its list's depth-only draw while its colour draw is
(mesh_role, mesh_list_hold, as fallback_role_of). A mesh program's translation is split as a draw's program's: its front end
on the replay's thread (translate_mesh_into), its stages' SPIR-V and DXIL on a worker (translate_mesh_back), the program kept
in the cache by the last of its halves, that one and the native one (mesh_half_done); its draw is left out meanwhile as
may_leave_out says, which counts the task and mesh stages' writes too, its list held as for its pipelines, else it waits.

d3d_jobs.cpp is built whole with a logging stub and run for 0, 1, 3 and 8 workers: each job runs once, what it wrote is there
once job_wait returns or job_done says so, a wait runs a job no worker has started on its own thread while every worker is
busy, job_wait_for does not, one worker takes the jobs oldest first, an urgent one first of all and one hurried (job_hurry)
ahead of those queued before it, and with none a push runs its job at once. The idle lane (job_push_idle): each of its works runs once, on a worker (with none, at once where it is
pushed), kIdleMost at a time at most, behind a job queued after it, and the other workers take jobs meanwhile. compute_pipe_ready and mesh_pipes_ready are cut out of d3d_draw.cpp and built with it, on jobs made to finish
quickly, slowly or never meanwhile. may_leave_out, mesh_role and the hold are cut out and run on programs, states and targets
made up here, RX_D3D12_PIPE_SKIP=0 and RX_D3D12_FALLBACK_DEPTH_HOLD=0 among them. mesh_half_done is cut out of
d3d_shader.cpp and run on two threads, a half each, many times: the program is kept once, by the last, with both halves' work;
with one half, once; a failure kept as failed, but not the preparation's. The wiring is read from the sources: what the replay reads of a program or a pipeline only once it is
made, what a back half leaves alone, what marks a target drawn, and that a colour mesh draw holds its list at each place
it is left out while its program or a pipeline is made (its read-only depth pipeline's too: mesh_one is too wide to cut
out and run).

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
#include <chrono>
#include <cstdarg>
#include <cstdint>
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
#define THREAD_PRIORITY_LOWEST 0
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
inline void thread_named(const wchar_t*) {}   // (the worker's name for the host's sampler: d3d_device.cpp)
enum Work { kWorkWaitPipeline };
inline void work_add(Work, int64_t, int64_t = 0) {}
inline int64_t work_clock() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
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
    job_hurry(nullptr);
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
        // (2b) a wait that may give up: never runs the job here, and sees it done once a worker has run it
        std::atomic<int> ran_y{0};
        std::thread::id where_y;
        JobRef y = job_push([&ran_y, &where_y] { where_y = std::this_thread::get_id(); ran_y++; });
        const auto t0 = std::chrono::steady_clock::now();
        const bool done_y = job_wait_for(y, 40);
        const double waited = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        CHECK(!done_y && !job_done(y) && ran_y.load() == 0, "job_wait_for does not run a job no worker has started");
        CHECK(waited >= 30 && waited < 5000, "job_wait_for waits as long as it is told (%.0f ms of 40)", waited);
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        CHECK(job_wait_for(y, 20000) && ran_y.load() == 1 && where_y != main_id, "job_wait_for sees it done once a worker ran it");
        for (const JobRef& b : blockers) job_wait(b);
    } else {
        int ran_z = 0;
        JobRef z = job_push([&ran_z] { ran_z++; });
        CHECK(job_wait_for(z, 0) && ran_z == 1, "with no workers job_wait_for finds the job done (run at its push)");
        job_hurry(z);
        CHECK(job_done(z) && ran_z == 1, "with no workers job_hurry leaves a job run at its push as it is");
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
        // (3b) an urgent job goes ahead of those queued before it: the worker held by a blocker meanwhile
        std::condition_variable cv;
        bool release = false, entered = false;
        JobRef blocker = job_push([&] {
            std::unique_lock<std::mutex> lk(m);
            entered = true;
            cv.notify_all();
            cv.wait(lk, [&] { return release; });
        });
        {
            std::unique_lock<std::mutex> lk(m);
            CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return entered; }), "the worker took the blocker");
            order.clear();
        }
        std::vector<JobRef> later;
        for (int i : {1, 2, 3})
            later.push_back(job_push([&m, &order, i] {
                std::lock_guard<std::mutex> lk(m);
                order.push_back(i);
            }, i == 3));
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        const auto until2 = std::chrono::steady_clock::now() + std::chrono::seconds(20);
        while (!(job_done(later[0]) && job_done(later[1]) && job_done(later[2])) && std::chrono::steady_clock::now() < until2)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        {
            std::lock_guard<std::mutex> lk(m);
            CHECK(order == std::vector<int>({3, 1, 2}), "an urgent job runs ahead of the jobs queued before it");
        }
        job_wait(blocker);
        // (3c) a job hurried (job_hurry) goes ahead of those queued before it, as an urgent one; the running one and a done
        // one are left as they are
        {
            std::lock_guard<std::mutex> lk(m);
            release = false, entered = false;
        }
        JobRef holder = job_push([&] {
            std::unique_lock<std::mutex> lk(m);
            entered = true;
            cv.notify_all();
            cv.wait(lk, [&] { return release; });
        });
        {
            std::unique_lock<std::mutex> lk(m);
            CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return entered; }), "the worker took the second blocker");
            order.clear();
        }
        std::vector<JobRef> queued;
        for (int i : {1, 2, 3, 4})
            queued.push_back(job_push([&m, &order, i] {
                std::lock_guard<std::mutex> lk(m);
                order.push_back(i);
            }));
        job_hurry(queued[2]);
        job_hurry(queued[2]);   // (again: first still)
        job_hurry(holder);      // (running: as it is)
        CHECK(!job_done(holder), "job_hurry does not run the job it hurries");
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        const auto until3 = std::chrono::steady_clock::now() + std::chrono::seconds(20);
        while (!(job_done(queued[0]) && job_done(queued[1]) && job_done(queued[2]) && job_done(queued[3])) &&
               std::chrono::steady_clock::now() < until3)
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        {
            std::lock_guard<std::mutex> lk(m);
            CHECK(order == std::vector<int>({3, 1, 2, 4}), "a job hurried runs ahead of the jobs queued before it, once");
        }
        job_hurry(queued[0]);   // (done: nothing)
        job_wait(holder);
        {
            std::lock_guard<std::mutex> lk(m);
            CHECK(order.size() == 4, "a job hurried after it ran does not run again");
        }
    }
    // (4) the idle lane: each of its works runs once, on a worker (with none, at once where it is pushed), IDLE_MOST at a
    // time at most
    {
        std::mutex m;
        std::condition_variable cv;
        int ran = 0, running = 0, most = 0;
        bool here = false;
        const int n = 12;
        for (int i = 0; i < n; i++)
            job_push_idle([&] {
                {
                    std::lock_guard<std::mutex> lk(m);
                    most = std::max(most, ++running);
                    here = here || std::this_thread::get_id() == main_id;
                }
                if (want > 0) std::this_thread::sleep_for(std::chrono::milliseconds(15));
                std::lock_guard<std::mutex> lk(m);
                running--;
                ran++;
                cv.notify_all();
            });
        std::unique_lock<std::mutex> lk(m);
        CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return ran == n; }), "the idle lane ran %d of its %d", ran, n);
        CHECK(most <= IDLE_MOST, "the idle lane ran %d at once (%d at most)", most, IDLE_MOST);
        if (want == 0) CHECK(here, "with no workers the idle lane's work runs at once, where it is pushed");
        else CHECK(!here, "the idle lane's work runs on the workers");
    }
    // (4b) one worker: a job runs ahead of the idle lane's work pushed before it
    if (want == 1) {
        std::mutex m;
        std::condition_variable cv;
        bool release = false, entered = false;
        std::vector<int> order;
        JobRef blocker = job_push([&] {
            std::unique_lock<std::mutex> lk(m);
            entered = true;
            cv.notify_all();
            cv.wait(lk, [&] { return release; });
        });
        {
            std::unique_lock<std::mutex> lk(m);
            CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return entered; }), "the worker took the blocker");
        }
        job_push_idle([&] {
            std::lock_guard<std::mutex> lk(m);
            order.push_back(0);
            cv.notify_all();
        });
        JobRef job = job_push([&] {
            std::lock_guard<std::mutex> lk(m);
            order.push_back(1);
            cv.notify_all();
        });
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        {
            std::unique_lock<std::mutex> lk(m);
            CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return order.size() == 2; }), "the job and the idle work ran");
            CHECK(order == std::vector<int>({1, 0}), "a job runs ahead of the idle lane's work pushed before it");
        }
        job_wait(blocker);
        job_wait(job);
    }
    // (4c) more workers than the idle lane takes: while its work runs, the others take the jobs
    if (want > IDLE_MOST) {
        std::mutex m;
        std::condition_variable cv;
        bool release = false;
        int entered = 0, left = 0;
        for (int i = 0; i < IDLE_MOST + 1; i++)
            job_push_idle([&] {
                std::unique_lock<std::mutex> lk(m);
                entered++;
                cv.notify_all();
                cv.wait(lk, [&] { return release; });
                left++;
                cv.notify_all();
            });
        {
            std::unique_lock<std::mutex> lk(m);
            CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return entered == IDLE_MOST; }), "the idle lane took %d",
                  entered);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(50));   // (time for a worker to take one more, which it must not)
        {
            std::lock_guard<std::mutex> lk(m);
            CHECK(entered == IDLE_MOST, "the idle lane ran %d at once with workers free (%d at most)", entered, IDLE_MOST);
        }
        std::atomic<bool> ran{false};
        JobRef j = job_push([&ran] { ran = true; });
        const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(20);
        while (!job_done(j) && std::chrono::steady_clock::now() < until) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        CHECK(job_done(j) && ran, "a job runs on a free worker while the idle lane's work runs");
        {
            std::lock_guard<std::mutex> lk(m);
            release = true;
        }
        cv.notify_all();
        std::unique_lock<std::mutex> lk(m);
        CHECK(cv.wait_for(lk, std::chrono::seconds(20), [&] { return left == IDLE_MOST + 1; }), "the idle lane's work ran (%d)",
              left);
    }
    if (!fails) printf("ok: %d workers\n", want);
    fflush(stdout);
    fflush(stderr);
    std::_Exit(fails ? 1 : 0);   // (the workers wait on the pool's statics, never stopped: no destructors run under them)
}
"""

# (compute_pipe_ready and mesh_pipes_ready, with pipe_made and pipe_wait, cut out of d3d_draw.cpp and built with d3d_jobs.cpp:
# RX_D3D12_WORKERS=2, the jobs made to finish at once, soon, or when the test lets them)
PIPES_HARNESS = r"""
#include "d3d_internal.h"
#include <condition_variable>
#include <cstring>
#include <thread>
#include <vector>

namespace d3d {
struct Pipe { JobRef job; };
struct Program { std::vector<int> mesh_cs; };
struct DrawTargets { int none = 0; };
static bool leave_flag = false;   // (what may_leave_out answers here)
bool may_leave_out(const DrawTargets&, const Program&) { return leave_flag; }
#include "pipes.inc"
}  // namespace d3d

using namespace d3d;
static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL: " __VA_ARGS__); fputc('\n', stderr); } } while (0)

struct Gate {   // (jobs that hold their worker until opened)
    std::mutex m;
    std::condition_variable cv;
    bool open = false;
    int entered = 0;
    void pass() {
        std::unique_lock<std::mutex> lk(m);
        entered++;
        cv.notify_all();
        cv.wait(lk, [&] { return open; });
    }
    void release() {
        {
            std::lock_guard<std::mutex> lk(m);
            open = true;
        }
        cv.notify_all();
    }
    bool wait_entered(int n) {
        std::unique_lock<std::mutex> lk(m);
        return cv.wait_for(lk, std::chrono::seconds(20), [&] { return entered >= n; });
    }
};
static double ms_since(std::chrono::steady_clock::time_point t0) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
}
static Pipe made_pipe() {
    Pipe pe;
    pe.job = job_push([] {});
    job_wait(pe.job);
    return pe;
}
static Pipe held_pipe(const std::shared_ptr<Gate>& g) {   // (on a worker, held there)
    Pipe pe;
    pe.job = job_push([g] { g->pass(); });
    return pe;
}

int main(int argc, char** argv) {
    const bool wait_all = argc > 1 && !strcmp(argv[1], "wait-all");   // (run with RX_D3D12_PIPE_SKIP=0)
    std::thread([] {   // (a wait for a job held for good: one failure, not a check that never ends)
        std::this_thread::sleep_for(std::chrono::seconds(60));
        fprintf(stderr, "FAIL: still running after 60 s: a wait for a pipeline that is never made\n");
        fflush(stderr);
        std::_Exit(3);
    }).detach();
    const std::thread::id main_id = std::this_thread::get_id();
    using clock = std::chrono::steady_clock;
    {   // a made one is ready, fresh or not
        const Pipe pe = made_pipe();
        CHECK(compute_pipe_ready(pe, true, false) && compute_pipe_ready(pe, false, false), "a made pipeline is ready");
    }
    {   // a quick one: the dispatch that started it waits for it
        Pipe pe;
        pe.job = job_push([] { std::this_thread::sleep_for(std::chrono::milliseconds(5)); });
        CHECK(compute_pipe_ready(pe, true, false), "a pipeline made within 50 ms is waited for by the dispatch that started it");
    }
    {   // a slow one: 50 ms for the dispatch that started it, none for a later one; ready once made
        auto g = std::make_shared<Gate>();
        const Pipe pe = held_pipe(g);
        CHECK(g->wait_entered(1), "a worker took the held job");
        auto t0 = clock::now();
        bool ready = compute_pipe_ready(pe, true, false);
        double ms = ms_since(t0);
        CHECK(!ready && ms >= 40 && ms < 5000, "a slow pipeline: the dispatch that started it waits 50 ms, then is left out (%.0f ms)", ms);
        t0 = clock::now();
        ready = compute_pipe_ready(pe, false, false);
        ms = ms_since(t0);
        CHECK(!ready && ms < 30, "a later dispatch is left out at once (%.0f ms)", ms);
        g->release();
        job_wait(pe.job);
        CHECK(compute_pipe_ready(pe, false, false), "ready once made");
    }
    {   // queued behind busy workers: left out, and not made on the dispatch's thread
        auto g = std::make_shared<Gate>();
        const Pipe b1 = held_pipe(g), b2 = held_pipe(g);
        CHECK(g->wait_entered(2), "both workers took a held job");
        auto where = std::make_shared<std::thread::id>();
        Pipe pe;
        pe.job = job_push([where] { *where = std::this_thread::get_id(); });
        CHECK(!compute_pipe_ready(pe, true, false) && !job_done(pe.job), "queued behind busy workers: left out, not made here");
        g->release();
        CHECK(job_wait_for(pe.job, 20000) && *where != main_id, "made by a worker once one is free");
        job_wait(b1.job), job_wait(b2.job);
    }
    {   // wait: a held one is waited for until made; one queued behind busy workers is made here
        auto g = std::make_shared<Gate>();
        const Pipe pe = held_pipe(g);
        CHECK(g->wait_entered(1), "a worker took the held job");
        std::thread opener([g] {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            g->release();
        });
        const auto t0 = clock::now();
        const bool ready = compute_pipe_ready(pe, false, true);
        const double ms = ms_since(t0);
        opener.join();
        CHECK(ready && job_done(pe.job) && ms >= 80, "wait: waited for until made (%.0f ms)", ms);
        auto g2 = std::make_shared<Gate>();
        const Pipe b1 = held_pipe(g2), b2 = held_pipe(g2);
        CHECK(g2->wait_entered(2), "both workers took a held job");
        auto where = std::make_shared<std::thread::id>();
        Pipe q;
        q.job = job_push([where] { *where = std::this_thread::get_id(); });
        CHECK(compute_pipe_ready(q, false, true) && *where == main_id, "wait: one no worker has started is made here");
        g2->release();
        job_wait(b1.job), job_wait(b2.job);
    }
    // mesh_pipes_ready: the task and mesh stages' as a dispatch's, the draw's own as a draw's
    const DrawTargets tg{};
    Program p;
    p.mesh_cs.resize(2);
    {
        Pipe own = made_pipe(), c0 = made_pipe(), c1 = made_pipe();
        Pipe* const cp[2] = {&c0, &c1};
        const bool fresh[2]{};
        CHECK(mesh_pipes_ready(tg, p, own, cp, fresh), "all made: ready");
    }
    {   // a mesh stage's being made
        auto g = std::make_shared<Gate>();
        Pipe own = made_pipe(), c0 = made_pipe(), c1 = held_pipe(g);
        CHECK(g->wait_entered(1), "a worker took the held job");
        Pipe* const cp[2] = {&c0, &c1};
        const bool fresh[2]{};
        if (!wait_all) {
            leave_flag = false;
            CHECK(!mesh_pipes_ready(tg, p, own, cp, fresh), "a task or mesh stage's pipeline being made: left out, whatever the targets");
            g->release();
        } else {
            std::thread opener([g] {
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
                g->release();
            });
            CHECK(mesh_pipes_ready(tg, p, own, cp, fresh) && job_done(c1.job), "RX_D3D12_PIPE_SKIP=0: a mesh stage's pipeline waited for");
            opener.join();
        }
        job_wait(c1.job);
    }
    {   // the draw's own being made: left out when the draw may be, else waited for
        auto g = std::make_shared<Gate>();
        Pipe own = held_pipe(g), c0 = made_pipe(), c1 = made_pipe();
        CHECK(g->wait_entered(1), "a worker took the held job");
        Pipe* const cp[2] = {&c0, &c1};
        const bool fresh[2]{};
        if (!wait_all) {
            leave_flag = true;
            CHECK(!mesh_pipes_ready(tg, p, own, cp, fresh), "its own pipeline being made, a draw that may be left out: left out");
        }
        leave_flag = false;
        std::thread opener([g] {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
            g->release();
        });
        CHECK(mesh_pipes_ready(tg, p, own, cp, fresh) && job_done(own.job), "its own pipeline being made, a draw that may not be left out: waited for");
        opener.join();
    }
    if (!fails) printf("ok: when a dispatch's and a mesh draw's pipelines are ready%s\n", wait_all ? " (RX_D3D12_PIPE_SKIP=0)" : "");
    fflush(stdout);
    fflush(stderr);
    std::_Exit(fails ? 1 : 0);
}
"""

RULE_HARNESS = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>
#include <vector>

typedef unsigned UINT;
typedef int BOOL;
typedef unsigned char UINT8;
enum D3D12_DEPTH_WRITE_MASK { D3D12_DEPTH_WRITE_MASK_ZERO = 0, D3D12_DEPTH_WRITE_MASK_ALL = 1 };
struct RenderTargetBlend { UINT8 RenderTargetWriteMask = 0; };
struct D3D12_BLEND_DESC { BOOL IndependentBlendEnable = 0; RenderTargetBlend RenderTarget[8]; };
struct D3D12_DEPTH_STENCIL_DESC { BOOL DepthEnable = 0; D3D12_DEPTH_WRITE_MASK DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ZERO; };
struct Fixed { D3D12_BLEND_DESC blend; D3D12_DEPTH_STENCIL_DESC depth; };
struct Desc { bool is_written = false; };
struct Info {
    bool stores_global_memory = false;
    std::vector<Desc> storage_buffers_descriptors, image_buffer_descriptors, image_descriptors;
};
struct Stage { Info info; };
struct Program { std::vector<Stage> stages, mesh_cs; };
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

static void mesh_roles(bool hold_on) {   // (mesh_role and the hold: the Vulkan back end's fallback_role_of, fallback_list_hold)
    presents = 10;
    Program plain;
    plain.stages.resize(2);
    Target t, ds;
    DrawTargets colour, depth_only, both, gap;
    colour.nrt = 1, colour.ct[0] = &t;
    depth_only.ds = &ds;
    both.nrt = 1, both.ct[0] = &t, both.ds = &ds;
    gap.nrt = 2, gap.ct[1] = &t;   // (slot 0 unattached)
    Fixed writes_colour, writes_depth, writes_none, independent;
    writes_colour.blend.RenderTarget[0].RenderTargetWriteMask = 0xF;
    writes_depth.depth.DepthEnable = 1, writes_depth.depth.DepthWriteMask = D3D12_DEPTH_WRITE_MASK_ALL;
    writes_none.depth.DepthEnable = 1;   // (tested, not written)
    independent.blend.IndependentBlendEnable = 1, independent.blend.RenderTarget[1].RenderTargetWriteMask = 0x1;
    const uint64_t list = 0x1000;
    if (!hold_on) {
        CHECK(mesh_role(plain, writes_colour, colour, list) == MeshRole::None, "RX_D3D12_FALLBACK_DEPTH_HOLD=0: no role");
        CHECK(mesh_role(plain, writes_depth, depth_only, list) == MeshRole::None, "RX_D3D12_FALLBACK_DEPTH_HOLD=0: no role");
        return;
    }
    CHECK(mesh_role(plain, writes_colour, colour, list) == MeshRole::Colour, "a draw that writes a colour target: Colour");
    CHECK(mesh_role(plain, writes_colour, gap, list) == MeshRole::Colour, "one blend for every target: its mask counts for slot 1");
    CHECK(mesh_role(plain, independent, gap, list) == MeshRole::Colour, "independent blends: slot 1's own mask");
    CHECK(mesh_role(plain, independent, colour, list) == MeshRole::None, "independent blends: slot 0's mask is 0, nothing written");
    CHECK(mesh_role(plain, writes_depth, depth_only, list) == MeshRole::DepthOnly, "a draw that writes depth alone: DepthOnly");
    CHECK(mesh_role(plain, writes_depth, both, list) == MeshRole::DepthOnly, "colour masked off, depth written: DepthOnly");
    CHECK(mesh_role(plain, writes_none, depth_only, list) == MeshRole::None, "depth tested, not written: none");
    CHECK(mesh_role(plain, writes_depth, colour, list) == MeshRole::None, "depth written with no depth target: none");
    CHECK(mesh_role(plain, writes_colour, colour, 0) == MeshRole::None, "a direct draw (no list): none");
    Program w = plain;
    w.stages[1].info.stores_global_memory = true;
    CHECK(mesh_role(w, writes_colour, colour, list) == MeshRole::None, "a draw that writes memory: none");
    // the hold: 120 presents after the colour draw was last left out, let go when it is drawn
    CHECK(!mesh_list_held(list), "a list never held");
    mesh_list_hold(list, true);
    CHECK(mesh_list_held(list) && !mesh_list_held(list + 16), "held, that list alone");
    presents = 130;
    CHECK(mesh_list_held(list), "held 120 presents on");
    mesh_list_hold(list, true);
    presents = 250;
    CHECK(mesh_list_held(list), "held again at present 130: still held at 250");
    presents = 251;
    CHECK(!mesh_list_held(list), "let go 121 presents after it was last held");
    presents = 200;
    CHECK(!mesh_list_held(list), "and forgotten");
    mesh_list_hold(list, true);
    mesh_list_hold(list, false);
    CHECK(!mesh_list_held(list), "let go once its colour draw is drawn");
}

int main(int argc, char** argv) {
    const bool wait_all = argc > 1 && !strcmp(argv[1], "wait-all");   // (run with RX_D3D12_PIPE_SKIP=0)
    const bool no_hold = argc > 1 && !strcmp(argv[1], "no-hold");     // (run with RX_D3D12_FALLBACK_DEPTH_HOLD=0)
    mesh_roles(!no_hold);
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
    Program mesh = plain;   // (a mesh program: its task and mesh stages, the second reading a storage buffer)
    mesh.mesh_cs.resize(2);
    mesh.mesh_cs[1].info.storage_buffers_descriptors.resize(1);
    if (wait_all) {
        CHECK(!may_leave_out(old_color, plain), "RX_D3D12_PIPE_SKIP=0: no draw is left out");
        CHECK(!may_leave_out(depth_only, plain), "RX_D3D12_PIPE_SKIP=0: no draw is left out");
        CHECK(!may_leave_out(old_color, mesh), "RX_D3D12_PIPE_SKIP=0: no mesh draw is left out");
    } else {
        CHECK(may_leave_out(old_color, mesh), "a mesh draw whose stages write no memory, on an earlier frame's target, may be left out");
        CHECK(!may_leave_out(new_color, mesh), "a mesh draw on a target this frame first drew is not");
        for (int k = 0; k < 3; k++) {
            Program w = mesh;
            if (k == 0) w.mesh_cs[0].info.stores_global_memory = true;
            if (k == 1) w.mesh_cs[1].info.storage_buffers_descriptors[0].is_written = true;
            if (k == 2) w.mesh_cs[1].info.image_descriptors.resize(1), w.mesh_cs[1].info.image_descriptors[0].is_written = true;
            CHECK(!may_leave_out(old_color, w), "a mesh draw whose task or mesh stage writes memory (case %d) is never left out", k);
        }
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
    printf("ok: the leave-out rule and the mesh lists' hold%s\n",
           wait_all ? " (RX_D3D12_PIPE_SKIP=0)" : no_hold ? " (RX_D3D12_FALLBACK_DEPTH_HOLD=0)" : "");
    return 0;
}
"""


HALVES_HARNESS = r"""
#include <atomic>
#include <cstdio>
#include <thread>

struct Program {   // (what each half writes; whether the preparation translated it, and it failed)
    int fallback = 0, native = 0;
    bool prepared = false, failed = false;
};
static std::atomic<int> saves{0}, whole{0};
void progcache_save(const Program& p) {   // (what the cache keeps: each save, and whether both halves' work was in it)
    saves++;
    if (p.fallback == 1 && p.native == 1) whole++;
}
#include "halves.inc"

int main() {
    int fails = 0;
    for (int k = 0; k < 4; k++) {   // (no native half: the fallback's back half alone, as translate_mesh_into counts it)
        saves = 0, whole = 0;
        Program p;
        std::atomic<int> halves{1};
        p.fallback = 1, p.native = 1;
        p.prepared = k >= 2, p.failed = k & 1;
        mesh_half_done(p, halves);
        const int want = p.prepared && p.failed ? 0 : 1;   // (a failure kept as failed; the preparation's not kept)
        if (saves != want || whole != want)
            fprintf(stderr, "FAIL: a program of one half (%s, %s) kept %d times, not %d\n", p.prepared ? "prepared" : "a draw's",
                    p.failed ? "failed" : "whole", saves.load(), want), fails++;
    }
    {   // (two halves, the preparation's, the fallback's failed: not kept by the native half that ends last)
        saves = 0, whole = 0;
        Program p;
        p.prepared = true;
        std::atomic<int> halves{2};
        p.failed = true;
        mesh_half_done(p, halves);
        p.native = 1;
        mesh_half_done(p, halves);
        if (saves != 0) fprintf(stderr, "FAIL: a prepared program whose fallback failed was kept\n"), fails++;
    }
    for (int round = 0; round < 400 && !fails; round++) {   // (two halves on two threads, in either order)
        saves = 0, whole = 0;
        Program p;
        std::atomic<int> halves{1};
        halves.fetch_add(1, std::memory_order_relaxed);   // (the native half's, as mesh_native_front counts it)
        std::atomic<bool> go{false};
        std::thread a([&] {
            while (!go.load()) {}
            p.fallback = 1;
            mesh_half_done(p, halves);
        });
        std::thread b([&] {
            while (!go.load()) {}
            p.native = 1;
            mesh_half_done(p, halves);
        });
        go = true;
        a.join(), b.join();
        if (saves != 1 || whole != 1)
            fprintf(stderr, "FAIL: round %d: kept %d times, %d of them whole (once, whole, by the last half)\n", round, saves.load(),
                    whole.load()), fails++;
    }
    if (fails) return 1;
    printf("ok: a mesh program is kept once, whole, by the last of its halves (the preparation's failures not)\n");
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
                 "if (skippable()) return left_pending(", "program_wait_ahead(*p);", "if (p->failed) return left(",
                 "input_layout(s, p->vertex_inputs, &il);", "Pipe* pipe = graphics_pipeline(", "if (!pipe_made(*pipe)) {",
                 "if (skippable()) return left_pending(", "pipe_wait(*pipe);", "ID3D12PipelineState* pso = pipe->pso.get();"],
          fails, "draw_one: its program, then its pipeline, each waited for unless the draw may be left out, and read once made")
    if "may_skip = may_leave_out(tg, *p) ? 1 : 0;" not in draw:
        fails.append("draw_one: whether it may be left out is may_leave_out's answer")
    if len(re.findall(r"return left_pending\(", draw)) != 3:
        fails.append("draw_one: left out for a program or pipeline being made (its own, and with RX_D3D12_GP_TABLE=4 its "
                     "search's) in three places only")
    # dispatch_one: waits for its program, then for its pipeline only as compute_pipe_ready says, and reads it once made
    disp = block(draw_src, "static bool dispatch_one(const State& s, uint64_t indirect = 0) {")
    order(disp, ["const Program* p = program_for(s, true, no_types);", "program_wait_ahead(*p)", "!p->failed",
                 "Pipe* pipe = translated ? compute_pipeline(*p, &fresh) : nullptr;",
                 'static const bool compute_wait = env_on("RX_D3D12_COMPUTE_WAIT");',
                 "if (pipe && !compute_pipe_ready(*pipe, fresh, compute_wait))",
                 'return left_pending("its pipeline is being made", kWorkLeftDispatch);', "pipe->pso.get()"],
          fails, "dispatch_one: its program waited for, its pipeline as compute_pipe_ready says, each read once made")
    if disp.count("left_pending(") != 2 or "pipe_wait(" in disp:
        fails.append("dispatch_one: left out for work in progress only while its pipeline (or with RX_D3D12_GP_TABLE=4 its "
                     "search's) is made, never waited for here")
    # mesh_one: a depth-only draw held with its list, the pipelines as mesh_pipes_ready says, the hold kept by the colour draw
    mesh = block(draw_src, "static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {")
    order(mesh, ["const MeshRole role = mesh_role(*p, fx, tg, indirect ? m.indirect : 0);",
                 "if (role == MeshRole::DepthOnly && mesh_list_held(m.indirect))", "kWorkLeftMesh);",
                 "Pipe* pipe = graphics_pipeline(", "stage_pipeline(p->mesh_cs[k], p->key, false, &fresh[k]);",
                 "if (!mesh_pipes_ready(tg, *p, *pipe, cpipe, fresh)) {",
                 "if (role == MeshRole::Colour) mesh_list_hold(m.indirect, true);", "kWorkLeftMesh);",
                 "if (role == MeshRole::Colour) mesh_list_hold(m.indirect, false);", "->pso.get()"],
          fails, "mesh_one: its list's hold, then its pipelines as mesh_pipes_ready says, each read once made")
    if "pipe_wait(" in mesh or "pipe_made(" in mesh:
        fails.append("mesh_one: its pipelines waited for or looked at only through mesh_pipes_ready")
    # mesh_one: its program's back half as a draw's: the draw left out meanwhile as may_leave_out says, its list held, else
    # waited for; its failed, DXIL, native half and pipelines read once it is made
    order(mesh, ["const Program* p = program_for(s, false, tg.types);",
                 "const MeshRole role = mesh_role(*p, fx, tg, indirect ? m.indirect : 0);", "if (!program_made(*p)) {",
                 "if (may_leave_out(tg, *p)) {", "if (role == MeshRole::Colour) mesh_list_hold(m.indirect, true);",
                 'return left_pending("its program is being translated", kWorkLeftMesh);', "program_wait_ahead(*p);",
                 "if (p->failed) {", "if (mesh_native_on()) {", "Pipe* pipe = graphics_pipeline("],
          fails, "mesh_one: its program waited for unless the draw may be left out, and read once made")
    made_at = mesh.find("if (!program_made(*p)) {")
    worker_owned = ("dxil", "vertex_inputs", "_reg", "count[", ".push", "runtime_data", "storage_atomics", "mesh_native")
    for read in ("p->failed", "graphics_pipeline(", "stage_pipeline(", "mesh_native_one(", "live_prepare(", "stage_tables(",
                 "program_tables(", "push_block(") + worker_owned:
        if made_at >= 0 and read in mesh[:made_at]:
            fails.append("mesh_one: %s read before its program is made" % read)
    for marker in ("bool stage_writes_memory(const Stage& st) {", "bool may_leave_out(const DrawTargets& g, const Program& p) {",
                   "MeshRole mesh_role(const Program& p, const Fixed& fx, const DrawTargets& g, uint64_t list) {",
                   "void log_global_memory(const Program& p) {"):
        body = block(draw_src, marker)
        for read in worker_owned + ("failed",):
            if read in body:
                fails.append("%s: reads %s, which a program being made does not have yet (mesh_one asks it first)"
                             % (marker.split("(")[0].split()[-1], read))
    # the pipelines: made on the workers, with nothing of the draw's by reference; a dispatch's ahead of the rest
    make_marker = "std::unique_ptr<Pipe> compute_pipe_make(const Stage& st, ID3D12RootSignature* root, uint64_t key, bool urgent) {"
    # (graphics_pipeline_keyed makes the pipeline graphics_pipeline asks for, its memo's miss)
    for marker in ("Pipe* graphics_pipeline_keyed(const std::vector<Stage>& sv, uint64_t pkey,", make_marker):
        body = block(draw_src, marker)
        if "job_push([pe, d, " not in body or "job_push([&" in body:
            fails.append("%s: made on a worker from copies (no capture by reference)" % marker.split("(")[0])
    stage = block(draw_src, "Pipe* stage_pipeline(const Stage& st, uint64_t key, bool urgent = false, bool* fresh = nullptr) {")
    if ("}, urgent);" not in block(draw_src, make_marker) or "if (fresh) *fresh = true;" not in stage
            or "compute_pipe_make(st, root_compute.get(), key, urgent)" not in stage):
        fails.append("stage_pipeline: pushed urgent when asked, and says when it started the pipeline")
    if "return stage_pipeline(p.stages[0], p.key, true, fresh);" not in block(draw_src, "Pipe* compute_pipeline(const Program& p, bool* fresh) {"):
        fails.append("compute_pipeline: a dispatch's pipeline ahead of the jobs queued")
    if "d.InputLayout = {pe->e, il.n};" not in block(draw_src, "Pipe* graphics_pipeline_keyed(const std::vector<Stage>& sv,"):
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
    mesh_part = pf[:pf.index("if (compute ? !stage_code[5] : !stage_code[0]) return nullptr;")]
    if "if (program_made(*p) && p->failed) return nullptr;" not in mesh_part or \
            re.search(r"(?<!&& )p->failed\) return nullptr", mesh_part):
        fails.append("program_for: a mesh program's variant's failed is read only once it is made")
    if "return made->making || !made->failed ? made : nullptr;" not in mesh_part or "if (!p->making) progcache_save(*p);" not in mesh_part:
        fails.append("program_for: a mesh program just pushed to the workers is returned without reading its failed, and kept by "
                     "its back half (here only when its front end failed)")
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
    # a mesh program: its back half on a worker; the stages' info, the mesh fields and the answers its front end's
    mesh_into = block(shader, "void translate_mesh_into(Program& p, const State& s,")
    for done_there in ("emit_spirv(", "finish_stage(", "progcache_save("):
        if done_there in mesh_into:
            fails.append("translate_mesh_into: %s on the replay's thread (its back half's)" % done_there)
    if "void translate_mesh_back(Program& p, MeshBack& b) {" not in shader:
        fails.append("translate_mesh_back: no back half of a mesh program's translation on a worker")
        return draw_src
    mesh_back = block(shader, "void translate_mesh_back(Program& p, MeshBack& b) {")
    for written in (r"(?<!mp)\.(info|nvn_stage|c1)\b(\.\w+|\[[^\]]*\])*\s*(=(?!=)|\.(assign|push_back|resize|clear|insert|set|Set|reset)\()",
                    r"\banswers\b",
                    r"\.(stages|mesh_cs)\.(push_back|emplace|resize|clear)",
                    r"\bp\.(mesh|mesh_task|mesh_task_threads|mesh_payload_words|mesh_prim|workgroup|key)\b[^;=]*=[^=]"):
        if re.search(written, mesh_back):
            fails.append("translate_mesh_back: writes what the replay reads while it runs (%s)" % written)
    if "job_push([&" in mesh_into:
        fails.append("translate_mesh_into: nothing pushed by reference")
    order(mesh_into, ["p.mesh = true;", "if (questions) record_answers(p, s);", "mesh_native_front(", "back->front_ns = ",
                      "p.making = job_push([pp, back] { translate_mesh_back(*pp, *back); });"],
          fails, "translate_mesh_into: its mesh fields and answers, then the native half's front end, then its back half pushed")
    for marker in ("void translate_mesh_back(Program& p, MeshBack& b) {", "void mesh_native_back(Program& p, NativeBack& nb) {"):
        body = block(shader, marker)
        if "progcache_save(" in body or not re.search(r"mesh_half_done\(p, \*(b|nb)\.halves\);", body):
            fails.append("%s: the program kept by the last of its halves (mesh_half_done), not by each" % marker.split("(")[0])
    order(block(shader, "void mesh_native_front(Program& p, const State& s,"),
          ["nb->halves = halves;", "halves->fetch_add(1", "p.mesh_native_making = job_push([pp, nb]", "} catch (...) {",
           "halves->fetch_sub(1", "throw;"],
          fails, "mesh_native_front: its half counted before it is pushed, and not counted if the push throws")
    # mesh_one: a list held for a program that then failed is let go
    order(mesh, ["if (p->failed) {", "if (role == MeshRole::Colour) mesh_list_hold(m.indirect, false);",
                 'return left(st_no_program, "its program does not translate");'],
          fails, "mesh_one: a list held while its program was made is let go when the program failed")
    # mesh_one: a colour draw left out while its program or a pipeline is made holds its list at each place it is left out,
    # its read-only depth pipeline's (a draw that samples its depth target) among them: the hold is let go once its
    # pipelines are made, before that branch, and its depth-only draw would run meanwhile (the sky through the grass)
    held = 0
    for found in re.finditer(r"return left_pending\(", mesh):
        before = mesh[:found.start()].rstrip()
        if before.endswith("if (role == MeshRole::DepthOnly && mesh_list_held(m.indirect))"):
            continue   # (the depth-only draw, held with its list)
        if before.endswith("if (role == MeshRole::Colour) mesh_list_hold(m.indirect, true);"):
            held += 1
            continue
        fails.append("mesh_one: a colour draw left out (%s) does not hold its list first: its depth-only draw runs meanwhile"
                     % mesh[found.start():mesh.index(";", found.start()) + 1])
    if held < 4:
        fails.append("mesh_one: %d places hold a colour draw's list as it is left out, not 4 (its program, its pipelines, its "
                     "read-only depth pipeline, its search's)" % held)
    made = block(shader, "bool program_made(const Program& p) {")
    if "return job_done(p.making);" not in made:
        fails.append("program_made: the back half's job is done")
    # the switches
    for name in ("RX_D3D12_WORKERS", "RX_D3D12_PIPE_SKIP", "RX_D3D12_COMPUTE_WAIT", "RX_D3D12_FALLBACK_DEPTH_HOLD"):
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
    most = re.search(r"constexpr int kIdleMost = (\d+);", (D3D12 / "d3d_jobs.cpp").read_text(encoding="utf-8"))
    if not most:
        raise SystemExit("FAIL: d3d_jobs.cpp: no kIdleMost")
    idle_most = int(most.group(1))
    rule = "\n".join(block(draw_src, marker) for marker in (
        "bool stage_writes_memory(const Stage& st) {", "bool targets_persistent(const DrawTargets& g) {",
        "bool may_leave_out(const DrawTargets& g, const Program& p) {"))
    rule += "\n" + between(draw_src, "enum class MeshRole {", "/// What bind_targets reads of a draw's state")
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    halves_at = "void mesh_half_done(Program& p, std::atomic<int>& halves) {"
    halves = block(shader, halves_at) if halves_at in shader else None
    if halves is None:
        fails.append("d3d_shader.cpp: no mesh_half_done (a mesh program kept by the last of its halves)")
    elif "std::memory_order_acq_rel" not in halves:   # (a weaker order passes the run on x86: read from the source)
        fails.append("mesh_half_done: the last half sees the other's writes (acq_rel)")
    pipes = "\n".join(block(draw_src, marker) for marker in (
        "bool pipe_made(const Pipe& pe) {", "void pipe_wait(const Pipe& pe) {",
        "bool compute_pipe_ready(const Pipe& pe, bool fresh, bool wait) {",
        "bool mesh_pipes_ready(const DrawTargets& g, const Program& p, const Pipe& pipe, Pipe* const cpipe[2], const bool fresh[2]) {"))
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-workers-") as temporary:
        folder = Path(temporary)
        (folder / "d3d_internal.h").write_text(JOBS_HEADER % {"declarations": declarations}, encoding="utf-8")
        (folder / "jobs.cpp").write_text((D3D12 / "d3d_jobs.cpp").read_text(encoding="utf-8"), encoding="utf-8")
        (folder / "jobs_test.cpp").write_text(JOBS_HARNESS, encoding="utf-8")
        (folder / "pipes.inc").write_text(pipes + "\n", encoding="utf-8")
        (folder / "pipes_test.cpp").write_text(PIPES_HARNESS, encoding="utf-8")
        (folder / "rule.inc").write_text(rule + "\n", encoding="utf-8")
        (folder / "rule_test.cpp").write_text(RULE_HARNESS, encoding="utf-8")
        (folder / "halves.inc").write_text((halves or "") + "\n", encoding="utf-8")
        (folder / "halves_test.cpp").write_text(HALVES_HARNESS, encoding="utf-8")
        jobs_exe, pipes_exe, rule_exe = (folder / "d3d12_jobs_test.exe", folder / "d3d12_pipes_test.exe",
                                         folder / "d3d12_rule_test.exe")
        halves_exe = folder / "d3d12_halves_test.exe"
        common = [args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder), "-DIDLE_MOST=%d" % idle_most]
        clean = {k: v for k, v in os.environ.items() if k not in ("RX_D3D12_PIPE_SKIP", "RX_D3D12_FALLBACK_DEPTH_HOLD")}
        if run(common + [str(folder / "jobs.cpp"), str(folder / "jobs_test.cpp"), "-o", str(jobs_exe)] + static):
            fails.append("the job pool does not build")
        else:
            for workers in ("0", "1", "3", "8"):
                if run([str(jobs_exe)], dict(clean, RX_D3D12_WORKERS=workers)):
                    fails.append("the job pool with %s workers" % workers)
        if run(common + [str(folder / "jobs.cpp"), str(folder / "pipes_test.cpp"), "-o", str(pipes_exe)] + static):
            fails.append("compute_pipe_ready and mesh_pipes_ready do not build")
        else:
            if run([str(pipes_exe)], dict(clean, RX_D3D12_WORKERS="2")):
                fails.append("when a dispatch's and a mesh draw's pipelines are ready")
            if run([str(pipes_exe), "wait-all"], dict(clean, RX_D3D12_WORKERS="2", RX_D3D12_PIPE_SKIP="0")):
                fails.append("when a mesh draw's pipelines are ready, with RX_D3D12_PIPE_SKIP=0")
        if run(common + ["-Wno-unused-parameter", str(folder / "rule_test.cpp"), "-o", str(rule_exe)] + static):
            fails.append("may_leave_out and mesh_role do not build")
        else:
            if run([str(rule_exe)], clean):
                fails.append("the leave-out rule and the mesh lists' hold")
            if run([str(rule_exe), "wait-all"], dict(clean, RX_D3D12_PIPE_SKIP="0")):
                fails.append("the leave-out rule with RX_D3D12_PIPE_SKIP=0")
            if run([str(rule_exe), "no-hold"], dict(clean, RX_D3D12_FALLBACK_DEPTH_HOLD="0")):
                fails.append("mesh_role with RX_D3D12_FALLBACK_DEPTH_HOLD=0")
        if halves is None:
            pass
        elif run(common + [str(folder / "halves_test.cpp"), "-o", str(halves_exe)] + static):
            fails.append("mesh_half_done does not build")
        elif run([str(halves_exe)], clean):
            fails.append("a mesh program kept once, whole, by the last of its halves")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: translations' back halves (mesh programs' too) and pipelines are made on the workers; draws, dispatches and mesh "
          "draws left out meanwhile by the Vulkan back end's rules")


if __name__ == "__main__":
    main()
