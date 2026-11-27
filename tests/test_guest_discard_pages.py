"""Check exact 4 KiB discard ranges and host-page VirtualProtect rounding on Linux.

Run with: python -I -B tests/test_guest_discard_pages.py --cc clang
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cc", "{cc}"]
RUN_ALL_SKIP = {"windows": "requires Linux madvise, memfd_create and mprotect"}

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""#include "windows.h"
#include <dlfcn.h>

enum { GUEST_PAGE = 4096, PAGES = 4, PATTERN = 0xa5 };
// (variables, not constants: the window's bounds as the real ones are, so no compiler calls the cut test always true)
static volatile uintptr_t guest_lo = 0, guest_hi = 1;   // (a window no test range is in: discard_pages' own branch)
#define GUEST_LO guest_lo
#define GUEST_HI guest_hi
int hos_guest_memfd = -1;
static long test_page;

static long fixture_sysconf(int name) {
    return name == _SC_PAGESIZE ? test_page : sysconf(name);
}

static BOOL fail_errno(void) {
    perror("VirtualProtect");
    return FALSE;
}

#define sysconf fixture_sysconf
#include "actual.inc"
#undef sysconf

static void require(int ok, const char *what) {
    if (!ok) {
        perror(what);
        exit(1);
    }
}

// exact: the guest's rule, every byte of the range reads as zero; else (outside the guest window) only the whole host
// pages inside it, the bytes around them as they were
static void check_discard(const char *name, int (*discard)(void *, size_t), int exact,
                          unsigned char *p, size_t total, size_t start, size_t n) {
    memset(p, PATTERN, total);
    // On a 16 KiB kernel main's guest discard passes this unaligned start
    // straight to madvise: EINVAL (and the discarded bytes stay nonzero).
    errno = 0;
    int result = discard(p + start, n);
    if (result != 0) {
        fprintf(stderr, "FAIL %s: discard(offset=%zu, length=%zu) returned %d (%s)\n",
                name, start, n, result, strerror(errno));
        exit(1);
    }
    const size_t page = test_page;
    const size_t zlo = exact ? start : (start + page - 1) / page * page, zhi = exact ? start + n : (start + n) / page * page;
    for (size_t i = 0; i < total; ++i) {
        unsigned char expected = i >= zlo && i < zhi ? 0 : PATTERN;
        if (p[i] != expected) {
            fprintf(stderr, "FAIL %s: discard(offset=%zu, length=%zu), byte %zu is %#x, expected %#x\n",
                    name, start, n, i, p[i], expected);
            exit(1);
        }
    }
}

static void check_ranges(const char *name, int (*discard)(void *, size_t), int exact, unsigned char *p) {
    size_t page = test_page, total = PAGES * page;
    if (page > GUEST_PAGE) {
        check_discard(name, discard, exact, p, total, GUEST_PAGE, 3 * page - 2 * GUEST_PAGE);
        check_discard(name, discard, exact, p, total, page + GUEST_PAGE, GUEST_PAGE);
        check_discard(name, discard, exact, p, total, 2 * page - GUEST_PAGE, 2 * GUEST_PAGE);
    }
    check_discard(name, discard, exact, p, total, page, 2 * page);
}

// A one-byte write to a pipe reads the mapping in the kernel. A protected
// source byte produces EFAULT and a readable one produces one byte of data.
static void check_access(int *pipefd, const unsigned char *p, size_t offset, int readable) {
    errno = 0;
    ssize_t result = write(pipefd[1], p + offset, 1);
    if (readable && result == 1) {
        unsigned char value;
        require(read(pipefd[0], &value, 1) == 1, "read probe byte");
    } else if (readable || result != -1 || errno != EFAULT) {
        fprintf(stderr, "FAIL VirtualProtect: byte %zu should be %s (probe %zd, errno %d)\n",
                offset, readable ? "readable" : "inaccessible", result, errno);
        exit(1);
    }
}

static void check_protection(unsigned char *p, size_t real_page) {
    size_t page = test_page;
    int pipefd[2];
    require(pipe(pipefd) == 0, "pipe");
    // Start within the second page and end one byte into the third.
    size_t inset = page > GUEST_PAGE ? GUEST_PAGE : 1;
    require(VirtualProtect(p + page + inset, page - inset + 1, PAGE_NOACCESS, NULL), "protect");
    for (size_t i = 0; i < PAGES * page; i += real_page)
        check_access(pipefd, p, i, i < page || i >= 3 * page);
    require(VirtualProtect(p + page + inset, page - inset + 1, PAGE_READWRITE, NULL), "unprotect");
    for (size_t i = page; i < 3 * page; i += real_page)
        check_access(pipefd, p, i, 1);
    close(pipefd[0]);
    close(pipefd[1]);
}

static void check_mapping(int fd, size_t real_page) {
    size_t length = (PAGES + 1) * test_page;
    int flags = fd < 0 ? MAP_PRIVATE | MAP_ANONYMOUS : MAP_SHARED;
    unsigned char *mapping = mmap(NULL, length, PROT_READ | PROT_WRITE, flags, fd, 0);
    require(mapping != MAP_FAILED, "mmap");
    // Overmap so the tested range can begin on a simulated host-page boundary.
    size_t padding = (test_page - (uintptr_t)mapping % test_page) % test_page;
    unsigned char *p = mapping + padding;
    hos_guest_memfd = fd;
    check_ranges(fd < 0 ? "anonymous guest" : "memfd guest", hos_posix_guest_discard, 1, p);
    if (fd < 0) {
        check_ranges("non-guest", discard_pages, 0, p);
        check_protection(p, real_page);
    }
    require(munmap(mapping, length) == 0, "munmap");
}

int main(int argc, char **argv) {
    (void)argv;
    long real_page = sysconf(_SC_PAGESIZE);
    require(real_page > 0, "sysconf");
    test_page = argc > 1 ? 4 * real_page : real_page;
    require(dlsym(RTLD_DEFAULT, "hos_posix_guest_discard") != NULL, "find guest discard");
    check_mapping(-1, real_page);
    int fd = memfd_create("discard-fixture", MFD_CLOEXEC);
    require(fd >= 0, "memfd_create");
    require(ftruncate(fd, (PAGES + 1) * test_page) == 0, "ftruncate");
    check_mapping(fd, real_page);
    close(fd);
    printf("PASS: guest discards zero exactly their bytes (anonymous and memfd), non-guest ones their whole host pages; "
           "VirtualProtect rounds to %ld-byte pages (kernel page: %ld)\n", test_page, real_page);
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    host = (ROOT / "host/hos_main.c").read_text(encoding="utf-8")
    posix = ROOT / "host/posix"
    win32 = (posix / "win32_posix.c").read_text(encoding="utf-8")
    actual = [block(host, "int hos_posix_guest_discard(", where="host/hos_main.c")]
    actual.extend(block(win32, marker, where="host/posix/win32_posix.c") for marker in (
        "static int prot_of(", "static uintptr_t host_page(", "static int discard_pages(", "BOOL VirtualProtect(",
    ))
    with tempfile.TemporaryDirectory(prefix="guest-discard-pages-") as temporary:
        folder = Path(temporary)
        (folder / "actual.inc").write_text("\n\n".join(actual), encoding="utf-8")
        source = folder / "fixture.c"
        source.write_text(HARNESS, encoding="utf-8")
        exe = folder / "fixture"
        subprocess.run([args.cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(posix),
                        "-rdynamic", str(source), "-ldl", "-o", str(exe)], check=True, timeout=30)
        subprocess.run([str(exe)], check=True, timeout=10)
        if os.sysconf("SC_PAGESIZE") == 4096:
            subprocess.run([str(exe), "simulate-larger-page"], check=True, timeout=10)


if __name__ == "__main__":
    main()
