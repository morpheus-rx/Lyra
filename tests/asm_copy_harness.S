/* The fault check's harness, for tests/test_asm_copy.py (tests/asm_abi_probe.S's, for a three-argument kernel): calls
   one with the callee-saved registers set to known values and says which came back changed. */
#include "../gpu/asm/lsasm.h"

/* uint64_t lsasm_copy_harness(void* (*fn)(void*, const void*, size_t), const uint64_t args[3], uint64_t* result):
   fn(args[0], args[1], args[2]) into *result, called with every callee-saved register of the convention set to its own
   value; returns a bit for each that came back changed (bit order: rbx, rbp, r12, r13, r14, r15, rsi, rdi,
   xmm6-xmm15). Not a kernel: its own frame, no unwind data. */
    .text
    .globl lsasm_copy_harness
lsasm_copy_harness:
#ifdef LSASM_WIN64
    push rbx
    push rbp
    push rsi
    push rdi
    push r12
    push r13
    push r14
    push r15
    sub rsp, 216   /* (32 home, 8 result pointer, 8 spare, 160 xmm6-xmm15, 8 to align the call) */
    .irp i, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
    movups [rsp + 48 + (\i - 6) * 16], xmm\i
    .endr
    mov [rsp + 32], r8
    mov rax, rcx
    mov r10, rdx
#else
    push rbx
    push rbp
    push r12
    push r13
    push r14
    push r15
    sub rsp, 24
    mov [rsp], rdx
    mov rax, rdi
    mov r10, rsi
#endif
    mov rbx, 0x1001
    mov rbp, 0x1002
    mov r12, 0x1003
    mov r13, 0x1004
    mov r14, 0x1005
    mov r15, 0x1006
#ifdef LSASM_WIN64
    mov rsi, 0x1007
    mov rdi, 0x1008
    .irp i, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
    mov r11, 0x2000 + \i
    movq xmm\i, r11
    punpcklqdq xmm\i, xmm\i
    .endr
    mov rcx, [r10]
    mov rdx, [r10 + 8]
    mov r8, [r10 + 16]
#else
    mov rdi, [r10]
    mov rsi, [r10 + 8]
    mov rdx, [r10 + 16]
#endif
    call rax
#ifdef LSASM_WIN64
    mov r8, [rsp + 32]
#else
    mov r8, [rsp]
#endif
    mov [r8], rax
    xor eax, eax
    .macro LSASM_HARNESS_CHECK reg, want, bit
    mov r10, \want
    xor r11d, r11d
    cmp \reg, r10
    setne r11b
    shl r11, \bit
    or rax, r11
    .endm
    LSASM_HARNESS_CHECK rbx, 0x1001, 0
    LSASM_HARNESS_CHECK rbp, 0x1002, 1
    LSASM_HARNESS_CHECK r12, 0x1003, 2
    LSASM_HARNESS_CHECK r13, 0x1004, 3
    LSASM_HARNESS_CHECK r14, 0x1005, 4
    LSASM_HARNESS_CHECK r15, 0x1006, 5
#ifdef LSASM_WIN64
    LSASM_HARNESS_CHECK rsi, 0x1007, 6
    LSASM_HARNESS_CHECK rdi, 0x1008, 7
    .irp i, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
    movq r9, xmm\i
    movhlps xmm0, xmm\i
    movq rdx, xmm0
    cmp r9, rdx   /* (both halves hold the value) */
    jne 1f
    LSASM_HARNESS_CHECK r9, 0x2000 + \i, (\i + 2)
    jmp 2f
1:  bts rax, \i + 2
2:
    .endr
    .irp i, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
    movups xmm\i, [rsp + 48 + (\i - 6) * 16]
    .endr
    add rsp, 216
    pop r15
    pop r14
    pop r13
    pop r12
    pop rdi
    pop rsi
    pop rbp
    pop rbx
#else
    add rsp, 24
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbp
    pop rbx
#endif
    ret
