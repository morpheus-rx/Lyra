"""The x64 stack walks in host/mkw_glue.c (the crash report's, HOS_SAMPLE's and HOS_SAMPLE_ALL's) can't fault: each goes
one frame at a time through unwind_step, which checks what the step reads against the walked thread's own stack before
RtlVirtualUnwind reads it, and the new stack pointer after (issue 383: an unchecked walk read 0x438 in ntdll from
sample_all_thread and took the game down). A frame stopped in its epilogue unwinds to its caller too, clang's AVX epilogue
among them (a vzeroupper between the pops and the ret), which Windows' unwinder takes for the body: it undoes the whole
prologue on a stack pointer the pops have moved, and reads up to the frame's size too high, past the top of a shallow
stack (issue 1584: 0xc0000005 inside RtlVirtualUnwind, past the checks made before it).

The source checks run everywhere. Where the compiler targets Windows the helpers are compiled on their own (syntax only),
and on Windows they are also run: a clang -mavx function with a large frame, on a fresh thread's stack (near its top, as
the lifted game's are on its threads), is stepped one instruction at a time (the trap flag) and every step unwound by
unwind_step, which must give the caller's frame with the callee-saved registers as they were; then a body step and an
epilogue step with their stack pointer moved near the stack's top must end the walk instead of faulting.

python -I -B tests/test_sampler_stack_walk.py [--cc clang]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

RUN_ALL_ARGS = ["--cc", "clang"]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block  # noqa: E402


def need(ok, what):
    if not ok:
        raise SystemExit("sampler stack walk: " + what)


def sources():
    src = (ROOT / "host/mkw_glue.c").read_text(encoding="utf-8")
    step = block(src, "static int unwind_step(CONTEXT *ctx, StackRange s)")
    # (the unwinder is called in one place, the step, and nowhere else in the file)
    need(src.count("RtlVirtualUnwind(") == 1 and "RtlVirtualUnwind(" in step, "RtlVirtualUnwind called outside unwind_step")
    need(src.count("RtlLookupFunctionEntry(") == 1, "RtlLookupFunctionEntry called outside unwind_step")
    # (the stack pointer is checked before anything is read; an epilogue is unwound here and every read of any other
    # frame is checked before RtlVirtualUnwind makes it; the result is checked after)
    first = step.index("if (!on_stack(s, ctx->Rsp)) return 0;")
    need(first < step.index("RtlLookupFunctionEntry("), "the stack pointer is not checked before the unwind data is read")
    for call, what in (
            ("unwind_epilogue(ctx, s, image, f, info[3] & 15)", "an epilogue is not unwound before RtlVirtualUnwind takes it"),
            ("if (!frame_on_stack(ctx, s, image, rf)) return 0;", "the frame's reads are not checked before the unwind")):
        need(call in step and step.index(call) < step.index("RtlVirtualUnwind("), what)
    need("return on_stack(s, ctx->Rsp) || !ctx->Rip;" in step, "the unwound stack pointer is not checked")
    need("if (rf->UnwindData & 1)" in step, "a chained RUNTIME_FUNCTION entry is read as unwind info")
    stack = block(src, "static StackRange thread_stack(HANDLE th)")
    need('"NtQueryInformationThread"' in stack and "tbi.teb->StackLimit" in stack and "tbi.teb->StackBase" in stack,
         "the walked thread's stack is not taken from its TEB")
    # (each walk steps through it, on the right stack)
    walks = (("static LONG WINAPI report_crash(", "const StackRange stack = own_stack();", "unwind_step(&ctx, stack)"),
             ("static DWORD WINAPI sample_thread(void *p)", "thread_stack(th)", "unwind_step(&ctx, stack)"),
             ("static DWORD WINAPI sample_all_thread(void *p)", "thread_stack(th[i])", "unwind_step(&ctx, stack)"))
    for marker, stack_of, call in walks:
        body = block(src, marker)
        need(stack_of in body and call in body, "%s does not walk through unwind_step on its thread's stack" % marker)
    return src


# (the walk run over every instruction of a frame shaped as the lifted game's: AVX code, so clang's vzeroupper sits between
# the epilogue's pops and its ret; callee-saved registers pushed and changed; a large frame, on a fresh thread near its
# stack's top. Each step's context is unwound by unwind_step and must give the caller: its return address, the stack
# pointer above it, and the callee-saved registers as they were at the call, which the handler set to its own values at
# the entry and puts back at the return. With the epilogue left to RtlVirtualUnwind, the pop steps unwind wrong, or read
# past the top of this stack and the run dies there)
DRIVER = r'''
typedef double v4 __attribute__((vector_size(32)));
__attribute__((noinline)) double avx_frame(const double *a, int n) {
    volatile double scratch[320];
    v4 s = {0, 0, 0, 0};
    for (int i = 0; i + 4 <= n; i += 4) {
        v4 x;
        memcpy(&x, a + i, sizeof x);
        s += x;
    }
    scratch[n & 255] = s[0] + s[3];
    __asm__ volatile("xorl %%ebx, %%ebx\n\txorl %%esi, %%esi\n\txorl %%edi, %%edi\n\txorl %%r12d, %%r12d\n\t"
                     "xorl %%r13d, %%r13d\n\txorl %%r14d, %%r14d\n\txorl %%r15d, %%r15d"
                     ::: "rbx", "rsi", "rdi", "r12", "r13", "r14", "r15");
    return scratch[n & 255];
}

static uint64_t begin, end, want_rip, want_rsp;
static int inside, steps, bad, total, pops_seen, body_seen;
static uint64_t bad_at;
static DWORD64 saved[8];
static CONTEXT body_ctx, pop_ctx;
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
        const int pop = (b[0] & 0xf8) == 0x58 || ((b[0] & 0xf0) == 0x40 && (b[1] & 0xf8) == 0x58);
        if (pop && !pops_seen++) pop_ctx = *c;
        if (!body_seen && c->Rip - begin >= prologue_size) body_ctx = *c, body_seen = 1;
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
        fprintf(stderr, "%d of %d steps unwound wrong, the first at avx_frame+%#llx\n", bad, steps, (unsigned long long)bad_at);
        return 12;
    }
    if (!pops_seen || !body_seen) return 13;
    /* (a stack pointer that is not this frame's, near the top: the walk ends, nothing read past it) */
    const StackRange s = own_stack();
    CONTEXT b = body_ctx;
    b.Rsp = s.hi - 0x100;
    if (unwind_step(&b, s)) return 14;
    CONTEXT q = pop_ctx;
    q.Rsp = s.hi - 16;
    if (unwind_step(&q, s)) return 15;
    CONTEXT none = body_ctx;
    if (unwind_step(&none, (StackRange){0, 0})) return 16;
    printf("%d steps of avx_frame unwound to its caller (%d pops)\n", steps, pops_seen);
    return 0;
}

int main(void) {
    DWORD64 base = 0;
    PRUNTIME_FUNCTION f = RtlLookupFunctionEntry((DWORD64)(uintptr_t)avx_frame, &base, NULL);
    if (!f) return 20;
    begin = base + f->BeginAddress, end = base + f->EndAddress;
    const BYTE *info = (const BYTE *)(base + f->UnwindData);
    prologue_size = info[1];
    int vzero = 0;   /* (the shape this is about: pops, vzeroupper, ret) */
    for (const BYTE *b = (const BYTE *)begin; b + 5 <= (const BYTE *)end; b++)
        vzero |= (b[0] & 0xf8) == 0x58 && b[1] == 0xc5 && b[2] == 0xf8 && b[3] == 0x77 && b[4] == 0xc3;
    if (!vzero) printf("note: this compiler's avx_frame has no vzeroupper between its pops and its ret\n");
    AddVectoredExceptionHandler(1, on_step);
    HANDLE t = CreateThread(NULL, 0, run, NULL, 0, NULL);
    if (!t) return 21;
    WaitForSingleObject(t, INFINITE);
    DWORD code = 99;
    GetExitCodeThread(t, &code);
    return (int)code;
}
'''


def helpers(src):
    start = src.index("typedef struct { uint64_t lo, hi; } StackRange;")
    end = src.index("static LONG WINAPI report_crash(")
    return "#include <stdint.h>\n#include <stdio.h>\n#include <string.h>\n#include <windows.h>\n" + \
        src[start:end].replace("#endif", "")


def compiled(cc, src):
    """the helpers compiled on their own, where cc builds for Windows (windows.h and the unwinder); run on Windows"""
    try:
        target = subprocess.run([cc, "-dumpmachine"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        print("skip the compile: no %s" % cc)
        return
    if "mingw" not in target and "windows" not in target:
        print("skip the compile: %s builds for %s, not Windows" % (cc, target.strip()))
        return
    unit = helpers(src) + (
        "int walk(CONTEXT *c) { return unwind_step(c, own_stack()) + unwind_step(c, thread_stack(GetCurrentThread())); }\n")
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "walk.c"
        f.write_text(unit, encoding="utf-8")
        r = subprocess.run([cc, "-fsyntax-only", "-std=gnu11", "-Wall", "-Werror", str(f)], capture_output=True, text=True)
        need(r.returncode == 0, "the helpers don't compile on their own:\n" + r.stderr)
        if os.name != "nt":
            print("skip the run: not Windows")
            return
        exe = Path(tmp) / "walk_steps.exe"
        run = Path(tmp) / "walk_steps.c"
        run.write_text(helpers(src) + "static uint64_t prologue_size;\n" + DRIVER, encoding="utf-8")
        r = subprocess.run([cc, "-std=gnu11", "-O2", "-mavx", "-Wall", "-Werror", "-Wno-unused-function", str(run), "-o",
                            str(exe)], capture_output=True, text=True)
        need(r.returncode == 0, "the walk's run doesn't build:\n" + r.stderr)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
        sys.stdout.write(r.stdout)
        need(r.returncode == 0, "the walk over avx_frame's steps failed: exit %#x\n%s" % (r.returncode & 0xffffffff, r.stderr))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cc", default="clang")
    a = ap.parse_args()
    src = sources()
    compiled(a.cc, src)
    print("PASS: the three stack walks step through unwind_step, which stays on the walked thread's stack")


if __name__ == "__main__":
    main()
