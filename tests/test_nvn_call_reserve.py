"""A call of several recordings given its room first (HOS_NVN_CALL_RESERVE, host/nvn_native.c inline_recordings) makes
the same recordings as copying them one at a time with the segment grown for each that does not fit
(HOS_NVN_CALL_RESERVE=0), with fewer segments made to grow.

The real recording path cut out of the source with tests/srccut.py (the command buffers' slot table, cmd_reserve_rec,
cmd_alloc, BeginRecording, EndRecording's part from END to its copy, flatten, called_size, inline_recording,
call_reserve_on, inline_recordings, CallCommands and CopyCommands) over a malloc pool that counts the segments it is
asked for, driven by the same deterministic run with the switch on and off: twelve command buffers recording a few
records or thousands, calling 1 to 6 earlier recordings at a time (empty ones too, up to 64 KiB each) through
CallCommands and CopyCommands, command buffers initialized anew. Every recording's bytes, BEGIN to END, and each command
buffer's command memory counts are the same either way; with the switch on, fewer segments are asked for.

The switch is the real one (gpu/vk/compat/longshot_env.h's env_on_or), set in each run's own process: unset, 0, off,
No, 1, yes, 2 (not one of the off words: on) and 0 again; each run checks the answer at its first read, then sets the
variable the other way and checks call_reserve_on still answers the same (read once).

python -I -B tests/test_nvn_call_reserve.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's
clang, else clang, gcc or cc)
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, between   # noqa: E402

SWITCH = "HOS_NVN_CALL_RESERVE"
# (the switch in each run's environment, None: unset; and the answer it gives)
CASES = ((None, 1), ("0", 0), ("off", 0), ("No", 0), ("1", 1), ("yes", 1), ("2", 1), ("0", 0))

ROOT = Path(__file__).resolve().parents[1]

PRELUDE = r"""
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "rx_nvn.h"
typedef int SRWLOCK;
typedef long LONG;
typedef long long LONG64;
#define SRWLOCK_INIT 0
static void AcquireSRWLockExclusive(SRWLOCK *l) { (void)l; }
static void ReleaseSRWLockExclusive(SRWLOCK *l) { (void)l; }
static LONG InterlockedIncrement(volatile LONG *v) { return ++*v; }
static LONG64 InterlockedAdd64(volatile LONG64 *v, LONG64 d) { return *v += d; }
static LONG64 InterlockedIncrement64(volatile LONG64 *v) { return ++*v; }
static LONG64 InterlockedDecrement64(volatile LONG64 *v) { return --*v; }
static void die(const char *fmt, ...) { fprintf(stderr, "die: %s\n", fmt); exit(3); }
static void *hos_xcalloc(size_t n, size_t s, const char *what) { void *p = calloc(n, s); if (!p) die(what); return p; }
static void *hos_xrealloc(void *o, size_t s, const char *what) { void *p = realloc(o, s); if (!p) die(what); return p; }
static void hos_log(const char *fmt, ...) { (void)fmt; }
static int test_reserve;
#include "longshot_env.h"
static void set_env(const char *name, const char *v) {
#ifdef _WIN32
    static char kv[128];
    snprintf(kv, sizeof kv, "%s=%s", name, v);
    _putenv(kv);
#else
    setenv(name, v, 1);
#endif
}
/* (the switch read once: its first answer the one expected, and the same after the variable is set the other way) */
static void read_once(int (*reader)(void), const char *name, int want) {
    if (reader() != want) { fprintf(stderr, "FAIL: %s answers %d at its first read, %d expected\n", name, !want, want); exit(5); }
    set_env(name, want ? "0" : "1");
    if (reader() != want) { fprintf(stderr, "FAIL: %s read again after the variable changed\n", name); exit(6); }
}
typedef struct { uint64_t x[32]; } Ctx;
#define NV(name) static void n_##name(Ctx *c, void *u_)
#define P(i) ((void *)(uintptr_t)c->x[i])
#define PN(i, n) ((void *)(uintptr_t)c->x[i])
#define I(i) ((int)c->x[i])
#define RET(v) (c->x[0] = (uint64_t)(v))
#define CB(p) ((nvn_cmd *)(p))
#define OP_RESERVE 24
static uint8_t *A64_MEM;
static uint64_t h2g(const void *p) { return (uint64_t)((const uint8_t *)p - A64_MEM); }
/* (the pool: the heap, counting the recording segments asked for) */
#define POOL_MAX 26
static long long seg_gets, seg_got_bytes;
static int pool_off(void) { return 1; }
static unsigned pool_class(size_t n) { (void)n; return POOL_MAX + 1; }
static void *pool_get(size_t n, unsigned *cls, const char *what) {
    *cls = POOL_MAX + 1;
    if (!strcmp(what, "native NVN: recording buffer")) seg_gets++, seg_got_bytes += (long long)n;
    void *p = malloc(n);
    if (!p) die(what);
    return p;
}
static void pool_put(void *b, unsigned cls) { (void)cls; free(b); }
static volatile LONG64 copy_bytes;
static int nwatch_handles;
static void watch_handle_called(Ctx *c, uint64_t h, const char *how) { (void)c, (void)h, (void)how; }
"""

DRIVER = r"""
@CODE@
/* (EndRecording's part from END to its copy, as the source has it) */
static uint8_t *end_recording(nvn_cmd *o) {
@END@
    return copy;
}
static uint64_t rs;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
#define NCMD 12
#define NLIB 512
static uint64_t lib[NLIB];   /* (the recordings made so far that may be called: the last NLIB) */
static int nlib;
static uint64_t fnv(const uint8_t *p, size_t n) {
    uint64_t h = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < n; i++) h = (h ^ p[i]) * 0x100000001b3ull;
    return h;
}
int main(int argc, char **argv) {
    if (argc != 3) return 1;
    test_reserve = atoi(argv[1]);
    read_once(call_reserve_on, "HOS_NVN_CALL_RESERVE", test_reserve);
    const int recordings = atoi(argv[2]);
    rs = 0x243F6A8885A308D3ull;
    A64_MEM = (uint8_t *)calloc(1, 1 << 16);
    nvn_cmd *cmds = (nvn_cmd *)(A64_MEM + 4096);
    Ctx c;
    memset(&c, 0, sizeof c);
    long long calls = 0, multi = 0;
    for (int k = 0; k < recordings; k++) {
        const int which = (int)(rnd() % NCMD);
        nvn_cmd *o = &cmds[which];
        if (rnd() % 100 == 0)   /* (initialized anew: a new slot, a new segment from 64 KiB; the old one is left) */
            memset(o, 0, sizeof *o);
        c.x[0] = (uint64_t)(uintptr_t)o;
        n_nvnCommandBufferBeginRecording(&c, NULL);
        /* (each command buffer a pattern: a large recording every few, small ones between, or sizes at random) */
        const uint64_t phase = (uint64_t)k / NCMD;
        int ops;
        switch (which % 4) {
        case 0: ops = phase % 5 == 0 ? 300 + (int)(rnd() % 200) : 2 + (int)(rnd() % 10); break;
        case 1: ops = phase % 2 ? 150 : 8; break;
        case 2: ops = (int)(rnd() % 400); break;
        default: ops = 20 + (int)(phase % 30) * 10; break;
        }
        for (int i = 0; i < ops; i++) {
            if (nlib && rnd() % 16 == 0) {   /* (a call of 1 to 6 earlier recordings, some of them empty) */
                uint64_t h[6];
                const int n = 1 + (int)(rnd() % 6);
                for (int j = 0; j < n; j++) h[j] = lib[(nlib - 1 - (int)(rnd() % (uint64_t)(nlib < 64 ? nlib : 64))) % NLIB];
                c.x[0] = (uint64_t)(uintptr_t)o, c.x[1] = (uint64_t)n, c.x[2] = (uint64_t)(uintptr_t)h;
                if (rnd() % 2) n_nvnCommandBufferCallCommands(&c, NULL);
                else n_nvnCommandBufferCopyCommands(&c, NULL);
                calls++, multi += n > 1;
                continue;
            }
            const uint32_t size = 8 * (1 + (uint32_t)(rnd() % 40));
            uint8_t *p = cmd_alloc(o, size);
            put_hdr(p, NOP_DRAW + (uint32_t)(rnd() % 8), size);
            for (uint32_t b = 8; b < size; b++) p[b] = (uint8_t)rnd();
        }
        uint8_t *copy = end_recording(o);
        const copy_prefix *pre = (const copy_prefix *)copy - 1;
        if (pre->magic != COPY_MAGIC) die("a handle without its prefix");
        printf("%d %llu %llx %llu %llu\n", which, (unsigned long long)(pre->bytes - sizeof *pre),
               (unsigned long long)fnv(copy, (size_t)pre->bytes - sizeof *pre), (unsigned long long)o->cmd_used,
               (unsigned long long)o->hw_used);
        if (pre->bytes <= (64u << 10)) {   /* (callable: up to 64 KiB, kept; the one it pushes out freed) */
            uint64_t *slot = &lib[nlib++ % NLIB];
            if (nlib > NLIB) free((copy_prefix *)(uintptr_t)*slot - 1);
            *slot = (uint64_t)(uintptr_t)copy;
        } else {
            free((void *)pre);
        }
    }
    fprintf(stderr, "%lld %lld %lld %lld\n", seg_gets, seg_got_bytes, calls, multi);
    return 0;
}
"""


def fixture():
    nvn = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    table = nvn.rindex("typedef struct {", 0, nvn.index("} cmd_rec;"))   # (the slot table: cmd_rec to cmd_slot)
    pieces = [
        between(nvn, "typedef struct { uint64_t magic, bytes, cls; } copy_prefix;", "\n"),
        between(nvn, "#define COPY_MAGIC ", "\n"),
        'static void check_handle(uint64_t h) { if (((const copy_prefix *)(uintptr_t)h - 1)->magic != COPY_MAGIC) die("not live"); }',
        nvn[table:nvn.index("static cmd_rec *cmd_slot(", table)],
        block(nvn, "static cmd_rec *cmd_slot("),
        block(nvn, "static cmd_rec *cmd_adopt("),
        block(nvn, "static cmd_rec *cmd_host("),
        between(nvn, "static volatile LONG64 seg_bytes, seg_count;", "\n"),
        block(nvn, "static void put_hdr("),
        block(nvn, "static void cmd_reserve_rec("),
        block(nvn, "static uint8_t *cmd_alloc("),
        block(nvn, "NV(nvnCommandBufferBeginRecording)"),
        block(nvn, "static uint8_t *flatten("),
        block(nvn, "static size_t called_size("),
        block(nvn, "static void inline_recording("),
        block(nvn, "static int call_reserve_on("),
        block(nvn, "static void inline_recordings("),
        block(nvn, "NV(nvnCommandBufferCallCommands)"),
        block(nvn, "NV(nvnCommandBufferCopyCommands)"),
    ]
    end_rec = block(nvn, "NV(nvnCommandBufferEndRecording)")
    end = between(end_rec, "    uint8_t *p = cmd_alloc(o, 8);", "    /* the copy is tied")
    return PRELUDE + DRIVER.replace("@CODE@", "\n".join(pieces)).replace("@END@", end)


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
    raise SystemExit("test_nvn_call_reserve: no C compiler (pass --cc or set CC)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    args = parser.parse_args()
    cc = compiler(args.cc)
    with tempfile.TemporaryDirectory(prefix="nvn-call-") as tmp:
        src, exe = Path(tmp) / "calls.c", Path(tmp) / "calls.exe"
        src.write_text(fixture(), encoding="utf-8")
        subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-Wno-unused-parameter", "-Wno-unused-variable", "-I" + str(ROOT / "gpu" / "render"),
                        "-I" + str(ROOT / "gpu" / "vk" / "compat"), str(src), "-o", str(exe)],
                       check=True, timeout=180)
        runs = {}
        for value, on in CASES:
            env = {k: v for k, v in os.environ.items() if k != SWITCH}
            if value is not None:
                env[SWITCH] = value
            r = subprocess.run([str(exe), str(on), "3000"], env=env, capture_output=True, text=True, timeout=300)
            if r.returncode:
                sys.stdout.write(r.stderr)
                raise SystemExit("FAIL: %s=%r: exit %d" % (SWITCH, value, r.returncode))
            run = (r.stdout.splitlines(), [int(x) for x in r.stderr.split()])
            if on in runs and runs[on] != run:
                raise SystemExit("FAIL: %s=%r: not the run the other %s cases made" % (SWITCH, value, "on" if on else "off"))
            runs[on] = run
        print("%s unset, 0, off, No, 1, yes, 2 and 0 again: the answers expected, read once" % SWITCH)
        (a, (gets_off, bytes_off, calls, multi)), (b, (gets_on, bytes_on, _, _)) = runs[0], runs[1]
        if a != b:
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            print("FAIL: recording %d differs: %r (one at a time) vs %r (room first)" % (
                at, a[at] if at < len(a) else None, b[at] if at < len(b) else None))
            sys.exit(1)
        if len(a) != 3000 or multi < 1000:
            print("FAIL: %d recordings, %d calls of several" % (len(a), multi))
            sys.exit(1)
        if gets_on >= gets_off:
            print("FAIL: segments asked for: %d one at a time, %d with the room first" % (gets_off, gets_on))
            sys.exit(1)
        print("%d recordings the same (%d calls, %d of several); segments asked for: %d (%d bytes) one at a time, "
              "%d (%d bytes) with the room first" % (len(a), calls, multi, gets_off, bytes_off, gets_on, bytes_on))
        print("PASS: a call of several recordings makes the same recordings with its room made first")


if __name__ == "__main__":
    main()
