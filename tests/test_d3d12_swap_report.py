"""The crash report's renderer when the Direct3D 12 back end runs under Vulkan's name (gpu/d3d12/d3d_api.cpp api_start).

A game of main has a host that knows no Direct3D 12 back end: it loads longshot_vk.dll and nothing else. A tester puts
longshot_d3d12.dll there in its place (the swap zip's use-d3d12.bat), so the host takes it for Vulkan and logs
"report: renderer Vulkan" before its start(). The crash report takes its renderer from the log's last
"report: renderer " line (builder/crates/crash/src/facts.rs), so a crash of the Direct3D 12 back end, in its start or
later, was reported as Vulkan's. The performance summary and the control bridge already name the back end itself
(perf_renderer, describe); this line is the host's.
  - api_start is cut out of the source and run here after the host's line, on stand-ins for what it starts (the
    swapchain, the replay, Intel XeSS, the shader preparation), the log, and the DLL's own file name;
  - loaded as longshot_vk.dll (any case): the report's renderer is Direct3D 12 when the swapchain is made, and stays so
    after the start, also a start that fails there;
  - loaded as longshot_d3d12.dll, by a host that knows this back end (host/rx_backend.c), which has said Direct3D 12
    already: the start adds no second line; a file only ending in longshot_vk.dll is not Vulkan's name either.

    python -I -B tests/test_d3d12_swap_report.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "gpu" / "d3d12" / "d3d_api.cpp"

HARNESS = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <cwctype>
#include <string>
#include <vector>

// ---- stand-ins for Windows' module calls, as api_start's helpers call them (no windows.h: the same on Linux)
typedef void* HMODULE;
typedef unsigned long DWORD;
typedef const wchar_t* LPCWSTR;
#define MAX_PATH 260
#define GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS 4
#define GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT 2
static const wchar_t* own_file = L"";   // (this DLL's file as the loader names it: the case's)
static int GetModuleHandleExW(DWORD, LPCWSTR, HMODULE* out) {
    *out = (HMODULE)&own_file;
    return 1;
}
static DWORD GetModuleFileNameW(HMODULE, wchar_t* path, DWORD size) {
    const size_t n = std::wcslen(own_file) < size ? std::wcslen(own_file) : size - 1;
    std::wmemcpy(path, own_file, n);
    path[n] = 0;
    return (DWORD)n;
}
static int stand_in_wcsicmp(const wchar_t* a, const wchar_t* b) {
    for (;; a++, b++) {
        const std::wint_t x = std::towlower(*a), y = std::towlower(*b);
        if (x != y || !x) return (int)x - (int)y;
    }
}
#undef _wcsicmp
#define _wcsicmp stand_in_wcsicmp
#undef _environ
#define _environ stand_in_environ
static char** stand_in_environ = nullptr;

// ---- the log, and the crash report's renderer: its last "report: renderer " line (builder/crates/crash/src/facts.rs)
static std::vector<std::string> lines;
static std::string report_now() {
    std::string r = "none";
    for (const std::string& l : lines)
        if (l.rfind("report: renderer ", 0) == 0) r = l.substr(17);
    return r;
}
static std::string at_swapchain = "not asked";   // (the report's renderer when the swapchain is made: a crash there)
static bool swapchain_made = true;

namespace mkwvk {
namespace switches {
template <class F> void report(char**, F) {}   // (the switches' lines: none here)
}  // namespace switches
}  // namespace mkwvk

namespace d3d {
void logf(const char* fmt, ...) {
    char b[400];
    va_list a;
    va_start(a, fmt);
    std::vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    lines.push_back(b);
}
static bool present_start(void*) {
    at_swapchain = report_now();
    return swapchain_made;
}
static void present_stop() {}
static void replay_start() {}
static void menu_window_known() {}
static void temporal_start() {}
static void prepare_start() {}
static struct { std::string name = "Test GPU"; } dev;
namespace {
@@HELPER@@
@@API_START@@
}  // namespace
}  // namespace d3d

// ---- one case a run: the DLL's file name, the host's line before start() (main's: Vulkan; this PR's: Direct3D 12),
// whether the swapchain is made. Prints what was logged, then the report's renderer at the swapchain and after
int main(int argc, char** argv) {
    if (argc != 4) return 2;
    static std::wstring file;
    for (const char* c = argv[1]; *c; c++) file += (wchar_t)(unsigned char)*c;
    own_file = file.c_str();
    swapchain_made = !std::strcmp(argv[3], "made");
    d3d::logf("report: renderer %s", argv[2]);   // (the host's, before start(): host/rx_backend.c rx_start)
    const int started = d3d::api_start(nullptr);
    for (const std::string& l : lines) std::printf("log: %s\n", l.c_str());
    std::printf("started=%d\nat_swapchain=%s\nafter=%s\nreport_lines=%d\n", started, at_swapchain.c_str(),
                report_now().c_str(), (int)std::count_if(lines.begin(), lines.end(), [](const std::string& l) {
                    return l.rfind("report: renderer ", 0) == 0;
                }));
    return 0;
}
"""

# (the DLL's file, the host's line, the swapchain; then what the report says at the swapchain and after it, and how many
# report lines the log has)
CASES = [
    ("main's host, the swap", "C:\\Games\\Longshot\\longshot_vk.dll", "Vulkan", "made",
     "Direct3D 12", "Direct3D 12", None),
    ("main's host, the swap, the name in capitals", "C:\\GAMES\\LONGSHOT\\LONGSHOT_VK.DLL", "Vulkan", "made",
     "Direct3D 12", "Direct3D 12", None),
    ("main's host, the swap, its swapchain not made", "C:\\Games\\Longshot\\longshot_vk.dll", "Vulkan", "not",
     "Direct3D 12", "Direct3D 12", None),
    ("this PR's host, RX_D3D12=1", "C:\\Games\\Longshot\\longshot_d3d12.dll", "Direct3D 12", "made",
     "Direct3D 12", "Direct3D 12", 1),
    ("a file only ending in longshot_vk.dll", "C:\\Games\\Longshot\\not_longshot_vk.dll", "Direct3D 12", "made",
     "Direct3D 12", "Direct3D 12", 1),
]


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = API.read_text(encoding="utf-8")
    code = HARNESS.replace("@@API_START@@", block(src, "int api_start(void* hwnd) {", where=API))
    # (the helper api_start asks for the DLL's file name, where the source has it: before the fix it asked nothing)
    helper = "bool loaded_as_vulkan() {"
    code = code.replace("@@HELPER@@", block(src, helper, where=API) if helper in src else "")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    fails = []
    with tempfile.TemporaryDirectory(prefix="d3d12-swap-report-") as temporary:
        folder = Path(temporary)
        (folder / "swap_report.cpp").write_text(code, encoding="utf-8")
        exe = folder / "swap_report.exe"
        r = subprocess.run([args.cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                            "-Wno-unused-parameter", str(folder / "swap_report.cpp"), "-o", str(exe)] + static,
                           creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=600)
        if r.returncode:
            print(r.stdout + r.stderr)
            print("FAIL: api_start does not build on the stand-ins")
            return 1
        for name, file, host, swapchain, want_at, want_after, want_lines in CASES:
            r = subprocess.run([str(exe), file, host, swapchain], creationflags=flags, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            out = dict(line.split("=", 1) for line in r.stdout.splitlines()
                       if not line.startswith("log: ") and "=" in line)
            got = (out.get("at_swapchain"), out.get("after"))
            ok = r.returncode == 0 and got == (want_at, want_after) and \
                out.get("started") == ("1" if swapchain == "made" else "0") and \
                (want_lines is None or out.get("report_lines") == str(want_lines))
            print("%s %s: the report says %s at the swapchain, %s after it; started %s, %s report lines" % (
                "ok  " if ok else "FAIL", name, got[0], got[1], out.get("started", "?"), out.get("report_lines", "?")))
            if not ok:
                fails.append(name)
                print("".join("    " + line + "\n" for line in r.stdout.splitlines() if line.startswith("log: ")),
                      end="")
    if fails:
        print("FAIL: under Vulkan's name the crash report names Vulkan for a crash of the Direct3D 12 back end, or "
              "under its own name the log says it twice: %s" % "; ".join(fails))
        return 1
    print("PASS: under Vulkan's name (the swap on a game of main) the Direct3D 12 back end's start says its renderer "
          "itself, before the swapchain; under its own name the host's line stays the only one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
