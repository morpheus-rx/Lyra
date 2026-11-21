"""The native NVN layer's array binds read nothing of the game's array before its count and its whole span are checked,
game-free, from host/nvn_native.c's own code (cut out with tests/srccut.py) over a guest window that ends where pages no
access is allowed to begin (a read past the window's end faults, as one past the real window can).

The entry points: BindTextures, BindImages, BindSeparateTextures, BindSeparateSamplers, their Deferred forms (handles,
8 bytes each, 0 to 32 of them) and BindVertexBuffers (buffer ranges, 16 bytes each, up to 16). The fixture runs the real
gw, P/PN, the command buffer allocator (cmd_alloc and cmd_reserve_rec over a stub pool of malloc'd blocks), rec,
bind_handles, bind_vbufs, HOS_NVN_WATCH_TEX's watch and the entry points; die is the fixture's (it returns to the case
with its line). One child process per entry and case, with HOS_NVN_WATCH_TEX set in the child's environment (unset;
for BindTextures(Deferred), which the watch reads first, also beef, a handle no bind names, so it reads every one):

  - edge: a full array (32 handles, 16 ranges) ending exactly at the window's end is recorded whole, no stop;
  - zero: a count of 0 records nothing, no stop;
  - past: a count of 2 whose second element lies past the window's end stops the game with the window's line before
    anything reads the array (on main each entry checked only the array's first byte, P(4)/P(3), and the record's copy,
    or the watch, read past the end: a fault, not the stop);
  - over: one more than the most there can be, the extra element past the window's end, stops the game before a read
    (on main the watch read the 33rd handle before bind_handles checked the count);
  - negative: a count of -1 stops the game.

python -I -B tests/test_nvn_bind_span.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
                                                                 else clang, gcc or cc on PATH)
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import between, block  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SWITCH = "HOS_NVN_WATCH_TEX"


def compiler(given):
    """--cc, else $CC, else the configured llvm-mingw's clang (LONGSHOT_MINGW, Windows: run_all.py sets it to the
    clone's folder), else clang, gcc or cc on PATH"""
    for c in (given, os.environ.get("CC")):
        if c:
            return shutil.which(c) or c
    mingw = os.environ.get("LONGSHOT_MINGW", "") if os.name == "nt" else ""
    if mingw and os.path.isfile(os.path.join(mingw, "bin", "clang.exe")):
        return os.path.join(mingw, "bin", "clang.exe")
    for n in ("clang", "gcc", "cc"):
        if shutil.which(n):
            return shutil.which(n)
    raise SystemExit("test_nvn_bind_span: no C compiler (pass --cc or set CC)")


FIXTURE = r'''#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
#include <signal.h>
#include <sys/mman.h>
#include <unistd.h>
#endif
#include "rx_nvn.h"

typedef struct { uint64_t x[32]; } Ctx;
typedef struct HosThread HosThread;

/* ---- the guest window: WINDOW bytes, then GUARD bytes no access is allowed to ---- */
#define WINDOW 0x40000ull
#define GUARD 0x40000ull
static uint8_t *A64_MEM;
#define GP(a) ((void *)(A64_MEM + (a)))
#define G64(a) (*(uint64_t *)GP(a))
#define HOS_SPACE_END WINDOW
@RANGE@
static const char *entry_name = "?", *case_name = "?";
#ifdef _WIN32
static LONG WINAPI fault(EXCEPTION_POINTERS *e) {
    if (e->ExceptionRecord->ExceptionCode != EXCEPTION_ACCESS_VIOLATION) return EXCEPTION_CONTINUE_SEARCH;
    const uintptr_t at = (uintptr_t)e->ExceptionRecord->ExceptionInformation[1];
    fprintf(stderr, "FAIL: %s, %s: read guest %#llx, past the window's end (%#llx), before any stop\n", entry_name,
            case_name, (unsigned long long)(at - (uintptr_t)A64_MEM), (unsigned long long)WINDOW);
    fflush(stderr);
    _exit(5);
}
#else
static void fault(int sig, siginfo_t *si, void *u) {
    (void)sig, (void)u;
    char b[256];
    const int n = snprintf(b, sizeof b, "FAIL: %s, %s: read guest %#llx, past the window's end (%#llx), before any stop\n",
                           entry_name, case_name, (unsigned long long)((uintptr_t)si->si_addr - (uintptr_t)A64_MEM),
                           (unsigned long long)WINDOW);
    if (write(2, b, (size_t)n) < 0) {}
    _exit(5);
}
#endif
static void window_open(void) {
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    A64_MEM = (uint8_t *)VirtualAlloc(NULL, WINDOW + GUARD, MEM_RESERVE, PAGE_NOACCESS);
    if (!A64_MEM || !VirtualAlloc(A64_MEM, WINDOW, MEM_COMMIT, PAGE_READWRITE)) exit(4);
    AddVectoredExceptionHandler(1, fault);
#else
    void *m = mmap(NULL, WINDOW + GUARD, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m == MAP_FAILED || mprotect(m, WINDOW, PROT_READ | PROT_WRITE)) exit(4);
    A64_MEM = (uint8_t *)m;
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = fault;
    sa.sa_flags = SA_SIGINFO;
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
#endif
}

/* ---- the stop: die's line kept, back to the case ---- */
static jmp_buf died;
static int dying;
static char died_line[512];
static void die(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(died_line, sizeof died_line, fmt, ap);
    va_end(ap);
    if (dying) longjmp(died, 1);
    fprintf(stderr, "FAIL: %s, %s: stopped outside a case: %s\n", entry_name, case_name, died_line);
    exit(3);
}
static void hos_log(const char *fmt, ...) { (void)fmt; }
static HosThread *hos_self(void) { return NULL; }   /* (no guest thread: the watch walks no frame) */
static void hos_thread_stack(HosThread *t, uint64_t *a, uint64_t *n) { (void)t; *a = 0, *n = 0; }
static int hos_mem_region(uint64_t a, uint64_t n) { (void)a, (void)n; return 0; }

/* ---- the allocator's lower level: a pool of malloc'd blocks ---- */
#define POOL_MAX 26
static volatile LONG64 seg_bytes, seg_count;
static int pool_off(void) { return 0; }
static unsigned pool_class(size_t n) { (void)n; return 0; }
static void *pool_get(size_t n, unsigned *cls, const char *what) {
    (void)what;
    *cls = 0;
    void *b = malloc(n);
    if (!b) exit(4);
    return b;
}
static void pool_put(void *b, unsigned cls) { (void)cls; free(b); }
@TYPES@
static cmd_rec host_rec;
static cmd_rec *cmd_host(nvn_cmd *o) { (void)o; return &host_rec; }
@NVN@

typedef void (*Entry)(Ctx *, void *);
static const struct { const char *name; Entry fn; int count_x, array_x, elem, max; } ENTRIES[] = {
    {"BindTextures", n_nvnCommandBufferBindTextures, 3, 4, 8, 32},
    {"BindImages", n_nvnCommandBufferBindImages, 3, 4, 8, 32},
    {"BindSeparateTextures", n_nvnCommandBufferBindSeparateTextures, 3, 4, 8, 32},
    {"BindSeparateSamplers", n_nvnCommandBufferBindSeparateSamplers, 3, 4, 8, 32},
    {"BindTexturesDeferred", n_nvnCommandBufferBindTexturesDeferred, 3, 4, 8, 32},
    {"BindImagesDeferred", n_nvnCommandBufferBindImagesDeferred, 3, 4, 8, 32},
    {"BindSeparateTexturesDeferred", n_nvnCommandBufferBindSeparateTexturesDeferred, 3, 4, 8, 32},
    {"BindSeparateSamplersDeferred", n_nvnCommandBufferBindSeparateSamplersDeferred, 3, 4, 8, 32},
    {"BindVertexBuffers", n_nvnCommandBufferBindVertexBuffers, 2, 3, 16, 16},
};
#define CMD_G 0x1000ull   /* (the command buffer object, in the window as the game's are) */

/* one bind: count elements at the guest address array; 1 if it stopped (died_line says why) */
static int bind_case(int e, int count, uint64_t array) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = CMD_G;
    c.x[ENTRIES[e].count_x] = (uint64_t)(int64_t)count;
    c.x[ENTRIES[e].array_x] = array;
    volatile int stopped = 0;
    died_line[0] = 0;
    dying = 1;
    if (setjmp(died)) stopped = 1;
    else ENTRIES[e].fn(&c, NULL);
    dying = 0;
    return stopped;
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    int e = -1;
    for (int i = 0; i < (int)(sizeof ENTRIES / sizeof ENTRIES[0]); i++) if (!strcmp(ENTRIES[i].name, argv[1])) e = i;
    if (e < 0) { fprintf(stderr, "unknown entry %s\n", argv[1]); return 2; }
    entry_name = argv[1], case_name = argv[2];
    window_open();
    memset(GP(CMD_G), 0, sizeof(nvn_cmd));
    const int elem = ENTRIES[e].elem, max = ENTRIES[e].max;
    for (uint64_t a = WINDOW - 0x1000; a < WINDOW; a += 8) G64(a) = 0x51DE000000000000ull | a;   /* (no watched handle) */
    const char *k = case_name;
    if (!strcmp(k, "edge") || !strcmp(k, "zero")) {
        const int n = k[0] == 'e' ? max : 0;
        const uint64_t array = WINDOW - (uint64_t)elem * (n ? n : 1);
        const uint8_t *cur0 = host_rec.cur;
        if (bind_case(e, n, array)) { fprintf(stderr, "FAIL: %s, %s: stopped: %s\n", entry_name, k, died_line); return 1; }
        if (host_rec.cur == cur0 || (n && memcmp(host_rec.cur - (size_t)elem * n, GP(array), (size_t)elem * n))) {
            fprintf(stderr, "FAIL: %s, %s: the record does not end with the %d elements given\n", entry_name, k, n);
            return 1;
        }
        printf("PASS: %s, %s: %d elements ending at the window's end recorded, no stop\n", entry_name, k, n);
        return 0;
    }
    int n;
    uint64_t array;
    const char *want = "";
    if (!strcmp(k, "past")) n = 2, array = WINDOW - (uint64_t)elem, want = "outside the guest window";
    else if (!strcmp(k, "over")) n = max + 1, array = WINDOW - (uint64_t)elem * max;
    else if (!strcmp(k, "negative")) n = -1, array = WINDOW - 0x100;
    else { fprintf(stderr, "unknown case %s\n", k); return 2; }
    if (!bind_case(e, n, array)) { fprintf(stderr, "FAIL: %s, %s: a count of %d did not stop the game\n", entry_name, k, n); return 1; }
    if (!strstr(died_line, want)) {
        fprintf(stderr, "FAIL: %s, %s: stopped with \"%s\", not the window's line\n", entry_name, k, died_line);
        return 1;
    }
    printf("PASS: %s, %s: a count of %d at %#llx stopped before a read (%s)\n", entry_name, k, n,
           (unsigned long long)array, died_line);
    return 0;
}
'''

ENTRIES = ("BindTextures", "BindImages", "BindSeparateTextures", "BindSeparateSamplers", "BindTexturesDeferred",
           "BindImagesDeferred", "BindSeparateTexturesDeferred", "BindSeparateSamplersDeferred", "BindVertexBuffers")
WATCHED = ("BindTextures", "BindTexturesDeferred")   # (the entries that call HOS_NVN_WATCH_TEX's watch first)
CASES = ("edge", "zero", "past", "over", "negative")


def fixture_source():
    nvn = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    hos = (ROOT / "host" / "hos.h").read_text(encoding="utf-8")
    types = "\n".join((between(nvn, "#define OP_RESERVE", "\n"), between(nvn, "typedef struct { uint64_t owner;", "\n")))
    nvn_parts = [
        between(nvn, "#define NV(name)", "\n"),
        between(nvn, "#define NVN_OBJ_MIN", "\n"),
        block(nvn, "static void *gw(uint64_t a, uint64_t n) {"),
        between(nvn, "#define P(i) ", "#define BOOL(i)"),   # (P, PN, I, U32, U64)
        between(nvn, "#define CB(p) ", "\n"),
        block(nvn, "static void put_hdr("),
        block(nvn, "static void cmd_reserve_rec("),
        block(nvn, "static uint8_t *cmd_alloc("),
        block(nvn, "static void hw_fix("),
        block(nvn, "static void *rec(nvn_cmd *o, uint32_t op, size_t payload) {"),
        between(nvn, "#define REC(o, OP, T)", "\n"),
        between(nvn, "#define RECN(", "\n"),
        block(nvn, "static void bind_vbufs("),
        block(nvn, "NV(nvnCommandBufferBindVertexBuffers)"),
        between(nvn, "static void bind_handles(", "static void stencil("),   # (bind_handles, the watch, the entries)
    ]
    return (FIXTURE.replace("@RANGE@", block(hos, "static inline void *hos_guest_range(uint64_t a, uint64_t n) {"))
            .replace("@TYPES@", types).replace("@NVN@", "\n".join(nvn_parts)))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    failed = []
    with tempfile.TemporaryDirectory(prefix="nvn-bind-span-") as tmp:
        c = Path(tmp) / "fixture.c"
        exe = Path(tmp) / "fixture.exe"
        c.write_text(fixture_source(), encoding="utf-8")
        cmd = [cc, "-std=gnu11", "-O2", "-fno-strict-aliasing", "-Wall", "-Wextra", "-Wno-unused-function",
               "-Wno-unused-parameter", "-I", str(ROOT / "gpu" / "render")]
        if os.name != "nt":
            cmd += ["-I", str(ROOT / "host" / "posix"), "-pthread"]
        subprocess.run(cmd + [str(c), "-o", str(exe)], check=True)
        for entry in ENTRIES:
            for watch in (None, "beef") if entry in WATCHED else (None,):
                env = {k: v for k, v in os.environ.items() if k != SWITCH}
                if watch is not None:
                    env[SWITCH] = watch
                for case in CASES:
                    r = subprocess.run([str(exe), entry, case], env=env, capture_output=True, text=True, timeout=60)
                    tag = "%s %s%s" % (entry, case, "" if watch is None else " (%s=%s)" % (SWITCH, watch))
                    out = (r.stdout + r.stderr).strip()
                    if r.returncode:
                        failed.append(tag)
                        print("FAIL: %s: exit %d%s" % (tag, r.returncode, (": " + out) if out else ""))
                    else:
                        print(out + ("" if watch is None else " (%s=%s)" % (SWITCH, watch)))
    if failed:
        raise SystemExit("test_nvn_bind_span: FAILED %d: %s" % (len(failed), ", ".join(failed)))
    print("PASS: every array bind checks its count and its whole span before it reads the array")


if __name__ == "__main__":
    main()
