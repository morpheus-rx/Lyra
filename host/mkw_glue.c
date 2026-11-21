/* mkw-recomp's pieces of the standalone runtime that TOTKPort's hos/ keeps elsewhere: the 64-bit guest window's
   commit (TOTK commits its whole 4 GB window up front; MKW's 512 GB window is only reserved), and stand-ins for the
   hooks of files not taken into host/ (the renderer and display, the profiler, mods, TOTK's own patches). */
#include "hos.h"
#include "hos_crash_record.h"
#include "hos_paths.h"
#ifndef LONGSHOT_ENV_H   /* (env_on: the switches' one rule) */
#include "../gpu/vk/compat/longshot_env.h"
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#ifndef _WIN32
#include <dlfcn.h>
#include <execinfo.h>
#include <sys/sysinfo.h>
#endif

/* ---- the guest window ---------------------------------------------------------------------------------------
   The runtime commits what it hands out (image, system region, heap, address regions: hos_commit), because host
   APIs given guest buffers (ReadFile into a game buffer) fail on reserved pages without raising an exception. A
   guest or host access to a page nothing committed is committed on first touch, 64 KB at a time, by the handler. */
/* (longshot) a commit refused at Windows' commit limit (1455: RAM and page file full) is tried again for up to 5 s: the renderer's
   textures give commit back below a reserve (vk_texture.cpp's commit rule: every VRAM block is charged to the process's commit).
   Before, the commit failed and the game's next write to those pages crashed it: a 16 GB PC at 33.9 GB of commit, an area loading
   (a 960 KB commit, then a write into it from "ARes Loading 1"). 1: committed after waiting; 0: not */
static int commit_wait(void *p, SIZE_T size) {
    static volatile LONG waits, recovered;
    for (int i = 0; i < 100; i++) {   /* (100 x 50 ms) */
        Sleep(50);
        if (VirtualAlloc(p, size, MEM_COMMIT, PAGE_READWRITE)) {
            const LONG n = InterlockedIncrement(&recovered);
            if (n <= 8 || (n & 255) == 0)
                hos_log("mem: commit of %#llx bytes at the commit limit made after %d ms (%ld so far)", (unsigned long long)size,
                        (i + 1) * 50, (long)n);
            return 1;
        }
        if (GetLastError() != ERROR_COMMITMENT_LIMIT) return 0;
    }
    if (InterlockedIncrement(&waits) <= 8) hos_log("mem: commit of %#llx bytes still refused after 5 s at the commit limit", (unsigned long long)size);
    return 0;
}
/* (longshot) The out-of-memory line and notice, said once for the run, by whichever runs out first: a guest commit
   (commit_refused) or the host's own allocation (hos_alloc_failed). oom_state: 0 not said, 1 the notice up (or about to be), 2 said
   and the notice closed (or none: HOS_HEADLESS, or no thread for it). The notice is on a thread of its own. wait 0: the caller
   goes on; wait 1: the caller ends the game next, so it waits until the notice (its own or one already up) is closed, rather
   than end the process before the player could read it */
DWORD WINAPI hos_out_of_memory_box(LPVOID unused);
static volatile LONG oom_state;
static DWORD WINAPI oom_box(LPVOID unused) {
    hos_out_of_memory_box(unused);
    InterlockedExchange(&oom_state, 2);
    return 0;
}
void hos_out_of_memory(int wait) {
    if (InterlockedCompareExchange(&oom_state, 1, 0) == 0) {
#ifdef _WIN32
        hos_log("mem: Windows is out of memory (RAM and page file): close other programs, or let Windows manage the page file size");
#else
        hos_log("mem: out of memory (RAM and swap): close other programs, or add swap");
#endif
        /* (on a thread of its own either way: on the game's thread that ran out, sead::MainThread, MessageBoxA came back at
           once and showed nothing) */
        HANDLE t = NULL;
        if (env_on("HOS_HEADLESS")) InterlockedExchange(&oom_state, 2);
        else if ((t = CreateThread(NULL, 0, oom_box, wait ? (LPVOID)1 : NULL, 0, NULL)) != NULL) CloseHandle(t);
        else InterlockedExchange(&oom_state, 2);
    }
    while (wait && InterlockedCompareExchange(&oom_state, 1, 1) == 1) Sleep(100);
}
/* (a commit that failed: the line, and at the commit limit the out-of-memory notice, said once, on its own thread) */
static void commit_refused(uint64_t lo, uint64_t size, DWORD err) {
    hos_log("mem: commit of %#llx bytes at %#llx failed (error %lu)", (unsigned long long)size, (unsigned long long)lo, err);
    if (err == ERROR_COMMITMENT_LIMIT) hos_out_of_memory(0);   /* (1455: RAM and page file full; the game crashes soon after) */
}

/* (longshot) The host's own allocations that the game cannot go on without (the NVN layer's recording buffers and
   tables, the video service's): at the commit limit malloc fails as a guest commit does, which would end the game at once with
   a fatal naming the table, with no wait and no out-of-memory notice. A failed one is tried
   again for up to 5 s, as commit_wait does, while the renderer's textures give commit back; past that comes the line, the
   notice (waited for: the game stops right after) and the fatal, which says out of memory. Never NULL. kind: 'm' malloc(size),
   'c' calloc(count, size), 'r' realloc(old, size). An allocation that fails with plenty of commit left is not the limit (a
   size gone wrong): its fatal says so, after the same wait.
   HOS_TEST_ALLOC_REFUSE=<text>: every allocation through here whose label contains the text is refused, the tries again too,
   as at the limit, to see the wait, the line, the notice and the stop in a run (a test, off when unset) */
static int alloc_refused(const char *what) {
    static const char *volatile refuse = (const char *)1;   /* (1: not read yet; read once, every thread reads the same) */
    if (refuse == (const char *)1) {
        const char *e = getenv("HOS_TEST_ALLOC_REFUSE");
        refuse = e && *e ? e : NULL;
    }
    const char *r = refuse;
    return r && strstr(what, r) != NULL;
}
static void *alloc_try(int kind, void *old, size_t count, size_t size, const char *what) {
    if (alloc_refused(what)) return NULL;
    return kind == 'c' ? calloc(count, size) : kind == 'r' ? realloc(old, size) : malloc(size);
}
void *hos_alloc_failed(int kind, void *old, size_t count, size_t size, const char *what) {
    if (kind == 'c' && size && count > (size_t)-1 / size)
        hos_fatal(NULL, "%s: %zu x %zu bytes is past the address space", what, count, size);
    const size_t n = kind == 'c' ? count * size : size;
    static volatile LONG recovered;
    for (int i = 0; i < 100; i++) {   /* (100 x 50 ms, as commit_wait) */
        Sleep(50);
        void *p = alloc_try(kind, old, count, size, what);
        if (p) {
            const LONG k = InterlockedIncrement(&recovered);
            if (k <= 8 || (k & 255) == 0)
                hos_log("mem: %s: %zu bytes of host memory at the commit limit allocated after %d ms (%ld so far)", what, n,
                        (i + 1) * 50, (long)k);
            return p;
        }
    }
    hos_alloc_gave_up(n, what);
    return NULL;
}
/* An allocation refused for 5 s: past the limit's wait, the line, the notice (waited for) and the fatal, which says
   out of memory; with over a GB more than it asked for still free, not the limit (a size gone wrong): a fatal that says so, no
   notice. hos_alloc_failed's end, and the renderer's: its new_handler (gpu/vk/vk_main.cpp new_refused) tried its C++
   allocation again for the same 5 s, and it does not know the size: n 0, said with none */
void hos_alloc_gave_up(size_t n, const char *what) {
    unsigned long long left = 0;   /* (MB of commit left: RAM and page file; on Linux free RAM and swap) */
#ifdef _WIN32
    MEMORYSTATUSEX m = {.dwLength = sizeof m};
    if (GlobalMemoryStatusEx(&m)) left = m.ullAvailPageFile >> 20;
#else
    struct sysinfo si;
    if (!sysinfo(&si)) left = ((unsigned long long)si.freeram + si.bufferram + si.freeswap) * si.mem_unit >> 20;
#endif
    char bytes[64] = "", size[48] = "";   /* ("n bytes of host memory " and " (n bytes)", or nothing when the size is not known) */
    if (n) snprintf(bytes, sizeof bytes, "%zu bytes of host memory ", n), snprintf(size, sizeof size, " (%zu bytes)", n);
    if (left > (n >> 20) + 1024 && !alloc_refused(what))   /* (over a GB more than it asked for: not the limit) */
        hos_fatal(NULL, "%s: %srefused for 5 s with %llu MB of commit left", what, bytes, left);
    hos_log("mem: %s: %sstill refused after 5 s at the commit limit (%llu MB of commit left)", what, bytes, left);
    hos_out_of_memory(1);
#ifdef _WIN32
    hos_fatal(NULL, "out of memory (RAM plus the page file): %s%s", what, size);
#else
    hos_fatal(NULL, "out of memory (RAM plus swap): %s%s", what, size);
#endif
}
void *hos_xmalloc(size_t size, const char *what) {
    void *p = alloc_try('m', NULL, 1, size, what);
    return p || !size ? p : hos_alloc_failed('m', NULL, 1, size, what);
}
void *hos_xcalloc(size_t count, size_t size, const char *what) {
    void *p = alloc_try('c', NULL, count, size, what);
    return p || !count || !size ? p : hos_alloc_failed('c', NULL, count, size, what);
}
void *hos_xrealloc(void *old, size_t size, const char *what) {
    void *p = alloc_try('r', old, 1, size, what);
    return p || !size ? p : hos_alloc_failed('r', old, 1, size, what);
}

/* 1: the range is committed; 0: it is not (outside the guest window, or refused: logged) */
int hos_commit(uint64_t addr, uint64_t size) {
    if (!size) return 1;
    if (!hos_guest_range(addr, size)) {   /* (longshot: guest pages only; the posix layer's commit changes any page's protection) */
        hos_log("mem: commit of %#llx bytes at %#llx: outside the guest window", (unsigned long long)size, (unsigned long long)addr);
        return 0;
    }
    const uint64_t lo = addr & ~0xFFFFULL, hi = (addr + size + 0xFFFF) & ~0xFFFFULL;
    if (!VirtualAlloc(GP(lo), (SIZE_T)(hi - lo), MEM_COMMIT, PAGE_READWRITE)) {
        const DWORD err = GetLastError();
        if (err == ERROR_COMMITMENT_LIMIT && commit_wait(GP(lo), (SIZE_T)(hi - lo))) return 1;
        commit_refused(lo, hi - lo, err);
        return 0;
    }
    return 1;
}

/* (closing: not NULL from a caller that stops the game once the notice is closed) */
DWORD WINAPI hos_out_of_memory_box(LPVOID closing) {
    char text[640];
#ifdef _WIN32
    snprintf(text, sizeof text,
             "Windows has run out of memory (RAM plus the page file), so Longshot %s.\n\n"
             "Close other programs, and in Windows' System > About > Advanced system settings > Performance > Advanced > Virtual "
             "memory, choose \"Automatically manage paging file size\" (or give it at least 16 GB). A lower Quality preset in the "
             "Insert menu also uses less memory.", closing ? "has to close" : "may close");
#else
    snprintf(text, sizeof text,
             "The PC has run out of memory (RAM plus swap), so Longshot %s.\n\n"
             "Close other programs, or add swap. A lower Quality preset in the Insert menu also uses less memory.",
             closing ? "has to close" : "may close");
#endif
    MessageBoxA(NULL, text, "Longshot: out of memory", MB_OK | MB_ICONWARNING | MB_TOPMOST);
    return 0;
}

static LONG CALLBACK commit_on_touch(EXCEPTION_POINTERS *info) {
    EXCEPTION_RECORD *rec = info->ExceptionRecord;
    if (rec->ExceptionCode != EXCEPTION_ACCESS_VIOLATION || rec->NumberParameters < 2) return EXCEPTION_CONTINUE_SEARCH;
    const uint8_t *p = (const uint8_t *)rec->ExceptionInformation[1];
    if (p < A64_MEM || p >= A64_MEM + HOS_GUEST_SPACE) return EXCEPTION_CONTINUE_SEARCH;
    const uint64_t guest = (uint64_t)(p - A64_MEM);
    if (guest < 0x100000) return EXCEPTION_CONTINUE_SEARCH;   /* (a null pointer: the game's own fault) */
    MEMORY_BASIC_INFORMATION mbi;
    if (!VirtualQuery(p, &mbi, sizeof mbi)) return EXCEPTION_CONTINUE_SEARCH;
#ifdef _WIN32
    /* (another thread committed this 64 KB between the fault and the look: the access is tried again. The heap is committed on
       touch now (hos_mem.c), and two threads touching one new chunk at once crashed the second in the boot's module loads.
       Not an execute fault (8, DEP): a jump into guest memory would fault again at once, forever; it goes on to the crash report.
       Windows only: Linux commits nothing lazily, its VirtualQuery stand-in calls every guest page committed and read-write, and
       its signal handler never sets 8, so there every SIGSEGV and SIGBUS in the window would be tried again forever, at 100% CPU,
       rather than reach report_crash) */
    if (mbi.State == MEM_COMMIT && mbi.Protect == PAGE_READWRITE && rec->ExceptionInformation[0] != 8)
        return EXCEPTION_CONTINUE_EXECUTION;
#endif
    if (mbi.State != MEM_RESERVE) return EXCEPTION_CONTINUE_SEARCH;
    static volatile LONG touched;
    if (InterlockedIncrement(&touched) <= 16)
        hos_log("mem: %#llx committed on first touch (nothing handed it out)", (unsigned long long)guest);
    if (VirtualAlloc(GP(guest & ~0xFFFFULL), 0x10000, MEM_COMMIT, PAGE_READWRITE)) return EXCEPTION_CONTINUE_EXECUTION;
    /* (longshot: at the commit limit the touch waits for the renderer to give commit back, as hos_commit does) */
    const DWORD err = GetLastError();
    if (err == ERROR_COMMITMENT_LIMIT && commit_wait(GP(guest & ~0xFFFFULL), 0x10000)) return EXCEPTION_CONTINUE_EXECUTION;
    commit_refused(guest & ~0xFFFFULL, 0x10000, err);
    return EXCEPTION_CONTINUE_SEARCH;
}

/* A crash nothing handles: what, where (mkw.exe+offset: the link map names the function), and the guest
   state of the thread, as of its last call out of lifted code, with its frame chain from x29. */
static uint64_t peek_guest(uint64_t a) {
    MEMORY_BASIC_INFORMATION mbi;
    if (a >= HOS_GUEST_SPACE - 8 || !VirtualQuery(GP(a), &mbi, sizeof mbi) || mbi.State != MEM_COMMIT) return 0;
    return G64(a);
}

/* The independent record is complete before the legacy logger/loader/CRT calls.
   Those CRASH lines remain unchanged and are still useful when they can run. */
static void record_exception(EXCEPTION_POINTERS *info) {
    Ctx *c = hos_ctx();
    HosThread *thread = hos_self();
    const EXCEPTION_RECORD *rec = info->ExceptionRecord;
    HosCrashContext context = {0};
    context.reason = "unhandled exception";
    context.thread = thread ? hos_thread_name(thread) : "host";
    context.code = rec->ExceptionCode;
    context.pc = (uintptr_t)info->ContextRecord->Rip;
    context.sp = (uintptr_t)info->ContextRecord->Rsp;
    context.fp = (uintptr_t)info->ContextRecord->Rbp;
    context.fault_address = rec->NumberParameters > 1 ? rec->ExceptionInformation[1] : 0;
    context.guest_base = (uintptr_t)A64_MEM;
    context.guest_size = HOS_GUEST_SPACE;
    context.guest_registers = c ? c->x : NULL;
#ifdef _WIN32
    context.native_context = info->ContextRecord;
    context.exception_filter = 1;
#else
    context.signal_number = (int)rec->ExceptionInformation[13];
    context.signal_code = (int)(intptr_t)rec->ExceptionInformation[14];
    if (context.signal_number) context.reason = "fatal signal";
#endif
    if (hos_crash_record_write(&context)) {
#ifdef _WIN32
        hos_crash_record_dump(info);
#endif
    }
}

void hos_crash_record_fatal(const uint64_t *guest_registers, const char *reason) {
    HosThread *thread = hos_self();
    HosCrashContext context = {0};
    context.reason = reason;
    context.thread = thread ? hos_thread_name(thread) : "host";
    context.guest_base = (uintptr_t)A64_MEM;
    context.guest_size = HOS_GUEST_SPACE;
    context.guest_registers = guest_registers;
#ifdef _WIN32
    CONTEXT native;
    RtlCaptureContext(&native);
    context.native_context = &native;
    context.pc = (uintptr_t)native.Rip;
    context.sp = (uintptr_t)native.Rsp;
    context.fp = (uintptr_t)native.Rbp;
#else
    context.pc = (uintptr_t)hos_crash_record_fatal;
    context.sp = (uintptr_t)&context;
    context.fp = (uintptr_t)__builtin_frame_address(0);
#endif
    hos_crash_record_write(&context);
}

/* Before log rotation, so recovery reads the last run rather than this run's
   new log. hos_game_path_a also understands the installed bin/ layout. */
void hos_crash_record_prepare(const char *log_path) {
    char path[4096];
    DWORD n = hos_game_path_a(path, sizeof path);
    if (!n || n >= sizeof path) return;
    while (n && path[n - 1] != '/' && path[n - 1] != '\\') --n;
    if (!n) return;
    path[n] = 0;
    const char *hos_version(void);
    hos_crash_record_start(path, hos_version(), log_path);
}

#ifdef _WIN32
/* (longshot) The x64 stack walks below (the crash report's and crash record's, HOS_SAMPLE's and HOS_SAMPLE_ALL's) go one
   frame at a time through unwind_step, which reads only the walked thread's own stack. RtlVirtualUnwind reads the frame's
   saved registers and its return address at the stack pointer, or through the frame register when the function has one; a
   thread stopped where its unwind data does not describe the frame (being made or ending, switching stacks, mid-prologue)
   gave it a stack pointer that was not a stack, and its read faulted in the sampler's thread, which took the game down
   (0xc0000005 at ntdll.dll, reading 0x438, from sample_all_thread). So a step starts only when the stack pointer (and the
   frame the frame register sets up) is in [lo, hi), the thread's committed stack, and runs under walk_fault: a fault in it
   (a read of a no-access page, unwind data that is not readable) ends the walk there, and the sample is only cut short.
   The guard is a vectored handler that puts the faulting thread back where the step began (walk_guarded), not
   __try/__except, so these helpers also build without -fms-extensions (tests/test_sampler_stack_walk.py compiles them alone) */
typedef struct { uint64_t lo, hi; } StackRange;
typedef LONG(NTAPI *QueryThread)(HANDLE, int, PVOID, ULONG, PULONG);
static QueryThread query_thread;   /* (walk_init) */
static PVOID walk_guard;           /* (walk_init: walk_fault's registration; NULL: every walk ends at its first frame) */
static _Thread_local CONTEXT *walk_resume;   /* (while this thread's step runs: where a fault in it carries on) */
/* a fault on a thread whose step is running: that step ends (walk_guarded returns 0); any other exception goes on */
static LONG CALLBACK walk_fault(EXCEPTION_POINTERS *e) {
    CONTEXT *const resume = walk_resume;
    if (!resume) return EXCEPTION_CONTINUE_SEARCH;
    walk_resume = NULL;
    *e->ContextRecord = *resume;
    return EXCEPTION_CONTINUE_EXECUTION;
}
/* Once, on the main thread before the samplers' threads start (hos_commit_init, hos_prof_start): their creation publishes
   query_thread and walk_guard to them, so no walk resolves anything on first use with another thread suspended */
static void walk_init(void) {
    if (!query_thread)
        query_thread = (QueryThread)(void *)GetProcAddress(GetModuleHandleA("ntdll.dll"), "NtQueryInformationThread");
    if (!walk_guard) walk_guard = AddVectoredExceptionHandler(1, walk_fault);   /* (first: before commit_on_touch) */
}
/* a thread's committed stack (its TEB's StackLimit to StackBase), read while it is suspended; {0, 0} when it can't be */
static StackRange thread_stack(HANDLE th) {
    struct {   /* (THREAD_BASIC_INFORMATION, ThreadBasicInformation = 0: not in the SDK's headers) */
        LONG exit_status;
        NT_TIB *teb;
        void *process, *thread;
        ULONG_PTR affinity;
        LONG priority, base_priority;
    } tbi = {0};
    StackRange r = {0, 0};
    if (query_thread && query_thread(th, 0, &tbi, sizeof tbi, NULL) >= 0 && tbi.teb) {
        r.lo = (uint64_t)tbi.teb->StackLimit;
        r.hi = (uint64_t)tbi.teb->StackBase;
    }
    return r;
}
static StackRange own_stack(void) {
    const NT_TIB *tib = (const NT_TIB *)NtCurrentTeb();
    StackRange r = {(uint64_t)tib->StackLimit, (uint64_t)tib->StackBase};
    return r;
}
static int span_on(StackRange s, uint64_t p, uint64_t n) { return p >= s.lo && p <= s.hi && n <= s.hi - p; }   /* (n bytes at p) */
static int on_stack(StackRange s, uint64_t p) { return span_on(s, p, 8); }
/* (an instruction's register number, 0-15: Rax, Rcx, Rdx, Rbx, Rsp, Rbp, Rsi, Rdi, R8-R15, as CONTEXT's named members) */
static DWORD64 *gpr(CONTEXT *c, unsigned r) {
    DWORD64 *const m[16] = {&c->Rax, &c->Rcx, &c->Rdx, &c->Rbx, &c->Rsp, &c->Rbp, &c->Rsi, &c->Rdi,
                            &c->R8,  &c->R9,  &c->R10, &c->R11, &c->R12, &c->R13, &c->R14, &c->R15};
    return m[r & 15];
}
/* the code at ctx->Rip when it is inside the function's range f, else NULL */
static const BYTE *code_at(const CONTEXT *ctx, DWORD64 image, const RUNTIME_FUNCTION *f) {
    return ctx->Rip >= image + f->BeginAddress && ctx->Rip < image + f->EndAddress ? (const BYTE *)ctx->Rip : NULL;
}
/* the pops at b (pop r64, 0 to 16, none of rsp), before end: their registers in pops, their count in n, the byte after
   them; NULL when end comes among them */
static const BYTE *pops_at(const BYTE *b, const BYTE *end, unsigned *pops, unsigned *n) {
    for (*n = 0;; ++*n) {
        unsigned r;
        if ((b[0] & 0xf8) == 0x58) r = b[0] & 7u, b += 1;   /* pop r64 */
        else if (end - b >= 2 && (b[0] & 0xf0) == 0x40 && (b[1] & 0xf8) == 0x58) r = (b[0] & 1u) << 3 | (b[1] & 7u), b += 2;   /* REX pop */
        else return b;
        if (r == 4 || *n == 16 || b >= end) return NULL;   /* (pop rsp; more pops than registers; the range ends) */
        pops[*n] = r;
    }
}
/* those n pops and the ret, run from rsp: 1; -1 when their reads would leave the stack s */
static int run_return(CONTEXT *ctx, StackRange s, uint64_t rsp, const unsigned *pops, unsigned n) {
    if (!span_on(s, rsp, 8 * (uint64_t)(n + 1))) return -1;
    for (unsigned i = 0; i < n; i++, rsp += 8) *gpr(ctx, pops[i]) = *(const uint64_t *)rsp;
    ctx->Rip = *(const uint64_t *)rsp;
    ctx->Rsp = rsp + 8;
    return 1;
}
/* (longshot, issue 1584) clang's AVX code (the lifted game, the host and the renderer at -march=native) ends a function with
   its pops, then a vzeroupper, then the ret (the vzeroupper is put after .seh_endepilogue: clang 23, x86_64-w64-mingw32).
   Windows' unwinder knows an epilogue only as an add or lea to rsp, pops and a ret or jump, so a thread stopped on one of
   those pops or on the vzeroupper is unwound as if in the function's body: the whole prologue is undone on a stack pointer
   the pops have already moved up, and the unwinder reads up to the frame's size too high (wrong callers inside the stack, a
   fault past its top). Only that suffix is run here, as the processor will run it: pop r64 (0 to 16, none of rsp), vzeroupper
   (c5 f8 77), ret (c3), every byte inside the function's own range f. Anything else (the add or lea before the pops, where
   the body's unwind is still right; ret imm16, jumps; a suffix without the vzeroupper, which Windows recognises itself) is
   left to RtlVirtualUnwind. Runs under walk_guarded. 1: ctx is the caller's frame; 0: not that suffix at ctx->Rip; -1: it is,
   and its reads would leave the stack s */
static int unwind_avx_return(CONTEXT *ctx, StackRange s, DWORD64 image, const RUNTIME_FUNCTION *f) {
    const BYTE *b = code_at(ctx, image, f), *const end = (const BYTE *)(image + f->EndAddress);
    unsigned pops[16], n;
    if (!b || !(b = pops_at(b, end, pops, &n)) || end - b < 4 || b[0] != 0xc5 || b[1] != 0xf8 || b[2] != 0x77 || b[3] != 0xc3)
        return 0;
    return run_return(ctx, s, ctx->Rsp, pops, n);
}
/* (longshot) Windows' unwinder decodes an epilogue's lea rsp, [r12 + disp] (49 8d 64 24 disp8, 49 8d a4 24 disp32) without
   its SIB byte: it takes the SIB byte (0x24) for the displacement and the instruction's last byte for the next one. With
   lea rsp, [r12 + 0x58] that is a pop rax, and before pops and a ret it unwinds an epilogue the processor never runs (a
   stack pointer 0x2c under the caller's). So a stop on that lea followed by pops and a ret (c3), every byte inside f, is run
   here as the processor will run it. (With the vzeroupper before the ret Windows unwinds the body there, which is right.)
   Runs under walk_guarded; 1, 0 and -1 as unwind_avx_return's */
static int unwind_r12_lea(CONTEXT *ctx, StackRange s, DWORD64 image, const RUNTIME_FUNCTION *f) {
    const BYTE *b = code_at(ctx, image, f), *const end = (const BYTE *)(image + f->EndAddress);
    if (!b || end - b < 6 || b[0] != 0x49 || b[1] != 0x8d || (b[2] != 0x64 && b[2] != 0xa4) || b[3] != 0x24) return 0;
    const int wide = b[2] == 0xa4;   /* (disp32) */
    if (wide && end - b < 9) return 0;
    const int32_t disp = wide ? (int32_t)((uint32_t)b[4] | (uint32_t)b[5] << 8 | (uint32_t)b[6] << 16 | (uint32_t)b[7] << 24)
                              : (int8_t)b[4];
    unsigned pops[16], n;
    if (!(b = pops_at(b + (wide ? 8 : 5), end, pops, &n)) || b[0] != 0xc3) return 0;
    return run_return(ctx, s, ctx->R12 + (uint64_t)(int64_t)disp, pops, n);
}
/* the step proper (walk_guarded runs it): the AVX return suffix and the lea through r12 here, any other frame by
   RtlVirtualUnwind */
static int step_frame(CONTEXT *ctx, StackRange s, DWORD64 image, PRUNTIME_FUNCTION f) {
    int self = unwind_avx_return(ctx, s, image, f);
    if (!self) self = unwind_r12_lea(ctx, s, image, f);
    if (self) return self > 0 && (on_stack(s, ctx->Rsp) || !ctx->Rip);
    /* (UNWIND_INFO, versions 1 and 2: version and flags, the prologue's size, the count of codes, the frame register (the low
       nibble, 0 for none) and its offset /16. Version 3's fourth byte is laid out otherwise: such a frame ends the walk. An
       entry whose UnwindData has its low bit set points at the RUNTIME_FUNCTION that has it) */
    const RUNTIME_FUNCTION *rf = f;
    if (rf->UnwindData & 1) rf = (const RUNTIME_FUNCTION *)(image + (rf->UnwindData & ~1u));
    const BYTE *info = (const BYTE *)(image + rf->UnwindData);
    if ((info[0] & 7) != 1 && (info[0] & 7) != 2) return 0;
    const unsigned frame_reg = info[3] & 15;
    /* (a stop on an ordinary epilogue's pops or its ret, in a version 1 record's function, whose epilogues Windows finds by
       these bytes: it runs them as the processor will and reads only their slots and the return address above the stack
       pointer. The frame register is not read there: after lea rsp, [r12 + 0x58] it lies below the stack pointer (in the
       samplers' copy, still in the thread's addresses), after its pop it holds the caller's value. Anywhere else (and in a
       version 2 record's function) the step may read through it when the function has one) */
    unsigned pops[16], n;
    const BYTE *b = (info[0] & 7) == 1 ? code_at(ctx, image, f) : NULL;
    if (b) b = pops_at(b, (const BYTE *)(image + f->EndAddress), pops, &n);
    if (b && b[0] == 0xc3) {
        if (!span_on(s, ctx->Rsp, 8 * (uint64_t)(n + 1))) return 0;
    } else if (frame_reg && !on_stack(s, *gpr(ctx, frame_reg) - (uint64_t)(info[3] >> 4) * 16)) {
        return 0;
    }
    void *handler_data;
    DWORD64 frame;
    RtlVirtualUnwind(UNW_FLAG_NHANDLER, image, ctx->Rip, f, ctx, &handler_data, &frame, NULL);
    return on_stack(s, ctx->Rsp) || !ctx->Rip;
}
/* step_frame with a fault in it contained: walk_fault puts the thread back at the RtlCaptureContext (its registers as they
   were then), where the second pass returns 0. ctx may then be half unwound; the walk ends there */
static __attribute__((noinline)) int walk_guarded(CONTEXT *ctx, StackRange s, DWORD64 image, PRUNTIME_FUNCTION f) {
    CONTEXT resume;
    volatile int passes = 0;
    RtlCaptureContext(&resume);
    if (passes++) return 0;   /* (back from walk_fault) */
    walk_resume = &resume;
    __atomic_signal_fence(__ATOMIC_SEQ_CST);   /* (no read of the step's moved above this, nor below the end) */
    const int stepped = step_frame(ctx, s, image, f);
    __atomic_signal_fence(__ATOMIC_SEQ_CST);
    walk_resume = NULL;
    return stepped;
}
/* one frame up: 1 when ctx is now its caller's frame, 0 when the walk ends (no unwind data, a step that would read outside
   the stack s or faulted, no guard). An empty s ({0, 0}: its limits could not be read) ends every walk at its first frame */
static int unwind_step(CONTEXT *ctx, StackRange s) {
    if (!walk_guard || !on_stack(s, ctx->Rsp)) return 0;
    DWORD64 image = 0;
    PRUNTIME_FUNCTION f = RtlLookupFunctionEntry(ctx->Rip, &image, NULL);
    if (!f) return 0;
    return walk_guarded(ctx, s, image, f);
}
/* one frame up in a copy of a thread's stack: ctx in the thread's addresses, the copy c of its stack from base. Every
   register that points into [base, base + c's size) (the stack pointer, a frame register) is moved into the copy for the
   step and back after it */
static int copy_step(CONTEXT *ctx, uint64_t base, StackRange c) {
    const uint64_t len = c.hi - c.lo;
    for (unsigned r = 0; r < 16; r++) {
        DWORD64 *const g = gpr(ctx, r);
        if (*g - base < len) *g = *g - base + c.lo;
    }
    const int stepped = unwind_step(ctx, c);
    for (unsigned r = 0; r < 16; r++) {
        DWORD64 *const g = gpr(ctx, r);
        if (*g - c.lo < len) *g = *g - c.lo + base;
    }
    return stepped;
}
/* (longshot) sample_stack's copy of a thread's stack: SAMPLE_COPY read-write bytes, right under COPY_GUARD reserved,
   no-access ones. A copy ends at top, so a step that would read past the bytes copied for this sample (a frame larger than
   the copy, a copy cut short) faults in the guard, and walk_guarded ends the walk there, instead of reading past the
   buffer or what an earlier sample left in it. COPY_GUARD is the stack the host gives the game's threads (hos_thread.c,
   hos_main.c): no frame on a stack no deeper than the copy and the guard reads past them. Below the copy everything is
   zero (low: the lowest byte a copy may have written since) */
enum { SAMPLE_COPY = 128 << 10, COPY_GUARD = 64 << 20 };
typedef struct { BYTE *top, *low; } StackCopy;
static int stack_copy_open(StackCopy *k) {
    BYTE *const b = VirtualAlloc(NULL, SAMPLE_COPY + COPY_GUARD, MEM_RESERVE, PAGE_NOACCESS);
    if (!b) return 0;
    if (!VirtualAlloc(b, SAMPLE_COPY, MEM_COMMIT, PAGE_READWRITE)) {
        VirtualFree(b, 0, MEM_RELEASE);
        return 0;
    }
    k->top = k->low = b + SAMPLE_COPY;
    return 1;
}
/* (longshot) One sample of th for the samplers: its return addresses into pcs (at most max, leaf first), their count; -1
   when th can't be suspended or resumed (it ended). The thread is suspended only to take its context and copy its stack
   into copy (at most SAMPLE_COPY bytes): system calls, through ReadProcessMemory, which reports an unreadable page as a
   short copy instead of faulting. A fault or a lock taken while it is suspended could wait for the thread itself (a fault's
   dispatch can need the vectored-handler list's lock, which the thread holds while it adds or removes a handler; the
   walk's lookups may take locks the thread holds), and the sampler would never resume it. So the walk
   (RtlLookupFunctionEntry, RtlVirtualUnwind, the guard) runs after the resume, in the copy, and the module lookups after it.
   A stack deeper than the copy and its guard is walked no further than its first frame */
static int sample_stack(HANDLE th, uint64_t *pcs, int max, StackCopy *copy) {
    if (SuspendThread(th) == (DWORD)-1) return -1;
    CONTEXT ctx;
    memset(&ctx, 0, sizeof ctx);
    ctx.ContextFlags = CONTEXT_CONTROL | CONTEXT_INTEGER;
    const BOOL got = GetThreadContext(th, &ctx);
    const StackRange s = got ? thread_stack(th) : (StackRange){0, 0};
    const SIZE_T want = !got || !on_stack(s, ctx.Rsp) ? 0
                        : (SIZE_T)(s.hi - ctx.Rsp < SAMPLE_COPY ? s.hi - ctx.Rsp : SAMPLE_COPY);
    BYTE *const at = copy->top - want;
    if (at < copy->low) copy->low = at;
    SIZE_T n = 0;
    if (want) ReadProcessMemory(GetCurrentProcess(), (LPCVOID)(uintptr_t)ctx.Rsp, at, want, &n);   /* (n: what it read) */
    if (ResumeThread(th) == (DWORD)-1) return -1;
    if (!got) return 0;
    n &= ~(SIZE_T)7;
    BYTE *const lo = copy->top - n;   /* (a short copy moved up to the guard; zero under it) */
    if (n < want) memmove(lo, at, n);
    memset(copy->low, 0, (size_t)(lo - copy->low));
    copy->low = lo;
    const StackRange c = {(uint64_t)(uintptr_t)lo,
                          (uint64_t)(uintptr_t)(n && s.hi - ctx.Rsp - n <= COPY_GUARD ? copy->top : lo)};
    const uint64_t base = ctx.Rsp;
    int k = 0;
    while (k < max && ctx.Rip) {
        pcs[k++] = ctx.Rip;
        if (k == max || !copy_step(&ctx, base, c)) break;
    }
    return k;
}
#endif

static LONG WINAPI report_crash(EXCEPTION_POINTERS *info) {
    record_exception(info);
    EXCEPTION_RECORD *rec = info->ExceptionRecord;
    const uint64_t rip = info->ContextRecord->Rip;
    HMODULE mod = NULL;
    char name[MAX_PATH] = "?";
    if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           (LPCSTR)rip, &mod))
        GetModuleFileNameA(mod, name, MAX_PATH);
    const char *base = strrchr(name, '\\');
    const uint64_t addr = rec->NumberParameters > 1 ? rec->ExceptionInformation[1] : 0;
    hos_log("CRASH: exception %#lx (%s %#llx, guest %#llx) at %s+%#llx", rec->ExceptionCode,
            rec->NumberParameters > 1 && rec->ExceptionInformation[0] == 1 ? "write" : "read",
            (unsigned long long)addr, (unsigned long long)(addr - (uint64_t)A64_MEM), base ? base + 1 : name,
            (unsigned long long)(rip - (uint64_t)mod));
#ifdef _WIN32
    {   /* the host stack from the faulting frame (x64 unwind data), as module+offset (the link map names mkw.exe's) */
        CONTEXT ctx = *info->ContextRecord;
        const StackRange stack = own_stack();
        char hb[1024];
        int n = snprintf(hb, sizeof hb, "CRASH: host backtrace:");
        for (int i = 0; i < 20 && ctx.Rip && n < (int)sizeof hb - 48; i++) {
            HMODULE m = NULL;
            char mn[MAX_PATH] = "?";
            if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                                   (LPCSTR)ctx.Rip, &m))
                GetModuleFileNameA(m, mn, MAX_PATH);
            const char *mb = strrchr(mn, '\\');
            n += snprintf(hb + n, sizeof hb - n, " %s+%#llx", mb ? mb + 1 : mn, (unsigned long long)(ctx.Rip - (uint64_t)m));
            if (!unwind_step(&ctx, stack)) break;   /* (a fault in here would be a second crash inside the report) */
        }
        hos_log("%s", hb);
    }
#else
    {   /* (longshot) Linux: the host stack as module+offset, from glibc (the frames above the signal's included): the
           x64 unwind data is Windows' */
        void *pcs[24];
        const int got = backtrace(pcs, 24);
        char hb[1024];
        int n = snprintf(hb, sizeof hb, "CRASH: host backtrace:");
        for (int i = 0; i < got && n < (int)sizeof hb - 48; i++) {
            Dl_info d;
            const char *mn = "?", *mb;
            uint64_t off = (uint64_t)(uintptr_t)pcs[i];
            if (dladdr(pcs[i], &d) && d.dli_fname) mn = d.dli_fname, off -= (uint64_t)(uintptr_t)d.dli_fbase;
            mb = strrchr(mn, '/');
            n += snprintf(hb + n, sizeof hb - n, " %s+%#llx", mb ? mb + 1 : mn, (unsigned long long)off);
        }
        hos_log("%s", hb);
    }
#endif
    Ctx *c = hos_ctx();
    if (c) {
        hos_log("CRASH: thread %s, sp %#llx", hos_thread_name(hos_self()), (unsigned long long)c->x[31]);
        for (int i = 0; i < 31; i += 4)
            hos_log("CRASH:   x%-2d %016llx  x%-2d %016llx  x%-2d %016llx  x%-2d %016llx", i,
                    (unsigned long long)c->x[i], i + 1, (unsigned long long)c->x[i + 1], i + 2,
                    (unsigned long long)c->x[i + 2], i + 3, i + 3 < 31 ? (unsigned long long)c->x[i + 3] : 0ULL);
        char bt[1024];
        int n = snprintf(bt, sizeof bt, "CRASH: guest backtrace: lr %#llx", (unsigned long long)c->x[30]);
        uint64_t fp = c->x[29];
        for (int i = 0; i < 40 && fp && !(fp & 15) && n < (int)sizeof bt - 24; i++) {
            const uint64_t lr = peek_guest(fp + 8), next = peek_guest(fp);
            n += snprintf(bt + n, sizeof bt - n, " %#llx", (unsigned long long)lr);
            if (next <= fp) break;
            fp = next;
        }
        hos_log("%s", bt);
        /* the memory x0, x1 and x19 point to (the object a crash is usually about) */
        static const int dumped[] = {0, 1, 19};
        for (int k = 0; k < 3; k++) {
            const int r = dumped[k];
            const uint64_t base = c->x[r];
            if (base < 0x100000 || !peek_guest(base) && !peek_guest(base + 8) && !peek_guest(base + 0x100)) continue;
            for (int row = 0; row < 0x120; row += 32)
                hos_log("CRASH: [x%d+%#05x] %016llx %016llx %016llx %016llx", r, row,
                        (unsigned long long)peek_guest(base + row), (unsigned long long)peek_guest(base + row + 8),
                        (unsigned long long)peek_guest(base + row + 16), (unsigned long long)peek_guest(base + row + 24));
        }
    }
    hos_log_flush();
    void hos_hostcall_stats(void);
    hos_hostcall_stats();   /* (HOS_HOSTCALL_STATS=1: the host calls made, and the last 256 of them) */
    return EXCEPTION_CONTINUE_SEARCH;
}

/* (hos_prof.c's, for hos_fatal) the current thread's guest frame chain from x29 */
void hos_backtrace(void) {
    Ctx *c = hos_ctx();
    if (!c) return;
    char bt[1024];
    int n = snprintf(bt, sizeof bt, "guest backtrace: lr %#llx", (unsigned long long)c->x[30]);
    uint64_t fp = c->x[29];
    for (int i = 0; i < 40 && fp && !(fp & 15) && n < (int)sizeof bt - 24; i++) {
        const uint64_t lr = peek_guest(fp + 8), next = peek_guest(fp);
        n += snprintf(bt + n, sizeof bt - n, " %#llx", (unsigned long long)lr);
        if (next <= fp) break;
        fp = next;
    }
    fprintf(stderr, "[hos] %s\n", bt);
    fflush(stderr);
}

/* HOS_STATS_AFTER=<seconds> (with HOS_HOSTCALL_STATS=1): the host call counts and the last calls at that time, for
   runs that are stopped rather than exit (what a quiet game is doing) */
static DWORD WINAPI stats_after(void *p) {
    Sleep((DWORD)(uintptr_t)p * 1000);
    void hos_hostcall_stats(void);
    hos_log("stats: after %u s", (unsigned)(uintptr_t)p);
    void hos_thread_dump(void);
    hos_thread_dump();
    hos_log_flush();
    hos_hostcall_stats();
    return 0;
}

/* heap corruption and fail-fast reports go to the process's end without reaching the unhandled filter: reported here
   first (the backtrace is where the heap noticed, after the bad write) */
static LONG CALLBACK report_fatal(EXCEPTION_POINTERS *info) {
    const DWORD code = info->ExceptionRecord->ExceptionCode;
    if (code == 0xC0000374 || code == 0xC0000409) report_crash(info);
    return EXCEPTION_CONTINUE_SEARCH;
}

#ifdef _WIN32
/* the crash record's walk (host/hos_crash_record.c host_stack): the failing thread's own stack, through unwind_step */
static int crash_step(void *context) { return unwind_step((CONTEXT *)context, own_stack()); }
#endif

void hos_commit_init(void) {
    AddVectoredExceptionHandler(1, commit_on_touch);
    AddVectoredExceptionHandler(0, report_fatal);
    SetUnhandledExceptionFilter(report_crash);
#ifdef _WIN32
    walk_init();   /* (the walks' guard: before any thread but this one runs) */
    hos_crash_record_unwinder(crash_step);
#endif
    const char *after = getenv("HOS_STATS_AFTER");
    if (after && atoi(after) > 0) CreateThread(NULL, 0, stats_after, (void *)(uintptr_t)atoi(after), 0, NULL);
}

/* ---- stand-ins --------------------------------------------------------------------------------------------- */
/* HOS_PROFILE_EVERY=<seconds> (in place of TOTKPort's hos_prof.c): every interval, the process's busiest threads and their
   share of a core (guest threads by their guest names, host threads by their descriptions): which one a frame rate
   waits for */
#ifdef _WIN32
#include <tlhelp32.h>
int hos_thread_handles(HANDLE *out, const char **names, int max);   /* hos_thread.c */
static DWORD WINAPI prof_thread(void *p) {
    const DWORD ms = (DWORD)(uintptr_t)p * 1000;
    enum { MAXT = 512 };
    static DWORD ids[MAXT];
    static uint64_t was[MAXT];
    int nwas = 0;
    for (;;) {
        Sleep(ms);
        static HANDLE gh[1024];
        static const char *gn[1024];
        const int ng = hos_thread_handles(gh, gn, 1024);
        struct { DWORD id; uint64_t cpu, delta; char name[64]; } cur[MAXT];
        int n = 0;
        HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        THREADENTRY32 te = {sizeof te};
        for (BOOL ok = Thread32First(snap, &te); ok && n < MAXT; ok = Thread32Next(snap, &te)) {
            if (te.th32OwnerProcessID != GetCurrentProcessId()) continue;
            HANDLE h = OpenThread(THREAD_QUERY_LIMITED_INFORMATION, FALSE, te.th32ThreadID);
            if (!h) continue;
            FILETIME c0, e0, k, u;
            if (GetThreadTimes(h, &c0, &e0, &k, &u)) {
                cur[n].id = te.th32ThreadID;
                cur[n].cpu = ((uint64_t)k.dwHighDateTime << 32 | k.dwLowDateTime) + ((uint64_t)u.dwHighDateTime << 32 | u.dwLowDateTime);
                cur[n].delta = cur[n].cpu;
                for (int i = 0; i < nwas; i++)
                    if (ids[i] == te.th32ThreadID) { cur[n].delta = cur[n].cpu - was[i]; break; }
                snprintf(cur[n].name, sizeof cur[n].name, "tid %lu", te.th32ThreadID);
                for (int i = 0; i < ng; i++)
                    if (GetThreadId(gh[i]) == te.th32ThreadID) { snprintf(cur[n].name, sizeof cur[n].name, "%s", gn[i]); break; }
                if (!strncmp(cur[n].name, "tid ", 4)) {
                    PWSTR d = NULL;
                    if (SUCCEEDED(GetThreadDescription(h, &d)) && d && d[0])
                        WideCharToMultiByte(CP_UTF8, 0, d, -1, cur[n].name, sizeof cur[n].name, NULL, NULL);
                    if (d) LocalFree(d);
                }
                n++;
            }
            CloseHandle(h);
        }
        CloseHandle(snap);
        for (int i = 0; i < n && i < MAXT; i++) ids[i] = cur[i].id, was[i] = cur[i].cpu;
        nwas = n;
        for (int i = 0; i < n; i++)   /* (busiest first) */
            for (int j = i + 1; j < n; j++)
                if (cur[j].delta > cur[i].delta) { char t[sizeof cur[0]]; memcpy(t, &cur[i], sizeof t); memcpy(&cur[i], &cur[j], sizeof t); memcpy(&cur[j], t, sizeof t); }
        char line[1024];
        int len = snprintf(line, sizeof line, "prof: busiest threads (%% of a core):");
        uint64_t total = 0;
        for (int i = 0; i < n; i++) total += cur[i].delta;
        for (int i = 0; i < n && i < 10 && len < (int)sizeof line - 80; i++)
            len += snprintf(line + len, sizeof line - len, " %s %.0f,", cur[i].name, cur[i].delta / (ms * 100.0));
        snprintf(line + len, sizeof line - len, " all %.0f", total / (ms * 100.0));
        hos_log("%s", line);
    }
    return 0;
}
/* HOS_SAMPLE=<thread name> (with HOS_PROFILE_EVERY=<seconds>): that thread's instruction pointer sampled every millisecond;
   every interval the most frequent places, as module+offset of the leaf and of the first frame in mkw.exe under it
   (what of ours called into wgpu or the system). The link map names the functions at the mkw.exe offsets. */
static DWORD WINAPI sample_thread(void *p) {
    const char *want = (const char *)p;
    const DWORD ms = (DWORD)atoi(getenv("HOS_PROFILE_EVERY")) * 1000;
    HANDLE th = NULL;
    while (!th) {   /* (the renderer's threads start late) */
        Sleep(1000);
        HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        THREADENTRY32 te = {sizeof te};
        for (BOOL ok = Thread32First(snap, &te); ok && !th; ok = Thread32Next(snap, &te)) {
            if (te.th32OwnerProcessID != GetCurrentProcessId()) continue;
            HANDLE h = OpenThread(THREAD_ALL_ACCESS, FALSE, te.th32ThreadID);
            if (!h) continue;
            PWSTR d = NULL;
            char name[64] = "";
            if (SUCCEEDED(GetThreadDescription(h, &d)) && d) WideCharToMultiByte(CP_UTF8, 0, d, -1, name, sizeof name, NULL, NULL);
            if (d) LocalFree(d);
            if (strstr(name, want)) th = h;
            else CloseHandle(h);
        }
        CloseHandle(snap);
    }
    hos_log("prof: sampling thread \"%s\"", want);
    const HMODULE exe = GetModuleHandleA(NULL);
    enum { SLOTS = 4096 };
    static struct { uint64_t key; uint32_t n; } leaf[SLOTS], ours[SLOTS];
    static char modname[64][64];
    static HMODULE mods[64];
    int nmods = 0;
    uint32_t total = 0;
    DWORD last = GetTickCount();
    /* HOS_SAMPLE_FILE=<path>: every sample's whole stack too, one line of module+offset frames (leaf first), for
       an offline profile (scripts/perf.py stacks maps them to functions with the linker maps) */
    FILE *stacks = getenv("HOS_SAMPLE_FILE") ? fopen(getenv("HOS_SAMPLE_FILE"), "w") : NULL;
    StackCopy copy;   /* (sample_stack's copy of the thread's stack) */
    if (!stack_copy_open(&copy)) { hos_log("prof: sampling thread \"%s\": no memory for its stack's copy", want); return 0; }
    for (;;) {
        Sleep(1);
        uint64_t pcs[48];
        const int n = sample_stack(th, pcs, 48, &copy);
        if (n < 0) {   /* (the thread ended) */
            VirtualFree(copy.top - SAMPLE_COPY, 0, MEM_RELEASE);
            return 0;
        }
        const int got = n > 0;
        uint64_t keys[2] = {0, 0};
        char stack_line[1024];
        int stack_len = 0;
        for (int depth = 0; depth < n; depth++) {
            HMODULE m = NULL;
            GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                               (LPCSTR)pcs[depth], &m);
            int mi = -1;
            for (int i = 0; i < nmods; i++) if (mods[i] == m) mi = i;
            if (mi < 0 && nmods < 64) {
                mi = nmods++;
                mods[mi] = m;
                char path[MAX_PATH] = "?";
                if (m) GetModuleFileNameA(m, path, MAX_PATH);
                const char *b = strrchr(path, '\\');
                snprintf(modname[mi], sizeof modname[mi], "%s", b ? b + 1 : path);
            }
            const uint64_t key = (uint64_t)(mi < 0 ? 63 : mi) << 56 | (pcs[depth] - (uint64_t)m);
            if (stacks && stack_len < (int)sizeof stack_line - 96)
                stack_len += snprintf(stack_line + stack_len, sizeof stack_line - stack_len, "%s%s+%llx",
                                      depth ? ";" : "", mi < 0 ? "?" : modname[mi],
                                      (unsigned long long)(pcs[depth] - (uint64_t)m));
            if (depth == 0) keys[0] = key;
            if (m == exe && !keys[1]) keys[1] = key;
            if (m == exe && !stacks) break;
        }
        if (stacks && got && stack_len) fprintf(stacks, "%s\n", stack_line);
        if (got) {
            total++;
            for (int t = 0; t < 2; t++) {
                if (!keys[t]) continue;
                typeof(leaf[0]) *tab = t ? ours : leaf;
                for (uint32_t s = (uint32_t)(keys[t] * 0x9E3779B97F4A7C15ull >> 52), k = 0; k < SLOTS; k++, s = (s + 1) % SLOTS) {
                    if (tab[s].key == keys[t]) { tab[s].n++; break; }
                    if (!tab[s].key) { tab[s].key = keys[t], tab[s].n = 1; break; }
                }
            }
        }
        if (GetTickCount() - last >= ms) {
            last = GetTickCount();
            for (int t = 0; t < 2; t++) {
                typeof(leaf[0]) *tab = t ? ours : leaf;
                char line[2048];
                int len = snprintf(line, sizeof line, "prof-sample %s (%u samples):", t ? "ours" : "leaf", total);
                for (int r = 0; r < 30 && len < (int)sizeof line - 64; r++) {
                    int best = -1;
                    for (int s = 0; s < SLOTS; s++) if (tab[s].n && (best < 0 || tab[s].n > tab[best].n)) best = s;
                    if (best < 0) break;
                    len += snprintf(line + len, sizeof line - len, " %s+%llx %u,", modname[tab[best].key >> 56],
                                    (unsigned long long)(tab[best].key & ((1ull << 56) - 1)), tab[best].n);
                    tab[best].n = 0;
                }
                hos_log("%s", line);
                memset(tab, 0, sizeof leaf);
            }
            total = 0;
            if (stacks) fflush(stacks);
        }
    }
    return 0;
}

/* HOS_THREAD_TIMES=<seconds>: every interval, the process's threads that used over 5% of a core, by name, with
   their share of one core (which thread holds the frame back) */
static DWORD WINAPI thread_times_thread(void *p) {
    const DWORD ms = (DWORD)(uintptr_t)p * 1000;
    enum { MAX = 512 };
    static struct { DWORD tid; uint64_t cpu; } last[MAX];
    int nlast = 0;
    for (;;) {
        Sleep(ms);
        HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        THREADENTRY32 te = {sizeof te};
        char line[4096];
        int n = snprintf(line, sizeof line, "threads in %u s:", (unsigned)(ms / 1000));
        static struct { DWORD tid; uint64_t cpu; } now[MAX];
        int nnow = 0;
        for (BOOL ok = Thread32First(snap, &te); ok; ok = Thread32Next(snap, &te)) {
            if (te.th32OwnerProcessID != GetCurrentProcessId() || nnow >= MAX) continue;
            HANDLE h = OpenThread(THREAD_QUERY_LIMITED_INFORMATION, FALSE, te.th32ThreadID);
            if (!h) continue;
            FILETIME c, x, k, u;
            uint64_t cpu = 0;
            if (GetThreadTimes(h, &c, &x, &k, &u))
                cpu = (((uint64_t)k.dwHighDateTime << 32) | k.dwLowDateTime) + (((uint64_t)u.dwHighDateTime << 32) | u.dwLowDateTime);
            uint64_t before = 0;
            int seen = 0;
            for (int i = 0; i < nlast; i++)
                if (last[i].tid == te.th32ThreadID) before = last[i].cpu, seen = 1;
            now[nnow].tid = te.th32ThreadID, now[nnow].cpu = cpu, nnow++;
            const double pct = seen ? (double)(cpu - before) / (ms * 10000.0) * 100.0 : 0;
            if (pct >= 5.0 && n < (int)sizeof line - 96) {
                PWSTR d = NULL;
                char name[64] = "?";
                if (SUCCEEDED(GetThreadDescription(h, &d)) && d && d[0]) WideCharToMultiByte(CP_UTF8, 0, d, -1, name, sizeof name, NULL, NULL);
                if (d) LocalFree(d);
                n += snprintf(line + n, sizeof line - n, " %s %.0f%%;", name, pct);
            }
            CloseHandle(h);
        }
        CloseHandle(snap);
        memcpy(last, now, sizeof(now[0]) * (size_t)nnow);
        nlast = nnow;
        hos_log("prof: %s", line);
    }
    return 0;
}

/* (longshot) HOS_SAMPLE_ALL=<path> (on its own: not HOS_PROFILE_EVERY): while <path>.go exists, every 2 ms every guest thread and the
   renderer's threads (descriptions starting "mkw_vk") are sampled at the same instant: one line per thread,
   "<ms> <name>|<frames>", the frames module+offset leaf first (16 at most). What each thread does while another waits:
   the frame's critical path (scripts/perf.py threads) */
/* HOS_WATCH=<file> (diagnostic): when <file> exists (up to 4 guest addresses in hex), CPU data breakpoints on them on
   every guest thread: 4 s on reads and writes, then 4 s on writes; <file>.out gets, by address and the host place of
   the access, how many; then <file> is renamed <file>.done and the next one may come. */
static uint64_t watch_keys[8192];
static volatile LONG watch_counts[8192];
static volatile LONG watch_phase;
static LONG CALLBACK watch_handler(EXCEPTION_POINTERS *e) {
    if (e->ExceptionRecord->ExceptionCode != EXCEPTION_SINGLE_STEP) return EXCEPTION_CONTINUE_SEARCH;
    const DWORD64 hit = e->ContextRecord->Dr6 & 15;
    if (!hit) return EXCEPTION_CONTINUE_SEARCH;
    int idx = 0;
    while (!(hit >> idx & 1)) idx++;
    const uint64_t key = ((uint64_t)(watch_phase & 1) << 62) | ((uint64_t)idx << 58) | (uint64_t)e->ExceptionRecord->ExceptionAddress;
    for (uint32_t i = (uint32_t)((key >> 2) * 2654435761u) & 8191, n = 0; n < 8192; n++, i = (i + 1) & 8191) {
        uint64_t k = __atomic_load_n(&watch_keys[i], __ATOMIC_RELAXED);
        if (!k) {
            uint64_t expect = 0;
            if (__atomic_compare_exchange_n(&watch_keys[i], &expect, key, 0, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) k = key;
            else k = expect;
        }
        if (k == key) { InterlockedIncrement(&watch_counts[i]); break; }
    }
    e->ContextRecord->Dr6 = 0;
    return EXCEPTION_CONTINUE_EXECUTION;
}
static void watch_arm(const uint64_t *addr, int n, int rw) {
    static HANDLE gh[1024];
    static const char *gn[1024];
    const int ng = hos_thread_handles(gh, gn, 1024);
    for (int i = 0; i < ng; i++) {
        if (GetThreadId(gh[i]) == GetCurrentThreadId()) continue;
        if (SuspendThread(gh[i]) == (DWORD)-1) continue;
        CONTEXT c;
        memset(&c, 0, sizeof c);
        c.ContextFlags = CONTEXT_DEBUG_REGISTERS;
        if (GetThreadContext(gh[i], &c)) {
            DWORD64 *dr[4] = {&c.Dr0, &c.Dr1, &c.Dr2, &c.Dr3};
            c.Dr7 = 0;
            for (int k = 0; k < n && rw; k++) {
                *dr[k] = (DWORD64)GP(addr[k]);
                c.Dr7 |= (DWORD64)1 << (k * 2);                     /* (local enable) */
                c.Dr7 |= (DWORD64)((rw & 3) | (3 << 2)) << (16 + k * 4);   /* (rw, 4 bytes) */
            }
            c.Dr6 = 0;
            SetThreadContext(gh[i], &c);
        }
        ResumeThread(gh[i]);
    }
}
static DWORD WINAPI watch_thread(void *p) {
    const char *path = (const char *)p;
    AddVectoredExceptionHandler(1, watch_handler);
    for (;;) {
        Sleep(300);
        FILE *f = fopen(path, "r");
        if (!f) continue;
        uint64_t addr[4];
        int n = 0;
        unsigned long long v;
        while (n < 4 && fscanf(f, "%llx", &v) == 1) addr[n++] = v;
        fclose(f);
        memset(watch_keys, 0, sizeof watch_keys);
        memset((void *)watch_counts, 0, sizeof watch_counts);
        for (int k = 0; k < n; k++) hos_log("watch: %llx holds %08x", (unsigned long long)addr[k], *(uint32_t *)GP(addr[k]));
        for (int ph = 0; ph < 2; ph++) {
            watch_phase = ph;
            for (int t = 0; t < 4; t++) {   /* (threads that started since) */
                watch_arm(addr, n, ph ? 1 : 3);
                Sleep(1000);
            }
        }
        watch_arm(addr, 0, 0);
        char out[MAX_PATH], done[MAX_PATH];
        snprintf(out, sizeof out, "%s.out", path);
        snprintf(done, sizeof done, "%s.done", path);
        f = fopen(out, "a");
        if (f) {
            for (int i = 0; i < 8192; i++)
                if (watch_keys[i]) {
                    const uint64_t k = watch_keys[i], rip = k & ((1ULL << 58) - 1);
                    HMODULE m = NULL;
                    char full[MAX_PATH] = "?";
                    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCSTR)rip, &m);
                    if (m) GetModuleFileNameA(m, full, sizeof full);
                    const char *name = strrchr(full, 92) ? strrchr(full, 92) + 1 : full;
                    fprintf(f, "%llx %s %s+%llx %ld\n", (unsigned long long)addr[(k >> 58) & 3], k >> 62 & 1 ? "w" : "rw", name,
                            (unsigned long long)(rip - (uint64_t)m), watch_counts[i]);
                }
            fclose(f);
        }
        DeleteFileA(done);
        MoveFileA(path, done);
        hos_log("watch: done");
    }
}
static DWORD WINAPI sample_all_thread(void *p) {
    const char *path = (const char *)p;
    char go[MAX_PATH];
    snprintf(go, sizeof go, "%s.go", path);
    FILE *out = NULL;
    static HMODULE mods[64];
    static char modname[64][64];
    int nmods = 0;
    enum { MAXT = 128 };
    static HANDLE th[MAXT];
    static char tn[MAXT][64];
    int nt = 0;
    int64_t t0 = 0;
    /* (longshot) HOS_SLOW_FRAMES (host/slow_frames.c): sampled the whole run into its ring, the thread list taken again every
       5 s (threads come and go), nothing written here */
    const int ring = path == hos_slow_frames_path();
    int64_t listed_at = 0;
    StackCopy copy;   /* (sample_stack's copy of a thread's stack: this thread's own) */
    if (!stack_copy_open(&copy)) { hos_log("prof: all-thread sampling: no memory for a stack's copy"); return 0; }
    for (;;) {
        if (!ring && GetFileAttributesA(go) == INVALID_FILE_ATTRIBUTES) {
            if (out) { fclose(out); out = NULL; hos_log("prof: all-thread sampling stopped"); }
            Sleep(200);
            continue;
        }
        int opened = 0;
        if (!ring && !out) {
            out = fopen(path, "a");
            if (!out) { Sleep(1000); continue; }
            opened = 1;
        }
        /* (the thread list taken again every 5 s, in both modes: threads come and go, and the profiling mode (HOS_PROFILE=1)
           starts sampling at the boot, before the game's and the renderer's threads are made) */
        if (opened || !listed_at || hos_now_ns() - listed_at > 5000000000LL) {
            for (int i = 0; i < nt; i++) CloseHandle(th[i]);
            nt = 0;
            static HANDLE gh[1024];
            static const char *gn[1024];
            const int ng = hos_thread_handles(gh, gn, 1024);
            HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            THREADENTRY32 te = {sizeof te};
            for (BOOL ok = Thread32First(snap, &te); ok && nt < MAXT; ok = Thread32Next(snap, &te)) {
                if (te.th32OwnerProcessID != GetCurrentProcessId() || te.th32ThreadID == GetCurrentThreadId()) continue;
                char name[64] = "";
                for (int i = 0; i < ng; i++)
                    if (GetThreadId(gh[i]) == te.th32ThreadID) { snprintf(name, sizeof name, "%s", gn[i]); break; }
                HANDLE h = OpenThread(THREAD_ALL_ACCESS, FALSE, te.th32ThreadID);
                if (!h) continue;
                if (!name[0]) {
                    PWSTR d = NULL;
                    char desc[64] = "";
                    if (SUCCEEDED(GetThreadDescription(h, &d)) && d) WideCharToMultiByte(CP_UTF8, 0, d, -1, desc, sizeof desc, NULL, NULL);
                    if (d) LocalFree(d);
                    if (!strncmp(desc, "mkw_vk", 6)) snprintf(name, sizeof name, "%s", desc);
                }
                if (!name[0]) { CloseHandle(h); continue; }
                for (char *q = name; *q; q++) if (*q == ' ' || *q == '|') *q = '_';
                th[nt] = h;
                snprintf(tn[nt], sizeof tn[nt], "%s", name);
                nt++;
            }
            CloseHandle(snap);
            if (ring) {
                if (!listed_at) hos_log("prof: slow frames: %d threads sampled every %d ms, written for a slow frame to %s-<n>.txt", nt,
                                        hos_slow_frames_every_ms(), path);
            } else if (opened) {
                t0 = hos_now_ns();
                fprintf(out, "# t0_ns %lld\n", (long long)t0);   /* (the clock of HOS_CHAIN's records: scripts/perf.py chain) */
                hos_log("prof: all-thread sampling of %d threads into %s", nt, path);
            }
            listed_at = hos_now_ns();
        }
        Sleep(ring ? hos_slow_frames_every_ms() : 2);
        const int64_t sweep_ns = hos_now_ns();   /* (the ring's: one time a sweep) */
        const long ms = (long)((sweep_ns - t0) / 1000000);
        for (int i = 0; i < nt; i++) {
            uint64_t pcs[16];
            const int n = sample_stack(th[i], pcs, 16, &copy);
            if (n < 0) continue;
            char line[1024];
            int len = snprintf(line, sizeof line, "%ld %s|", ms, tn[i]);
            for (int depth = 0; depth < n && len < (int)sizeof line - 96; depth++) {
                HMODULE m = NULL;
                GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                                   (LPCSTR)pcs[depth], &m);
                int mi = -1;
                for (int k = 0; k < nmods; k++) if (mods[k] == m) mi = k;
                if (mi < 0 && nmods < 64) {
                    mi = nmods++;
                    mods[mi] = m;
                    char mp[MAX_PATH] = "?";
                    if (m) GetModuleFileNameA(m, mp, MAX_PATH);
                    const char *b = strrchr(mp, '\\');
                    snprintf(modname[mi], sizeof modname[mi], "%s", b ? b + 1 : mp);
                }
                len += snprintf(line + len, sizeof line - len, "%s%s+%llx", depth ? ";" : "", mi < 0 ? "?" : modname[mi],
                                (unsigned long long)(pcs[depth] - (uint64_t)m));
            }
            if (ring) hos_slow_sample(sweep_ns, strchr(line, ' ') + 1);
            else hos_sample_write(out, line);   /* (packed with HOS_SAMPLE_PACKED: host/profiling.c) */
        }
        if (ring) hos_slow_sweep_done();
    }
    return 0;
}

void hos_prof_start(void) {
    walk_init();   /* (set already unless hos_commit_init was skipped (HOS_LARGE_PAGES); before the samplers' threads below) */
    const char *tt = getenv("HOS_THREAD_TIMES");
    if (tt && atoi(tt) > 0) CreateThread(NULL, 0, thread_times_thread, (void *)(uintptr_t)atoi(tt), 0, NULL);
    const char *e = getenv("HOS_PROFILE_EVERY");
    if (e && atoi(e) > 0) CreateThread(NULL, 0, prof_thread, (void *)(uintptr_t)atoi(e), 0, NULL);
    const char *s = getenv("HOS_SAMPLE");
    if (e && atoi(e) > 0 && s && *s) CreateThread(NULL, 0, sample_thread, (void *)s, 0, NULL);
    const char *all = getenv("HOS_SAMPLE_ALL");
    if (all && *all) CreateThread(NULL, 0, sample_all_thread, (void *)all, 0, NULL);
    const char *slow = hos_slow_frames_path();   /* (longshot: the slow-frame recorder, host/slow_frames.c) */
    if (slow) CreateThread(NULL, 0, sample_all_thread, (void *)slow, 0, NULL);
    const char *watch = getenv("HOS_WATCH");
    if (watch && *watch) CreateThread(NULL, 0, watch_thread, (void *)watch, 0, NULL);
    hos_profiling_start();   /* (longshot: HOS_PROFILE=1, the profiling mode: host/profiling.c) */
}
#endif   /* (linux) host/posix/prof.c */
void hos_mem_checkpoint(const char *what) { (void)what; }        /* (hos_prof.c: HOS_MEM_TIMELINE) */
int hos_game_cores(void) { return 0; }                           /* (totk_cores.c) */
int hos_blank_cached_icon(const char *guest, const char *host) { (void)guest, (void)host; return 0; }   /* (TOTK) */
int hos_ultrawide_redirect(const char *guest, char *out, size_t cap) { (void)guest, (void)out, (void)cap; return 0; }
uint64_t hos_title_input(uint64_t buttons) { return buttons; }   /* (totk_title.c) */
uint64_t hos_frame_step_buttons(uint64_t buttons) { return buttons; }   /* (nn_vi.c) */
/* (longshot) hos_sdl_pads, hos_sdl_rumble: host/pad_sdl.c (from TOTKPort; SDL2.dll beside the exe) */

/* TOTK's emulated GPU (gpu.c, its Maxwell command processor), which nvdrv.c and the debug commands call into: MKW
   has none (its NVN2 calls go to nvn_native.c), so a submission is only counted. */
int hos_gpu_async(void) { return 0; }
void hos_gpu_submit(int channel_fd, const uint64_t *entries, uint32_t n) {
    static volatile LONG seen;
    if (InterlockedIncrement(&seen) <= 4) hos_log("gpu: submit of %u entries on channel %d (no GPU yet)", n, channel_fd);
    (void)entries;
}
void hos_gpu_queue_submit(int channel_fd, const uint64_t *entries, uint32_t n, int incr_id) {
    (void)incr_id;
    hos_gpu_submit(channel_fd, entries, n);
}

/* The loop-header interrupt polls (nx2/poll.py): the virtual cores (HOS_VCORES) ask a thread holding a core a
   waiter should have to give it up there, so guest code with no nn::os call or SVC in it (a long job) is preempted
   as Horizon would preempt it. */
/* (nx2/rtgen.py) the loop-header poll: the lifted code has cleared c->poll and calls this with no argument, so that the
   compiler keeps guest registers in host registers across the loop header (a call handed the context could change any
   of it). The thread's context is the running one's (hos_ctx: a fiber's while it runs one), which is where the kick
   (hos_thread.c) set the flag; nothing here reads it */
void a64_poll_cur(void) {
    void hos_vcore_checkpoint(void);
    hos_vcore_checkpoint();
}
void a64_poll(Ctx *c) {   /* (the old form, A64_POLL_CTX builds) */
    c->poll = 0;
    a64_poll_cur();
}

/* CNTPCT_EL0 at the Switch 2's 31.25 MHz (rt/a64_rt.c's default counts the Switch 1's 19.2 MHz). The SDK checks
   nn::os::GetSystemTickFrequency against 31250000 at init and aborts otherwise. */
uint64_t a64_cntpct_host(void) {
    static LARGE_INTEGER base;
    static uint64_t mult;
    LARGE_INTEGER now;
    if (!__atomic_load_n(&mult, __ATOMIC_ACQUIRE)) {
        LARGE_INTEGER f, b;
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&b);
        base = b;
        __atomic_store_n(&mult, (HOS_TICK_HZ << 32) / (uint64_t)f.QuadPart, __ATOMIC_RELEASE);
    }
    QueryPerformanceCounter(&now);
    return (uint64_t)(((unsigned __int128)(uint64_t)(now.QuadPart - base.QuadPart) * mult) >> 32);
}

/* ---- what the renderer (gpu/render, TOTKPort's) asks of TOTKPort's hos_prof.c and totk_ultrawide.c ----
   (longshot: hos_ab, the A/B measurement phases, is host/hos_ab.c's now) */
/* (with the renderer's mem: lines) HOS_MEM_MAP=1: how much of the guest window is committed, and its resident part */
void hos_memory_map_log(void) {
    static int on = -1;
    if (on < 0) on = env_on("HOS_MEM_MAP");
    if (!on) return;
    uint64_t committed = 0, regions = 0;
    for (uint64_t a = 0; a < HOS_GUEST_SPACE;) {
        MEMORY_BASIC_INFORMATION m;
        if (!VirtualQuery(GP(a), &m, sizeof m)) break;
        const uint64_t end = (uint64_t)((uint8_t *)m.BaseAddress + m.RegionSize - (uint8_t *)GP(0));
        if (m.State == MEM_COMMIT) committed += m.RegionSize, regions++;
        a = end > a ? end : a + 0x1000;
    }
    hos_log("mem: guest window %llu MB committed in %llu regions", (unsigned long long)(committed >> 20),
            (unsigned long long)regions);
    /* the rest of the address space: private memory by allocation, the largest */
    struct { uint64_t base, bytes; } top[8] = {{0}};
    uint64_t other = 0, cur_base = 0, cur = 0;
    const uint64_t g0 = (uint64_t)(uintptr_t)GP(0), g1 = g0 + HOS_GUEST_SPACE;
    for (uint64_t a = 0x10000; a < 0x7FFFFFFF0000ull;) {
        MEMORY_BASIC_INFORMATION m;
        if (!VirtualQuery((void *)(uintptr_t)a, &m, sizeof m)) break;
        const uint64_t base = (uint64_t)(uintptr_t)m.AllocationBase, end = (uint64_t)(uintptr_t)m.BaseAddress + m.RegionSize;
        if (base != cur_base) {
            for (int k = 0; k < 8 && cur; k++)
                if (cur > top[k].bytes) {
                    memmove(&top[k + 1], &top[k], (size_t)(7 - k) * sizeof top[0]);
                    top[k].base = cur_base, top[k].bytes = cur;
                    break;
                }
            cur_base = base, cur = 0;
        }
        if (m.State == MEM_COMMIT && m.Type == MEM_PRIVATE && (a < g0 || a >= g1)) other += m.RegionSize, cur += m.RegionSize;
        a = end > a ? end : a + 0x1000;
    }
    hos_log("mem: private outside the guest window %llu MB; largest: %llx %llu MB, %llx %llu MB, %llx %llu MB, %llx %llu "
            "MB, %llx %llu MB, %llx %llu MB", (unsigned long long)(other >> 20), (unsigned long long)top[0].base,
            (unsigned long long)(top[0].bytes >> 20), (unsigned long long)top[1].base, (unsigned long long)(top[1].bytes >> 20),
            (unsigned long long)top[2].base, (unsigned long long)(top[2].bytes >> 20), (unsigned long long)top[3].base,
            (unsigned long long)(top[3].bytes >> 20), (unsigned long long)top[4].base, (unsigned long long)(top[4].bytes >> 20),
            (unsigned long long)top[5].base, (unsigned long long)(top[5].bytes >> 20));
}
void hos_ultrawide_apply(void) {}                 /* (totk_ultrawide.c) */
float hos_view_aspect;                            /* (totk_ultrawide.c: 0, the game's own 16:9) */
void hos_host_thread_register_self(const char *name) {   /* (hos_prof.c: names for its stats; here the thread's description) */
    wchar_t w[64];
    if (MultiByteToWideChar(CP_UTF8, 0, name, -1, w, 64)) SetThreadDescription(GetCurrentThread(), w);
}
void hos_process_memory(uint64_t *private_bytes, uint64_t *working_set) {
    typedef struct {
        DWORD cb, PageFaultCount;
        SIZE_T PeakWorkingSetSize, WorkingSetSize, QuotaPeakPagedPoolUsage, QuotaPagedPoolUsage,
            QuotaPeakNonPagedPoolUsage, QuotaNonPagedPoolUsage, PagefileUsage, PeakPagefileUsage, PrivateUsage;
    } Counters;
    typedef BOOL(WINAPI * Fn)(HANDLE, Counters *, DWORD);
    static Fn fn;
    if (!fn) fn = (Fn)(void *)GetProcAddress(GetModuleHandleA("kernel32.dll"), "K32GetProcessMemoryInfo");
    Counters m;
    memset(&m, 0, sizeof m);
    m.cb = sizeof m;
    if (!fn || !fn(GetCurrentProcess(), &m, sizeof m)) memset(&m, 0, sizeof m);
    *private_bytes = m.PrivateUsage;
    *working_set = m.WorkingSetSize;
}
