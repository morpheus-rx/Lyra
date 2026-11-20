/* The temporal copy, in both modules (gpu/asm/copy.S; tests/test_asm_copy.py): the capture's (gpu/vk/vk_memory.cpp
   guarded_copy, copy_part). C and C++; in a .S, the copy kernels' shared parts (gpu/vk/asm/copy_nt.S too) */
#ifndef LSASM_COPY_H
#define LSASM_COPY_H
#include "lsasm.h"

#ifndef __ASSEMBLER__

#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
/* memcpy: no overlap, any size and alignment; dst returned. Over 1.5 MB it streams to memory (fenced before it returns),
   as the UCRT's memcpy does */
LSASM_ABI void* lsasm_copy(void* dst, const void* src, size_t n);
/* the same bytes, rep movsb from 4 KB: for a destination in no cache (the capture's buffers) */
LSASM_ABI void* lsasm_copy_cold(void* dst, const void* src, size_t n);
#ifdef __cplusplus
}
#endif

#else

#if defined(__AVX2__)
#define VEC 32
#define V0 ymm0
#define V1 ymm1
#define V2 ymm2
#define V3 ymm3
#define LOADU vmovdqu
#define STOREU vmovdqu
#define STOREA vmovdqa
#define X16 vmovdqu   /* (VEX xmm moves: a legacy SSE move after the ymm ones would wait on the upper halves) */
#else
#define VEC 16
#define V0 xmm0
#define V1 xmm1
#define V2 xmm2
#define V3 xmm3
#define LOADU movdqu
#define STOREU movdqu
#define STOREA movdqa
#define X16 movdqu
#endif

/* n (0-64) bytes rsi -> rdi, then to done: two overlapping moves of the widest size that fits (r10, r11, xmm0-xmm3) */
.macro COPY_LE64 n, done
    cmp \n, 16
    jae .Lx16\@
    cmp \n, 8
    jae .Lq\@
    cmp \n, 4
    jae .Ld\@
    cmp \n, 1
    jb \done
    ja .Lw\@
    movzx r10d, byte ptr [rsi]
    mov [rdi], r10b
    jmp \done
.Lw\@:
    movzx r10d, word ptr [rsi]
    movzx r11d, word ptr [rsi + \n - 2]
    mov [rdi], r10w
    mov [rdi + \n - 2], r11w
    jmp \done
.Ld\@:
    mov r10d, [rsi]
    mov r11d, [rsi + \n - 4]
    mov [rdi], r10d
    mov [rdi + \n - 4], r11d
    jmp \done
.Lq\@:
    mov r10, [rsi]
    mov r11, [rsi + \n - 8]
    mov [rdi], r10
    mov [rdi + \n - 8], r11
    jmp \done
.Lx16\@:
    cmp \n, 32
    ja .Lx32\@
    X16 xmm0, [rsi]
    X16 xmm1, [rsi + \n - 16]
    X16 [rdi], xmm0
    X16 [rdi + \n - 16], xmm1
    jmp \done
.Lx32\@:
#if defined(__AVX2__)
    vmovdqu ymm0, [rsi]
    vmovdqu ymm1, [rsi + \n - 32]
    vmovdqu [rdi], ymm0
    vmovdqu [rdi + \n - 32], ymm1
#else
    movdqu xmm0, [rsi]
    movdqu xmm1, [rsi + 16]
    movdqu xmm2, [rsi + \n - 32]
    movdqu xmm3, [rsi + \n - 16]
    movdqu [rdi], xmm0
    movdqu [rdi + 16], xmm1
    movdqu [rdi + \n - 32], xmm2
    movdqu [rdi + \n - 16], xmm3
#endif
    jmp \done
.endm

/* 4 vectors at [s + off] -> [d + off], unaligned (off without spaces: one macro argument) */
.macro COPY_4V d, s, off
    LOADU V0, [\s + \off]
    LOADU V1, [\s + \off + VEC]
    LOADU V2, [\s + \off + 2 * VEC]
    LOADU V3, [\s + \off + 3 * VEC]
    STOREU [\d + \off], V0
    STOREU [\d + \off + VEC], V1
    STOREU [\d + \off + 2 * VEC], V2
    STOREU [\d + \off + 3 * VEC], V3
.endm

/* n (0-256) bytes rsi -> rdi, then to done: over 64, the first and the last 64 or 128 (overlapping) */
.macro COPY_LE256 n, done
    cmp \n, 64
    jbe .Lle64\@
    cmp \n, 128
    ja .Lgt128\@
#if defined(__AVX2__)
    vmovdqu ymm0, [rsi]
    vmovdqu ymm1, [rsi + 32]
    vmovdqu ymm2, [rsi + \n - 64]
    vmovdqu ymm3, [rsi + \n - 32]
    vmovdqu [rdi], ymm0
    vmovdqu [rdi + 32], ymm1
    vmovdqu [rdi + \n - 64], ymm2
    vmovdqu [rdi + \n - 32], ymm3
#else
    COPY_4V rdi, rsi, 0
    COPY_4V rdi, rsi, \n-64
#endif
    jmp \done
.Lgt128\@:
    COPY_4V rdi, rsi, 0
#if !defined(__AVX2__)
    COPY_4V rdi, rsi, 64
    COPY_4V rdi, rsi, \n-128
#endif
    COPY_4V rdi, rsi, \n-4*VEC
    jmp \done
.Lle64\@:
    COPY_LE64 \n, \done
.endm

/* rdx (256 or more) bytes rsi -> rdi, then to done, as the capture's non-temporal copy was: the head up to dst's next
   64-byte line plain, the whole lines with streaming stores (no read for ownership, nothing left in the caches), an
   sfence, the tail plain (r8-r11, rcx, xmm0-xmm3) */
.macro COPY_NT done
    mov r8, rdi
    neg r8
    and r8, 63
    jz .Llines\@
    COPY_LE64 r8, .Lhead\@
.Lhead\@:
    add rdi, r8
    add rsi, r8
    sub rdx, r8
.Llines\@:
    mov rcx, rdx
    shr rcx, 6
.Lline\@:
    /* (the source: written by the game this frame, read in order: a page ahead of the hardware's prefetch, which stops at
       a page's end) */
    prefetcht0 [rsi + 512]
#if defined(__AVX2__)
    vmovdqu ymm0, [rsi]
    vmovdqu ymm1, [rsi + 32]
    vmovntdq [rdi], ymm0
    vmovntdq [rdi + 32], ymm1
#else
    movdqu xmm0, [rsi]
    movdqu xmm1, [rsi + 16]
    movdqu xmm2, [rsi + 32]
    movdqu xmm3, [rsi + 48]
    movntdq [rdi], xmm0
    movntdq [rdi + 16], xmm1
    movntdq [rdi + 32], xmm2
    movntdq [rdi + 48], xmm3
#endif
    add rsi, 64
    add rdi, 64
    dec rcx
    jnz .Lline\@
    sfence   /* (the stores in memory before whoever reads the buffer next: the replay's thread, the GPU) */
    and edx, 63
    COPY_LE64 rdx, \done
.endm

#endif
#endif
