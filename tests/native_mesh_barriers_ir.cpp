// (longshot) Group barriers in the Direct3D 12 back end's native task and mesh stages (Profile::hlsl_mesh: gpu/d3d12/d3d_shader.cpp
// native_profile), through the real shader-info pass and EmitSPIRV, without game files or a GPU.
// tests/test_d3d12_native_mesh_barriers.py builds and runs it.
//
// The B580 runs a task or mesh workgroup of OoT's 32 threads as two waves of 16, and a group barrier holds a wave until every
// wave of the workgroup has reached one: a wave that took another path, or left at an early return, leaves the other waiting
// at it, or meeting it at another barrier (the epilogue's), and the native draw hangs the GPU. So under hlsl_mesh:
// - a barrier at the entry point's top level translates, after a branch that closed too;
// - a barrier in a branch fails the translation (NotImplementedException: the compute fallback draws the program);
// - the warp's barrier (Ampere's LDSM lowering, a subgroup's: SPIRV-Cross writes no HLSL for it, and a wave's would order
//   half the warp) is the workgroup's, at the top level only;
// - a mesh stage's branch to no target in a branch (zero outputs and an early return) fails it: the epilogue's barrier after.
// The aliasing profile (the Vulkan back end's, the D3D12 fallback's) translates every one of them as before, the warp's
// barrier a subgroup's. The modules translated go to the folder given (argv[1]) for spirv-val.
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include <spirv/unified1/spirv.hpp>
#include "shader_recompiler/backend/spirv/emit_spirv.h"
#include "shader_recompiler/environment.h"
#include "shader_recompiler/frontend/ir/ir_emitter.h"
#include "shader_recompiler/ir_opt/passes.h"
#include "shader_recompiler/object_pool.h"

using namespace Shader;
using Shader::Backend::SPIRV::EmitSPIRV;

namespace {

std::filesystem::path output_dir;
int failures = 0;

void fail(const std::string& name, const std::string& what) {
    std::printf("FAIL: %s: %s\n", name.c_str(), what.c_str());
    failures++;
}

struct TestEnvironment final : Environment {
    explicit TestEnvironment(Stage s) { stage = s; }
    u64 ReadInstruction(u32) override { return 0; }
    u32 ReadCbufValue(u32, u32) override { return 0; }
    TextureType ReadTextureType(u32) override { return TextureType::Color2D; }
    TexturePixelFormat ReadTexturePixelFormat(u32) override { return TexturePixelFormat::R8_UNORM; }
    bool IsTexturePixelFormatInteger(u32) override { return false; }
    u32 ReadViewportTransformState() override { return 0; }
    u32 TextureBoundBuffer() const override { return 0; }
    u32 LocalMemorySize() const override { return 0; }
    u32 SharedMemorySize() const override { return 0; }
    std::array<u32, 3> WorkgroupSize() const override { return {32, 1, 1}; }
    bool HasHLEMacroState() const override { return false; }
    std::optional<ReplaceConstant> GetReplaceConstBuffer(u32, u32) override { return std::nullopt; }
    void Dump(u64, u64) override {}
};

enum class Shape {
    BarrierTop,           // a barrier at the top level
    BarrierAfterBranch,   // a barrier at the top level, after a branch that closed
    BarrierBranch,        // a barrier in a branch
    WarpBarrierTop,       // the warp's barrier at the top level
    WarpBarrierBranch,    // the warp's barrier in a branch
    UnreachableBranch,    // a branch to no target in a branch (a mesh stage: zero outputs and an early return)
};

const char* name_of(Shape s) {
    switch (s) {
    case Shape::BarrierTop: return "barrier-top";
    case Shape::BarrierAfterBranch: return "barrier-after-branch";
    case Shape::BarrierBranch: return "barrier-branch";
    case Shape::WarpBarrierTop: return "warp-barrier-top";
    case Shape::WarpBarrierBranch: return "warp-barrier-branch";
    case Shape::UnreachableBranch: return "unreachable-branch";
    }
    return "?";
}

bool has_branch(Shape s) {
    return s != Shape::BarrierTop && s != Shape::WarpBarrierTop;
}

bool divergent(Shape s) {
    return s == Shape::BarrierBranch || s == Shape::WarpBarrierBranch || s == Shape::UnreachableBranch;
}

bool warp(Shape s) {
    return s == Shape::WarpBarrierTop || s == Shape::WarpBarrierBranch;
}

/// The program's SPIR-V, or none and the exception's text in error. Its blocks: the entry; for a branch, its body (taken by
/// the threads whose index is not 0) and the merge; the epilogue and the return in the last
std::vector<u32> emit(Stage stage, Shape shape, bool native, std::string& error) {
    ObjectPool<IR::Inst> inst_pool;
    IR::Block entry{inst_pool}, body{inst_pool}, merge{inst_pool};
    IR::Program program;
    program.stage = stage;
    program.output_vertices = stage == Stage::Mesh ? 1 : 0;
    program.mesh.max_vertices = stage == Stage::Mesh ? 1 : 0;
    program.mesh.max_primitives = stage == Stage::Mesh ? 1 : 0;
    program.mesh.payload_words = 1;
    program.workgroup_size = {32, 1, 1};
    const auto add_block = [&](IR::Block& b) {
        program.blocks.push_back(&b);
        IR::AbstractSyntaxNode node{};
        node.type = IR::AbstractSyntaxNode::Type::Block;
        node.data.block = &b;
        program.syntax_list.push_back(node);
    };
    const auto meet = [&](IR::IREmitter& ir) {
        if (warp(shape)) ir.SubgroupBarrier();
        else ir.Barrier();
    };
    add_block(entry);
    IR::IREmitter at_entry{entry};
    if (!has_branch(shape)) {
        meet(at_entry);
        at_entry.Epilogue();
    } else {
        const IR::U1 cond{at_entry.INotEqual(IR::U32{at_entry.CompositeExtract(at_entry.LocalInvocationId(), 0)}, at_entry.Imm32(0))};
        IR::AbstractSyntaxNode if_node{};
        if_node.type = IR::AbstractSyntaxNode::Type::If;
        if_node.data.if_node.cond = cond;
        if_node.data.if_node.body = &body;
        if_node.data.if_node.merge = &merge;
        program.syntax_list.push_back(if_node);
        add_block(body);
        IR::IREmitter in_body{body};
        if (shape == Shape::BarrierBranch || shape == Shape::WarpBarrierBranch) meet(in_body);
        if (shape == Shape::UnreachableBranch) {
            IR::AbstractSyntaxNode unreachable{};
            unreachable.type = IR::AbstractSyntaxNode::Type::Unreachable;
            program.syntax_list.push_back(unreachable);
        }
        IR::AbstractSyntaxNode end_if{};
        end_if.type = IR::AbstractSyntaxNode::Type::EndIf;
        end_if.data.end_if.merge = &merge;
        program.syntax_list.push_back(end_if);
        add_block(merge);
        IR::IREmitter at_merge{merge};
        if (shape == Shape::BarrierAfterBranch) meet(at_merge);
        at_merge.Epilogue();
    }
    IR::AbstractSyntaxNode ret{};
    ret.type = IR::AbstractSyntaxNode::Type::Return;
    program.syntax_list.push_back(ret);
    for (auto it = program.blocks.rbegin(); it != program.blocks.rend(); ++it) program.post_order_blocks.push_back(*it);

    TestEnvironment env{stage};
    Optimization::CollectShaderInfoPass(env, program);

    Profile profile{};
    profile.supported_spirv = 0x00010600;
    profile.support_int64 = true;
    profile.support_int16 = true;
    profile.support_int8 = !native;
    profile.support_descriptor_aliasing = !native;
    profile.hlsl_mesh = native;
    profile.min_ssbo_alignment = 16;
    try {
        return EmitSPIRV(profile, program);
    } catch (const std::exception& e) {
        error = e.what();
        return {};
    }
}

/// The execution scopes of the module's OpControlBarriers, in order
std::vector<u32> barrier_scopes(const std::vector<u32>& code) {
    std::map<u32, u32> constants;
    std::vector<u32> scope_ids, out;
    for (size_t at = 5; at < code.size();) {
        const u32 count{code[at] >> 16};
        if (count == 0 || at + count > code.size()) break;
        const auto op{static_cast<spv::Op>(code[at] & 0xffffu)};
        if (op == spv::Op::OpConstant && count >= 4) constants[code[at + 2]] = code[at + 3];
        if (op == spv::Op::OpControlBarrier && count >= 4) scope_ids.push_back(code[at + 1]);
        at += count;
    }
    for (const u32 id : scope_ids) out.push_back(constants.count(id) ? constants[id] : ~0U);
    return out;
}

size_t count_of(const std::vector<u32>& scopes, u32 scope) {
    size_t n = 0;
    for (const u32 s : scopes) n += s == scope;
    return n;
}

void save(const std::string& name, const std::vector<u32>& code) {
    std::ofstream file(output_dir / (name + ".spv"), std::ios::binary);
    file.write(reinterpret_cast<const char*>(code.data()), static_cast<std::streamsize>(code.size() * sizeof(u32)));
    if (!file) fail(name, "the module was not written");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        std::fprintf(stderr, "usage: native_mesh_barriers_ir <output folder>\n");
        return 2;
    }
    output_dir = argv[1];
    std::filesystem::create_directories(output_dir);
    int modules = 0;
    for (const Stage stage : {Stage::Task, Stage::Mesh}) {
        const std::string s{stage == Stage::Task ? "task" : "mesh"};
        // (the native program with one barrier at the top level: its group barriers, the epilogue's among them)
        std::string error;
        const std::vector<u32> top{emit(stage, Shape::BarrierTop, true, error)};
        const size_t top_barriers{count_of(barrier_scopes(top), spv::ScopeWorkgroup)};
        for (const Shape shape : {Shape::BarrierTop, Shape::BarrierAfterBranch, Shape::BarrierBranch, Shape::WarpBarrierTop,
                                  Shape::WarpBarrierBranch, Shape::UnreachableBranch}) {
            if (shape == Shape::UnreachableBranch && stage != Stage::Mesh) continue;   // (the zero outputs: a mesh stage's)
            for (const bool native : {true, false}) {
                const std::string name{std::string(native ? "native " : "aliasing ") + s + " " + name_of(shape)};
                error.clear();
                const std::vector<u32> code{emit(stage, shape, native, error)};
                if (native && divergent(shape)) {
                    if (!code.empty()) {
                        fail(name, "translated: a group barrier one wave of the workgroup may not reach hangs the other on the "
                                   "GPU (the translation must fail, and the compute fallback draw it)");
                    } else if (error.find("divergent control flow") == std::string::npos) {
                        fail(name, "failed for another reason: " + error);
                    }
                    continue;
                }
                if (code.empty()) {
                    fail(name, "not translated: " + error);
                    continue;
                }
                const std::vector<u32> scopes{barrier_scopes(code)};
                const size_t workgroup{count_of(scopes, spv::ScopeWorkgroup)}, subgroup{count_of(scopes, spv::ScopeSubgroup)};
                if (native) {
                    if (subgroup) {
                        fail(name, "a subgroup's barrier: SPIRV-Cross writes no HLSL for it, and a wave of 16 orders half the warp");
                    }
                    if (workgroup != top_barriers || scopes.size() != top_barriers) {
                        fail(name, std::to_string(workgroup) + " group barriers of " + std::to_string(scopes.size()) +
                                       " barriers, where the program with one barrier at the top level has " +
                                       std::to_string(top_barriers));
                    }
                } else if (warp(shape) && subgroup != 1) {
                    fail(name, "the warp's barrier is no longer a subgroup's: the aliasing profile's SPIR-V changed");
                }
                save(std::string(native ? "native-" : "aliasing-") + s + "-" + name_of(shape), code);
                modules++;
            }
        }
    }
    if (failures) return 1;
    std::printf("ok: %d modules: under hlsl_mesh a group barrier only where every wave reaches it, the warp's the workgroup's; "
                "the aliasing profile as before\n", modules);
    return 0;
}
