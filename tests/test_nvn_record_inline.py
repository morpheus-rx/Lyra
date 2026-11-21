"""A recorded NVN command's room is checked inline, the segment grown off the straight line, and its header written once
(host/nvn_native.c cmd_reserve_rec, cmd_grow, cmd_alloc, rec): the bytes recorded and the command memory counts are those
of before.

The real command buffers' slot table, put_hdr, cmd_grow, cmd_reserve_rec, cmd_alloc, rec and its REC/RECN macros are
cut out of the source with tests/srccut.py and compiled with stand-ins: a malloc pool that fills each segment it gives
with 0xAB and counts them. Eight command buffers record 40,000 records at random: through REC and RECN (payloads of
constant and of variable size) and through cmd_alloc with the caller's own header, as BeginRecording, EndRecording,
the push constants and the uniform updates do; command buffers are initialized anew now and then. Checks:

- every segment holds exactly the records written, in order, each header {op, size} once, REC's payload zeroed but
  for what the caller wrote, across every growth of the segment (its bytes carried over);
- each command buffer's cmd_used, hw_used and last_rec are those of the records' sizes, rounded to 8;
- the segments' count and bytes (seg_count, seg_bytes) are what the pool gave;
- cmd_alloc leaves the header's bytes as they were (the caller writes it: no header written first and written over);
- the growth is a function of its own, out of line and cold, behind the inline test; rec is always inline.

python -I -B tests/test_nvn_record_inline.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's
clang, else clang, gcc or cc)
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
from srccut import block, between   # noqa: E402


ROOT = Path(__file__).resolve().parents[1]

PRELUDE = r"""
#include <stdarg.h>
#include <stddef.h>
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
static void die(const char *fmt, ...) { fprintf(stderr, "die: %s\n", fmt); exit(3); }
static void *hos_xcalloc(size_t n, size_t s, const char *what) { void *p = calloc(n, s); if (!p) die(what); return p; }
static void hos_log(const char *fmt, ...) { (void)fmt; }
#define OP_RESERVE 24
static uint8_t *A64_MEM;
static uint64_t h2g(const void *p) { return (uint64_t)((const uint8_t *)p - A64_MEM); }
/* (the pool: the heap, each segment filled with 0xAB, counted) */
#define POOL_MAX 26
static long long seg_gets, seg_puts, live_bytes;
static int pool_off(void) { return 1; }
static unsigned pool_class(size_t n) { (void)n; return POOL_MAX + 1; }
static void *pool_get(size_t n, unsigned *cls, const char *what) {
    *cls = POOL_MAX + 1;
    void *p = malloc(n + sizeof(size_t));
    if (!p) die(what);
    *(size_t *)p = n;
    memset((uint8_t *)p + sizeof(size_t), 0xAB, n);
    seg_gets++, live_bytes += (long long)n;
    return (uint8_t *)p + sizeof(size_t);
}
static void pool_put(void *b, unsigned cls) {
    (void)cls;
    size_t *h = (size_t *)b - 1;
    seg_puts++, live_bytes -= (long long)*h;
    free(h);
}
"""

DRIVER = r"""
@CODE@
static uint64_t rs = 0x243F6A8885A308D3ull;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
#define NCMD 8
/* (what each command buffer's segment must hold: the bytes expected since its start) */
static uint8_t *want[NCMD];
static size_t nwant[NCMD], capwant[NCMD];
static void expect(int k, const void *p, size_t n) {
    while (nwant[k] + n > capwant[k]) capwant[k] = capwant[k] ? capwant[k] * 2 : 4096, want[k] = (uint8_t *)realloc(want[k], capwant[k]);
    memcpy(want[k] + nwant[k], p, n);
    nwant[k] += n;
}
typedef struct { uint32_t a, b; uint64_t c; } small_t;          /* (a REC payload of constant size) */
typedef struct { uint32_t n, pad; uint64_t v[]; } list_t;        /* (a RECN payload of variable size) */
int main(void) {
    A64_MEM = (uint8_t *)calloc(1, 1 << 16);
    nvn_cmd *cmds = (nvn_cmd *)(A64_MEM + 4096);
    uint64_t used[NCMD] = {0};
    long long fresh = 0;
    for (int n = 0; n < 40000; n++) {
        const int k = (int)(rnd() % NCMD);
        nvn_cmd *o = &cmds[k];
        if (rnd() % 2000 == 0) {   /* (initialized anew: a new slot and segment; the old one left, as the game may) */
            memset(o, 0, sizeof *o);
            nwant[k] = 0, used[k] = 0, fresh++;
        }
        const uint64_t cmd0 = o->cmd_used;
        uint32_t sz;
        switch (rnd() % 3) {
        case 0: {
            small_t *s = REC(o, NOP_DRAW, small_t);
            sz = (uint32_t)((8 + sizeof(small_t) + 7) & ~7u);
            if (s->a || s->b || s->c) die("REC's payload not zeroed");
            s->a = (uint32_t)rnd(), s->c = rnd();
            const nvn_op_hdr h = {NOP_DRAW, sz};
            expect(k, &h, 8), expect(k, s, sizeof *s);
            break;
        }
        case 1: {
            const int cnt = 1 + (int)(rnd() % 300);
            list_t *l = RECN(o, NOP_DRAW + 1, list_t, v, cnt);
            const size_t payload = offsetof(list_t, v) + 8 * (size_t)cnt;
            sz = (uint32_t)((8 + payload + 7) & ~(size_t)7);
            for (size_t b = 0; b < payload; b++) if (((uint8_t *)l)[b]) die("RECN's payload not zeroed");
            l->n = (uint32_t)cnt;
            for (int i = 0; i < cnt; i += 7) l->v[i] = rnd();
            const nvn_op_hdr h = {NOP_DRAW + 1, sz};
            expect(k, &h, 8), expect(k, l, payload);
            const uint8_t zero[8] = {0};
            expect(k, zero, sz - 8 - payload);
            break;
        }
        default: {   /* (a caller that writes its own header: BEGIN, END, push constants, uniform updates) */
            const uint32_t ask = 8 + 4 * (uint32_t)(rnd() % 50);
            sz = (ask + 7) & ~7u;
            uint8_t *p = cmd_alloc(o, ask);
            for (int b = 0; b < 8; b++) if (p[b] != 0xAB) die("cmd_alloc wrote a header the caller writes again");
            put_hdr(p, NOP_DRAW + 2, sz);
            for (uint32_t b = 8; b < sz; b++) p[b] = (uint8_t)rnd();
            expect(k, p, sz);
            break;
        }
        }
        used[k] += sz;
        if (o->cmd_used != cmd0 + sz || o->cmd_used != used[k] || o->hw_used != used[k] || o->last_rec != sz)
            die("the command memory counts");
    }
    long long segs = 0, bytes = 0;
    for (int k = 0; k < NCMD; k++) {
        const cmd_rec *r = cmd_host(&cmds[k]);
        if ((size_t)(r->cur - r->seg) != nwant[k] || memcmp(r->seg, want[k], nwant[k])) {
            fprintf(stderr, "command buffer %d: %zu bytes recorded, %zu expected\n", k, (size_t)(r->cur - r->seg), nwant[k]);
            die("a segment does not hold the records written");
        }
        if (r->seg) segs++, bytes += (long long)(r->end - r->seg);
    }
    /* (seg_count counts every segment made; those of command buffers initialized anew are left, as here) */
    if (seg_count != seg_gets - seg_puts || seg_bytes != live_bytes) die("the segments' count and bytes");
    printf("40000 records in %lld segments now (%lld bytes), %lld asked for, %lld initialized anew\n", segs, bytes, seg_gets, fresh);
    return 0;
}
"""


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
    raise SystemExit("test_nvn_record_inline: no C compiler (pass --cc or set CC)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    args = parser.parse_args()
    cc = compiler(args.cc)
    nvn = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    grow = block(nvn, "static __attribute__((noinline, cold)) void cmd_grow(")
    reserve = block(nvn, "static inline void cmd_reserve_rec(")
    alloc = block(nvn, "static inline uint8_t *cmd_alloc(")
    rec = block(nvn, "static inline __attribute__((always_inline)) void *rec(")
    if "cmd_grow(o, need)" not in reserve or "pool_get(" in reserve:
        raise SystemExit("FAIL: cmd_reserve_rec is not the inline test in front of cmd_grow")
    if "put_hdr(" in alloc:
        raise SystemExit("FAIL: cmd_alloc writes a header its callers write again")
    for at in [m.start() for m in re.finditer(r"cmd_alloc\(o, ", nvn)]:
        if "put_hdr(p, " not in nvn[at:at + 400]:
            raise SystemExit("FAIL: a caller of cmd_alloc does not write its record's header: " + nvn[at:at + 60])
    table = nvn.rindex("typedef struct {", 0, nvn.index("} cmd_rec;"))   # (the slot table: cmd_rec to cmd_slot)
    pieces = [
        nvn[table:nvn.index("static cmd_rec *cmd_slot(", table)],
        block(nvn, "static cmd_rec *cmd_slot("),
        block(nvn, "static cmd_rec *cmd_adopt("),
        block(nvn, "static cmd_rec *cmd_host("),
        between(nvn, "static volatile LONG64 seg_bytes, seg_count;", "\n"),
        block(nvn, "static void put_hdr("),
        grow, reserve, alloc, rec,
        between(nvn, "#define REC(o, OP, T) ", "\n"),
        between(nvn, "#define RECN(o, OP, T, ARR, N) ", "\n"),
    ]
    with tempfile.TemporaryDirectory(prefix="nvn-record-") as tmp:
        src, exe = Path(tmp) / "record.c", Path(tmp) / "record.exe"
        src.write_text(PRELUDE + DRIVER.replace("@CODE@", "\n".join(pieces)), encoding="utf-8")
        # (-Wno-unused-variable: the slot table's free list is cut whole, and cmd_release, which grows it, is not)
        subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-Wno-unused-parameter", "-Wno-unused-variable", "-I" + str(ROOT / "gpu" / "render"), str(src),
                        "-o", str(exe)],
                       check=True, timeout=180)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
        sys.stdout.write(r.stdout)
        if r.returncode:
            sys.stdout.write(r.stderr)
            raise SystemExit("FAIL: exit %d" % r.returncode)
    print("PASS: records' room checked inline, the segment grown out of line, each header written once, the same bytes")


if __name__ == "__main__":
    main()
