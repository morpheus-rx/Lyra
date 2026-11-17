// (longshot) The Direct3D 12 back end's shaders (docs/d3d12.md, section 3): a bound NVN2 program read from guest memory and
// lowered to Maxwell as gpu/vk/vk_shader.cpp does it, translated by Eden's recompiler to SPIR-V with the D3D12 profile, its
// descriptors given registers that do not overlap (d3d_shader.h), then to DXIL by Mesa's spirv_to_dxil, loaded at run time, with
// the BYPASS hash in place of a signature (section 3.5: the OS's runtime takes it).
//
// What is the Vulkan back end's here, simplified for M2: the program reading and lowering, the environment the translator asks,
// the texture answers that make a program's variants. Mesh programs (NVN2's task and mesh stages) take Eden's compute fallback,
// as the Vulkan back end on a GPU without mesh shaders (translate_mesh_into). Not yet: the program cache, translations on worker
// threads.
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "shader_recompiler/backend/bindings.h"
#include "shader_recompiler/backend/spirv/emit_spirv.h"
#include "shader_recompiler/backend/spirv/mma_layout.h"
#include "shader_recompiler/environment.h"
#include "shader_recompiler/exception.h"
#include "shader_recompiler/frontend/ampere/lower_to_maxwell.h"
#include "shader_recompiler/frontend/ampere/program_address_map.h"
#include "shader_recompiler/frontend/ampere/program_capture.h"
#include "shader_recompiler/frontend/ir/program.h"
#include "shader_recompiler/frontend/maxwell/control_flow.h"
#include "shader_recompiler/frontend/maxwell/translate_program.h"
#include "shader_recompiler/host_translate_info.h"
#include "shader_recompiler/ir_opt/fragment_output_guard.h"
#include "shader_recompiler/object_pool.h"
#include "shader_recompiler/profile.h"
#include "shader_recompiler/program_header.h"

#include "d3d_shader.h"

#include "spirv_to_dxil.h"   // (third_party/mesa-spirv-to-dxil: the DLL's interface)

// (collect_shader_info_pass.cpp: NVN2 compute's storage buffer table for the program translated on this thread, and where its c0
// layout ends; declared by hand as gpu/vk/vk_shader.cpp does, so no Eden header changes)
namespace Shader::Optimization {
extern thread_local uint32_t g_nvn2_compute_ssbo_base;
extern thread_local uint32_t g_nvn2_compute_ssbo_count;
extern thread_local uint32_t g_nvn2_compute_layout_end;
}  // namespace Shader::Optimization

namespace d3d {
namespace {

constexpr uint32_t kControlMagic = 0x98761234;
constexpr uint32_t kControlSize = 0xd8;
constexpr uint32_t kAmpereHeader = 128;

uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {
    const uint8_t* b = (const uint8_t*)p;
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 0x100000001b3ull;
    return h;
}

// ---------------------------------------------------------------- the game's programs (gpu/vk/vk_shader.cpp's Code)

/// A stage's package, read from guest memory and lowered to Maxwell
struct Code {
    int stage = -1;   // NVN stage: 0 vertex, 1 fragment, 5 compute, 6 task, 7 mesh
    uint64_t key = 0;
    std::vector<uint64_t> code;   // header (0x50 bytes, zeros for compute), Maxwell instructions, native address map
    std::vector<uint8_t> c1;
    uint32_t local[3]{};
    uint32_t shared_memory = 0, local_memory = 0;   // (compute: the control section's +0x64, +0x68)
    uint32_t texture_bound = ~0u;
    // (task / mesh: control section +0x58 threads 15:0, payload bytes 31:16; +0x60 max primitives 15:0, max vertices 31:16; +0x5f
    // the output topology, 1 points, 3 triangles)
    uint32_t mesh_threads = 0, payload_bytes = 0, max_vertices = 0, max_primitives = 0, topology = 0;
    bool header_only = false;   // (a graphics header and no code: NVN2's per-primitive output map of a mesh program)
    uint8_t sph[sizeof(Shader::ProgramHeader)]{};
    bool ok = false;
    std::string why;
};

bool control_end(const uint8_t* ctl, uint32_t* end_out) {
    uint32_t magic, len, c1o, end;
    uint16_t st;
    std::memcpy(&magic, ctl, 4);
    std::memcpy(&len, ctl + 0x38, 4);
    std::memcpy(&c1o, ctl + 0x40, 4);
    std::memcpy(&end, ctl + 0x44, 4);
    std::memcpy(&st, ctl + 0x56, 2);
    if (magic != kControlMagic || !len || end > (16u << 20) || c1o > end || len > end || st > 7) return false;
    return *end_out = end, true;
}

Code parse_code(const uint8_t* ctl, const std::vector<uint8_t>& area) {
    Code c;
    uint32_t len, c1o;
    uint16_t st;
    std::memcpy(&len, ctl + 0x38, 4);
    std::memcpy(&c1o, ctl + 0x40, 4);
    std::memcpy(&st, ctl + 0x56, 2);
    c.key = hash_bytes(area.data(), area.size(), hash_bytes(ctl, kControlSize));
    c.stage = st;
    if (st == 6 || st == 7) {
        uint32_t w58, w60;
        std::memcpy(&w58, ctl + 0x58, 4), std::memcpy(&w60, ctl + 0x60, 4);
        c.mesh_threads = w58 & 0xFFFF, c.payload_bytes = w58 >> 16;
        c.max_primitives = w60 & 0xFFFF, c.max_vertices = w60 >> 16;
        c.topology = ctl[0x5f];
    }
    const bool graphics = st != 5;
    const uint32_t hdr = graphics ? kAmpereHeader : 0;
    if (graphics) std::memcpy(c.sph, area.data(), std::min<size_t>(sizeof c.sph, area.size()));
    if (graphics && len <= hdr + 16) {   // (a header alone)
        c.header_only = true;
        c.ok = true;
        return c;
    }
    using Shader::Ampere::Instruction;
    std::vector<Instruction> native;
    Shader::Ampere::ProgramCaptureState capture;
    uint32_t outside = ~0u;   // (the word the capture read as a branch out of every program: the program ends before it)
    for (uint32_t i = 0; hdr + (i + 1) * sizeof(Instruction) <= len; i++) {
        Instruction& insn = native.emplace_back();
        std::memcpy(&insn, area.data() + hdr + i * sizeof(Instruction), sizeof insn);
        const auto r = capture.Observe(insn, i);
        if (r == Shader::Ampere::ProgramCaptureState::Result::InvalidTarget) {
            native.pop_back();
            outside = i;
            break;
        }
        if (r == Shader::Ampere::ProgramCaptureState::Result::Complete) break;
    }
    Shader::Ampere::native_matrix_multiply = false;   // (no cooperative matrices here: the exact expansion)
    const auto lowered = Shader::Ampere::LowerToMaxwell(native);
    if (!lowered) {
        char why[256];
        snprintf(why, sizeof why, "does not lower at +%#x: %s%s", lowered.error_offset, std::string(lowered.error).c_str(),
                 outside != ~0u ? " (and a branch leaves the program)" : "");
        c.why = why;
        return c;
    }
    c.texture_bound = lowered.required_texture_buffer;
    c.code.assign(sizeof(Shader::ProgramHeader) / 8, 0);
    if (graphics) std::memcpy(c.code.data(), area.data(), sizeof(Shader::ProgramHeader));
    for (const uint64_t instruction : lowered.instructions) {
        if (c.code.size() * 8 % 32 == 0) c.code.push_back(0);   // (the Maxwell scheduling word)
        c.code.push_back(instruction);
    }
    c.code.push_back(0);
    Shader::Ampere::AppendNativeAddressMap(c.code, lowered.source_instruction_offsets);
    c.c1.assign(area.begin() + c1o, area.end());
    if (!graphics) {
        std::memcpy(c.local, ctl + 0x58, 12);
        std::memcpy(&c.shared_memory, ctl + 0x64, 4);
        std::memcpy(&c.local_memory, ctl + 0x68, 4);
        uint32_t warp_local = 0;   // (+0x50: the same times 32; a size that does not match it is not trusted)
        std::memcpy(&warp_local, ctl + 0x50, 4);
        if (c.local_memory && (uint64_t{c.local_memory} * 32 != warp_local || c.local_memory > (64u << 10))) c.local_memory = 0;
    }
    c.ok = true;
    return c;
}

Code read_code(const nvn_stage_data& sd) {
    uint8_t ctl[kControlSize];
    uint32_t end = 0;
    if (!sd.control || !sd.data || !host->gpu_read(sd.control, ctl, sizeof ctl) || !control_end(ctl, &end)) return Code{};
    std::vector<uint8_t> area(end);
    if (!host->gpu_read(sd.data, area.data(), end)) return Code{};
    return parse_code(ctl, area);
}

const Shader::ProgramHeader& header_of(const Code& c) { return *reinterpret_cast<const Shader::ProgramHeader*>(c.sph); }

// ---------------------------------------------------------------- what the translator asks of the bound state

/// (gpu/vk/vk_shader.cpp handle_is_integer: the formats sampled as integers, a stencil view's among them)
bool format_is_integer(int nvn_format) {
    switch (nvn_format) {
    case NVN_FORMAT_R8UI: case NVN_FORMAT_R8I: case NVN_FORMAT_RG8UI: case NVN_FORMAT_RG8I: case NVN_FORMAT_RGBA8UI:
    case NVN_FORMAT_RGBA8I: case NVN_FORMAT_RGBX8UI: case NVN_FORMAT_RGBX8I: case NVN_FORMAT_R16UI: case NVN_FORMAT_R16I:
    case NVN_FORMAT_RG16UI: case NVN_FORMAT_RG16I: case NVN_FORMAT_RGBA16UI: case NVN_FORMAT_RGBA16I: case NVN_FORMAT_RGBX16UI:
    case NVN_FORMAT_RGBX16I: case NVN_FORMAT_R32UI: case NVN_FORMAT_R32I: case NVN_FORMAT_RG32UI: case NVN_FORMAT_RG32I:
    case NVN_FORMAT_RGBA32UI: case NVN_FORMAT_RGBA32I: case NVN_FORMAT_RGBX32UI: case NVN_FORMAT_RGBX32I:
    case NVN_FORMAT_RGB10A2UI: case NVN_FORMAT_STENCIL8:
        return true;
    default:
        return false;
    }
}
Shader::TextureType handle_texture_type(uint32_t handle) {
    nvn_tex t;
    nvn_view v;
    bool has_view = false;
    if (!handle || !texture_of((int)(handle & 0xFFFFF), &t, &v, &has_view)) return Shader::TextureType::Color2D;
    return texture_type_of(has_view && v.set_target ? v.target : t.d.target);
}
bool handle_is_integer(uint32_t handle) {
    nvn_tex t;
    nvn_view v;
    bool has_view = false;
    if (!handle || !texture_of((int)(handle & 0xFFFFF), &t, &v, &has_view)) return false;
    return format_is_integer(has_view && v.set_format ? v.format : t.d.format);
}
uint8_t texture_answer(uint32_t handle) {
    return handle ? (uint8_t)((uint8_t)handle_texture_type(handle) | (handle_is_integer(handle) ? 0x80 : 0)) : 0xFF;
}

class Env final : public Shader::Environment {
public:
    Env(const State& state, const Code& c, Shader::Stage st) : s{state}, nvn{c} {
        stage = st;
        start_address = st == Shader::Stage::Compute ? static_cast<u32>(sizeof(Shader::ProgramHeader)) : 0;
        if (st != Shader::Stage::Compute) {
            std::memcpy(&sph, reinterpret_cast<const uint8_t*>(nvn.code.data()), sizeof sph);
            local_memory = static_cast<uint32_t>(sph.LocalMemorySize()) + sph.common3.shader_local_memory_crs_size;
        } else {
            local_memory = nvn.local_memory;
        }
        is_proprietary_driver = true;
    }
    u64 ReadInstruction(u32 address) override { return address / 8 < nvn.code.size() ? nvn.code[address / 8] : 0; }
    u32 TranslateProgramAddress(u32 address) const override {
        if (const auto t = Shader::Ampere::NativeProgramAddress(nvn.code, address)) return *t;
        throw Shader::RuntimeError("indirect branch to native address {:#x}, not in the program", address);
    }
    u32 ReadCbufValue(u32 index, u32 offset) override {
        if (index == 1) {
            uint32_t v = 0;
            if ((size_t)offset + 4 <= nvn.c1.size()) std::memcpy(&v, nvn.c1.data() + offset, 4);
            return v;
        }
        if (index == 0 || index == 2) return driver_bank_word(s, (int)index, nvn.stage, offset);
        if (index >= 3 && index < 3 + 16) {
            const nvn_p_bind_buf& u = s.ubo[nvn.stage][index - 3];
            uint32_t v = 0;
            if (u.addr && (uint64_t)offset + 4 <= (uint64_t)u.size) host->gpu_read(u.addr + offset, &v, 4);
            return v;
        }
        return 0;
    }
    Shader::TextureType ReadTextureType(u32 handle) override {
        questions++;
        return handle_texture_type(handle);
    }
    Shader::TexturePixelFormat ReadTexturePixelFormat(u32) override { return Shader::TexturePixelFormat{}; }
    bool IsTexturePixelFormatInteger(u32 handle) override {
        questions++;
        return handle_is_integer(handle);
    }
    u32 ReadViewportTransformState() override { return 1; }
    u32 TextureBoundBuffer() const override {
        if (nvn.texture_bound != ~0u) return nvn.texture_bound;
        return stage == Shader::Stage::Compute ? 0 : 2;   // (NVN2 compute: handles in c0)
    }
    u32 LocalMemorySize() const override { return local_memory; }
    u32 SharedMemorySize() const override { return nvn.shared_memory; }
    std::array<u32, 3> WorkgroupSize() const override {
        return {std::max(1u, nvn.local[0]), std::max(1u, nvn.local[1]), std::max(1u, nvn.local[2])};
    }
    // (the draw's base vertex, base instance and draw index, which NVN's draw macros put in c0 at 0x640.. of the vertex stage)
    bool HasHLEMacroState() const override { return stage == Shader::Stage::VertexA || stage == Shader::Stage::VertexB; }
    bool HasNativeInstructions() const override { return true; }
    bool IsNativeProgram() const override { return true; }
    bool IsCbufStorageBufferPointer(u32 index, u32 offset) override {
        if (index == 1) return false;
        const uint64_t key = (uint64_t)index << 32 | offset;
        if (const auto it = pointer_answers.find(key); it != pointer_answers.end()) return it->second;
        const uint64_t v = ReadCbufValue(index, offset) | (uint64_t)ReadCbufValue(index, offset + 4) << 32;
        const bool pointer = v && !(v & 3) && host->gpu_guest(v) && pool_end(v) > v;
        pointer_answers.emplace(key, pointer);
        return pointer;
    }
    std::optional<Shader::ReplaceConstant> GetReplaceConstBuffer(u32 bank, u32 offset) override {
        if (bank != 0 || !HasHLEMacroState()) return std::nullopt;
        switch (offset) {
        case 0x640: return Shader::ReplaceConstant::BaseVertex;
        case 0x644: return Shader::ReplaceConstant::BaseInstance;
        case 0x648: return Shader::ReplaceConstant::DrawID;
        default: return std::nullopt;
        }
    }
    void Dump(u64, u64) override {}
    /// A task or mesh program's SET_MESH_SHADER_A / B and SET_MESH_INIT_SHADER, and (mesh) the header-only stage whose output map
    /// lists its per-primitive outputs (gpu/vk/vk_shader.cpp's)
    void set_mesh(const std::array<u32, 3>& registers, const uint8_t* primitive_sph) {
        mesh_registers = registers;
        if (primitive_sph) std::memcpy(&mesh_primitive_header, primitive_sph, sizeof mesh_primitive_header);
    }
    int questions = 0;

private:
    const State& s;
    const Code& nvn;
    uint32_t local_memory = 0;
    std::unordered_map<uint64_t, bool> pointer_answers;
};

// ---------------------------------------------------------------- the D3D12 profile

const Shader::Profile& profile() {
    static const Shader::Profile p = [] {
        Shader::Profile q{};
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
        q.support_viewport_index_layer_non_geometry = dev.caps.vp_rt_index_any;
        q.support_typeless_image_loads = true;
        q.support_demote_to_helper_invocation = true;
        q.support_int64_atomics = dev.caps.int64_atomics;
        q.support_float32_atomic_add = false;   // (DXIL has no float atomic add: Eden's compare-exchange loop)
        q.support_derivative_control = true;
        q.support_native_ndc = false;   // (the vertex stage converts NVN's -1..1 depth: RuntimeInfo::convert_depth_mode)
        q.support_scaled_attributes = false;
        q.support_multi_viewport = true;
        q.support_sampled_image_array_nonuniform_indexing = true;
        q.support_storage_image_array_nonuniform_indexing = true;
        q.support_uniform_texel_buffer_array_nonuniform_indexing = true;
        q.support_storage_texel_buffer_array_nonuniform_indexing = true;
        // (the guest's 32-lane warps as the host's: docs/d3d12.md section 3.4 is the 16-lane path, after M2)
        q.warp_size_potentially_larger_than_guest = false;
        q.max_subgroup_size = 32;
        q.lower_left_origin_mode = false;
        q.need_declared_frag_colors = false;
        q.has_broken_spirv_fragment_shuffle = false;
        // (D3D12 draws a point as a pixel, with no sprite coordinate: Mesa's spirv_to_dxil makes PointCoord a varying the vertex
        // stage never writes, and the pipeline does not link. Its reads are the pixel's centre)
        q.has_no_point_coord = true;
        // (gathers nudged by 1/512 of a texel on AMD's and Intel's GPUs, as the Vulkan back end's vendor fixes have it)
        q.need_gather_subpixel_offset = dev.vendor == 0x8086 || dev.vendor == 0x1002;
        q.min_ssbo_alignment = 16;   // (D3D12_RAW_UAV_SRV_BYTE_ALIGNMENT)
        return q;
    }();
    return p;
}

Shader::HostTranslateInfo host_info() {
    Shader::HostTranslateInfo h{};
    h.support_handle_table_arrays = true;
    h.support_float64 = dev.caps.fp64;
    h.support_float16 = dev.caps.fp16;
    h.support_int64 = dev.caps.int64;
    h.needs_demote_reorder = false;
    h.support_snorm_render_buffer = true;
    h.support_viewport_index_layer = dev.caps.vp_rt_index_any;
    h.min_ssbo_alignment = 16;
    h.support_geometry_shader_passthrough = false;
    h.support_conditional_barrier = true;
    return h;
}

void translator_init() {
    static std::once_flag once;
    std::call_once(once, [] {
        // (as gpu/vk/vk_coopmat.cpp coopmat_init: colour outputs NaN-guarded on every card, positions invariant off NVIDIA's.
        // Out-of-bounds texel fetches are zero in D3D12 itself)
        const char* e = getenv("RX_VK_NAN_GUARD");
        Shader::Backend::SPIRV::frag_nan_guard = !e || atoi(e) != 0;
        Shader::Backend::SPIRV::position_invariant = dev.vendor != 0x10DE;
        Shader::Backend::SPIRV::fetch_bounds = false;
        Shader::Backend::SPIRV::fetch_bounds_buffers = false;
        Shader::Backend::SPIRV::nan_bits = false;
        Shader::Backend::SPIRV::global_table_loop = false;
    });
}

// ---------------------------------------------------------------- translation (Eden)

struct Pools {
    Shader::ObjectPool<Shader::IR::Inst> insts{8192};
    Shader::ObjectPool<Shader::IR::Block> blocks{32};
    Shader::ObjectPool<Shader::Maxwell::Flow::Block> flow_blocks{32};
};
struct Translation {
    Pools pools;
    Shader::IR::Program program;
};

/// (RX_D3D12_IR=<folder>) a stage's Eden IR, as it is emitted, written to <folder>/ir_<program key>_<stage>.txt
void dump_ir(uint64_t key, const char* stage, const Shader::IR::Program& prog) {
    static const char* dir = getenv("RX_D3D12_IR");
    if (!dir || !*dir) return;
    char path[600];
    snprintf(path, sizeof path, "%s/ir_%016llx_%s.txt", dir, (unsigned long long)key, stage);
    if (FILE* f = fopen(path, "w")) {
        const std::string text = Shader::IR::DumpProgram(prog);
        fwrite(text.data(), 1, text.size(), f);
        fclose(f);
    }
}

/// (one_exit: NVN2's task and mesh programs, whose counts are set at their one exit, as Eden's pipeline cache does)
std::unique_ptr<Translation> translate(Env& env, bool graphics, bool one_exit = false) {
    auto t = std::make_unique<Translation>();
    Shader::Maxwell::Flow::CFG cfg{env, t->pools.flow_blocks,
                                   env.StartAddress() + (graphics ? static_cast<u32>(sizeof(Shader::ProgramHeader)) : 0u), one_exit};
    t->program = Shader::Maxwell::TranslateProgram(t->pools.insts, t->pools.blocks, env, cfg, host_info());
    return t;
}

/// The vertex stage's generic outputs the fragment stage does not read, left out of both: D3D12 links the stages' signatures by
/// their registers, and spirv_to_dxil packs each stage's own varyings, so the two have to declare the same ones
void trim_outputs(Shader::IR::Program& vs, const Shader::IR::Program* fs) {
    // (read or written by an index: any of them; spirv_emit_context.cpp DefineOutputs declares an output per stored generic)
    if (vs.info.stores_indexed_attributes || (fs && fs->info.loads_indexed_attributes)) return;
    std::bitset<32> drop;
    for (size_t i = 0; i < 32; i++)
        if (vs.info.stores.Generic(i) && !(fs && fs->info.loads.Generic(i))) drop.set(i);
    if (drop.none()) return;
    for (Shader::IR::Block* block : vs.blocks)
        for (Shader::IR::Inst& inst : block->Instructions()) {
            if (inst.GetOpcode() != Shader::IR::Opcode::SetAttribute || !inst.Arg(0).IsImmediate()) continue;
            const Shader::IR::Attribute a = inst.Arg(0).Attribute();
            if (Shader::IR::IsGeneric(a) && drop.test(Shader::IR::GenericAttributeIndex(a))) inst.Invalidate();
        }
    for (size_t i = 0; i < 32; i++)
        if (drop.test(i))
            for (size_t c = 0; c < 4; c++) vs.info.stores.Set((Shader::IR::Attribute)((size_t)Shader::IR::Attribute::Generic0X + i * 4 + c), false);
}

// ---------------------------------------------------------------- registers (SPIR-V's bindings rewritten)

/// What a descriptor's old binding (Eden's) became
struct Rebound {
    std::map<uint32_t, uint16_t> reg;   // old binding -> register (of the class its variables have)
    uint16_t count[kClasses]{};
};

/// Each descriptor variable's Binding rewritten to a register of its class, from 0, an array taking as many as it has elements,
/// and its DescriptorSet to the class's space (kClassSpace); variables of one binding (Eden's typed views of one buffer) keep
/// sharing one. A combined texture's sampler register is its texture register: textures take the first SRV registers, so both
/// count the same
bool rebind(std::vector<uint32_t>& w, Rebound& out, std::string& why) {
    enum : uint32_t {
        OpDecorate = 71, OpVariable = 59, OpTypePointer = 32, OpTypeArray = 28, OpTypeRuntimeArray = 29, OpConstant = 43,
        OpTypeImage = 25, OpTypeSampledImage = 27, OpTypeSampler = 26, DecBinding = 33, DecDescriptorSet = 34,
        ScUniformConstant = 0, ScUniform = 2, ScStorageBuffer = 12,
    };
    if (w.size() < 5 || w[0] != 0x07230203) return why = "not SPIR-V", false;
    struct TypeInfo {
        uint32_t op = 0, a = 0, b = 0, c = 0;   // (pointer: storage class, pointee; array: element, length id; image: sampled)
    };
    std::unordered_map<uint32_t, TypeInfo> types;
    std::unordered_map<uint32_t, uint32_t> constants;
    std::unordered_map<uint32_t, std::pair<uint32_t, uint32_t>> vars;   // id -> pointer type, storage class
    std::vector<std::pair<uint32_t, size_t>> bindings;                  // (id, word index of the Binding literal)
    std::unordered_map<uint32_t, size_t> sets;                          // id -> word index of the DescriptorSet literal
    for (size_t i = 5; i < w.size();) {
        const uint32_t n = w[i] >> 16, op = w[i] & 0xFFFF;
        if (!n || i + n > w.size()) return why = "SPIR-V cut short", false;
        switch (op) {
        case OpDecorate:
            if (n >= 4 && w[i + 2] == DecBinding) bindings.push_back({w[i + 1], i + 3});
            if (n >= 4 && w[i + 2] == DecDescriptorSet) sets[w[i + 1]] = i + 3;
            break;
        case OpVariable:
            if (n >= 4) vars[w[i + 2]] = {w[i + 1], w[i + 3]};
            break;
        case OpTypePointer:
            if (n >= 4) types[w[i + 1]] = {op, w[i + 2], w[i + 3]};
            break;
        case OpTypeArray:
            if (n >= 4) types[w[i + 1]] = {op, w[i + 2], w[i + 3]};
            break;
        case OpTypeRuntimeArray:
            if (n >= 3) types[w[i + 1]] = {op, w[i + 2]};
            break;
        case OpTypeImage:
            if (n >= 9) types[w[i + 1]] = {op, w[i + 3], w[i + 7]};   // (dim, sampled: 1 with a sampler, 2 storage)
            break;
        case OpTypeSampledImage: case OpTypeSampler:
            if (n >= 2) types[w[i + 1]] = {op};
            break;
        case OpConstant:
            if (n >= 4) constants[w[i + 2]] = w[i + 3];
            break;
        default:
            break;
        }
        i += n;
    }
    struct Desc {
        uint32_t old;
        uint8_t cls;      // kCbv, kSrv, kUav, kSampler; textures: kSrv with tex set
        bool tex;
        uint32_t count;
        size_t at;
        size_t set_at;    // (its DescriptorSet literal)
    };
    std::vector<Desc> descs;
    for (const auto& [id, at] : bindings) {
        const auto v = vars.find(id);
        if (v == vars.end()) continue;
        const auto p = types.find(v->second.first);
        if (p == types.end() || p->second.op != OpTypePointer) return why = "a descriptor's type is not a pointer", false;
        uint32_t t = p->second.b, count = 1;
        for (auto it = types.find(t); it != types.end() && (it->second.op == OpTypeArray || it->second.op == OpTypeRuntimeArray);
             it = types.find(t)) {
            if (it->second.op == OpTypeRuntimeArray) return why = "a descriptor array of no size", false;
            const auto len = constants.find(it->second.b);
            if (len == constants.end() || !len->second) return why = "a descriptor array's length is not a constant", false;
            count *= len->second;
            t = it->second.a;
        }
        const auto ti = types.find(t);
        const uint32_t sc = v->second.second;
        const auto set = sets.find(id);
        if (set == sets.end()) return why = "a descriptor has no DescriptorSet", false;
        Desc d{w[at], kCbv, false, count, at, set->second};
        if (sc == ScUniform) d.cls = kCbv;
        else if (sc == ScStorageBuffer) d.cls = kUav;
        else if (sc == ScUniformConstant && ti != types.end() && ti->second.op == OpTypeSampledImage) d.cls = kSrv, d.tex = true;
        else if (sc == ScUniformConstant && ti != types.end() && ti->second.op == OpTypeImage) d.cls = ti->second.b == 2 ? kUav : kSrv;
        else if (sc == ScUniformConstant && ti != types.end() && ti->second.op == OpTypeSampler) d.cls = kSampler;
        else return why = "a descriptor of a kind this back end does not bind", false;
        descs.push_back(d);
    }
    // (by old binding: Eden's order; textures first among the SRVs)
    std::stable_sort(descs.begin(), descs.end(), [](const Desc& a, const Desc& b) {
        if (a.tex != b.tex) return a.tex;
        return a.old < b.old;
    });
    std::map<uint32_t, uint32_t> size_of;   // (old binding -> its largest variable)
    for (const Desc& d : descs) size_of[d.old] = std::max(size_of[d.old], d.count);
    for (const Desc& d : descs) {
        auto it = out.reg.find(d.old);
        if (it == out.reg.end()) {
            uint16_t& next = out.count[d.cls];
            it = out.reg.emplace(d.old, next).first;
            next = (uint16_t)(next + size_of[d.old]);
            if (d.tex) out.count[kSampler] = out.count[kSrv];
        }
        w[d.at] = it->second;
        w[d.set_at] = kClassSpace[d.cls];
    }
    return true;
}

/// Each of Eden's descriptors' old binding, as its SPIR-V back end numbers them (spirv_emit_context.cpp: constant buffers,
/// storage buffers, texture buffers, image buffers, textures, images, one counter for all), and its register
void registers_of(const Shader::Info& info, const Rebound& rb, Stage& st) {
    const auto reg = [&](uint32_t old) {
        const auto it = rb.reg.find(old);
        return it == rb.reg.end() ? Stage::kNoReg : it->second;
    };
    // (DefineConstBuffers: a descriptor's binding after the counts before it; DefineConstantBuffers then moves on by the number
    // of descriptors. The same while every count is 1, as Eden's info collection makes them)
    uint32_t b = 0;
    for (const auto& d : info.constant_buffer_descriptors) st.cbuf_reg.push_back(reg(b)), b += d.count;
    b = (uint32_t)info.constant_buffer_descriptors.size();
    // (DefineSsbos: one binding a descriptor, a table's too)
    for (const auto& d : info.storage_buffers_descriptors) st.ssbo_reg.push_back(reg(b)), b += d.count > 1 ? 1 : d.count;
    for (size_t i = 0; i < info.texture_buffer_descriptors.size(); i++) st.texbuf_reg.push_back(reg(b++));
    for (size_t i = 0; i < info.image_buffer_descriptors.size(); i++) st.imgbuf_reg.push_back(reg(b++));
    for (size_t i = 0; i < info.texture_descriptors.size(); i++) st.tex_reg.push_back(reg(b++));
    for (size_t i = 0; i < info.image_descriptors.size(); i++) st.img_reg.push_back(reg(b++));
}

// ---------------------------------------------------------------- Mesa's spirv_to_dxil

typedef bool (*spirv_to_dxil_fn)(const uint32_t*, size_t, struct dxil_spirv_specialization*, unsigned, dxil_spirv_shader_stage,
                                 const char*, enum dxil_validator_version, const struct dxil_spirv_debug_options*,
                                 const struct dxil_spirv_runtime_conf*, const struct dxil_spirv_logger*,
                                 struct dxil_spirv_object*);
typedef void (*spirv_to_dxil_free_fn)(struct dxil_spirv_object*);
typedef uint64_t (*spirv_to_dxil_version_fn)(void);

struct Mesa {
    spirv_to_dxil_fn convert = nullptr;
    spirv_to_dxil_free_fn release = nullptr;
    std::string where;
};

std::wstring own_folder() {
    HMODULE self = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&own_folder), &self);
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(self, path, MAX_PATH);
    std::wstring p(path, n);
    const size_t slash = p.find_last_of(L"\\/");
    return slash == std::wstring::npos ? L"." : p.substr(0, slash);
}

/// spirv_to_dxil.dll: RX_D3D12_MESA (a folder or the DLL), else beside this DLL, else the game's folder
const Mesa& mesa() {
    static const Mesa m = [] {
        Mesa r;
        std::vector<std::wstring> tries;
        if (const char* e = getenv("RX_D3D12_MESA"); e && *e) {
            std::wstring w = widen(e);
            if (w.size() < 4 || _wcsicmp(w.c_str() + w.size() - 4, L".dll")) w += L"\\spirv_to_dxil.dll";
            tries.push_back(w);
        }
        tries.push_back(own_folder() + L"\\spirv_to_dxil.dll");
        tries.push_back(L"spirv_to_dxil.dll");
        for (const std::wstring& t : tries) {
            HMODULE h = LoadLibraryExW(t.c_str(), nullptr, t.find(L'\\') != std::wstring::npos ? LOAD_WITH_ALTERED_SEARCH_PATH : 0);
            if (!h) continue;
            r.convert = (spirv_to_dxil_fn)(void*)GetProcAddress(h, "spirv_to_dxil");
            r.release = (spirv_to_dxil_free_fn)(void*)GetProcAddress(h, "spirv_to_dxil_free");
            const auto version = (spirv_to_dxil_version_fn)(void*)GetProcAddress(h, "spirv_to_dxil_get_version");
            if (!r.convert || !r.release) {
                FreeLibrary(h);
                r = Mesa{};
                continue;
            }
            r.where = narrow(t.c_str());
            logf("d3d12: shaders: Mesa's spirv_to_dxil from %s%s", r.where.c_str(),
                 version ? (" (version " + std::to_string(version()) + ")").c_str() : "");
            break;
        }
        if (!r.convert) logf("d3d12: shaders: no spirv_to_dxil.dll (beside longshot_d3d12.dll, or RX_D3D12_MESA): nothing is drawn");
        return r;
    }();
    return m;
}

/// A DXIL container's part (fourcc), or null
const uint8_t* dxil_part(const std::vector<uint8_t>& c, const char fourcc[4], uint32_t* size) {
    if (c.size() < 32 || memcmp(c.data(), "DXBC", 4)) return nullptr;
    uint32_t parts;
    std::memcpy(&parts, c.data() + 28, 4);
    for (uint32_t i = 0; i < parts && 32 + 4 * (i + 1) <= c.size(); i++) {
        uint32_t at;
        std::memcpy(&at, c.data() + 32 + 4 * i, 4);
        if ((uint64_t)at + 8 > c.size()) continue;
        uint32_t n;
        std::memcpy(&n, c.data() + at + 4, 4);
        if ((uint64_t)at + 8 + n > c.size()) continue;
        if (!memcmp(c.data() + at, fourcc, 4)) return *size = n, c.data() + at + 8;
    }
    return nullptr;
}

/// The resources a DXIL container binds (its PSV0 part): {class, space, lower, upper}; false if it has no such part
struct BoundResource {
    uint8_t cls;
    uint32_t space, lower, upper;
};
bool dxil_resources(const std::vector<uint8_t>& c, std::vector<BoundResource>& out) {
    uint32_t n = 0;
    const uint8_t* p = dxil_part(c, "PSV0", &n);
    if (!p || n < 4) return false;
    uint32_t info_size, at = 0;
    std::memcpy(&info_size, p, 4);
    at = 4 + info_size;
    if (at + 4 > n) return false;
    uint32_t count;
    std::memcpy(&count, p + at, 4);
    at += 4;
    if (!count) return true;
    uint32_t stride;
    if (at + 4 > n) return false;
    std::memcpy(&stride, p + at, 4);
    at += 4;
    if (stride < 16) return false;
    for (uint32_t i = 0; i < count && at + stride <= n; i++, at += stride) {
        uint32_t f[4];
        std::memcpy(f, p + at, 16);
        // (PSVResourceType: 1 sampler, 2 CBV, 3-5 SRV, 6-9 UAV)
        const uint8_t cls = f[0] == 1 ? kSampler : f[0] == 2 ? kCbv : f[0] >= 3 && f[0] <= 5 ? kSrv : kUav;
        out.push_back({cls, f[1], f[2], f[3]});
    }
    return true;
}

/// The vertex stage's input locations (its ISG1 part: TEXCOORD<location>), a bit each
uint32_t dxil_vertex_inputs(const std::vector<uint8_t>& c) {
    uint32_t n = 0;
    const uint8_t* p = dxil_part(c, "ISG1", &n);
    if (!p || n < 8) return 0;
    uint32_t count, first;
    std::memcpy(&count, p, 4);
    std::memcpy(&first, p + 4, 4);
    uint32_t mask = 0;
    for (uint32_t i = 0; i < count && first + 32 * (i + 1) <= n; i++) {
        uint32_t e[8];
        std::memcpy(e, p + first + 32 * i, 32);   // (stream, name offset, index, system value, component type, register, masks)
        if (e[1] < n && !strncmp((const char*)p + e[1], "TEXCOORD", n - e[1]) && e[3] == 0 && e[2] < 32) mask |= 1u << e[2];
    }
    return mask;
}

/// A signature (ISG1 / OSG1), for the log: "name index reg mask"
std::string dxil_signature(const std::vector<uint8_t>& c, const char fourcc[4]) {
    uint32_t n = 0;
    const uint8_t* p = dxil_part(c, fourcc, &n);
    if (!p || n < 8) return "-";
    uint32_t count, first;
    std::memcpy(&count, p, 4);
    std::memcpy(&first, p + 4, 4);
    std::string s;
    for (uint32_t i = 0; i < count && first + 32 * (i + 1) <= n; i++) {
        uint32_t e[8];
        std::memcpy(e, p + first + 32 * i, 32);
        char b[96];
        snprintf(b, sizeof b, "%s%.24s%u@r%u/%x", s.empty() ? "" : " ", e[1] < n ? (const char*)p + e[1] : "?", e[2], e[5],
                 e[6] & 0xFF);
        s += b;
    }
    return s.empty() ? "(none)" : s;
}

void mesa_log(void* priv, const char* msg) {
    std::string& s = *static_cast<std::string*>(priv);
    if (s.size() < 2000) s += msg;
}

/// SPIR-V to DXIL, the hash set to the BYPASS value; the stage's register facts from the DXIL's own description
bool to_dxil(const std::vector<uint32_t>& spirv, dxil_spirv_shader_stage stage, Stage& st, std::string& why) {
    const Mesa& m = mesa();
    if (!m.convert) return why = "no spirv_to_dxil.dll", false;
    dxil_spirv_runtime_conf conf{};
    conf.runtime_data_cbv = {kRuntimeSpace, 0};
    conf.push_constant_cbv = {kPushSpace, 0};
    conf.first_vertex_and_base_instance_mode = DXIL_SPIRV_SYSVAL_TYPE_RUNTIME_DATA;
    conf.workgroup_id_mode = DXIL_SPIRV_SYSVAL_TYPE_NATIVE;
    conf.yz_flip.mode = DXIL_SPIRV_YZ_FLIP_NONE;
    conf.declared_read_only_images_as_srvs = false;   // (every storage image a UAV: the registers are given before Mesa runs)
    conf.inferred_read_only_images_as_srvs = false;
    conf.shader_model_max = (dxil_shader_model)std::min<uint32_t>(SHADER_MODEL_6_8, (uint32_t)SHADER_MODEL_6_0 + dev.caps.shader_model_minor);
    std::string log;
    dxil_spirv_logger logger{&log, mesa_log};
    dxil_spirv_debug_options dbg{};
    dxil_spirv_object obj{};
    if (!m.convert(spirv.data(), spirv.size(), nullptr, 0, stage, "main", NO_DXIL_VALIDATION, &dbg, &conf, &logger, &obj)) {
        why = "spirv_to_dxil: " + (log.empty() ? std::string("failed") : log.substr(0, 400));
        return false;
    }
    st.dxil.assign((const uint8_t*)obj.binary.buffer, (const uint8_t*)obj.binary.buffer + obj.binary.size);
    st.runtime_data = obj.metadata.requires_runtime_data;
    m.release(&obj);
    if (st.dxil.size() < 32 || memcmp(st.dxil.data(), "DXBC", 4)) return why = "spirv_to_dxil made no DXIL container", false;
    std::memset(st.dxil.data() + 4, 1, 16);   // (the BYPASS hash: docs/d3d12.md section 3.5)
    std::vector<BoundResource> res;
    if (!dxil_resources(st.dxil, res)) return why = "the DXIL has no resource description (PSV0)", false;
    for (const BoundResource& r : res) {
        if (r.space == kPushSpace && r.cls == kCbv) {
            st.push = true;
            continue;
        }
        if (r.space == kRuntimeSpace && r.cls == kCbv) {
            st.runtime_data = true;
            continue;
        }
        if (r.space != kClassSpace[r.cls] || r.upper >= st.count[r.cls]) {
            char b[160];
            snprintf(b, sizeof b, "the DXIL binds class %u space %u registers %u..%u, past the %u given", r.cls, r.space, r.lower,
                     r.upper, st.count[r.cls]);
            return why = b, false;
        }
    }
    return true;
}

// ---------------------------------------------------------------- programs

std::mutex shader_mu;
std::unordered_map<uint64_t, std::vector<Code>> codes;                          // by program serial
std::unordered_map<uint64_t, std::vector<std::unique_ptr<Program>>> programs;   // by key
std::atomic<int64_t> st_translated{0}, st_failed{0}, st_translate_ns{0};

const std::vector<Code>& codes_of(const State& s) {
    auto& v = codes[s.prog.serial];
    if (v.empty())
        for (uint32_t i = 0; i < s.prog.nstage && i < 6; i++) {
            Code c = read_code(s.prog.sd[i]);
            if (!c.ok && !c.why.empty()) {
                static std::atomic<int> told{0};
                if (told++ < 40) logf("d3d12: shaders: a stage (NVN stage %d) of program %llx: %s", c.stage,
                                      (unsigned long long)s.prog.serial, c.why.c_str());
            }
            if (c.ok) v.push_back(std::move(c));
        }
    return v;
}

uint64_t graphics_key(const Code& vs, const Code* fs, const uint32_t vattr[16], const uint8_t color_types[8]) {
    uint64_t key = vs.key ^ (fs ? fs->key * 31 : 0);
    for (int i = 0; i < 16; i++) {
        const auto used = header_of(vs).vtg.InputGeneric((size_t)i);
        const bool read = used[0] || used[1] || used[2] || used[3];
        key = key * 1099511628211ull ^ (uint64_t)(read ? attribute_type_of(vattr[i]) : Shader::AttributeType::Float) << i;
    }
    uint8_t written[8];
    for (int i = 0; i < 8; i++) written[i] = fs && header_of(*fs).ps.HasOutputComponents(i) ? color_types[i] : 0;
    return hash_bytes(written, 8, key);
}

uint32_t descriptor_handle(const State& s, const Stage& st, const Shader::TextureDescriptor& d) {
    if (d.handle_program != ~0U) return stage_handle(s, st, d.handle_program, 0);
    if (d.handle_is_pointer_word) return 0;   // (a pointer, never a handle: no texture)
    uint32_t h = stage_cbuf_word(s, st, d.cbuf_index, d.cbuf_offset);
    if (d.has_secondary)
        h = h << d.shift_left | stage_cbuf_word(s, st, d.secondary_cbuf_index, d.secondary_cbuf_offset) << d.secondary_shift_left;
    return h;
}
uint32_t descriptor_handle(const State& s, const Stage& st, const Shader::ImageDescriptor& d) {
    if (d.handle_program != ~0U) return stage_handle(s, st, d.handle_program, 0);
    return stage_cbuf_word(s, st, d.cbuf_index, d.cbuf_offset);
}
uint8_t answer_of(uint32_t handle, bool image) {
    return image ? (uint8_t)(handle ? texture_answer(handle) & 0x80 : 0xFF) : texture_answer(handle);
}
/// Every stage of a program, a mesh program's compute stages after its graphics ones (how the texture answers number them)
size_t stage_total(const Program& p) { return p.stages.size() + p.mesh_cs.size(); }
const Stage& stage_at(const Program& p, size_t k) { return k < p.stages.size() ? p.stages[k] : p.mesh_cs[k - p.stages.size()]; }

/// (gpu/vk/vk_shader.cpp canonical_answer: only what changes the translation)
uint8_t canonical_answer(const Program& p, const Program::Answer& a, uint8_t type) {
    const auto& info = stage_at(p, a.stage).info;
    if (a.image) {
        const auto& d = info.image_descriptors[a.desc];
        if (d.is_integer)
            switch (d.format) {
            case Shader::ImageFormat::R8_UINT: case Shader::ImageFormat::R16_UINT: case Shader::ImageFormat::R32_UINT:
            case Shader::ImageFormat::R32G32_UINT: case Shader::ImageFormat::R32G32B32A32_UINT:
                return 0x80;
            default:
                break;
            }
    } else {
        const auto& d = info.texture_descriptors[a.desc];
        const uint8_t dim = type & 0x7f;
        if (d.type_fixed && dim != (uint8_t)Shader::TextureType::Color2DRect && dim != (uint8_t)Shader::TextureType::Buffer)
            type = (uint8_t)((type & 0x80) | (uint8_t)d.type);
        if (d.is_depth && !d.is_integer) return type & 0x7f;
    }
    return type;
}
void record_answers(Program& p, const State& s) {
    p.answers.clear();
    for (size_t k = 0; k < stage_total(p); k++) {
        const Stage& st = stage_at(p, k);
        const auto& info = st.info;
        for (size_t i = 0; i < info.texture_descriptors.size(); i++)
            if (info.texture_descriptors[i].count == 1) {
                const uint32_t h = descriptor_handle(s, st, info.texture_descriptors[i]);
                const uint8_t declared = (uint8_t)((uint8_t)info.texture_descriptors[i].type | (info.texture_descriptors[i].is_integer ? 0x80 : 0));
                p.answers.push_back({(uint16_t)k, (uint16_t)i, h ? texture_answer(h) : declared, false});
            }
        for (size_t i = 0; i < info.image_descriptors.size(); i++)
            if (info.image_descriptors[i].count == 1) {
                const uint32_t h = descriptor_handle(s, st, info.image_descriptors[i]);
                p.answers.push_back({(uint16_t)k, (uint16_t)i, h ? answer_of(h, true) : (uint8_t)(info.image_descriptors[i].is_integer ? 0x80 : 0), true});
            }
    }
    for (Program::Answer& a : p.answers) a.type = canonical_answer(p, a, a.type);
}
bool still_valid(const State& s, const Program& p) {
    for (const Program::Answer& a : p.answers) {
        const Stage& st = stage_at(p, a.stage);
        const uint32_t h = a.image ? descriptor_handle(s, st, st.info.image_descriptors[a.desc])
                                   : descriptor_handle(s, st, st.info.texture_descriptors[a.desc]);
        if (h && canonical_answer(p, a, answer_of(h, a.image)) != canonical_answer(p, a, a.type)) return false;
    }
    return true;
}

/// One stage's SPIR-V to a Stage: registers, DXIL
bool finish_stage(std::vector<uint32_t> spirv, dxil_spirv_shader_stage stage, const Shader::Info& info, Stage& st, std::string& why) {
    Rebound rb;
    if (!rebind(spirv, rb, why)) return false;
    std::memcpy(st.count, rb.count, sizeof st.count);
    registers_of(info, rb, st);
    if (const char* dir = getenv("RX_D3D12_DUMP_SPV")) {   // (RX_D3D12_DUMP_SPV=<folder>: each stage's SPIR-V, registers given)
        char path[600];
        snprintf(path, sizeof path, "%s/%016llx_%d.spv", dir, (unsigned long long)hash_bytes(spirv.data(), spirv.size() * 4),
                 (int)stage);
        if (FILE* f = fopen(path, "wb")) fwrite(spirv.data(), 4, spirv.size(), f), fclose(f);
    }
    return to_dxil(spirv, stage, st, why);
}

void translate_into(Program& p, const State& s, const Code* vsc, const Code* fsc, const Code* csc, const uint8_t color_types[8]) {
    const auto t0 = std::chrono::steady_clock::now();
    translator_init();
    std::string why;
    try {
        int questions = 0;
        if (csc) {
            Env env{s, *csc, Shader::Stage::Compute};
            uint32_t count = 0, end = 0;
            const uint32_t base = compute_ssbo_table(s, &count, &end);
            Shader::Optimization::g_nvn2_compute_ssbo_base = count ? base : 0;
            Shader::Optimization::g_nvn2_compute_ssbo_count = count ? count : 16;
            Shader::Optimization::g_nvn2_compute_layout_end = count ? end : 0;
            struct Reset {
                ~Reset() {
                    Shader::Optimization::g_nvn2_compute_ssbo_base = 0, Shader::Optimization::g_nvn2_compute_ssbo_count = 16;
                    Shader::Optimization::g_nvn2_compute_layout_end = 0;
                }
            } reset;
            auto t = translate(env, false);
            questions += env.questions;
            if (t->program.info.uses_cooperative_matrix) throw std::runtime_error("a network on cooperative matrices (left out)");
            dump_ir(p.key, "compute", t->program);
            Shader::Backend::Bindings bindings{};
            Shader::RuntimeInfo rt{};
            const std::vector<uint32_t> spirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), rt, t->program, bindings);
            Stage st;
            st.nvn_stage = 5;
            st.info = t->program.info;
            st.c1 = csc->c1;
            if (!finish_stage(spirv, DXIL_SPIRV_SHADER_COMPUTE, st.info, st, why)) throw std::runtime_error(why);
            p.workgroup[0] = t->program.workgroup_size[0];
            p.workgroup[1] = t->program.workgroup_size[1];
            p.workgroup[2] = t->program.workgroup_size[2];
            p.stages.push_back(std::move(st));
        } else {
            Env vs_env{s, *vsc, Shader::Stage::VertexB};
            auto vs = translate(vs_env, true);
            questions += vs_env.questions;
            std::unique_ptr<Translation> fs;
            if (fsc) {
                Env fs_env{s, *fsc, Shader::Stage::Fragment};
                fs = translate(fs_env, true);
                questions += fs_env.questions;
            }
            trim_outputs(vs->program, fs ? &fs->program : nullptr);
            dump_ir(p.key, "vertex", vs->program);
            if (fs) dump_ir(p.key, "fragment", fs->program);
            Shader::RuntimeInfo vrt{};
            Shader::RuntimeInfo frt{};
            if (!vs->program.info.stores[Shader::IR::Attribute::PointSize]) vrt.fixed_state_point_size = 1.0f;
            for (int i = 0; i < 16; i++) vrt.generic_input_types[i] = attribute_type_of(s.vattr[i]);
            vrt.previous_stage_stores.mask.set();
            vrt.convert_depth_mode = host->depth_minus_w() != 0;
            if (fs && !fs->program.info.loads_indexed_attributes) {   // (gpu/vk/vk_shader.cpp: noperspective varyings scaled by w)
                for (size_t i = 0; i < fs->program.info.interpolation.size(); ++i)
                    if (fs->program.info.interpolation[i] == Shader::Interpolation::NoPerspective) vrt.noperspective_outputs.set(i);
                frt.scaled_noperspective_inputs = vrt.noperspective_outputs.any();
            }
            Shader::Backend::Bindings vb{};
            const std::vector<uint32_t> vspirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), vrt, vs->program, vb);
            Stage v;
            v.nvn_stage = 0;
            v.info = vs->program.info;
            v.c1 = vsc->c1;
            if (!finish_stage(vspirv, DXIL_SPIRV_SHADER_VERTEX, v.info, v, why)) throw std::runtime_error("vertex: " + why);
            p.vertex_inputs = dxil_vertex_inputs(v.dxil);
            p.stages.push_back(std::move(v));
            if (fs) {
                frt.previous_stage_stores = vs->program.info.stores;
                for (int i = 0; i < 8; i++) frt.color_output_types[i] = static_cast<Shader::AttributeType>(color_types[i]);
                if (Shader::Backend::SPIRV::frag_nan_guard) {
                    uint32_t float_targets = 0;
                    for (int i = 0; i < 8; i++)
                        if (frt.color_output_types[i] == Shader::AttributeType::Float) float_targets |= 1u << i;
                    Shader::Optimization::GuardFragmentOutputs(fs->program, float_targets);
                }
                Shader::Backend::Bindings fb{};
                const std::vector<uint32_t> fspirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), frt, fs->program, fb);
                Stage f;
                f.nvn_stage = 1;
                f.info = fs->program.info;
                f.c1 = fsc->c1;
                if (!finish_stage(fspirv, DXIL_SPIRV_SHADER_FRAGMENT, f.info, f, why)) throw std::runtime_error("fragment: " + why);
                if (env_on("RX_D3D12_LOG_SIGS")) {
                    static std::atomic<int> told{0};
                    if (told++ < 200)
                        logf("d3d12: program %016llx: vertex out [%s], fragment in [%s]", (unsigned long long)p.key,
                             dxil_signature(p.stages[0].dxil, "OSG1").c_str(), dxil_signature(f.dxil, "ISG1").c_str());
                }
                p.stages.push_back(std::move(f));
            }
        }
        if (questions) record_answers(p, s);
        st_translated++;
    } catch (const std::exception& e) {
        p.failed = true;
        static std::atomic<int> told{0};
        if (told++ < 60) logf("d3d12: program %016llx not translated: %s", (unsigned long long)p.key, e.what());
        st_failed++;
    }
    const int64_t ns = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - t0).count();
    st_translate_ns += ns;
    work_add(kWorkTranslate, ns);
    if (ns >= 250'000'000) {
        static std::atomic<int> told{0};
        if (told++ < 30)
            logf("d3d12: program %016llx (%s) took %.0f ms to translate", (unsigned long long)p.key, csc ? "compute" : "graphics",
                 (double)ns / 1e6);
    }
}

// ---------------------------------------------------------------- mesh programs (Eden's compute fallback)

/// (gpu/vk/vk_shader.cpp mesh_registers_of) What SET_MESH_SHADER_A / B and SET_MESH_INIT_SHADER hold for a task and mesh pair,
/// from their control sections: the topology in GL's numbers (their 3 triangles, 1 points), the larger of the two counts for
/// both (the pair is not always vertices then primitives: the Vulkan back end's comment says which draws that cost), the
/// threads, and the payload's lines
std::array<u32, 3> mesh_registers_of(const Code* task, const Code& mesh) {
    const uint32_t topology = mesh.topology == 3 ? 4 : mesh.topology == 1 ? 0 : mesh.topology;
    const uint32_t lines = task ? (task->payload_bytes + 127) / 128 : 0;
    const uint32_t most = std::max(mesh.max_vertices, mesh.max_primitives);
    return {(topology & 0xF) | (std::min(most, 0x100u) << 4) | (std::min(most, 0x100u) << 13),
            std::min(mesh.mesh_threads, 0x3Fu) << 20,
            (task ? std::min(task->mesh_threads, 0x3Fu) : 0) | (std::min(lines, 0x1FFu) << 12) | (std::min(lines, 0x1FFu) << 22)};
}

uint64_t mesh_key(const Code* task, const Code& mesh, const Code* fs, const Code* prim, const uint8_t color_types[8]) {
    uint64_t key = hash_bytes("mesh", 4, mesh.key);
    if (task) key = key * 1099511628211ull ^ task->key;
    if (fs) key = key * 1099511628211ull ^ fs->key;
    if (prim) key = hash_bytes(prim->sph, sizeof prim->sph, key);
    uint8_t written[8];
    for (int i = 0; i < 8; i++) written[i] = fs && header_of(*fs).ps.HasOutputComponents(i) ? color_types[i] : 0;
    return hash_bytes(written, 8, key);
}

/// How the records lie, for the mesh stage that writes them and the vertex stage that reads them (MeshFallbackLayout): line after
/// line, the Vulkan back end's default
constexpr u32 kMeshLayout = static_cast<u32>(Shader::Backend::SPIRV::MeshFallbackLayout::Soa);

/// A mesh program's stages, as gpu/vk/vk_shader.cpp translate_mesh_into makes the fallback's: the task stage (if any) and the mesh
/// stage as compute shaders that write their outputs as records, a primitive corner each; a vertex stage made to read them back,
/// one a vertex; and the fragment stage. The made vertex stage writes only the generics the fragment stage reads, as trim_outputs
/// leaves a vertex stage's (D3D12 links the two by their registers)
void translate_mesh_into(Program& p, const State& s, const Code* task, const Code& mesh, const Code* prim, const Code* fsc,
                         const uint8_t color_types[8]) {
    const auto t0 = std::chrono::steady_clock::now();
    translator_init();
    using Shader::Backend::SPIRV::MESH_FALLBACK_CAPACITY;
    std::string why;
    try {
        int questions = 0;
        const std::array<u32, 3> regs = mesh_registers_of(task, mesh);
        std::unique_ptr<Translation> task_t;
        if (task) {
            Env env{s, *task, Shader::Stage::Task};
            env.set_mesh(regs, nullptr);
            task_t = translate(env, true, true);
            questions += env.questions;
            dump_ir(p.key, "task", task_t->program);
            Shader::RuntimeInfo rt{};
            rt.previous_stage_stores.mask.set();
            rt.mesh_fallback = true;
            rt.mesh_fallback_capacity = MESH_FALLBACK_CAPACITY;
            Shader::Backend::Bindings b{};
            const std::vector<uint32_t> spirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), rt, task_t->program, b);
            Stage st;
            st.nvn_stage = 6;
            st.info = task_t->program.info;
            st.c1 = task->c1;
            if (!finish_stage(spirv, DXIL_SPIRV_SHADER_COMPUTE, st.info, st, why)) throw std::runtime_error("task: " + why);
            p.mesh_cs.push_back(std::move(st));
        }
        Env menv{s, mesh, Shader::Stage::Mesh};
        menv.set_mesh(regs, prim ? prim->sph : nullptr);
        auto mesh_t = translate(menv, true, true);
        questions += menv.questions;
        dump_ir(p.key, "mesh", mesh_t->program);
        Shader::RuntimeInfo mrt{};
        if (task_t) mrt.previous_stage_stores = task_t->program.info.stores;
        else mrt.previous_stage_stores.mask.set();
        mrt.convert_depth_mode = host->depth_minus_w() != 0;
        mrt.mesh_fallback = true;
        mrt.mesh_fallback_capacity = MESH_FALLBACK_CAPACITY;
        mrt.mesh_fallback_task = task_t != nullptr;
        mrt.mesh_fallback_task_threads = task_t ? task_t->program.workgroup_size[0] : 0;
        mrt.mesh_fallback_layout = kMeshLayout;
        {
            Shader::Backend::Bindings b{};
            const std::vector<uint32_t> spirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), mrt, mesh_t->program, b);
            Stage st;
            st.nvn_stage = 7;
            st.info = mesh_t->program.info;
            st.c1 = mesh.c1;
            if (!finish_stage(spirv, DXIL_SPIRV_SHADER_COMPUTE, st.info, st, why)) throw std::runtime_error("mesh: " + why);
            p.mesh_cs.push_back(std::move(st));
        }
        const Shader::MeshInfo mi = mesh_t->program.mesh;
        const Shader::VaryingState mesh_stores = mesh_t->program.info.stores;
        std::unique_ptr<Translation> fs;
        if (fsc) {
            Env fenv{s, *fsc, Shader::Stage::Fragment};
            fs = translate(fenv, true);
            questions += fenv.questions;
            dump_ir(p.key, "fragment", fs->program);
        }
        // (the made vertex stage's outputs: the mesh program's stores, of its generics those the fragment stage reads)
        Shader::VaryingState stores = mesh_stores;
        if (!fs || !fs->program.info.loads_indexed_attributes)
            for (size_t i = 0; i < 32; i++)
                if (stores.Generic(i) && !(fs && fs->program.info.loads.Generic(i)))
                    for (size_t c = 0; c < 4; c++)
                        stores.Set((Shader::IR::Attribute)((size_t)Shader::IR::Attribute::Generic0X + i * 4 + c), false);
        {
            Shader::RuntimeInfo vrt{};
            vrt.mesh_fallback = true;
            vrt.mesh_fallback_vertex = true;
            vrt.mesh_fallback_capacity = MESH_FALLBACK_CAPACITY;
            vrt.mesh_fallback_layout = kMeshLayout;
            vrt.convert_depth_mode = host->depth_minus_w() != 0;
            for (const u32 line : mi.primitive_lines) {
                const auto a = static_cast<Shader::IR::Attribute>(line);
                if (Shader::IR::IsGeneric(a)) vrt.per_primitive_generics.set(Shader::IR::GenericAttributeIndex(a));
            }
            // (it has no descriptors: the records are its inputs. The mesh program as it is, its info only those outputs, its stage
            // a vertex stage's; the mesh stage's SPIR-V is made already)
            Shader::IR::Program& mp = mesh_t->program;
            mp.info = Shader::Info{};
            mp.info.stores = stores;
            mp.stage = Shader::Stage::VertexB;
            Shader::Backend::Bindings b{};
            const std::vector<uint32_t> spirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), vrt, mp, b);
            Stage v;
            v.nvn_stage = 0;
            v.info = mp.info;
            if (!finish_stage(spirv, DXIL_SPIRV_SHADER_VERTEX, v.info, v, why)) throw std::runtime_error("made vertex: " + why);
            p.stages.push_back(std::move(v));
        }
        if (fs) {
            Shader::RuntimeInfo frt{};
            frt.previous_stage_stores = stores;
            for (const u32 line : mi.primitive_lines) {   // (per primitive: Flat, the same at each corner, as the vertex stage writes them)
                const auto a = static_cast<Shader::IR::Attribute>(line);
                if (Shader::IR::IsGeneric(a))
                    fs->program.info.interpolation[Shader::IR::GenericAttributeIndex(a)] = Shader::Interpolation::Flat;
            }
            // (points: a generic the fragment program reads and the mesh program never writes is the point sprite's coordinate)
            if (mi.topology == 0)
                for (size_t i = 0; i < Shader::IR::NUM_GENERICS; i++)
                    if (fs->program.info.loads.Generic(i) && !mesh_stores.Generic(i)) frt.point_coord_generics.set(i);
            for (int i = 0; i < 8; i++) frt.color_output_types[i] = static_cast<Shader::AttributeType>(color_types[i]);
            if (Shader::Backend::SPIRV::frag_nan_guard) {
                uint32_t float_targets = 0;
                for (int i = 0; i < 8; i++)
                    if (frt.color_output_types[i] == Shader::AttributeType::Float) float_targets |= 1u << i;
                Shader::Optimization::GuardFragmentOutputs(fs->program, float_targets);
            }
            Shader::Backend::Bindings b{};
            const std::vector<uint32_t> spirv = Shader::Backend::SPIRV::EmitSPIRV(profile(), frt, fs->program, b);
            Stage f;
            f.nvn_stage = 1;
            f.info = fs->program.info;
            f.c1 = fsc->c1;
            if (!finish_stage(spirv, DXIL_SPIRV_SHADER_FRAGMENT, f.info, f, why)) throw std::runtime_error("fragment: " + why);
            if (env_on("RX_D3D12_LOG_SIGS")) {
                static std::atomic<int> told{0};
                if (told++ < 200)
                    logf("d3d12: mesh program %016llx: vertex out [%s], fragment in [%s]", (unsigned long long)p.key,
                         dxil_signature(p.stages[0].dxil, "OSG1").c_str(), dxil_signature(f.dxil, "ISG1").c_str());
            }
            p.stages.push_back(std::move(f));
        }
        p.mesh = true;
        p.mesh_task = task_t != nullptr;
        p.mesh_task_threads = task_t ? std::max(1u, task_t->program.workgroup_size[0]) : 1;
        p.mesh_payload_words = mi.payload_words;
        p.mesh_prim = (int)mi.topology;
        p.workgroup[0] = mesh_t->program.workgroup_size[0];
        if (questions) record_answers(p, s);
        st_translated++;
        static std::atomic<int> told{0};
        if (told++ < 40)
            logf("d3d12: mesh program %016llx: %s, %u threads, %u vertices and %u primitives at most (%s), %zu vertex and %zu "
                 "primitive lines, a payload of %u words",
                 (unsigned long long)p.key, task_t ? "task and mesh" : "mesh alone", p.workgroup[0], mi.max_vertices,
                 mi.max_primitives, mi.topology == 0 ? "points" : mi.topology == 1 ? "lines" : "triangles", mi.vertex_lines.size(),
                 mi.primitive_lines.size(), mi.payload_words);
    } catch (const std::exception& e) {
        p.failed = true;
        static std::atomic<int> told{0};
        if (told++ < 60) logf("d3d12: mesh program %016llx not translated: %s", (unsigned long long)p.key, e.what());
        st_failed++;
    }
    const int64_t ns = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - t0).count();
    st_translate_ns += ns;
    work_add(kWorkTranslate, ns);
    if (ns >= 250'000'000) {
        static std::atomic<int> told{0};
        if (told++ < 30) logf("d3d12: mesh program %016llx took %.0f ms to translate", (unsigned long long)p.key, (double)ns / 1e6);
    }
}

}  // namespace

Shader::TextureType texture_type_of(int target) {
    switch (target) {
    case NVN_TEXTURE_TARGET_1D: return Shader::TextureType::Color1D;
    case NVN_TEXTURE_TARGET_3D: return Shader::TextureType::Color3D;
    case NVN_TEXTURE_TARGET_1D_ARRAY: return Shader::TextureType::ColorArray1D;
    case NVN_TEXTURE_TARGET_2D_ARRAY: case NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY: return Shader::TextureType::ColorArray2D;
    case NVN_TEXTURE_TARGET_RECTANGLE: return Shader::TextureType::Color2DRect;
    case NVN_TEXTURE_TARGET_CUBEMAP: return Shader::TextureType::ColorCube;
    case NVN_TEXTURE_TARGET_CUBEMAP_ARRAY: return Shader::TextureType::ColorArrayCube;
    case NVN_TEXTURE_TARGET_BUFFER: return Shader::TextureType::Buffer;
    default: return Shader::TextureType::Color2D;
    }
}

Shader::AttributeType attribute_type_of(uint32_t vattr) {
    // (NVN vertex formats: the integer ones read as integers, everything else as float: gpu/vk/vk_shader.cpp)
    nvn_va_st a;
    std::memcpy(&a, &vattr, sizeof a);
    switch (a.fmt) {
    case NVN_FORMAT_R8UI: case NVN_FORMAT_RG8UI: case NVN_FORMAT_RGB8UI: case NVN_FORMAT_RGBA8UI:
    case NVN_FORMAT_R16UI: case NVN_FORMAT_RG16UI: case NVN_FORMAT_RGB16UI: case NVN_FORMAT_RGBA16UI:
    case NVN_FORMAT_R32UI: case NVN_FORMAT_RG32UI: case NVN_FORMAT_RGB32UI: case NVN_FORMAT_RGBA32UI:
    case NVN_FORMAT_RGB10A2UI:
        return Shader::AttributeType::UnsignedInt;
    case NVN_FORMAT_R8I: case NVN_FORMAT_RG8I: case NVN_FORMAT_RGB8I: case NVN_FORMAT_RGBA8I: case NVN_FORMAT_R16I:
    case NVN_FORMAT_RG16I: case NVN_FORMAT_RGB16I: case NVN_FORMAT_RGBA16I: case NVN_FORMAT_R32I: case NVN_FORMAT_RG32I:
    case NVN_FORMAT_RGB32I: case NVN_FORMAT_RGBA32I: case NVN_FORMAT_RGB10A2I:
        return Shader::AttributeType::SignedInt;
    case NVN_FORMAT_RGB10A2_UI2F: return Shader::AttributeType::UnsignedScaled;
    case NVN_FORMAT_RGB10A2_I2F: return Shader::AttributeType::SignedScaled;
    default:
        if (a.fmt >= NVN_FORMAT_R8_UI2F && a.fmt <= NVN_FORMAT_RGBA32_I2F)
            return (a.fmt - NVN_FORMAT_R8_UI2F) & 1 ? Shader::AttributeType::SignedScaled : Shader::AttributeType::UnsignedScaled;
        return Shader::AttributeType::Float;
    }
}

bool builtin_program(const uint32_t* spirv, size_t words, Program& p, std::string& why) {
    std::vector<uint32_t> w(spirv, spirv + words);
    p = Program{};
    p.compute = true;
    p.stages.resize(1);
    Stage& st = p.stages[0];
    st.nvn_stage = 5;
    Rebound rb;
    if (!rebind(w, rb, why)) return false;
    std::memcpy(st.count, rb.count, sizeof st.count);
    return to_dxil(w, DXIL_SPIRV_SHADER_COMPUTE, st, why);
}

uint32_t stage_cbuf_word(const State& s, const Stage& st, uint32_t index, uint32_t offset) {
    if (index == 1) {
        uint32_t v = 0;
        if ((size_t)offset + 4 <= st.c1.size()) std::memcpy(&v, st.c1.data() + offset, 4);
        return v;
    }
    if (index == 0 || index == 2) return driver_bank_word(s, (int)index, st.nvn_stage, offset);
    if (index >= 3 && index < 3 + 16 && st.nvn_stage >= 0 && st.nvn_stage < kNvnStages) {
        const nvn_p_bind_buf& u = s.ubo[st.nvn_stage][index - 3];
        uint32_t v = 0;
        if (u.addr && (!u.size || (uint64_t)offset + 4 <= (uint64_t)u.size)) ub_read(u.addr + offset, &v, 4);
        return v;
    }
    return 0;
}

uint32_t stage_handle(const State& s, const Stage& st, uint32_t program, uint32_t element) {
    if (program >= st.info.handle_programs.size()) return 0;
    const auto storage_base = [&](uint32_t binding) -> uint64_t {
        if (binding >= st.info.storage_buffers_descriptors.size()) return 0;
        const auto& d = st.info.storage_buffers_descriptors[binding];
        return stage_cbuf_word(s, st, d.cbuf_index, d.cbuf_offset) |
               (uint64_t)stage_cbuf_word(s, st, d.cbuf_index, d.cbuf_offset + 4) << 32;
    };
    return Shader::EvaluateHandleProgram(
               st.info.handle_programs[program],
               [&](u32 index, u32 offset) -> u32 { return stage_cbuf_word(s, st, index, offset); },
               [&](u32 binding, u32 offset) -> u32 {
                   uint32_t v = 0;
                   if (const uint64_t base = storage_base(binding)) ub_read(base + offset, &v, 4);
                   return v;
               },
               element)
        .value_or(0U);
}

const Program* program_for(const State& s, bool compute, const uint8_t color_types[8]) {
    if (!s.has_prog) return nullptr;
    std::lock_guard<std::mutex> lk(shader_mu);
    const std::vector<Code>& cs = codes_of(s);
    const Code* stage_code[8]{};
    const Code* prim = nullptr;   // (a mesh program's per-primitive output map)
    for (const Code& c : cs) {
        if (c.header_only) prim = &c;
        else if (c.stage >= 0 && c.stage < 8) stage_code[c.stage] = &c;
    }
    if (!compute && stage_code[7]) {   // (a mesh program: its draws are NOP_DRAW_MESH's)
        const uint64_t key = mesh_key(stage_code[6], *stage_code[7], stage_code[1], prim, color_types);
        auto& variants = programs[key];
        for (auto& p : variants) {
            if (p->failed) return nullptr;
            if (still_valid(s, *p)) return p.get();
        }
        auto p = std::make_unique<Program>();
        p->key = key;
        translate_mesh_into(*p, s, stage_code[6], *stage_code[7], prim, stage_code[1], color_types);
        variants.push_back(std::move(p));
        return variants.back()->failed ? nullptr : variants.back().get();
    }
    if (compute ? !stage_code[5] : !stage_code[0]) return nullptr;
    const uint64_t key = compute ? stage_code[5]->key : graphics_key(*stage_code[0], stage_code[1], s.vattr, color_types);
    auto& variants = programs[key];
    for (auto& p : variants) {
        if (p->failed) return nullptr;
        if (still_valid(s, *p)) return p.get();
    }
    auto p = std::make_unique<Program>();
    p->key = key;
    p->compute = compute;
    translate_into(*p, s, stage_code[0], stage_code[1], compute ? stage_code[5] : nullptr, color_types);
    variants.push_back(std::move(p));
    return variants.back()->failed ? nullptr : variants.back().get();
}

void program_released(const nvn_prog* p) {
    if (!p) return;
    std::lock_guard<std::mutex> lk(shader_mu);
    codes.erase(p->serial);
}

void shader_stats(int64_t* translated, int64_t* failed) {
    if (translated) *translated = st_translated.load();
    if (failed) *failed = st_failed.load();
}

}  // namespace d3d
