"""A thread's name, read on one thread while others rename it (the guest's SetThreadName may name any thread), is always
a whole name, and the name, its role and the name the system has for the thread all end up the last rename's; game-free.

hos_thread_name gives every name reader (logs, Tracy, the profiler, HOS_CHAIN's file, the vcore lines, the waits'
diagnostics) a thread's name; hos_thread_set_name renames it from whichever thread calls SetThreadName, and
hos_thread_start gives the system the name the thread has when it starts. The fixture runs the real hos_thread_set_name,
hos_thread_start, hos_thread_name, hos_thread_serial and serial_name, with the HosThread name field as declared, cut out
of host/hos_thread.c with tests/srccut.py (and whatever sits beside hos_thread_name: the names a rename keeps). The
system's side is the fixture's: CreateThread gives a handle and starts nothing, SetThreadDescription and hos_thread_pin
note the last name each was given. A case that halts a rename waits for the other thread in a rendezvous; one that does
not come in 5 s fails the case. Cases, each in its own process:

  - mid: a reader reads the name while a rename from "OldName_abcdefghijkl" to "NewName_0123456789_ABCDEFGHIJ" is
    halted halfway (on main in its snprintf, which writes the bytes in order, as the C library's does, over the old name
    in place; here where the new name's copy is allocated) until the reader has read: it must read one of the two whole
    (on main the reader read "NewName_012345ghijkl", half of each);
  - held: a name a reader took before a rename still reads whole and unchanged after it (on main it changed under the
    reader);
  - publish: a reader reads the name again and again while another thread renames the thread, each time to a name never
    used before, with nothing between the two threads but the name itself: each name read is whole. The renamer goes
    on past 2000 names until the reader has read 100 new ones (or 5 s passed: a busy PC may run one thread at a time).
    Built with ThreadSanitizer where the compiler has it (not on Windows) the case must pass, and a copy of the fixture
    whose name is published and loaded with plain accesses instead of the release store and acquire load must fail
    (the control);
  - two: two renames at once, the first ("Worker two") halted once serial_name has given its role, until the second
    ("Presentation Thread", a serial thread) is done: the name, its role and the system's name must all be one rename's
    (on main the name was the second's and the role the first's: a serial thread's name with a worker's spin);
  - start: a rename on another thread while the thread's start gives the system its name, the start halted once it has
    converted the name, until the rename is done or 300 ms passed: the system's name must be the name the thread has (on
    main the start gave the system the name from before the rename, after the rename had given it the new one);
  - utf8: a name is cut to 47 bytes at a whole UTF-8 character, and a byte that is no part of a valid one becomes '?'
    (on main a four-byte character from byte 46 on left its first byte at the end, and invalid bytes were kept, which
    the Linux layer's MultiByteToWideChar reads past the name's end);
  - bounded: a name whose 47 bytes end a readable page, before an unreadable one, with no terminator in them, is read no
    further than the 47 (on main the rename read on to find the name's end, and faulted);
  - names: renaming back and forth gives the same name each time (a rename keeps one copy of each name), a name over 47
    characters is cut to 47, and "MainThread" / "Presentation Thread" make a serial thread and other names do not.

python -I -B tests/test_thread_rename.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
                                                                  else clang, gcc or cc on PATH)
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import between, block  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIELD_AFTER = "uint64_t tls_slots[HOS_TLS_SLOTS];\n"   # (the HosThread field the name follows)
NAMES_AFTER = "uint64_t hos_thread_id(HosThread *t) { return t->id; }\n"   # (the line before hos_thread_name)

# (utf8: the name SetThreadName gives, and the name kept: at most 47 bytes, cut before a character they would cut, '?'
#  for each byte that is no part of a valid UTF-8 character)
SMILE, E_ACUTE, EURO = "\U0001F600".encode(), "\u00e9".encode(), "\u20ac".encode()
UTF8 = [
    (b"A" * 46 + SMILE + b"tail", b"A" * 46),   # (a four-byte character from byte 46 on: cut before it)
    (b"E" * 43 + SMILE + b"tail", b"E" * 43 + SMILE),   # (one that ends at byte 47: kept)
    (b"B" * 45 + E_ACUTE + b"more", b"B" * 45 + E_ACUTE),
    (b"F" * 46 + E_ACUTE, b"F" * 46),
    (b"C" * 44 + EURO + b"x", b"C" * 44 + EURO),
    (b"D" * 45 + EURO, b"D" * 45),
    ("\u30b9\u30ec\u30c3\u30c9\u540d".encode(), "\u30b9\u30ec\u30c3\u30c9\u540d".encode()),
    (b"Bad\xff\xc3(", b"Bad??("),   # (a byte no character starts with; a lead byte with no continuation)
    (b"Ab\xe2\x82", b"Ab??"),   # (a name that ends inside a character)
    (b"\xc0\xaf\xed\xa0\x80\xf4\x90\x80\x80ok", b"?" * 9 + b"ok"),   # (an overlong '/', a surrogate, past U+10FFFF)
]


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
    raise SystemExit("test_thread_rename: no C compiler (pass --cc or set CC)")


FIXTURE = r'''#include <ctype.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
#include <pthread.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#endif
static uint64_t now_ms(void) {
#ifdef _WIN32
    return GetTickCount64();
#else
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000;
#endif
}
static void nap(void) {   /* (1 ms; not through Sleep: on Linux only the host's layer, not linked here, defines it) */
#ifdef _WIN32
    Sleep(1);
#else
    const struct timespec t = {0, 1000000};
    nanosleep(&t, NULL);
#endif
}
static void set(long *flag) { __atomic_store_n(flag, 1, __ATOMIC_SEQ_CST); }
/* until *flag is set (1) or ms have passed (0) */
static int wait_for(long *flag, uint64_t ms) {
    const uint64_t t0 = now_ms();
    while (!__atomic_load_n(flag, __ATOMIC_SEQ_CST)) {
        if (now_ms() - t0 >= ms) return 0;
        nap();
    }
    return 1;
}
enum { RENDEZVOUS_MS = 5000 };
static long missed;   /* (a rendezvous that did not come in RENDEZVOUS_MS: the case fails) */
static int fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fputs("FAIL: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputs("\n", stderr);
    va_end(ap);
    return 1;
}
/* the fixture's own threads (the real CreateThread: the start under test gets the fixture's, below) */
typedef struct { void (*run)(void); } Job;
#ifdef _WIN32
typedef HANDLE Thread;
static DWORD WINAPI job_main(void *j) { ((Job *)j)->run(); return 0; }
static int spawn(Thread *t, Job *j) { return (*t = CreateThread(NULL, 0, job_main, j, 0, NULL)) != NULL; }
static int join(Thread t) {
    const int ok = WaitForSingleObject(t, INFINITE) == WAIT_OBJECT_0;
    return CloseHandle(t) && ok;
}
#else
typedef pthread_t Thread;
static void *job_main(void *j) { ((Job *)j)->run(); return NULL; }
static int spawn(Thread *t, Job *j) { return pthread_create(t, NULL, job_main, j) == 0; }
static int join(Thread t) { return pthread_join(t, NULL) == 0; }
#endif

/* the system's side of a thread's name: the last description and the last HOS_PIN / HOS_PRIO name it was given */
static long os_lock;   /* (the fixture's own spin lock: the code under test may give them from two threads at once) */
static char os_desc[64], os_pin[64];
static void os_note(char *dst, const char *src) {
    while (__atomic_exchange_n(&os_lock, 1, __ATOMIC_ACQUIRE)) {}
    size_t i = 0;
    for (; i + 1 < 64 && src[i]; i++) dst[i] = src[i];
    dst[i] = 0;
    __atomic_store_n(&os_lock, 0, __ATOMIC_RELEASE);
}
static long start_armed;
static void start_halt(void);
static int fixture_mb2w(unsigned cp, unsigned long flags, const char *s, int n, wchar_t *w, int wn) {
    (void)cp, (void)flags, (void)n;
    int i = 0;
    for (; i + 1 < wn && s[i]; i++) w[i] = (wchar_t)(unsigned char)s[i];
    w[i] = 0;
    if (__atomic_exchange_n(&start_armed, 0, __ATOMIC_SEQ_CST)) start_halt();   /* (start: the name converted) */
    return i + 1;
}
static long fixture_set_desc(void *h, const wchar_t *w) {
    (void)h;
    char s[64];
    int i = 0;
    for (; i < 63 && w[i]; i++) s[i] = (char)w[i];
    s[i] = 0;
    os_note(os_desc, s);
    return 0;
}
#undef MultiByteToWideChar
#define MultiByteToWideChar fixture_mb2w
#undef SetThreadDescription
#define SetThreadDescription fixture_set_desc
static void hos_thread_pin(void *h, const char *name) { (void)h; os_note(os_pin, name); }
static void hos_log(const char *fmt, ...) { (void)fmt; }
static void hos_fatal(void *c, const char *fmt, ...) { (void)c; fail("hos_fatal: %s", fmt); exit(5); }

/* mid: the rename halted, once armed, until the reader has read */
static long armed, halfway, reader_done;
static void halt(void) {
    set(&halfway);
    if (!wait_for(&reader_done, RENDEZVOUS_MS)) set(&missed);
}
static void *hos_xmalloc(size_t n, const char *what) {
    (void)what;
    if (__atomic_exchange_n(&armed, 0, __ATOMIC_SEQ_CST)) halt();   /* (a kept name's copy: before it is published) */
    void *p = malloc(n);
    if (!p) exit(4);
    return p;
}
/* snprintf as the C library's: the bytes written in order; armed, it halts halfway */
static int fixture_snprintf(char *dst, size_t n, const char *fmt, ...) {
    char tmp[512];
    va_list ap;
    va_start(ap, fmt);
    const int len = vsnprintf(tmp, sizeof tmp, fmt, ap);
    va_end(ap);
    if (!n) return len;
    const size_t w = (size_t)len < n - 1 ? (size_t)len : n - 1;
    const int stop = __atomic_exchange_n(&armed, 0, __ATOMIC_SEQ_CST);
    for (size_t i = 0; i < w; i++) {
        if (stop && i == w / 2) halt();
        __atomic_store_n(&dst[i], tmp[i], __ATOMIC_RELAXED);
    }
    __atomic_store_n(&dst[w], 0, __ATOMIC_RELAXED);
    return len;
}

typedef struct HosThread HosThread;
struct HosThread {
@NAME_FIELD@;
    int serial;
    HANDLE handle;
    int started;
};
static _Thread_local HosThread *cur;
static int fake_thread;
static void pin_by_core(HosThread *t) { (void)t; }
@SERIAL_NAME@
/* two: serial_name, halted once armed after it has given the role, until the second rename is done */
static long serial_armed, first_halted, second_done;
static int fixture_serial_name(const char *name) {
    const int serial = serial_name(name);
    if (__atomic_exchange_n(&serial_armed, 0, __ATOMIC_SEQ_CST)) {
        set(&first_halted);
        if (!wait_for(&second_done, RENDEZVOUS_MS)) set(&missed);
    }
    return serial;
}
#define serial_name fixture_serial_name
#define snprintf fixture_snprintf
@NAMES@
@SERIAL@
#define CreateThread(attr, size, entry, arg, flags, id) ((HANDLE)&fake_thread)   /* (a handle; nothing starts) */
@START@
#undef CreateThread
@SET_NAME@
#undef snprintf
#undef serial_name

static HosThread th;
static const char *OLD = "OldName_abcdefghijkl", *NEW = "NewName_0123456789_ABCDEFGHIJ";
static char seen[64];
/* a reader's copy of the name, byte by byte (relaxed atomics: on main it runs while a rename writes over it) */
static void read_name(const char *p, char *out, size_t n) {
    size_t i = 0;
    for (; i + 1 < n; i++) if (!(out[i] = __atomic_load_n(&p[i], __ATOMIC_RELAXED))) break;
    out[i] = 0;
}

static void mid_reader(void) {
    if (!wait_for(&halfway, RENDEZVOUS_MS)) set(&missed);
    read_name(hos_thread_name(&th), seen, sizeof seen);
    set(&reader_done);
}
static Job mid_job = {mid_reader};
static int mid(void) {
    hos_thread_set_name(&th, OLD);
    __atomic_store_n(&armed, 1, __ATOMIC_SEQ_CST);
    Thread r;
    if (!spawn(&r, &mid_job)) return fail("mid: the reader's thread did not start");
    hos_thread_set_name(&th, NEW);
    if (!join(r)) return fail("mid: the reader's thread was not joined");
    if (missed) return fail("mid: the rename was not halted while the reader read (a rendezvous missed)");
    if (strcmp(seen, OLD) && strcmp(seen, NEW))
        return fail("mid: a reader during the rename read \"%s\": neither \"%s\" nor \"%s\"", seen, OLD, NEW);
    if (strcmp(hos_thread_name(&th), NEW)) return fail("mid: after the rename the name is \"%s\"", hos_thread_name(&th));
    printf("PASS: mid: a reader during the rename read \"%s\", a whole name; the new name after it\n", seen);
    return 0;
}

static int held(void) {
    hos_thread_set_name(&th, OLD);
    const char *p = hos_thread_name(&th);
    hos_thread_set_name(&th, NEW);
    read_name(p, seen, sizeof seen);
    if (strcmp(seen, OLD))
        return fail("held: the name a reader took before a rename reads \"%s\" after it, not \"%s\"", seen, OLD);
    printf("PASS: held: the name a reader took before a rename still reads \"%s\" after it\n", seen);
    return 0;
}

/* (the renamer's names go on past PUBLISHED_MIN until the reader has read SEEN_NEW new ones, or RENDEZVOUS_MS passed:
   on a busy PC the two threads may take turns on one processor, and 2000 renames take about a millisecond) */
enum { PUBLISHED_MIN = 2000, PUBLISHED_MAX = 999999, SEEN_NEW = 100 };
static long reader_started, writer_done, seen_new, published;
static void publisher(void) {
    if (!wait_for(&reader_started, RENDEZVOUS_MS)) set(&missed);
    char name[32];
    const uint64_t t0 = now_ms();
    long i = 0;
    for (; i < PUBLISHED_MAX && (i < PUBLISHED_MIN || (__atomic_load_n(&seen_new, __ATOMIC_SEQ_CST) < SEEN_NEW &&
                                                       now_ms() - t0 < RENDEZVOUS_MS)); i++) {
        snprintf(name, sizeof name, "Fresh name %06ld", i);
        hos_thread_set_name(&th, name);
    }
    __atomic_store_n(&published, i, __ATOMIC_SEQ_CST);
    set(&writer_done);
}
static Job publish_job = {publisher};
/* "Fresh name dddddd", a name the publisher gives */
static int fresh_name(const char *s) {
    if (strlen(s) != 17 || strncmp(s, "Fresh name ", 11)) return 0;
    for (int i = 11; i < 17; i++) if (!isdigit((unsigned char)s[i])) return 0;
    return 1;
}
static int publish(void) {
    hos_thread_set_name(&th, "Before publishing");
    Thread w;
    if (!spawn(&w, &publish_job)) return fail("publish: the renaming thread did not start");
    long reads = 0, fresh = 0;
    char s[64], bad[64] = "";
    while (!__atomic_load_n(&writer_done, __ATOMIC_SEQ_CST) && !bad[0]) {
        const char *p = hos_thread_name(&th);   /* (nothing else orders it after the rename that published it) */
        size_t i = 0;
        for (; i + 1 < sizeof s && p[i]; i++) s[i] = p[i];
        s[i] = 0;
        set(&reader_started);
        reads++;
        if (fresh_name(s)) __atomic_store_n(&seen_new, ++fresh, __ATOMIC_SEQ_CST);
        else if (strcmp(s, "Before publishing")) memcpy(bad, s, sizeof bad);
    }
    if (!join(w)) return fail("publish: the renaming thread was not joined");
    if (missed) return fail("publish: the reader did not start reading (a rendezvous missed)");
    if (bad[0]) return fail("publish: a reader read \"%s\" while names were published: not a whole name", bad);
    if (!fresh)
        return fail("publish: the reader read none of the %ld names while they were published (%ld reads)", published,
                    reads);
    char last[32];
    snprintf(last, sizeof last, "Fresh name %06ld", published - 1);
    if (strcmp(hos_thread_name(&th), last))
        return fail("publish: the last name is \"%s\", not \"%s\"", hos_thread_name(&th), last);
    printf("PASS: publish: %ld reads while %ld new names were published, %ld of them a new one, each whole\n", reads,
           published, fresh);
    return 0;
}

/* the name, its role and the system's name all one rename's */
static int settled(const char *caze, const char *a, int a_serial, const char *b, int b_serial) {
    const char *name = hos_thread_name(&th);
    if (strcmp(name, a) && strcmp(name, b)) return fail("%s: the name is \"%s\", neither rename's", caze, name);
    const int serial = !strcmp(name, a) ? a_serial : b_serial;
    if (hos_thread_serial(&th) != serial)
        return fail("%s: the name is \"%s\" but its role is %s", caze, name,
                    serial ? "another thread's" : "a serial thread's");
    if (strcmp(os_desc, name) || strcmp(os_pin, name))
        return fail("%s: the name is \"%s\" but the system's is \"%s\" and HOS_PIN / HOS_PRIO's \"%s\"", caze, name,
                    os_desc, os_pin);
    return 0;
}
static void first_renamer(void) { hos_thread_set_name(&th, "Worker two"); }
static Job first_job = {first_renamer};
static int two(void) {
    th.handle = (HANDLE)&fake_thread;   /* (a started thread: a rename names it to the system too) */
    hos_thread_set_name(&th, "Thread_7100");
    __atomic_store_n(&serial_armed, 1, __ATOMIC_SEQ_CST);
    Thread a;
    if (!spawn(&a, &first_job)) return fail("two: the first renaming thread did not start");
    if (!wait_for(&first_halted, RENDEZVOUS_MS)) set(&missed);
    hos_thread_set_name(&th, "Presentation Thread");
    set(&second_done);
    if (!join(a)) return fail("two: the first renaming thread was not joined");
    if (missed) return fail("two: the first rename did not halt for the second (a rendezvous missed)");
    if (settled("two", "Worker two", 0, "Presentation Thread", 1)) return 1;
    printf("PASS: two: two renames at once: the name \"%s\", its role and the system's name are one rename's\n",
           hos_thread_name(&th));
    return 0;
}

static long start_halted, rename_began, rename_done;
static void start_halt(void) {
    set(&start_halted);
    if (!wait_for(&rename_began, RENDEZVOUS_MS)) set(&missed);
    wait_for(&rename_done, 300);   /* (here the rename waits for the start to finish: not done) */
}
static void start_renamer(void) {
    if (!wait_for(&start_halted, RENDEZVOUS_MS)) set(&missed);
    set(&rename_began);
    hos_thread_set_name(&th, "Renamed at start");
    set(&rename_done);
}
static Job start_job = {start_renamer};
static int start(void) {
    hos_thread_set_name(&th, "Thread_7100");   /* (its name when it is made: hos_thread_create) */
    __atomic_store_n(&start_armed, 1, __ATOMIC_SEQ_CST);
    Thread r;
    if (!spawn(&r, &start_job)) return fail("start: the renaming thread did not start");
    hos_thread_start(&th);
    if (!join(r)) return fail("start: the renaming thread was not joined");
    if (missed) return fail("start: the rename did not run while the start was halted (a rendezvous missed)");
    if (strcmp(hos_thread_name(&th), "Renamed at start"))
        return fail("start: the name is \"%s\", not the rename's", hos_thread_name(&th));
    if (settled("start", "Renamed at start", 0, "Renamed at start", 0)) return 1;
    printf("PASS: start: a rename while the start named the thread: the system's name is the rename's\n");
    return 0;
}

static const char *const UTF8_IN[] = {@UTF8_IN@};
static int utf8(void) {
    for (size_t i = 0; i < sizeof UTF8_IN / sizeof *UTF8_IN; i++) {
        hos_thread_set_name(&th, UTF8_IN[i]);
        printf("utf8 %d ", (int)i);
        for (const unsigned char *p = (const unsigned char *)hos_thread_name(&th); *p; p++) printf("%02x", *p);
        printf("\n");
    }
    return 0;
}

static int bounded(void) {
#ifdef _WIN32
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const size_t page = si.dwPageSize;
    char *p = (char *)VirtualAlloc(NULL, 2 * page, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    DWORD old;
    if (!p || !VirtualProtect(p + page, page, PAGE_NOACCESS, &old)) return fail("bounded: no unreadable page");
#else
    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    char *p = (char *)mmap(NULL, 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED || mprotect(p + page, page, PROT_NONE)) return fail("bounded: no unreadable page");
#endif
    char *name = p + page - 47, want[48];
    memset(name, 'b', 47);   /* (no terminator before the unreadable page) */
    memset(want, 'b', 47);
    want[47] = 0;
    hos_thread_set_name(&th, name);
    if (strcmp(hos_thread_name(&th), want)) return fail("bounded: the name kept is \"%s\"", hos_thread_name(&th));
    printf("PASS: bounded: a name of 47 bytes and on, before an unreadable page: its 47 bytes kept, none after read\n");
    return 0;
}

static int names(void) {
    hos_thread_set_name(&th, "Worker A");
    const char *a = hos_thread_name(&th);
    hos_thread_set_name(&th, "Worker B");
    const char *b = hos_thread_name(&th);
    for (int i = 0; i < 1000; i++) {
        hos_thread_set_name(&th, i & 1 ? "Worker B" : "Worker A");
        if (hos_thread_name(&th) != (i & 1 ? b : a) || strcmp(hos_thread_name(&th), i & 1 ? "Worker B" : "Worker A"))
            return fail("names: rename %d gave another copy of the name (or another name)", i);
    }
    char long_name[64];
    memset(long_name, 'x', 60);
    long_name[60] = 0;
    hos_thread_set_name(&th, long_name);
    if (strlen(hos_thread_name(&th)) != 47 || strncmp(hos_thread_name(&th), long_name, 47))
        return fail("names: a 60-character name became %d characters", (int)strlen(hos_thread_name(&th)));
    static const struct { const char *name; int serial; } serials[] = {
        {"MainThread", 1}, {"Presentation Thread", 1}, {"Worker A", 0}, {"MainThreadHelper", 1}, {"Presentation", 0}};
    for (int i = 0; i < 5; i++) {
        hos_thread_set_name(&th, serials[i].name);
        if (hos_thread_serial(&th) != serials[i].serial)
            return fail("names: \"%s\" gave serial %d", serials[i].name, hos_thread_serial(&th));
    }
    printf("PASS: names: 1000 renames between two names give the same two names; a 60-character name is cut to 47; "
           "MainThread and Presentation Thread are serial threads, others not\n");
    return 0;
}

int main(int argc, char **argv) {
#ifdef _WIN32
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX);   /* (a fault ends the case's process: no dialog) */
#endif
    const char *mode = argc > 1 ? argv[1] : "";
    if (!strcmp(mode, "mid")) return mid();
    if (!strcmp(mode, "held")) return held();
    if (!strcmp(mode, "publish")) return publish();
    if (!strcmp(mode, "two")) return two();
    if (!strcmp(mode, "start")) return start();
    if (!strcmp(mode, "utf8")) return utf8();
    if (!strcmp(mode, "bounded")) return bounded();
    if (!strcmp(mode, "names")) return names();
    fprintf(stderr, "unknown mode %s\n", mode);
    return 2;
}
'''

CASES = ("mid", "held", "publish", "two", "start", "utf8", "bounded", "names")


def fixture_source(plain=False):
    """The fixture with the code cut from host/hos_thread.c; plain: the control, the name published and loaded with plain
    accesses instead of the release store and acquire load"""
    src = (ROOT / "host" / "hos_thread.c").read_text(encoding="utf-8")
    struct = block(src, "struct HosThread {")
    field = between(struct, FIELD_AFTER, ";")[len(FIELD_AFTER):]   # (the name field, as declared)
    names = between(src, NAMES_AFTER, "uint64_t *hos_tls_slots(")[len(NAMES_AFTER):]   # (hos_thread_name, and beside it)
    set_name = block(src, "void hos_thread_set_name(HosThread *t, const char *name) {")
    if plain:
        names, loads = re.subn(r"__atomic_load_n\(&t->name, __ATOMIC_ACQUIRE\)", "t->name", names)
        set_name, stores = re.subn(r"__atomic_store_n\(&t->name, (\w+), __ATOMIC_RELEASE\)", r"t->name = \1", set_name)
        if not (loads and stores):
            raise SystemExit("FAIL: test_thread_rename: no release store and acquire load of the name for the control to "
                             "make plain (%d loads, %d stores)" % (loads, stores))
    utf8_in = ", ".join('"%s"' % "".join("\\x%02x" % b for b in given) for given, _ in UTF8)
    return (FIXTURE.replace("@NAME_FIELD@", field)
            .replace("@SERIAL_NAME@", block(src, "static int serial_name(const char *name) {"))
            .replace("@NAMES@", names)
            .replace("@SERIAL@", block(src, "int hos_thread_serial(const HosThread *t) {"))
            .replace("@START@", block(src, "void hos_thread_start(HosThread *t) {"))
            .replace("@SET_NAME@", set_name)
            .replace("@UTF8_IN@", utf8_in))


def build(cc, folder, name, source, extra=(), check=True):
    """The fixture compiled; None when check is off and it does not compile"""
    c, exe = folder / (name + ".c"), folder / (name + ".exe")
    c.write_text(source, encoding="utf-8")
    cmd = [cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Wno-unused-function", *extra]
    if os.name != "nt":
        cmd += ["-I", str(ROOT / "host" / "posix"), "-pthread"]
    r = subprocess.run(cmd + [str(c), "-o", str(exe)], capture_output=not check, text=True)
    if r.returncode:
        if check:
            raise SystemExit("test_thread_rename: the fixture did not compile with %s" % cc)
        return None
    return exe


def run(exe, case):
    r = subprocess.run([str(exe), case], capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def utf8_kept(out):
    """The names the utf8 case kept, by input: [bytes]"""
    got = {}
    for line in out.splitlines():
        part = line.split()
        if len(part) >= 2 and part[0] == "utf8":
            got[int(part[1])] = bytes.fromhex(part[2] if len(part) > 2 else "")
    return [got.get(i) for i in range(len(UTF8))]


def tsan_publish(cc, folder, failed):
    """publish under ThreadSanitizer, and its control: where the compiler has it (not on Windows)"""
    if os.name == "nt":
        print("publish: no ThreadSanitizer on Windows: the case ran without it, its control did not run")
        return
    tsan = ["-fsanitize=thread", "-g", "-O1"]
    exe = build(cc, folder, "fixture-tsan", fixture_source(), tsan, check=False)
    if not exe:
        print("publish: %s builds no ThreadSanitizer fixture here: not run under it" % cc)
        return
    code, out = run(exe, "publish")
    if code and "ThreadSanitizer" in out and "WARNING: ThreadSanitizer" not in out:   # (it did not start: say so)
        print("publish: ThreadSanitizer did not start here: not run under it\n" + out)
        return
    print("ThreadSanitizer: " + out)
    if code:
        failed.append("publish (ThreadSanitizer)")
        return
    code, out = run(build(cc, folder, "fixture-tsan-plain", fixture_source(plain=True), tsan), "publish")
    if not code or "WARNING: ThreadSanitizer: data race" not in out:
        print(out)
        failed.append("publish's control (a plain store and load of the name passed under ThreadSanitizer)")
    else:
        print("PASS: publish's control: with the name published and loaded with plain accesses, ThreadSanitizer reports "
              "a data race")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    failed = []
    with tempfile.TemporaryDirectory(prefix="thread-rename-") as tmp:
        folder = Path(tmp)
        exe = build(cc, folder, "fixture", fixture_source())
        for case in CASES:
            code, out = run(exe, case)
            if case == "utf8" and not code:
                wrong = [(given, want, got) for (given, want), got in zip(UTF8, utf8_kept(out)) if got != want]
                for given, want, got in wrong:
                    print("FAIL: utf8: %r was kept as %r, not %r" % (given, got, want))
                out = ("PASS: utf8: %d names cut at a whole UTF-8 character, invalid bytes as '?'" % len(UTF8)
                       if not wrong else "")
                code = 1 if wrong else 0
            if out:
                print(out)
            if code not in (0, 1):   # (a fault, or an exit of the fixture's own)
                print("FAIL: %s: the case's process ended with code %d" % (case, code))
            if code:
                failed.append(case)
        tsan_publish(cc, folder, failed)
    if failed:
        raise SystemExit("test_thread_rename: FAILED: %s" % ", ".join(failed))
    print("PASS: every case (%s)" % ", ".join(CASES))


if __name__ == "__main__":
    main()
