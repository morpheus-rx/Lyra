"""Link and run both host spin-wait helpers and check their emitted instructions.

Run with: python -I -B tests/test_cpu_relax.py --cc clang
Requires llvm-objdump.
"""
import argparse
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import between  # noqa: E402

RUN_ALL_ARGS = ["--cc", "{cc}"]
RUN_ALL_SKIP = {"windows": "checks the Linux POSIX YieldProcessor shim with llvm-objdump"}

ROOT = Path(__file__).resolve().parents[1]

HARNESS = """#include "actual.inc"

__attribute__((noinline)) void call_hos_cpu_relax(void) {
    hos_cpu_relax();
}

__attribute__((noinline)) void call_yield_processor(void) {
    YieldProcessor();
}

int main(void) {
    call_hos_cpu_relax();
    call_yield_processor();
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        instruction = "isb"
    elif machine in ("x86_64", "amd64"):
        instruction = "pause"
    else:
        print(f"SKIP: no spin-wait instruction check for {machine}")
        return

    hos = (ROOT / "host/hos.h").read_text(encoding="utf-8")
    windows = (ROOT / "host/posix/windows.h").read_text(encoding="utf-8")
    actual = [
        between(hos, "#define HOS_GUEST_SPACE ", "extern const uint64_t hos_image_base", where="host/hos.h"),
        between(windows, "#define _ReadWriteBarrier()", "/* ---- locks:", where="host/posix/windows.h"),
    ]
    with tempfile.TemporaryDirectory(prefix="cpu-relax-") as temporary:
        folder = Path(temporary)
        (folder / "actual.inc").write_text("\n".join(actual), encoding="utf-8")
        source = folder / "fixture.c"
        source.write_text(HARNESS, encoding="utf-8")
        exe = folder / "fixture"
        subprocess.run([args.cc, "-std=gnu11", "-O2", str(source), "-o", str(exe)], check=True, timeout=30)
        subprocess.run([str(exe)], check=True, timeout=10)
        for symbol in ("call_hos_cpu_relax", "call_yield_processor"):
            assembly = subprocess.check_output(
                ["llvm-objdump", f"--disassemble-symbols={symbol}", "--no-show-raw-insn", str(exe)],
                text=True, timeout=10,
            )
            if not re.search(rf"^\s*[0-9a-f]+:\s+{instruction}\b", assembly, re.MULTILINE):
                raise SystemExit(f"FAIL: {symbol} did not emit {instruction}\n{assembly}")
    print(f"PASS: hos_cpu_relax and YieldProcessor link, run and each emit {instruction}")


if __name__ == "__main__":
    main()
