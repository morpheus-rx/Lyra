"""A thread's name, read on one thread while another renames it (the guest's SetThreadName may name any thread), is
always a whole name, game-free.

hos_thread_name gives every name reader (logs, Tracy, the profiler, HOS_CHAIN's file, the vcore lines, the waits'
diagnostics) a thread's name; hos_thread_set_name renames it from whichever thread calls SetThreadName. The fixture
runs the real hos_thread_set_name, hos_thread_name and serial_name, with the HosThread name field as declared, cut out
of host/hos_thread.c with tests/srccut.py (and whatever sits beside hos_thread_name: the names a rename keeps). Its
snprintf writes the bytes in order, as the C library's does, and in the rename under test stops halfway (a renaming
thread the system has not run again yet) until the reader has read or 1 s passed. Cases, each in its own process:

  - mid: a reader reads the name while a rename from "OldName_abcdefghijkl" to "NewName_0123456789_ABCDEFGHIJ" is
    halfway through: it must read one of the two whole (on main the rename wrote the new name over the old one in
    place: the reader read "NewName_012345ghijkl", half of each);
  - held: a name a reader took before a rename still reads whole and unchanged after it (on main it changed under the
    reader);
  - names: renaming back and forth gives the same name each time (a rename keeps one copy of each name), a name over 47
    characters is cut to 47, and "MainThread" / "Presentation Thread" make a serial thread and other names do not.

python -I -B tests/test_thread_rename.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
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
FIELD_AFTER = "uint64_t tls_slots[HOS_TLS_SLOTS];\n"   # (the HosThread field the name follows)
NAMES_AFTER = "uint64_t hos_thread_id(HosThread *t) { return t->id; }\n"   # (the line before hos_thread_name)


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


FIXTURE = r'''#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
#include <pthread.h>
#include <time.h>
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
/* (what the cut code calls that the cases do not reach: a thread with no host handle is not named to the system) */
#undef SetThreadDescription
#define SetThreadDescription(h, w) ((void)(h), (void)(w), 0)
#undef MultiByteToWideChar
#define MultiByteToWideChar(cp, f, s, n, w, wn) ((void)(s), (void)(w), 0)
static void hos_thread_pin(void *h, const char *name) { (void)h, (void)name; }
static void *hos_xmalloc(size_t n, const char *what) { (void)what; void *p = malloc(n); if (!p) exit(4); return p; }

/* snprintf as the C library's: the bytes written in order; armed, it stops halfway until the reader has read (or 1 s) */
static volatile long armed, halfway, reader_done;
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
        if (stop && i == w / 2) {
            __atomic_store_n(&halfway, 1, __ATOMIC_SEQ_CST);
            const uint64_t t0 = now_ms();
            while (!__atomic_load_n(&reader_done, __ATOMIC_SEQ_CST) && now_ms() - t0 < 1000) Sleep(1);
        }
        __atomic_store_n(&dst[i], tmp[i], __ATOMIC_RELAXED);
    }
    __atomic_store_n(&dst[w], 0, __ATOMIC_RELAXED);
    return len;
}
#define snprintf fixture_snprintf
typedef struct HosThread HosThread;
struct HosThread {
@NAME_FIELD@;
    int serial;
    HANDLE handle;
};
static _Thread_local HosThread *cur;
@SERIAL@
@NAMES@
@SET_NAME@
#undef snprintf

static HosThread th;
static const char *OLD = "OldName_abcdefghijkl", *NEW = "NewName_0123456789_ABCDEFGHIJ";
static char seen[64];
/* a reader's copy of the name, byte by byte (relaxed atomics: it runs while a rename may be writing) */
static void read_name(const char *p, char *out, size_t n) {
    size_t i = 0;
    for (; i + 1 < n; i++) if (!(out[i] = __atomic_load_n(&p[i], __ATOMIC_RELAXED))) break;
    out[i] = 0;
}
#ifdef _WIN32
static DWORD WINAPI reader(void *arg)
#else
static void *reader(void *arg)
#endif
{
    (void)arg;
    const uint64_t t0 = now_ms();
    while (!__atomic_load_n(&halfway, __ATOMIC_SEQ_CST) && now_ms() - t0 < 1000) Sleep(1);
    read_name(hos_thread_name(&th), seen, sizeof seen);
    __atomic_store_n(&reader_done, 1, __ATOMIC_SEQ_CST);
    return 0;
}
static int mid(void) {
    hos_thread_set_name(&th, OLD);
    __atomic_store_n(&armed, 1, __ATOMIC_SEQ_CST);
#ifdef _WIN32
    HANDLE r = CreateThread(NULL, 0, reader, NULL, 0, NULL);
    hos_thread_set_name(&th, NEW);
    WaitForSingleObject(r, INFINITE);
#else
    pthread_t r;
    pthread_create(&r, NULL, reader, NULL);
    hos_thread_set_name(&th, NEW);
    pthread_join(r, NULL);
#endif
    if (strcmp(seen, OLD) && strcmp(seen, NEW)) {
        fprintf(stderr, "FAIL: mid: a reader during the rename read \"%s\": neither \"%s\" nor \"%s\"\n", seen, OLD, NEW);
        return 1;
    }
    if (strcmp(hos_thread_name(&th), NEW)) {
        fprintf(stderr, "FAIL: mid: after the rename the name is \"%s\"\n", hos_thread_name(&th));
        return 1;
    }
    printf("PASS: mid: a reader during the rename read \"%s\", a whole name; the new name after it\n", seen);
    return 0;
}
static int held(void) {
    hos_thread_set_name(&th, OLD);
    const char *p = hos_thread_name(&th);
    hos_thread_set_name(&th, NEW);
    read_name(p, seen, sizeof seen);
    if (strcmp(seen, OLD)) {
        fprintf(stderr, "FAIL: held: the name a reader took before a rename reads \"%s\" after it, not \"%s\"\n", seen, OLD);
        return 1;
    }
    printf("PASS: held: the name a reader took before a rename still reads \"%s\" after it\n", seen);
    return 0;
}
static int names(void) {
    hos_thread_set_name(&th, "Worker A");
    const char *a = hos_thread_name(&th);
    hos_thread_set_name(&th, "Worker B");
    const char *b = hos_thread_name(&th);
    for (int i = 0; i < 1000; i++) {
        hos_thread_set_name(&th, i & 1 ? "Worker B" : "Worker A");
        if (hos_thread_name(&th) != (i & 1 ? b : a) || strcmp(hos_thread_name(&th), i & 1 ? "Worker B" : "Worker A")) {
            fprintf(stderr, "FAIL: names: rename %d gave another copy of the name (or another name)\n", i);
            return 1;
        }
    }
    char long_name[64];
    memset(long_name, 'x', 60);
    long_name[60] = 0;
    hos_thread_set_name(&th, long_name);
    if (strlen(hos_thread_name(&th)) != 47 || strncmp(hos_thread_name(&th), long_name, 47)) {
        fprintf(stderr, "FAIL: names: a 60-character name became %zu characters\n", strlen(hos_thread_name(&th)));
        return 1;
    }
    static const struct { const char *name; int serial; } serials[] = {
        {"MainThread", 1}, {"Presentation Thread", 1}, {"Worker A", 0}, {"MainThreadHelper", 1}, {"Presentation", 0}};
    for (int i = 0; i < 5; i++) {
        hos_thread_set_name(&th, serials[i].name);
        if (__atomic_load_n(&th.serial, __ATOMIC_RELAXED) != serials[i].serial) {
            fprintf(stderr, "FAIL: names: \"%s\" gave serial %d\n", serials[i].name, th.serial);
            return 1;
        }
    }
    printf("PASS: names: 1000 renames between two names give the same two names; a 60-character name is cut to 47; "
           "MainThread and Presentation Thread are serial threads, others not\n");
    return 0;
}
int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "";
    if (!strcmp(mode, "mid")) return mid();
    if (!strcmp(mode, "held")) return held();
    if (!strcmp(mode, "names")) return names();
    fprintf(stderr, "unknown mode %s\n", mode);
    return 2;
}
'''

CASES = ("mid", "held", "names")


def fixture_source():
    src = (ROOT / "host" / "hos_thread.c").read_text(encoding="utf-8")
    struct = block(src, "struct HosThread {")
    field = between(struct, FIELD_AFTER, ";")[len(FIELD_AFTER):]   # (the name field, as declared)
    names = between(src, NAMES_AFTER, "uint64_t *hos_tls_slots(")[len(NAMES_AFTER):]   # (hos_thread_name, and beside it)
    return (FIXTURE.replace("@NAME_FIELD@", field)
            .replace("@SERIAL@", block(src, "static int serial_name(const char *name) {"))
            .replace("@NAMES@", names)
            .replace("@SET_NAME@", block(src, "void hos_thread_set_name(HosThread *t, const char *name) {")))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    failed = []
    with tempfile.TemporaryDirectory(prefix="thread-rename-") as tmp:
        c = Path(tmp) / "fixture.c"
        exe = Path(tmp) / "fixture.exe"
        c.write_text(fixture_source(), encoding="utf-8")
        cmd = [cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Wno-unused-function"]
        if os.name != "nt":
            cmd += ["-I", str(ROOT / "host" / "posix"), "-pthread"]
        subprocess.run(cmd + [str(c), "-o", str(exe)], check=True)
        for case in CASES:
            r = subprocess.run([str(exe), case], capture_output=True, text=True, timeout=60)
            print((r.stdout + r.stderr).strip())
            if r.returncode:
                failed.append(case)
    if failed:
        raise SystemExit("test_thread_rename: FAILED: %s" % ", ".join(failed))
    print("PASS: every case (%s)" % ", ".join(CASES))


if __name__ == "__main__":
    main()
