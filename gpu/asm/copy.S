/* The temporal copy, for both modules (gpu/asm/copy.h): memcpy for the capture's copies (gpu/vk/vk_memory.cpp
   guarded_copy, copy_part). No overlap, any size and alignment. A fault on the source (a guest page unmapped meanwhile)
   unwinds through the SEH data to guarded_copy's __except: no stack use past the prologue. tests/test_asm_copy.py */
#include "copy.h"

/* (the strategy by size, measured on an i7-9700 against the memcpy it replaced, llvm-mingw's UCRT: up to 256 bytes
   overlapping moves; then a vector loop, ERMS rep movsb behind the AVX2 one by its ~35-cycle start and half the speed
   with src and dst on different alignments; rep movsb from 16 KB (AVX2), 10-20% ahead of the loop at 16 KB-1 MB, and
   from 4 KB in the SSE2 body, whose 16-byte stores run at half rep movsb's speed there (4 KB: 58 ns against 41); over
   1.5 MB streaming stores, where the UCRT's memcpy switches to them too: a 9 MB copy in 0.36 ms against rep movsb's
   0.77, and none of it left in the L3) */
#ifndef LSASM_COPY_REP
#if VEC == 32
#define LSASM_COPY_REP 16384
#else
#define LSASM_COPY_REP 4096
#endif
#endif
#ifndef LSASM_COPY_NT
#define LSASM_COPY_NT 0x180000
#endif

/* rdx bytes rsi -> rdi, rax = dst, then on past the macro: rep movsb from rep bytes (r8-r11, rcx, xmm0-xmm3) */
.macro COPY_BODY rep
    mov rax, rdi
    cmp rdx, 256
    ja .Lbig\@
    COPY_LE256 rdx, .Ldone\@
.Lbig\@:
    cmp rdx, \rep
    jae .Lrep\@
    lea r10, [rdi + rdx]   /* (the ends: the last 4 vectors are copied from them, over the loop's last bytes) */
    lea r11, [rsi + rdx]
    LOADU V0, [rsi]   /* (the head unaligned, then dst aligned for the loop's stores) */
    STOREU [rdi], V0
    mov r8, rdi
    neg r8
    and r8, VEC - 1
    add rdi, r8
    add rsi, r8
    sub rdx, r8   /* (over 4 vectors still: n > 256) */
.Lloop\@:
    LOADU V0, [rsi]
    LOADU V1, [rsi + VEC]
    LOADU V2, [rsi + 2 * VEC]
    LOADU V3, [rsi + 3 * VEC]
    STOREA [rdi], V0
    STOREA [rdi + VEC], V1
    STOREA [rdi + 2 * VEC], V2
    STOREA [rdi + 3 * VEC], V3
    add rsi, 4 * VEC
    add rdi, 4 * VEC
    sub rdx, 4 * VEC
    cmp rdx, 4 * VEC
    ja .Lloop\@
    COPY_4V r10, r11, -4*VEC
    jmp .Ldone\@
.Lrep\@:
    cmp rdx, LSASM_COPY_NT
    ja .Lnt\@
    COPY_4V rdi, rsi, 0   /* (the head unaligned; rep movsb runs at its best with dst on a line) */
    mov r8, rdi
    neg r8
    and r8, 63
    add rdi, r8
    add rsi, r8
    mov rcx, rdx
    sub rcx, r8
    rep movsb
    jmp .Ldone\@
.Lnt\@:
    COPY_NT .Ldone\@
.Ldone\@:
.endm

/* void* lsasm_copy(void* dst, const void* src, size_t n): dst returned */
LSASM_FUNC lsasm_copy
    LSASM_ARGS 3
    LSASM_END_PROLOGUE
    COPY_BODY LSASM_COPY_REP
    LSASM_RET
LSASM_ENDFUNC lsasm_copy

/* void* lsasm_copy_cold(void* dst, const void* src, size_t n): lsasm_copy with rep movsb from 4 KB, for a destination in no
   cache (the capture's buffers, which cycle through some thirty). The vector loop's stores read each line of it for
   ownership first; the string stores of a rep movsb this long write whole lines without that read. Cold, scattered 4-12 KB
   runs (~1.6 MB: the capture's, 48 MB touched between rounds; work/ bench, i7-9700): 155-227 us against the loop's 185-311
   on one thread, 98-129 against 160-181 split over three (the CPU time 12-30% less); 4 KB from a warm source into a cold
   slot (copy_pairs): 118 us against 193 for 400. Where both are in the L1 the loop stays ~8 ns ahead a copy (rep movsb's
   start) */
LSASM_FUNC lsasm_copy_cold
    LSASM_ARGS 3
    LSASM_END_PROLOGUE
    COPY_BODY 4096
    LSASM_RET
LSASM_ENDFUNC lsasm_copy_cold
