"""The host's start of the Direct3D 12 back end (host/rx_backend.c rx_start and load_vulkan, RX_D3D12=1): the crash
report's renderer is Direct3D 12 while that back end's start() runs, and a Direct3D 12 back end that does not load or
start is logged without "nothing is drawn", since Vulkan starts instead and draws.

The crash report takes its renderer from the log's last "report: renderer " line (builder/crates/crash/src/facts.rs).
Vulkan's line comes before its start(), which prepares the shaders: a crash in there is reported as Vulkan's. Direct3D
12's came only after its start() returned, so a crash in that start (the swapchain made, Intel XeSS and the shader
preparation started) left a report with no renderer. And load_vulkan's failure lines all ended in "nothing is drawn",
also for longshot_d3d12.dll, after which Vulkan starts and draws: the log said both.
  - load_vulkan and rx_start are cut out of the source and run here on stand-ins for the loader (LoadLibraryA,
    GetProcAddress), each back end's mkwvk_init and start, and the log;
  - RX_D3D12=1 and Direct3D 12 starting: its start() runs with the report's renderer Direct3D 12, which it stays;
  - its start() failing: Vulkan's start() runs with the report's renderer Vulkan, which it stays;
  - longshot_d3d12.dll missing, without mkwvk_init, its mkwvk_init giving nothing (no Mesa spirv_to_dxil.dll, a host of
    another interface) or a table of another interface: Vulkan starts, the log says Vulkan instead, and no line says
    nothing is drawn;
  - RX_D3D12 unset or 0: longshot_d3d12.dll is not asked for, and Vulkan's own failures still say nothing is drawn.

    python -I -B tests/test_d3d12_host_report.py [--cc gcc]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cc", "{cc}"]

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "host" / "rx_backend.c"

HARNESS = r"""
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---- stand-ins for Windows' loader and the host's, as load_vulkan and rx_start call them */
#ifndef _WIN32
#define _WIN32 1   /* (the Direct3D 12 attempt is Windows' only: on these stand-ins it runs anywhere) */
#endif
typedef void *HMODULE;
typedef unsigned long DWORD;
typedef void (*FARPROC)(void);
#define MAX_PATH 260

typedef struct MkwVkHost { int unused; } MkwVkHost;
typedef struct MkwVkRenderer { unsigned version; int (*start)(void *); } MkwVkRenderer;
typedef const MkwVkRenderer *(*mkwvk_init_fn)(const MkwVkHost *host);
#define MKWVK_API_VERSION 48

static char lines[64][300];
static int n_lines;
static void hos_log(const char *fmt, ...) {
    if (n_lines >= 64) return;
    va_list a;
    va_start(a, fmt);
    vsnprintf(lines[n_lines++], sizeof lines[0], fmt, a);
    va_end(a);
}
/* (the crash report's renderer as builder/crates/crash/src/facts.rs takes it: the last "report: renderer " line) */
static const char *report_now(void) {
    for (int i = n_lines; i-- > 0;)
        if (!strncmp(lines[i], "report: renderer ", 17)) return lines[i] + 17;
    return "(none)";
}
static const char *logged(const char *text) {
    for (int i = 0; i < n_lines; i++)
        if (strstr(lines[i], text)) return lines[i];
    return NULL;
}

/* (each back end's DLL: there, with mkwvk_init, which gives its table, of this interface, whose start() works) */
struct Dll { int there, has_init, init_gives, same_version, start_works, asked, started; char report_at_start[64]; };
static struct Dll d3d12_dll, vk_dll;
static int start_of(struct Dll *d) {
    snprintf(d->report_at_start, sizeof d->report_at_start, "%s", report_now());
    d->started++;
    return d->start_works;
}
static int d3d12_start(void *w) { (void)w; return start_of(&d3d12_dll); }
static int vk_start(void *w) { (void)w; return start_of(&vk_dll); }
static MkwVkRenderer d3d12_table = {MKWVK_API_VERSION, d3d12_start}, vk_table = {MKWVK_API_VERSION, vk_start};
static const MkwVkRenderer *init_of(const struct Dll *d, MkwVkRenderer *t) {
    t->version = d->same_version ? MKWVK_API_VERSION : MKWVK_API_VERSION - 1;
    return d->init_gives ? t : NULL;
}
static const MkwVkRenderer *d3d12_init(const MkwVkHost *h) { (void)h; return init_of(&d3d12_dll, &d3d12_table); }
static const MkwVkRenderer *vk_init(const MkwVkHost *h) { (void)h; return init_of(&vk_dll, &vk_table); }

static DWORD GetModuleFileNameA(void *m, char *out, DWORD n) {
    (void)m;
    snprintf(out, n, "C:\\Games\\Longshot\\longshot.exe");
    return (DWORD)strlen(out);
}
static struct Dll *dll_named(const char *path) {
    const char *name = strrchr(path, '\\') ? strrchr(path, '\\') + 1 : path;
    return !strcmp(name, "longshot_d3d12.dll") ? &d3d12_dll : !strcmp(name, "longshot_vk.dll") ? &vk_dll : NULL;
}
static HMODULE LoadLibraryA(const char *path) {
    struct Dll *d = dll_named(path);
    if (d) d->asked++;
    return d && d->there ? (HMODULE)d : NULL;
}
static DWORD GetLastError(void) { return 126; }   /* (ERROR_MOD_NOT_FOUND) */
static FARPROC GetProcAddress(HMODULE m, const char *name) {
    const struct Dll *d = (const struct Dll *)m;
    if (strcmp(name, "mkwvk_init") || !d->has_init) return NULL;
    return d == &d3d12_dll ? (FARPROC)d3d12_init : (FARPROC)vk_init;
}

static const MkwVkHost vk_host;
static const MkwVkRenderer *vk;
static HMODULE vk_module;
static void flush_early(void) {}
static int wgr_started;
static int wgr_start(void *w) { (void)w; wgr_started++; return 0; }
static const char *rx_d3d12;   /* (RX_D3D12's value; NULL: unset) */
static char *getenv_stand_in(const char *name) { return !strcmp(name, "RX_D3D12") ? (char *)rx_d3d12 : NULL; }
#define getenv getenv_stand_in

/* ---- the cuts */
@@LOAD_VULKAN@@
@@RX_START@@

/* ---- each case from a fresh state */
static int failures;
static const char *what;
#define CHECK(c, ...) do { if (!(c)) { printf("FAIL: %s: ", what); printf(__VA_ARGS__); printf("\n"); failures++; } } while (0)
static int window;

static void fresh(const char *name, const char *env) {
    what = name, rx_d3d12 = env;
    n_lines = 0, vk = NULL, vk_module = NULL, wgr_started = 0;
    const struct Dll works = {1, 1, 1, 1, 1, 0, 0, ""};
    d3d12_dll = works, vk_dll = works;
}
static void show(int failed_before) {
    if (failures == failed_before) return;
    for (int i = 0; i < n_lines; i++) printf("    | %s\n", lines[i]);
}

/* RX_D3D12=1, and the Direct3D 12 back end does not load or start: Vulkan starts and draws, and the log says so */
static void vulkan_instead(void) {
    const int ok = rx_start(&window);
    CHECK(ok == 1 && vk == &vk_table, "rx_start returned %d, %s", ok, vk == &vk_table ? "Vulkan started" : "not Vulkan");
    const char *nothing = logged("nothing is drawn");
    CHECK(!nothing, "the log says nothing is drawn, and Vulkan draws: \"%s\"", nothing ? nothing : "");
    CHECK(logged("the Direct3D 12 back end did not start: Vulkan instead") != NULL, "the log does not say Vulkan instead");
    CHECK(!strcmp(vk_dll.report_at_start, "Vulkan"), "the crash report's renderer while Vulkan's start() runs: %s",
          vk_dll.report_at_start);
    CHECK(!strcmp(report_now(), "Vulkan"), "the crash report's renderer after the start: %s, not Vulkan", report_now());
}

int main(void) {
    int before = failures;
    fresh("RX_D3D12=1, Direct3D 12 starts", "1");
    int ok = rx_start(&window);
    CHECK(ok == 1 && vk == &d3d12_table, "rx_start returned %d, %s", ok, vk == &d3d12_table ? "Direct3D 12" : "not Direct3D 12");
    CHECK(!strcmp(d3d12_dll.report_at_start, "Direct3D 12"),
          "the crash report's renderer while its start() runs (the swapchain, Intel XeSS, the preparation): %s, "
          "not Direct3D 12", d3d12_dll.report_at_start);
    CHECK(!strcmp(report_now(), "Direct3D 12"), "the crash report's renderer after the start: %s, not Direct3D 12",
          report_now());
    CHECK(!vk_dll.asked, "longshot_vk.dll was loaded too");
    show(before);

    before = failures;
    fresh("RX_D3D12=1, its start() fails", "1"), d3d12_dll.start_works = 0;
    vulkan_instead();
    CHECK(!strcmp(d3d12_dll.report_at_start, "Direct3D 12"),
          "the crash report's renderer while its start() runs: %s, not Direct3D 12", d3d12_dll.report_at_start);
    show(before);

    struct { const char *name; int *off; } fails[] = {
        {"RX_D3D12=1, no longshot_d3d12.dll", &d3d12_dll.there},
        {"RX_D3D12=1, longshot_d3d12.dll without mkwvk_init", &d3d12_dll.has_init},
        {"RX_D3D12=1, its mkwvk_init gives nothing (no spirv_to_dxil.dll, a host of another interface)", &d3d12_dll.init_gives},
        {"RX_D3D12=1, its table of another interface", &d3d12_dll.same_version},
    };
    for (size_t i = 0; i < sizeof fails / sizeof fails[0]; i++) {
        before = failures;
        fresh(fails[i].name, "1"), *fails[i].off = 0;
        vulkan_instead();
        CHECK(!d3d12_dll.started, "its start() ran");
        show(before);
    }

    /* (Vulkan alone: Direct3D 12 is the player's choice only; Vulkan's own failures still say nothing is drawn) */
    static const char *const off[] = {NULL, "0"};
    for (int i = 0; i < 2; i++) {
        before = failures;
        fresh(i ? "RX_D3D12=0" : "RX_D3D12 unset", off[i]);
        ok = rx_start(&window);
        CHECK(ok == 1 && vk == &vk_table, "rx_start returned %d, %s", ok, vk == &vk_table ? "Vulkan started" : "not Vulkan");
        CHECK(!d3d12_dll.asked, "longshot_d3d12.dll was loaded");
        CHECK(!strcmp(vk_dll.report_at_start, "Vulkan"), "the crash report's renderer while Vulkan's start() runs: %s",
              vk_dll.report_at_start);
        show(before);
    }
    before = failures;
    fresh("no longshot_vk.dll", NULL), vk_dll.there = 0;
    ok = rx_start(&window);
    CHECK(ok == 0 && wgr_started == 1, "rx_start returned %d, the last resort asked %d times", ok, wgr_started);
    CHECK(logged("longshot_vk.dll did not load (126): nothing is drawn") != NULL, "the log does not say nothing is drawn");
    show(before);
    before = failures;
    fresh("Vulkan's mkwvk_init gives nothing", NULL), vk_dll.init_gives = 0;
    rx_start(&window);
    CHECK(logged("rx: mkwvk_init returned NULL: nothing is drawn") != NULL, "the log does not say nothing is drawn");
    show(before);
    before = failures;
    fresh("Vulkan's table of another interface", NULL), vk_dll.same_version = 0;
    rx_start(&window);
    CHECK(logged("rx: mkwvk_init version mismatch (47 vs 48): nothing is drawn") != NULL,
          "the log does not say nothing is drawn");
    show(before);

    printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cc", default=os.environ.get("CC", "cc"))
    args = p.parse_args()
    rx = BACKEND.read_text(encoding="utf-8")
    code = HARNESS.replace("@@LOAD_VULKAN@@", block(rx, "static const MkwVkRenderer *load_vulkan(const char *dll) {",
                                                    where=BACKEND))
    code = code.replace("@@RX_START@@", block(rx, "int rx_start(void *hwnd) {", where=BACKEND))
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-host-report-") as temporary:
        folder = Path(temporary)
        (folder / "host_report.c").write_text(code, encoding="utf-8")
        exe = folder / "host_report.exe"
        r = subprocess.run([args.cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                            "-Wno-unused-parameter", str(folder / "host_report.c"), "-o", str(exe)],
                           creationflags=flags, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=600)
        if r.returncode:
            print(r.stdout + r.stderr)
            print("FAIL: load_vulkan and rx_start do not build on the stand-ins")
            return 1
        r = subprocess.run([str(exe)], creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
        print(r.stdout, end="")
        if r.returncode:
            print("FAIL: the crash report's renderer during a back end's start, or the log of a Direct3D 12 back end "
                  "that did not start")
            return 1
    print("PASS: the crash report names Direct3D 12 during its start, and a Direct3D 12 back end that did not start "
          "leaves Vulkan drawing, as the log says")
    return 0


if __name__ == "__main__":
    sys.exit(main())
