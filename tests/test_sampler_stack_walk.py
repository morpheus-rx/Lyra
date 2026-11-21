"""The x64 stack walks in host/mkw_glue.c (the crash report's, HOS_SAMPLE's and HOS_SAMPLE_ALL's) and the crash record's
(host/hos_crash_record.c) go one frame at a time through unwind_step, which must not fault (issue 383: an unchecked walk
read 0x438 in ntdll from sample_all_thread and took the game down) and must unwind a frame stopped in clang's AVX return
suffix (pops, vzeroupper, ret), which Windows' unwinder takes for the body (issue 1584: it undoes the whole prologue on a
stack pointer the pops have moved, and reads up to the frame's size too high).

The source checks run everywhere. Where the compiler targets Windows the helpers are compiled on their own (syntax only),
and on Windows they are also run, each case in a fresh process:
- authored functions (assembly with their own unwind data, never executed): every stop of the AVX return suffix gives the
  caller; the stops the suffix does not cover (the body, a register-indirect jump in it, the add before the pops, the ret,
  an ordinary pop-ret epilogue, a lea rsp through r12 with its SIB byte) go to RtlVirtualUnwind and are right too; every
  stop of an ordinary frame-pointer epilogue (lea rsp, [r12 + 0x58]; pop r12; pop rbp; ret, no vzeroupper) gives the
  caller, on the stack and through the samplers' copy (copy_step), though r12 then lies below the stack pointer or already
  holds the caller's value; a ret imm16 after the vzeroupper is not taken for a plain ret; a version 3 record and a chain
  into unmapped unwind data end the walk; a read of a no-access page inside the stack's range ends the walk instead of
  faulting; a stack pointer at the top of the address space is not on the stack;
- a compiler-made AVX frame (clang's own vzeroupper epilogue) stepped one instruction at a time (the trap flag), every step
  unwound to its caller, when the CPU and OS have AVX (probed first; else that case is skipped and says so);
- the samplers' sample of a thread that adds and removes vectored handlers without pause (so it often holds the lock of
  their list when suspended), its stack running through a function whose unwind data is unreadable (so every walk faults):
  400 samples must finish within 60 s and leave the thread running. A control case walks the same thread while it is
  suspended, as the samplers did before, and says whether that hung (it is informative: it passes either way);
- the samplers' sample of a thread stopped in a frame larger than their copy, the copy ending between its return address
  and its save of rbx (cut_save), or under its saved rdi and return address (cut_return): the walk ends at that frame, as no
  step reads past the bytes copied for this sample (where sample_stack takes a plain buffer, the test's has an earlier
  sample's bytes past the copy).

The last line says whether the run cases ran (runtime) or only the source checks did (source only).

python -I -B tests/test_sampler_stack_walk.py [--cc <compiler>]   (default: $CC, else LONGSHOT_MINGW's clang, else clang/gcc)
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "third_party" / "a64-kit" / "tools"))
from srccut import block  # noqa: E402
import toolchain  # noqa: E402


def need(ok, what):
    if not ok:
        raise SystemExit("sampler stack walk: " + what)


def compiler(given):
    """--cc, then $CC, then the configured llvm-mingw's clang, then clang / gcc on PATH (as tests/test_fastfp_regions.py)"""
    for c in (given, os.environ.get("CC")):
        if c:
            return shutil.which(c) or (c if os.path.isfile(c) else None)
    if toolchain.mingw(host=True):
        c = toolchain.find("clang", host=True)
        if os.path.isfile(c):
            return c
    for n in ("clang", "gcc", "cc"):
        if shutil.which(n):
            return shutil.which(n)
    return None


def sources():
    src = (ROOT / "host/mkw_glue.c").read_text(encoding="utf-8")
    step = block(src, "static int unwind_step(CONTEXT *ctx, StackRange s)")
    need(src.count("RtlVirtualUnwind(") == 1 and "RtlVirtualUnwind(" in block(src, "static int step_frame("),
         "RtlVirtualUnwind called outside step_frame")
    need(src.count("RtlLookupFunctionEntry(") == 1 and "RtlLookupFunctionEntry(" in step,
         "RtlLookupFunctionEntry called outside unwind_step")
    need(step.index("if (!walk_guard || !on_stack(s, ctx->Rsp)) return 0;") < step.index("RtlLookupFunctionEntry("),
         "the guard and the stack pointer are not checked before the unwind data is read")
    need("return walk_guarded(ctx, s, image, f);" in step, "the step does not run under the fault guard")
    # (the samplers' lookups are resolved before their threads start, not on first use)
    stack = block(src, "static StackRange thread_stack(HANDLE th)")
    need("static" not in stack.split("{", 1)[1] and "query_thread(th, 0," in stack and "tbi.teb->StackBase" in stack,
         "thread_stack resolves its lookup on first use, or does not read the TEB")
    start = block(src, "void hos_prof_start(void)")
    need(start.index("walk_init();") < start.index("CreateThread("), "the samplers start before walk_init")
    commit = block(src, "void hos_commit_init(void)")
    need("walk_init();" in commit and "hos_crash_record_unwinder(crash_step);" in commit,
         "the crash report's guard or the crash record's step is not set at startup")
    walks = (("static LONG WINAPI report_crash(", "const StackRange stack = own_stack();", "unwind_step(&ctx, stack)"),
             ("static DWORD WINAPI sample_thread(void *p)", "", "sample_stack(th, pcs, 48, "),
             ("static DWORD WINAPI sample_all_thread(void *p)", "", "sample_stack(th[i], pcs, 16, "))
    for marker, stack_of, call in walks:
        body = block(src, marker)
        need(stack_of in body and call in body, "%s does not walk through %s" % (marker, call.split("(")[0]))
        need(marker == walks[0][0] or ("SuspendThread(" not in body and "unwind_step(" not in body),
             "%s suspends or walks a thread itself" % marker)
    # (a sampled thread is suspended only for its context and its stack's copy: nothing that can fault or take a lock)
    sample = block(src, "static int sample_stack(")
    held = sample[sample.index("SuspendThread("):sample.index("ResumeThread(")]
    for call in ("unwind_step(", "copy_step(", "RtlLookupFunctionEntry(", "GetModuleHandle", "hos_log("):
        need(call not in held, "sample_stack calls %s while the thread is suspended" % call)
    need("ReadProcessMemory(" in held and "copy_step(" in sample[sample.index("ResumeThread("):],
         "sample_stack does not copy the stack while suspended and walk the copy after the resume")
    record = (ROOT / "host/hos_crash_record.c").read_text(encoding="utf-8")
    need("RtlVirtualUnwind(" not in record and "unwind_frame(&ctx)" in block(record, "static void host_stack("),
         "the crash record unwinds without the guarded step")
    return src


# (authored functions, assembled with their unwind data and never run: unwind_step is given contexts stopped at their
# instructions, on a stack made here: 17 read-write pages (the walked stack's range) under 4 no-access ones)
ASM = r'''
__asm__(
    ".text\n"
    ".globl epi_avx, epi_avx_body, epi_avx_jmp, epi_avx_add, epi_avx_pop, epi_avx_pop1, epi_avx_pop2, epi_avx_vz, epi_avx_ret\n"
    ".def epi_avx; .scl 2; .type 32; .endef\n"
    ".seh_proc epi_avx\n"
    "epi_avx:\n"
    "pushq %rbx\n.seh_pushreg %rbx\n"
    "pushq %rsi\n.seh_pushreg %rsi\n"
    "pushq %r12\n.seh_pushreg %r12\n"
    "subq $0x2000, %rsp\n.seh_stackalloc 0x2000\n"
    ".seh_endprologue\n"
    "epi_avx_body: nop\n"
    "epi_avx_jmp: jmpq *%r11\n"
    "epi_avx_add: addq $0x2000, %rsp\n"
    "epi_avx_pop: popq %r12\n"
    "epi_avx_pop1: popq %rsi\n"
    "epi_avx_pop2: popq %rbx\n"
    "epi_avx_vz: .byte 0xc5, 0xf8, 0x77\n"   /* vzeroupper */
    "epi_avx_ret: retq\n"
    ".seh_endproc\n"

    ".globl epi_r16, epi_r16_pop\n"
    ".def epi_r16; .scl 2; .type 32; .endef\n"
    ".seh_proc epi_r16\n"
    "epi_r16:\n"
    "pushq %rbx\n.seh_pushreg %rbx\n"
    "subq $0x2000, %rsp\n.seh_stackalloc 0x2000\n"
    ".seh_endprologue\n"
    "nop\n"
    "addq $0x2000, %rsp\n"
    "epi_r16_pop: popq %rbx\n"
    ".byte 0xc5, 0xf8, 0x77\n"
    "retq $16\n"
    ".seh_endproc\n"

    ".globl epi_plain, epi_plain_pop, epi_plain_ret\n"
    ".def epi_plain; .scl 2; .type 32; .endef\n"
    ".seh_proc epi_plain\n"
    "epi_plain:\n"
    "pushq %rbx\n.seh_pushreg %rbx\n"
    "subq $0x2000, %rsp\n.seh_stackalloc 0x2000\n"
    ".seh_endprologue\n"
    "nop\n"
    "addq $0x2000, %rsp\n"
    "epi_plain_pop: popq %rbx\n"
    "epi_plain_ret: retq\n"
    ".seh_endproc\n"

    ".globl epi_lea, epi_lea_lea, epi_lea_pop\n"
    ".def epi_lea; .scl 2; .type 32; .endef\n"
    ".seh_proc epi_lea\n"
    "epi_lea:\n"
    "pushq %rbp\n.seh_pushreg %rbp\n"
    "pushq %r12\n.seh_pushreg %r12\n"
    "subq $0x58, %rsp\n.seh_stackalloc 0x58\n"
    "leaq (%rsp), %r12\n.seh_setframe %r12, 0\n"
    ".seh_endprologue\n"
    "nop\n"
    "epi_lea_lea: leaq 0x58(%r12), %rsp\n"   /* (49 8d 64 24 58: a SIB byte before the displacement) */
    "epi_lea_pop: popq %r12\n"
    "popq %rbp\n"
    ".byte 0xc5, 0xf8, 0x77\n"
    "retq\n"
    ".seh_endproc\n"

    ".globl epi_fp, epi_fp_lea, epi_fp_pop, epi_fp_pop1, epi_fp_ret\n"
    ".def epi_fp; .scl 2; .type 32; .endef\n"
    ".seh_proc epi_fp\n"
    "epi_fp:\n"
    "pushq %rbp\n.seh_pushreg %rbp\n"
    "pushq %r12\n.seh_pushreg %r12\n"
    "subq $0x58, %rsp\n.seh_stackalloc 0x58\n"
    "leaq (%rsp), %r12\n.seh_setframe %r12, 0\n"
    ".seh_endprologue\n"
    "nop\n"
    "epi_fp_lea: leaq 0x58(%r12), %rsp\n"
    "epi_fp_pop: popq %r12\n"
    "epi_fp_pop1: popq %rbp\n"
    "epi_fp_ret: retq\n"
    ".seh_endproc\n"

    /* (run by a thread of their own, each spinning in its body once it has set cut_ready; laid out for a 128 KiB copy taken
       from the stack pointer: cut_save's return address ends 8 bytes under the copy's end and its rbx is saved at the end, in
       its caller's home space; cut_ret's saved rdi is at the copy's end, its return address above it) */
    ".globl cut_save, cut_save_spin\n"
    ".def cut_save; .scl 2; .type 32; .endef\n"
    ".seh_proc cut_save\n"
    "cut_save:\n"
    "movq %rbx, 16(%rsp)\n"
    "pushq %rdi\n.seh_pushreg %rdi\n"
    "subq $0x1ffe8, %rsp\n.seh_stackalloc 0x1ffe8\n"
    ".seh_savereg %rbx, 0x20000\n"
    ".seh_endprologue\n"
    "movl $1, cut_ready(%rip)\n"
    "cut_save_spin: pause\njmp cut_save_spin\n"
    ".seh_endproc\n"
    ".globl cut_ret, cut_ret_spin\n"
    ".def cut_ret; .scl 2; .type 32; .endef\n"
    ".seh_proc cut_ret\n"
    "cut_ret:\n"
    "pushq %rdi\n.seh_pushreg %rdi\n"
    "subq $0x20000, %rsp\n.seh_stackalloc 0x20000\n"
    ".seh_endprologue\n"
    "movl $1, cut_ready(%rip)\n"
    "cut_ret_spin: pause\njmp cut_ret_spin\n"
    ".seh_endproc\n"

    /* (by hand: a version 3 record, and a chained record whose parent's unwind data is far outside the image) */
    ".globl odd_v3, odd_chain\n"
    "odd_v3: nop\nnop\nnop\nretq\n"
    "odd_v3_end:\n"
    "odd_chain: nop\nnop\nnop\nretq\n"
    "odd_chain_end:\n"
    /* (a thread's outermost frame of ours, its unwind data the same unreadable chain: every walk through it faults) */
    ".globl bad_loop\n"
    "bad_loop: subq $40, %rsp\n"
    "call spin_vectored\n"
    "int3\n"
    "bad_loop_end:\n"
    ".section .xdata,\"dr\"\n"
    ".p2align 2\n"
    "odd_v3_info: .byte 3, 0, 0, 0, 0, 0, 0, 0\n"
    "odd_chain_info: .byte 0x21, 0, 0, 0\n"
    ".long 0x10, 0x20, 0x7ff00000\n"
    ".section .pdata,\"dr\"\n"
    ".p2align 2\n"
    ".rva odd_v3\n.rva odd_v3_end\n.rva odd_v3_info\n"
    ".rva odd_chain\n.rva odd_chain_end\n.rva odd_chain_info\n"
    ".rva bad_loop\n.rva bad_loop_end\n.rva odd_chain_info\n"
    ".text\n");
extern const char epi_avx_body[], epi_avx_jmp[], epi_avx_add[], epi_avx_pop[], epi_avx_pop1[], epi_avx_pop2[],
    epi_avx_vz[], epi_avx_ret[], epi_r16_pop[], epi_plain_pop[], epi_plain_ret[], epi_lea_lea[], epi_lea_pop[], epi_fp_lea[],
    epi_fp_pop[], epi_fp_pop1[], epi_fp_ret[], odd_v3[], odd_chain[], cut_save_spin[], cut_ret_spin[];
volatile LONG cut_ready;
void cut_save(void);
void cut_ret(void);
void bad_loop(void);
void spin_vectored(void);
'''

DRIVER = r'''
#include <cpuid.h>
#define RET 0x140001234ull
enum { PAGE = 4096, PAGES = 17 };
static BYTE *mem;
static StackRange s;
static int failed;
static void check(int ok, const char *what) {
    if (!ok) { printf("FAIL: %s\n", what); failed = 1; }
}
static void put(uint64_t at, uint64_t v) { *(uint64_t *)at = v; }
static CONTEXT at(const char *pc, uint64_t rsp) {
    CONTEXT c;
    memset(&c, 0, sizeof c);
    c.Rip = (DWORD64)(uintptr_t)pc, c.Rsp = rsp;
    c.Rbx = 0xb0, c.Rsi = 0x50, c.Rbp = 0xb9, c.R12 = 0x12, c.R11 = 0x11;
    return c;
}
/* epi_avx's frame with its top 8 bytes below s.hi: r12, rsi, rbx, the return address at the end; its locals below */
static uint64_t avx_frame_at(uint64_t top) {
    put(top - 32, 0x3333), put(top - 24, 0x2222), put(top - 16, 0x1111), put(top - 8, RET);
    return top - 32 - 0x2000;
}
static void caller(const CONTEXT *c, int got, uint64_t rsp, const char *what) {
    char m[160];
    snprintf(m, sizeof m, "%s: step %d, rip %#llx, rsp %#llx (want %#llx), rbx %#llx rsi %#llx r12 %#llx", what, got,
             (unsigned long long)c->Rip, (unsigned long long)c->Rsp, (unsigned long long)rsp,
             (unsigned long long)c->Rbx, (unsigned long long)c->Rsi, (unsigned long long)c->R12);
    check(got == 1 && c->Rip == RET && c->Rsp == rsp && c->Rbx == 0x1111 && c->Rsi == 0x2222 && c->R12 == 0x3333, m);
}
/* the samplers' step on a copy: the stack from c->Rsp to s.hi copied as sample_stack takes it, then copy_step on it */
static BYTE snap[PAGES * PAGE];
static int snapshot_step(CONTEXT *c) {
    const uint64_t n = s.hi - c->Rsp;
    memcpy(snap, (const void *)(uintptr_t)c->Rsp, n);
    const StackRange r = {(uint64_t)(uintptr_t)snap, (uint64_t)(uintptr_t)snap + n};
    return copy_step(c, c->Rsp, r);
}

static int authored(const char *name) {
    const uint64_t top = s.hi - 8;
    CONTEXT c;
    int got;
    if (!strcmp(name, "avx_suffix")) {   /* (each stop of pops, vzeroupper, ret: run here) */
        const char *pcs[] = {epi_avx_pop, epi_avx_pop1, epi_avx_pop2, epi_avx_vz};
        for (int i = 0; i < 4; i++) {
            avx_frame_at(top);
            c = at(pcs[i], top - 32 + 8 * (uint64_t)(i < 3 ? i : 3));
            if (i > 0) c.R12 = 0x3333;
            if (i > 1) c.Rsi = 0x2222;
            if (i > 2) c.Rbx = 0x1111;
            got = unwind_step(&c, s);
            caller(&c, got, top, i < 3 ? "a stop on the AVX suffix's pops" : "a stop on its vzeroupper");
        }
    } else if (!strcmp(name, "avx_native")) {   /* (the stops the suffix leaves to RtlVirtualUnwind) */
        const char *pcs[] = {epi_avx_body, epi_avx_jmp, epi_avx_add};
        const char *what[] = {"the body", "a jmp r11 in the body (no epilogue)", "the add before the pops"};
        for (int i = 0; i < 3; i++) {
            c = at(pcs[i], avx_frame_at(top));
            got = unwind_step(&c, s);
            caller(&c, got, top, what[i]);
        }
        put(top - 8, RET);
        c = at(epi_avx_ret, top - 8);
        c.Rbx = 0x1111, c.Rsi = 0x2222, c.R12 = 0x3333;
        got = unwind_step(&c, s);
        caller(&c, got, top, "the ret");
    } else if (!strcmp(name, "plain_return")) {   /* (an ordinary epilogue, which Windows knows: left to it) */
        put(top - 16, 0x1111), put(top - 8, RET);
        c = at(epi_plain_pop, top - 16);
        c.Rsi = 0x2222, c.R12 = 0x3333;
        got = unwind_step(&c, s);
        caller(&c, got, top, "pop rbx; ret");
        c = at(epi_plain_ret, top - 8);
        c.Rbx = 0x1111, c.Rsi = 0x2222, c.R12 = 0x3333;
        got = unwind_step(&c, s);
        caller(&c, got, top, "the ordinary ret");
    } else if (!strcmp(name, "ret_imm16")) {   /* (pop rbx, vzeroupper, ret 16: not run as a plain ret) */
        put(top - 32, 0x1111), put(top - 24, RET);
        c = at(epi_r16_pop, top - 32);
        got = unwind_step(&c, s);
        char m[120];
        snprintf(m, sizeof m, "ret 16: step %d, rsp %#llx, want the walk ended or rsp %#llx", got,
                 (unsigned long long)c.Rsp, (unsigned long long)top);
        check(!got || (c.Rip == RET && c.Rsp == top && c.Rbx == 0x1111), m);
    } else if (!strcmp(name, "lea_sib")) {   /* (lea rsp, [r12 + 0x58]: native; then its pops: run here) */
        const uint64_t f = top - 24 - 0x58;
        put(top - 24, 0x3333), put(top - 16, 0xbbbb), put(top - 8, RET);
        c = at(epi_lea_lea, f);
        c.R12 = f, c.Rbx = 0x1111, c.Rsi = 0x2222;
        got = unwind_step(&c, s);
        caller(&c, got, top, "lea rsp, [r12 + 0x58]");
        check(c.Rbp == 0xbbbb, "lea rsp, [r12 + 0x58]: rbp not restored");
        c = at(epi_lea_pop, top - 24);
        c.Rbx = 0x1111, c.Rsi = 0x2222;
        got = unwind_step(&c, s);
        caller(&c, got, top, "pop r12 after the lea");
        check(c.Rbp == 0xbbbb, "pop r12 after the lea: rbp not restored");
    } else if (!strcmp(name, "fp_epilogue")) {
        /* (lea rsp, [r12 + 0x58]; pop r12; pop rbp; ret: an ordinary epilogue, which Windows knows. At its pops and its ret
           it reads only their slots and the return address: r12, below the stack pointer after the lea or already the
           caller's, is not read. At the lea it takes the SIB byte (0x24) for the displacement and the 0x58 after it for a pop
           rax, a wrong epilogue. On the stack and in the samplers' copy, whose registers below its start stay as they are) */
        const uint64_t f = top - 24 - 0x58;
        const char *pcs[] = {epi_fp_lea, epi_fp_pop, epi_fp_pop1, epi_fp_ret};
        const char *what[] = {"lea rsp, [r12 + 0x58]", "pop r12 after the lea", "pop rbp", "the ret"};
        const uint64_t rsps[] = {f, top - 24, top - 16, top - 8};
        for (int copied = 0; copied < 2; copied++)
            for (int i = 0; i < 4; i++) {
                char m[80];
                put(top - 24, 0x3333), put(top - 16, 0xbbbb), put(top - 8, RET);
                c = at(pcs[i], rsps[i]);
                c.Rbx = 0x1111, c.Rsi = 0x2222, c.R12 = i < 2 ? f : 0x3333;
                if (i == 3) c.Rbp = 0xbbbb;
                got = copied ? snapshot_step(&c) : unwind_step(&c, s);
                snprintf(m, sizeof m, "%s (%s)", what[i], copied ? "the samplers' copy" : "the stack");
                caller(&c, got, top, m);
                check(c.Rbp == 0xbbbb, "an ordinary frame-pointer epilogue: rbp not restored");
            }
    } else if (!strcmp(name, "version3") || !strcmp(name, "bad_chain")) {
        const int v3 = !strcmp(name, "version3");
        DWORD64 image = 0;
        put(top - 8, RET);
        c = at(v3 ? odd_v3 : odd_chain, top - 8);
        check(RtlLookupFunctionEntry(c.Rip, &image, NULL) != NULL, "the hand-made .pdata entry is not found");
        check(!unwind_step(&c, s), v3 ? "a version 3 record did not end the walk"
                                      : "a chain into unmapped unwind data did not end the walk");
    } else if (!strcmp(name, "no_access_suffix") || !strcmp(name, "no_access_body")) {
        /* (a no-access page inside the stack's range, under the frame's saves: the read faults; the walk ends there) */
        const uint64_t mid = (uint64_t)(uintptr_t)mem + 8 * PAGE;
        DWORD old;
        const int body = !strcmp(name, "no_access_body");
        c = body ? at(epi_avx_body, mid + 64 - 0x2000) : at(epi_avx_pop, mid + 64);
        check(VirtualProtect((void *)(uintptr_t)mid, PAGE, PAGE_NOACCESS, &old) != 0, "VirtualProtect failed");
        check(!unwind_step(&c, s), body ? "a body's saves in a no-access page did not end the walk"
                                         : "the suffix's pops in a no-access page did not end the walk");
    } else if (!strcmp(name, "wrap")) {
        check(!on_stack(s, UINT64_MAX - 7), "on_stack takes UINT64_MAX - 7 (p + 8 wraps)");
        c = at(epi_avx_body, UINT64_MAX - 7);
        check(!unwind_step(&c, s), "a stack pointer of UINT64_MAX - 7 was unwound");
    } else {
        printf("FAIL: no case %s\n", name);
        return 2;
    }
    return failed;
}
'''

# (a compiler-made AVX frame, as the lifted game's: clang puts its vzeroupper between the epilogue's pops and its ret;
# callee-saved registers pushed and changed; a large frame, on a fresh thread near its stack's top. Each step's context
# is unwound by unwind_step and must give the caller: its return address, the stack pointer above it, and the callee-saved
# registers as they were at the call, which the handler set to its own values at the entry and puts back at the return)
STEPS = r'''
typedef double v4 __attribute__((vector_size(32)));
__attribute__((noinline, target("avx"))) double avx_frame(const double *a, int n) {
    volatile double scratch[320];
    v4 sum = {0, 0, 0, 0};
    for (int i = 0; i + 4 <= n; i += 4) {
        v4 x;
        memcpy(&x, a + i, sizeof x);
        sum += x;
    }
    scratch[n & 255] = sum[0] + sum[3];
    __asm__ volatile("xorl %%ebx, %%ebx\n\txorl %%esi, %%esi\n\txorl %%edi, %%edi\n\txorl %%r12d, %%r12d\n\t"
                     "xorl %%r13d, %%r13d\n\txorl %%r14d, %%r14d\n\txorl %%r15d, %%r15d"
                     ::: "rbx", "rsi", "rdi", "r12", "r13", "r14", "r15");
    return scratch[n & 255];
}
static int have_avx(void) {   /* (the CPU's AVX and the OS saving the ymm registers: XGETBV's bits 1 and 2) */
    unsigned a, b, cx, d;
    if (!__get_cpuid(1, &a, &b, &cx, &d) || !(cx & 1u << 27) || !(cx & 1u << 28)) return 0;
    unsigned lo, hi;
    __asm__ volatile("xgetbv" : "=a"(lo), "=d"(hi) : "c"(0));
    (void)hi;
    return (lo & 6) == 6;
}
static uint64_t begin, end, want_rip, want_rsp;
static int inside, steps, bad, total, pops_seen, vzero_seen;
static uint64_t bad_at;
static DWORD64 saved[8];
static DWORD64 *saves(CONTEXT *c, int i) {   /* rbx, rbp, rsi, rdi, r12-r15 */
    DWORD64 *r[8] = {&c->Rbx, &c->Rbp, &c->Rsi, &c->Rdi, &c->R12, &c->R13, &c->R14, &c->R15};
    return r[i];
}
static LONG CALLBACK on_step(EXCEPTION_POINTERS *e) {
    if (e->ExceptionRecord->ExceptionCode != EXCEPTION_SINGLE_STEP) return EXCEPTION_CONTINUE_SEARCH;
    CONTEXT *c = e->ContextRecord;
    if (!inside && c->Rip == begin) {
        inside = 1;
        want_rip = *(const uint64_t *)c->Rsp;
        want_rsp = c->Rsp + 8;
        for (int i = 0; i < 8; i++) saved[i] = *saves(c, i), *saves(c, i) = 0x5a5a0000 + i;
    }
    if (inside && c->Rip >= begin && c->Rip < end) {
        CONTEXT u = *c;
        int ok = unwind_step(&u, own_stack()) && u.Rip == want_rip && u.Rsp == want_rsp;
        for (int i = 0; i < 8; i++) ok = ok && *saves(&u, i) == 0x5a5a0000 + (DWORD64)i;
        steps++;
        if (!ok && !bad++) bad_at = c->Rip - begin;
        const BYTE *b = (const BYTE *)c->Rip;
        pops_seen += (b[0] & 0xf8) == 0x58 || ((b[0] & 0xf0) == 0x40 && (b[1] & 0xf8) == 0x58);
        vzero_seen += b[0] == 0xc5 && b[1] == 0xf8 && b[2] == 0x77;
    }
    if ((inside && c->Rip == want_rip) || ++total > 200000) {
        if (inside && c->Rip == want_rip)
            for (int i = 0; i < 8; i++) *saves(c, i) = saved[i];
        c->EFlags &= ~0x100u;
    } else {
        c->EFlags |= 0x100u;
    }
    return EXCEPTION_CONTINUE_EXECUTION;
}
static DWORD WINAPI run(void *p) {
    (void)p;
    double a[16];
    for (int i = 0; i < 16; i++) a[i] = i;
    __asm__ volatile("pushfq\n\torq $0x100, (%%rsp)\n\tpopfq" ::: "memory", "cc");
    const double r = avx_frame(a, 16);
    if (r != 24 + 36) return 10;
    if (!inside || steps < 20) return 11;
    if (bad) {
        fprintf(stdout, "FAIL: %d of %d steps unwound wrong, the first at avx_frame+%#llx\n", bad, steps,
                (unsigned long long)bad_at);
        return 12;
    }
    if (!pops_seen || !vzero_seen) return 13;
    return 0;
}
static int stepped(void) {
    if (!have_avx()) {
        printf("skip avx_steps: this CPU or OS has no AVX\n");
        return 77;
    }
    DWORD64 base = 0;
    PRUNTIME_FUNCTION f = RtlLookupFunctionEntry((DWORD64)(uintptr_t)avx_frame, &base, NULL);
    if (!f) return 20;
    begin = base + f->BeginAddress, end = base + f->EndAddress;
    PVOID h = AddVectoredExceptionHandler(1, on_step);
    if (!h) { printf("FAIL: AddVectoredExceptionHandler: %lu\n", GetLastError()); return 21; }
    HANDLE t = CreateThread(NULL, 0, run, NULL, 0, NULL);
    if (!t) { printf("FAIL: CreateThread: %lu\n", GetLastError()); RemoveVectoredExceptionHandler(h); return 22; }
    DWORD code = 99;
    const DWORD w = WaitForSingleObject(t, 120000);
    const BOOL got = w == WAIT_OBJECT_0 && GetExitCodeThread(t, &code);
    CloseHandle(t);
    RemoveVectoredExceptionHandler(h);
    if (w != WAIT_OBJECT_0) { printf("FAIL: the stepped thread did not end (wait %lu)\n", w); return 23; }
    if (!got) { printf("FAIL: GetExitCodeThread: %lu\n", GetLastError()); return 24; }
    if (!code) printf("%d steps of avx_frame unwound to its caller (%d of them pops, %d the vzeroupper)\n", steps,
                      pops_seen, vzero_seen);
    return (int)code;
}

/* (the samplers before #1951's second fix: the walk made while th is suspended) */
static int walk_suspended(HANDLE th, uint64_t *pcs, int max) {
    if (SuspendThread(th) == (DWORD)-1) return -1;
    CONTEXT c;
    memset(&c, 0, sizeof c);
    c.ContextFlags = CONTEXT_CONTROL | CONTEXT_INTEGER;
    int k = 0;
    if (GetThreadContext(th, &c)) {
        const StackRange st = thread_stack(th);
        while (k < max && c.Rip) {
            pcs[k++] = c.Rip;
            if (k == max || !unwind_step(&c, st)) break;
        }
    }
    ResumeThread(th);
    return k;
}
static LONG CALLBACK pass_on(EXCEPTION_POINTERS *e) { (void)e; return EXCEPTION_CONTINUE_SEARCH; }
static volatile LONG spins, sampled;
void spin_vectored(void) {   /* (called by bad_loop: a vectored handler added and removed again and again) */
    for (;;) {
        PVOID h = AddVectoredExceptionHandler(0, pass_on);
        if (h) RemoveVectoredExceptionHandler(h);
        InterlockedIncrement(&spins);
    }
}
static DWORD WINAPI spinner(void *p) { (void)p; bad_loop(); return 0; }
static HANDLE spun;
enum { LOCK_SAMPLES = 400 };
static DWORD WINAPI lock_sampler(void *p) {
    Copy copy;
    if (!COPY_OPEN(copy)) return 3;
    for (int i = 0; i < LOCK_SAMPLES; i++) {
        uint64_t pcs[48];
        const int n = p ? walk_suspended(spun, pcs, 48) : SAMPLE(spun, pcs, 48, copy);
        if (n < 1) return 2;
        InterlockedIncrement(&sampled);
        Sleep(0);
    }
    return 0;
}
static void say(const char *text) {   /* (no heap: the suspended thread may hold its lock) */
    DWORD w;
    WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), text, (DWORD)strlen(text), &w, NULL);
}
static int lock_case(int control) {
    char m[200];
    spun = CreateThread(NULL, 0, spinner, NULL, 0, NULL);
    if (!spun) { printf("FAIL: CreateThread: %lu\n", GetLastError()); return 1; }
    Sleep(50);
    HANDLE t = CreateThread(NULL, 0, lock_sampler, control ? (void *)1 : NULL, 0, NULL);
    if (!t) { printf("FAIL: CreateThread: %lu\n", GetLastError()); return 1; }
    const DWORD w = WaitForSingleObject(t, 60000);
    if (w != WAIT_OBJECT_0) {
        snprintf(m, sizeof m, control ? "control: the walk made with the thread suspended hung after %ld of %d samples\n"
                                      : "FAIL: the sampler hung after %ld of %d samples, the thread left suspended\n",
                 (long)sampled, LOCK_SAMPLES);
        say(m);
        TerminateProcess(GetCurrentProcess(), control ? 0 : 1);
    }
    DWORD code = 99;
    const BOOL got = GetExitCodeThread(t, &code);
    CloseHandle(t);
    const LONG before = spins;
    Sleep(200);
    const LONG after = spins;
    if (control) {
        snprintf(m, sizeof m, "control: the walk made with the thread suspended did not hang in %d samples\n", LOCK_SAMPLES);
        say(m);
        return 0;
    }
    if (!got || code) { printf("FAIL: a sample of the spinning thread failed (%lu)\n", got ? code : GetLastError()); return 1; }
    if (after == before) { printf("FAIL: the sampled thread does not run after the samples\n"); return 1; }
    printf("%d samples of a thread adding and removing vectored handlers, each walk through unreadable unwind data\n",
           LOCK_SAMPLES);
    return 0;
}
/* (a thread stopped in cut_save or cut_ret, sampled: the walk ends at that frame, whose save or return address is past
   the copy) */
_Static_assert(SAMPLE_COPY == 0x20000, "cut_save and cut_ret are laid out for a 128 KiB copy");
static DWORD WINAPI cut_thread(void *p) {
    if (p) cut_ret();
    else cut_save();
    return 0;
}
static int cut_case(int ret) {
    const char *const name = ret ? "cut_return" : "cut_save";
    Copy copy;
    if (!COPY_OPEN(copy)) { printf("FAIL: no buffer for the copy: %lu\n", GetLastError()); return 1; }
    HANDLE t = CreateThread(NULL, 1 << 20, cut_thread, ret ? (void *)1 : NULL, 0, NULL);   /* (1 MiB committed: no probes) */
    if (!t) { printf("FAIL: CreateThread: %lu\n", GetLastError()); return 1; }
    for (int i = 0; i < 10000 && !cut_ready; i++) Sleep(1);
    if (!cut_ready) { printf("FAIL: %s: the thread did not reach its frame\n", name); return 1; }
    uint64_t pcs[8];
    const int n = SAMPLE(t, pcs, 8, copy);
    const uint64_t spin = (uint64_t)(uintptr_t)(ret ? cut_ret_spin : cut_save_spin);
    if (n != 1 || pcs[0] - spin >= 4) {
        printf("FAIL: %s: %d frames, the first %#llx, the second %#llx (want 1, in the spin at %#llx: the walk ends at the "
               "frame the copy cuts)\n", name, n, (unsigned long long)(n > 0 ? pcs[0] : 0),
               (unsigned long long)(n > 1 ? pcs[1] : 0), (unsigned long long)spin);
        return 1;
    }
    printf("ok %s\n", name);
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    WALK_INIT
    if (!strcmp(argv[1], "avx_steps")) return stepped();
    if (!strcmp(argv[1], "sampler_lock") || !strcmp(argv[1], "suspended_walk_control"))
        return lock_case(!strcmp(argv[1], "suspended_walk_control"));
    if (!strcmp(argv[1], "cut_save") || !strcmp(argv[1], "cut_return")) return cut_case(!strcmp(argv[1], "cut_return"));
    mem = VirtualAlloc(NULL, (PAGES + 4) * PAGE, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    DWORD old;
    if (!mem || !VirtualProtect(mem + PAGES * PAGE, 4 * PAGE, PAGE_NOACCESS, &old)) return 3;
    s.lo = (uint64_t)(uintptr_t)mem, s.hi = s.lo + PAGES * PAGE;
    const int r = authored(argv[1]);
    if (!r) printf("ok %s\n", argv[1]);
    return r;
}
'''

CASES = ("avx_suffix", "avx_native", "plain_return", "ret_imm16", "lea_sib", "fp_epilogue", "version3", "bad_chain",
         "no_access_suffix", "no_access_body", "wrap", "avx_steps", "sampler_lock", "suspended_walk_control", "cut_save",
         "cut_return")


def helpers(src):
    start = src.index("typedef struct { uint64_t lo, hi; } StackRange;")
    end = src.index("static LONG WINAPI report_crash(")
    return "#include <stdint.h>\n#include <stdio.h>\n#include <string.h>\n#include <windows.h>\n" + \
        src[start:end].replace("#endif", "")


def compiled(cc, src):
    """the helpers compiled on their own, where cc builds for Windows; run on Windows. 1: the cases ran"""
    if not cc:
        print("skip the compile: no C compiler (--cc, CC)")
        return 0
    try:
        target = subprocess.run([cc, "-dumpmachine"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        print("skip the compile: %s does not run" % cc)
        return 0
    if "mingw" not in target and "windows" not in target:
        print("skip the compile: %s builds for %s, not Windows" % (cc, target.strip()))
        return 0
    init = "walk_init();" if "static void walk_init(void)" in src else ""
    unit = helpers(src) + "int walk(CONTEXT *c) { %s return unwind_step(c, own_stack()) + " \
        "unwind_step(c, thread_stack(GetCurrentThread())); }\n" % init
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "walk.c"
        f.write_text(unit, encoding="utf-8")
        r = subprocess.run([cc, "-fsyntax-only", "-std=gnu11", "-Wall", "-Werror", "-Wno-unused-function", str(f)],
                           capture_output=True, text=True)   # (the samplers' helpers are called from outside the cut)
        need(r.returncode == 0, "the helpers don't compile on their own:\n" + r.stderr)
        if os.name != "nt":
            print("skip the run: not Windows")
            return 0
        exe = Path(tmp) / "walk_cases.exe"
        run = Path(tmp) / "walk_cases.c"
        if "static int stack_copy_open(" in src:   # (the samplers' copy: its own buffer, sample_stack's)
            sample = "typedef StackCopy Copy;\n#define COPY_OPEN(k) stack_copy_open(&(k))\n" \
                "#define SAMPLE(th, pcs, max, k) sample_stack(th, pcs, max, &(k))\n"
        elif "static int sample_stack(" in src:   # (a plain buffer: past this sample's copy, an earlier sample's bytes)
            sample = "typedef BYTE *Copy;\nstatic BYTE stale[2 * SAMPLE_COPY];\n" \
                "#define COPY_OPEN(k) (memset(stale, 0x5a, sizeof stale), (k) = stale, 1)\n" \
                "#define SAMPLE(th, pcs, max, k) sample_stack(th, pcs, max, k)\n"
        else:   # (the samplers' walk before)
            sample = "typedef BYTE *Copy;\n#define COPY_OPEN(k) ((k) = NULL, 1)\n" \
                "#define SAMPLE(th, pcs, max, k) ((void)(k), walk_suspended(th, pcs, max))\n"
        run.write_text(helpers(src) + ASM + DRIVER + sample + STEPS.replace("WALK_INIT", init), encoding="utf-8")
        r = subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Werror", "-Wno-unused-function", str(run), "-o", str(exe)],
                           capture_output=True, text=True)
        need(r.returncode == 0, "the walk's cases don't build:\n" + r.stderr)
        bad = []
        for case in CASES:
            try:
                r = subprocess.run([str(exe), case], capture_output=True, text=True, timeout=180)
            except subprocess.TimeoutExpired:
                bad.append("%s (no end in 180 s)" % case)
                print("FAIL: %s: no end in 180 s" % case)
                continue
            sys.stdout.write(r.stdout)
            if r.returncode == 77 and case == "avx_steps":
                continue
            if r.returncode:
                bad.append("%s (exit %#x)" % (case, r.returncode & 0xffffffff))
                if not r.stdout.strip():
                    print("FAIL: %s: exit %#x" % (case, r.returncode & 0xffffffff))
        need(not bad, "%d of %d cases failed: %s" % (len(bad), len(CASES), ", ".join(bad)))
        return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cc", default=None)
    a = ap.parse_args()
    failure = None
    runtime = 0
    try:   # (the cases first: a source check failing does not hide them)
        runtime = compiled(compiler(a.cc), (ROOT / "host/mkw_glue.c").read_text(encoding="utf-8"))
    except SystemExit as e:
        failure = e
        print(e)
    try:
        sources()
    except (SystemExit, ValueError) as e:
        failure = failure or e
        print("sampler stack walk: the source checks: %s" % e)
    if failure:
        raise SystemExit(1)
    print("PASS (%s): the stack walks step through unwind_step, under its fault guard, on the walked thread's stack"
          % ("runtime: every case ran" if runtime else "source only: nothing ran"))


if __name__ == "__main__":
    main()
