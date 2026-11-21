"""On Intel's GPUs the Direct3D 12 back end reads a pixel shader's own depth one float nearer (docs/d3d12.md section 8.6).

There a pixel shader's SV_Position.z is, at a lattice of pixels, one float past the depth the depth test stored for the
same triangle at the same pixel. The ground fog draws its particles twice: a depth pass, then a pass that samples that
depth and discards a pixel whose own depth is past it, so that only the nearest particle is shaded. On an Arc B580 the
second pass discarded the nearest particle too at those pixels, and the fog was drawn in dashes (8,700 holes with all 8
neighbours lit in its half-size layer; 85 with the depth one float nearer, 95 on the Vulkan back end).

Eden's position read (EmitGetAttribute in gpu/vk/eden/shader_recompiler/backend/spirv/emit_spirv_context_get_set.cpp, its
PositionX to PositionW case) is cut out and run with a stand-in EmitContext that evaluates each instruction as it is
emitted; the policy (frag_z_nudge_for in gpu/d3d12/d3d_shader.cpp) is cut out and run with each vendor and the switch:
- the policy gives 1 on Intel (vendor 0x8086), 0 on NVIDIA, AMD and the rest; RX_D3D12_FRAGZ_NUDGE=<n> gives n on any
  (0 off), and set empty it is as unset;
- translator_init sets Eden's frag_z_nudge to the policy of the device's vendor;
- with 1, a fragment stage's PositionZ is the next float toward zero, for every positive finite depth more than one float
  above zero; zero, the smallest float, negative ones, infinity and NaN are read as they are. With 2, two floats nearer;
- PositionX, Y and W are read as they are, and a vertex stage's PositionZ, and the PositionZ of a fragment stage that
  writes depth (the depth it writes stays the rasterizer's);
- with 0, the read is the load alone, as it was.

The stand-in runs no GPU: whether a driver's pixel depth is past its depth test's is what the in-game run measures.

    python -I -B tests/test_d3d12_frag_depth_nudge.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
GET_SET = Path("gpu/vk/eden/shader_recompiler/backend/spirv/emit_spirv_context_get_set.cpp")
SHADER = Path("gpu/d3d12/d3d_shader.cpp")
POLICY = "uint32_t frag_z_nudge_for(uint32_t vendor) {"
WIRING = "Shader::Backend::SPIRV::frag_z_nudge = frag_z_nudge_for(dev.vendor);"
SWITCH = "RX_D3D12_FRAGZ_NUDGE"
VENDORS = {0x8086: "Intel", 0x10DE: "NVIDIA", 0x1002: "AMD", 0x5143: "Qualcomm", 0: "none"}

HARNESS = r"""
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include <limits>
using u32 = std::uint32_t;
namespace Shader::Backend::SPIRV {
inline u32 frag_z_nudge = 0;
}
using namespace Shader::Backend::SPIRV;
enum class Stage { VertexB, Fragment };
namespace IR {
enum class Attribute : u32 { PositionX = 28, PositionY, PositionZ, PositionW };
}
// A value: what the instruction that made it evaluates to (the stand-in context runs each instruction as it is emitted)
struct Id {
    u32 bits = 0;
    bool valid = false;
};
bool ValidId(Id id) { return id.valid; }
struct Types {
    Id operator[](int) const { return Id{0, true}; }
};
struct EmitContext {
    Stage stage = Stage::Fragment;
    bool need_input_position_indirect = false;
    Types F32, U32;
    Id U1{0, true}, input_f32{0, true}, input_position{0, true}, u32_zero_value{0, true};
    Id frag_depth{};   // (declared, valid, only for a fragment stage that writes depth)
    float position[4] = {};
    int ops = 0;
    Id Const(u32 v) { return Id{v, true}; }
    Id OpLoad(Id, Id element) {
        ops++;
        u32 b;
        std::memcpy(&b, &position[element.bits], 4);
        return Id{b, true};
    }
    Id OpBitcast(Id, Id v) { ops++; return v; }
    Id OpISub(Id, Id a, Id b) { ops++; return Id{a.bits - b.bits, true}; }
    Id OpIAdd(Id, Id a, Id b) { ops++; return Id{a.bits + b.bits, true}; }
    Id OpUGreaterThan(Id, Id a, Id b) { ops++; return Id{a.bits > b.bits, true}; }
    Id OpULessThan(Id, Id a, Id b) { ops++; return Id{a.bits < b.bits, true}; }
    Id OpLogicalAnd(Id, Id a, Id b) { ops++; return Id{a.bits && b.bits, true}; }
    Id OpSelect(Id, Id c, Id a, Id b) { ops++; return c.bits ? a : b; }
};
// (the access chain to one of the position's elements: the stand-in's load reads the element its last index names)
template <typename... Args>
Id AttrPointer(EmitContext&, Id, Id, Id, Args... args) {
    const Id ids[] = {args...};
    return ids[sizeof...(args) - 1];
}

Id read_position(EmitContext& ctx, IR::Attribute attr, Id vertex) {
    const u32 element{static_cast<u32>(attr) % 4};
    switch (attr) {
@@CASE@@
    default:
        break;
    }
    return Id{};
}

#if HAVE_POLICY
@@POLICY@@
#endif

static u32 bits_of(float f) {
    u32 b;
    std::memcpy(&b, &f, 4);
    return b;
}

/// What a read gives: the float the stand-in's instructions evaluated to, and how many there were
static float read(Stage stage, bool writes_depth, IR::Attribute attr, float z, int* ops) {
    EmitContext ctx;
    ctx.stage = stage;
    ctx.frag_depth = Id{0, writes_depth};
    ctx.position[0] = 123.5f, ctx.position[1] = 45.5f, ctx.position[2] = z, ctx.position[3] = 2.0f;
    const Id v = read_position(ctx, attr, Id{0, true});
    *ops = ctx.ops;
    float f;
    std::memcpy(&f, &v.bits, 4);
    return f;
}

/// k floats toward zero, for a positive finite depth that stays above zero; any other is as it is
static float expected(float z, u32 k) {
    if (!(z > 0.0f) || !std::isfinite(z)) return z;
    float r = z;
    for (u32 i = 0; i < k; i++) r = std::nextafter(r, 0.0f);
    return r > 0.0f ? r : z;
}

static int fails = 0;
static void check(bool ok, const char* what, float z, float got, float want) {
    if (ok) return;
    if (fails++ < 12) std::printf("FAIL: %s: depth %.9g (%08x) read as %.9g (%08x), not %.9g (%08x)\n", what, z, bits_of(z), got,
                                  bits_of(got), want, bits_of(want));
}

int main(int argc, char** argv) {
    if (argc > 1 && !std::strcmp(argv[1], "policy")) {
#if HAVE_POLICY
        for (int i = 2; i < argc; i++) std::printf("%u\n", frag_z_nudge_for((u32)std::strtoul(argv[i], nullptr, 0)));
        return 0;
#else
        return 3;
#endif
    }
    const float lowest = std::numeric_limits<float>::denorm_min();
    const float depths[] = {0.964553893f, 0.5f, 1.0f, 0.25f, 0.999999940f, 3.0f, 1e-30f,
                            std::numeric_limits<float>::min(), lowest, 2 * lowest, 3 * lowest, 0.0f, -0.0f, -0.5f, -lowest,
                            std::numeric_limits<float>::infinity(), -std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::quiet_NaN()};
    const IR::Attribute others[] = {IR::Attribute::PositionX, IR::Attribute::PositionY, IR::Attribute::PositionW};
    const float other_values[] = {123.5f, 45.5f, 2.0f};
    for (const u32 k : {0u, 1u, 2u}) {
        frag_z_nudge = k;
        for (const float z : depths) {
            int ops = 0;
            const float got = read(Stage::Fragment, false, IR::Attribute::PositionZ, z, &ops);
            const float want = expected(z, k);
            char what[96];
            std::snprintf(what, sizeof what, "with frag_z_nudge %u, a fragment stage's PositionZ", k);
            check(bits_of(got) == bits_of(want), what, z, got, want);
            if (k == 0 && ops != 1) {
                if (fails++ < 12) std::printf("FAIL: with frag_z_nudge 0 the read is %d instructions, not the load alone\n", ops);
            }
            std::snprintf(what, sizeof what, "with frag_z_nudge %u, a vertex stage's PositionZ", k);
            const float vertex = read(Stage::VertexB, false, IR::Attribute::PositionZ, z, &ops);
            check(bits_of(vertex) == bits_of(z), what, z, vertex, z);
            std::snprintf(what, sizeof what, "with frag_z_nudge %u, the PositionZ of a fragment stage that writes depth", k);
            const float writer = read(Stage::Fragment, true, IR::Attribute::PositionZ, z, &ops);
            check(bits_of(writer) == bits_of(z), what, z, writer, z);
        }
        for (int i = 0; i < 3; i++) {
            int ops = 0;
            const float got = read(Stage::Fragment, false, others[i], 0.5f, &ops);
            check(bits_of(got) == bits_of(other_values[i]), "a fragment stage's PositionX, Y or W", other_values[i], got,
                  other_values[i]);
        }
    }
    if (fails) {
        std::printf("%d failed\n", fails);
        return 1;
    }
    std::printf("the read: ok\n");
    return 0;
}
"""


def compile_harness(cxx, case, policy, folder):
    source = HARNESS.replace("@@CASE@@", case).replace("@@POLICY@@", policy or "")
    source = "#define HAVE_POLICY %d\n" % (1 if policy else 0) + source
    cpp, exe = folder / "nudge.cpp", folder / ("nudge.exe" if os.name == "nt" else "nudge")
    cpp.write_text(source, encoding="utf-8")
    r = subprocess.run([cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)], capture_output=True,
                       text=True, timeout=300)
    if r.returncode:
        raise SystemExit("FAIL: the harness does not compile (%s):\n%s" % (cxx, (r.stdout + r.stderr)[-3000:]))
    return exe


def run_policy(exe, value):
    env = {k: v for k, v in os.environ.items() if k != SWITCH}
    if value is not None:
        env[SWITCH] = value
    r = subprocess.run([str(exe), "policy", *("%#x" % v for v in VENDORS)], capture_output=True, text=True, timeout=30,
                       env=env)
    if r.returncode:
        raise SystemExit("FAIL: the policy run failed: %s" % (r.stdout + r.stderr))
    return dict(zip(VENDORS, (int(x) for x in r.stdout.split())))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cxx", default=os.environ.get("CXX") or "clang++")
    p.add_argument("--source", type=Path, default=ROOT, help="the checkout whose sources are cut (default: this one)")
    a = p.parse_args()
    get_set = (a.source / GET_SET).read_text(encoding="utf-8")
    shader = (a.source / SHADER).read_text(encoding="utf-8")
    fails = []
    # (the case as it stands: from PositionX's label to the next case's)
    read = block(get_set, "Id EmitGetAttribute(EmitContext& ctx, IR::Attribute attr, Id vertex) {")
    case = between(read, "    case IR::Attribute::PositionX:", "    case IR::Attribute::InstanceId:")
    policy = block(shader, POLICY) if POLICY in shader else None
    if policy is None:
        fails.append("d3d_shader.cpp has no %s ...}: nothing gives Eden's frag_z_nudge a value, and on Intel's GPUs a pixel "
                     "shader's own depth is read as the GPU gives it, a float past its depth test's at some pixels" % POLICY)
    init = block(shader, "void translator_init() {")
    if WIRING not in init:
        fails.append("translator_init does not set Eden's frag_z_nudge from the device's vendor (%s)" % WIRING)
    with tempfile.TemporaryDirectory(prefix="frag-depth-nudge-") as tmp:
        exe = compile_harness(a.cxx, case, policy, Path(tmp))
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        if r.returncode:
            fails.append("Eden's position read:\n" + r.stdout.strip())
        if policy is not None:
            want_unset = {v: (1 if v == 0x8086 else 0) for v in VENDORS}
            for value, want in ((None, want_unset), ("", want_unset), ("0", dict.fromkeys(VENDORS, 0)),
                                ("2", dict.fromkeys(VENDORS, 2))):
                got = run_policy(exe, value)
                if got != want:
                    fails.append("frag_z_nudge_for with %s: %s, not %s" % (
                        "%s unset" % SWITCH if value is None else "%s=%s" % (SWITCH, value),
                        {VENDORS[v]: n for v, n in got.items()}, {VENDORS[v]: n for v, n in want.items()}))
    if fails:
        raise SystemExit("\n".join("FAIL: " + f if not f.startswith("FAIL") else f for f in fails))
    print("a pixel shader's own depth: one float nearer on Intel's GPUs, as it was elsewhere; the switch both ways: ok")


if __name__ == "__main__":
    main()
