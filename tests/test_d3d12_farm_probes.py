"""What the Test Farm's probes read, written by the Direct3D 12 back end as the Vulkan back end writes it (docs/d3d12.md
section 2): RX_VK_FRAME_LOG's CSV (gpu/d3d12/d3d_present.cpp frame_log_present, as gpu/vk/vk_replay.cpp's) and the
'vk: VRAM: <used> MB used of <allowed> MB allowed' line (as gpu/vk/vk_texture.cpp's), and HOS_D3D12=1 starting it where
RX_D3D12 is unset (host/rx_backend.c rx_start), since the farm's scenarios set only RX_VK_, HOS_ and LONGSHOT_ names.

Cut out of the sources and run: the D3D12 frame log, with RX_VK_FRAME_LOG set, writes the Vulkan one's header and a line a
present (frame, seconds, ms), and nothing without it. Read from the sources: the D3D12 VRAM line begins with the Vulkan
line's words up to 'MB allowed', with the same numbers in that order; rx_start reads HOS_D3D12 only when RX_D3D12 is unset.

    python -I -B tests/test_d3d12_farm_probes.py [--cxx clang++]
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"
VK_REPLAY = ROOT / "gpu" / "vk" / "vk_replay.cpp"
VK_TEXTURE = ROOT / "gpu" / "vk" / "vk_texture.cpp"
BACKEND = ROOT / "host" / "rx_backend.c"

PROGRAM = r'''
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <thread>
%(log)s
int main() {
    for (int i = 0; i < 3; i++) {
        frame_log_present();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return 0;
}
'''

HEADER = re.compile(r'std::fputs\("([^"]+)\\n", fl\)')


def frame_log(cxx, tmp, env_value):
    cpp = Path(tmp) / "log.cpp"
    cpp.write_text(PROGRAM % {"log": block(PRESENT.read_text(encoding="utf-8"), "void frame_log_present() {", where=PRESENT)},
                   encoding="utf-8")
    exe = Path(tmp) / ("log.exe" if sys.platform == "win32" else "log")
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    subprocess.run(cmd, check=True)
    env = {k: v for k, v in os.environ.items() if k != "RX_VK_FRAME_LOG"}
    if env_value:
        env["RX_VK_FRAME_LOG"] = env_value
    subprocess.run([str(exe)], check=True, env=env, cwd=tmp)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    problems = []
    present, vk_replay = PRESENT.read_text(encoding="utf-8"), VK_REPLAY.read_text(encoding="utf-8")
    vk_header = HEADER.search(block(vk_replay, "void frame_log_present() {", where=VK_REPLAY)).group(1)
    with tempfile.TemporaryDirectory(prefix="d3d12-farm-probes-") as tmp:
        out = Path(tmp) / "frames.csv"
        frame_log(args.cxx, tmp, str(out))
        rows = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
        if not rows or rows[0] != vk_header:
            problems.append("the frame log's header is %r, not the Vulkan back end's %r" % (rows[:1], vk_header))
        if len(rows) != 4 or not all(re.fullmatch(r"%d,\d+\.\d{4},\d+\.\d{3}" % i, r) for i, r in enumerate(rows[1:])):
            problems.append("the frame log's lines are not frame,seconds,ms a present: %r" % rows[1:])
        elif not 3.0 <= float(rows[2].split(",")[2]) < 1000.0:
            problems.append("the frame log's second frame time is %s ms, not the 5 ms slept" % rows[2].split(",")[2])
        before = set(os.listdir(tmp))
        frame_log(args.cxx, tmp, "")
        if set(os.listdir(tmp)) - before - {"log.cpp", "log.exe", "log"}:
            problems.append("the frame log writes a file without RX_VK_FRAME_LOG")
    # (the VRAM line: the Vulkan one's words to 'MB allowed', the used and allowed MB in that order)
    vk_line = re.search(r'logf\("(vk: VRAM: %llu MB used of %llu MB allowed)', VK_TEXTURE.read_text(encoding="utf-8"))
    d3d_line = re.search(r'logf\("(vk: VRAM: [^"]*)",\s*\(unsigned long long\)\(local\.CurrentUsage >> 20\),\s*'
                         r'\(unsigned long long\)\(local\.Budget >> 20\)\)', present)
    if not vk_line:
        problems.append("the Vulkan back end's VRAM line is not 'vk: VRAM: %llu MB used of %llu MB allowed' any more")
    elif not d3d_line or not d3d_line.group(1).startswith(vk_line.group(1)):
        problems.append("the D3D12 back end logs no 'vk: VRAM: <used> MB used of <budget> MB allowed' line")
    # (HOS_D3D12: read only when RX_D3D12 is unset)
    start = block(BACKEND.read_text(encoding="utf-8"), "int rx_start(void *hwnd) {", where=BACKEND)
    if 'const char *d3d12 = getenv("RX_D3D12");\n    if (!d3d12) d3d12 = getenv("HOS_D3D12");' not in start:
        problems.append("rx_start does not take HOS_D3D12=1 where RX_D3D12 is unset")
    find(start, 'load_vulkan("longshot_d3d12.dll")', where=BACKEND)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: the frame log, the VRAM line and HOS_D3D12 as the Test Farm reads them")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
