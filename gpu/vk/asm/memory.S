/* The small pools' capture ranges, built (gpu/vk/asm/memory.h): gpu/vk/vk_memory.cpp's pool_ranges, for
   refresh_pool_ranges_locked. The host's pools come in address order, so one pass keeps, rounds and merges them where
   the C++ sorted first. No vector code: the work is one dependent chain a pool (the open range's end), and every choice on
   it (kept or not, joined or new, out of order) is a cmov or a carry, where a C++ loop's branches go the wrong way on
   about every other pool once its branch history is gone (tests/test_asm_memory.py --bench). One body for both levels.
   The loop's one branch is its last instruction, the loop aligned to 32 bytes: on Skylake-derived cores' microcode (the
   JCC erratum) a jump that crosses or ends at a 32-byte line leaves the micro-op cache, and a form with its exits in the
   loop ran at half speed there */
#include "../../asm/lsasm.h"

/* int64_t lsasm_pool_ranges(list, n, max, out): rdi, rsi, rdx, rcx. Kept: 0 < size <= max and start < 2^40; rbx, rcx
   the range, rounded outwards to pages. One not kept is the open range again (rbx = r8, rcx = r9): joined, no change.
   The open range r8, r9, stored at [rax] every pool; r14 counts the pools out of order (a start below the open range's)
   and the ends that wrapped */
LSASM_FUNC lsasm_pool_ranges
    LSASM_ARGS 4
    LSASM_PUSH rbx
    LSASM_PUSH rbp
    LSASM_PUSH r12
    LSASM_PUSH r13
    LSASM_PUSH r14
    LSASM_END_PROLOGUE
    shl rsi, 4
    add rsi, rdi   /* (rsi: the list's end) */
    mov r11, -4096
    mov r10, rcx   /* (r10: out, for the count) */
    xor eax, eax
    xor r14d, r14d
.Lp_first:   /* (the first pool kept opens the first range; none: 0) */
    cmp rdi, rsi
    jae .Lp_done
    mov r8, [rdi]
    mov r9, [rdi + 8]
    add rdi, 16
    lea rbx, [r9 - 1]
    cmp rbx, rdx
    jae .Lp_first
    mov rbx, r8
    shr rbx, 40
    jnz .Lp_first
    add r9, r8
    add r9, 4095
    and r9, r11
    and r8, r11
    cmp r8, r9
    sbb r14, -1   /* (+1 unless start < end: the end wrapped) */
    mov rax, rcx
    mov [rax], r8
    mov [rax + 8], r9
    cmp rdi, rsi
    jae .Lp_end
    .p2align 5
.Lp_loop:
    mov rbx, [rdi]
    mov rbp, [rdi + 8]
    add rdi, 16
    lea rcx, [rbx + rbp]
    add rcx, 4095
    and rcx, r11
    dec rbp
    mov r12, rbx
    shr r12, 40
    and rbx, r11
    cmp rbp, rdx
    cmovae rbx, r8
    cmovae rcx, r9
    test r12, r12
    cmovnz rbx, r8
    cmovnz rcx, r9
    cmp rbx, rcx
    sbb r14, -1   /* (a kept end that wrapped; one not kept is r8 < r9) */
    cmp rbx, r8
    adc r14, 0    /* (a start below the open range's: not in address order) */
    mov r13, r9
    cmp r13, rcx
    cmovb r13, rcx   /* (joined: the larger end) */
    cmp r9, rbx
    cmovb r8, rbx
    cmovb r13, rcx   /* (past the open range's end: a new range) */
    sbb r12, r12
    and r12, 16
    add rax, r12
    mov r9, r13
    mov [rax], r8
    mov [rax + 8], r9
    cmp rdi, rsi
    jb .Lp_loop
.Lp_end:
    sub rax, r10
    shr rax, 4
    inc rax
    mov rcx, -1
    test r14, r14
    cmovnz rax, rcx
.Lp_done:
    LSASM_POP r14
    LSASM_POP r13
    LSASM_POP r12
    LSASM_POP rbp
    LSASM_POP rbx
    LSASM_RET
LSASM_ENDFUNC lsasm_pool_ranges
