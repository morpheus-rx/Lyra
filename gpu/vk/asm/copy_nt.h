/* The capture's non-temporal copy, in the Vulkan back end (gpu/vk/asm/copy_nt.S; tests/test_capture_copy_nt.py). C and C++ */
#ifndef LSASM_COPY_NT_H
#define LSASM_COPY_NT_H
#include <stddef.h>
#include "../../asm/lsasm.h"

#ifdef __cplusplus
extern "C" {
#endif
/* memcpy's bytes with streaming stores for dst's whole 64-byte lines (plain under 256 bytes), fenced before it returns:
   no overlap, any size and alignment; dst returned */
LSASM_ABI void* lsasm_copy_nt(void* dst, const void* src, size_t n);
#ifdef __cplusplus
}
#endif
#endif
