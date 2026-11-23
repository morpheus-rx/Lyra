"""The registers of a stage's single storage buffers when they are one array (mma_layout.h storage_search_loop,
RX_D3D12_SSBO_LOOP; docs/d3d12.md section 3.9): gpu/d3d12/d3d_shader.cpp registers_of and the rule it shares with Eden's
DefineSsbos, emit_spirv.h StorageArrayMode.

Both are cut out of the source and run on stand-ins. A Rebound holds what rebind gives: under the array, only the first
single's binding, the array taking as many registers in a row. It checks:
  - arrayed (switch on, 4 singles before a table, a stage with global accesses): single j is the array's register + j, the
    table its own binding's;
  - not arrayed, each single its own binding's register (here not in a row, so that the array's rule would give others):
    the switch off; a native HLSL half's stage; 2 singles (fewer than STORAGE_ARRAY_MIN); a table before the singles; a stage
    without global accesses.
Then broken variants must fail: the array's elements looked up by their own bindings (nothing bound past the first), the
native half arrayed, 1 single enough, a single after a table arrayed, a stage without global accesses arrayed.

    python -I -B tests/test_d3d12_ssbo_array_registers.py [--cxx clang++] [-v]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.cpp"
EMIT = ROOT / "gpu" / "vk" / "eden" / "shader_recompiler" / "backend" / "spirv" / "emit_spirv.h"

HARNESS = r"""
#include <cstdint>
#include <cstdio>
#include <map>
#include <vector>

using u32 = uint32_t;
int bad = 0;
#define CHECK(c, ...)                \
    do {                             \
        if (!(c)) {                  \
            bad++;                   \
            printf("FAIL: ");        \
            printf(__VA_ARGS__);     \
            printf("\n");            \
        }                            \
    } while (0)

namespace Shader {
struct StorageBufferDescriptor {
    u32 cbuf_index, cbuf_offset, count;
    bool is_written;
};
struct Counted {
    u32 index, count;
};
struct Info {
    bool uses_global_memory{};
    std::vector<Counted> constant_buffer_descriptors;
    std::vector<StorageBufferDescriptor> storage_buffers_descriptors;
    std::vector<int> texture_buffer_descriptors, image_buffer_descriptors, texture_descriptors, image_descriptors;
};
namespace Backend::SPIRV {
bool storage_search_loop = false;
constexpr size_t STORAGE_ARRAY_MIN = 3;
%(mode)s
}  // namespace Backend::SPIRV
}  // namespace Shader

struct Stage {
    static constexpr uint16_t kNoReg = 0xFFFF;
    std::vector<uint16_t> cbuf_reg, ssbo_reg, texbuf_reg, imgbuf_reg, tex_reg, img_reg;
};
struct Rebound {
    std::map<uint32_t, uint16_t> reg;
};

%(regs)s

// (two constant buffers at bindings 0 and 1; the storage buffers from binding 2; one texture after them)
Shader::Info info_of(std::vector<Shader::StorageBufferDescriptor> sb, bool global = true) {
    Shader::Info i;
    i.uses_global_memory = global;
    i.constant_buffer_descriptors = {{1, 1}, {2, 1}};
    i.storage_buffers_descriptors = sb;
    i.texture_descriptors = {0};
    return i;
}

void expect(const char* what, const Shader::Info& info, const Rebound& rb, bool native, std::vector<uint16_t> want) {
    Stage st;
    registers_of(info, rb, st, native);
    bool same = st.ssbo_reg == want;
    CHECK(same, "%%s: the storage buffers' registers are not the ones expected", what);
    if (!same)
        for (size_t i = 0; i < st.ssbo_reg.size(); i++) printf("  %%zu: %%u\n", i, (unsigned)st.ssbo_reg[i]);
}

int main() {
    using Shader::Backend::SPIRV::storage_search_loop;
    const Shader::StorageBufferDescriptor single{1, 0x10, 1, true}, table{4, 0x100, 16, true};
    // (each binding its own register, not in a row: the array's rule would give other registers)
    Rebound own;
    own.reg = {{0, 0}, {1, 1}, {2, 7}, {3, 3}, {4, 9}, {5, 1}, {6, 0}, {7, 2}};

    storage_search_loop = true;
    Rebound arrayed;   // (rebind: the array at binding 2, four registers from 0; the table at binding 6 after them)
    arrayed.reg = {{0, 0}, {1, 1}, {2, 0}, {6, 4}, {7, 0}};
    expect("arrayed", info_of({single, single, single, single, table}), arrayed, false, {0, 1, 2, 3, 4});
    expect("arrayed, a native half's stage", info_of({single, single, single, single, table}), own, true, {7, 3, 9, 1, 0});
    expect("2 singles", info_of({single, single, table}), own, false, {7, 3, 9});
    expect("a table first", info_of({table, single, single, single}), own, false, {7, 3, 9, 1});
    expect("no global accesses", info_of({single, single, single, single, table}, false), own, false, {7, 3, 9, 1, 0});
    storage_search_loop = false;
    expect("the switch off", info_of({single, single, single, single, table}), own, false, {7, 3, 9, 1, 0});
    return bad ? 1 : 0;
}
"""

BROKEN = [
    ("the array's elements looked up by their own bindings", "regs",
     "element ? (uint16_t)(reg(first) + (b - first)) : reg(b)", "reg(b)"),
    ("a native half's stage arrayed", "regs", "StorageArrayMode(native, info)", "StorageArrayMode(false, info)"),
    ("one single enough", "mode", "return singles >= STORAGE_ARRAY_MIN;", "return singles >= 1;"),
    ("a single after a table arrayed", "mode", "} else if (table_seen || d.count == 0) {", "} else if (d.count == 0) {"),
    ("a stage without global accesses arrayed", "mode", "|| !info.uses_global_memory) return false;", ") return false;"),
]


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    return r.returncode, (r.stdout + r.stderr).strip()


def check(cxx, folder, cuts, name):
    """What is wrong with the registers built from these cuts (none: they are what the docstring says)"""
    (folder / (name + ".cpp")).write_text(HARNESS % cuts, encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-unused-variable", "-Wno-unused-const-variable", "-Wno-unused-but-set-variable",
                   str(folder / (name + ".cpp")), "-o", str(exe)] + (["-static"] if os.name == "nt" else []))
    if rc:
        return ["it does not build:\n" + out[:3000]]
    rc, out = run([str(exe)])
    return [out[:1500] or "exit %d" % rc] if rc else []


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each broken variant's first failure")
    args = p.parse_args()
    cuts = {
        "mode": block(EMIT.read_text(encoding="utf-8"), "[[nodiscard]] inline bool StorageArrayMode(bool hlsl_mesh, const Info& info) {"),
        "regs": block(SHADER.read_text(encoding="utf-8"),
                      "void registers_of(const Shader::Info& info, const Rebound& rb, Stage& st, bool native) {"),
    }
    failed = []
    with tempfile.TemporaryDirectory(prefix="d3d12-ssbo-array-") as temporary:
        folder = Path(temporary)
        problems = check(args.cxx, folder, cuts, "registers")
        failed += ["the registers: " + x for x in problems]
        if not problems:
            for i, (what, part, old, new) in enumerate(BROKEN):
                if cuts[part].count(old) != 1:
                    failed.append("the broken variant %r no longer applies (%r is not in the source once): update the test"
                                  % (what, old))
                    continue
                found = check(args.cxx, folder, dict(cuts, **{part: cuts[part].replace(old, new)}), "broken%d" % i)
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found[0].startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found[0]))
                elif args.verbose:
                    print("%s: %s" % (what, found[0].splitlines()[0]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: arrayed, single j is the array's register + j; the switch off, a native half, 2 singles, a table first or no "
          "global access keep each binding's own; %d broken variants fail" % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
