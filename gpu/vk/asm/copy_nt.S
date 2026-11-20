/* The capture's non-temporal copy (gpu/vk/asm/copy_nt.h; RX_VK_CAPTURE_NT=1, gpu/vk/vk_memory.cpp guarded_copy). A
   capture's buffer comes from a pool that cycles through some thirty buffers: memory last written several frames ago, in
   no cache by now, read next by the GPU. A fault on the source unwinds through the SEH data to guarded_copy's __except.
   tests/test_capture_copy_nt.py */
#include "../../asm/copy.h"

/* void* lsasm_copy_nt(void* dst, const void* src, size_t n): under 256 bytes a plain copy; else gpu/asm/copy.h's
   COPY_NT (the head plain, dst's whole 64-byte lines streamed, an sfence, the tail plain). dst returned */
LSASM_FUNC lsasm_copy_nt
    LSASM_ARGS 3
    LSASM_END_PROLOGUE
    mov rax, rdi
    cmp rdx, 256
    jb .Lnt_small
    COPY_NT .Lnt_done
.Lnt_small:
    COPY_LE256 rdx, .Lnt_done
.Lnt_done:
    LSASM_RET
LSASM_ENDFUNC lsasm_copy_nt
