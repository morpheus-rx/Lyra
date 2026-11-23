"""The Direct3D 12 back end searches the storage buffer tables in a loop (mma_layout.h global_table_loop), as the Vulkan back
end does on Intel's Mesa driver (tests/test_global_table_loop.py).

Mesa's spirv_to_dxil inlines every function, as Intel's Mesa driver does, so a global memory access of OoT's culling
programs carried its ~70 table entries written out (four tables of 16 and one of 3). The largest compute stage came out as
934 KB of DXIL: 133,000 instructions for 49 accesses. On an Arc B580 with a cold program cache, Mesa took up to 3.4 s to
translate a compute program, and the driver 16.6 s to make the pipeline of one of 841 KB. The save's first load held one
frame 22.9 s: every worker was making compute pipelines, and the replay thread translated each program it met in place.

translator_init (gpu/d3d12/d3d_shader.cpp) is cut out and run with stand-ins, with the back end's own env_on and env_int
(d3d_device.cpp):
- unset, global_table_loop is on, whatever the GPU's vendor;
- RX_D3D12_GM_LOOP=0 writes the tables out as before; 1, and an empty value, are as unset;
- its other settings stay as they were: the NaN guard on (RX_VK_NAN_GUARD=0 off), positions invariant off NVIDIA's, fetch
  bounds and NaN bits off;
- graphics_table_loads (a global load reads the guest page table alone: RX_D3D12_GP_TABLE, docs/d3d12.md section 3.8) is 3
  unset (each draw choosing, its pushed word's bit 0), whatever the GPU's vendor, and for =3 and an empty value; 1 for
  RX_D3D12_GP_TABLE=1 (the bound); 0 for =0 (the search, as before) and for 2 (the Vulkan back end's checking form, whose
  miss log D3D12 does not bind); 3 for =4 (two programs: each emission sets its own, emit_spirv, and a mesh program's is
  3), translator_init reading the mode through gp_table_mode, cut out with it.
The program cache's stamp takes the setting (translator_stamp's word; tests/test_d3d12_program_cache.py checks that each
setting translator_init makes is in it), so a program cached in one form is not used in the other. What the loop emits is
tests/test_global_table_loop.py's, and how long the driver takes over it is the in-game run's.

    python -I -B tests/test_d3d12_table_loop.py [--cxx clang++]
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
SHADER = Path("gpu/d3d12/d3d_shader.cpp")
DEVICE = Path("gpu/d3d12/d3d_device.cpp")
SWITCH = "RX_D3D12_GM_LOOP"
VENDORS = {0x8086: "Intel", 0x10DE: "NVIDIA", 0x1002: "AMD"}

HARNESS = r"""
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
namespace Shader::Backend::SPIRV {
// (as mma_layout.h's defaults, but each the opposite of what translator_init sets on any card, so a setting it skips shows)
inline bool frag_nan_guard = false, position_invariant = false, fetch_bounds = true, fetch_bounds_buffers = true, nan_bits = true;
inline bool global_table_loop = false;
inline bool storage_search_loop = false;
inline int graphics_table_loads = 7;   // (a value translator_init never sets)
inline uint32_t frag_z_nudge = 0;
}  // namespace Shader::Backend::SPIRV
namespace d3d {
struct Device {
    uint32_t vendor = 0;
} dev;
void logf(const char* f, ...) {   // (the log: stderr)
    va_list a;
    va_start(a, f);
    vfprintf(stderr, f, a);
    va_end(a);
    fputc('\n', stderr);
}
@@ENV_ON@@
@@ENV_INT@@
@@NUDGE@@
@@MODE@@
@@INIT@@
}  // namespace d3d
int main(int argc, char** argv) {
    d3d::dev.vendor = (uint32_t)strtoul(argv[1], nullptr, 0);
    d3d::translator_init();
    namespace s = Shader::Backend::SPIRV;
    printf("loop %d, nan guard %d, invariant %d, fetch bounds %d %d, nan bits %d, table %d\n", s::global_table_loop,
           s::frag_nan_guard, s::position_invariant, s::fetch_bounds, s::fetch_bounds_buffers, s::nan_bits,
           s::graphics_table_loads);
    return 0;
}
"""


def harness():
    src = (ROOT / SHADER).read_text(encoding="utf-8")
    dev = (ROOT / DEVICE).read_text(encoding="utf-8")
    return (HARNESS.replace("@@ENV_ON@@", block(dev, "bool env_on(const char* name) {", str(DEVICE)))
            .replace("@@ENV_INT@@", block(dev, "int env_int(const char* name, int otherwise) {", str(DEVICE)))
            .replace("@@NUDGE@@", block(src, "uint32_t frag_z_nudge_for(uint32_t vendor) {", str(SHADER)))
            .replace("@@MODE@@", block(src, "int gp_table_mode() {", str(SHADER)))
            .replace("@@INIT@@", block(src, "void translator_init() {", str(SHADER))))


def expected(vendor, loop, nan_guard=True, table=3):
    return "loop %d, nan guard %d, invariant %d, fetch bounds 0 0, nan bits 0, table %d" % (loop, nan_guard, vendor != 0x10DE,
                                                                                            table)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cxx", default=os.environ.get("CXX", "clang++"))
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        cpp, exe = Path(tmp) / "table_loop.cpp", Path(tmp) / "table_loop.exe"
        cpp.write_text(harness(), encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-O1", "-Wall", "-Wno-unused-function", str(cpp), "-o", str(exe)], check=True)
        base = {k: v for k, v in os.environ.items() if not k.startswith(("RX_D3D12_", "RX_VK_"))}
        cases = []
        for vendor in VENDORS:
            cases.append(("unset", vendor, {}, expected(vendor, 1)))
        for value, loop in (("0", 0), ("1", 1), ("", 1)):
            for vendor in (0x8086, 0x10DE):
                cases.append(("%s=%s" % (SWITCH, value), vendor, {SWITCH: value}, expected(vendor, loop)))
        cases.append(("RX_VK_NAN_GUARD=0", 0x8086, {"RX_VK_NAN_GUARD": "0"}, expected(0x8086, 1, nan_guard=False)))
        for value, table in (("1", 1), ("3", 3), ("4", 3), ("0", 0), ("2", 0), ("", 3)):
            cases.append(("RX_D3D12_GP_TABLE=%s" % value, 0x8086, {"RX_D3D12_GP_TABLE": value},
                          expected(0x8086, 1, table=table)))
        fails = []
        for what, vendor, env, want in cases:
            got = subprocess.run([str(exe), hex(vendor)], env={**base, **env}, capture_output=True, text=True,
                                 check=True).stdout.strip()
            if got != want:
                fails.append("%s on %s: %s (expected %s)" % (what, VENDORS[vendor], got, want))
    for f in fails:
        print("FAIL: translator_init, " + f)
    if fails:
        print("(global_table_loop off: each global access's storage buffer tables are written out, ~70 entries each, which "
              "Mesa inlines at every access: the culling's compute stages up to 934 KB of DXIL, a pipeline of 841 KB 16.6 s)")
        return 1
    print("ok: the storage buffer tables searched in a loop on Direct3D 12 (%d cases), %s=0 writing them out" % (len(cases),
                                                                                                         SWITCH))
    return 0


if __name__ == "__main__":
    sys.exit(main())
