/* The small pools' capture ranges, built in one pass, in the Vulkan back end (gpu/vk/asm/memory.S;
   tests/test_asm_memory.py). C and C++ */
#ifndef LSASM_MEMORY_H
#define LSASM_MEMORY_H
#include <stdint.h>
#include "../../asm/lsasm.h"

#ifdef __cplusplus
extern "C" {
#endif
/* The host's pools ({start, size}, n of them) of 1 to max bytes starting below 2^40, rounded outwards to whole pages and
   merged where they overlap or touch, into out (room for n): their count. -1 when a kept pool starts below the range it
   would join (the list is not in address order) or a rounded end wraps: out undefined then, and the caller sorts */
LSASM_ABI int64_t lsasm_pool_ranges(const uint64_t (*list)[2], uint64_t n, uint64_t max, uint64_t (*out)[2]);
#ifdef __cplusplus
}
#endif
#endif
