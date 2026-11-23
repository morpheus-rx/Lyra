"""The Direct3D 12 back end lets go of nothing at the process's end (gpu/d3d12/d3d_internal.h's Ref, d3d_device.cpp's
DllMain).

Longshot leaves through ExitProcess (host/control.c game_quit, host/hos_relaunch.c hos_window_closed_exit). The back end's
globals hold DXGI and D3D12 objects in Refs (Device dev's factory, adapter and device, the buffers, the root signatures),
and their static destructors ran in the DLL's DLL_PROCESS_DETACH, after the other threads were ended: DXGI raised
exception 0x87a in a release there, and each Test Farm start that quit through the control bridge ended in a crash (exit
code 2170). Windows' DllMain rule: when the process ends (DLL_PROCESS_DETACH with lpvReserved not null) a DLL does no
clean-up; the process's end frees it all.

  1. A Ref going out of scope releases its object, as before.
  2. After DllMain's DLL_PROCESS_DETACH for a FreeLibrary (lpvReserved null), a Ref still releases.
  3. After DllMain's DLL_PROCESS_DETACH for the process's end (lpvReserved not null), a Ref's destructor releases nothing.
  4. reset() still releases there (only the destructors leave the object).

The Ref template and DllMain are cut from the sources and compiled with stand-ins for Windows' types. No game or GPU.

python -I -B tests/test_d3d12_exit_release.py [--cxx g++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
ROOT = Path(__file__).resolve().parents[1]

HEAD = r"""
#include <cstdio>
typedef int BOOL;
typedef unsigned long DWORD;
typedef void* LPVOID;
typedef void* HINSTANCE;
#define WINAPI
#define TRUE 1
#define DLL_PROCESS_DETACH 0
#define DLL_PROCESS_ATTACH 1
"""

TAIL = r"""
struct Fake {
    int released = 0;
    unsigned long Release() { return (unsigned long)++released; }
};
static int failures = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); failures++; } } while (0)
int main() {
    Fake f;
    { d3d::Ref<Fake> r; r.p = &f; }
    CHECK(f.released == 1);                                   /* 1. out of scope: released */
    DllMain(nullptr, DLL_PROCESS_ATTACH, nullptr);
    DllMain(nullptr, DLL_PROCESS_DETACH, nullptr);            /* FreeLibrary: not the process's end */
    { d3d::Ref<Fake> r; r.p = &f; }
    CHECK(f.released == 2);                                   /* 2. still released */
    int reserved = 1;
    DllMain(nullptr, DLL_PROCESS_DETACH, &reserved);          /* the process's end */
    { d3d::Ref<Fake> r; r.p = &f; }
    if (f.released != 2)
        std::printf("FAIL: a Ref's destructor released its object at the process's end (DXGI's exception 0x87a at quit)\n"),
            failures++;                                       /* 3. */
    const int before = f.released;
    { d3d::Ref<Fake> r; r.p = &f; r.reset(); CHECK(r.p == nullptr); }
    CHECK(f.released == before + 1);                          /* 4. reset still releases */
    if (failures) return 1;
    std::puts("PASS: Ref and DllMain at the process's end");
    return 0;
}
"""


def fixture():
    internal = (ROOT / "gpu" / "d3d12" / "d3d_internal.h").read_text(encoding="utf-8")
    device = (ROOT / "gpu" / "d3d12" / "d3d_device.cpp").read_text(encoding="utf-8")
    ref = "template <class T>\n" + block(internal, "struct Ref {", where="gpu/d3d12/d3d_internal.h") + ";\n"
    flag = re.search(r"^inline (?:std::atomic<bool>|bool) process_ending\b[^;]*;", internal, re.M)
    main_cut = 'extern "C" BOOL WINAPI DllMain(' in device
    notes = []
    if not flag:
        notes.append("d3d_internal.h has no process_ending")
    if not main_cut:
        notes.append("d3d_device.cpp has no DllMain")
    src = HEAD + "namespace d3d {\n" + (flag.group(0) if flag else "inline bool process_ending = false;") + "\n" + ref + "}\n"
    if main_cut:
        src += block(device, 'extern "C" BOOL WINAPI DllMain(', where="gpu/d3d12/d3d_device.cpp") + "\n"
    else:   # (the back end before the fix: the DLL takes no note of the process's end)
        src += 'extern "C" BOOL WINAPI DllMain(HINSTANCE, DWORD, LPVOID) { return TRUE; }\n'
    return src + TAIL, notes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default="g++")
    a = p.parse_args()
    src, notes = fixture()
    for n in notes:
        print("note: " + n)
    with tempfile.TemporaryDirectory(prefix="d3d12-exit-") as tmp:
        cpp, exe = Path(tmp) / "exit.cpp", Path(tmp) / "exit"
        cpp.write_text(src, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)], check=True)
        r = subprocess.run([str(exe)])
        if r.returncode:
            raise SystemExit("FAIL: the Direct3D 12 back end lets go of its objects at the process's end")
    print("PASS: the Direct3D 12 back end lets go of nothing at the process's end")


if __name__ == "__main__":
    main()
