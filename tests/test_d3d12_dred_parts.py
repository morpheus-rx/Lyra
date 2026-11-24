"""Which parts of DRED the Direct3D 12 back end turns on (gpu/d3d12/d3d_diag.cpp's DRED section: dred_settings, and the mark
a lost device leaves for the next start).

DRED's breadcrumbs (a write after each operation of each command list) cost the B580 0.8 ms of GPU a frame standing in the
market (10.7 against 9.9 ms, docs/d3d12-tools.md section 4); its page faults and the breadcrumbs' contexts cost nothing to
be seen. So a run tracks the page faults alone, and the run after a lost device everything, once:

  1. RX_D3D12_DRED unset, no mark: page faults on, breadcrumbs and their contexts off.
  2. Unset, the mark in cache/: all three on, and the mark gone (the run after that is back to 1).
  3. RX_D3D12_DRED=1: all three on, a mark or not.
  4. RX_D3D12_DRED=0: DRED's settings left alone (nothing forced).
  5. A lost device (dred_mark_lost) leaves the mark; with RX_D3D12_DRED=0 it leaves none.

The section is cut from the source and compiled with stand-ins for D3D12's settings interfaces and the game folder's
cache/ (a temporary folder); each case runs the program alone (the switch is read once). No game or GPU.

python -I -B tests/test_d3d12_dred_parts.py [--cxx g++]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "gpu" / "d3d12" / "d3d_diag.cpp"
START = "// ---------------------------------------------------------------- DRED"
END = "const char* op_name("
MARK = "d3d12_device_lost.mark"

HEAD = r"""
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
typedef long HRESULT;
#define SUCCEEDED(h) ((HRESULT)(h) >= 0)
#define E_NOINTERFACE ((HRESULT)0x80004002L)
#define IID_PPV_ARGS(pp) pp
enum D3D12_DRED_ENABLEMENT { D3D12_DRED_ENABLEMENT_SYSTEM_CONTROLLED = 0, D3D12_DRED_ENABLEMENT_FORCED_OFF = 1,
                             D3D12_DRED_ENABLEMENT_FORCED_ON = 2 };
static int crumbs = -1, contexts = -1, faults = -1;   // (what was set; -1: never)
struct ID3D12DeviceRemovedExtendedDataSettings {
    void SetAutoBreadcrumbsEnablement(D3D12_DRED_ENABLEMENT e) { crumbs = e; }
    void SetPageFaultEnablement(D3D12_DRED_ENABLEMENT e) { faults = e; }
    void SetWatsonDumpEnablement(D3D12_DRED_ENABLEMENT) {}
};
struct ID3D12DeviceRemovedExtendedDataSettings1 : ID3D12DeviceRemovedExtendedDataSettings {
    void SetBreadcrumbContextEnablement(D3D12_DRED_ENABLEMENT e) { contexts = e; }
};
static ID3D12DeviceRemovedExtendedDataSettings1 the_settings;
template <class T> HRESULT D3D12GetDebugInterface(T** out) { *out = &the_settings; return 0; }
namespace mkwvk {
inline std::string cache_path(const char* name) { return std::string(getenv("TEST_CACHE")) + "/" + name; }
}
namespace d3d {
template <class T> struct Ref {
    T* p = nullptr;
    T** put() { return &p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
void logf(const char* f, ...) {
    va_list a;
    va_start(a, f);
    std::vprintf(f, a);
    va_end(a);
    std::puts("");
}
"""

TAIL = r"""
}  // namespace d3d
int main(int argc, char** argv) {
    if (argc > 1 && !strcmp(argv[1], "mark")) {
        d3d::dred_mark_lost();
        return 0;
    }
    d3d::dred_settings();
    const auto on = [](int e) { return e == D3D12_DRED_ENABLEMENT_FORCED_ON ? 1 : e == -1 ? -1 : 0; };
    std::printf("RESULT crumbs=%d contexts=%d faults=%d\n", on(crumbs), on(contexts), on(faults));
    return 0;
}
"""


def fixture():
    s = SRC.read_text(encoding="utf-8")
    a, b = s.find(START), s.find(END)
    if a < 0 or b < a:
        raise SystemExit("FAIL: gpu/d3d12/d3d_diag.cpp has no DRED section before op_name")
    section = s[a:b]
    notes = []
    if "void dred_mark_lost()" not in section:   # (the back end before the change: a lost device leaves no mark)
        notes.append("d3d_diag.cpp has no dred_mark_lost: a lost device leaves no mark")
        section += "\nvoid dred_mark_lost() {}\n"
    return HEAD + section + TAIL, notes


def run(exe, cache, env_value, *args):
    env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_DRED"}
    env["TEST_CACHE"] = str(cache)
    if env_value is not None:
        env["RX_D3D12_DRED"] = env_value
    r = subprocess.run([str(exe), *args], env=env, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"FAIL: the program ended with {r.returncode}: {r.stdout}{r.stderr}")
    for line in r.stdout.splitlines():
        if line.startswith("RESULT "):
            return dict(kv.split("=") for kv in line[7:].split())
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default="g++")
    a = p.parse_args()
    src, notes = fixture()
    for n in notes:
        print("note: " + n)
    failures = []

    def expect(what, got, want):
        if got != want:
            failures.append(f"{what}: got {got}, want {want}")

    with tempfile.TemporaryDirectory(prefix="d3d12-dred-") as tmp:
        tmp = Path(tmp)
        cpp, exe = tmp / "dred.cpp", tmp / "dred"
        cpp.write_text(src, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", str(cpp), "-o", str(exe)],
                       check=True)
        cache = tmp / "cache"
        cache.mkdir()
        mark = cache / MARK
        parts = {"crumbs": "0", "contexts": "0", "faults": "1"}
        every = {"crumbs": "1", "contexts": "1", "faults": "1"}
        expect("1. unset, no mark", run(exe, cache, None), parts)
        mark.write_bytes(b"")
        expect("2. unset, the mark", run(exe, cache, None), every)
        expect("2. the mark gone after that start", mark.exists(), False)
        expect("2. the start after it", run(exe, cache, None), parts)
        expect("3. =1", run(exe, cache, "1"), every)
        mark.write_bytes(b"")
        expect("3. =1 with the mark", run(exe, cache, "1"), every)
        mark.unlink(missing_ok=True)
        expect("4. =0", run(exe, cache, "0"), {"crumbs": "-1", "contexts": "-1", "faults": "-1"})
        run(exe, cache, None, "mark")
        expect("5. a lost device leaves the mark", mark.exists(), True)
        mark.unlink(missing_ok=True)
        run(exe, cache, "0", "mark")
        expect("5. =0: no mark", mark.exists(), False)
    if failures:
        for f in failures:
            print("FAIL: " + f)
        raise SystemExit("FAIL: DRED's parts are not the page faults alone by default, all after a lost device")
    print("PASS: DRED: the page faults by default, everything the run after a lost device, =1 all, =0 nothing")


if __name__ == "__main__":
    main()
