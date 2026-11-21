/* HOS_CHAIN=<path> (diagnostic): the guest threads' blocks and wake-ups, for the frame's critical path.

   While <path>.go exists, every wait that blocks (events, semaphores, message queues, mutexes, condition variables,
   multi-waits), every signal that can end one, every guest sleep and every present is recorded with the time, the
   thread, the object's guest address and the guest caller (lr). When <path>.go goes away (or the buffer is full,
   about 2 million records, 64 MB), the records go to <path>. scripts/perf.py chain walks each frame back from its present:
   the thread that ran, the wait that stopped it, the signal that ended that wait and the thread that sent it, and so
   on to the frame before; it prints how much of the frame each thread's running time, the wake-ups and the sleeps
   take, and with HOS_SAMPLE_ALL samples of the same run, the functions on that path.

   Off (no HOS_CHAIN): one load and a branch per wait and signal (hos_chain_on).

   One recording a run. The recorder thread opens it when <path>.go appears and closes it when <path>.go is gone or every
   slot is taken; then it writes the file and ends. A note takes its slot and the recorder closes with one atomic, state:
   the slots taken, with CHAIN_CLOSED set while the recording is closed (before it opens and after it ends). So a note
   either has its slot before the close, and the file waits for it, or takes none. hos_chain_on only spares the waits the
   call (set after the open, cleared at the close and by the note that takes the last slot; read relaxed).
   A note stores its record's kind last (release); at the close the writer waits (acquire) for the kind of every slot
   taken, at most 5 s in all, then leaves out the records still not filled in (the log says how many) and keeps the
   others. Names: each note keeps its thread's current name (hos_thread_name: a kept name, never freed or written over)
   in the recorder's own table, so the file names a thread that has exited since, and never reads a HosThread. */
#include "hos.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

int hos_chain_on;

typedef struct {   /* (32 bytes; scripts/profiling/chain.py reads them as "<qQQHB5x") */
    int64_t t;          /* hos_now_ns */
    uint64_t key, lr;   /* the object's guest address (a sleep: its length in ns), the guest caller */
    uint16_t thread;    /* index into names */
    uint8_t kind;       /* HOS_CHAIN_* */
    uint8_t pad[5];
} ChainRec;

enum { CHAIN_CAP = 2 << 20, CHAIN_THREADS = 1 << 16 };   /* (CHAIN_THREADS: every index ChainRec.thread can hold) */
#define CHAIN_CLOSED (1ull << 63)
static ChainRec *recs;
static const char **names;   /* per thread index: its name at its latest note; NULL: a host thread (no HosThread) */
static uint64_t state = CHAIN_CLOSED;   /* slots taken | CHAIN_CLOSED (see above) */
static uint32_t nthreads;   /* thread indexes given out; a thread past CHAIN_THREADS records nothing */
static _Thread_local int my_index = -1;   /* -1: none yet, -2: past CHAIN_THREADS */

void hos_chain_note(int kind, uint64_t key, uint64_t lr) {
    if (!__atomic_load_n(&hos_chain_on, __ATOMIC_RELAXED)) return;
    if (my_index == -1) {
        const uint32_t k = __atomic_fetch_add(&nthreads, 1, __ATOMIC_RELAXED);
        my_index = k < CHAIN_THREADS ? (int)k : -2;
    }
    if (my_index < 0) return;
    const uint64_t s = __atomic_fetch_add(&state, 1, __ATOMIC_ACQUIRE);   /* (acquire: the open's release, recs and names) */
    if ((s & CHAIN_CLOSED) || s >= CHAIN_CAP) return;
    if (s == CHAIN_CAP - 1) __atomic_store_n(&hos_chain_on, 0, __ATOMIC_RELAXED);   /* (the last slot) */
    HosThread *self = hos_self();
    const char *name = self ? hos_thread_name(self) : NULL;
    if (__atomic_load_n(&names[my_index], __ATOMIC_RELAXED) != name)   /* (only this thread stores it) */
        __atomic_store_n(&names[my_index], name, __ATOMIC_RELEASE);
    if (!lr) {
        Ctx *c = hos_ctx();
        lr = c ? c->x[30] : 0;
    }
    ChainRec *r = &recs[s];
    r->t = hos_now_ns();
    r->key = key;
    r->lr = lr;
    r->thread = (uint16_t)my_index;
    __atomic_store_n(&r->kind, (uint8_t)kind, __ATOMIC_RELEASE);   /* (last: a record whose kind is set is whole) */
}

/* The file, from the n slots taken before the close: <path>.tmp, then renamed to <path> once it is all written and closed,
   so a failed write (a full disk) leaves no file and no earlier recording replaced. 1: every slot was whole, so no note
   uses recs or names any more */
static int chain_write(const char *path, uint64_t n) {
    const int64_t give_up = hos_now_ns() + 5000000000ll;
    uint64_t *miss = NULL;   /* the slots still not filled in after 5 s, in order */
    size_t nmiss = 0, cap = 0;
    int late = 0;   /* (past the 5 s: each slot looked at once, not waited for) */
    for (uint64_t i = 0; i < n; i++)
        while (!__atomic_load_n(&recs[i].kind, __ATOMIC_ACQUIRE)) {
            if (!late && hos_now_ns() <= give_up) { Sleep(1); continue; }
            late = 1;
            if (nmiss == cap) {
                uint64_t *more = (uint64_t *)realloc(miss, (cap = cap ? 2 * cap : 64) * sizeof *miss);
                if (!more) {
                    free(miss);
                    hos_log("chain: no memory to write %s: no file written", path);
                    return 0;
                }
                miss = more;
            }
            miss[nmiss++] = i;
            break;
        }
    const size_t len = strlen(path);
    char *tmp = (char *)malloc(len + sizeof ".tmp");
    FILE *f = NULL;
    if (tmp) {
        memcpy(tmp, path, len);
        memcpy(tmp + len, ".tmp", sizeof ".tmp");
        f = fopen(tmp, "wb");
    }
    int ok = f && fputs("HOSCHAIN1\n", f) >= 0;
    const uint32_t took = __atomic_load_n(&nthreads, __ATOMIC_RELAXED);
    const int nt = took < CHAIN_THREADS ? (int)took : CHAIN_THREADS;
    for (int i = 0; i < nt && ok; i++) {
        char name[64];
        const char *s = __atomic_load_n(&names[i], __ATOMIC_ACQUIRE);   /* (a kept name: its bytes stay as they are) */
        if (s) snprintf(name, sizeof name, "%s", s);
        else snprintf(name, sizeof name, "host-%d", i);   /* (a host thread: the vsync timer, the renderer's) */
        /* (scripts/profiling/chain.py splits a line at its first two spaces: no space, tab or control byte in a name,
           and never an empty one) */
        for (unsigned char *q = (unsigned char *)name; *q; q++) if (*q <= ' ' || *q == 0x7f) *q = '_';
        if (!name[0]) snprintf(name, sizeof name, "thread-%d", i);
        ok = fprintf(f, "thread %d %s\n", i, name) > 0;
    }
    ok = ok && fprintf(f, "records %llu\n", (unsigned long long)(n - nmiss)) > 0;
    for (size_t m = 0, a = 0; m <= nmiss && ok; m++) {   /* (the runs of whole records between the ones left out) */
        const uint64_t b = m < nmiss ? miss[m] : n;
        if (b > a) ok = fwrite(recs + a, sizeof *recs, (size_t)(b - a), f) == (size_t)(b - a);
        a = b + 1;
    }
    if (f && fclose(f)) ok = 0;
    if (ok && !MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING)) ok = 0;
    if (!ok) {
        if (f) remove(tmp);
        hos_log("chain: cannot write %s: no file written", path);
    } else {
        if (nmiss)
            hos_log("chain: %llu of %llu records still not filled in after 5 s: left out of the file",
                    (unsigned long long)nmiss, (unsigned long long)n);
        if (took > CHAIN_THREADS)
            hos_log("chain: %lu threads past the first %d: their records left out", (unsigned long)(took - CHAIN_THREADS),
                    CHAIN_THREADS);
        hos_log("chain: %llu records of %d threads written to %s", (unsigned long long)(n - nmiss), nt, path);
    }
    free(tmp);
    free(miss);
    return nmiss == 0;
}

/* <path>.go: 1 there, 0 gone, -1 not known (another error: a marker another process holds is not taken for gone) */
static int marker(const char *go) {
    if (GetFileAttributesA(go) != INVALID_FILE_ATTRIBUTES) return 1;
    const DWORD e = GetLastError();
    return e == ERROR_FILE_NOT_FOUND || e == ERROR_PATH_NOT_FOUND ? 0 : -1;
}

static DWORD WINAPI chain_thread(void *p) {
    const char *path = (const char *)p;
    const size_t len = strlen(path);
    char *go = (char *)malloc(len + sizeof ".go");
    if (!go) { hos_log("chain: no memory: no recording"); return 0; }
    memcpy(go, path, len);
    memcpy(go + len, ".go", sizeof ".go");
    while (marker(go) != 1) Sleep(100);
    recs = (ChainRec *)calloc(CHAIN_CAP, sizeof *recs);
    names = (const char **)calloc(CHAIN_THREADS, sizeof *names);
    if (!recs || !names) {
        hos_log("chain: no memory for the records: no recording");
        free(recs);
        free(names);
        free(go);
        return 0;
    }
    hos_log("chain: recording (%s)", path);
    __atomic_store_n(&state, 0, __ATOMIC_RELEASE);   /* (open: a note's acquire that takes a slot sees recs and names) */
    __atomic_store_n(&hos_chain_on, 1, __ATOMIC_RELAXED);
    while (marker(go) != 0 && __atomic_load_n(&state, __ATOMIC_RELAXED) < CHAIN_CAP) Sleep(100);
    const uint64_t n = __atomic_fetch_or(&state, CHAIN_CLOSED, __ATOMIC_ACQ_REL);   /* (the slots taken before it) */
    __atomic_store_n(&hos_chain_on, 0, __ATOMIC_RELAXED);
    if (chain_write(path, n < CHAIN_CAP ? n : CHAIN_CAP)) {
        free(recs);
        free(names);
    }   /* (else a note still filling its record uses them: kept) */
    free(go);
    return 0;
}

void hos_chain_start(void) {
    const char *path = getenv("HOS_CHAIN");
    if (!path || !*path) return;
    HANDLE h = CreateThread(NULL, 0, chain_thread, (void *)path, 0, NULL);
    if (h) CloseHandle(h);
    else hos_log("chain: cannot start the recorder thread (error %lu): no recording", (unsigned long)GetLastError());
}
