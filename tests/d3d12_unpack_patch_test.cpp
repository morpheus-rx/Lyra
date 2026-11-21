// The Direct3D 12 back end's unpack_patch (gpu/d3d12/d3d_shader.cpp), cut out of its source by
// tests/test_d3d12_snorm_attributes.py into d3d12_unpack_patch.inc, run on vertex stages made the way Eden makes them. No game,
// GPU or Direct3D: the decodes the patch writes are run by a small evaluator of the instructions they use, for every value
// each field holds, against Vulkan's rule for A2B10G10R10_SNORM_PACK32.
//
//     d3d12_unpack_patch_test [patched.spv [patched_literals.spv]]   (the patched modules written there, for spirv-val)
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "d3d12_unpack_patch.inc"

namespace {

int failures = 0;
void check(bool ok, const std::string& what) {
    if (!ok) std::printf("FAIL: %s\n", what.c_str()), failures++;
}

enum : uint32_t {
    OpExtInstImport = 11, OpExtInst = 12, OpSelectionMerge = 247, OpBranch = 249, OpSwitch = 251,
    OpMemoryModel = 14, OpEntryPoint = 15, OpCapability = 17, OpTypeVoid = 19, OpTypeBool = 20, OpTypeInt = 21,
    OpTypeFloat = 22, OpTypeVector = 23, OpTypePointer = 32, OpTypeFunction = 33, OpConstant = 43, OpFunction = 54,
    OpFunctionParameter = 55, OpFunctionEnd = 56, OpFunctionCall = 57, OpVariable = 59, OpLoad = 61, OpStore = 62,
    OpAccessChain = 65, OpDecorate = 71, OpCompositeConstruct = 80, OpConvertSToF = 111, OpBitcast = 124, OpFAdd = 129,
    OpFDiv = 136, OpSelect = 169, OpULessThan = 176, OpSLessThan = 177, OpShiftRightArithmetic = 195,
    OpShiftLeftLogical = 196, OpLabel = 248, OpReturn = 253, OpReturnValue = 254,
};

void op(std::vector<uint32_t>& w, uint32_t code, std::initializer_list<uint32_t> args) {
    w.push_back(((uint32_t)args.size() + 1) << 16 | code);
    w.insert(w.end(), args.begin(), args.end());
}

struct Ids {
    uint32_t t_float, t_uint, p_out_v;
    uint32_t in1, in2, out1;
    uint32_t chain[4], comp[4];   // (main's loads of in_attr1's components, by constant indices)
    uint32_t chain_dyn, dyn, param;   // (the indexed load's function: its access chain, its load, the index it takes)
    uint32_t chain2, x2;              // (in_attr2.x, a float attribute left as it is)
    uint32_t ext = 0;                 // (literals: the extended instruction whose number is in_attr1's id)
};

// A vertex stage as Eden writes one: in_attr1 (location 1) and in_attr2 (location 2), float vec4 inputs; out_attr1 (location 1,
// an output at the location asked for) and the position. main loads in_attr1's components by constant indices, one more through
// a function that takes the index (Eden's indexed attribute load), and in_attr2.x. whole: main also loads all of in_attr1 at once.
// literals: main also has instructions with literal operands that equal in_attr1's id or an access chain's, as Eden's can: a
// GLSL.std.450 instruction whose number is in_attr1's id (Sqrt is 31, and an attribute's variable can be id 31), and a switch
// whose cases are those two ids
std::vector<uint32_t> stage(Ids& d, bool whole = false, bool literals = false) {
    uint32_t next = 1;
    auto id = [&] { return next++; };
    const uint32_t t_void = id(), t_main = id(), t_bool = id(), t_float = id(), t_vec4 = id(), t_uint = id(), t_uvec4 = id(),
                   t_int = id(), p_in_f = id(), p_in_v = id(), p_out_v = id(), p_out_f = id(), t_get = id();
    const uint32_t c[4] = {id(), id(), id(), id()};
    const uint32_t in1 = id(), in2 = id(), out1 = id(), pos = id(), main_fn = id(), get_fn = id();
    const uint32_t glsl = literals ? id() : 0;
    d.t_float = t_float, d.t_uint = t_uint, d.p_out_v = p_out_v, d.in1 = in1, d.in2 = in2, d.out1 = out1;
    std::vector<uint32_t> w = {0x07230203u, 0x00010600u, 0, 0, 0};
    op(w, OpCapability, {1});        // (Shader)
    if (literals) op(w, OpExtInstImport, {glsl, 0x4C534C47u, 0x6474732Eu, 0x3035342Eu, 0});   // ("GLSL.std.450")
    op(w, OpMemoryModel, {0, 1});    // (Logical GLSL450)
    op(w, OpEntryPoint, {0, main_fn, 0x6E69616Du, 0, in1, in2, out1, pos});   // (Vertex "main")
    op(w, OpDecorate, {in1, 30, 1});   // (Location)
    op(w, OpDecorate, {in2, 30, 2});
    op(w, OpDecorate, {out1, 30, 1});
    op(w, OpDecorate, {pos, 11, 0});   // (BuiltIn Position)
    op(w, OpTypeVoid, {t_void});
    op(w, OpTypeFunction, {t_main, t_void});
    op(w, OpTypeBool, {t_bool});
    op(w, OpTypeFloat, {t_float, 32});
    op(w, OpTypeVector, {t_vec4, t_float, 4});
    op(w, OpTypeInt, {t_uint, 32, 0});
    op(w, OpTypeVector, {t_uvec4, t_uint, 4});
    op(w, OpTypeInt, {t_int, 32, 1});
    op(w, OpTypePointer, {p_in_f, 1, t_float});   // (input_f32)
    op(w, OpTypePointer, {p_in_v, 1, t_vec4});
    op(w, OpTypePointer, {p_out_v, 3, t_vec4});
    op(w, OpTypePointer, {p_out_f, 3, t_float});
    op(w, OpTypeFunction, {t_get, t_float, t_uint});
    for (uint32_t k = 0; k < 4; k++) op(w, OpConstant, {t_uint, c[k], k});
    op(w, OpVariable, {p_in_v, in1, 1});
    op(w, OpVariable, {p_in_v, in2, 1});
    op(w, OpVariable, {p_out_v, out1, 3});
    op(w, OpVariable, {p_out_v, pos, 3});

    op(w, OpFunction, {t_void, main_fn, 0, t_main});
    op(w, OpLabel, {id()});
    for (uint32_t k = 0; k < 4; k++) {
        d.chain[k] = id(), d.comp[k] = id();
        op(w, OpAccessChain, {p_in_f, d.chain[k], in1, c[k]});
        op(w, OpLoad, {t_float, d.comp[k], d.chain[k]});
    }
    const uint32_t dyn_value = id();
    op(w, OpFunctionCall, {t_float, dyn_value, get_fn, c[2]});
    d.chain2 = id(), d.x2 = id();
    op(w, OpAccessChain, {p_in_f, d.chain2, in2, c[0]});
    op(w, OpLoad, {t_float, d.x2, d.chain2});
    const uint32_t sum = id(), out_x = id(), v = id();
    op(w, OpFAdd, {t_float, sum, dyn_value, d.x2});
    op(w, OpAccessChain, {p_out_f, out_x, out1, c[0]});
    op(w, OpStore, {out_x, sum});
    op(w, OpCompositeConstruct, {t_vec4, v, d.comp[0], d.comp[1], d.comp[2], d.comp[3]});
    uint32_t position = v;
    if (whole) {
        position = id();
        op(w, OpLoad, {t_vec4, position, in1});
    }
    op(w, OpStore, {pos, position});
    if (literals) {
        const uint32_t merge = id(), match = id();
        d.ext = id();
        op(w, OpExtInst, {t_float, d.ext, glsl, in1, d.comp[0]});   // (instruction number in1: Atan, 18, as the ids fall)
        op(w, OpSelectionMerge, {merge, 0});
        op(w, OpSwitch, {c[0], merge, in1, match, d.chain[0], match});
        op(w, OpLabel, {match});
        op(w, OpBranch, {merge});
        op(w, OpLabel, {merge});
    }
    op(w, OpReturn, {});
    op(w, OpFunctionEnd, {});

    op(w, OpFunction, {t_float, get_fn, 0, t_get});
    d.param = id();
    op(w, OpFunctionParameter, {t_uint, d.param});
    op(w, OpLabel, {id()});
    d.chain_dyn = id(), d.dyn = id();
    op(w, OpAccessChain, {p_in_f, d.chain_dyn, in1, d.param});
    op(w, OpLoad, {t_float, d.dyn, d.chain_dyn});
    op(w, OpReturnValue, {d.dyn});
    op(w, OpFunctionEnd, {});
    w[3] = next;
    return w;
}

struct Inst {
    uint32_t op, n;   // (n: the operand count)
    const uint32_t* a;
    size_t at;
};
std::vector<Inst> parse(const std::vector<uint32_t>& w) {
    std::vector<Inst> out;
    for (size_t i = 5; i < w.size();) {
        const uint32_t n = w[i] >> 16;
        if (!n || i + n > w.size()) return check(false, "the patched module parses"), out;
        out.push_back({w[i] & 0xFFFF, n - 1, &w[i + 1], i});
        i += n;
    }
    return out;
}

float as_float(uint32_t u) {
    float f;
    std::memcpy(&f, &u, 4);
    return f;
}
uint32_t as_bits(float f) {
    uint32_t u;
    std::memcpy(&u, &f, 4);
    return u;
}

// Vulkan's A2B10G10R10_SNORM_PACK32 field: max(c / (2^(bits-1) - 1), -1), c the field read as signed
float reference(uint32_t raw, int bits) {
    const int32_t c = (int32_t)(raw << (32 - bits)) >> (32 - bits);
    const float f = (float)c / (float)((1 << (bits - 1)) - 1);
    return f < -1.0f ? -1.0f : f;
}

// The instructions after the load of `raw_id` up to the one that makes `result`, run with the load giving `raw` and the ids in
// `v` set: the decode the patch wrote, which is all of them in a row. False: an instruction it does not run, or no result
bool run(const std::vector<Inst>& ins, uint32_t raw_id, uint32_t raw, uint32_t result, std::unordered_map<uint32_t, uint32_t> v,
         float* out) {
    size_t from = ins.size();
    for (size_t i = 0; i < ins.size(); i++) {
        if (ins[i].op == OpConstant && ins[i].n == 3) v[ins[i].a[1]] = ins[i].a[2];
        if (ins[i].op == OpLoad && ins[i].a[1] == raw_id) from = i + 1;
    }
    v[raw_id] = raw;
    auto get = [&](uint32_t id, uint32_t* x) {
        const auto f = v.find(id);
        return f != v.end() ? (*x = f->second, true) : false;
    };
    for (size_t i = from; i < ins.size(); i++) {
        const Inst& in = ins[i];
        uint32_t x = 0, y = 0, z = 0, r = 0;
        switch (in.op) {
        case OpULessThan: if (!get(in.a[2], &x) || !get(in.a[3], &y)) return false; r = x < y; break;
        case OpSLessThan: if (!get(in.a[2], &x) || !get(in.a[3], &y)) return false; r = (int32_t)x < (int32_t)y; break;
        case OpSelect:
            if (!get(in.a[2], &x) || !get(in.a[3], &y) || !get(in.a[4], &z)) return false;
            r = x ? y : z;
            break;
        case OpBitcast: if (!get(in.a[2], &x)) return false; r = x; break;
        case OpShiftLeftLogical:
            if (!get(in.a[2], &x) || !get(in.a[3], &y) || y >= 32) return false;
            r = x << y;
            break;
        case OpShiftRightArithmetic:
            if (!get(in.a[2], &x) || !get(in.a[3], &y) || y >= 32) return false;
            r = (uint32_t)((int32_t)x >> y);
            break;
        case OpConvertSToF: if (!get(in.a[2], &x)) return false; r = as_bits((float)(int32_t)x); break;
        case OpFDiv: if (!get(in.a[2], &x) || !get(in.a[3], &y)) return false; r = as_bits(as_float(x) / as_float(y)); break;
        default: return false;
        }
        v[in.a[1]] = r;
        if (in.a[1] == result) return *out = as_float(r), true;
    }
    return false;
}

const Inst* defining(const std::vector<Inst>& ins, uint32_t id) {
    for (const Inst& in : ins)
        if ((in.op == OpVariable || in.op == OpLoad || in.op == OpAccessChain) && in.n >= 2 && in.a[1] == id) return &in;
    return nullptr;
}
const Inst* load_of(const std::vector<Inst>& ins, uint32_t chain) {
    for (const Inst& in : ins)
        if (in.op == OpLoad && in.n >= 3 && in.a[2] == chain) return &in;
    return nullptr;
}

// Every type, constant and variable before the first function is declared after what it names, and every id is under the bound
void declared_in_order(const std::vector<uint32_t>& w, const std::vector<Inst>& ins) {
    std::unordered_set<uint32_t> seen;
    for (const Inst& in : ins) {
        if (in.op == OpFunction) break;
        auto need = [&](uint32_t id, const char* what) {
            check(seen.count(id) == 1, std::string(what) + " " + std::to_string(id) + " declared before its use");
        };
        if (in.op == OpTypePointer) need(in.a[2], "a pointer's type");
        if (in.op == OpTypeVector) need(in.a[1], "a vector's component type");
        if (in.op == OpConstant || in.op == OpVariable) need(in.a[0], "a constant's or variable's type");
        if (in.op >= OpTypeVoid && in.op <= OpTypeFunction) seen.insert(in.a[0]);
        if (in.op == OpConstant || in.op == OpVariable) seen.insert(in.a[1]);
    }
    for (const Inst& in : ins)
        for (uint32_t k = 0; k < in.n; k++)
            if (in.op != OpConstant && in.op != OpEntryPoint && in.op != OpDecorate && in.op != OpMemoryModel &&
                in.op != OpCapability && in.op != OpExtInstImport && in.op != OpTypeInt && in.op != OpTypeFloat && in.op != OpTypeVector &&
                in.op != OpTypePointer && in.op != OpFunction && in.op != OpVariable)
                check(in.a[k] < w[3], "operand " + std::to_string(in.a[k]) + " under the bound " + std::to_string(w[3]));
}

}  // namespace

int main(int argc, char** argv) {
    Ids d{};
    std::vector<uint32_t> w = stage(d);
    std::string why;
    check(unpack_patch(w, 1u << 1, why), "a stage that reads location 1 a component at a time is patched (" + why + ")");
    const std::vector<Inst> ins = parse(w);
    declared_in_order(w, ins);

    // in_attr1 now four unsigned integers, read one at a time; in_attr2 and the output at location 1 as they were
    const Inst* var1 = defining(ins, d.in1);
    const Inst* ptr1 = nullptr;
    for (const Inst& in : ins)
        if (var1 && in.op == OpTypePointer && in.a[0] == var1->a[0]) ptr1 = &in;
    const Inst* vec1 = nullptr;
    for (const Inst& in : ins)
        if (ptr1 && in.op == OpTypeVector && in.a[0] == ptr1->a[2]) vec1 = &in;
    check(ptr1 && ptr1->a[1] == 1 && vec1 && vec1->a[1] == d.t_uint && vec1->a[2] == 4,
          "in_attr1 is an Input variable of four 32-bit unsigned integers");
    const Inst* var2 = defining(ins, d.in2);
    const Inst* var_out = defining(ins, d.out1);
    check(var2 && var1 && var2->a[0] != var1->a[0], "in_attr2 keeps its float type");
    check(var_out && var_out->a[0] == d.p_out_v, "the output at location 1 keeps its type");
    const Inst* x2 = load_of(ins, d.chain2);
    check(x2 && x2->a[0] == d.t_float && x2->a[1] == d.x2, "in_attr2.x is loaded as a float, as it was");

    // each component's decode, for every value its field holds
    for (uint32_t k = 0; k < 4; k++) {
        const Inst* load = load_of(ins, d.chain[k]);
        check(load && load->a[0] == d.t_uint && load->a[1] != d.comp[k],
              "in_attr1[" + std::to_string(k) + "] is loaded unsigned, into a new id");
        if (!load) continue;
        const int bits = k < 3 ? 10 : 2;
        int wrong = 0;
        for (uint32_t raw = 0; raw < (1u << bits); raw++) {
            float f = 0;
            const bool ran = run(ins, load->a[1], raw, d.comp[k], {}, &f);
            if (!ran || as_bits(f) != as_bits(reference(raw, bits))) {
                if (wrong++ < 4)
                    std::printf("  in_attr1[%u] field %#x: %s %g, want %g\n", k, raw, ran ? "decoded" : "not run", f,
                                reference(raw, bits));
            }
        }
        check(wrong == 0, "in_attr1[" + std::to_string(k) + "] decodes every field as Vulkan's SNORM rule");
    }
    // the indexed load: the index chooses 10 bits or 2
    const Inst* dyn = load_of(ins, d.chain_dyn);
    check(dyn && dyn->a[0] == d.t_uint && dyn->a[1] != d.dyn, "the indexed load is unsigned, into a new id");
    for (uint32_t k = 0; dyn && k < 4; k++) {
        const int bits = k < 3 ? 10 : 2;
        int wrong = 0;
        for (uint32_t raw = 0; raw < (1u << bits); raw++) {
            float f = 0;
            const bool ran = run(ins, dyn->a[1], raw, d.dyn, {{d.param, k}}, &f);
            if (!ran || as_bits(f) != as_bits(reference(raw, bits))) wrong++;
        }
        check(wrong == 0, "the indexed load of component " + std::to_string(k) + " decodes every field");
    }
    if (argc > 1) {
        if (FILE* f = std::fopen(argv[1], "wb")) std::fwrite(w.data(), 4, w.size(), f), std::fclose(f);
        else check(false, std::string("write ") + argv[1]);
    }

    // literal operands are not reads of the attribute, though one equals its id or an access chain's: patched as any other,
    // the literals left as they were
    Ids l{};
    std::vector<uint32_t> lit = stage(l, false, true);
    check(l.in1 >= 13 && l.in1 <= 24, "the test's in_attr1 id names a GLSL.std.450 instruction of one float (Sin to Atanh)");
    why.clear();
    check(unpack_patch(lit, 1u << 1, why),
          "a stage with literals equal to in_attr1's id and an access chain's is patched (" + why + ")");
    const std::vector<Inst> lins = parse(lit);
    declared_in_order(lit, lins);
    for (uint32_t k = 0; k < 4; k++) {
        const Inst* load = load_of(lins, l.chain[k]);
        int wrong = 0;
        const int bits = k < 3 ? 10 : 2;
        for (uint32_t raw = 0; load && raw < (1u << bits); raw++) {
            float f = 0;
            if (!run(lins, load->a[1], raw, l.comp[k], {}, &f) || as_bits(f) != as_bits(reference(raw, bits))) wrong++;
        }
        check(load && load->a[0] == l.t_uint && wrong == 0,
              "with those literals, in_attr1[" + std::to_string(k) + "] is loaded unsigned and decodes every field");
    }
    const Inst* ext = nullptr;
    const Inst* sw = nullptr;
    for (const Inst& in : lins) {
        if (in.op == OpExtInst && in.n == 5 && in.a[1] == l.ext) ext = &in;
        if (in.op == OpSwitch) sw = &in;
    }
    check(ext && ext->a[3] == l.in1 && ext->a[4] == l.comp[0],
          "the extended instruction keeps its number, and reads in_attr1.x decoded");
    check(sw && sw->n == 6 && sw->a[2] == l.in1 && sw->a[4] == l.chain[0], "the switch keeps its cases");
    if (argc > 2) {
        if (FILE* f = std::fopen(argv[2], "wb")) std::fwrite(lit.data(), 4, lit.size(), f), std::fclose(f);
        else check(false, std::string("write ") + argv[2]);
    }

    // a stage that loads the whole attribute: refused, left as it was
    Ids e{};
    std::vector<uint32_t> whole = stage(e, true);
    const std::vector<uint32_t> before = whole;
    why.clear();
    check(!unpack_patch(whole, 1u << 1, why) && !why.empty(), "a stage that loads all of in_attr1 at once is refused");
    check(whole == before, "a refused stage is left as it was");

    // locations the stage doesn't read (or reads as outputs only): nothing to do, left as it was
    Ids g{};
    std::vector<uint32_t> other = stage(g);
    const std::vector<uint32_t> other_before = other;
    check(unpack_patch(other, 1u << 5, why) && other == other_before, "a location the stage doesn't read leaves it as it was");

    std::printf("%s: unpack_patch, %d failure(s)\n", failures ? "FAIL" : "ok", failures);
    return failures ? 1 : 0;
}
