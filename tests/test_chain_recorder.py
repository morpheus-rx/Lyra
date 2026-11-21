"""HOS_CHAIN's recorder (host/hos_chain.c) writes only whole records: a note still filling its record when the recording
stops is waited for, game-free.

The fixture compiles the real host/hos_chain.c, with host/hos.h's HOS_CHAIN declarations and macro (cut out with
tests/srccut.py) in a stub hos.h whose clock, log, threads and names are the fixture's, and drives it as the game would:
HOS_CHAIN=<file> in the child's environment, hos_chain_start, <file>.go made and removed. Notes made before the .go file
are not recorded; four threads then note 1000 times each through the HOS_CHAIN macro; one more thread's note is held
after it has taken its record (in the clock it reads, until the file is written or 2 s passed: a thread the system has
not run again yet) while the .go file is removed. The file must hold 4001 records, each whole (a known kind, its key
and time set, a thread the file names), the held one among them.

On main the recorder cleared its flag, slept 50 ms and wrote the file while the held note had still not filled its
record: the file held a record of zeros.

python -I -B tests/test_chain_recorder.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
                                                                   else clang, gcc or cc on PATH)
"""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import between  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
INCLUDE = '#include "hos.h"\n'
REC = struct.Struct("<qQQHB5x")   # (ChainRec, as scripts/profiling/chain.py reads it)
WORKERS, NOTES, HELD_KEY = 4, 1000, 0x5717ED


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
    raise SystemExit("test_chain_recorder: no C compiler (pass --cc or set CC)")


STUB_HOS = r'''#pragma once
#include <stddef.h>
#include <stdint.h>
typedef struct { uint64_t x[32]; } Ctx;
typedef struct HosThread HosThread;
HosThread *hos_self(void);
Ctx *hos_ctx(void);
int64_t hos_now_ns(void);
void hos_log(const char *fmt, ...);
const char *hos_thread_name(HosThread *t);
void hos_chain_start(void);   /* (hos_main.c declares it where it starts the recorder) */
@CHAIN@
'''

DRIVER = r'''#include "hos.h"
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>   /* (Linux: host/posix's) */
#ifndef _WIN32
#include <pthread.h>
#include <time.h>
#endif
struct HosThread { char name[32]; };
static _Thread_local struct HosThread me;
static _Thread_local int hold_next;   /* (this thread's next clock read is held) */
static volatile long held, written;
HosThread *hos_self(void) { return &me; }
Ctx *hos_ctx(void) { return NULL; }
const char *hos_thread_name(HosThread *t) { return t->name; }
static int64_t mono_ns(void) {
#ifdef _WIN32
    LARGE_INTEGER f, t;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&t);
    return (int64_t)((double)t.QuadPart * 1e9 / (double)f.QuadPart);
#else
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
#endif
}
void hos_log(const char *fmt, ...) {
    char b[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    printf("  log: %s\n", b);
    fflush(stdout);
    if (strstr(b, " written to ")) __atomic_store_n(&written, 1, __ATOMIC_SEQ_CST);
}
/* the held note: it has taken its record (hos_chain_note reads the clock to fill it) and waits here, as a thread the
   system has not run again yet, until the file is written or 2 s passed */
int64_t hos_now_ns(void) {
    if (hold_next) {
        hold_next = 0;
        __atomic_store_n(&held, 1, __ATOMIC_SEQ_CST);
        const int64_t t0 = mono_ns();
        while (!__atomic_load_n(&written, __ATOMIC_SEQ_CST) && mono_ns() - t0 < 2000000000ll) Sleep(1);
    }
    return mono_ns();
}
static int wait_for(volatile long *flag, int ms) {
    for (int i = 0; i < ms && !__atomic_load_n(flag, __ATOMIC_SEQ_CST); i++) Sleep(1);
    return (int)__atomic_load_n(flag, __ATOMIC_SEQ_CST);
}
static int chain_running(void) { return __atomic_load_n(&hos_chain_on, __ATOMIC_SEQ_CST) != 0; }
#ifdef _WIN32
#define THREAD_FN(name) static DWORD WINAPI name(void *arg)
#else
#define THREAD_FN(name) static void *name(void *arg)
#endif
THREAD_FN(worker) {
    const int k = (int)(intptr_t)arg;
    snprintf(me.name, sizeof me.name, "worker-%d", k);
    for (int j = 0; j < @NOTES@; j++)
        HOS_CHAIN(j & 1 ? HOS_CHAIN_WOKE : HOS_CHAIN_WAIT, (uint64_t)(k + 1) << 32 | (uint64_t)j);
    return 0;
}
THREAD_FN(late) {
    (void)arg;
    snprintf(me.name, sizeof me.name, "held");
    hold_next = 1;
    HOS_CHAIN(HOS_CHAIN_SIGNAL, @HELD_KEY@ull);
    return 0;
}
#ifdef _WIN32
typedef HANDLE Thread;
static Thread start(DWORD (WINAPI *fn)(void *), void *arg) { return CreateThread(NULL, 0, fn, arg, 0, NULL); }
static void join(Thread t) { WaitForSingleObject(t, INFINITE); }
#else
typedef pthread_t Thread;
static Thread start(void *(*fn)(void *), void *arg) { pthread_t t; pthread_create(&t, NULL, fn, arg); return t; }
static void join(Thread t) { pthread_join(t, NULL); }
#endif
int main(int argc, char **argv) {
    if (argc < 2) return 2;
    char go[1024];
    snprintf(go, sizeof go, "%s.go", argv[1]);
    snprintf(me.name, sizeof me.name, "main");
    for (int j = 0; j < 10; j++) HOS_CHAIN(HOS_CHAIN_SIGNAL, 0xBEF0E);   /* (before the recording: not recorded) */
    hos_chain_start();
    FILE *g = fopen(go, "wb");
    if (!g) return 3;
    fclose(g);
    for (int i = 0; i < 5000 && !chain_running(); i++) Sleep(1);
    if (!chain_running()) { fprintf(stderr, "FAIL: the recording did not start within 5 s of %s\n", go); return 1; }
    Thread t[@WORKERS@];
    for (int k = 0; k < @WORKERS@; k++) t[k] = start(worker, (void *)(intptr_t)k);
    for (int k = 0; k < @WORKERS@; k++) join(t[k]);
    Thread l = start(late, NULL);
    if (!wait_for(&held, 5000)) { fprintf(stderr, "FAIL: the held note never read the clock\n"); return 1; }
    remove(go);   /* (the recording stops while that note is held) */
    if (!wait_for(&written, 10000)) { fprintf(stderr, "FAIL: no file written within 10 s of the stop\n"); return 1; }
    join(l);
    return 0;
}
'''


def records(path):
    """(thread names, records) of a HOS_CHAIN file"""
    data = Path(path).read_bytes()
    names, pos = {}, 0
    if not data.startswith(b"HOSCHAIN1\n"):
        raise SystemExit("test_chain_recorder: FAILED: %s does not start with HOSCHAIN1" % path)
    pos = len(b"HOSCHAIN1\n")
    while True:
        end = data.index(b"\n", pos)
        line = data[pos:end].decode("utf-8", "replace")
        pos = end + 1
        if line.startswith("thread "):
            _, i, name = line.split(" ", 2)
            names[int(i)] = name
        elif line.startswith("records "):
            n = int(line.split()[1])
            break
        else:
            raise SystemExit("test_chain_recorder: FAILED: unexpected line %r" % line)
    body = data[pos:]
    if len(body) != n * REC.size:
        raise SystemExit("test_chain_recorder: FAILED: %d records said, %d bytes follow" % (n, len(body)))
    return names, [REC.unpack_from(body, i * REC.size) for i in range(n)]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    cc = compiler(a.cc)
    hos = (ROOT / "host" / "hos.h").read_text(encoding="utf-8")
    chain = (ROOT / "host" / "hos_chain.c").read_text(encoding="utf-8")
    if chain.count(INCLUDE) != 1:
        raise SystemExit("test_chain_recorder: host/hos_chain.c no longer includes hos.h once: update the fixture")
    decls = between(hos, "enum { HOS_CHAIN_WAIT", "void hos_vcore_yield(void);")   # (the kinds, the flag, the macro)
    driver = (DRIVER.replace("@NOTES@", str(NOTES)).replace("@WORKERS@", str(WORKERS))
              .replace("@HELD_KEY@", "%#x" % HELD_KEY))
    with tempfile.TemporaryDirectory(prefix="chain-recorder-") as tmp:
        d = Path(tmp)
        (d / "hos.h").write_text(STUB_HOS.replace("@CHAIN@", decls), encoding="utf-8", newline="\n")
        (d / "hos_chain.c").write_text(chain, encoding="utf-8", newline="\n")   # (its "hos.h": the stub beside it)
        (d / "driver.c").write_text(driver, encoding="utf-8", newline="\n")
        exe = d / "fixture.exe"
        cmd = [cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-I", str(d), str(d / "hos_chain.c"), str(d / "driver.c")]
        if os.name != "nt":
            shim = d / "posix.o"   # (CreateThread and Sleep, as the Linux build has them)
            subprocess.run([cc, "-std=gnu11", "-I", str(ROOT / "host" / "posix"), "-c",
                            str(ROOT / "host" / "posix" / "win32_posix.c"), "-o", str(shim)], check=True)
            cmd[1:1] = ["-I", str(ROOT / "host" / "posix")]
            cmd += [str(shim), "-pthread", "-ldl"]
        subprocess.run(cmd + ["-o", str(exe)], check=True)
        out = d / "chain.bin"
        env = dict(os.environ, HOS_CHAIN=str(out))
        r = subprocess.run([str(exe), str(out)], env=env, capture_output=True, text=True, timeout=120)
        print(r.stdout, end="")
        if r.returncode:
            print(r.stderr, end="")
            raise SystemExit("test_chain_recorder: FAILED: the fixture exited %d" % r.returncode)
        names, recs = records(out)
    want = WORKERS * NOTES + 1
    bad = [(i, rec) for i, rec in enumerate(recs) if not (1 <= rec[4] <= 6 and rec[0] and rec[1] and rec[3] in names)]
    held = [rec for rec in recs if rec[1] == HELD_KEY]
    failed = []
    if len(recs) != want:
        failed.append("%d records, not %d" % (len(recs), want))
    if bad:
        i, rec = bad[0]
        failed.append("%d record(s) not whole, the first record %d: time %d, key %#x, thread %d, kind %d (written while "
                      "its note was still filling it)" % (len(bad), i, rec[0], rec[1], rec[3], rec[4]))
    if len(held) != 1 or names.get(held[0][3]) != "held" or held[0][4] != 3:
        failed.append("the held note's record is not in the file whole (%d with its key)" % len(held))
    if failed:
        raise SystemExit("test_chain_recorder: FAILED: " + "; ".join(failed))
    print("PASS: %d records of %d threads, each whole, the note held across the stop among them; nothing before the "
          "recording" % (len(recs), len(names)))


if __name__ == "__main__":
    main()
