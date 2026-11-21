"""The native NVN layer's array binds read nothing of the game's array before its count and its whole span are checked,
game-free, from host/nvn_native.c's own code (cut out with tests/srccut.py) over a guest window that ends where pages no
access is allowed to begin (a read past the window's end faults, as one past the real window can).

The entry points: BindTextures, BindImages, BindSeparateTextures, BindSeparateSamplers, their Deferred forms (handles,
8 bytes each, 0 to 32 of them), BindVertexBuffers (buffer ranges, 16 bytes each, first + count up to 16) and
BindVertexBuffer (one range from registers, its first checked the same way). The fixture runs the real gw, P/PN, the
command buffer allocator (cmd_alloc and cmd_reserve_rec over a stub pool of malloc'd blocks), rec, bind_handles,
bind_vbufs, HOS_NVN_WATCH_TEX's watch and the entry points; die is the fixture's (it returns to the case with its line),
and memcpy is checked for a null pointer (even for 0 bytes) before it copies. One child process per entry and case,
with HOS_NVN_WATCH_TEX set in the child's environment (unset; for BindTextures(Deferred), which the watch reads first,
also beef, a handle no bind names, so it reads every one):

  - edge: a full array (32 handles, 16 ranges; BindVertexBuffer: first 15) ending exactly at the window's end;
  - zero: a count of 0 at an address in the window (BindVertexBuffers: first 16);
  - zero-null: a count of 0 at guest address 0: memcpy is never given the null array;
    each of these three is recorded, no stop, and the record is checked whole: its opcode, its size (the bytes the
    allocator moved on by, too), stage/first, count, a Deferred bind's source (the array's address, 0 for the others)
    and then the elements, within that size;
  - null: a count of 2 at guest address 0 stops the game with the null array's line (on the fix's first form it reached
    the watch or the record's copy: PN gives NULL for 0);
  - past: a count of 2 whose second element lies past the window's end stops the game with the window's line naming the
    whole span (on main each entry checked only the array's first byte, P(4)/P(3), and the record's copy, or the watch,
    read past the end: a fault, not the stop);
  - order: as past, with the window's last page (the array's first element) made no-access: a read of any element
    before the span check faults instead of the stop;
  - over, huge, negative: a count of one more than the most there can be (the extra element past the window's end),
    INT_MAX (BindVertexBuffers: first 1, so first + count overflows an int) and -1, the window's last page no-access:
    each stops the game with the count's own line, before any read or record (on main the watch read the 33rd handle);
  - far (BindVertexBuffers, BindVertexBuffer): first INT_MAX, a count of 1: the count's line;
  - BindVertexBuffer's over and negative: first 16 and -1.
A stop must leave no record. A fault is told apart by where it fell: in the guard (past the window's end), in the
no-access page (the array read before its check) or anywhere else (a null or stray pointer); the handlers write fixed
lines with the calls a fault handler may make.

python -I -B tests/test_nvn_bind_span.py [--cc <C compiler command>]   (default: $CC, a compiler path or a command with
    flags such as "ccache clang"; else on Windows LONGSHOT_MINGW's clang, else clang, gcc or cc on PATH)
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from compiler_command import parse_compiler  # noqa: E402
from srccut import between, block  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SWITCH = "HOS_NVN_WATCH_TEX"


def compiler(given):
    """--cc, else $CC (a path, or a command with flags, split as tests/compiler_command.py splits it), else the
    configured llvm-mingw's clang (LONGSHOT_MINGW, Windows: run_all.py sets it to the clone's folder), else clang, gcc
    or cc on PATH; a command as a list"""
    for configured in (given, os.environ.get("CC")):
        if configured:
            try:
                command = parse_compiler(configured)
            except ValueError as e:
                raise SystemExit("test_nvn_bind_span: cannot read the compiler command %r: %s" % (configured, e))
            if not command:
                raise SystemExit("test_nvn_bind_span: an empty compiler command %r" % configured)
            return command
    mingw = os.environ.get("LONGSHOT_MINGW", "") if os.name == "nt" else ""
    if mingw and os.path.isfile(os.path.join(mingw, "bin", "clang.exe")):
        return [os.path.join(mingw, "bin", "clang.exe")]
    for n in ("clang", "gcc", "cc"):
        if shutil.which(n):
            return [shutil.which(n)]
    raise SystemExit("test_nvn_bind_span: no C compiler (pass --cc or set CC)")


FIXTURE = r'''#include <limits.h>
#include <setjmp.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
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
static uint64_t page = 0x1000;               /* (the window's last page: made no-access where a case says so) */
static volatile sig_atomic_t page_locked;
#define GP(a) ((void *)(A64_MEM + (a)))
#define G64(a) (*(uint64_t *)GP(a))
#define HOS_SPACE_END WINDOW
@RANGE@
static const char *entry_name = "?", *case_name = "?";

/* ---- a fault: told apart by where it fell, as a fixed line written with calls a fault handler may make ---- */
static void say(const char *s, size_t n) {
#ifdef _WIN32
    DWORD w;
    while (n && WriteFile(GetStdHandle(STD_ERROR_HANDLE), s, (DWORD)n, &w, NULL) && w) s += w, n -= w;
#else
    while (n) {
        const ssize_t w = write(2, s, n);
        if (w <= 0) break;
        s += w, n -= (size_t)w;
    }
#endif
}
#define SAY(s) say(s, sizeof s - 1)
static void fault_at(uintptr_t at) {
    const uintptr_t m = (uintptr_t)A64_MEM;
    if (at >= m + WINDOW && at < m + WINDOW + GUARD) {
        SAY("FAIL: read past the window's end (in the guard pages), before any stop\n");
        _exit(5);
    }
    if (page_locked && at >= m + WINDOW - page && at < m + WINDOW) {
        SAY("FAIL: read the array (its page made no-access for this case) before the bind checked it\n");
        _exit(6);
    }
    SAY("FAIL: an access fault outside the guard and the no-access page (a null or stray pointer)\n");
    _exit(7);
}
#ifdef _WIN32
static LONG WINAPI fault(EXCEPTION_POINTERS *e) {
    if (e->ExceptionRecord->ExceptionCode != EXCEPTION_ACCESS_VIOLATION) return EXCEPTION_CONTINUE_SEARCH;
    fault_at((uintptr_t)e->ExceptionRecord->ExceptionInformation[1]);
    return EXCEPTION_CONTINUE_SEARCH;
}
#else
static void fault(int sig, siginfo_t *si, void *u) {
    (void)sig, (void)u;
    fault_at((uintptr_t)si->si_addr);
}
#endif
static void no(const char *what) { fprintf(stderr, "fixture: no %s\n", what); exit(4); }
static void window_open(void) {
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);
    A64_MEM = (uint8_t *)VirtualAlloc(NULL, WINDOW + GUARD, MEM_RESERVE, PAGE_NOACCESS);
    if (!A64_MEM || !VirtualAlloc(A64_MEM, WINDOW, MEM_COMMIT, PAGE_READWRITE)) no("window");
    if (!AddVectoredExceptionHandler(1, fault)) no("fault handler");
#else
    const long ps = sysconf(_SC_PAGESIZE);
    if (ps > 0) page = (uint64_t)ps;
    if (page > WINDOW / 4 || WINDOW % page) no("page size that divides the window");
    void *m = mmap(NULL, WINDOW + GUARD, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m == MAP_FAILED || mprotect(m, WINDOW, PROT_READ | PROT_WRITE)) no("window");
    A64_MEM = (uint8_t *)m;
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = fault;
    sa.sa_flags = SA_SIGINFO;
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGSEGV, &sa, NULL) || sigaction(SIGBUS, &sa, NULL)) no("fault handler");
#endif
}
static void lock_last_page(void) {   /* (the window's last page no-access: any read of the array there faults) */
#ifdef _WIN32
    DWORD old;
    if (!VirtualProtect(GP(WINDOW - page), (SIZE_T)page, PAGE_NOACCESS, &old)) no("no-access page");
#else
    if (mprotect(GP(WINDOW - page), (size_t)page, PROT_NONE)) no("no-access page");
#endif
    page_locked = 1;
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

/* ---- memcpy given a null pointer (0 bytes too: the C library may assume it is not) is a failure of the bind ---- */
static void *copy_checked(void *d, const void *s, size_t n) {
    if (!d || !s) {
        fprintf(stderr, "FAIL: memcpy given a null %s (%llu bytes): a null array reached the record's copy\n",
                d ? "source" : "destination", (unsigned long long)n);
        exit(8);
    }
    return memcpy(d, s, n);
}
#undef memcpy
#define memcpy(d, s, n) copy_checked((d), (s), (n))
@TYPES@
static cmd_rec host_rec;
static cmd_rec *cmd_host(nvn_cmd *o) { (void)o; return &host_rec; }
@NVN@

typedef void (*Entry)(Ctx *, void *);
enum { HANDLES, RANGES, ONE_RANGE };   /* (x1 stage, x2 first, x3 count, x4 array / x1 first, x2 count, x3 array /
                                          x1 first, x2 x3 the range) */
static const struct { const char *name; Entry fn; int kind; uint32_t op; int deferred; } ENTRIES[] = {
    {"BindTextures", n_nvnCommandBufferBindTextures, HANDLES, NOP_BIND_TEX, 0},
    {"BindImages", n_nvnCommandBufferBindImages, HANDLES, NOP_BIND_IMG, 0},
    {"BindSeparateTextures", n_nvnCommandBufferBindSeparateTextures, HANDLES, NOP_BIND_TEX, 0},
    {"BindSeparateSamplers", n_nvnCommandBufferBindSeparateSamplers, HANDLES, NOP_BIND_SAMP, 0},
    {"BindTexturesDeferred", n_nvnCommandBufferBindTexturesDeferred, HANDLES, NOP_BIND_TEX, 1},
    {"BindImagesDeferred", n_nvnCommandBufferBindImagesDeferred, HANDLES, NOP_BIND_IMG, 1},
    {"BindSeparateTexturesDeferred", n_nvnCommandBufferBindSeparateTexturesDeferred, HANDLES, NOP_BIND_TEX, 1},
    {"BindSeparateSamplersDeferred", n_nvnCommandBufferBindSeparateSamplersDeferred, HANDLES, NOP_BIND_SAMP, 1},
    {"BindVertexBuffers", n_nvnCommandBufferBindVertexBuffers, RANGES, NOP_BIND_VBUF, 0},
    {"BindVertexBuffer", n_nvnCommandBufferBindVertexBuffer, ONE_RANGE, NOP_BIND_VBUF, 0},
};
#define CMD_G 0x1000ull   /* (the command buffer object, in the window as the game's are) */
#define STAGE 3
#define FIRST 5           /* (a handle bind's first: recorded, not checked) */
#define RANGE_ADDR 0x123456000ull
#define RANGE_SIZE 0x5678ull

/* one bind; 1 if it stopped (died_line says why) */
static int bind_case(int e, int first, int count, uint64_t array) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = CMD_G;
    if (ENTRIES[e].kind == HANDLES)
        c.x[1] = STAGE, c.x[2] = FIRST, c.x[3] = (uint64_t)(int64_t)count, c.x[4] = array;
    else if (ENTRIES[e].kind == RANGES)
        c.x[1] = (uint64_t)(int64_t)first, c.x[2] = (uint64_t)(int64_t)count, c.x[3] = array;
    else
        c.x[1] = (uint64_t)(int64_t)first, c.x[2] = RANGE_ADDR, c.x[3] = RANGE_SIZE;
    volatile int stopped = 0;
    died_line[0] = 0;
    dying = 1;
    if (setjmp(died)) stopped = 1;
    else ENTRIES[e].fn(&c, NULL);
    dying = 0;
    return stopped;
}
/* the record a bind left (p, len bytes), checked whole: opcode, size, the fields, then the elements within that size */
static int record_ok(int e, const uint8_t *p, size_t len, int first, int n, uint64_t array) {
    const int kind = ENTRIES[e].kind;
    const size_t head = kind == HANDLES ? offsetof(nvn_p_bind_handles, h) : offsetof(nvn_p_bind_vbuf, r);
    const size_t elems = (kind == HANDLES ? 8 : 16) * (size_t)n;
    const size_t size = (sizeof(nvn_op_hdr) + head + elems + 7) & ~(size_t)7;   /* (rec's rounding) */
    nvn_op_hdr h = {0, 0};
    if (len >= sizeof h) memcpy(&h, p, sizeof h);
    if (len != size || h.op != ENTRIES[e].op || h.size != size) {
        fprintf(stderr, "FAIL: %s, %s: a record of op %u, size %u (%llu bytes written), not op %u, size %llu\n",
                entry_name, case_name, h.op, h.size, (unsigned long long)len, ENTRIES[e].op, (unsigned long long)size);
        return 0;
    }
    const uint8_t *payload = p + sizeof(nvn_op_hdr), *got = payload + head;
    const void *want;
    const NVNbufferRange one = {RANGE_ADDR, RANGE_SIZE};
    if (kind == HANDLES) {
        nvn_p_bind_handles b;
        memcpy(&b, payload, head);
        const uint64_t src = ENTRIES[e].deferred ? array : 0;   /* (Deferred: the game's array, read again at submit) */
        if (b.stage != STAGE || b.first != FIRST || b.n != n || b.src != src) {
            fprintf(stderr, "FAIL: %s, %s: recorded stage %d, first %d, %d handles, source %#llx, not %d, %d, %d, "
                    "%#llx\n", entry_name, case_name, b.stage, b.first, b.n, (unsigned long long)b.src, STAGE, FIRST, n,
                    (unsigned long long)src);
            return 0;
        }
        want = n ? GP(array) : NULL;
    } else {
        nvn_p_bind_vbuf b;
        memcpy(&b, payload, head);
        if (b.first != first || b.n != n) {
            fprintf(stderr, "FAIL: %s, %s: recorded first %d, %d ranges, not %d, %d\n", entry_name, case_name, b.first,
                    b.n, first, n);
            return 0;
        }
        want = kind == ONE_RANGE ? (const void *)&one : n ? GP(array) : NULL;
    }
    if (elems && memcmp(got, want, elems)) {
        fprintf(stderr, "FAIL: %s, %s: the record's %d elements are not the ones given\n", entry_name, case_name, n);
        return 0;
    }
    return 1;
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    int e = -1;
    for (int i = 0; i < (int)(sizeof ENTRIES / sizeof ENTRIES[0]); i++) if (!strcmp(ENTRIES[i].name, argv[1])) e = i;
    if (e < 0) { fprintf(stderr, "unknown entry %s\n", argv[1]); return 2; }
    entry_name = argv[1], case_name = argv[2];
    window_open();
    memset(GP(CMD_G), 0, sizeof(nvn_cmd));
    const int kind = ENTRIES[e].kind, elem = kind == HANDLES ? 8 : 16, max = kind == HANDLES ? 32 : 16;
    for (uint64_t a = WINDOW - 0x1000; a < WINDOW; a += 8) G64(a) = 0x51DE000000000000ull | a;   /* (no watched handle) */
    const char *k = case_name;
    /* what each case binds, and what it expects: a record (keep), the count's line (count_line), the null array's or
       the window's */
    int n = 0, first = kind == HANDLES ? FIRST : 0, lock = 0, keep = 0, count_line = 0, null_line = 0;
    uint64_t array = 0;
    if (kind == ONE_RANGE) {
        n = 1;
        if (!strcmp(k, "edge")) keep = 1, first = 15;
        else if (!strcmp(k, "over")) count_line = 1, first = 16;
        else if (!strcmp(k, "far")) count_line = 1, first = INT_MAX;
        else if (!strcmp(k, "negative")) count_line = 1, first = -1;
        else { fprintf(stderr, "unknown case %s\n", k); return 2; }
    } else if (!strcmp(k, "edge")) keep = 1, n = max, array = WINDOW - (uint64_t)elem * max;
    else if (!strcmp(k, "zero")) keep = 1, array = WINDOW - (uint64_t)elem, first = kind == RANGES ? 16 : first;
    else if (!strcmp(k, "zero-null")) keep = 1;
    else if (!strcmp(k, "null")) null_line = 1, n = 2;
    else if (!strcmp(k, "past")) n = 2, array = WINDOW - (uint64_t)elem;
    else if (!strcmp(k, "order")) n = 2, array = WINDOW - (uint64_t)elem, lock = 1;
    else if (!strcmp(k, "over")) count_line = lock = 1, n = max + 1, array = WINDOW - (uint64_t)elem * max;
    else if (!strcmp(k, "huge")) {   /* (BindVertexBuffers: first 1, so first + count overflows an int) */
        count_line = lock = 1, n = INT_MAX, array = WINDOW - 0x100;
        if (kind == RANGES) first = 1;
    } else if (!strcmp(k, "far") && kind == RANGES) {
        count_line = lock = 1, n = 1, first = INT_MAX, array = WINDOW - (uint64_t)elem;
    } else if (!strcmp(k, "negative")) count_line = lock = 1, n = -1, array = WINDOW - 0x100;
    else { fprintf(stderr, "unknown case %s\n", k); return 2; }
    char want[160];
    if (count_line && kind == HANDLES) snprintf(want, sizeof want, "bind of %d handles", n);
    else if (count_line) snprintf(want, sizeof want, "BindVertexBuffers %d+%d", first, n);
    else if (null_line) snprintf(want, sizeof want, " at guest address 0");
    else snprintf(want, sizeof want, "guest memory %#llx + %#llx is outside the guest window",
                  (unsigned long long)array, (unsigned long long)elem * (unsigned long long)n);
    if (lock) lock_last_page();
    const size_t used0 = host_rec.seg ? (size_t)(host_rec.cur - host_rec.seg) : 0;
    const int stopped = bind_case(e, first, n, array);
    const uint8_t *p = host_rec.seg ? host_rec.seg + used0 : NULL;
    const size_t len = p ? (size_t)(host_rec.cur - p) : 0;
    if (keep) {
        if (stopped) { fprintf(stderr, "FAIL: %s, %s: stopped: %s\n", entry_name, k, died_line); return 1; }
        if (!record_ok(e, p, len, first, n, array)) return 1;
        printf("PASS: %s, %s: %d elements (first %d) at %#llx recorded whole, no stop\n", entry_name, k, n, first,
               (unsigned long long)array);
        return 0;
    }
    if (!stopped) {
        fprintf(stderr, "FAIL: %s, %s: a count of %d (first %d) did not stop the game\n", entry_name, k, n, first);
        return 1;
    }
    if (count_line ? strcmp(died_line, want) != 0 : !strstr(died_line, want)) {
        fprintf(stderr, "FAIL: %s, %s: stopped with \"%s\", not \"%s\"\n", entry_name, k, died_line, want);
        return 1;
    }
    if (len) {
        fprintf(stderr, "FAIL: %s, %s: stopped after recording %llu bytes\n", entry_name, k, (unsigned long long)len);
        return 1;
    }
    printf("PASS: %s, %s: a count of %d (first %d) at %#llx stopped before a read or a record (%s)\n", entry_name, k, n,
           first, (unsigned long long)array, died_line);
    return 0;
}
'''

HANDLE_CASES = ("edge", "zero", "zero-null", "null", "past", "order", "over", "huge", "negative")
ENTRIES = {name: HANDLE_CASES for name in (
    "BindTextures", "BindImages", "BindSeparateTextures", "BindSeparateSamplers", "BindTexturesDeferred",
    "BindImagesDeferred", "BindSeparateTexturesDeferred", "BindSeparateSamplersDeferred")}
ENTRIES["BindVertexBuffers"] = HANDLE_CASES + ("far",)
ENTRIES["BindVertexBuffer"] = ("edge", "over", "far", "negative")
WATCHED = ("BindTextures", "BindTexturesDeferred")   # (the entries that call HOS_NVN_WATCH_TEX's watch first)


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
        # (BindVertexStreamState, then what checks and records vertex buffers, and both entries)
        between(nvn, "NV(nvnCommandBufferBindVertexStreamState)", "static void bind_buf("),
        between(nvn, "static void bind_handles(", "static void stencil("),   # (bind_handles, the watch, the entries)
    ]
    return (FIXTURE.replace("@RANGE@", block(hos, "static inline void *hos_guest_range(uint64_t a, uint64_t n) {"))
            .replace("@TYPES@", types).replace("@NVN@", "\n".join(nvn_parts)))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler command (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, "
                                "gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    failed, ran = [], 0
    with tempfile.TemporaryDirectory(prefix="nvn-bind-span-") as tmp:
        c = Path(tmp) / "fixture.c"
        exe = Path(tmp) / "fixture.exe"
        c.write_text(fixture_source(), encoding="utf-8")
        cmd = cc + ["-std=gnu11", "-O2", "-fno-strict-aliasing", "-Wall", "-Wextra", "-Wno-unused-function",
                    "-Wno-unused-parameter", "-I", str(ROOT / "gpu" / "render")]
        if os.name != "nt":
            cmd += ["-I", str(ROOT / "host" / "posix"), "-pthread"]
        subprocess.run(cmd + [str(c), "-o", str(exe)], check=True)
        for entry, cases in ENTRIES.items():
            for watch in (None, "beef") if entry in WATCHED else (None,):
                env = {k: v for k, v in os.environ.items() if k != SWITCH}
                if watch is not None:
                    env[SWITCH] = watch
                for case in cases:
                    r = subprocess.run([str(exe), entry, case], env=env, capture_output=True, text=True, timeout=60)
                    ran += 1
                    tag = "%s %s%s" % (entry, case, "" if watch is None else " (%s=%s)" % (SWITCH, watch))
                    out = (r.stdout + r.stderr).strip()
                    if r.returncode:
                        failed.append(tag)
                        print("FAIL: %s: exit %d%s" % (tag, r.returncode, (": " + out) if out else ""))
                    else:
                        print(out + ("" if watch is None else " (%s=%s)" % (SWITCH, watch)))
    if failed:
        raise SystemExit("test_nvn_bind_span: FAILED %d of %d: %s" % (len(failed), ran, ", ".join(failed)))
    print("PASS: every array bind checks its count and its whole span before it reads the array (%d cases)" % ran)


if __name__ == "__main__":
    main()
