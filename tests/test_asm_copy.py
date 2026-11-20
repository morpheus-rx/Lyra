"""The capture's temporal copies (gpu/asm/copy.S lsasm_copy, lsasm_copy_cold) copy memcpy's bytes and nothing past them, and
a fault on the source inside any copy kernel (those two, gpu/vk/asm/copy_nt.S lsasm_copy_nt) unwinds to the caller.

lsasm_copy_cold is the guarded copy's default and copy_part's own copy (gpu/vk/vk_memory.cpp), lsasm_copy, the same body
with rep movsb from 16 KB (AVX2), with RX_VK_CAPTURE_REP=0; memcpy with RX_VK_CAPTURE_ASM=0. Each checked against memcpy
for sizes 0-9300 at every alignment of source and destination within a line, the sizes around each of its strategies'
edges (256 bytes, 4 KB, 16 KB, 1.5 MB) and up to 9 MB, with guard bytes on both sides of the destination. On
Windows guarded_copy calls the kernel inside __try: a source that runs into a PAGE_NOACCESS page in each of the kernels'
paths (the small copies, the vector loop, rep movsb, the streamed lines, a head and a tail) faults, a vectored handler
unwinds the kernel through its SEH data (RtlVirtualUnwind), and the caller (tests/asm_copy_harness.S) must go on with
every callee-saved register it set. Both CPU levels, both conventions (tests/asm_kit.py).

python -I -B tests/test_asm_copy.py --cxx <compiler>
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asm_kit

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

FIXTURE = r'''
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include "gpu/asm/copy.h"
#include "gpu/vk/asm/copy_nt.h"
#ifdef _WIN32
#include <windows.h>
#endif
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
typedef void* (LSASM_ABI *Copy)(void*, const void*, size_t);
extern "C" LSASM_ABI uint64_t lsasm_copy_harness(Copy fn, const uint64_t args[3], uint64_t* result);

// (every alignment of src and dst within a line for n: the kernel against memcpy, the bytes around dst unchanged)
static long check_size(Copy fn, uint8_t* sbase, uint8_t* dbase, uint8_t* wbase, size_t n) {
    long checked = 0;
    for (size_t so = 0; so < 64; so++)
        for (size_t dof = 0; dof < 64; dof++) {
            std::memcpy(wbase + dof, sbase + so, n);
            CHECK(fn(dbase + dof, sbase + so, n) == dbase + dof);
            if (std::memcmp(dbase - 64, wbase - 64, n + 192) != 0) {
                std::fprintf(stderr, "n %zu, src +%zu, dst +%zu\n", n, so, dof);
                CHECK(!"the bytes differ");
            }
            std::memset(dbase + dof, 0xA5, n);
            std::memset(wbase + dof, 0xA5, n);
            checked++;
        }
    return checked;
}

#ifdef _WIN32
static int unwound;
static LONG CALLBACK on_fault(EXCEPTION_POINTERS* e) {
    if (e->ExceptionRecord->ExceptionCode != EXCEPTION_ACCESS_VIOLATION) return EXCEPTION_CONTINUE_SEARCH;
    CONTEXT* c = e->ContextRecord;
    DWORD64 base = 0;
    PRUNTIME_FUNCTION f = RtlLookupFunctionEntry(c->Rip, &base, nullptr);
    if (!f) {
        std::fprintf(stderr, "FAIL: no unwind data at the fault\n");
        std::_Exit(3);
    }
    void* data = nullptr;
    DWORD64 frame = 0;
    RtlVirtualUnwind(UNW_FLAG_NHANDLER, base, c->Rip, f, c, &data, &frame, nullptr);
    c->Rax = 0xFA17;   // (as if the kernel returned it: the caller goes on from its return address)
    unwound++;
    return EXCEPTION_CONTINUE_EXECUTION;
}
#endif

int main() {
    const size_t M = 9300;
    std::vector<uint8_t> src(M + 256), dst(M + 512, 0xA5), want(M + 512, 0xA5);
    for (size_t i = 0; i < src.size(); i++) src[i] = (uint8_t)(i * 131 + 7);
    uint8_t* const sbase = (uint8_t*)(((uintptr_t)src.data() + 63) & ~(uintptr_t)63);
    uint8_t* const dbase = (uint8_t*)(((uintptr_t)dst.data() + 63) & ~(uintptr_t)63) + 64;   // (64 guard bytes before)
    uint8_t* const wbase = want.data() + (dbase - dst.data());
    for (Copy fn : {(Copy)lsasm_copy, (Copy)lsasm_copy_cold}) {
        long checked = 0;
        for (size_t n = 0; n <= M; n += n < 640 ? 1 : 37) checked += check_size(fn, sbase, dbase, wbase, n);
        for (size_t n : {1023, 1024, 1025, 2047, 2048, 2049, 4095, 4096, 4097, 8191, 8192, 8193, 9216})
            checked += check_size(fn, sbase, dbase, wbase, n);
        {   // (around rep movsb's edges (4 KB, 16 KB) and the streamed one (1.5 MB), a 9 MB run; a few alignments each)
            const size_t big = (9u << 20) + 4093;
            std::vector<uint8_t> s2(big + 128), d2(big + 256), w2(big + 256);
            for (size_t i = 0; i < s2.size(); i++) s2[i] = (uint8_t)((i >> 3) * 2654435761u + i);
            uint8_t* const s = (uint8_t*)(((uintptr_t)s2.data() + 63) & ~(uintptr_t)63);
            uint8_t* const d = (uint8_t*)(((uintptr_t)d2.data() + 63) & ~(uintptr_t)63) + 64;
            uint8_t* const w = w2.data() + (d - d2.data());
            static const size_t sizes[] = {4095, 4096, 4097, 12288, 16383, 16384, 16385, 65539, (1u << 20) + 77, 0x17FFFF,
                                           0x180000, 0x180001, 0x180040, (2u << 20) + 1, big};
            static const size_t offs[][2] = {{0, 0}, {13, 51}, {63, 1}, {1, 63}, {32, 32}};
            for (size_t n : sizes)
                for (auto& o : offs) {
                    std::memset(d2.data(), 0xA5, d2.size());
                    std::memset(w2.data(), 0xA5, w2.size());
                    std::memcpy(w + o[1], s + o[0], n);
                    CHECK(fn(d + o[1], s + o[0], n) == d + o[1]);
                    CHECK(std::memcmp(d2.data(), w2.data(), d2.size()) == 0);
                    checked++;
                }
        }
        std::printf("PASS %s: %ld copies (%s)\n", fn == (Copy)lsasm_copy ? "lsasm_copy" : "lsasm_copy_cold", checked,
#ifdef __AVX2__
                    "AVX2"
#else
                    "SSE2"
#endif
        );
    }

    // (each path of both kernels through the harness: the callee-saved registers come back; on Windows, the source
    // running into a no-access page: the kernel unwound, the caller goes on with them)
    const size_t room = (4u << 20);
    uint8_t* out = (uint8_t*)std::malloc(room + 128);
    CHECK(out);
#ifdef _WIN32
    uint8_t* const region = (uint8_t*)VirtualAlloc(nullptr, room + 4096, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    CHECK(region);
    for (size_t i = 0; i < room; i++) region[i] = (uint8_t)i;
    DWORD old = 0;
    CHECK(VirtualProtect(region + room, 4096, PAGE_NOACCESS, &old));
    AddVectoredExceptionHandler(1, on_fault);
#else
    uint8_t* const region = (uint8_t*)std::malloc(room);
    CHECK(region);
    for (size_t i = 0; i < room; i++) region[i] = (uint8_t)i;
#endif
    uint8_t* const guard = region + room;
    struct Case { const char* what; Copy fn; size_t n, before, dst_off; };
    // (before: the source's start, that many bytes before the no-access page; dst_off: dst's offset within a line)
    const Case cases[] = {
        {"lsasm_copy, under 64 bytes", lsasm_copy, 40, 20, 0},
        {"lsasm_copy, 65-256 bytes", lsasm_copy, 200, 100, 3},
        {"lsasm_copy, the vector loop", lsasm_copy, 1000, 500, 5},
        {"lsasm_copy, the vector loop's tail", lsasm_copy, 1000, 999, 0},
        {"lsasm_copy, rep movsb", lsasm_copy, 20000, 10000, 7},
        {"lsasm_copy, rep movsb's head", lsasm_copy, 20000, 10, 7},
        {"lsasm_copy, streamed lines", lsasm_copy, 2u << 20, 1u << 20, 0},
        {"lsasm_copy, streamed head", lsasm_copy, 2u << 20, 10, 1},
        {"lsasm_copy, streamed tail", lsasm_copy, (2u << 20) + 5, (2u << 20) + 3, 0},
        {"lsasm_copy_cold, the vector loop", lsasm_copy_cold, 3000, 1500, 5},
        {"lsasm_copy_cold, rep movsb from 4 KB", lsasm_copy_cold, 8192, 6000, 0},
        {"lsasm_copy_cold, rep movsb's head", lsasm_copy_cold, 4096, 10, 7},
        {"lsasm_copy_cold, streamed lines", lsasm_copy_cold, 2u << 20, 1u << 20, 0},
        {"lsasm_copy_nt, under 256 bytes", lsasm_copy_nt, 200, 100, 0},
        {"lsasm_copy_nt, its head", lsasm_copy_nt, 1000, 10, 1},
        {"lsasm_copy_nt, streamed lines", lsasm_copy_nt, 9000, 4000, 0},
        {"lsasm_copy_nt, its tail", lsasm_copy_nt, 1000, 998, 0},
    };
    int faults = 0;
    for (const Case& c : cases) {
        uint64_t r = 0;
        const uint64_t fine[3] = {(uint64_t)(out + c.dst_off), (uint64_t)region, c.n};
        const uint64_t kept = lsasm_copy_harness(c.fn, fine, &r);
        if (kept) std::fprintf(stderr, "%s: callee-saved registers changed: %#llx\n", c.what, (unsigned long long)kept);
        CHECK(kept == 0 && r == (uint64_t)(out + c.dst_off));
        CHECK(std::memcmp(out + c.dst_off, region, c.n) == 0);
#ifdef _WIN32
        const uint64_t bad[3] = {(uint64_t)(out + c.dst_off), (uint64_t)(guard - c.before), c.n};
        r = 0;
        const int was = unwound;
        const uint64_t after = lsasm_copy_harness(c.fn, bad, &r);
        if (after) std::fprintf(stderr, "%s: callee-saved registers changed by the unwind: %#llx\n", c.what, (unsigned long long)after);
        if (unwound != was + 1) std::fprintf(stderr, "%s: %d faults unwound\n", c.what, unwound - was);
        CHECK(unwound == was + 1 && after == 0 && r == 0xFA17);
        faults++;
#else
        (void)guard;
#endif
    }
    std::printf("PASS copy kernels: %d paths keep the callee-saved registers, %d faults unwound to the caller\n",
                (int)(sizeof cases / sizeof cases[0]), faults);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=os.environ.get("CXX") or "g++", help="the C++ compiler (default: CXX, else g++)")
    parser.add_argument("--clang", help="the clang of the cross assembly (default: beside --cxx, else on PATH)")
    args = parser.parse_args()
    if not asm_kit.x86_64():
        print("SKIP: not an x86-64 host")
        return
    with tempfile.TemporaryDirectory(prefix="asm-copy-") as tmp:
        asm_kit.run_fixture(args.cxx, "asm_copy", FIXTURE, [asm_kit.ROOT / "gpu/asm/copy.S", asm_kit.ROOT / "gpu/vk/asm/copy_nt.S",
                                                            asm_kit.ROOT / "tests/asm_copy_harness.S"], tmp, clang=args.clang)


if __name__ == "__main__":
    main()
