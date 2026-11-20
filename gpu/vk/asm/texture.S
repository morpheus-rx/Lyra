/* The CPU texture uploads' kernels (texture.h; tests/test_asm_texture.py): suyu's block-linear unswizzle and swizzle,
   the widening of 3-, 6- and 12-byte texels (gpu/vk/vk_texture.cpp). */
#include "../../asm/lsasm.h"

#if defined(__AVX2__)
#define MOVU vmovdqu
#else
#define MOVU movdqu
#endif

/* ---- block linear: suyu's SwizzleImpl (video_core/textures/decoders.cpp) with the Switch 2 GOB (decoders.h
   SWIZZLE_X_BITS / SWIZZLE_Y_BITS). A GOB is 64 bytes x 8 rows, its byte (x, y) at x[3:0] | y0 << 4 | y1 << 5 | x4 << 6 |
   y2 << 7 | x5 << 8: a row's 16-byte sectors are whole in both layouts, at 0, 64, 256 and 320 past the row's 0, 16, 32,
   48, 128, 144, 160 or 176. suyu's elements (1 to 16 bytes, what divides the row) never cross a sector, so copying the
   row's bytes sector by sector is what it does, and reads and writes the bytes it does, no more.

   The bodies' registers: rdi the linear base, rsi the swizzled base, rdx the shape, r8 the row's bytes (W), r9 3W, r10 a
   GOB column's stride in the swizzled layout (1 << (9 + block_height + block_depth)), rbp the slice, r12 the GOB row,
   rbx the swizzled offset of a line (from rsi), r11 the linear pointer of it, r13 / r14 the swizzled / linear pointers,
   r15 a count. dir 0: swizzled to linear (unswizzle), 1: linear to swizzled */

.macro TEX_MV16 dir, s, l
    .if \dir == 0
    MOVU xmm0, \s
    MOVU \l, xmm0
    .else
    MOVU xmm0, \l
    MOVU \s, xmm0
    .endif
.endm
.macro TEX_MVG dir, s, l, reg
    .if \dir == 0
    mov \reg, \s
    mov \l, \reg
    .else
    mov \reg, \l
    mov \s, \reg
    .endif
.endm

/* one line's 64 bytes of a GOB: [r13 + 0, 64, 256, 320] <-> [r14 + 0, 16, 32, 48] */
.macro TEX_LINE64 dir
#if defined(__AVX2__)
    .if \dir == 0
    vmovdqu xmm0, [r13]
    vinserti128 ymm0, ymm0, [r13 + 64], 1
    vmovdqu xmm1, [r13 + 256]
    vinserti128 ymm1, ymm1, [r13 + 320], 1
    vmovdqu [r14], ymm0
    vmovdqu [r14 + 32], ymm1
    .else
    vmovdqu ymm0, [r14]
    vmovdqu ymm1, [r14 + 32]
    vmovdqu [r13], xmm0
    vextracti128 [r13 + 64], ymm0, 1
    vmovdqu [r13 + 256], xmm1
    vextracti128 [r13 + 320], ymm1, 1
    .endif
#else
    .if \dir == 0
    movdqu xmm0, [r13]
    movdqu xmm1, [r13 + 64]
    movdqu xmm2, [r13 + 256]
    movdqu xmm3, [r13 + 320]
    movdqu [r14], xmm0
    movdqu [r14 + 16], xmm1
    movdqu [r14 + 32], xmm2
    movdqu [r14 + 48], xmm3
    .else
    movdqu xmm0, [r14]
    movdqu xmm1, [r14 + 16]
    movdqu xmm2, [r14 + 32]
    movdqu xmm3, [r14 + 48]
    movdqu [r13], xmm0
    movdqu [r13 + 64], xmm1
    movdqu [r13 + 256], xmm2
    movdqu [r13 + 320], xmm3
    .endif
#endif
.endm

/* a whole GOB: r13 its swizzled bytes, r14 / rcx its linear lines 0 / 4 (lines at + 0, W, 2W, 3W from each) */
#if defined(__AVX2__)
.macro TEX_ROW yb, lr   /* (one line to linear: two 32-byte stores) */
    vmovdqu xmm0, [r13 + \yb]
    vinserti128 ymm0, ymm0, [r13 + \yb + 64], 1
    vmovdqu xmm1, [r13 + \yb + 256]
    vinserti128 ymm1, ymm1, [r13 + \yb + 320], 1
    vmovdqu [\lr], ymm0
    vmovdqu [\lr + 32], ymm1
.endm
.macro TEX_PAIR1 yb, so, lo, ly, ly1   /* (one sector of two lines to swizzled: they are adjacent there) */
    vmovdqu xmm0, [\ly + \lo]
    vinserti128 ymm0, ymm0, [\ly1 + \lo], 1
    vmovdqu [r13 + \yb + \so], ymm0
.endm
.macro TEX_PAIR yb, ly, ly1
    TEX_PAIR1 \yb, 0, 0, \ly, \ly1
    TEX_PAIR1 \yb, 64, 16, \ly, \ly1
    TEX_PAIR1 \yb, 256, 32, \ly, \ly1
    TEX_PAIR1 \yb, 320, 48, \ly, \ly1
.endm
.macro TEX_GOB dir
    .if \dir == 0
    TEX_ROW 0, r14
    TEX_ROW 16, r14+r8
    TEX_ROW 32, r14+r8*2
    TEX_ROW 48, r14+r9
    TEX_ROW 128, rcx
    TEX_ROW 144, rcx+r8
    TEX_ROW 160, rcx+r8*2
    TEX_ROW 176, rcx+r9
    .else
    TEX_PAIR 0, r14, r14+r8
    TEX_PAIR 32, r14+r8*2, r14+r9
    TEX_PAIR 128, rcx, rcx+r8
    TEX_PAIR 160, rcx+r8*2, rcx+r9
    .endif
.endm
#else
.macro TEX_CHUNK dir, c, lb, lo   /* (the GOB's 64 bytes from 64c: one sector of four lines) */
    .if \dir == 0
    movdqu xmm0, [r13 + 64 * \c]
    movdqu xmm1, [r13 + 64 * \c + 16]
    movdqu xmm2, [r13 + 64 * \c + 32]
    movdqu xmm3, [r13 + 64 * \c + 48]
    movdqu [\lb + \lo], xmm0
    movdqu [\lb + r8 + \lo], xmm1
    movdqu [\lb + r8 * 2 + \lo], xmm2
    movdqu [\lb + r9 + \lo], xmm3
    .else
    movdqu xmm0, [\lb + \lo]
    movdqu xmm1, [\lb + r8 + \lo]
    movdqu xmm2, [\lb + r8 * 2 + \lo]
    movdqu xmm3, [\lb + r9 + \lo]
    movdqu [r13 + 64 * \c], xmm0
    movdqu [r13 + 64 * \c + 16], xmm1
    movdqu [r13 + 64 * \c + 32], xmm2
    movdqu [r13 + 64 * \c + 48], xmm3
    .endif
.endm
.macro TEX_GOB dir
    TEX_CHUNK \dir, 0, r14, 0
    TEX_CHUNK \dir, 1, r14, 16
    TEX_CHUNK \dir, 2, rcx, 0
    TEX_CHUNK \dir, 3, rcx, 16
    TEX_CHUNK \dir, 4, r14, 32
    TEX_CHUNK \dir, 5, r14, 48
    TEX_CHUNK \dir, 6, rcx, 32
    TEX_CHUNK \dir, 7, rcx, 48
.endm
#endif

/* eax lines of a GOB row, one at a time from rbx / r11 (a short last row, or the last column's bytes): each line across
   the row's whole GOBs (gobs 1), then its bytes past them (W mod 64: whole sectors, then 8, 4, 2, 1) */
.macro TEX_LINES dir, gobs
1:  lea r13, [rsi + rbx]
    mov r14, r11
    .if \gobs
    mov r15, r8
    shr r15, 6
    jz 3f
2:  TEX_LINE64 \dir
    add r13, r10
    add r14, 64
    dec r15
    jnz 2b
3:
    .endif
    mov ecx, r8d
    and ecx, 63
    jz 9f
    cmp ecx, 16
    jb 5f
    TEX_MV16 \dir, [r13], [r14]
    add r13, 64
    add r14, 16
    sub ecx, 16
    cmp ecx, 16
    jb 5f
    TEX_MV16 \dir, [r13], [r14]
    add r13, 192
    add r14, 16
    sub ecx, 16
    cmp ecx, 16
    jb 5f
    TEX_MV16 \dir, [r13], [r14]
    add r13, 64
    add r14, 16
    sub ecx, 16
5:  test ecx, 8
    jz 6f
    TEX_MVG \dir, [r13], [r14], r15
    add r13, 8
    add r14, 8
6:  test ecx, 4
    jz 7f
    TEX_MVG \dir, [r13], [r14], r15d
    add r13, 4
    add r14, 4
7:  test ecx, 2
    jz 8f
    TEX_MVG \dir, [r13], [r14], r15w
    add r13, 2
    add r14, 2
8:  test ecx, 1
    jz 9f
    TEX_MVG \dir, [r13], [r14], r15b
9:  add rbx, 16          /* (the next line: 16 on, 80 from line 3 to 4. rbx's low 9 bits are the line's: GOBs are 512s) */
    test bl, 0x30
    jnz 4f
    add rbx, 64
4:  add r11, r8
    dec eax
    jnz 1b
.endm

.macro TEX_BODY dir
    mov eax, [rdx]
    imul eax, [rdx + 4]
    mov r8d, eax                 /* (W, suyu's pitch: width * bytes_per_pixel in 32 bits) */
    test eax, eax
    jz .Ltex_done\@
    cmp dword ptr [rdx + 8], 0
    je .Ltex_done\@
    cmp dword ptr [rdx + 12], 0
    je .Ltex_done\@
    lea r9, [r8 + r8 * 2]
    mov ecx, [rdx + 16]
    add ecx, [rdx + 20]
    add ecx, 9
    mov r10d, 1
    shl r10, cl
    xor ebp, ebp
.Ltex_slice\@:
    xor r12d, r12d
.Ltex_row\@:
    /* (the row's offsets as suyu computes them, in 32 bits: offset_z + offset_y, and slice * pitch * height + line * pitch) */
    mov ecx, [rdx + 16]
    mov eax, r12d
    shr eax, cl                  /* (block_y >> block_height) */
    lea r13d, [r8 + 63]
    shr r13d, 6                  /* (gobs_in_x: ceil(W / 64), suyu's stride_alignment 0) */
    mov r14d, ecx
    add ecx, [rdx + 20]
    add ecx, 9
    shl r13d, cl                 /* (block_size) */
    imul eax, r13d
    mov ecx, r14d
    mov r15d, 1
    shl r15d, cl
    dec r15d
    and r15d, r12d
    shl r15d, 9
    add eax, r15d                /* (offset_y) */
    add ecx, 3
    mov r15d, 1
    shl r15d, cl
    dec r15d
    add r15d, [rdx + 8]
    shr r15d, cl
    imul r13d, r15d              /* (slice_size) */
    mov ecx, [rdx + 20]
    mov r15d, ebp
    shr r15d, cl
    imul r13d, r15d
    add eax, r13d
    mov r15d, 1
    shl r15d, cl
    dec r15d
    and r15d, ebp
    lea ecx, [r14 + 9]
    shl r15d, cl
    add eax, r15d                /* (+ offset_z) */
    mov ebx, eax
    mov eax, ebp
    imul eax, [rdx + 8]
    lea eax, [rax + r12 * 8]
    imul eax, r8d
    lea r11, [rdi + rax]
    mov eax, [rdx + 8]
    lea ecx, [r12 * 8]
    sub eax, ecx                 /* (lines left) */
    cmp eax, 8
    jb .Ltex_part\@
    mov r15, r8
    shr r15, 6
    jz .Ltex_tail\@
    lea r13, [rsi + rbx]
    mov r14, r11
.Ltex_gob\@:
    lea rcx, [r14 + r8 * 4]
    TEX_GOB \dir
    add r13, r10
    add r14, 64
    dec r15
    jnz .Ltex_gob\@
    mov rbx, r13
    sub rbx, rsi
    mov r11, r14
.Ltex_tail\@:
    test r8d, 63
    jz .Ltex_next\@
    mov eax, 8
    TEX_LINES \dir, 0
    jmp .Ltex_next\@
.Ltex_part\@:
    TEX_LINES \dir, 1
.Ltex_next\@:
    inc r12d
    lea eax, [r12 * 8]
    cmp eax, [rdx + 8]
    jb .Ltex_row\@
    inc ebp
    cmp ebp, [rdx + 12]
    jb .Ltex_slice\@
.Ltex_done\@:
.endm

/* void lsasm_unswizzle(uint8_t* dst, const uint8_t* src, const LsasmTexShape* shape) */
LSASM_FUNC lsasm_unswizzle
    LSASM_ARGS 3
    LSASM_PUSH rbx
    LSASM_PUSH rbp
    LSASM_PUSH r12
    LSASM_PUSH r13
    LSASM_PUSH r14
    LSASM_PUSH r15
    LSASM_END_PROLOGUE
    TEX_BODY 0
    LSASM_POP r15
    LSASM_POP r14
    LSASM_POP r13
    LSASM_POP r12
    LSASM_POP rbp
    LSASM_POP rbx
    LSASM_RET
LSASM_ENDFUNC lsasm_unswizzle

/* void lsasm_swizzle(uint8_t* dst, const uint8_t* src, const LsasmTexShape* shape) */
LSASM_FUNC lsasm_swizzle
    LSASM_ARGS 3
    LSASM_PUSH rbx
    LSASM_PUSH rbp
    LSASM_PUSH r12
    LSASM_PUSH r13
    LSASM_PUSH r14
    LSASM_PUSH r15
    LSASM_END_PROLOGUE
    xchg rdi, rsi                /* (the body's rdi is the linear side) */
    TEX_BODY 1
    LSASM_POP r15
    LSASM_POP r14
    LSASM_POP r13
    LSASM_POP r12
    LSASM_POP rbp
    LSASM_POP rbx
    LSASM_RET
LSASM_ENDFUNC lsasm_swizzle

/* void lsasm_widen_rows(uint8_t* dst, const uint8_t* src, size_t texels, int from): the vector loops read 4 bytes past
   their last texel, so they stop while texels follow; the rest one at a time, the last without reading past it */
LSASM_FUNC lsasm_widen_rows
    LSASM_ARGS 4
    LSASM_END_PROLOGUE
    test rdx, rdx
    jz .Lwiden_done
    cmp ecx, 6
    je .Lwiden6
    ja .Lwiden12
#if defined(__AVX2__)
    cmp rdx, 10
    jb .Lwiden3_one
    vmovdqa ymm2, [rip + .Lwiden3_shuf]
    vmovdqa ymm3, [rip + .Lwiden3_alpha]
.Lwiden3_ymm:                    /* (8 texels: 12 bytes a lane) */
    vmovdqu xmm0, [rsi]
    vinserti128 ymm0, ymm0, [rsi + 12], 1
    vpshufb ymm0, ymm0, ymm2
    vpor ymm0, ymm0, ymm3
    vmovdqu [rdi], ymm0
    add rsi, 24
    add rdi, 32
    sub rdx, 8
    cmp rdx, 10
    jae .Lwiden3_ymm
#endif
.Lwiden3_one:
    dec rdx
    jz .Lwiden3_last
.Lwiden3_gpr:                    /* (4 bytes read: the next texel's first is the alpha's place) */
    mov eax, [rsi]
    or eax, 0xFF000000
    mov [rdi], eax
    add rsi, 3
    add rdi, 4
    dec rdx
    jnz .Lwiden3_gpr
.Lwiden3_last:
    movzx eax, word ptr [rsi]
    mov [rdi], ax
    movzx eax, byte ptr [rsi + 2]
    or eax, 0xFF00
    mov [rdi + 2], ax
    jmp .Lwiden_done
.Lwiden6:
#if defined(__AVX2__)
    cmp rdx, 5
    jb .Lwiden6_one
    vmovdqa ymm2, [rip + .Lwiden6_shuf]
    vmovdqa ymm3, [rip + .Lwiden6_half]
.Lwiden6_ymm:                    /* (4 texels: 12 bytes a lane) */
    vmovdqu xmm0, [rsi]
    vinserti128 ymm0, ymm0, [rsi + 12], 1
    vpshufb ymm0, ymm0, ymm2
    vpor ymm0, ymm0, ymm3
    vmovdqu [rdi], ymm0
    add rsi, 24
    add rdi, 32
    sub rdx, 4
    cmp rdx, 5
    jae .Lwiden6_ymm
#endif
.Lwiden6_one:
    dec rdx
    jz .Lwiden6_last
    mov r8, 0x3C00000000000000   /* (bytes 6 and 7: half 1.0, 0x3C00; UNORM16 would want 0xFFFF: close enough for alpha) */
.Lwiden6_gpr:
    mov rax, [rsi]
    shl rax, 16
    shr rax, 16
    or rax, r8
    mov [rdi], rax
    add rsi, 6
    add rdi, 8
    dec rdx
    jnz .Lwiden6_gpr
.Lwiden6_last:
    mov eax, [rsi]
    mov [rdi], eax
    movzx eax, word ptr [rsi + 4]
    or eax, 0x3C000000
    mov [rdi + 4], eax
    jmp .Lwiden_done
.Lwiden12:
#if defined(__AVX2__)
    cmp rdx, 3
    jb .Lwiden12_gpr
    vmovdqa ymm3, [rip + .Lwiden12_one]
.Lwiden12_ymm:                   /* (2 texels: one a lane, dword 3 of it 1.0) */
    vmovdqu xmm0, [rsi]
    vinserti128 ymm0, ymm0, [rsi + 12], 1
    vpblendd ymm0, ymm0, ymm3, 0x88
    vmovdqu [rdi], ymm0
    add rsi, 24
    add rdi, 32
    sub rdx, 2
    cmp rdx, 3
    jae .Lwiden12_ymm
#else
    cmp rdx, 2
    jb .Lwiden12_gpr
    movdqa xmm2, [rip + .Lwiden12_mask]
    movdqa xmm3, [rip + .Lwiden12_one]
.Lwiden12_xmm:
    movdqu xmm0, [rsi]
    pand xmm0, xmm2
    por xmm0, xmm3
    movdqu [rdi], xmm0
    add rsi, 12
    add rdi, 16
    dec rdx
    cmp rdx, 2
    jae .Lwiden12_xmm
#endif
.Lwiden12_gpr:                   /* (no byte past the texel read) */
    mov rax, [rsi]
    mov [rdi], rax
    mov eax, [rsi + 8]
    mov [rdi + 8], eax
    mov dword ptr [rdi + 12], 0x3F800000
    add rsi, 12
    add rdi, 16
    dec rdx
    jnz .Lwiden12_gpr
.Lwiden_done:
    LSASM_RET
LSASM_ENDFUNC lsasm_widen_rows

LSASM_RODATA
    .p2align 5
.Lwiden3_shuf:
    .byte 0, 1, 2, 0x80, 3, 4, 5, 0x80, 6, 7, 8, 0x80, 9, 10, 11, 0x80
    .byte 0, 1, 2, 0x80, 3, 4, 5, 0x80, 6, 7, 8, 0x80, 9, 10, 11, 0x80
.Lwiden3_alpha:
    .long 0xFF000000, 0xFF000000, 0xFF000000, 0xFF000000, 0xFF000000, 0xFF000000, 0xFF000000, 0xFF000000
.Lwiden6_shuf:
    .byte 0, 1, 2, 3, 4, 5, 0x80, 0x80, 6, 7, 8, 9, 10, 11, 0x80, 0x80
    .byte 0, 1, 2, 3, 4, 5, 0x80, 0x80, 6, 7, 8, 9, 10, 11, 0x80, 0x80
.Lwiden6_half:
    .long 0, 0x3C000000, 0, 0x3C000000, 0, 0x3C000000, 0, 0x3C000000
.Lwiden12_one:
    .long 0, 0, 0, 0x3F800000, 0, 0, 0, 0x3F800000
.Lwiden12_mask:
    .long -1, -1, -1, 0
