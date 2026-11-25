"""The Direct3D 12 back end does not start without Mesa's spirv_to_dxil.dll (gpu/d3d12/d3d_api.cpp mkwvk_init): it draws
nothing without its translator, so host/rx_backend.c must start Vulkan instead.

mkwvk_init started the back end whatever was beside it: the translator (d3d_shader.cpp mesa()) looked for spirv_to_dxil.dll
only at the first program, logged that nothing is drawn, and every draw was left out. The host kept the back end, so a game
folder with longshot_d3d12.dll and no spirv_to_dxil.dll beside it (a copy of the one file, an old folder) showed a black
picture with RX_D3D12=1 instead of Vulkan's.
  - mkwvk_init (and the look for the translator, translator_found, when the source has it) and widen (d3d_device.cpp) are
    cut out of the source and run here, with stand-ins for the device, the settings and the log, in a folder of their own
    each, on Windows' own DLL loader and two made-up spirv_to_dxil.dll, one with both calls the translator takes
    (spirv_to_dxil and spirv_to_dxil_free), one without spirv_to_dxil_free;
  - none anywhere, or one without spirv_to_dxil_free: mkwvk_init returns null before the device is made or the settings
    read, and the log says why; one beside the game, or where RX_D3D12_MESA names it (a folder or the DLL), and one beside
    when RX_D3D12_MESA names a folder without it: it returns the table, as before;
  - the look goes where the translator goes, in its order (mesa()'s tries), and asks for the calls the translator needs.
Windows only: the DLL loader and the back end are Windows'.

    python -I -B tests/test_d3d12_mesa_missing.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
RUN_ALL_SKIP = {"linux": "Windows' DLL loader: the Direct3D 12 back end is Windows' alone"}

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
API, DEVICE, SHADER = D3D12 / "d3d_api.cpp", D3D12 / "d3d_device.cpp", D3D12 / "d3d_shader.cpp"
FOUND, OWN = "bool translator_found() {", "std::wstring own_folder() {"

HARNESS = r"""
#include <windows.h>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#define MKWVK_API_VERSION 77
struct MkwVkHost { unsigned version; };
struct MkwVkRenderer { unsigned version; };
namespace d3d {
const MkwVkHost* host;
std::vector<std::string> logged;
void logf(const char* fmt, ...) {
    char b[600];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    logged.push_back(b);
}
int devices_made = 0, settings_read = 0;
struct Dev { std::string name = "a stand-in GPU"; } dev;
static bool device_create() { return ++devices_made, true; }
static void settings_load() { settings_read++; }
std::string description;
const MkwVkRenderer table = {MKWVK_API_VERSION};
@@WIDEN@@
namespace {
@@FOUND@@
}   // namespace
}   // namespace d3d
@@MKWVK_INIT@@

int main() {
    const MkwVkHost h{MKWVK_API_VERSION};
    const MkwVkRenderer* r = mkwvk_init(&h);
    printf("init %s devices %d settings %d\n", r ? "table" : "null", d3d::devices_made, d3d::settings_read);
    for (const std::string& line : d3d::logged) printf("log %s\n", line.c_str());
    return 0;
}
"""

# (a made-up spirv_to_dxil.dll: the calls only, never called here)
FAKE = r"""
extern "C" __declspec(dllexport) int spirv_to_dxil(void) { return 0; }
#ifdef WITH_FREE
extern "C" __declspec(dllexport) void spirv_to_dxil_free(void) {}
#endif
"""

# (what, the DLL beside the game: "full", "half" or None, RX_D3D12_MESA under the case's folder or None, and where the
# full one is put for it, whether the back end starts)
CASES = [
    ("none anywhere", None, None, None, False),
    ("one beside the game", "full", None, None, True),
    ("one without spirv_to_dxil_free beside the game", "half", None, None, False),
    ("RX_D3D12_MESA naming its folder", None, "mesa", "mesa/spirv_to_dxil.dll", True),
    ("RX_D3D12_MESA naming the DLL", None, "mesa/spirv_to_dxil-26.dll", "mesa/spirv_to_dxil-26.dll", True),
    ("RX_D3D12_MESA naming a folder without it, one beside the game", "full", "empty", None, True),
]


def run(command, **kw):
    r = subprocess.run(command, capture_output=True, text=True, timeout=600, **kw)
    return r.returncode, r.stdout + r.stderr


def same_places(fails):
    """The look goes where the translator goes, in its order, and asks for the calls the translator takes"""
    api = API.read_text(encoding="utf-8")
    if FOUND not in api:
        fails.append("d3d_api.cpp has no look for the translator (%s): mkwvk_init starts without it" % FOUND)
        return
    found = block(api, FOUND)
    mesa = block(SHADER.read_text(encoding="utf-8"), "const Mesa& mesa() {")
    places = re.findall(r"tries\.push_back\(([^;]*)\);", mesa)
    if re.findall(r"tries\.push_back\(([^;]*)\);", found) != places or 'getenv("RX_D3D12_MESA")' not in found:
        fails.append("translator_found looks in %s, the translator (mesa()) in %s, RX_D3D12_MESA first" %
                     (re.findall(r"tries\.push_back\(([^;]*)\);", found), places))
    needed = re.findall(r'r\.(?:convert|release) = \([^)]*\)\(void\*\)GetProcAddress\(h, "(\w+)"\)', mesa)
    if len(needed) != 2:
        fails.append("the translator's calls are not read from mesa(): %s" % needed)
    for name in needed:
        if 'GetProcAddress(h, "%s")' % name not in found:
            fails.append("translator_found does not ask for %s, which the translator takes" % name)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    fails = []
    same_places(fails)
    api = API.read_text(encoding="utf-8")
    code = HARNESS.replace("@@WIDEN@@", block(DEVICE.read_text(encoding="utf-8"), "std::wstring widen(const char* text) {"))
    code = code.replace("@@FOUND@@", block(api, OWN) + "\n" + block(api, FOUND) if FOUND in api else "")
    code = code.replace("@@MKWVK_INIT@@", block(api, "const MkwVkRenderer* mkwvk_init(const MkwVkHost* host) {"))
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    system = os.environ.get("SystemRoot", r"C:\Windows")
    with tempfile.TemporaryDirectory(prefix="d3d12-mesa-missing-") as temporary:
        folder = Path(temporary)
        (folder / "init.cpp").write_text(code, encoding="utf-8")
        (folder / "fake.cpp").write_text(FAKE, encoding="utf-8")
        exe = folder / "longshot.exe"
        rc, out = run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                       "-Wno-unused-parameter", "-Wno-format-security", str(folder / "init.cpp"), "-o", str(exe)] + static)
        if rc:
            print(out[:3000])
            print("FAIL: mkwvk_init does not build")
            return 1
        dlls = {}
        for kind, defines in (("full", ["-DWITH_FREE"]), ("half", [])):
            dlls[kind] = folder / ("%s.dll" % kind)
            rc, out = run([args.cxx, "-shared", "-O1"] + defines + [str(folder / "fake.cpp"), "-o", str(dlls[kind])] + static)
            if rc:
                print(out[:3000])
                print("FAIL: the made-up spirv_to_dxil.dll does not build")
                return 1
        for i, (what, beside, mesa_env, mesa_put, starts) in enumerate(CASES):
            case = folder / ("case%d" % i)
            (case / "empty").mkdir(parents=True)
            shutil.copy(exe, case / "longshot.exe")
            if beside:
                shutil.copy(dlls[beside], case / "spirv_to_dxil.dll")
            if mesa_put:
                (case / mesa_put).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(dlls["full"], case / mesa_put)
            env = {k: v for k, v in os.environ.items() if k.upper() not in ("RX_D3D12_MESA", "PATH")}
            env["PATH"] = os.pathsep.join([os.path.join(system, "System32"), system])   # (no other spirv_to_dxil.dll on it)
            if mesa_env:
                env["RX_D3D12_MESA"] = str(case / mesa_env)
            rc, out = run([str(case / "longshot.exe")], env=env, cwd=str(case))
            lines = out.splitlines()
            said = any("no spirv_to_dxil.dll" in ln and "does not start" in ln for ln in lines if ln.startswith("log "))
            if rc:
                fails.append("%s: the program stopped (%d): %s" % (what, rc, out[:400]))
            elif starts and (lines[:1] != ["init table devices 1 settings 1"] or said):
                fails.append("%s: the back end does not start as before: %s" % (what, lines[:3]))
            elif not starts and (lines[:1] != ["init null devices 0 settings 0"] or not said):
                fails.append("%s: mkwvk_init starts the back end, which draws nothing, or does not say why: %s" %
                             (what, lines[:3]))
    for f in fails:
        print("FAIL: " + f)
    if fails:
        print("FAIL: without Mesa's spirv_to_dxil.dll the Direct3D 12 back end starts and draws nothing: Vulkan does not "
              "start instead")
        return 1
    print("PASS: without a spirv_to_dxil.dll that has both calls (none, or one without spirv_to_dxil_free) mkwvk_init "
          "makes nothing and says why, so the host starts Vulkan; one beside the game or where RX_D3D12_MESA names it "
          "starts the back end; the look goes where the translator goes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
