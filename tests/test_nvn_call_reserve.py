"""A call of several recordings given its room first (HOS_NVN_CALL_RESERVE unset or 1, host/nvn_native.c inline_recordings)
makes the same recordings as copying them one at a time with the segment grown for each that does not fit (=0), with
fewer segments made to grow; what it checks is what it copies, and a recording released while it makes its room stops it.

The real recording path cut out of the source with tests/srccut.py: the command buffers' slot table, Initialize and
Finalize (cmd_release), cmd_reserve_rec, cmd_alloc, AddControlMemory, the recording copies' table with its live-handle
set, release and deferred free (release_copies, free_dead_copies), BeginRecording, EndRecording, the watches,
check_handle, called_size, inline_recording, call_reserve_on, inline_recordings, CallCommands and CopyCommands; over a
malloc pool that counts the segments asked for and poisons a recording copy it is given back (kept until the end).

- run: twelve command buffers record 3,000 recordings, a few records or thousands, calling 1 to 6 earlier recordings at a
  time (empty ones too, up to 64 KiB each) through CallCommands and CopyCommands, command buffers initialized anew; with
  the switch on and off every recording's bytes and each command buffer's command memory counts are the same, and fewer
  segments are asked for with it on. The switch's first read is the first call of several; afterwards the variable is
  set the other way and the answer stays (read once). Unset, 0, off, No, false, empty, 1, yes, 2 (not an off word: on)
  and 0 again, each in a process of its own with the variable set (or removed) in the child's environment.
- first, for CallCommands and for CopyCommands: a call of one recording first (the switch is not read; the variable is
  then set), then a call of three 48 KiB recordings into a 64 KiB segment: two growths one at a time, one with the room
  first; the caller's bytes are the records as written, its command memory counts as computed; the counts for the
  recordings' log line (seg_grows, calls_reserved) agree.
- bad: a later handle that is not live stops the call (not a live recording); with the switch on nothing of the call was
  copied, off the earlier ones were, as on main.
- huge: a live handle claiming 2^63 bytes, alone, twice or after a small one: the call stops (more than ... bytes)
  instead of wrapping its sum or doubling a capacity through zero.
- args: a count with no array, and a negative count, stop with the call's diagnostic; a count of 0 reads nothing.
- pin, for CallCommands and for CopyCommands, while the call makes its room: (array) the game's array is changed to
  another live handle: the call copies the recordings it checked; (release) the called recordings' control memory is
  added again (released) and another AddControlMemory runs with the replay past them: they are freed then (nothing
  holds them), and the call stops at its second check of them (not a live recording) with nothing copied, as main would.
- race: eight threads read the switch for the first time together, the variable reader answering each differently: every
  thread gets one answer (a separate build of call_reserve_on with its reader replaced).

python -I -B tests/test_nvn_call_reserve.py [--cc <C compiler>]   (default: $CC, a command with its arguments too; else
on Windows LONGSHOT_MINGW's clang or the clone's llvm-mingw; else clang, gcc or cc)
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from compiler_command import parse_compiler   # noqa: E402
from srccut import block, between   # noqa: E402

SWITCH = "HOS_NVN_CALL_RESERVE"
# (the switch in each run's environment, None: removed; and the answer it gives: on unless an off word)
CASES = ((None, 1), ("0", 0), ("off", 0), ("No", 0), ("false", 0), ("1", 1), ("yes", 1), ("2", 1), ("0", 0))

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
static void AcquireSRWLockShared(SRWLOCK *l) { (void)l; }
static void ReleaseSRWLockShared(SRWLOCK *l) { (void)l; }
static LONG InterlockedIncrement(volatile LONG *v) { return ++*v; }
static LONG64 InterlockedAdd64(volatile LONG64 *v, LONG64 d) { return *v += d; }
static LONG64 InterlockedIncrement64(volatile LONG64 *v) { return ++*v; }
static LONG64 InterlockedDecrement64(volatile LONG64 *v) { return --*v; }
static nvn_cmd *probe;   /* (die says how much this command buffer had recorded) */
static void die(const char *fmt, ...) {
    va_list a;
    va_start(a, fmt);
    fputs("die: ", stderr);
    vfprintf(stderr, fmt, a);
    va_end(a);
    fprintf(stderr, " (probe %lld)\n", probe ? (long long)probe->cmd_used : -1ll);
    exit(3);
}
static void *hos_xmalloc(size_t s, const char *what) { void *p = malloc(s); if (!p) die("%s", what); return p; }
static void *hos_xcalloc(size_t n, size_t s, const char *what) { void *p = calloc(n, s); if (!p) die("%s", what); return p; }
static void *hos_xrealloc(void *o, size_t s, const char *what) { void *p = realloc(o, s); if (!p) die("%s", what); return p; }
static void hos_log(const char *fmt, ...) { (void)fmt; }
#define HOS_LOG_DEBUG 3
static void hos_log_at(int level, const char *fmt, ...) { (void)level, (void)fmt; }
static int hos_vcore_away(void) { return 0; }
static void hos_vcore_back(void) {}
static int64_t hos_now_ns(void) { return 0; }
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
/* (guest memory: 1 MiB from A64_MEM; guest addresses are offsets in it) */
#define GUEST (1u << 20)
static uint8_t *A64_MEM;
static void *gw(uint64_t a, uint64_t n) {
    if (a >= GUEST || n > GUEST - a) die("guest memory %#llx + %#llx is outside the guest window", (unsigned long long)a, (unsigned long long)n);
    return A64_MEM + a;
}
#define G64(a) (*(uint64_t *)gw((a), 8))
typedef struct { uint64_t x[32]; } Ctx;
#define NV(name) static void n_##name(Ctx *c, void *u_)
#define P(i) ((void *)(c->x[i] ? gw(c->x[i], 1) : NULL))
#define PN(i, n) ((void *)(c->x[i] ? gw(c->x[i], (n)) : NULL))
#define I(i) ((int)c->x[i])
#define U64(i) (c->x[i])
#define RET(v) (c->x[0] = (uint64_t)(v))
#define CB(p) ((nvn_cmd *)(p))
#define OP_RESERVE 24
static uint64_t h2g(const void *p) { return p ? (uint64_t)((const uint8_t *)p - A64_MEM) : 0; }
/* (the replay: every submit pushed is replayed) */
uint64_t rx_nvn_pushed(void) { return 0; }
uint64_t rx_nvn_replayed(void) { return 0; }
static uint64_t held_count(void) { return 0; }
static size_t sweep_overwritten_copies(void) { return 0; }
/* (the pool: the heap, counting the recording segments asked for (seg_hook runs at the next one); a recording copy
   given back is poisoned and kept, so a read of it after its free shows, and freed at the end) */
#define POOL_MAX 26
#define COPY_CLASS (POOL_MAX + 2)
static long long seg_gets, seg_got_bytes, copies_freed;
static void (*seg_hook)(void);
static void **freed;
static size_t nfreed;
static int pool_off(void) { return 1; }
static unsigned pool_class(size_t n) { (void)n; return POOL_MAX + 1; }
static void *pool_get(size_t n, unsigned *cls, const char *what) {
    const int copy = !strcmp(what, "native NVN: recording copy");
    *cls = copy ? COPY_CLASS : POOL_MAX + 1;
    if (!strcmp(what, "native NVN: recording buffer")) {
        seg_gets++, seg_got_bytes += (long long)n;
        if (seg_hook) {
            void (*f)(void) = seg_hook;
            seg_hook = NULL;
            f();
        }
    }
    return hos_xmalloc(n, what);
}
static void pool_put(void *b, unsigned cls) {
    if (cls != COPY_CLASS) {
        free(b);
        return;
    }
    uint64_t bytes;   /* (a copy: its prefix is magic, bytes, class) */
    memcpy(&bytes, (uint8_t *)b + 8, 8);
    memset(b, 0xEE, (size_t)bytes);
    freed = (void **)hos_xrealloc(freed, (nfreed + 1) * sizeof *freed, "freed");
    freed[nfreed++] = b;
    copies_freed++;
}
"""

DRIVER = r"""
@CODE@
#define CMD_AT 0x1000u    /* (the command buffers) */
#define ARR_AT 0x8000u    /* (a call's handles) */
#define CTL_AT 0x10000u   /* (control memory) */
static nvn_cmd *cmd(int i) { return (nvn_cmd *)(A64_MEM + CMD_AT) + i; }
static uint64_t *arr(void) { return (uint64_t *)(A64_MEM + ARR_AT); }
static Ctx cx;
static void initialize(nvn_cmd *o) { cx.x[0] = h2g(o); n_nvnCommandBufferInitialize(&cx, NULL); }
static void finalize(nvn_cmd *o) { cx.x[0] = h2g(o); n_nvnCommandBufferFinalize(&cx, NULL); }
static void begin(nvn_cmd *o) { cx.x[0] = h2g(o); n_nvnCommandBufferBeginRecording(&cx, NULL); }
static uint64_t end(nvn_cmd *o) { cx.x[0] = h2g(o); n_nvnCommandBufferEndRecording(&cx, NULL); return cx.x[0]; }
static void add_ctl(nvn_cmd *o, uint64_t at, uint64_t size) {
    cx.x[0] = h2g(o), cx.x[1] = at, cx.x[2] = size;
    n_nvnCommandBufferAddControlMemory(&cx, NULL);
}
/* a call through CallCommands (api 0) or CopyCommands (1) of n handles from the guest array at `at` */
static void call_at(int api, nvn_cmd *o, int n, uint64_t at) {
    cx.x[0] = h2g(o), cx.x[1] = (uint64_t)(uint32_t)n, cx.x[2] = at;
    if (api) n_nvnCommandBufferCopyCommands(&cx, NULL);
    else n_nvnCommandBufferCallCommands(&cx, NULL);
}
typedef struct { uint8_t *p; size_t n, cap; } buf;
static void put(buf *b, const void *p, size_t n) {
    if (b->n + n > b->cap) b->cap = (b->n + n) * 2, b->p = (uint8_t *)hos_xrealloc(b->p, b->cap, "buf");
    memcpy(b->p + b->n, p, n);
    b->n += n;
}
static uint64_t rs = 0x243F6A8885A308D3ull;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
/* count records on o of size bytes (0: 8 to 320 at random), their contents at random; the bytes written also to *e */
static void records(nvn_cmd *o, int count, uint32_t size, buf *e) {
    for (int i = 0; i < count; i++) {
        const uint32_t sz = size ? size : 8 * (1 + (uint32_t)(rnd() % 40));
        uint8_t *p = cmd_alloc(o, sz);
        put_hdr(p, NOP_DRAW + (uint32_t)(rnd() % 8), sz);
        for (uint32_t b = 8; b < sz; b++) p[b] = (uint8_t)rnd();
        if (e) put(e, p, sz);
    }
}
static uint64_t recording(nvn_cmd *o, int count, uint32_t size, buf *e) { begin(o); records(o, count, size, e); return end(o); }
/* a handle's records, BEGIN and END left out */
static const uint8_t *body(uint64_t h, size_t *n) {
    *n = (size_t)(((const uint64_t *)(uintptr_t)h)[-2] - 24 - 16);   /* (the prefix: magic, bytes, class) */
    return (const uint8_t *)(uintptr_t)h + 8;
}
static void same(const char *what, uint64_t h, const buf *e) {
    size_t n;
    const uint8_t *p = body(h, &n);
    if (n != e->n || memcmp(p, e->p, n)) {
        fprintf(stderr, "FAIL: %s: %zu bytes recorded, %zu expected%s\n", what, n, e->n, n == e->n ? " (contents differ)" : "");
        exit(4);
    }
}
static void fail(const char *what) { fprintf(stderr, "FAIL: %s\n", what); exit(4); }
static const char *api_name(int api) { return api ? "CopyCommands" : "CallCommands"; }
#define NCMD 12
#define NLIB 512
static uint64_t fnv(const uint8_t *p, size_t n) {
    uint64_t h = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < n; i++) h = (h ^ p[i]) * 0x100000001b3ull;
    return h;
}
/* the 3,000-recording run: each recording's command buffer, size, hash and counts on stdout; the segments asked for and
   the calls on stderr */
static void run(int want, int recordings) {
    static uint64_t lib[NLIB];   /* (the recordings made so far that may be called: the last NLIB) */
    int nlib = 0;
    long long calls = 0, multi = 0;
    for (int i = 0; i < NCMD; i++) initialize(cmd(i));
    for (int k = 0; k < recordings; k++) {
        const int which = (int)(rnd() % NCMD);
        nvn_cmd *o = cmd(which);
        if (rnd() % 100 == 0) initialize(o);   /* (initialized anew: its segment back, a new one from 64 KiB) */
        begin(o);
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
                const int n = 1 + (int)(rnd() % 6);
                for (int j = 0; j < n; j++) arr()[j] = lib[(nlib - 1 - (int)(rnd() % (uint64_t)(nlib < 64 ? nlib : 64))) % NLIB];
                call_at((int)(rnd() % 2), o, n, ARR_AT);
                calls++, multi += n > 1;
                continue;
            }
            records(o, 1, 0, NULL);
        }
        const uint64_t copy = end(o);
        size_t n;
        const uint8_t *p = body(copy, &n);
        printf("%d %zu %llx %llu %llu\n", which, n, (unsigned long long)fnv(p, n), (unsigned long long)o->cmd_used,
               (unsigned long long)o->hw_used);
        if (n <= (64u << 10)) {   /* (callable: up to 64 KiB, kept; the one it pushes out freed) */
            uint64_t *slot = &lib[nlib++ % NLIB];
            if (nlib > NLIB) free((uint64_t *)(uintptr_t)*slot - 3);
            *slot = copy;
        } else {
            free((uint64_t *)(uintptr_t)copy - 3);
        }
    }
    read_once(call_reserve_on, "HOS_NVN_CALL_RESERVE", want);   /* (its first read was the run's first call of several) */
    for (int i = 0; i < NCMD; i++) finalize(cmd(i));
    for (int i = 0; i < (nlib < NLIB ? nlib : NLIB); i++) free((uint64_t *)(uintptr_t)lib[i] - 3);
    fprintf(stderr, "%lld %lld %lld %lld\n", seg_gets, seg_got_bytes, calls, multi);
}
/* one recording, then three of 48 KiB called at once into the 64 KiB segment of a command buffer initialized anew */
static void first(int api, int want) {
    nvn_cmd *a = cmd(0), *b = cmd(1);
    initialize(a), initialize(b);
    buf e = {0};
    const uint64_t h0 = recording(a, 4, 64, &e);
    for (int i = 0; i < 3; i++) arr()[1 + i] = recording(a, 48, 1024, &e);
    arr()[0] = h0;
    begin(b);
    call_at(api, b, 1, ARR_AT);   /* (one handle: the switch is not read) */
    set_env("HOS_NVN_CALL_RESERVE", want ? "1" : "0");
    const long long g0 = seg_gets, grows0 = seg_grows, reserved0 = calls_reserved;
    call_at(api, b, 3, ARR_AT + 8);
    const long long grew = seg_gets - g0;
    if (seg_grows - grows0 != grew || calls_reserved - reserved0 != want) {   /* (the recordings' log line's counts) */
        fprintf(stderr, "FAIL: %s: %lld growths and %lld calls given their room counted, %lld and %d expected\n",
                api_name(api), (long long)(seg_grows - grows0), (long long)(calls_reserved - reserved0), grew, want);
        exit(4);
    }
    const uint64_t hb = end(b);
    same(api_name(api), hb, &e);
    if (b->cmd_used != 16 + e.n || b->hw_used != e.n) {
        fprintf(stderr, "FAIL: %s: command memory used %llu (%llu as the hardware's), %zu (%zu) expected\n", api_name(api),
                (unsigned long long)b->cmd_used, (unsigned long long)b->hw_used, 16 + e.n, e.n);
        exit(4);
    }
    if (grew != (want ? 1 : 2)) {
        fprintf(stderr, "FAIL: %s with the switch %s: the segment grew %lld times, %d expected\n", api_name(api),
                want ? "on" : "off", grew, want ? 1 : 2);
        exit(4);
    }
    read_once(call_reserve_on, "HOS_NVN_CALL_RESERVE", want);
    finalize(a), finalize(b);
    free(e.p);
    printf("%s: grew %lld\n", api_name(api), grew);
}
/* a call whose third handle is not live (a copy's prefix, magic included, that EndRecording never made) */
static void bad(int api) {
    nvn_cmd *a = cmd(0), *b = cmd(1);
    initialize(a), initialize(b);
    arr()[0] = recording(a, 4, 64, NULL);
    arr()[1] = recording(a, 4, 64, NULL);
    static uint64_t fake[3 + 1 + 8 + 1] = {COPY_MAGIC, 24 + 8 + 64 + 8};
    arr()[2] = (uint64_t)(uintptr_t)(fake + 3);
    begin(b);
    probe = b;
    call_at(api, b, 3, ARR_AT);
    fail("a handle that is not live was called");
}
/* a live handle claiming 2^63 bytes: alone (n 1), twice (2), after a small recording (3) */
static void huge(int api, int n) {
    nvn_cmd *a = cmd(0), *b = cmd(1);
    initialize(a), initialize(b);
    static uint64_t big[3 + 2] = {COPY_MAGIC, 1ull << 63};
    const uint64_t h = (uint64_t)(uintptr_t)(big + 3);
    AcquireSRWLockExclusive(&copy_lock);
    live_handle_add(h);
    ReleaseSRWLockExclusive(&copy_lock);
    arr()[0] = recording(a, 4, 64, NULL);
    arr()[1] = arr()[2] = h;
    begin(b);
    call_at(api, b, n, n == 3 ? ARR_AT : ARR_AT + 8);
    fail("a call of more bytes than a segment holds went through");
}
/* a call's count and array: n handles at ARR_AT, or at no address (null 1) */
static void args(int api, int n, int null) {
    nvn_cmd *b = cmd(1);
    initialize(b);
    begin(b);
    call_at(api, b, n, null ? 0 : ARR_AT);
    finalize(b);
    printf("%s of %d handles%s: nothing read\n", api_name(api), n, null ? " at no address" : "");
}
/* while the call makes its room: the game's array changed (release 0), or the recordings released and freed (release 1) */
static uint64_t pin_other;
static int pin_release;
static void pin_hook(void) {
    if (!pin_release) {
        arr()[1] = pin_other;
        return;
    }
    add_ctl(cmd(0), CTL_AT, 0x1000);            /* (h1, h2's control memory added again: they are released) */
    add_ctl(cmd(3), CTL_AT + 0x1000, 0x1000);   /* (another AddControlMemory: frees what the replay has passed) */
    if (copies_freed != 2) {
        fprintf(stderr, "FAIL: %lld copies freed by the AddControlMemory after their release, 2 expected\n", copies_freed);
        exit(4);
    }
}
static void pin(int api, int release) {
    nvn_cmd *a = cmd(0), *b = cmd(1), *d = cmd(2);
    for (int i = 0; i < 4; i++) initialize(cmd(i));
    add_ctl(a, CTL_AT, 0x1000);
    buf e = {0};
    arr()[0] = recording(a, 40, 1024, &e);
    arr()[1] = recording(a, 40, 1024, &e);
    pin_other = recording(d, 40, 1024, NULL);
    begin(b);
    probe = b;
    pin_release = release;
    seg_hook = pin_hook;
    call_at(api, b, 2, ARR_AT);
    if (seg_hook) fail("the call made no room");
    if (release) fail("a call copied recordings released while it made its room");
    same(api_name(api), end(b), &e);
    for (int i = 0; i < 4; i++) finalize(cmd(i));
    free(e.p);
    printf("%s: the recordings checked copied though the game's array changed\n", api_name(api));
}
int main(int argc, char **argv) {
    A64_MEM = (uint8_t *)hos_xcalloc(1, GUEST, "guest");
    const char *mode = argc > 1 ? argv[1] : "";
    const int a1 = argc > 2 ? atoi(argv[2]) : 0, a2 = argc > 3 ? atoi(argv[3]) : 0, a3 = argc > 4 ? atoi(argv[4]) : 0;
    if (!strcmp(mode, "run")) run(a1, a2);
    else if (!strcmp(mode, "first")) first(a1, a2);
    else if (!strcmp(mode, "bad")) bad(a1);
    else if (!strcmp(mode, "huge")) huge(a1, a2);
    else if (!strcmp(mode, "args")) args(a1, a2, a3);
    else if (!strcmp(mode, "pin")) pin(a1, a2);
    else return 1;
    free(A64_MEM);
    return 0;
}
"""

# (call_reserve_on alone, its variable reader replaced: each caller gets a different answer once all have come in)
RACE = r"""
#include <stdint.h>
#include <stdio.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <pthread.h>
#include <sched.h>
#endif
#define NRACE 8
static int arrived;
static int race_reader(const char *name) {
    (void)name;
    const int k = __atomic_fetch_add(&arrived, 1, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&arrived, __ATOMIC_ACQUIRE) < NRACE) {
#ifdef _WIN32
        SwitchToThread();
#else
        sched_yield();
#endif
    }
    return k & 1;
}
#define env_on(name) race_reader(name)
#define env_on_or(name, def) race_reader(name)
@CODE@
static int got[NRACE];
static void racer(int i) { got[i] = call_reserve_on(); }
#ifdef _WIN32
static DWORD WINAPI entry(LPVOID a) { racer((int)(intptr_t)a); return 0; }
#else
static void *entry(void *a) { racer((int)(intptr_t)a); return NULL; }
#endif
int main(void) {
#ifdef _WIN32
    HANDLE t[NRACE];
    for (int i = 0; i < NRACE; i++) if (!(t[i] = CreateThread(NULL, 0, entry, (LPVOID)(intptr_t)i, 0, NULL))) return 2;
    for (int i = 0; i < NRACE; i++) WaitForSingleObject(t[i], INFINITE), CloseHandle(t[i]);
#else
    pthread_t t[NRACE];
    for (int i = 0; i < NRACE; i++) if (pthread_create(&t[i], NULL, entry, (void *)(intptr_t)i)) return 2;
    for (int i = 0; i < NRACE; i++) pthread_join(t[i], NULL);
#endif
    for (int i = 0; i < NRACE; i++)
        if (got[i] != got[0]) { fprintf(stderr, "FAIL: thread %d got %d, thread 0 got %d\n", i, got[i], got[0]); return 4; }
    if (arrived != NRACE) { fprintf(stderr, "FAIL: the variable read %d times\n", arrived); return 4; }
    printf("%d threads, one answer: %d\n", NRACE, got[0]);
    return 0;
}
"""


def fixture():
    nvn = (ROOT / "host" / "nvn_native.c").read_text(encoding="utf-8")
    table = nvn.rindex("typedef struct {", 0, nvn.index("} cmd_rec;"))   # (the slot table: cmd_rec to cmd_slot)
    pieces = [
        nvn[table:nvn.index("static cmd_rec *cmd_slot(", table)],
        block(nvn, "static cmd_rec *cmd_slot("),
        block(nvn, "static cmd_rec *cmd_adopt("),
        block(nvn, "static cmd_rec *cmd_host("),
        between(nvn, "static volatile LONG64 seg_bytes", "static void cmd_release("),
        between(nvn, "static void cmd_release(", "NV(nvnCommandBufferSetMemoryCallback)"),   # (Initialize, Finalize)
        between(nvn, "static void put_hdr(", "/* the game sums GetCommandMemoryUsed"),   # (cmd_reserve_rec, cmd_alloc)
        between(nvn, "typedef struct rec_node", "/* Copies whose control memory"),   # (copies, live set, release)
        between(nvn, "#define COPY_MARK ", "\n"),
        between(nvn, "#define SWEEP_EVERY ", "\n"),
        block(nvn, "NV(nvnCommandBufferAddControlMemory)"),
        between(nvn, "NV(nvnCommandBufferBeginRecording)", "NV(nvnCommandBufferIsRecording)"),   # (to EndRecording)
        between(nvn, "/* (longshot) Without copy_lock first", "/* records: payload after the header"),   # (the calls)
    ]
    return (PRELUDE + DRIVER.replace("@CODE@", "\n".join(pieces)),
            RACE.replace("@CODE@", block(nvn, "static int call_reserve_on(")))


def compiler(given):
    """--cc, else $CC (a command with its arguments too), else on Windows the configured llvm-mingw's clang
    (LONGSHOT_MINGW) or the clone's llvm-mingw folder, as run_all.py finds it, else clang, gcc or cc on PATH"""
    for c in (given, os.environ.get("CC")):
        if c:
            return parse_compiler(c)
    if os.name == "nt":
        for folder in (os.environ.get("LONGSHOT_MINGW", ""), str(ROOT / "llvm-mingw")):
            if folder and os.path.isfile(os.path.join(folder, "bin", "clang.exe")):
                return [os.path.join(folder, "bin", "clang.exe")]
    for n in ("clang", "gcc", "cc"):
        if shutil.which(n):
            return [shutil.which(n)]
    raise SystemExit("test_nvn_call_reserve: no C compiler (pass --cc or set CC)")


def child(exe, args, value, timeout=60):
    """exe's run with the switch set to value in its environment (None: removed)"""
    env = {k: v for k, v in os.environ.items() if k != SWITCH}
    if value is not None:
        env[SWITCH] = value
    try:
        return subprocess.run([str(exe)] + [str(a) for a in args], env=env, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit("FAIL: %s %s with %s=%r: still running after %d s" % (exe.name, " ".join(map(str, args)), SWITCH,
                                                                             value, timeout))


def passes(exe, args, value):
    r = child(exe, args, value)
    if r.returncode:
        sys.stdout.write(r.stdout + r.stderr)
        raise SystemExit("FAIL: %s with %s=%r: exit %d" % (" ".join(map(str, args)), SWITCH, value, r.returncode))
    return r


def stops(exe, args, value, says, probe=None):
    """the run stops through die, saying `says` (and with the probe command buffer's command memory used at probe)"""
    r = child(exe, args, value, timeout=30)
    died = [line for line in r.stderr.splitlines() if line.startswith("die: ")]
    if r.returncode != 3 or not died or says not in died[0] or (probe is not None and "(probe %d)" % probe not in died[0]):
        sys.stdout.write(r.stdout + r.stderr)
        raise SystemExit("FAIL: %s with %s=%r: exit %d, expected to stop saying %r%s" % (
            " ".join(map(str, args)), SWITCH, value, r.returncode, says, "" if probe is None else " with %d bytes" % probe))
    return died[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cc", help="C compiler command (default: $CC, else LONGSHOT_MINGW's or the clone's clang on "
                                     "Windows, else clang, gcc or cc)")
    args = parser.parse_args()
    cc = compiler(args.cc)
    calls_c, race_c = fixture()
    with tempfile.TemporaryDirectory(prefix="nvn-call-") as tmp:
        exe, race = Path(tmp) / "calls.exe", Path(tmp) / "race.exe"
        for name, text, out, extra in (("calls.c", calls_c, exe, []),
                                       ("race.c", race_c, race, [] if os.name == "nt" else ["-pthread"])):
            src = Path(tmp) / name
            src.write_text(text, encoding="utf-8")
            subprocess.run(cc + ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                 "-Wno-unused-parameter", "-Wno-unused-variable", "-I" + str(ROOT / "gpu" / "render"),
                                 "-I" + str(ROOT / "gpu" / "vk" / "compat"), str(src), "-o", str(out)] + extra,
                           check=True, timeout=180)
        runs = {}
        for value, on in CASES:
            r = passes(exe, ["run", on, 3000], value)
            run = (r.stdout.splitlines(), [int(x) for x in r.stderr.split()])
            if on in runs and runs[on] != run:
                raise SystemExit("FAIL: %s=%r: not the run the other %s cases made" % (SWITCH, value, "on" if on else "off"))
            runs[on] = run
        print("%s removed, 0, off, No, false, empty, 1, yes, 2 and 0 again: the answers expected at the first call of "
              "several, read once" % SWITCH)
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
        for api in (0, 1):
            for on in (0, 1):
                # (the variable first set the other way: a call of one recording that read it would keep that answer)
                print(passes(exe, ["first", api, on], "0" if on else "1").stdout.strip(), "(switch %s)" % ("on" if on else "off"))
            # (BEGIN 8 bytes, then the two live recordings' 4 records of 64 bytes each, when they were copied)
            stops(exe, ["bad", api], "1", "is not a live recording", probe=8)
            stops(exe, ["bad", api], "0", "is not a live recording", probe=8 + 2 * 256)
            print("%s: a later handle not live stops the call before any of it is copied (on), after the earlier ones "
                  "(off)" % ("CopyCommands" if api else "CallCommands"))
            print(passes(exe, ["pin", api, 0], "1").stdout.strip())
            stops(exe, ["pin", api, 1], "1", "is not a live recording", probe=8)
            for n, null in ((2, 1), (-1, 0)):
                stops(exe, ["args", api, n, null], "1", "handles")
            print(passes(exe, ["args", api, 0, 1], "1").stdout.strip())
        for value, n in (("1", 1), ("1", 2), ("1", 3), ("0", 2), ("0", 3)):
            stops(exe, ["huge", 0, n], value, "more than")
        print("a call of more than a segment holds stops, alone, twice, after a small one, on and off")
        for _ in range(5):
            r = subprocess.run([str(race)], capture_output=True, text=True, timeout=60)
            if r.returncode:
                sys.stdout.write(r.stdout + r.stderr)
                raise SystemExit("FAIL: threads reading the switch first together: exit %d" % r.returncode)
        print("five times: " + r.stdout.strip())
        print("PASS: a call of several recordings makes the same recordings with its room made first")


if __name__ == "__main__":
    main()
