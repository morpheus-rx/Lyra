"""Builds dxbench.exe (SPIRV-Cross's HLSL back end compiled in) with llvm-mingw, one compiler at a time.

    python -I build.py <llvm-mingw dir> <SPIRV-Cross dir> <mesa header dir> <out dir>
"""
import os
import subprocess
import sys
import time

SPVC = ["spirv_cross.cpp", "spirv_parser.cpp", "spirv_cross_parsed_ir.cpp", "spirv_cfg.cpp", "spirv_glsl.cpp", "spirv_hlsl.cpp"]


def main():
    llvm, spvc, mesa_hdr, out = sys.argv[1:5]
    here = os.path.dirname(os.path.abspath(__file__))
    cxx = os.path.join(llvm, "bin", "x86_64-w64-mingw32-clang++.exe")
    if not os.path.exists(cxx):
        cxx = os.path.join(llvm, "bin", "clang++.exe")
    os.makedirs(out, exist_ok=True)
    flags = ["-std=c++17", "-O2", "-DNDEBUG", "-I" + spvc, "-I" + mesa_hdr]
    objs = []
    t_all = time.monotonic()
    for src in SPVC + ["dxbench.cpp"]:
        path = os.path.join(spvc, src) if src in SPVC else os.path.join(here, src)
        obj = os.path.join(out, src.replace(".cpp", ".o"))
        objs.append(obj)
        if os.path.exists(obj) and os.path.getmtime(obj) > os.path.getmtime(path):
            continue
        t = time.monotonic()
        r = subprocess.run([cxx] + flags + ["-c", path, "-o", obj])
        print("%s: %.1f s" % (src, time.monotonic() - t), flush=True)
        if r.returncode:
            sys.exit(r.returncode)
    exe = os.path.join(out, "dxbench.exe")
    r = subprocess.run([cxx, "-static", "-Wl,--stack,536870912", "-o", exe] + objs + ["-ld3d12", "-ldxgi", "-ldxguid", "-lole32", "-luuid", "-lshell32"])
    if r.returncode:
        sys.exit(r.returncode)
    print("built %s in %.1f s" % (exe, time.monotonic() - t_all), flush=True)


if __name__ == "__main__":
    main()
