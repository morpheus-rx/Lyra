"""The Direct3D 12 back end starts a compute program's pipeline as the program's translation ends (pipelines_early, d3d_draw.cpp).

At the save's first load with the caches cold, 45 dispatches each started their pipeline, waited 50 ms for it and were left out
while the driver compiled it (0.5 to 4.5 s each): the program was translated, its pipeline not begun. Now the worker that
translates a compute program starts its pipeline as the translation ends (translate_back calls pipelines_early), and the dispatch
takes it (stage_pipeline) as one it did not start: no 50 ms wait (docs/d3d12.md section 3.6).

The pipeline's making (compute_pipe_make), stage_pipeline and pipelines_early are cut out of d3d_draw.cpp, with its Pipe, and run
with stand-ins for the workers (jobs recorded, run when the check says) and the device. Checked:
  - a compute program translated: one pipeline job, behind the jobs queued, from the program's DXIL with the compute root
    signature; the dispatch's stage_pipeline takes that pipeline, not started by it (fresh false), and pushes nothing; it is the
    one its job made;
  - a graphics program, a failed one, one the preparation translated, and any before the device's setup made the root
    signature: nothing started early, and the dispatch starts its own, ahead of the jobs queued and fresh, as before;
  - a mesh program translated: its task and mesh stages' pipelines (the fallback's, compute), which its mesh draw takes; none
    for a failed one;
  - RX_D3D12_COMPUTE_EARLY=0: nothing started early.
And from the sources: translate_back and translate_mesh_back start them once the stages are made and before the program is
kept, and the device's setup gives the workers the compute root signature once it is made.
It does not run the workers, the driver or the game: the dispatch's wait for a pipeline it did not start is compute_pipe_ready's
(tests/test_d3d12_workers.py).

    python -I -B tests/test_d3d12_compute_early.py [--cxx clang++]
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
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.cpp"

HARNESS = r"""
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <vector>

// ---------------------------------------------------------------- Direct3D 12, as much as the cut names
typedef long HRESULT;
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
#define FAILED(hr) ((HRESULT)(hr) < 0)
struct ID3D12RootSignature {};
struct ID3D12PipelineState {
    int made_from = 0;   // (the stand-in device's: which job made it)
    void Release() {}
};
struct D3D12_SHADER_BYTECODE {
    const void* pShaderBytecode;
    size_t BytecodeLength;
};
struct D3D12_COMPUTE_PIPELINE_STATE_DESC {
    ID3D12RootSignature* pRootSignature;
    D3D12_SHADER_BYTECODE CS;
};
struct D3D12_INPUT_ELEMENT_DESC {
    const char* SemanticName;
    unsigned SemanticIndex;
};

namespace d3d {

template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
    void reset() { p = nullptr; }
    explicit operator bool() const { return p != nullptr; }
};

int early_switch = 1;   // (RX_D3D12_COMPUTE_EARLY's value)
int env_int(const char* name, int otherwise) { return !std::strcmp(name, "RX_D3D12_COMPUTE_EARLY") ? early_switch : otherwise; }
void logf(const char*, ...) {}
void name_object(ID3D12PipelineState*, const char*, ...) {}
void debug_messages() {}
enum Work { kWorkStored, kWorkCompute };
void work_add(Work, int64_t, int64_t = 0) {}
int64_t work_clock() { return 0; }

// ---------------------------------------------------------------- the workers: each job recorded, run when the check says
struct Job {
    std::function<void()> run;
    bool urgent = false, done = false;
};
using JobRef = std::shared_ptr<Job>;
std::vector<JobRef> pushed;
JobRef job_push(std::function<void()> run, bool urgent = false) {
    auto j = std::make_shared<Job>();
    j->run = std::move(run);
    j->urgent = urgent;
    pushed.push_back(j);
    return j;
}
void run_jobs() {
    for (const JobRef& j : pushed)
        if (!j->done) j->run(), j->done = true;
}

// ---------------------------------------------------------------- the device: make_pipeline notes what it was given
ID3D12PipelineState psos[16];
int psos_made = 0;
const ID3D12RootSignature* last_root = nullptr;
const void* last_code = nullptr;
HRESULT make_pipeline(const D3D12_COMPUTE_PIPELINE_STATE_DESC& d, Ref<ID3D12PipelineState>& pso, bool* stored) {
    *stored = false;
    last_root = d.pRootSignature, last_code = d.CS.pShaderBytecode;
    ID3D12PipelineState* made = &psos[psos_made %% 16];
    made->made_from = ++psos_made;
    pso.p = made;
    return 0;
}

struct Stage {
    int nvn_stage = 5;
    std::vector<uint8_t> dxil = std::vector<uint8_t>(64, 0x44);
};
struct Program {
    uint64_t key = 0;
    bool compute = true, failed = false, prepared = false, mesh = false;
    std::vector<Stage> stages = std::vector<Stage>(1);
    std::vector<Stage> mesh_cs;   // (a mesh program's task and mesh stages, as compute)
};

ID3D12RootSignature compute_root;
Ref<ID3D12RootSignature> root_compute;   // (setup's: made, then given to the workers in early_root)
%(early_root)s

%(pipe)s;
%(cut)s
%(early)s

}  // namespace d3d

using namespace d3d;

std::vector<std::unique_ptr<Program>> programs;   // (kept for the run, as the translator keeps its: a stage's address is its key)
Program& program(uint64_t key) {
    programs.push_back(std::make_unique<Program>());
    programs.back()->key = key;
    return *programs.back();
}

int fails = 0;
void expect(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL: %%s\n", what);
        fails++;
    }
}

void before_setup() {   // (no root signature yet: what translations end before the device's setup cannot start)
    pipelines_early(program(1));
    expect(pushed.empty(), "before the device's setup made the root signature: nothing started early");
}

void setup() {
    root_compute.p = &compute_root;
    early_root.store(root_compute.get(), std::memory_order_release);
}

void started_early() {
    Program& p = program(2);
    const size_t n0 = pushed.size();
    pipelines_early(p);
    expect(pushed.size() == n0 + 1 && !pushed.back()->urgent,
           "a compute program translated: one pipeline job, behind the jobs queued");
    const JobRef early = pushed.back();
    bool fresh = true;
    Pipe* pe = stage_pipeline(p.stages[0], p.key, true, &fresh);
    expect(pe && pe->job == early && !fresh && pushed.size() == n0 + 1,
           "the dispatch takes the pipeline started early, not started by it, and pushes nothing");
    bool again = true;
    expect(stage_pipeline(p.stages[0], p.key, true, &again) == pe && !again && pushed.size() == n0 + 1,
           "asked again, the same pipeline");
    run_jobs();
    expect(pe->pso.get() && pe->pso.get()->made_from == psos_made && last_root == &compute_root &&
               last_code == p.stages[0].dxil.data(),
           "its job made it from the program's DXIL with the compute root signature");
}

void mesh_started_early() {
    Program& p = program(8);
    p.compute = false, p.mesh = true, p.stages.resize(2), p.mesh_cs.resize(2);
    const size_t n0 = pushed.size();
    pipelines_early(p);
    expect(pushed.size() == n0 + 2 && !pushed[n0]->urgent && !pushed[n0 + 1]->urgent,
           "a mesh program translated: its task and mesh stages' pipelines, behind the jobs queued");
    for (size_t k = 0; k < 2; k++) {
        bool fresh = true;
        Pipe* pe = stage_pipeline(p.mesh_cs[k], p.key, false, &fresh);
        expect(pe && pe->job == pushed[n0 + k] && !fresh && pushed.size() == n0 + 2,
               "the mesh draw takes its stages' pipelines started early, not started by it, and pushes nothing");
    }
    Program& failed = program(9);
    failed.compute = false, failed.mesh = true, failed.failed = true, failed.mesh_cs.resize(2);
    pipelines_early(failed);
    expect(pushed.size() == n0 + 2, "a failed mesh program: nothing started early");
}

void not_started(Program& p, const char* what) {
    const size_t n0 = pushed.size();
    pipelines_early(p);
    expect(pushed.size() == n0, what);
    if (!p.compute) return;
    bool fresh = false;
    Pipe* pe = stage_pipeline(p.stages[0], p.key, true, &fresh);
    expect(pe && fresh && pushed.size() == n0 + 1 && pushed.back()->urgent && pe->job == pushed.back(),
           "with none started early, the dispatch starts its own, ahead of the jobs queued, and says so");
}

void others() {
    Program& graphics = program(3);
    graphics.compute = false, graphics.stages.resize(2);
    not_started(graphics, "a graphics program: nothing started early");
    Program& failed = program(4);
    failed.failed = true;
    not_started(failed, "a failed program: nothing started early");
    Program& prepared = program(5);
    prepared.prepared = true;
    not_started(prepared, "a program the preparation translated: nothing started early");
    Program& none = program(6);
    none.stages.clear();
    const size_t n0 = pushed.size();
    pipelines_early(none);
    expect(pushed.size() == n0, "a compute program with no stage: nothing started early");
}

void switched_off() {
    early_switch = 0;
    setup();
    not_started(program(7), "RX_D3D12_COMPUTE_EARLY=0: nothing started early");
}

int main(int argc, char** argv) {
    if (argc > 1 && !std::strcmp(argv[1], "off")) {   // (the switch is read once a process)
        switched_off();
        return fails ? 1 : 0;
    }
    before_setup();
    setup();
    started_early();
    mesh_started_early();
    others();
    std::fflush(stdout);
    return fails ? 1 : 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=120)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def wiring(fails, draw, shader):
    """translate_back starts it once the stages are made, before the program is kept; setup gives the workers the root"""
    back = block(shader, "void translate_back(Program& p, Back& b) {")
    at = [back.find(t) for t in ("finish_stage(", "} catch (const std::exception& e) {", "pipelines_early(p);",
                                 "progcache_save(p);")]
    if min(at) < 0 or at != sorted(at):
        fails.append("d3d_shader.cpp: translate_back starts the pipeline once the stages are made, before the program is kept")
    mesh = block(shader, "void translate_mesh_back(Program& p, MeshBack& b) {")
    at = [mesh.find(t) for t in ("finish_stage(", "} catch (const std::exception& e) {", "pipelines_early(p);",
                                 "mesh_half_done(p, *b.halves);")]
    if min(at) < 0 or at != sorted(at):
        fails.append("d3d_shader.cpp: translate_mesh_back starts the task and mesh stages' pipelines once its stages are made, "
                     "before the program is kept")
    setup = block(draw, "bool setup() {")
    made, given = setup.find("root_compute.p = make_root(true);"), setup.find("early_root.store(root_compute.get(),")
    if not (0 <= made < given):
        fails.append("d3d_draw.cpp: setup gives the workers the compute root signature once it is made")
    # (d3d_shader.cpp calls pipelines_early: defined in the anonymous namespace, the DLL did not link)
    early = draw.find("void pipelines_early(const Program& p) {")
    after = early + len(block(draw, "void pipelines_early(const Program& p) {"))
    if draw.rfind("\n}  // namespace\n", 0, early) < draw.rfind("\nnamespace {\n", 0, early) or \
            not draw.startswith("\n\nnamespace {\n", after):
        fails.append("d3d_draw.cpp: pipelines_early is defined out of the anonymous namespace (d3d_shader.cpp calls it), "
                     "which opens again after it")
    if "return stage_pipeline(p.stages[0], p.key, true, fresh);" not in block(draw, "Pipe* compute_pipeline(const Program& p, bool* fresh) {"):
        fails.append("d3d_draw.cpp: a dispatch's pipeline is stage_pipeline's")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    fails = []
    draw = DRAW.read_text(encoding="utf-8")
    shader = SHADER.read_text(encoding="utf-8")
    wiring(fails, draw, shader)
    code = HARNESS % {
        "early_root": between(draw, "std::atomic<ID3D12RootSignature*> early_root{nullptr};", "\n"),
        "pipe": block(draw, "struct Pipe {"),
        "cut": between(draw, "std::unordered_map<const Stage*, std::unique_ptr<Pipe>> compute_pipelines;",
                       "\n}  // namespace\n\nvoid pipelines_early(const Program& p) {"),
        "early": block(draw, "void pipelines_early(const Program& p) {"),
    }
    with tempfile.TemporaryDirectory(prefix="d3d12-compute-early-") as temporary:
        folder = Path(temporary)
        (folder / "compute_early_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_compute_early_test.exe"
        static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                str(folder / "compute_early_test.cpp"), "-o", str(exe)] + static):
            fails.append("the early pipelines and what they read do not build")
        else:
            if run([str(exe)]):
                fails.append("a compute program's pipeline is not started as its translation ends")
            if run([str(exe), "off"]):
                fails.append("RX_D3D12_COMPUTE_EARLY=0 does not leave the pipeline to the dispatch")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("ok: a compute program's pipeline is started as its translation ends, and the dispatch takes it")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
