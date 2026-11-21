"""nvnCommandBufferReportCounter's first-report flag (host/nvn_native.c, #1955): the first report of each counter type
logs one line and sets the type's flag; a later report of a seen type makes no locked exchange.

The `seen` block is cut out of the function and compiled with the host's optimisation flags (nx2/build.py host_fl), with
its flags moved out of the block so the checks can read them, hos_log counting lines and InterlockedExchange counting
calls (each one a locked write to the line every recording thread shares). The checks:

- one thread, every type below 64: the flag is 0 before the first report and 1 after it; the first report logs one line
  and makes one locked exchange (the one that decides who logs); 1000 later reports log nothing and make no exchange; a
  type of 64 or more logs nothing, makes no exchange and sets no flag;
- two threads, 20000 rounds, each round a new type both report at once (released together from a start line), then 8
  times more: one line between them, the flag set, at most one exchange a thread and at least one in all, and no
  exchange in the later reports. The fixture prints in how many rounds both threads read the flag clear (both made the
  exchange).

The broken variants must fail, each at its own check: main's form before #1955 (a locked exchange at every report) at
"a later report of a seen type makes no locked exchange"; a plain read, then a plain write (no exchange) at "the first
report of a type makes one locked exchange"; the read alone, the flag never set, at "the first report of a type sets its
flag to 1". Two threads logging the same type is a race no fixture can force: it needs both threads between the read
and the write in the same few nanoseconds, so a round catches it only when the scheduler lets them meet (on a PC with
two free cores, often; on one core, never). The plain read and write is therefore caught by the first report's exchange
count, which does not depend on timing; the rounds report the double lines they see, and no check depends on seeing one.

python -I -B tests/test_nvn_report_counter_flag.py [--cc clang] [--source host/nvn_native.c]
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
from srccut import block, find   # noqa: E402

RUN_ALL_ARGS = ["--cc", "clang"]

ROOT = Path(__file__).resolve().parents[1]

# (nx2/build.py host_fl: the runtime's C is built at -O2; -w for the fixture's own stand-ins)
HOST_FLAGS = ["-O2", "-g0", "-mcx16", "-w"]

SEEN = "static volatile LONG seen[64];"
LOAD = "!__atomic_load_n(&seen[U32(1)], __ATOMIC_RELAXED)"
EXCHANGE = "!InterlockedExchange(&seen[U32(1)], 1)"
TEST = LOAD + " && " + EXCHANGE
# (name, the first-report test as that variant writes it, the check that must catch it)
BROKEN = (
    ("main's form before #1955: a locked exchange at every report", EXCHANGE,
     "a later report of a seen type makes no locked exchange"),
    ("a plain read, then a plain write (no exchange)", "!seen[U32(1)] && (seen[U32(1)] = 1)",
     "the first report of a type makes one locked exchange"),
    ("the read alone: the flag never set", LOAD,
     "the first report of a type sets its flag to 1"),
)

FIXTURE = r"""
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#undef InterlockedExchange
#else
#include <pthread.h>
#include <sched.h>
typedef int32_t LONG;   /* (host/posix/windows.h) */
#endif

typedef struct { uint64_t x[32]; } Ctx;
#define U32(i) ((uint32_t)c->x[i])

/* the block's flags, moved out of it so the checks can read them */
@SEEN@

/* every InterlockedExchange counted: all threads', and this thread's own */
static long exchanges;
static _Thread_local long my_exchanges;
static LONG counted_exchange(volatile LONG *p, LONG v) {
    __atomic_fetch_add(&exchanges, 1, __ATOMIC_RELAXED);
    my_exchanges++;
    return __atomic_exchange_n(p, v, __ATOMIC_SEQ_CST);
}
#define InterlockedExchange(p, v) counted_exchange((p), (v))

/* every hos_log line counted; the first one kept to show */
static long logs;
static char first_line[256];
static void hos_log(const char *fmt, ...) {
    char line[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    if (__atomic_fetch_add(&logs, 1, __ATOMIC_SEQ_CST) == 0)
        memcpy(first_line, line, sizeof line);
}

/* the block cut from nvnCommandBufferReportCounter */
static __attribute__((noinline)) void report(Ctx *c)
@REPORT@

static const char *failed[32];
static long failed_times[32];
static int nfailed;
static void check(int ok, const char *what) {
    if (ok)
        return;
    for (int i = 0; i < nfailed; i++)
        if (!strcmp(failed[i], what)) {
            failed_times[i]++;
            return;
        }
    if (nfailed < 32)
        failed[nfailed] = what, failed_times[nfailed++] = 1;
}

#ifdef _WIN32
static void yield_now(void) { SwitchToThread(); }
#else
static void yield_now(void) { sched_yield(); }
#endif
static void spin_until(int *p, int v) {
    unsigned n = 0;
    while (__atomic_load_n(p, __ATOMIC_ACQUIRE) != v)
        if (++n > 2000)
            yield_now(), n = 0;
}

enum { TYPES = 64, LATER = 1000, ROUNDS = 20000, RACE_LATER = 8 };
static int round_no, ready, done;
static unsigned round_type;
static long first_ex[2], later_ex[2];

static void worker(int me) {
    Ctx ctx, *c = &ctx;
    memset(c, 0, sizeof *c);
    c->x[30] = 0x2000 + me;
    for (int r = 1; r <= ROUNDS; r++) {
        __atomic_fetch_add(&ready, 1, __ATOMIC_ACQ_REL);
        spin_until(&round_no, r);   /* (the start line: both threads let go at once) */
        c->x[1] = round_type;
        long e0 = my_exchanges;
        report(c);
        long e1 = my_exchanges;
        for (int k = 0; k < RACE_LATER; k++)
            report(c);
        first_ex[me] = e1 - e0, later_ex[me] = my_exchanges - e1;
        __atomic_fetch_add(&done, 1, __ATOMIC_ACQ_REL);
    }
}
#ifdef _WIN32
static DWORD WINAPI worker_entry(LPVOID arg) { worker((int)(intptr_t)arg); return 0; }
#else
static void *worker_entry(void *arg) { worker((int)(intptr_t)arg); return NULL; }
#endif

int main(void) {
    Ctx ctx, *c = &ctx;
    memset(c, 0, sizeof *c);

    /* one thread: each type's first report, then its later ones */
    for (unsigned t = 0; t < TYPES; t++) {
        c->x[1] = t, c->x[30] = 0x1000 + t;
        check(seen[t] == 0, "a type's flag is 0 before its first report");
        long l0 = logs, e0 = my_exchanges;
        report(c);
        check(logs - l0 == 1, "the first report of a type logs one line");
        check(seen[t] == 1, "the first report of a type sets its flag to 1");
        check(my_exchanges - e0 == 1,
              "the first report of a type makes one locked exchange (the one that decides who logs)");
        l0 = logs, e0 = my_exchanges;
        for (int k = 0; k < LATER; k++)
            report(c);
        check(logs == l0, "a later report of a seen type logs nothing");
        check(my_exchanges == e0, "a later report of a seen type makes no locked exchange");
        check(seen[t] == 1, "a seen type's flag stays 1");
    }
    printf("first line: %s\n", first_line);
    static const uint64_t past[] = {64, 65, 1000, 0xffffffffu};
    for (unsigned i = 0; i < sizeof past / sizeof past[0]; i++) {
        for (unsigned t = 0; t < TYPES; t++)
            seen[t] = 0;
        long l0 = logs, e0 = my_exchanges;
        c->x[1] = past[i];
        report(c);
        int clear = 1;
        for (unsigned t = 0; t < TYPES; t++)
            clear &= seen[t] == 0;
        check(logs == l0 && my_exchanges == e0 && clear,
              "a type of 64 or more logs nothing, makes no exchange, sets no flag");
    }

    /* two threads: a new type reported by both at once, then again by each */
#ifdef _WIN32
    HANDLE th[2];
    for (int i = 0; i < 2; i++)
        th[i] = CreateThread(NULL, 0, worker_entry, (LPVOID)(intptr_t)i, 0, NULL);
#else
    pthread_t th[2];
    for (int i = 0; i < 2; i++)
        pthread_create(&th[i], NULL, worker_entry, (void *)(intptr_t)i);
#endif
    long both = 0, doubled = 0;
    for (int r = 1; r <= ROUNDS; r++) {
        unsigned t = (unsigned)r % TYPES;
        round_type = t;
        __atomic_store_n(&seen[t], 0, __ATOMIC_RELAXED);
        long l0 = __atomic_load_n(&logs, __ATOMIC_ACQUIRE);
        spin_until(&ready, 2 * r);
        __atomic_store_n(&round_no, r, __ATOMIC_RELEASE);
        spin_until(&done, 2 * r);
        long lines = __atomic_load_n(&logs, __ATOMIC_ACQUIRE) - l0;
        doubled += lines > 1;
        both += first_ex[0] == 1 && first_ex[1] == 1;
        check(lines == 1, "two threads reporting a new type at once log one line between them");
        check(seen[t] == 1, "two threads reporting a new type at once leave its flag at 1");
        check(first_ex[0] <= 1 && first_ex[1] <= 1,
              "a thread's first report of a type makes at most one locked exchange");
        check(first_ex[0] + first_ex[1] >= 1,
              "two threads reporting a new type at once make at least one locked exchange");
        check(later_ex[0] == 0 && later_ex[1] == 0,
              "after its first report, a thread's later reports of the type make no locked exchange");
    }
#ifdef _WIN32
    WaitForMultipleObjects(2, th, TRUE, INFINITE);
#else
    for (int i = 0; i < 2; i++)
        pthread_join(th[i], NULL);
#endif
    printf("race: %d rounds; both threads read the flag clear (both made the exchange) in %ld;"
           " two lines or more in %ld\n",
           ROUNDS, both, doubled);
    for (int i = 0; i < nfailed; i++)
        printf("FAIL: %s (%ld times)\n", failed[i], failed_times[i]);
    if (nfailed)
        return 1;
    puts("ok");
    return 0;
}
"""


def cut(source, where):
    """nvnCommandBufferReportCounter's `seen` block, its flags' declaration taken out (the fixture has them)"""
    function = block(source, "NV(nvnCommandBufferReportCounter) {", where)
    report = block(function, "{   /* (which counters the game reads", where)
    find(report, SEEN, where)
    return report.replace(SEEN, "", 1)


def run(cc, folder, name, body):
    """Builds the fixture around this block and runs it: (exit code, output, the checks that failed)"""
    c, exe = folder / (name + ".c"), folder / (name + ".exe")
    c.write_text(FIXTURE.replace("@SEEN@", SEEN).replace("@REPORT@", body), encoding="utf-8")
    subprocess.run([cc] + HOST_FLAGS + ([] if os.name == "nt" else ["-pthread"]) + [str(c), "-o", str(exe)], check=True,
                   timeout=120)
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    return r.returncode, out, re.findall(r"^FAIL: (.*)$", out, re.M)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--source", type=Path, default=ROOT / "host" / "nvn_native.c")
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if not cc:
        raise SystemExit("C compiler not found: " + args.cc)
    where = str(args.source)
    body = cut(args.source.read_text(encoding="utf-8"), where)
    with tempfile.TemporaryDirectory(prefix="nvn-report-flag-") as temporary:
        folder = Path(temporary)
        code, out, fails = run(cc, folder, "source", body)
        print(out, end="")
        if code or fails or "\nok" not in out:
            raise SystemExit("FAIL: nvnCommandBufferReportCounter's first-report flag in %s (exit %d): %s"
                             % (where, code, "; ".join(fails) or "no result"))
        if body.count(TEST) != 1:
            raise SystemExit("FAIL: %s no longer tests a report as `%s`: update the broken variants with the source"
                             % (where, TEST))
        for i, (name, test, expected) in enumerate(BROKEN):
            code, out, fails = run(cc, folder, "broken%d" % i, body.replace(TEST, test))
            race = re.search(r"^race: .*$", out, re.M)
            print("broken variant (%s): %s; %s" % (name, "; ".join(fails) or "no check failed",
                                                   race.group(0) if race else "no race line"))
            if code == 0 or not any(f.startswith(expected) for f in fails):
                raise SystemExit("FAIL: the broken variant (%s) is not caught at '%s'" % (name, expected))
        print("ok: the first report of each type logs once and sets its flag; later reports make no locked exchange; "
              "%d broken variants caught" % len(BROKEN))


if __name__ == "__main__":
    main()
