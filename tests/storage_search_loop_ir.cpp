// tests/test_d3d12_storage_search_loop.py's fixture: compute stages whose 49 global accesses search single storage buffers
// and then storage buffer tables (global_table_loop on), through the real shader-info pass and EmitSPIRV under the Direct3D 12
// back end's profile (gpu/d3d12/d3d_shader.cpp profile()), with mma_layout.h storage_search_loop off and on. Made-up
// addresses and descriptors, no game data.
//   storage_search_loop_ir <out folder>
// writes <case>_off.spv and <case>_on.spv for each case:
//   many:        13 singles (11 in c1, 2 in c3), then four tables of 16 and one of 3 in c4 (as OoT's culling stages)
//   few:         2 singles, then the tables (fewer than STORAGE_ARRAY_MIN: no array)
// (a single after a table, the other case without the array, is tests/test_d3d12_ssbo_array_registers.py's: Eden's singles are
// numbered apart from the tables, so such a stage does not emit at all, with the switch off as on)
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <spirv/unified1/spirv.hpp>
#include "shader_recompiler/backend/spirv/emit_spirv.h"
#include "shader_recompiler/backend/spirv/mma_layout.h"
#include "shader_recompiler/environment.h"
#include "shader_recompiler/frontend/ir/ir_emitter.h"
#include "shader_recompiler/ir_opt/passes.h"
#include "shader_recompiler/object_pool.h"

using namespace Shader;
using Shader::Backend::SPIRV::EmitSPIRV;

namespace {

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
    std::array<u32, 3> WorkgroupSize() const override { return {64, 1, 1}; }
    bool HasHLEMacroState() const override { return false; }
    std::optional<ReplaceConstant> GetReplaceConstBuffer(u32, u32) override { return std::nullopt; }
    void Dump(u64, u64) override {}
};

Profile d3d12_profile() {   // (d3d_shader.cpp profile(), for a B580: int64 atomics, wave_fadd on)
    Profile q{};
    q.supported_spirv = 0x00010600;
    q.unified_descriptor_binding = true;
    q.support_descriptor_aliasing = true;
    q.support_int8 = q.support_int16 = q.support_int64 = true;
    q.support_uniform_and_storage_buffer_8bit = q.support_storage_buffer_8bit = true;
    q.support_uniform_and_storage_buffer_16bit = q.support_storage_buffer_16bit = true;
    q.support_vertex_instance_id = false;
    q.support_float_controls = true;
    q.support_separate_denorm_behavior = q.support_separate_rounding_mode = true;
    q.support_fp32_denorm_preserve = q.support_fp32_denorm_flush = true;
    q.support_fp16_signed_zero_nan_preserve = q.support_fp32_signed_zero_nan_preserve = true;
    q.support_vote = true;
    q.supported_subgroup_stages = 0x7FFFFFFF;
    q.support_typeless_image_loads = true;
    q.support_demote_to_helper_invocation = true;
    q.support_int64_atomics = true;
    q.support_float32_atomic_add = false;
    q.combine_f32_adds = true;
    q.support_derivative_control = true;
    q.support_native_ndc = false;
    q.support_scaled_attributes = false;
    q.support_multi_viewport = true;
    q.support_sampled_image_array_nonuniform_indexing = true;
    q.support_storage_image_array_nonuniform_indexing = true;
    q.support_uniform_texel_buffer_array_nonuniform_indexing = true;
    q.support_storage_texel_buffer_array_nonuniform_indexing = true;
    q.warp_size_potentially_larger_than_guest = false;
    q.max_subgroup_size = 32;
    q.lower_left_origin_mode = false;
    q.need_declared_frag_colors = false;
    q.has_broken_spirv_fragment_shuffle = false;
    q.has_no_point_coord = true;
    q.need_gather_subpixel_offset = true;
    q.min_ssbo_alignment = 16;
    return q;
}

enum class Case { Many, Few };

std::vector<u32> emit(Case which, int accesses, std::string& error) {
    ObjectPool<IR::Inst> inst_pool;
    IR::Block block{inst_pool};
    IR::Program program;
    program.stage = Stage::Compute;
    program.workgroup_size = {64, 1, 1};
    program.blocks.push_back(&block);
    program.post_order_blocks.push_back(&block);
    IR::AbstractSyntaxNode node{};
    node.type = IR::AbstractSyntaxNode::Type::Block;
    node.data.block = &block;
    program.syntax_list.push_back(node);
    IR::AbstractSyntaxNode ret{};
    ret.type = IR::AbstractSyntaxNode::Type::Return;
    program.syntax_list.push_back(ret);

    IR::IREmitter ir{block};
    // (addresses from a constant buffer word, so nothing folds: c2's first words, plus a step an access)
    const IR::U32 lo{ir.GetCbuf(ir.Imm32(2), ir.Imm32(0))};
    const IR::U32 hi{ir.GetCbuf(ir.Imm32(2), ir.Imm32(4))};
    const IR::U64 base{ir.PackUint2x32(ir.CompositeConstruct(lo, hi))};
    const int loads = accesses * 4 / 5, stores = accesses - loads;
    IR::U32 sum{ir.Imm32(0)};
    for (int i = 0; i < loads; i++) {
        const IR::U64 at{ir.IAdd(base, ir.Imm64(u64(0x40) * u64(i)))};
        sum = ir.IAdd(sum, ir.LoadGlobal32(at));
    }
    for (int i = 0; i < stores; i++) {
        const IR::U64 at{ir.IAdd(base, ir.Imm64(u64(0x10000) + u64(0x40) * u64(i)))};
        ir.WriteGlobal32(at, ir.IAdd(sum, ir.Imm32(u32(i))));
    }
    ir.Epilogue();

    TestEnvironment env{Stage::Compute};
    Optimization::CollectShaderInfoPass(env, program);
    if (!program.info.uses_global_memory) {
        error = "the shader-info pass did not see the global accesses";
        return {};
    }
    // (one bound storage buffer, its address and size in c1 at 0x10; four tables of 16 and one of 3 in c4, as OoT's culling)
    program.info.constant_buffer_descriptors.clear();
    program.info.constant_buffer_descriptors.push_back({1, 1});
    program.info.constant_buffer_descriptors.push_back({2, 1});
    program.info.constant_buffer_descriptors.push_back({3, 1});
    program.info.constant_buffer_descriptors.push_back({4, 1});
    auto& sb{program.info.storage_buffers_descriptors};
    const u32 in_c1{which == Case::Many ? 11U : 2U};
    for (u32 i = 0; i < in_c1; i++) sb.push_back({1, 0x10 + 0x10 * i, 1, true});
    if (which == Case::Many) {
        for (u32 i = 0; i < 2; i++) sb.push_back({3, 0x20 + 0x10 * i, 1, true});
    }
    for (u32 t = 0; t < 4; t++) sb.push_back({4, 0x100 + 0x100 * t, 16, true});
    sb.push_back({4, 0x500, 3, true});
    program.info.used_constant_buffer_types |= IR::Type::U32 | IR::Type::U32x2 | IR::Type::U32x4;
    const Profile profile{d3d12_profile()};
    try {
        return EmitSPIRV(profile, program);
    } catch (const std::exception& e) {
        error = e.what();
        return {};
    }
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return std::fprintf(stderr, "usage: storage_search_loop_ir <out folder>\n"), 2;
    const std::filesystem::path out{argv[1]};
    int rc = 0;
    Shader::Backend::SPIRV::global_table_loop = true;
    const std::pair<Case, const char*> cases[]{{Case::Many, "many"}, {Case::Few, "few"}};
    for (const auto& [which, case_name] : cases) {
        for (const bool loop : {false, true}) {
            Shader::Backend::SPIRV::storage_search_loop = loop;
            std::string error;
            const std::vector<u32> code{emit(which, 49, error)};
            const std::string name{std::string(case_name) + (loop ? "_on" : "_off")};
            if (code.empty()) {
                std::printf("FAIL: %s: %s\n", name.c_str(), error.c_str());
                rc = 1;
                continue;
            }
            std::ofstream f(out / (name + ".spv"), std::ios::binary);
            f.write(reinterpret_cast<const char*>(code.data()), static_cast<std::streamsize>(code.size() * sizeof(u32)));
            std::printf("%s: %zu words of SPIR-V\n", name.c_str(), code.size());
        }
    }
    Shader::Backend::SPIRV::storage_search_loop = false;
    return rc;
}
