"""HOS_NVN_WATCH_TEX (the debugging switch that logs who binds one texture handle, host/nvn_native.c's watch_tex before
every BindTexture(s)), game-free, from the source's own code (cut out with tests/srccut.py) in one child process per
case, with HOS_NVN_WATCH_TEX set in the child's environment:

  - unset, 0, a handle no bind names, and one wider than the 32 bits compared: no line, and the switch read once over
    many binds;
  - a matching handle: one line per new guest call chain (a repeat, or the same chain from another bind, logs nothing;
    the variable changed after the first bind is not read again), no handle read past a count of 32, a frame walk that
    stops at an unmapped frame (no read of it), at a frame outside the recording thread's guest stack (a link up into
    a second mapped allocation, unread) or at a link that does not go up the stack, and once 64 chains are logged one
    line saying new ones no longer are;
  - a matching handle bound on an nn::os fiber's context (host/hos_thread.c's hos_ctx_stack, fiber_of_ctx and HosFiber
    cut in, the fiber registered as InitializeFiber does): the fiber's frames, on its own stack in game memory, are
    walked; the thread's own context does not walk the fiber's stack, and a fiber frame's link up into the thread's
    stack ends the walk;
  - 8 threads binding at once for the first time: the switch read once, the chain logged once.

The fixture's stacks are always mapped, so no case decides on the walk's mapping check (hos_mem_region) alone: every
frame it refuses is outside the stack too. That check stays as a second guard (a stack the host reports is mapped).

python -I -B tests/test_nvn_watch_tex.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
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
    raise SystemExit("test_nvn_watch_tex: no C compiler (pass --cc or set CC)")


FIXTURE = r'''#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
#include <pthread.h>
#include <time.h>
#endif
static int failures;
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); failures++; } } while (0)
static uint64_t now_ms(void) {
#ifdef _WIN32
    return GetTickCount64();
#else
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000;
#endif
}

/* ---- the watch's world: guest memory is the recording thread's mapped stack, a second mapped allocation above it
   (the heap, another thread's stack) and below it an nn::os fiber's stack, every other read is counted; hos_log keeps
   the lines ---- */
typedef struct { uint64_t x[32]; } Ctx;
typedef struct HosThread HosThread;
#define FIBER_G 0x8000ull
#define STACK_G 0x10000ull
#define HEAP_G 0x20000ull
static uint64_t stack_mem[64], heap_mem[8], fiber_mem[16];
static volatile long bad_reads, heap_reads, logs, env_reads, arrived;
static int threads_n = 1;
static char last_log[512];
static SRWLOCK log_lock = SRWLOCK_INIT;   /* (the fixture's own: lines logged at once if dedup regresses stay whole) */
static uint64_t guest64(uint64_t a) {
    if (a >= STACK_G && a + 8 <= STACK_G + sizeof stack_mem && !(a & 7)) return stack_mem[(a - STACK_G) / 8];
    if (a >= FIBER_G && a + 8 <= FIBER_G + sizeof fiber_mem && !(a & 7)) return fiber_mem[(a - FIBER_G) / 8];
    if (a >= HEAP_G && a + 8 <= HEAP_G + sizeof heap_mem && !(a & 7)) {
        __atomic_fetch_add(&heap_reads, 1, __ATOMIC_SEQ_CST);
        return heap_mem[(a - HEAP_G) / 8];
    }
    __atomic_fetch_add(&bad_reads, 1, __ATOMIC_SEQ_CST);
    return 0;
}
#define G64(a) guest64(a)
static int in_range(uint64_t a, uint64_t n, uint64_t base, uint64_t size) { return a >= base && n <= size && a - base <= size - n; }
static int hos_mem_region(uint64_t a, uint64_t n) {
    return in_range(a, n, STACK_G, sizeof stack_mem) || in_range(a, n, HEAP_G, sizeof heap_mem) ||
           in_range(a, n, FIBER_G, sizeof fiber_mem) ? 4 : 0;
}
static HosThread *hos_self(void) { return (HosThread *)stack_mem; }
static void hos_thread_stack(HosThread *t, uint64_t *addr, uint64_t *size) { (void)t; *addr = STACK_G, *size = sizeof stack_mem; }
@FIBERS@
static void hos_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    AcquireSRWLockExclusive(&log_lock);
    vsnprintf(last_log, sizeof last_log, fmt, ap);
    ReleaseSRWLockExclusive(&log_lock);
    va_end(ap);
    __atomic_fetch_add(&logs, 1, __ATOMIC_SEQ_CST);
}
/* (the switch read: counted, and held until every thread has come to read it or 300 ms passed, so threads that would
   read it at once do) */
static char *fixture_getenv(const char *name) {
    const long k = __atomic_add_fetch(&env_reads, 1, __ATOMIC_SEQ_CST);
    const uint64_t t0 = now_ms();
    while (k <= threads_n && __atomic_load_n(&env_reads, __ATOMIC_SEQ_CST) < threads_n && now_ms() - t0 < 300) {}
    return getenv(name);
}
#define getenv fixture_getenv
@WATCH@
#undef getenv

static uint64_t rng = 0xD1B54A32D192ED03ull;
static uint64_t rnd(void) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return rng; }

static void bind_tex(Ctx *c, uint64_t lr, uint64_t fp, const uint64_t *h, int n) {
    c->x[30] = lr, c->x[29] = fp;
    watch_tex(c, h, n);
}
static int expect_line(const char *chain) {
    char want[512];
    snprintf(want, sizeof want, "nvn: texture 1234 bound from %s", chain);
    if (strcmp(last_log, want)) { fprintf(stderr, "  the line: %s\n  expected: %s\n", last_log, want); return 0; }
    return 1;
}
/* the switch unset, naming a handle no bind names, or wider than the 32 bits compared: no line, read once */
static int quiet(const char *why) {
    Ctx c = {{0}};
    uint64_t h[4];
    for (int k = 0; k < 1000; k++) {
        for (int i = 0; i < 4; i++) h[i] = rnd() << 32 | 0x1234;
        bind_tex(&c, 0x100, 0, h, 1 + k % 4);
    }
    CHECK(logs == 0);
    CHECK(env_reads == 1);
    if (failures) return 1;
    printf("PASS: %s: 1000 texture binds log nothing and read the switch once\n", why);
    return 0;
}
static int match(void) {
    Ctx c = {{0}};
    uint64_t h[33];
    for (int i = 0; i < 33; i++) h[i] = 0xABCD00005678ull + i;
    bind_tex(&c, 0x100, 0, h, 4);   /* (no handle matches) */
    CHECK(logs == 0);
    h[0] = 0xABCD00001234ull;   /* (the low 32 bits match: what a handle's texture is) */
    bind_tex(&c, 0x100, 0, h, 1);
    CHECK(logs == 1 && expect_line("100 < 0 < 0 < 0 < 0 < 0 < 0 < 0"));
    /* (read once: the variable changed now, to a handle the next binds name, changes nothing) */
#ifdef _WIN32
    _putenv("HOS_NVN_WATCH_TEX=5678");
#else
    setenv("HOS_NVN_WATCH_TEX", "5678", 1);
#endif
    bind_tex(&c, 0x100, 0, h, 1);   /* (a repeat) */
    h[0] = 0x5678, h[2] = 0x1234;
    bind_tex(&c, 0x100, 0, h, 4);   /* (the same chain, the handle third of four) */
    CHECK(logs == 1);
    bind_tex(&c, 0x101, 0, h, 4);   /* (a new chain) */
    CHECK(logs == 2 && expect_line("101 < 0 < 0 < 0 < 0 < 0 < 0 < 0"));
    /* a count of 33 (the bind stops the game next): the watch reads none of them, the 33rd matches */
    h[2] = 0x5678, h[32] = 0x1234;
    bind_tex(&c, 0x102, 0, h, 33);
    CHECK(logs == 2);
    h[32] = 0x5678, h[0] = 0x1234;
    bind_tex(&c, 0x102, 0, h, -1);
    CHECK(logs == 2);
    /* the frame walk: two mapped frames, the second's link to an unmapped page in the window: stop there, unread */
    stack_mem[0] = STACK_G + 0x10, stack_mem[1] = 0xA1, stack_mem[2] = 0x7F00000000ull, stack_mem[3] = 0xA2;
    bind_tex(&c, 0x103, STACK_G, h, 1);
    CHECK(logs == 3 && expect_line("103 < a1 < a2 < 0 < 0 < 0 < 0 < 0"));
    CHECK(bad_reads == 0);
    /* a link that does not go up the stack (here to itself) ends the walk */
    stack_mem[4] = STACK_G + 0x20, stack_mem[5] = 0xB1;
    bind_tex(&c, 0x104, STACK_G + 0x20, h, 1);
    CHECK(logs == 4 && expect_line("104 < b1 < 0 < 0 < 0 < 0 < 0 < 0"));
    /* a frame that runs past the mapped stack: not read */
    bind_tex(&c, 0x105, STACK_G + sizeof stack_mem - 8, h, 1);
    CHECK(logs == 5 && expect_line("105 < 0 < 0 < 0 < 0 < 0 < 0 < 0"));
    CHECK(bad_reads == 0);
    /* a link up into another mapped allocation (here above the stack: the heap, another thread's stack): the frame
       there is not this thread's, the walk stops before it, unread */
    stack_mem[6] = HEAP_G, stack_mem[7] = 0xC1;
    heap_mem[0] = HEAP_G + 0x10, heap_mem[1] = 0xC2, heap_mem[2] = 0, heap_mem[3] = 0xC3;
    bind_tex(&c, 0x106, STACK_G + 0x30, h, 1);
    CHECK(logs == 6 && expect_line("106 < c1 < 0 < 0 < 0 < 0 < 0 < 0"));
    CHECK(heap_reads == 0 && bad_reads == 0);
    /* 64 chains logged, then one line that new ones no longer are, once */
    for (uint64_t lr = 0x200; lr < 0x200 + 58; lr++) bind_tex(&c, lr, 0, h, 1);
    CHECK(logs == 64);
    bind_tex(&c, 0x300, 0, h, 1);
    CHECK(logs == 65 && strstr(last_log, "no longer"));
    bind_tex(&c, 0x300, 0, h, 1);
    bind_tex(&c, 0x301, 0, h, 1);
    bind_tex(&c, 0x100, 0, h, 1);
    CHECK(logs == 65);
    CHECK(env_reads == 1);
    if (failures) return 1;
    printf("PASS: a watched handle logs each new call chain once (not a repeat), reads no handle past a count of 32, "
           "walks only this thread's mapped stack frames going up it, and says once when its 64 chains are full\n");
    return 0;
}
#ifdef _WIN32
static DWORD WINAPI racer(void *arg)
#else
static void *racer(void *arg)
#endif
{
    Ctx *c = (Ctx *)arg;
    const uint64_t h = 0x1234;
    __atomic_fetch_add(&arrived, 1, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&arrived, __ATOMIC_SEQ_CST) < threads_n) {}
    bind_tex(c, 0x500, 0, &h, 1);
    return 0;
}
static int race(void) {
    enum { N = 8 };
    static Ctx c[N];
    threads_n = N;
#ifdef _WIN32
    HANDLE t[N];
    for (int i = 0; i < N; i++) t[i] = CreateThread(NULL, 0, racer, &c[i], 0, NULL);
    WaitForMultipleObjects(N, t, TRUE, INFINITE);
#else
    pthread_t t[N];
    for (int i = 0; i < N; i++) pthread_create(&t[i], NULL, racer, &c[i]);
    for (int i = 0; i < N; i++) pthread_join(t[i], NULL);
#endif
    if (env_reads != 1) fprintf(stderr, "  the switch was read %ld times\n", env_reads);
    CHECK(env_reads == 1);
    CHECK(logs == 1);
    if (failures) return 1;
    printf("PASS: 8 threads binding the watched handle at once for the first time read the switch once and log the "
           "chain once\n");
    return 0;
}
/* a bind on an nn::os fiber's context: its frame pointer is in the fiber's own stack, which the walk follows */
static int fiber(void) {
    static HosFiber f;   /* (registered as InitializeFiber does: its stack in game memory) */
    f.stack = FIBER_G, f.size = sizeof fiber_mem;
    AcquireSRWLockExclusive(&fibers_lock);
    f.next = fibers, fibers = &f;
    ReleaseSRWLockExclusive(&fibers_lock);
    const uint64_t h = 0x1234;
    fiber_mem[0] = FIBER_G + 0x10, fiber_mem[1] = 0xD1, fiber_mem[2] = 0, fiber_mem[3] = 0xD2;
    bind_tex(&f.ctx, 0x600, FIBER_G, &h, 1);
    CHECK(logs == 1 && expect_line("600 < d1 < d2 < 0 < 0 < 0 < 0 < 0"));
    /* the thread's own context, its frame pointer in the fiber's stack: not its stack, not walked */
    Ctx c = {{0}};
    bind_tex(&c, 0x601, FIBER_G, &h, 1);
    CHECK(logs == 2 && expect_line("601 < 0 < 0 < 0 < 0 < 0 < 0 < 0"));
    /* a fiber frame linking up into the thread's stack: the walk stops there (ee would be the thread's frame read) */
    fiber_mem[4] = STACK_G, fiber_mem[5] = 0xE1;
    stack_mem[0] = 0, stack_mem[1] = 0xEE;
    bind_tex(&f.ctx, 0x602, FIBER_G + 0x20, &h, 1);
    CHECK(logs == 3 && expect_line("602 < e1 < 0 < 0 < 0 < 0 < 0 < 0"));
    CHECK(bad_reads == 0 && heap_reads == 0);
    if (failures) return 1;
    printf("PASS: a watched bind on an nn::os fiber's context walks the fiber's own stack frames, the thread's context "
           "does not walk the fiber's stack, and a fiber frame's link into the thread's stack ends the walk\n");
    return 0;
}
int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "";
    if (!strcmp(mode, "unset")) return quiet("HOS_NVN_WATCH_TEX unset");
    if (!strcmp(mode, "zero")) return quiet("HOS_NVN_WATCH_TEX=0");
    if (!strcmp(mode, "other")) return quiet("HOS_NVN_WATCH_TEX=beef, a handle no bind names");
    if (!strcmp(mode, "wide")) return quiet("HOS_NVN_WATCH_TEX=ffffffffffffffff, wider than a handle's 32 bits");
    if (!strcmp(mode, "match")) return match();
    if (!strcmp(mode, "race")) return race();
    if (!strcmp(mode, "fiber")) return fiber();
    fprintf(stderr, "unknown mode %s\n", mode);
    return 2;
}
'''

# (mode, HOS_NVN_WATCH_TEX in the child's environment: None unset)
CASES = (("unset", None), ("zero", "0"), ("other", "beef"), ("wide", "ffffffffffffffff"), ("match", "1234"),
         ("fiber", "1234"), ("race", "1234"))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    nvn = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    watch = between(nvn, "/* HOS_NVN_WATCH_TEX=<handle hex>", "NV(nvnCommandBufferBindTexture)")
    thr = (ROOT / "host" / "hos_thread.c").read_text(encoding="utf-8")
    fibers = "\n".join((between(thr, "typedef struct HosFiber {", "static HosFiber *fiber_of_ft("),   # (and the list)
                        block(thr, "static HosFiber *fiber_of_ctx(Ctx *c) {"),
                        block(thr, "void hos_ctx_stack(Ctx *c, uint64_t *addr, uint64_t *size) {")))
    fixture = FIXTURE.replace("@FIBERS@", fibers).replace("@WATCH@", watch)
    failed = []
    with tempfile.TemporaryDirectory(prefix="nvn-watch-tex-") as tmp:
        c = Path(tmp) / "fixture.c"
        exe = Path(tmp) / "fixture.exe"
        c.write_text(fixture, encoding="utf-8")
        cmd = [cc, "-std=gnu11", "-O2", "-fno-strict-aliasing", "-Wall", "-Wextra", "-Wno-unused-function"]
        if os.name != "nt":
            cmd += ["-I", str(ROOT / "host" / "posix"), "-pthread"]
        subprocess.run(cmd + [str(c), "-o", str(exe)], check=True)
        for mode, value in CASES:
            env = {k: v for k, v in os.environ.items() if k != SWITCH}
            if value is not None:
                env[SWITCH] = value
            r = subprocess.run([str(exe), mode], env=env, timeout=120)
            if r.returncode:
                failed.append(mode)
    if failed:
        raise SystemExit("test_nvn_watch_tex: FAILED: %s" % ", ".join(failed))
    print("PASS: every case (%s)" % ", ".join(m for m, _ in CASES))


if __name__ == "__main__":
    main()
