"""HOS_CHAIN's recorder (host/hos_chain.c), game-free: the file holds whole records, names every thread as it was named
(one that has exited since too), is read by the real reader, and is written once the recording closes, or not at all.

The fixture compiles the real host/hos_chain.c, with host/hos.h's HOS_CHAIN declarations and macro (cut out with
tests/srccut.py) in a stub hos.h whose clock, log, threads and names are the fixture's (a thread's name a kept string,
published with release, as host/hos_thread.c's), and drives it as the game would: HOS_CHAIN=<file> in the child's
environment, hos_chain_start, <file>.go made and removed. Every thread's HosThread is the fixture's own storage, live
until the process ends. Notes made before the recorder starts, and after it starts while no .go file exists, are not
recorded. On Windows the fixture links the game's UTF-8 manifest (nx2/win_manifest.py) and runs from a folder named
with non-ASCII characters. Four runs, each a fresh process:

- whole: four threads (named "", "worker<TAB>1", "worker<U+3000>2", "worker-3") note 1000 times each; one more notes,
  is renamed, notes again and exits, and its HosThread is then written over (as DestroyThread frees it); one more
  thread's note is held after it has taken its record (in the clock it reads) while the recording stops, and is let go
  only once the recorder, after the stop, reads its clock twice (it is waiting) or writes the file; a missing handshake
  in 30 s fails the run. The file, read with scripts/profiling/chain.py's load: 4003 records, each whole, each worker
  key once with its kind, name and caller; the exited thread named by the name it had; the held record whole.
- stuck: a note taken before the workers' is held until the file is written (past the recorder's 5 s): the file holds
  the 4000 others, whole, and the log says one record was left out.
- empty: .go removed before any note: the recording closes and writes a file of no records.
- fail: <file>.tmp is a folder, so the file cannot be written: the log says no file was written, and the <file> already
  there is left as it was.

python -I -B tests/test_chain_recorder.py [--cc <C compiler>]   (default: $CC, else on Windows LONGSHOT_MINGW's clang,
                                                                   else clang, gcc or cc on PATH)
"""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "nx2"))
from srccut import between  # noqa: E402
from profiling import chain  # noqa: E402
import win_manifest  # noqa: E402

INCLUDE = '#include "hos.h"\n'
WORKERS, NOTES = 4, 1000
HELD_KEY, STUCK_KEY, GONE_KEY, LR_BASE = 0x5717ED, 0x57C4, 0x60E0000, 0x7100001000
WORKER_NAMES = ["", "worker\t1", "worker\u30002", "worker-3"]
WORKER_READ = [None, "worker_1", "worker\u30002", "worker-3"]   # (None: "thread-<its index>")


def compiler(given):
    """--cc, else $CC (a path, or a command such as "ccache clang"), else the configured llvm-mingw's clang
    (LONGSHOT_MINGW, Windows: run_all.py sets it to the clone's folder), else clang, gcc or cc on PATH: an argument list"""
    for c in (given, os.environ.get("CC")):
        if c:
            if shutil.which(c) or os.path.isfile(c):
                return [shutil.which(c) or c]
            words = [w.strip('"') for w in shlex.split(c, posix=os.name != "nt")]
            return [shutil.which(words[0]) or words[0]] + words[1:]
    mingw = os.environ.get("LONGSHOT_MINGW", "") if os.name == "nt" else ""
    if mingw and os.path.isfile(os.path.join(mingw, "bin", "clang.exe")):
        return [os.path.join(mingw, "bin", "clang.exe")]
    for n in ("clang", "gcc", "cc"):
        if shutil.which(n):
            return [shutil.which(n)]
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
struct HosThread { const char *name; };   /* (as host/hos_thread.c's: a kept name, published with release) */
enum { MAIN = @WORKERS@, GONE, HELD, NPOOL };
static struct HosThread pool[NPOOL];   /* (the fixture's own: live until the process ends) */
static const char *const worker_names[@WORKERS@] = {@WORKER_NAMES@};
static _Thread_local struct HosThread *me;
static _Thread_local Ctx my_ctx;
static _Thread_local int fixture_thread, hold_next;   /* (not the recorder; this thread's next clock read is held) */
static int stuck;   /* (the held note waits for the file only, not for the recorder's wait) */
static long held, stopped, recorder_reads, written, failed, handshake_missing, gone_noted, gone_renamed;
HosThread *hos_self(void) { return me; }
Ctx *hos_ctx(void) { return &my_ctx; }
const char *hos_thread_name(HosThread *t) { return __atomic_load_n(&t->name, __ATOMIC_ACQUIRE); }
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
static int is_set(long *flag) { return __atomic_load_n(flag, __ATOMIC_SEQ_CST) != 0; }
static void set(long *flag) { __atomic_store_n(flag, 1, __ATOMIC_SEQ_CST); }
static int done(void) { return is_set(&written) || is_set(&failed); }
void hos_log(const char *fmt, ...) {
    char b[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    printf("  log: %s\n", b);
    fflush(stdout);
    if (strstr(b, " written to ")) set(&written);
    if (strstr(b, "no file written")) set(&failed);
}
/* the held note: it has taken its record (hos_chain_note reads the clock to fill it) and waits here, as a thread the
   system has not run again yet. Let go once the recorder, after the stop, has read its clock twice (it waits for the
   record), or the file is written (or failed); stuck: only then */
int64_t hos_now_ns(void) {
    if (!fixture_thread && is_set(&stopped)) __atomic_add_fetch(&recorder_reads, 1, __ATOMIC_SEQ_CST);
    if (hold_next) {
        hold_next = 0;
        set(&held);
        const int64_t until = mono_ns() + 30000000000ll;
        while (!done() && (stuck || __atomic_load_n(&recorder_reads, __ATOMIC_SEQ_CST) < 2)) {
            if (mono_ns() > until) { set(&handshake_missing); break; }
            Sleep(1);
        }
    }
    return mono_ns();
}
static int wait_for(long *flag, int ms) {
    const int64_t until = mono_ns() + (int64_t)ms * 1000000;
    while (!is_set(flag)) {
        if (mono_ns() > until) return 0;
        Sleep(1);
    }
    return 1;
}
static int chain_running(void) { return __atomic_load_n(&hos_chain_on, __ATOMIC_SEQ_CST) != 0; }
static int wait_running(int want, int ms) {
    const int64_t until = mono_ns() + (int64_t)ms * 1000000;
    while (chain_running() != want) {
        if (mono_ns() > until) return 0;
        Sleep(1);
    }
    return 1;
}
static void fail(const char *what) {
    fprintf(stderr, "FAIL: %s\n", what);
    exit(1);
}
#ifdef _WIN32
#define THREAD_FN(name) static DWORD WINAPI name(void *arg)
typedef HANDLE Thread;
static int start(Thread *t, DWORD (WINAPI *fn)(void *), void *arg) { return (*t = CreateThread(NULL, 0, fn, arg, 0, NULL)) != NULL; }
static int join(Thread t) {
    const int ok = WaitForSingleObject(t, INFINITE) == WAIT_OBJECT_0;
    return CloseHandle(t) && ok;
}
#else
#define THREAD_FN(name) static void *name(void *arg)
typedef pthread_t Thread;
static int start(Thread *t, void *(*fn)(void *), void *arg) { return pthread_create(t, NULL, fn, arg) == 0; }
static int join(Thread t) { return pthread_join(t, NULL) == 0; }
#endif
#define START(t, fn, arg) do { if (!start(&(t), fn, arg)) fail("setup: cannot start a thread (" #fn ")"); } while (0)
#define JOIN(t) do { if (!join(t)) fail("setup: cannot join a thread"); } while (0)
THREAD_FN(worker) {
    const int k = (int)(intptr_t)arg;
    fixture_thread = 1;
    me = &pool[k];
    my_ctx.x[30] = @LR_BASE@ull + (uint64_t)k;
    for (int j = 0; j < @NOTES@; j++)
        HOS_CHAIN(j & 1 ? HOS_CHAIN_WOKE : HOS_CHAIN_WAIT, (uint64_t)(k + 1) << 32 | (uint64_t)j);
    return 0;
}
THREAD_FN(gone) {
    (void)arg;
    fixture_thread = 1;
    me = &pool[GONE];
    my_ctx.x[30] = @LR_BASE@ull + GONE;
    HOS_CHAIN(HOS_CHAIN_WAIT, @GONE_KEY@ull);
    set(&gone_noted);
    if (wait_for(&gone_renamed, 10000)) HOS_CHAIN(HOS_CHAIN_WOKE, @GONE_KEY@ull + 1);
    return 0;
}
THREAD_FN(late) {
    fixture_thread = 1;
    me = &pool[HELD];
    my_ctx.x[30] = @LR_BASE@ull + HELD;
    hold_next = 1;
    HOS_CHAIN(HOS_CHAIN_SIGNAL, (uint64_t)(uintptr_t)arg);
    return 0;
}
static void stop(const char *go) {
    if (remove(go)) fail("setup: cannot remove the .go file");
    if (!wait_running(0, 3000)) fail("the recording stayed open 3 s after the .go file was removed");
    set(&stopped);
    const int64_t until = mono_ns() + 20000000000ll;
    while (!done()) {
        if (mono_ns() > until) fail("neither a file nor a failure logged within 20 s of the stop");
        Sleep(1);
    }
}
int main(int argc, char **argv) {
    if (argc < 3) return 2;
    const char *mode = argv[2];
    fixture_thread = 1;
    for (int k = 0; k < @WORKERS@; k++) pool[k].name = worker_names[k];
    pool[MAIN].name = "main";
    pool[GONE].name = "gone-first";
    pool[HELD].name = "held";
    me = &pool[MAIN];
    my_ctx.x[30] = @LR_BASE@ull + MAIN;
    const size_t len = strlen(argv[1]);
    char *go = (char *)malloc(len + 4);
    if (!go) fail("setup: no memory");
    memcpy(go, argv[1], len);
    memcpy(go + len, ".go", 4);
    for (int j = 0; j < 10; j++) HOS_CHAIN(HOS_CHAIN_SIGNAL, 0xBEF0E);   /* (before the recorder: not recorded) */
    hos_chain_start();
    Sleep(300);   /* (the recorder looks for the .go file every 100 ms: none yet) */
    hos_chain_note(HOS_CHAIN_SIGNAL, 0xBEF0F, 1);
    HOS_CHAIN(HOS_CHAIN_SIGNAL, 0xBEF0F);
    FILE *g = fopen(go, "wb");
    if (!g) fail("setup: cannot make the .go file");
    if (fclose(g)) fail("setup: cannot close the .go file");
    if (!wait_running(1, 5000)) fail("the recording did not start within 5 s of the .go file");
    Thread t[@WORKERS@], l, d;
    if (!strcmp(mode, "whole")) {
        for (int k = 0; k < @WORKERS@; k++) START(t[k], worker, (void *)(intptr_t)k);
        for (int k = 0; k < @WORKERS@; k++) JOIN(t[k]);
        START(d, gone, NULL);
        if (!wait_for(&gone_noted, 5000)) fail("setup: the exiting thread never noted");
        __atomic_store_n(&pool[GONE].name, "gone-renamed", __ATOMIC_RELEASE);   /* (SetThreadName from another thread) */
        set(&gone_renamed);
        JOIN(d);
        /* (DestroyThread frees it: here it is written over instead, so a read after it shows, rather than undefined) */
        __atomic_store_n(&pool[GONE].name, "<destroyed>", __ATOMIC_RELEASE);
        START(l, late, (void *)(uintptr_t)@HELD_KEY@);
        if (!wait_for(&held, 5000)) fail("setup: the held note never read the clock");
        stop(go);   /* (the recording stops while that note is held) */
        JOIN(l);
        if (is_set(&handshake_missing))
            fail("the held note was let go after 30 s: the recorder neither waited for it nor wrote the file");
    } else if (!strcmp(mode, "stuck")) {
        stuck = 1;
        START(l, late, (void *)(uintptr_t)@STUCK_KEY@);
        if (!wait_for(&held, 5000)) fail("setup: the held note never read the clock");
        for (int k = 0; k < @WORKERS@; k++) START(t[k], worker, (void *)(intptr_t)k);
        for (int k = 0; k < @WORKERS@; k++) JOIN(t[k]);
        stop(go);
        JOIN(l);
    } else if (!strcmp(mode, "empty")) {
        stop(go);
        HOS_CHAIN(HOS_CHAIN_SIGNAL, 0xAF7E2);   /* (after the file: nothing) */
        if (chain_running()) fail("recording again after the file");
    } else if (!strcmp(mode, "fail")) {
        HOS_CHAIN(HOS_CHAIN_SIGNAL, 0xFA11);
        stop(go);
    } else {
        return 2;
    }
    free(go);
    return 0;
}
'''


def c_string(s):
    """s as a C string literal of its UTF-8 bytes (octal escapes: never more than three digits)"""
    return '"%s"' % "".join(chr(b) if 0x20 <= b < 0x7f and b not in b'"\\' else "\\%03o" % b for b in s.encode("utf-8"))


def build(cc, d):
    """the fixture, from the real host/hos_chain.c and the stub hos.h, in d"""
    hos = (ROOT / "host" / "hos.h").read_text(encoding="utf-8")
    src = (ROOT / "host" / "hos_chain.c").read_text(encoding="utf-8")
    if src.count(INCLUDE) != 1:
        raise SystemExit("test_chain_recorder: host/hos_chain.c no longer includes hos.h once: update the fixture")
    decls = between(hos, "enum { HOS_CHAIN_WAIT", "void hos_vcore_yield(void);")   # (the kinds, the flag, the macro)
    names = ", ".join(c_string(n) for n in WORKER_NAMES)
    driver = DRIVER
    for k, v in (("@NOTES@", str(NOTES)), ("@WORKERS@", str(WORKERS)), ("@WORKER_NAMES@", names),
                 ("@HELD_KEY@", "%#x" % HELD_KEY), ("@STUCK_KEY@", "%#x" % STUCK_KEY), ("@GONE_KEY@", "%#x" % GONE_KEY),
                 ("@LR_BASE@", "%#x" % LR_BASE)):
        driver = driver.replace(k, v)
    (d / "hos.h").write_text(STUB_HOS.replace("@CHAIN@", decls), encoding="utf-8", newline="\n")
    (d / "hos_chain.c").write_text(src, encoding="utf-8", newline="\n")   # (its "hos.h": the stub beside it)
    (d / "driver.c").write_text(driver, encoding="utf-8", newline="\n")
    exe = d / "fixture.exe"
    cmd = cc + ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-I", str(d), str(d / "hos_chain.c"), str(d / "driver.c")]
    if os.name == "nt":
        cmd.append(win_manifest.write(str(d / "longshot_manifest.res")))   # (UTF-8 argv, getenv and fopen, as the game)
    else:
        shim = d / "posix.o"   # (CreateThread, Sleep and the file calls, as the Linux build has them)
        subprocess.run(cc + ["-std=gnu11", "-I", str(ROOT / "host" / "posix"), "-c",
                             str(ROOT / "host" / "posix" / "win32_posix.c"), "-o", str(shim)], check=True)
        cmd[len(cc):len(cc)] = ["-I", str(ROOT / "host" / "posix")]
        cmd += [str(shim), "-pthread", "-ldl"]
    subprocess.run(cmd + ["-o", str(exe)], check=True)
    return exe


def run(exe, out, mode):
    """(exit code, stdout + stderr) of one fresh fixture process"""
    env = dict(os.environ, HOS_CHAIN=str(out))
    r = subprocess.run([str(exe), str(out), mode], env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    return r.returncode, r.stdout + r.stderr


def load(out, failed):
    """scripts/profiling/chain.py's load of the file, or None (the failure noted)"""
    try:
        return chain.load(str(out))
    except SystemExit as e:
        failed.append("the real reader rejects the file: %s" % e)
    except OSError as e:
        failed.append("no file: %s" % e)
    return None


def whole(rec, names):
    return 1 <= rec[4] <= 6 and rec[0] and rec[1] and rec[2] and rec[3] in names


def check_workers(names, recs, failed):
    want = {}
    for k in range(WORKERS):
        for j in range(NOTES):
            want[(k + 1) << 32 | j] = (k, chain.WOKE if j & 1 else chain.WAIT)
    seen = {}
    for rec in recs:
        if rec[1] in want:
            seen[rec[1]] = seen.get(rec[1], 0) + 1
            k, kind = want[rec[1]]
            name = names.get(rec[3])
            expect = WORKER_READ[k] if WORKER_READ[k] is not None else "thread-%d" % rec[3]
            if rec[4] != kind or name != expect or rec[2] != LR_BASE + k:
                failed.append("worker %d's record %#x: kind %d, thread %r, caller %#x (want %d, %r, %#x)"
                              % (k, rec[1], rec[4], name, rec[2], kind, expect, LR_BASE + k))
                return
    missing = [key for key in want if key not in seen]
    twice = [key for key, n in seen.items() if n > 1]
    if missing or twice:
        failed.append("worker records: %d missing, %d more than once" % (len(missing), len(twice)))


def check(mode, rc, text, out, failed):
    if rc:
        failed.append("the fixture exited %d" % rc)
        return
    if mode == "fail":
        if "no file written" not in text:
            failed.append("no failure logged")
        if " written to " in text:
            failed.append("success logged though the file could not be written")
        if out.read_bytes() != b"old capture\n":
            failed.append("the file already there was replaced")
        return
    loaded = load(out, failed)
    if loaded is None:
        return
    names, recs = loaded
    bad = [rec for rec in recs if not whole(rec, names)]
    if bad:
        rec = bad[0]
        failed.append("%d record(s) not whole, the first: time %d, key %#x, caller %#x, thread %d, kind %d (written "
                      "while its note was still filling it)" % (len(bad), rec[0], rec[1], rec[2], rec[3], rec[4]))
    if any(rec[1] in (0xBEF0E, 0xBEF0F, 0xAF7E2) for rec in recs):
        failed.append("notes from before the recording or after the file are in it")
    if mode == "empty":
        if recs:
            failed.append("%d records, not 0" % len(recs))
        return
    if mode == "stuck":
        if len(recs) != WORKERS * NOTES:
            failed.append("%d records, not the %d whole ones" % (len(recs), WORKERS * NOTES))
        if any(rec[1] == STUCK_KEY for rec in recs):
            failed.append("the record still being filled in is in the file")
        if "1 of %d records still not filled in after 5 s: left out" % (WORKERS * NOTES + 1) not in text:
            failed.append("the record left out is not logged")
        check_workers(names, recs, failed)
        return
    if len(recs) != WORKERS * NOTES + 3:
        failed.append("%d records, not %d" % (len(recs), WORKERS * NOTES + 3))
    check_workers(names, recs, failed)
    gone = [rec for rec in recs if rec[1] in (GONE_KEY, GONE_KEY + 1)]
    gone_names = sorted({names.get(rec[3]) for rec in gone})
    if len(gone) != 2 or gone_names != ["gone-renamed"]:
        failed.append("the exited thread: %d records, named %r (want 2, 'gone-renamed': its name before it exited)"
                      % (len(gone), gone_names))
    held = [rec for rec in recs if rec[1] == HELD_KEY]
    if (len(held) != 1 or names.get(held[0][3]) != "held" or held[0][4] != chain.SIGNAL
            or held[0][2] != LR_BASE + WORKERS + 2):
        failed.append("the held note's record is not in the file whole (%d with its key)" % len(held))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cc", help="C compiler (default: $CC, else LONGSHOT_MINGW's clang on Windows, else clang, gcc or cc)")
    a = p.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")   # (the logs carry the folder's non-ASCII name; a cp1252 console)
    cc = compiler(a.cc)
    results = []
    with tempfile.TemporaryDirectory(prefix="chain-recorder-\u30b2\u30fc\u30e0 Z\u00e9lda \U0001f3ae-") as tmp:
        d = Path(tmp)
        exe = build(cc, d)
        for mode in ("whole", "stuck", "empty", "fail"):
            out = d / ("chain-%s.bin" % mode)
            if mode == "fail":
                out.write_bytes(b"old capture\n")
                Path(str(out) + ".tmp").mkdir()
            rc, text = run(exe, out, mode)
            print("-- %s" % mode)
            print(text, end="")
            failed = []
            check(mode, rc, text, out, failed)
            results.append((mode, failed))
    for mode, failed in results:
        print("%s: %s" % (mode, "FAILED: " + "; ".join(failed) if failed else "ok"))
    if any(failed for _, failed in results):
        raise SystemExit("test_chain_recorder: FAILED")
    print("PASS: whole records (%d, the held note's among them, the exited thread by its name), the 4000 whole ones of a "
          "stuck recording, an empty recording written, a failed write leaving the old file" % (WORKERS * NOTES + 3))


if __name__ == "__main__":
    main()
