"""RX_D3D12_GP_TABLE=4: each program translated twice (a mesh program's fallback too), its global loads reading the guest page
table alone (T) and searching the storage buffers first (S), each draw's pipeline choosing by the rule (docs/d3d12.md
section 3.8).

Eden's SPIR-V back end reads one global for the mode (mma_layout.h graphics_table_loads), and the workers emit side by side
(gpu/d3d12/d3d_shader.cpp emit_as, emit_mu): emit_as and same_registers are cut out of the source and run with stand-ins.
  - In modes 0, 1 and 3 an emission leaves the global as translator_init set it; in mode 4 each sees its own (T 1, S 0, a
    native half's 3, -1 asked) and the global is 3 again after, also when the emission throws; the words come back.
  - Two workers: the second's emission waits for the first's to end (each reads its own mode throughout).
  - same_registers: equal stages bind as one; any register list or a class's count differing does not.
Then the same with the source broken (no lock, the global not put back, a native half's emitted as T's, the global set in
every mode, a register list or the counts not compared): each must fail.

And how the parts are wired, from the sources:
  - translate_into: S's front end only in mode 4 and for a stage with global memory (the compute globals still set for it),
    its vertex stage's outputs trimmed as T's, its fragment stage's outputs guarded as T's, each handed to the back half;
  - translate_back: T emitted with 1 in mode 4, S with 0 and patched as T, S kept only where its code differs, made as T's
    into a stage of its own (search_stage), with T's registers (same_registers) and vertex inputs, T's stage where its code
    is the same; any failure gives S up for the program (search_failed), logged;
  - translate_mesh_into: S's front end only in mode 4 and for a task, mesh or fragment stage with global memory, the
    fragment stage's per-primitive generics Flat and its outputs guarded as T's, each handed to the back half;
  - translate_mesh_back: T emitted with 1 in mode 4 (else no mode of its own), S with 0, kept where its code differs,
    made as T's into a stage of its own with T's registers, T's stage where its code is the same (the made vertex
    stage's always); any failure gives S up for the program (search_failed), logged; a native half's stages as 3;
  - draw_one and dispatch_one: push_block's answer before the commands; with gp_two, a program whose S was given up is left
    out, S's pipeline made, waited for or left out as T's is, and set; the push block set after the pipeline;
  - mesh_one: a member keeps the clean live copies its push block saw (the batch rule is mesh_batch_emit's); with gp_two
    a program whose S was given up joins no batch and is left out where it must search, S's pipelines are asked for
    where it must search or may join a batch, made or left out as T's are (mesh_pipes_ready), kept by a member, set where
    it is drawn on its own;
  - mesh_batch_emit: a member searches when a clean copy it bound is written by the time the batch is recorded (modes 3
    and 4), and one member that searches makes them all search, each on S's pipelines where it has them, waited for,
    before anything is recorded; mesh_native_one: with gp_two a draw that must search is the fallback's;
  - graphics_pipeline keyed and made from S's stages when asked; pipelines_early starts S's compute pipeline and a mesh
    program's S task and mesh stages';
  - the program cache keeps search, mesh_cs_search and search_failed.

    python -I -B tests/test_d3d12_gp_two_programs.py [--cxx clang++]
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

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"

HARNESS = r"""
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

namespace Shader::Backend::SPIRV {
int graphics_table_loads = 3;
}  // namespace Shader::Backend::SPIRV

namespace d3d {

int mode = 4;   // (RX_D3D12_GP_TABLE)
int gp_table_mode() { return mode; }
enum RegClass : uint8_t { kCbv, kSrv, kUav, kSampler, kClasses };
struct Stage {
    std::vector<uint16_t> cbuf_reg, ssbo_reg, texbuf_reg, imgbuf_reg, tex_reg, img_reg;
    uint16_t count[kClasses]{};
};

std::mutex emit_mu;
template <class F>
%(emit_as)s
%(same)s

}  // namespace d3d

using namespace d3d;
namespace sp = Shader::Backend::SPIRV;

int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; std::printf("FAIL: " __VA_ARGS__); std::printf("\n"); } } while (0)

int seen(int table) {   // (the mode the emission saw)
    int v = -9;
    emit_as(table, [&] {
        v = sp::graphics_table_loads;
        return std::vector<uint32_t>{};
    });
    return v;
}

int main() {
    // modes 0, 1 and 3: the global as translator_init set it
    for (int m : {0, 1, 3}) {
        mode = m;
        sp::graphics_table_loads = m;
        for (int t : {-1, 0, 1}) {
            const int v = seen(t);
            CHECK(v == m && sp::graphics_table_loads == m, "mode %%d, asked %%d: the emission saw %%d, the global %%d after", m, t,
                  v, sp::graphics_table_loads);
        }
    }

    // mode 4: each emission's own, 3 after
    mode = 4;
    sp::graphics_table_loads = 3;
    for (const auto& [t, want] : {std::pair{1, 1}, std::pair{0, 0}, std::pair{-1, 3}}) {
        const int v = seen(t);
        CHECK(v == want && sp::graphics_table_loads == 3, "mode 4, asked %%d: the emission saw %%d (not %%d), the global %%d after", t,
              v, want, sp::graphics_table_loads);
    }
    try {
        emit_as(0, []() -> std::vector<uint32_t> { throw std::runtime_error("the emitter's"); });
        CHECK(false, "mode 4: the emission's exception not passed on");
    } catch (const std::runtime_error&) {
    }
    CHECK(sp::graphics_table_loads == 3, "mode 4: an emission that throws leaves the global %%d", sp::graphics_table_loads);
    CHECK(emit_as(1, [] { return std::vector<uint32_t>{7, 8}; }) == std::vector<uint32_t>({7, 8}), "mode 4: not the words emitted");

    // two workers: one emission at a time
    {
        std::mutex m;
        std::condition_variable cv;
        bool a_in = false, b_in = false;
        int a_end = -9, b_saw = -9;
        std::thread a([&] {
            emit_as(1, [&] {
                {
                    std::lock_guard<std::mutex> g(m);
                    a_in = true;
                }
                cv.notify_all();
                std::unique_lock<std::mutex> u(m);
                (void)cv.wait_for(u, std::chrono::milliseconds(300), [&] { return b_in; });   // (the second gets in only unlocked)
                a_end = sp::graphics_table_loads;
                return std::vector<uint32_t>{};
            });
        });
        {
            std::unique_lock<std::mutex> u(m);
            cv.wait(u, [&] { return a_in; });
        }
        std::thread b([&] {
            emit_as(0, [&] {
                b_saw = sp::graphics_table_loads;
                {
                    std::lock_guard<std::mutex> g(m);
                    b_in = true;
                }
                cv.notify_all();
                return std::vector<uint32_t>{};
            });
        });
        a.join();
        b.join();
        CHECK(a_end == 1, "two workers: the first emission read the mode %%d once the second had begun (not 1)", a_end);
        CHECK(b_saw == 0, "two workers: the second emission saw %%d (not 0)", b_saw);
        CHECK(sp::graphics_table_loads == 3, "two workers: the global %%d after", sp::graphics_table_loads);
    }

    // same_registers
    Stage t;
    t.cbuf_reg = {0, 1};
    t.ssbo_reg = {0, 4};
    t.texbuf_reg = {2};
    t.imgbuf_reg = {3};
    t.tex_reg = {5, 6};
    t.img_reg = {7};
    for (int c = 0; c < kClasses; c++) t.count[c] = (uint16_t)(3 + c);
    CHECK(same_registers(t, t), "same_registers: a stage does not bind as itself");
    const char* names[] = {"cbuf_reg", "ssbo_reg", "texbuf_reg", "imgbuf_reg", "tex_reg", "img_reg"};
    for (int i = 0; i < 6; i++) {
        Stage s = t;
        std::vector<uint16_t>* lists[] = {&s.cbuf_reg, &s.ssbo_reg, &s.texbuf_reg, &s.imgbuf_reg, &s.tex_reg, &s.img_reg};
        lists[i]->back()++;
        CHECK(!same_registers(t, s), "same_registers: %%s differing binds as T", names[i]);
        lists[i]->push_back(9);
        CHECK(!same_registers(t, s), "same_registers: %%s longer binds as T", names[i]);
    }
    for (int c = 0; c < kClasses; c++) {
        Stage s = t;
        s.count[c]++;
        CHECK(!same_registers(t, s), "same_registers: class %%d's count differing binds as T", c);
    }

    if (!fails) std::printf("ok: each emission with its own mode, one at a time; S binds as T only with T's registers\n");
    return fails ? 1 : 0;
}
"""

# (what, part, old, new): the source broken in a way that matters
BROKEN = [
    ("no lock", "emit_as", "std::lock_guard<std::mutex> g(emit_mu);", ""),
    ("the global not put back", "emit_as", "~Back() { Shader::Backend::SPIRV::graphics_table_loads = 3; }", "~Back() {}"),
    ("a native half's emitted as T's", "emit_as", "table < 0 ? 3 : table", "table < 0 ? 1 : table"),
    ("the global set in every mode", "emit_as", "if (gp_table_mode() != 4) return emit();", ""),
    ("a register list not compared", "same", " && t.img_reg == s.img_reg", ""),
    ("the counts not compared", "same", "std::memcmp(t.count, s.count, sizeof t.count) == 0 && ", ""),
]


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def build_and_run(cxx, parts, folder, name):
    src = folder / f"{name}.cpp"
    exe = folder / f"{name}.exe"
    src.write_text(HARNESS % parts, encoding="utf-8")
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-pthread", str(src), "-o", str(exe)] + static)
    if rc:
        return None, out
    return run([str(exe)])


def order(text, marks, fails, what):
    """Each mark found after the one before it"""
    at = 0
    for m in marks:
        at = text.find(m, at)
        if at < 0:
            fails.append("%s (not found in this order: %s)" % (what, m))
            return
        at += len(m)


def top_level_args(call):
    """The arguments of the call whose text starts at its opening parenthesis, split at its own commas"""
    depth, start, args = 0, 1, []
    for i, ch in enumerate(call):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(call[start:i].strip())
                return args
        elif ch == "," and depth == 1:
            args.append(call[start:i].strip())
            start = i + 1
    return args


def wiring(fails):
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    draw_src = (D3D12 / "d3d_draw.cpp").read_text(encoding="utf-8")
    cache = (D3D12 / "d3d_progcache.cpp").read_text(encoding="utf-8")
    # the front end: S's IR in mode 4 for a stage with global memory, made as T's
    into = block(shader, "void translate_into(Program& p, const State& s,")
    order(into, ["Shader::Optimization::g_nvn2_compute_ssbo_base = count ? base : 0;", "auto t = translate(env, false);",
                 "if (gp_table_mode() == 4 && t->program.info.uses_global_memory) {", "ts = translate(env_s, false);",
                 "std::move(ts)});"],
          fails, "translate_into: a compute stage's S from its own front end, with the compute globals still set, handed on")
    order(into, ["if (gp_table_mode() == 4 && vs->program.info.uses_global_memory) {", "vs_s = translate(env_s, true);",
                 "trim_outputs(vs_s->program, fs ? &fs->program : nullptr);",
                 "if (gp_table_mode() == 4 && fs && fs->program.info.uses_global_memory) {", "fs_s = translate(env_s, true);",
                 "trim_outputs(vs->program, fs ? &fs->program : nullptr);",
                 "if (fs_s) Shader::Optimization::GuardFragmentOutputs(fs_s->program, float_targets);", "std::move(vs_s)});",
                 "std::move(fs_s)});"],
          fails, "translate_into: a vertex and fragment stage's S from their own front ends, trimmed and guarded as T's, handed on")
    # the back half: T with 1, S with 0, S kept only where it differs and binds as T
    back = block(shader, "void translate_back(Program& p, Back& b) {")
    order(back, ["const bool two = gp_table_mode() == 4;", "emit_spirv(o.rt, o.t->program, bindings, two ? 1 : -1);",
                 "spirv_s = emit_spirv(o.rt, o.s->program, bindings_s, 0);", "unpack_patch(spirv, o.packed, not_why)",
                 "if (!spirv_s.empty()) unpack_patch(spirv_s, o.packed, not_why);",
                 "const bool own_s = !spirv_s.empty() && spirv_s != spirv;",
                 "if (!finish_stage(std::move(spirv), o.stage, st.info, st, why))", "if (own_s && search_why.empty()) {",
                 "Stage ss = search_stage(st);", "if (!finish_stage(std::move(spirv_s), o.stage, st.info, ss, why_s))",
                 "else if (!same_registers(st, ss))", "found[k] = std::move(ss);",
                 "p.vertex_inputs = dxil_vertex_inputs(p.stages[0].dxil);", "if (differs && search_why.empty()) {",
                 "if (found[k].dxil.empty()) found[k] = p.stages[k];",
                 "if (!p.compute && dxil_vertex_inputs(found[0].dxil) != p.vertex_inputs)", "p.search = std::move(found);",
                 "if (!search_why.empty()) {", "p.search_failed = true;", "logf(", "pipelines_early(p);", "progcache_save(p);"],
          fails, "translate_back: T and S emitted with their modes, S made where its code differs and kept where it binds as T")
    stage = block(shader, "Stage search_stage(const Stage& t) {")
    for kept in ("s.nvn_stage = t.nvn_stage;", "s.info = t.info;", "s.c1 = t.c1;"):
        if kept not in stage:
            fails.append("search_stage: S's stage takes T's %s" % kept.split(" = ")[0])
    # a mesh program's fallback: S's front end in mode 4 for a stage with global memory, made as T's
    mesh_into = block(shader, "void translate_mesh_into(Program& p, const State& s, const Code* task, const Code& mesh,")
    order(mesh_into, ["back->task = translate(env, true, true);",
                      "if (gp_table_mode() == 4 && back->task->program.info.uses_global_memory) {",
                      "back->task_s = translate(env_s, true, true);", "back->mesh = translate(menv, true, true);",
                      "if (gp_table_mode() == 4 && back->mesh->program.info.uses_global_memory) {",
                      "back->mesh_s = translate(menv_s, true, true);", "back->fs = translate(fenv, true);",
                      "if (gp_table_mode() == 4 && back->fs->program.info.uses_global_memory) {",
                      "back->fs_s = translate(fenv_s, true);",
                      "if (fs_ir_s) fs_ir_s->info.interpolation[Shader::IR::GenericAttributeIndex(a)] = "
                      "Shader::Interpolation::Flat;",
                      "if (fs_ir_s) Shader::Optimization::GuardFragmentOutputs(*fs_ir_s, float_targets);"],
          fails, "translate_mesh_into: a task, mesh and fragment stage's S from their own front ends, made as T's")
    # its back half: T with 1 in mode 4, S with 0, S kept where it differs and binds as T, T's stage where it is the same
    mesh_back = block(shader, "void translate_mesh_back(Program& p, MeshBack& b) {")
    order(mesh_back, ["const int table = gp_table_mode() == 4 ? 1 : -1;",
                      "spirv_s = emit_spirv(rt, s->program, bindings_s, 0);", "if (spirv_s == t) spirv_s.clear();",
                      "Stage ss = search_stage(st);", "if (!finish_stage(std::move(spirv_s), stage, st.info, ss, why_s)) {",
                      "} else if (!same_registers(st, ss)) {", "into[at] = std::move(ss);",
                      "emit_spirv(b.task_rt, b.task->program, bindings, table);", "emit_s(b.task_rt, b.task_s, spirv);",
                      'finish_s(spirv_s, DXIL_SPIRV_SHADER_COMPUTE, st, "task: ", found_cs, k, p.mesh_cs.size());',
                      "emit_spirv(b.mesh_rt, b.mesh->program, bindings, table);", "emit_s(b.mesh_rt, b.mesh_s, spirv);",
                      'finish_s(spirv_s, DXIL_SPIRV_SHADER_COMPUTE, st, "mesh: ", found_cs, k, p.mesh_cs.size());',
                      "emit_spirv(b.vertex_rt, mp, bindings, table);",
                      "emit_spirv(b.fs_rt, b.fs->program, bindings, table);", "emit_s(b.fs_rt, b.fs_s, spirv);",
                      'finish_s(spirv_s, DXIL_SPIRV_SHADER_FRAGMENT, f, "fragment: ", found, 1, p.stages.size());',
                      "if (search_why.empty()) {", "if (found_cs[i].dxil.empty()) found_cs[i] = p.mesh_cs[i];",
                      "if (found[i].dxil.empty()) found[i] = p.stages[i];", "p.mesh_cs_search = std::move(found_cs);",
                      "p.search = std::move(found);", "p.search_failed = true;", "logf(", "pipelines_early(p);"],
          fails, "translate_mesh_back: T and S emitted with their modes, S made where its code differs and kept where it "
                 "binds as T")
    calls = [top_level_args(mesh_back[m.end() - 1:]) for m in re.finditer(r"\bemit_spirv\(", mesh_back)]
    if len(calls) != 5 or any(len(a) != 4 or a[3] not in ("table", "0") for a in calls):
        fails.append("translate_mesh_back: each stage emitted with its mode (T's table, S's 0), %d calls: %s" % (len(calls), calls))
    if "return emit_as(-1, [&]" not in block(shader, "std::vector<uint32_t> emit_native_spirv("):
        fails.append("emit_native_spirv: a native stage emitted as =3's (-1)")
    # the draws
    draw = block(draw_src, "static bool draw_one(const State& s, const Attachment color[8], const Attachment& depth, const DrawArgs& a) {")
    order(draw, ["Pipe* pipe = graphics_pipeline(", "const bool search = push_block(*p, tg.width, tg.height, push);",
                 "if (search && gp_two(*p)) {", 'if (p->search_failed) return left(st_no_program, "its search does not translate");',
                 "if (!p->search.empty()) {", "Pipe* sp = graphics_pipeline(*p, fx, il, tg.rtv, tg.nrt, tg.dsv, tg.samples, true);",
                 "if (depth_read) sp = read_only_depth_pipe(*p, fx, il, tg, sp, true);", "if (!pipe_made(*sp)) {",
                 "if (skippable()) return left_pending(", "pipe_wait(*sp);", "if (!(pso = sp->pso.get())) return left(",
                 "st_gp_searching++;", "// the commands", "ID3D12GraphicsCommandList* l = cmd();", "set_pso(l, pso);",
                 "l->SetGraphicsRoot32BitConstants(0, kPushWords, push, 0);"],
          fails, "draw_one: its push block, then S's pipeline where it must search (left out where S was given up), before "
                 "the commands")
    disp = block(draw_src, "static bool dispatch_one(const State& s, uint64_t indirect = 0) {")
    order(disp, ["if (!taken) return left(", "const bool search = push_block(*p, 0, 0, push);", "if (search && gp_two(*p)) {",
                 'if (p->search_failed) return left(st_no_program, "its search does not translate");',
                 "if (!p->search.empty()) {", "Pipe* sp = stage_pipeline(p->search[0], p->key, true, &fresh_s);",
                 "if (!compute_pipe_ready(*sp, fresh_s, compute_wait))", "return left_pending(",
                 "if (!(pso = sp->pso.get())) return left(", "st_gp_searching++;", "ID3D12GraphicsCommandList* l = cmd();",
                 "set_pso(l, pso);", "l->SetComputeRoot32BitConstants(0, kPushWords, push, 0);"],
          fails, "dispatch_one: its push block, then S's pipeline where it must search, as compute_pipe_ready says, before "
                 "the commands")
    mesh = block(draw_src, "static bool mesh_one(const State& s, const Attachment color[8], const Attachment& depth, const MeshArgs& m) {")
    if "const bool batchable = batch_most && !writes && !(gp_two(*p) && p->search_failed);" not in mesh:
        fails.append("mesh_one: with gp_two a program whose S was given up joins no batch")
    order(mesh, ["bool search = push_block(*p, tg.width, tg.height, push);", "if (gp_two(*p) && (search || batchable)) {",
                 'if (search && p->search_failed) return left(st_no_program, "its search does not translate");',
                 "sc[k] = scpipe[k] = stage_pipeline(p->mesh_cs_search[k], p->key, false, &sfresh[k]);",
                 "spipe = graphics_pipeline(*p, fx, no_inputs, tg.rtv, tg.nrt, tg.dsv, tg.samples, true);",
                 "if (depth_read) spipe = read_only_depth_pipe(*p, fx, no_inputs, tg, spipe, true);",
                 "if (!mesh_pipes_ready(tg, *p, spipe ? *spipe : *pipe, sc, sfresh)) {",
                 'return left_pending("its search\'s pipelines are being made", kWorkLeftMesh);',
                 'return left(st_no_pipeline, "no pipeline for its search");', "if (batchable) {",
                 "x.search = search, x.spipe = spipe, x.scpipe[0] = scpipe[0], x.scpipe[1] = scpipe[1];",
                 "x.clean = gp_rule.clean;", "if (mesh_batch_join(x, batch_most, batch_payload_need)) {",
                 "if (search && (spipe || scpipe[0] || scpipe[1])) {", "if (spipe) pso = spipe->pso.get();",
                 "if (scpipe[k]) cs[k] = scpipe[k]->pso.get();", "st_gp_searching++;", "ID3D12GraphicsCommandList* l = cmd();",
                 "set_pso(l, cs[0]);", "set_pso(l, pso);"],
          fails, "mesh_one: its push block, then S's pipelines where it must search or may join a batch, made as T's, kept "
                 "by a member with its clean copies, set where it is drawn on its own")
    emit = block(draw_src, "void mesh_batch_emit() {")
    order(emit, ["if (gp_decides()) {", "for (MeshMember& x : ms) {", "if (!x.search && list_switches().gp_draws == 0)",
                 "for (const auto& [lo, hi] : x.clean)", "if (const LiveRange* r = live.holding(lo, hi); r && r->dirty) {",
                 "x.search = true, gp_rule.searched++, gp_rule.by[kGpBatch]++;", "search |= x.search;", "if (search)",
                 "if (gp_per_draw(*x.p)) gp_push_search(x.push);",
                 "if (!gp_two(*x.p) || (!x.spipe && !x.scpipe[0] && !x.scpipe[1])) continue;",
                 "if (x.spipe) pipe_wait(*x.spipe);", "if (x.spipe && x.spipe->pso) x.pso = x.spipe->pso.get();",
                 "if (x.scpipe[k]) pipe_wait(*x.scpipe[k]);",
                 "if (x.scpipe[k] && x.scpipe[k]->pso) x.cs[k] = x.scpipe[k]->pso.get();", "st_gp_searching++;",
                 "// 1. each header"],
          fails, "mesh_batch_emit: a member whose clean copy is written searches, and one member that searches makes them "
                 "all search, each on S's pipelines, before anything is recorded")
    native = block(draw_src, "int mesh_native_one(")
    order(native, ["if (!taken) return left(", "if (push_block(p, tg.width, tg.height, push) && gp_two(p)) return 0;",
                   "l = cmd();", "set_pso(l, pso);"],
          fails, "mesh_native_one: with gp_two a draw that must search left to the fallback before anything is recorded")
    for what, text in (("draw_one", draw), ("dispatch_one", disp), ("mesh_one", mesh), ("mesh_native_one", native)):
        if text.count("push_block(") != 1:
            fails.append("%s: one push block a draw" % what)
    # (graphics_pipeline picks the stages and asks its memo; graphics_pipeline_keyed keys and makes the pipeline of them)
    pipe = (block(draw_src, "Pipe* graphics_pipeline(const Program& p, const Fixed& fx, const InputLayout& il,") +
            block(draw_src, "Pipe* graphics_pipeline_keyed(const std::vector<Stage>& sv, uint64_t pkey,"))
    for made in ("const std::vector<Stage>& sv = search && !p.search.empty() ? p.search : p.stages;",
                 "graphics_pipeline_keyed(sv, p.key, ",
                 "uint64_t key = hash_of(&sv, ", "d.VS = {sv[0].dxil.data(), sv[0].dxil.size()};",
                 "if (sv.size() > 1) d.PS = {sv[1].dxil.data(), sv[1].dxil.size()};"):
        if made not in pipe:
            fails.append("graphics_pipeline: S's stages when asked, its own key: %s" % made)
    early = block(draw_src, "void pipelines_early(const Program& p) {")
    if "if (p.compute && !p.search.empty()) start(p.search[0]);" not in early:
        fails.append("pipelines_early: S's compute pipeline started as T's is")
    if "for (const Stage& st : p.mesh_cs_search) start(st);" not in early:
        fails.append("pipelines_early: a mesh program's S task and mesh stages' pipelines started as T's are")
    # the cache
    put = block(cache, "std::vector<uint8_t> record_of(const Program& p) {")
    get = block(cache, "std::unique_ptr<Program> program_of(uint64_t key, const uint8_t* d, size_t n) {")
    if "&p.mesh_native, &p.search, &p.mesh_cs_search}" not in put or "(p.search_failed ? 16u : 0u)" not in put:
        fails.append("record_of: S's stages, a mesh program's too, and search_failed kept")
    if "&p->mesh_native, &p->search, &p->mesh_cs_search}" not in get or "p->search_failed = (flags & 16) != 0;" not in get:
        fails.append("program_of: S's stages, a mesh program's too, and search_failed read back")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    parts = {
        "emit_as": block(shader, "std::vector<uint32_t> emit_as(int table, F&& emit) {"),
        "same": block(shader, "bool same_registers(const Stage& t, const Stage& s) {"),
    }
    fails = []
    wiring(fails)
    with tempfile.TemporaryDirectory(prefix="d3d12-gp-two-") as temporary:
        folder = Path(temporary)
        rc, out = build_and_run(args.cxx, parts, folder, "gp_two")
        print(out)
        if rc is None:
            fails.append("emit_as and same_registers do not build")
        elif rc:
            fails.append("an emission's mode or S's registers are not as mode 4 needs")
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                fails.append(f"broken variant {what!r}: {old!r} not found once in {part}")
                continue
            broken = dict(parts, **{part: parts[part].replace(old, new)})
            rc, out = build_and_run(args.cxx, broken, folder, f"broken{i}")
            if rc is None:
                fails.append(f"broken variant {what!r} does not build: {out[:300]}")
            elif rc == 0:
                fails.append(f"broken variant {what!r} passes")
            else:
                print(f"ok: broken ({what}) fails")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("ok: mode 4's two programs wired from the front end to the draws and the cache")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
