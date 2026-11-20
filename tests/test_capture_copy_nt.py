"""The capture's non-temporal copy (gpu/vk/asm/copy_nt.S lsasm_copy_nt) copies the C copy_nt's bytes and nothing past them,
and the capture's copies are wired to the kernels (gpu/vk/vk_memory.cpp).

lsasm_copy_nt copies a capture's pages with streaming stores in whole 64-byte lines of the destination, and plain copies
for the head up to the destination's next line and for the tail. This cuts the C copy_nt out of the source (the copy
RX_VK_CAPTURE_ASM=0 keeps) and checks the kernel against it for sizes 0-9300 and a 9 MB run, at every alignment of source
and destination within a line, with guard bytes on both sides of the destination, at both CPU levels and in both
conventions (tests/asm_kit.py).

The wiring: capture_nt, capture_asm, capture_rep, copy_part's copy (capture_copy) and the guarded copy (guarded_memcpy) are
cut out of the source as they stand there, in its order, and linked with the kernels; each run is a process of its own
started with exactly the switches given (RX_VK_CAPTURE_NT, RX_VK_CAPTURE_ASM, RX_VK_CAPTURE_REP: each unset, 0, off,
" No ", 1, yes, 2 (not one of the off words), REP with ASM=0, NT=1 with the others unset and with ASM=0, and REP=0 again)
and checks the copies they select: lsasm_copy_cold for both (lsasm_copy with RX_VK_CAPTURE_REP=0), lsasm_copy_nt for the
guarded one with RX_VK_CAPTURE_NT=1; memcpy and copy_nt with RX_VK_CAPTURE_ASM=0 whatever RX_VK_CAPTURE_REP says (the
guarded copy reads capture_copy: set up after it). Each run then sets the variables the other way and checks the readers
still answer the same (read once). From the source's text: copy_part's own copies go through capture_copy, and
copy_part fences after its page-by-page retry, whichever copy runs (a copy that left at a fault did not reach its own
fence; lsasm_copy_cold, lsasm_copy and memcpy stream too over 1.5 MB).
A fault inside the kernels: tests/test_asm_copy.py.

python -I -B tests/test_capture_copy_nt.py --cxx <compiler>
Skipped on hosts that are not x86-64 (after the source checks).
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asm_kit
from srccut import block, between

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = asm_kit.ROOT

SWITCHES = ("RX_VK_CAPTURE_NT", "RX_VK_CAPTURE_ASM", "RX_VK_CAPTURE_REP")
# (the switches in each run's own environment (None: unset), and the copies they select: copy_part's (capture_copy), the
# guarded copy's (guarded_memcpy))
WIRING_RUNS = (
    ((None, None, None), "lsasm_copy_cold", "lsasm_copy_cold"),
    ((None, None, "0"), "lsasm_copy", "lsasm_copy"),
    ((None, None, "off"), "lsasm_copy", "lsasm_copy"),
    ((None, None, " No "), "lsasm_copy", "lsasm_copy"),
    ((None, None, "1"), "lsasm_copy_cold", "lsasm_copy_cold"),
    ((None, None, "yes"), "lsasm_copy_cold", "lsasm_copy_cold"),
    ((None, None, "2"), "lsasm_copy_cold", "lsasm_copy_cold"),
    ((None, "0", None), "memcpy", "memcpy"),
    ((None, "off", "1"), "memcpy", "memcpy"),
    ((None, " No ", "0"), "memcpy", "memcpy"),
    ((None, "yes", None), "lsasm_copy_cold", "lsasm_copy_cold"),
    ((None, "2", "0"), "lsasm_copy", "lsasm_copy"),
    (("1", None, None), "lsasm_copy_cold", "lsasm_copy_nt"),
    (("1", None, "0"), "lsasm_copy", "lsasm_copy_nt"),
    (("1", "0", None), "memcpy", "copy_nt"),
    ((None, None, "0"), "lsasm_copy", "lsasm_copy"),
)

# (the wiring as gpu/vk/vk_memory.cpp has it, from capture_nt to the guarded copy's fence; argv names the copies expected)
WIRING = r'''
#include <immintrin.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "gpu/vk/compat/longshot_env.h"
#include "gpu/asm/copy.h"
#include "gpu/vk/asm/copy_nt.h"
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr,"FAIL:%d %s\n",__LINE__,#x); std::exit(1); } } while (0)
/* COPY_NT */
/* WIRING */
typedef void* (*Copy)(void*, const void*, size_t);
static const char* name_of(Copy f) {
    return f == lsasm_copy_cold ? "lsasm_copy_cold" : f == lsasm_copy ? "lsasm_copy" : f == lsasm_copy_nt ? "lsasm_copy_nt"
         : f == copy_nt ? "copy_nt" : f == (Copy)std::memcpy ? "memcpy" : f ? "another copy" : "none";
}
static void set_env(const char* name, const char* v) {   // (the process's own environment, as getenv reads it)
#ifdef _WIN32
    CHECK(_putenv_s(name, v) == 0);
#else
    CHECK(setenv(name, v, 1) == 0);
#endif
}
int main(int argc, char** argv) {
    CHECK(argc == 3);
    const char *copy = name_of(capture_copy), *guarded = name_of(guarded_memcpy);
    if (std::strcmp(copy, argv[1]) || std::strcmp(guarded, argv[2])) {
        std::fprintf(stderr, "capture_copy is %s, the guarded copy %s: %s and %s expected\n", copy, guarded, argv[1], argv[2]);
        return 1;
    }
    const bool nt = capture_nt(), as = capture_asm(), rep = capture_rep();
    set_env("RX_VK_CAPTURE_NT", nt ? "0" : "1");
    set_env("RX_VK_CAPTURE_ASM", as ? "0" : "1");
    set_env("RX_VK_CAPTURE_REP", rep ? "0" : "1");
    if (capture_nt() != nt || capture_asm() != as || capture_rep() != rep) {
        std::fprintf(stderr, "a switch read again after its variable was set the other way\n");
        return 1;
    }
    std::printf("capture_copy %s, the guarded copy %s; the same answers after the switches were set the other way\n", copy,
                guarded);
    return 0;
}
'''

FIXTURE = r'''
#include <immintrin.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include "gpu/vk/asm/copy_nt.h"
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr,"FAIL:%d %s\n",__LINE__,#x); std::exit(1); } } while (0)
// (the reference: gpu/vk/vk_memory.cpp's C copy_nt, cut from the source)
/* COPY_NT */
int main() {
    const size_t M = 9300;
    std::vector<uint8_t> src(M + 256), dst(M + 512, 0xA5), want(M + 512, 0xA5);
    for (size_t i = 0; i < src.size(); i++) src[i] = (uint8_t)(i * 131 + 7);
    uint8_t* const sbase = (uint8_t*)(((uintptr_t)src.data() + 63) & ~(uintptr_t)63);
    uint8_t* const dbase = (uint8_t*)(((uintptr_t)dst.data() + 63) & ~(uintptr_t)63) + 64;   // (64 guard bytes before)
    uint8_t* const wbase = want.data() + (dbase - dst.data());
    long checked = 0;
    for (size_t n = 0; n <= M; n += n < 640 ? 1 : 37)
        for (size_t so = 0; so < 64; so++)
            for (size_t dof = 0; dof < 64; dof++) {
                copy_nt(wbase + dof, sbase + so, n);
                CHECK(lsasm_copy_nt(dbase + dof, sbase + so, n) == dbase + dof);
                if (std::memcmp(dbase - 64, wbase - 64, n + 192) != 0) {   // (the guard bytes on both sides too)
                    std::fprintf(stderr, "n %zu, src +%zu, dst +%zu\n", n, so, dof);
                    CHECK(!"the bytes differ");
                }
                std::memset(dbase + dof, 0xA5, n);
                std::memset(wbase + dof, 0xA5, n);
                checked++;
            }
    {   // (a submit's worth: 9 MB and some, a few alignments)
        const size_t big = (9u << 20) + 4093;
        std::vector<uint8_t> s2(big + 128), d2(big + 256), w2(big + 256);
        for (size_t i = 0; i < s2.size(); i++) s2[i] = (uint8_t)((i >> 3) * 2654435761u + i);
        static const size_t offs[][2] = {{0, 0}, {13, 51}, {63, 1}};
        for (auto& o : offs) {
            std::memset(d2.data(), 0xA5, d2.size());
            std::memset(w2.data(), 0xA5, w2.size());
            copy_nt(w2.data() + 64 + o[1], s2.data() + o[0], big);
            CHECK(lsasm_copy_nt(d2.data() + 64 + o[1], s2.data() + o[0], big) == d2.data() + 64 + o[1]);
            CHECK(std::memcmp(d2.data(), w2.data(), d2.size()) == 0);
            checked++;
        }
    }
    std::printf("PASS lsasm_copy_nt: %ld copies (%s)\n", checked,
#ifdef __AVX2__
                "AVX2"
#else
                "SSE2"
#endif
    );
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=os.environ.get("CXX") or "g++", help="the C++ compiler (default: CXX, else g++)")
    parser.add_argument("--clang", help="the clang of the cross assembly (default: beside --cxx, else on PATH)")
    args = parser.parse_args()
    source = (ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8")
    fence = block(source, "inline void copy_fence()", unique=False)   # (the x86-64 one: the other is empty)
    if "_mm_sfence();" not in fence or "capture_nt" in fence:
        raise SystemExit("copy_fence does not fence after every copy: lsasm_copy and memcpy stream over 1.5 MB too")
    part = block(source, "void copy_part(const CopyPart& w)")
    if "std::memcpy" in part or part.count("capture_copy(") != 3:
        raise SystemExit("copy_part's own copies (the pairs, the staged pages) do not all go through capture_copy")
    # (the page-by-page retries: copy_part's plain and staged copies (the shadow staging), each fenced after its loop)
    retries = [i for i in range(len(part)) if part.startswith("for (int64_t q = a; q < b; q++)", i)]
    if len(retries) < 2:
        raise SystemExit("copy_part's page-by-page retries not found")
    for at in retries:
        if "copy_fence();" not in part[at:part.index("};", at)]:
            raise SystemExit("copy_part does not fence after its page-by-page retry")
    if not asm_kit.x86_64():
        print("SKIP: not an x86-64 host")
        return
    copy_nt = block(source, "__attribute__((noinline)) void* copy_nt(")
    wiring = between(source, "bool capture_nt() {", "/// (a copy that left at a fault did not reach its fence")
    with tempfile.TemporaryDirectory(prefix="capture-copy-nt-") as tmp:
        asm_kit.run_fixture(args.cxx, "capture_copy_nt", FIXTURE.replace("/* COPY_NT */", copy_nt),
                            [ROOT / "gpu/vk/asm/copy_nt.S"], tmp, clang=args.clang)
        cpp = Path(tmp) / "capture_wiring.cpp"
        cpp.write_text(WIRING.replace("/* COPY_NT */", copy_nt).replace("/* WIRING */", wiring), encoding="utf-8")
        exe = asm_kit.build(args.cxx, cpp, [ROOT / "gpu/asm/copy.S", ROOT / "gpu/vk/asm/copy_nt.S"],
                            Path(tmp) / "capture_wiring", "x86-64", [])
        for values, copy, guarded in WIRING_RUNS:   # (each in a process of its own, started with exactly these switches)
            env = {k: v for k, v in os.environ.items() if k not in SWITCHES}
            env.update((k, v) for k, v in zip(SWITCHES, values) if v is not None)
            said = ", ".join("%s %s" % (k, "unset" if v is None else "=%r" % v) for k, v in zip(SWITCHES, values))
            r = subprocess.run([str(exe), copy, guarded], env=env, capture_output=True, text=True, timeout=60)
            if r.returncode:
                sys.stderr.write(r.stdout + r.stderr)
                raise SystemExit("FAIL capture wiring: %s: exit %d" % (said, r.returncode))
            print("%s: %s" % (said, r.stdout.strip()))
        print("PASS capture wiring: %d runs, each in a process of its own" % len(WIRING_RUNS))


if __name__ == "__main__":
    main()
