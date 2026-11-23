"""The Direct3D 12 back end's single storage buffers as one array, searched in loops (mma_layout.h storage_search_loop,
emit_spirv.h StorageArrayMode, docs/d3d12.md section 3.9), through the real SPIR-V back end, without game files or a GPU.

tests/storage_search_loop_ir.cpp emits compute stages with 49 global accesses under the D3D12 profile, the switch off and on:
- many (13 singles in two banks, then five tables): on, the singles are one array variable (ssbo_array) and the search over
  them adds loops the compiler is asked not to unroll; its SPIR-V is at least 15 % smaller; off, no array, as before;
- few (2 singles): on is off's SPIR-V byte for byte (StorageArrayMode false; its other rules are
  tests/test_d3d12_ssbo_array_registers.py's).
Every module passes spirv-val. What Mesa and the driver make of it is measured offline (section 3.9).

    python -I -B tests/test_d3d12_storage_search_loop.py --headers <SPIRV-Headers/include> [--spirv-val spirv-val] [--cxx g++] [--jobs N]
"""
import argparse
import concurrent.futures
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{spirv_headers}", "--spirv-val", "{spirv_val}"]
RUN_ALL_SKIP = {"windows": "builds the SPIR-V back end with POSIX compiler flags and needs spirv-val: checked on Linux"}

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"

OP_NAME, OP_LOOP_MERGE, DONT_UNROLL = 5, 246, 0x2


def words_of(path):
    data = path.read_bytes()
    return list(struct.unpack("<%dI" % (len(data) // 4), data))


def shape(words):
    """(names, loops the compiler is asked not to unroll) of a SPIR-V module"""
    names, loops, i = set(), 0, 5
    while i < len(words):
        n, op = words[i] >> 16, words[i] & 0xFFFF
        if n == 0:
            break
        if op == OP_NAME:
            raw = struct.pack("<%dI" % (n - 2), *words[i + 2:i + n])
            names.add(raw.split(b"\0", 1)[0].decode("utf-8", "replace"))
        elif op == OP_LOOP_MERGE and n >= 4 and words[i + 3] & DONT_UNROLL:
            loops += 1
        i += n
    return names, loops


def cxx_std(cxx):
    """-std=c++23 where the compiler has it, else -std=c++2b: gpu/vk/compat/common/assert.h needs C++23's static in a
    constexpr function (g++ 13 refuses it under -std=c++20)"""
    probe = "constexpr int f(int n){if(n<0){static int x=0;return ++x;}return n;} static_assert(f(1)==1);"
    for std in ("-std=c++23", "-std=c++2b"):
        if subprocess.run([cxx, std, "-x", "c++", "-fsyntax-only", "-"], input=probe, text=True, capture_output=True).returncode == 0:
            return std
    sys.exit("FAIL: %s has no C++23 mode: the recompiler needs one" % cxx)


def flags(args):
    out = [cxx_std(args.cxx), "-include", str(VK / "compat" / "longshot_env.h"), "-O1", "-w", "-D_CRT_SECURE_NO_WARNINGS",
           "-DVK_NO_PROTOTYPES", "-DMKWVK_INCLUDES=2", "-DNDEBUG"]
    for header in ("algorithm", "cstdio", "cstdlib", "cstring", "functional", "string", "vector"):
        out += ["-include", header]
    return out + ["-I" + str(p) for p in (VK, VK / "compat", ROOT / "gpu/compat", VK / "eden", ROOT / "gpu/third_party/suyu",
                                          VK / "sirit/include", VK / "sirit/src", args.headers)]


def build(args, folder):
    sources = sorted({p for d in ("eden/shader_recompiler/backend/spirv", "eden/shader_recompiler/frontend/ir",
                                  "eden/shader_recompiler/ir_opt", "sirit/src") for p in (VK / d).rglob("*.cpp")})
    f = flags(args)
    all_sources = [ROOT / "tests" / "storage_search_loop_ir.cpp", *sources]
    objs = [folder / ("%03d-%s.o" % (i, s.stem)) for i, s in enumerate(all_sources)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(lambda so: subprocess.run([args.cxx, *f, "-c", str(so[0]), "-o", str(so[1])],
                                                          capture_output=True, text=True), zip(all_sources, objs)))
    for source, result in zip(all_sources, results):
        if result.returncode:
            print(result.stdout, result.stderr, end="")
            return None, "%s does not compile" % source.name
    exe = folder / "storage_search_loop_ir.exe"
    linked = subprocess.run([args.cxx, *f, *map(str, objs), "-o", str(exe)], capture_output=True, text=True)
    if linked.returncode:
        print(linked.stdout, linked.stderr, end="")
        return None, "the fixture does not link"
    return exe, None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--headers", type=Path, required=True)
    p.add_argument("--spirv-val", default="spirv-val")
    p.add_argument("--cxx", default="g++")
    p.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    a = p.parse_args()
    fails = []
    with tempfile.TemporaryDirectory(prefix="storage-search-loop-") as tmp:
        tmp = Path(tmp)
        exe, why = build(a, tmp)
        if exe is None:
            sys.exit("FAIL: " + str(why))
        modules = tmp / "modules"
        modules.mkdir()
        r = subprocess.run([str(exe), str(modules)], capture_output=True, text=True)
        print(r.stdout.strip())
        if r.returncode:
            fails.append("the fixture (exit %d)%s" % (r.returncode, ": " + r.stderr.strip() if r.stderr.strip() else ""))
        spvs = {spv.stem: spv for spv in sorted(modules.glob("*.spv"))}
        for name, spv in spvs.items():
            val = subprocess.run([a.spirv_val, "--target-env", "spv1.6", "--uniform-buffer-standard-layout", str(spv)],
                                 capture_output=True, text=True)
            if val.returncode:
                fails.append("%s: spirv-val: %s" % (name, (val.stdout + val.stderr).strip()[:400]))
        if len(spvs) != 4:
            fails.append("%d modules, not 4" % len(spvs))
        else:
            off, on = words_of(spvs["many_off"]), words_of(spvs["many_on"])
            (off_names, off_loops), (on_names, on_loops) = shape(off), shape(on)
            if "ssbo_array" in off_names:
                fails.append("many, off: the singles are an array")
            if "ssbo_array" not in on_names:
                fails.append("many, on: the singles are not one array")
            if on_loops <= off_loops:
                fails.append("many, on: %d loops not unrolled, off %d: the singles' search is not a loop" % (on_loops, off_loops))
            if len(on) > len(off) * 0.85:
                fails.append("many, on: %d words of SPIR-V against %d off, less than 15 %% smaller" % (len(on), len(off)))
            if spvs["few_on"].read_bytes() != spvs["few_off"].read_bytes():
                fails.append("few: on is not off's SPIR-V (StorageArrayMode must be false)")
            print("many: %d words off, %d on; loops not unrolled %d off, %d on" % (len(off), len(on), off_loops, on_loops))
    if fails:
        print("\n".join("FAIL: " + f for f in fails))
        sys.exit(1)
    print("PASS: 4 modules spirv-val clean; with 13 singles the search over them is one array in loops, smaller; with 2 "
          "the SPIR-V is as before")


if __name__ == "__main__":
    main()
