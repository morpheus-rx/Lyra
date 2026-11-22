"""Group barriers in the Direct3D 12 back end's native task and mesh stages (Profile::hlsl_mesh, gpu/d3d12/d3d_shader.cpp
native_profile) through the real SPIR-V back end, without game files or a GPU.

The B580 runs a task or mesh workgroup of OoT's 32 threads as two waves of 16, and a group barrier holds a wave until every
wave has reached one: a barrier one wave does not reach (it took another branch, or left at an early return) hangs the
native draw. tests/native_mesh_barriers_ir.cpp emits task and mesh stages with a barrier at the top level, after a branch
that closed, in a branch; the warp's barrier (a subgroup's) at the top level and in a branch; and a mesh stage's branch to
no target (zero outputs and an early return) in a branch, before the epilogue's barrier. Under the native profile:
- a barrier at the top level translates (after a closed branch too), with as many group barriers as the plain one;
- a barrier in a branch, the warp's in a branch and the early return before the epilogue fail the translation with
  "divergent control flow" (the compute fallback draws such a program);
- the warp's barrier at the top level is the workgroup's: SPIRV-Cross writes no HLSL for a subgroup's, and a wave of 16
  would order half the guest's warp.
Under the aliasing profile (the Vulkan back end's, the D3D12 fallback's) every one of them translates as before, the
warp's barrier a subgroup's. Every module translated passes spirv-val.

    python -I -B tests/test_d3d12_native_mesh_barriers.py --headers <SPIRV-Headers/include> [--spirv-val spirv-val] [--cxx g++] [--jobs N]
"""
import argparse
import concurrent.futures
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{spirv_headers}", "--spirv-val", "{spirv_val}"]
RUN_ALL_SKIP = {"windows": "builds the SPIR-V back end with POSIX compiler flags and needs spirv-val: checked on Linux"}

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"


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
    all_sources = [ROOT / "tests" / "native_mesh_barriers_ir.cpp", *sources]
    objs = [folder / ("%03d-%s.o" % (i, s.stem)) for i, s in enumerate(all_sources)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(lambda so: subprocess.run([args.cxx, *f, "-c", str(so[0]), "-o", str(so[1])],
                                                          capture_output=True, text=True), zip(all_sources, objs)))
    for source, result in zip(all_sources, results):
        if result.returncode:
            print(result.stdout, result.stderr, end="")
            return None, "%s does not compile" % source.name
    exe = folder / "native_mesh_barriers_ir.exe"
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
    with tempfile.TemporaryDirectory(prefix="native-mesh-barriers-") as tmp:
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
        count = 0
        for spv in sorted(modules.glob("*.spv")):
            count += 1
            val = subprocess.run([a.spirv_val, "--target-env", "spv1.6", "--uniform-buffer-standard-layout", str(spv)],
                                 capture_output=True, text=True)
            if val.returncode:
                fails.append("%s: spirv-val: %s" % (spv.name, (val.stdout + val.stderr).strip()[:400]))
    if fails:
        print("\n".join("FAIL: " + f for f in fails))
        sys.exit(1)
    print("PASS: %d modules spirv-val clean: under hlsl_mesh a group barrier only where every wave of the workgroup reaches "
          "it, the warp's the workgroup's; the aliasing profile as before" % count)


if __name__ == "__main__":
    main()
