"""Check AArch64 fault direction with real SIGSEGVs and synthetic ESR records.

Run with: python -I -B tests/test_fault_write_aarch64.py --cc clang
"""
import argparse
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cc", "{cc}"]
RUN_ALL_SKIP = {"windows": "requires Linux AArch64 signal contexts"}

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""#define _GNU_SOURCE
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <ucontext.h>
#include <unistd.h>

#include "actual.inc"

static sigjmp_buf resume;
static volatile sig_atomic_t observed;
static volatile unsigned char *fault_page;

static void on_segv(int sig, siginfo_t *info, void *context) {
    if (sig != SIGSEGV || info->si_addr != fault_page || info->si_code != SEGV_ACCERR)
        _exit(2);
    observed = fault_was_write(context);
    siglongjmp(resume, 1);
}

static void check(const char *name, int got, int expected) {
    if (got != expected) {
        fprintf(stderr, "FAIL %s: got %d, expected %d\n", name, got, expected);
        exit(1);
    }
}

static void check_real_fault(int write_fault) {
    observed = -1;
    if (sigsetjmp(resume, 1) == 0) {
        if (write_fault)
            *fault_page = 1;
        else
            (void)*fault_page;
    }
    check(write_fault ? "SIGSEGV on write" : "SIGSEGV on read", observed, write_fault);
}

static void check_synthetic(void) {
    ucontext_t context = {0};
    struct fpsimd_context fpsimd = {.head = {FPSIMD_MAGIC, sizeof fpsimd}};
    unsigned char *records = (unsigned char *)context.uc_mcontext.__reserved;
    memcpy(records, &fpsimd, sizeof fpsimd);
    check("no ESR record", fault_was_write(&context), 0);

    struct esr_context esr = {.head = {ESR_MAGIC, sizeof esr}, .esr = (0x25u << 26) | (1u << 6)};
    unsigned char *esr_slot = records + sizeof fpsimd;
    // The zero-initialized header after ESR terminates the record chain.
    memcpy(esr_slot, &esr, sizeof esr);
    check("EL1 data abort with WnR", fault_was_write(&context), 1);
    esr.esr = 0x25u << 26;
    memcpy(esr_slot, &esr, sizeof esr);
    check("EL1 data abort without WnR", fault_was_write(&context), 0);
    esr.esr = (0x20u << 26) | (1u << 6);
    memcpy(esr_slot, &esr, sizeof esr);
    check("instruction abort with bit 6 set", fault_was_write(&context), 0);
}

int main(void) {
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) {
        perror("sysconf");
        return 1;
    }
    fault_page = mmap(NULL, page, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (fault_page == MAP_FAILED) {
        perror("mmap");
        return 1;
    }
    struct sigaction action = {.sa_sigaction = on_segv, .sa_flags = SA_SIGINFO};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGSEGV, &action, NULL) != 0) {
        perror("sigaction");
        return 1;
    }
    check_real_fault(1);
    check_real_fault(0);
    check_synthetic();
    munmap((void *)fault_page, page);
    puts("PASS: AArch64 SIGSEGV read/write and synthetic ESR records");
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine().lower() not in ("aarch64", "arm64"):
        print("SKIP: requires Linux AArch64 signal contexts")
        return

    source_path = ROOT / "host/posix/win32_posix.c"
    win32 = source_path.read_text(encoding="utf-8")
    # The first definition is AArch64 and the second is x86-64.
    actual = block(win32, "static int fault_was_write(", where=str(source_path), unique=False)
    with tempfile.TemporaryDirectory(prefix="fault-write-aarch64-") as temporary:
        folder = Path(temporary)
        (folder / "actual.inc").write_text(actual, encoding="utf-8")
        source = folder / "fixture.c"
        source.write_text(HARNESS, encoding="utf-8")
        exe = folder / "fixture"
        subprocess.run([args.cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                        str(source), "-o", str(exe)], check=True, timeout=30)
        subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == "__main__":
    main()
