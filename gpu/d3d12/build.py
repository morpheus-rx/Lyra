"""Builds longshot_d3d12.dll, the Direct3D 12 back end (docs/d3d12.md), with llvm-mingw: Windows only. Python's standard library
only. scripts/dev_build.py d3d12 runs it through the PC's job queue and checks the DLL's export.

    python -I gpu/d3d12/build.py --out DIR [--mingw DIR] [--jobs N]

--mingw: the llvm-mingw folder (default LONGSHOT_MINGW, which scripts/dev_build.py's environment sets). The objects go to
DIR/obj; one is compiled again when its source, a header it may include or this script is newer than it.
"""
import argparse
import concurrent.futures
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DLL = "longshot_d3d12.dll"
TARGET = ["--target=x86_64-w64-mingw32"]
# (Microsoft's D3D12 headers, third_party/directx-headers, before llvm-mingw's, which stop at ID3D12Device9; DXGI is llvm-mingw's)
DX_HEADERS = os.path.join(ROOT, "third_party", "directx-headers", "include")
FLAGS = TARGET + ["-isystem", os.path.join(DX_HEADERS, "directx"), "-isystem", DX_HEADERS,
                  "-fms-extensions", "-D_CRT_SECURE_NO_WARNINGS", "-std=c++20", "-O2", "-g0", "-DNDEBUG", "-DMKWVK_BUILDING",
                  "-Wall", "-Wno-missing-field-initializers", "-Wno-unused-function"]
# (its C++ runtime inside, as the Vulkan back end's: no DLLs of the toolchain beside the game)
LINK = TARGET + ["-fuse-ld=lld", "-static", "-shared"]
LIBS = ["-ld3d12", "-ldxgi", "-ldxguid", "-luser32", "-lole32"]


def sources():
    return sorted(os.path.join(HERE, f) for f in os.listdir(HERE) if f.endswith(".cpp"))


def headers():
    """What an object depends on besides its source: this folder's headers, and the seam's and the shared ones they include"""
    out = [os.path.join(HERE, f) for f in os.listdir(HERE) if f.endswith(".h")]
    out += [os.path.join(ROOT, "gpu", "vk", f) for f in ("vk_api.h", "vk_present_rect.h", "switches.h", "switches.def")]
    out += [os.path.join(ROOT, "gpu", "render", f) for f in ("rx_nvn.h", "nvn_api.h")]
    out += [os.path.join(d, f) for d, _, fs in os.walk(DX_HEADERS) for f in fs]
    return out + [os.path.abspath(__file__)]


def compile_one(cxx, src, obj):
    r = subprocess.run([cxx] + FLAGS + ["-c", src, "-o", obj], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return src, r.returncode, (r.stdout + r.stderr).strip()


def main():
    p = argparse.ArgumentParser(description="Builds longshot_d3d12.dll (docs/d3d12.md)")
    p.add_argument("--out", required=True, help="the folder for the DLL (its objects go to obj/ in it)")
    p.add_argument("--mingw", default=os.environ.get("LONGSHOT_MINGW", ""), help="the llvm-mingw folder")
    p.add_argument("--jobs", type=int, default=0)
    a = p.parse_args()
    if not a.mingw:
        sys.exit("build.py: no llvm-mingw: --mingw <folder>, or LONGSHOT_MINGW (python -I scripts/dev_build.py env)")
    cxx = os.path.join(a.mingw, "bin", "clang++.exe" if os.name == "nt" else "clang++")
    if not os.path.isfile(cxx):
        sys.exit("build.py: %s not found" % cxx)
    obj_dir = os.path.join(a.out, "obj")
    os.makedirs(obj_dir, exist_ok=True)
    newest_header = max(os.path.getmtime(h) for h in headers() if os.path.exists(h))
    jobs, objs = [], []
    for src in sources():
        obj = os.path.join(obj_dir, os.path.splitext(os.path.basename(src))[0] + ".o")
        objs.append(obj)
        if not os.path.exists(obj) or os.path.getmtime(obj) < max(os.path.getmtime(src), newest_header):
            jobs.append((src, obj))
    t = time.time()
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs or os.cpu_count() or 4) as pool:
        for src, rc, text in pool.map(lambda j: compile_one(cxx, *j), jobs):
            if text:
                print(text, flush=True)
            if rc:
                failed += 1
                print("build.py: %s did not compile" % os.path.relpath(src, ROOT), flush=True)
    if failed:
        return 1
    dll = os.path.join(a.out, DLL)
    r = subprocess.run([cxx] + LINK + ["-o", dll + ".new"] + objs + LIBS, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode:
        print((r.stdout + r.stderr).strip()[-4000:], flush=True)
        print("build.py: %s did not link" % DLL, flush=True)
        return 1
    os.replace(dll + ".new", dll)
    print("build.py: %s (%d KB): %d of %d files compiled in %.1f s" % (dll, os.path.getsize(dll) >> 10, len(jobs), len(objs),
                                                                     time.time() - t), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
