"""The Direct3D 12 back end's DLL names no folder of the PC that built it (gpu/d3d12/build.py).

The translator's checks (Eden's and suyu's asserts) keep __FILE__, which the compiler writes as the path it was given: a
DLL built in C:\\Users\\<name>\\... carried that folder, the user's name in it, into every copy given to a tester.
longshot-builder writes its own builds' sources relative to their folder (-ffile-prefix-map); build.py now does the same
for every object it compiles.
  - every compile flag set of build.py (each *_flags function, and TARGET, which the fonts' and the version's compiles
    start from) maps the checkout's folder;
  - with clang (the build's compiler), a source in the checkout compiled with Dear ImGui's flags (imgui_flags: no headers
    needed) keeps its path relative to the checkout, and the checkout's folder is nowhere in the object.

    python -I -B tests/test_d3d12_build_paths.py [--cxx clang++]
"""
import argparse
import importlib.util
import inspect
import os
from pathlib import Path
import subprocess
import sys
import tempfile

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("d3d12_build", ROOT / "gpu" / "d3d12" / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def maps_root(flags):
    """Whether flags write build.py's ROOT (the checkout's folder) as another in the objects"""
    for f in flags:
        if f.startswith(("-ffile-prefix-map=", "-fmacro-prefix-map=")):
            old = f.split("=", 1)[1].rsplit("=", 1)[0]
            if os.path.normcase(os.path.normpath(old)) == os.path.normcase(os.path.normpath(build.ROOT)):
                return True
    return False


def flag_sets():
    """{name: flags}: each of build.py's compile flag sets, its folders' arguments stand-ins"""
    out = {}
    for name in sorted(n for n in dir(build) if n.endswith("_flags") and callable(getattr(build, n))):
        fn = getattr(build, name)
        out[name] = fn(*[os.path.join(build.ROOT, "stand-in-" + p) for p in inspect.signature(fn).parameters])
    out["TARGET (the fonts' and the version's compiles)"] = list(build.TARGET)
    return out


def compiled(cxx, flags, fails):
    """The object of a source in the checkout that keeps __FILE__, compiled with flags; None when cxx is not clang"""
    probe = subprocess.run([cxx, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if probe.returncode or "clang" not in probe.stdout.lower():
        print("SKIP the compile: %s is not clang (the build's compiler; --target is clang's)" % cxx)
        return None
    with tempfile.TemporaryDirectory(prefix=".d3d12-build-paths-", dir=build.ROOT) as temporary:
        src = os.path.join(temporary, "where.cpp")
        with open(src, "w", encoding="utf-8") as f:
            f.write("extern const char* const where = __FILE__;\n")
        obj = os.path.join(temporary, "where.o")
        r = subprocess.run([cxx] + flags + ["-c", src, "-o", obj], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=300)
        if r.returncode:
            fails.append("the probe did not compile with imgui_flags: %s" % (r.stdout + r.stderr).strip()[-600:])
            return None
        with open(obj, "rb") as f:
            return f.read()


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cxx", default=os.environ.get("CXX", "clang++"))
    args = p.parse_args()
    fails = []
    sets = flag_sets()
    if len(sets) < 6:
        fails.append("build.py: %d compile flag sets found (%s); the check calls each *_flags function"
                     % (len(sets), ", ".join(sets)))
    for name, flags in sets.items():
        if not maps_root(flags):
            fails.append("%s: the checkout's folder is not mapped (-ffile-prefix-map=%s=.): the objects keep it in "
                         "__FILE__" % (name, build.ROOT))
    data = compiled(args.cxx, build.imgui_flags(), fails)
    if data is not None:
        for root in {build.ROOT, build.ROOT.replace("\\", "/"), build.ROOT.replace("\\", "\\\\")}:
            if root.encode("utf-8") in data:
                fails.append("the object of a source in the checkout keeps the checkout's folder: %s" % root)
        if b"where.cpp" not in data:
            fails.append("the object keeps no path of its source at all: the probe's __FILE__ is not in it")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        return 1
    print("PASS: every compile of build.py writes its source relative to the checkout: the DLL names no folder of this PC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
