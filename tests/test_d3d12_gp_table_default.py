"""RX_D3D12_GP_TABLE's default (gpu/d3d12/d3d_shader.cpp gp_table_mode, docs/d3d12.md section 3.8): unset, a global load
reads the guest page table alone or searches the storage buffers first inside ONE program, the draw's pushed word choosing
(3), not in a program translated for the table alone (4's T).

Why: OoT's market windows. Their program (13 draws a frame) drew them white with 4's T program and right with 3's table
branch, though both read the same memory: the fragment stage's list through the table's twin and through its binding held
the same bytes (0 of 0x18040 differing in 297 looks), the vertex stage's five pointers all led into one pool no stage
binds, and the picture stayed white with the program cache off. T's SPIR-V is 3's table branch without the outer branch
(Arc B580, Mesa's spirv_to_dxil), so the fault is in what is made of it.

Cut out of the source and run: gp_table_mode with the switch unset is 3, and 0, 1, 3 and 4 are kept as asked, any other
value 0 (the search in every draw).

    python -I -B tests/test_d3d12_gp_table_default.py [--cxx clang++]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.cpp"

PROGRAM = r'''
#include <cstdio>
#include <cstdlib>
int env_int(const char* name, int unset) {
    const char* v = getenv(name);
    return v && *v ? atoi(v) : unset;
}
%(mode)s
int main() {
    std::printf("%%d\n", gp_table_mode());
    return 0;
}
'''

# (the switch's value, or None unset: what gp_table_mode gives)
CASES = [(None, 3), ("0", 0), ("1", 1), ("3", 3), ("4", 4), ("2", 0), ("7", 0)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    problems = []
    with tempfile.TemporaryDirectory(prefix="d3d12-gp-table-default-") as tmp:
        cpp = Path(tmp) / "mode.cpp"
        cpp.write_text(PROGRAM % {"mode": block(SHADER.read_text(encoding="utf-8"), "int gp_table_mode() {", where=SHADER)},
                       encoding="utf-8")
        exe = Path(tmp) / ("mode.exe" if sys.platform == "win32" else "mode")
        cmd = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
        if sys.platform == "win32":
            cmd.insert(1, "-static")
        subprocess.run(cmd, check=True)
        for value, want in CASES:
            env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_GP_TABLE"}
            if value is not None:
                env["RX_D3D12_GP_TABLE"] = value
            got = int(subprocess.run([str(exe)], check=True, env=env, capture_output=True, text=True).stdout)
            if got != want:
                problems.append("RX_D3D12_GP_TABLE %s gives mode %d, not %d" % ("unset" if value is None else "=" + value,
                                                                              got, want))
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: unset, a draw's global loads choose inside one program (3); 0, 1, 3 and 4 as asked")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
