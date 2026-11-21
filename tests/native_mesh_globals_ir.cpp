// (longshot) Global memory in the Direct3D 12 back end's native task and mesh stages (Profile::hlsl_mesh: gpu/d3d12/d3d_shader.cpp
// native_profile, no descriptor aliasing and no 8-bit types), through the real shader-info pass and EmitSPIRV, without game
// files or a GPU. tests/test_d3d12_native_mesh_globals.py builds and runs it.
//
// Each stage (task, mesh) loads 64 and 128 bits, and 16 (LoadGlobalS16, as 30 of OoT's mesh programs do), from addresses no
// bound buffer is known for, and stores 64, 128 and 32 bits:
// - native: EmitSPIRV translates it (it threw sirit's null Id: the 64- and 128-bit helpers searched the storage buffers through
//   views a profile without aliasing never declares); those helpers are the u32 ones word by word, word i at addr + 4i; no
//   VariablePointersStorageBuffer (SPIRV-Cross refuses it in HLSL) unless a bound buffer's 8- or 16-bit access needs the
//   storage buffers' compare-exchange helper, whose parameter is a pointer.
// - aliasing (the Vulkan back end's profile and the D3D12 fallback's): the same program's 64- and 128-bit helpers keep their
//   own search through their views, calling no u32 helper.
// The modules go to the folder given (argv[1]) for spirv-val.
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <map>
#include <optional>
#include <set>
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

/// The program's SPIR-V, or none and the exception's text in error
std::vector<u32> emit(Stage stage, bool native, bool narrow_storage, std::string& error) {
    ObjectPool<IR::Inst> inst_pool;
    IR::Block block{inst_pool};
    IR::Program program;
    program.stage = stage;
    program.output_vertices = stage == Stage::Mesh ? 1 : 0;
    program.mesh.max_vertices = stage == Stage::Mesh ? 1 : 0;
    program.mesh.max_primitives = stage == Stage::Mesh ? 1 : 0;
    program.mesh.payload_words = 1;
    program.workgroup_size = {32, 1, 1};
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
    const u64 pool{u64{0x7f} << 32};   // (the window the game's GPU pools are in: an address made up in it)
    const IR::Value pair{ir.LoadGlobal64(ir.Imm64(pool + 0x1000))};
    const IR::Value quad{ir.LoadGlobal128(ir.Imm64(pool + 0x1010))};
    const IR::U32 half{ir.LoadGlobalS16(ir.Imm64(pool + 0x1022))};
    ir.WriteGlobal64(ir.Imm64(pool + 0x2000), pair);
    ir.WriteGlobal128(ir.Imm64(pool + 0x2010), quad);
    ir.WriteGlobal32(ir.Imm64(pool + 0x2020), half);
    ir.Epilogue();

    TestEnvironment env{stage};
    Optimization::CollectShaderInfoPass(env, program);
    if (!program.info.uses_global_memory) {
        error = "the shader-info pass did not see the global accesses";
        return {};
    }
    // (one storage buffer the program binds, its address and size in c1 at 0x10, as the storage buffer pass leaves one)
    program.info.constant_buffer_descriptors.push_back({1, 1});
    program.info.storage_buffers_descriptors.push_back({1, 0x10, 1, true});
    program.info.used_constant_buffer_types |= IR::Type::U32 | IR::Type::U32x2 | IR::Type::U32x4;
    if (narrow_storage) program.info.used_storage_buffer_types |= IR::Type::U16;   // (a bound buffer's 16-bit store)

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

struct Inst {
    spv::Op op;
    std::vector<u32> w;   // (the operands, the opcode's word left out)
};

struct Function {
    u32 id = 0, result = 0, type = 0;
    std::vector<Inst> body;
};

struct Module {
    std::vector<Inst> all;
    std::set<u32> capabilities;
    std::map<u32, std::pair<u32, u32>> ints;   // id: (width, signedness)
    std::map<u32, std::pair<u32, u32>> vectors;   // id: (component, count)
    std::map<u32, std::vector<u32>> function_types;   // id: (return, parameters...)
    std::map<u32, u64> constants;
    u32 void_type = 0;
    std::vector<Function> functions;
};

Module parse(const std::vector<u32>& code) {
    Module m;
    Function* in = nullptr;
    for (size_t at = 5; at < code.size();) {
        const u32 count = code[at] >> 16;
        if (count == 0 || at + count > code.size()) break;
        Inst inst{static_cast<spv::Op>(code[at] & 0xffffu), std::vector<u32>(code.begin() + at + 1, code.begin() + at + count)};
        const auto& w = inst.w;
        switch (inst.op) {
        case spv::Op::OpCapability: m.capabilities.insert(w[0]); break;
        case spv::Op::OpTypeInt: m.ints[w[0]] = {w[1], w[2]}; break;
        case spv::Op::OpTypeVector: m.vectors[w[0]] = {w[1], w[2]}; break;
        case spv::Op::OpTypeVoid: m.void_type = w[0]; break;
        case spv::Op::OpTypeFunction: m.function_types[w[0]] = std::vector<u32>(w.begin() + 1, w.end()); break;
        case spv::Op::OpConstant: {
            u64 v = w[2];
            if (w.size() >= 4) v |= u64{w[3]} << 32;
            m.constants[w[1]] = v;
            break;
        }
        case spv::Op::OpFunction:
            m.functions.push_back({w[1], w[0], w[3], {}});
            in = &m.functions.back();
            break;
        case spv::Op::OpFunctionEnd: in = nullptr; break;
        default: break;
        }
        if (in) in->body.push_back(inst);
        m.all.push_back(std::move(inst));
        at += count;
    }
    return m;
}

u32 int_type(const Module& m, u32 width) {
    for (const auto& [id, t] : m.ints)
        if (t.first == width && t.second == 0) return id;
    return 0;
}

u32 vector_type(const Module& m, u32 component, u32 count) {
    for (const auto& [id, t] : m.vectors)
        if (t.first == component && t.second == count) return id;
    return 0;
}

/// The functions whose type is (params...) -> result
std::vector<const Function*> functions_of(const Module& m, u32 result, const std::vector<u32>& params) {
    std::vector<const Function*> out;
    for (const Function& f : m.functions) {
        const auto it = m.function_types.find(f.type);
        if (it == m.function_types.end()) continue;
        std::vector<u32> want{result};
        want.insert(want.end(), params.begin(), params.end());
        if (it->second == want) out.push_back(&f);
    }
    return out;
}

/// What a helper made of the u32 one calls: for each call to `callee`, the byte offset its address argument adds to the
/// helper's own address parameter (0 for the parameter itself; -1 for anything else), and for a store the component of the
/// helper's data parameter it stores (-1 for anything else)
struct Call {
    long long offset;
    long long component;
};

std::vector<Call> calls_to(const Module& m, const Function& f, u32 callee) {
    std::vector<u32> params;
    std::map<u32, std::pair<u32, u64>> adds;   // result: (base, constant)
    std::map<u32, std::pair<u32, u32>> extracts;   // result: (composite, index)
    std::vector<Call> out;
    for (const Inst& i : f.body) {
        const auto& w = i.w;
        if (i.op == spv::Op::OpFunctionParameter) params.push_back(w[1]);
        if (i.op == spv::Op::OpIAdd && w.size() >= 4) {
            const auto c = m.constants.find(w[3]);
            if (c != m.constants.end()) adds[w[1]] = {w[2], c->second};
        }
        if (i.op == spv::Op::OpCompositeExtract && w.size() >= 4) extracts[w[1]] = {w[2], w[3]};
        if (i.op != spv::Op::OpFunctionCall || w[2] != callee) continue;
        Call c{-1, -1};
        if (w.size() >= 4 && !params.empty()) {
            if (w[3] == params[0]) c.offset = 0;
            const auto a = adds.find(w[3]);
            if (a != adds.end() && a->second.first == params[0]) c.offset = static_cast<long long>(a->second.second);
        }
        if (w.size() >= 5 && params.size() >= 2) {
            const auto e = extracts.find(w[4]);
            if (e != extracts.end() && e->second.first == params[1]) c.component = e->second.second;
        }
        out.push_back(c);
    }
    return out;
}

void save(const std::string& name, const std::vector<u32>& code) {
    std::ofstream file(output_dir / (name + ".spv"), std::ios::binary);
    file.write(reinterpret_cast<const char*>(code.data()), static_cast<std::streamsize>(code.size() * sizeof(u32)));
    if (!file) fail(name, "the module was not written");
}

/// The 64- or 128-bit helpers of a native module: each the u32 one's n calls, word i at addr + 4i (a store: component i)
void check_words(const Module& m, const std::string& name, u32 n) {
    const u32 u32_type{int_type(m, 32)}, u64_type{int_type(m, 64)}, vec{vector_type(m, u32_type, n)};
    const auto u32_loads{functions_of(m, u32_type, {u64_type})};
    const auto u32_stores{functions_of(m, m.void_type, {u64_type, u32_type})};
    const auto loads{functions_of(m, vec, {u64_type})};
    const auto stores{functions_of(m, m.void_type, {u64_type, vec})};
    if (u32_loads.size() != 1 || u32_stores.size() != 1 || loads.size() != 1 || stores.size() != 1) {
        fail(name, "not one u32 load and store helper and one " + std::to_string(32 * n) + "-bit load and store helper");
        return;
    }
    const std::vector<Call> load_calls{calls_to(m, *loads[0], u32_loads[0]->id)};
    const std::vector<Call> store_calls{calls_to(m, *stores[0], u32_stores[0]->id)};
    bool words{load_calls.size() == n && store_calls.size() == n};
    for (u32 i = 0; words && i < n; ++i) {
        words = load_calls[i].offset == 4 * i && store_calls[i].offset == 4 * i && store_calls[i].component == i;
    }
    if (!words) {
        fail(name, "the " + std::to_string(32 * n) + "-bit helpers are not the u32 ones word by word (" +
                       std::to_string(load_calls.size()) + " loads, " + std::to_string(store_calls.size()) + " stores of " +
                       std::to_string(n) + ", each word at addr + 4i)");
    }
}

/// The 64- and 128-bit helpers of an aliasing module: their own search, no call to a u32 helper
void check_own_search(const Module& m, const std::string& name) {
    const u32 u32_type{int_type(m, 32)}, u64_type{int_type(m, 64)};
    const auto u32_loads{functions_of(m, u32_type, {u64_type})};
    const auto u32_stores{functions_of(m, m.void_type, {u64_type, u32_type})};
    for (u32 n : {2u, 4u}) {
        const u32 vec{vector_type(m, u32_type, n)};
        const auto loads{functions_of(m, vec, {u64_type})};
        const auto stores{functions_of(m, m.void_type, {u64_type, vec})};
        if (u32_loads.size() != 1 || u32_stores.size() != 1 || loads.size() != 1 || stores.size() != 1) {
            fail(name, "not one u32 and one " + std::to_string(32 * n) + "-bit load and store helper");
            continue;
        }
        if (!calls_to(m, *loads[0], u32_loads[0]->id).empty() || !calls_to(m, *stores[0], u32_stores[0]->id).empty()) {
            fail(name, "the " + std::to_string(32 * n) + "-bit helpers call the u32 ones: the aliasing profile's SPIR-V changed");
        }
    }
}

bool has_variable_pointers(const Module& m) {
    return m.capabilities.count(static_cast<u32>(spv::CapabilityVariablePointersStorageBuffer)) != 0 ||
           m.capabilities.count(static_cast<u32>(spv::CapabilityVariablePointers)) != 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        std::fprintf(stderr, "usage: native_mesh_globals_ir <output folder>\n");
        return 2;
    }
    output_dir = argv[1];
    std::filesystem::create_directories(output_dir);
    int modules = 0;
    for (const Stage stage : {Stage::Task, Stage::Mesh}) {
        const std::string s{stage == Stage::Task ? "task" : "mesh"};
        // native, its narrow accesses all global: translated, the helpers word by word, no variable pointers
        std::string error;
        std::vector<u32> code{emit(stage, true, false, error)};
        if (code.empty()) {
            fail("native " + s, "not translated: " + error);
        } else {
            const Module m{parse(code)};
            check_words(m, "native " + s, 2);
            check_words(m, "native " + s, 4);
            if (has_variable_pointers(m)) {
                fail("native " + s, "VariablePointersStorageBuffer declared with no bound buffer's 8- or 16-bit access: "
                                    "SPIRV-Cross refuses it in HLSL");
            }
            save("native-" + s, code), modules++;
        }
        // native with a bound buffer's 16-bit store: the storage buffers' compare-exchange helper is there, and its capability
        code = emit(stage, true, true, error);
        if (code.empty()) {
            fail("native " + s + " with a bound 16-bit store", "not translated: " + error);
        } else {
            if (!has_variable_pointers(parse(code))) {
                fail("native " + s + " with a bound 16-bit store",
                     "no VariablePointersStorageBuffer: the storage compare-exchange helper is gone where it is needed");
            }
            save("native-" + s + "-narrow-storage", code), modules++;
        }
        // aliasing: the 64- and 128-bit helpers as before
        code = emit(stage, false, false, error);
        if (code.empty()) {
            fail("aliasing " + s, "not translated: " + error);
        } else {
            check_own_search(parse(code), "aliasing " + s);
            save("aliasing-" + s, code), modules++;
        }
    }
    if (failures) return 1;
    std::printf("ok: %d modules: the native task and mesh stages' 64- and 128-bit global helpers are the u32 ones word by "
                "word, without variable pointers; the aliasing profile's keep their own search\n", modules);
    return 0;
}
