/* The CPU texture uploads' kernels (texture.S; tests/test_asm_texture.py): suyu's block-linear unswizzle and swizzle
   (video_core/textures/decoders.cpp, with the Switch 2 GOB swizzle) and the widening of 3-, 6- and 12-byte texels
   (gpu/vk/vk_texture.cpp). C and C++ */
#ifndef LSASM_TEXTURE_H
#define LSASM_TEXTURE_H
#include <stddef.h>
#include <stdint.h>
#include "../../asm/lsasm.h"

#ifdef __cplusplus
extern "C" {
#endif
/* A block-linear surface, as suyu's UnswizzleTexture takes it with stride_alignment 0: a row of GOBs is
   ceil(width * bytes_per_block / 64) of them, as on the hardware (suyu's 1 is a log2, 2 blocks) */
typedef struct LsasmTexShape {
    uint32_t bytes_per_block;
    uint32_t width, height, depth;      /* blocks */
    uint32_t block_height, block_depth; /* log2 GOBs */
} LsasmTexShape;
/* Tegra::Texture::UnswizzleTexture(dst, src, ..., 0): dst gets the dense rows (width * bytes_per_block bytes each),
   src is read exactly where suyu reads it */
LSASM_ABI void lsasm_unswizzle(uint8_t* dst, const uint8_t* src, const LsasmTexShape* shape);
/* Tegra::Texture::SwizzleTexture(dst, src, ..., 0): only the texels' bytes of dst are written, its padding kept */
LSASM_ABI void lsasm_swizzle(uint8_t* dst, const uint8_t* src, const LsasmTexShape* shape);
/* texels of from = 3, 6 or 12 bytes made 4, 8 or 16 with alpha 0xFF, half 1.0 or float 1.0 after them */
LSASM_ABI void lsasm_widen_rows(uint8_t* dst, const uint8_t* src, size_t texels, int from);
#ifdef __cplusplus
}
#endif
#endif
