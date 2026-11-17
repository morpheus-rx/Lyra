// (longshot) The Direct3D 12 back end's textures. M1 (docs/d3d12.md, section 10): the render targets that clears and presents
// use, one D3D12 texture for each NVN texture description at an address, made cleared to 0 as the Vulkan back end's start; and
// the CPU's texel copies (ReadTexels, WriteTexels), which read and write the texture's storage in guest memory as the Vulkan
// back end does (gpu/vk/vk_texture.cpp texture_read_texels). Sampling, uploads and views come with draws (M2).
#include "d3d_internal.h"

#include <algorithm>
#include <unordered_map>

namespace d3d {

// The DXGI format a render target of an NVN format has; UNKNOWN for formats with none here yet
DXGI_FORMAT dxgi_format(int f, bool* depth, bool* stencil) {
    *depth = *stencil = false;
    switch (f) {
    case NVN_FORMAT_R8: return DXGI_FORMAT_R8_UNORM;
    case NVN_FORMAT_R8SN: return DXGI_FORMAT_R8_SNORM;
    case NVN_FORMAT_R8UI: return DXGI_FORMAT_R8_UINT;
    case NVN_FORMAT_R16F: return DXGI_FORMAT_R16_FLOAT;
    case NVN_FORMAT_R16: return DXGI_FORMAT_R16_UNORM;
    case NVN_FORMAT_R16UI: return DXGI_FORMAT_R16_UINT;
    case NVN_FORMAT_R32F: return DXGI_FORMAT_R32_FLOAT;
    case NVN_FORMAT_R32UI: return DXGI_FORMAT_R32_UINT;
    case NVN_FORMAT_R32I: return DXGI_FORMAT_R32_SINT;
    case NVN_FORMAT_RG8: return DXGI_FORMAT_R8G8_UNORM;
    case NVN_FORMAT_RG16F: return DXGI_FORMAT_R16G16_FLOAT;
    case NVN_FORMAT_RG16: return DXGI_FORMAT_R16G16_UNORM;
    case NVN_FORMAT_RG16UI: return DXGI_FORMAT_R16G16_UINT;
    case NVN_FORMAT_RG32F: return DXGI_FORMAT_R32G32_FLOAT;
    case NVN_FORMAT_RG32UI: return DXGI_FORMAT_R32G32_UINT;
    case NVN_FORMAT_RGBA8: case NVN_FORMAT_RGBX8: return DXGI_FORMAT_R8G8B8A8_UNORM;
    case NVN_FORMAT_RGBA8_SRGB: case NVN_FORMAT_RGBX8_SRGB: return DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
    case NVN_FORMAT_RGBA8UI: return DXGI_FORMAT_R8G8B8A8_UINT;
    case NVN_FORMAT_RGBA16F: case NVN_FORMAT_RGBX16F: return DXGI_FORMAT_R16G16B16A16_FLOAT;
    case NVN_FORMAT_RGBA16: return DXGI_FORMAT_R16G16B16A16_UNORM;
    case NVN_FORMAT_RGBA16UI: return DXGI_FORMAT_R16G16B16A16_UINT;
    case NVN_FORMAT_RGBA32F: return DXGI_FORMAT_R32G32B32A32_FLOAT;
    case NVN_FORMAT_RGBA32UI: return DXGI_FORMAT_R32G32B32A32_UINT;
    case NVN_FORMAT_RGB10A2: return DXGI_FORMAT_R10G10B10A2_UNORM;
    case NVN_FORMAT_R11G11B10F: return DXGI_FORMAT_R11G11B10_FLOAT;
    case NVN_FORMAT_BGRA8: case NVN_FORMAT_BGRX8: return DXGI_FORMAT_B8G8R8A8_UNORM;
    case NVN_FORMAT_BGRA8_SRGB: return DXGI_FORMAT_B8G8R8A8_UNORM_SRGB;
    case NVN_FORMAT_BGR565: return DXGI_FORMAT_B5G6R5_UNORM;
    case NVN_FORMAT_BGR5A1: return DXGI_FORMAT_B5G5R5A1_UNORM;
    case NVN_FORMAT_DEPTH16: *depth = true; return DXGI_FORMAT_D16_UNORM;
    case NVN_FORMAT_DEPTH24: *depth = true; return DXGI_FORMAT_D24_UNORM_S8_UINT;   // (no D24X8 in DXGI)
    case NVN_FORMAT_DEPTH32F: *depth = true; return DXGI_FORMAT_D32_FLOAT;
    case NVN_FORMAT_DEPTH24_STENCIL8: *depth = *stencil = true; return DXGI_FORMAT_D24_UNORM_S8_UINT;
    case NVN_FORMAT_DEPTH32F_STENCIL8: *depth = *stencil = true; return DXGI_FORMAT_D32_FLOAT_S8X24_UINT;
    case NVN_FORMAT_STENCIL8: *depth = *stencil = true; return DXGI_FORMAT_D24_UNORM_S8_UINT;   // (no stencil-only format)
    default: return DXGI_FORMAT_UNKNOWN;
    }
}

uint32_t format_bytes(DXGI_FORMAT f) {
    switch (f) {
    case DXGI_FORMAT_R8G8B8A8_UNORM: case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB: case DXGI_FORMAT_B8G8R8A8_UNORM:
    case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB: case DXGI_FORMAT_R10G10B10A2_UNORM: return 4;
    case DXGI_FORMAT_R16G16B16A16_FLOAT: return 8;
    default: return 0;
    }
}

namespace {
std::unordered_map<uint64_t, std::vector<std::unique_ptr<Target>>> targets;   // (by storage address)
size_t n_targets;
uint64_t use_count;

bool same(const nvn_texdesc& a, const nvn_texdesc& b) {
    return a.target == b.target && a.format == b.format && a.width == b.width && a.height == b.height && a.depth == b.depth &&
           std::max(a.samples, 1) == std::max(b.samples, 1);
}
}  // namespace

size_t target_count() { return n_targets; }

void target_state(Target* t, D3D12_RESOURCE_STATES to) {
    if (!t || t->state == to) return;
    ID3D12GraphicsCommandList* c = cmd();
    if (!c) return;
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = t->res.get();
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = t->state;
    b.Transition.StateAfter = to;
    c->ResourceBarrier(1, &b);
    t->state = to;
}

Target* target_for(const nvn_tex* t) {
    if (!t || !t->gpu || !t->d.width || !t->d.height) return nullptr;
    auto& at = targets[t->gpu];
    for (auto& x : at)
        if (same(x->d, t->d)) {
            x->used = ++use_count;
            return x.get();
        }
    bool depth = false, stencil = false;
    const DXGI_FORMAT format = dxgi_format(t->d.format, &depth, &stencil);
    const int target = t->d.target;
    const bool flat = target == NVN_TEXTURE_TARGET_2D || target == NVN_TEXTURE_TARGET_RECTANGLE ||
                      target == NVN_TEXTURE_TARGET_2D_ARRAY || target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE ||
                      target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY;
    if (format == DXGI_FORMAT_UNKNOWN || !flat || dev.lost) {
        static int logged;
        if (logged++ < 32)
            logf("d3d12: no render target for NVN format %#x, target %d (%ux%u): its clears and presents are left out",
                 t->d.format, target, t->d.width, t->d.height);
        return nullptr;
    }
    auto x = std::make_unique<Target>();
    x->gpu = t->gpu;
    x->d = t->d;
    x->format = format;
    x->depth = depth;
    x->stencil = stencil;
    D3D12_RESOURCE_DESC rd{};
    rd.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    rd.Width = t->d.width;
    rd.Height = t->d.height;
    const bool array = target == NVN_TEXTURE_TARGET_2D_ARRAY || target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY;
    rd.DepthOrArraySize = (UINT16)(array ? std::max(1u, std::min(t->d.depth, 2048u)) : 1);
    rd.MipLevels = 1;   // (the first level: what clears and presents use in M1)
    rd.Format = format;
    rd.SampleDesc.Count = (UINT)std::max(t->d.samples, 1);
    rd.Flags = depth ? D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL : D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
    D3D12_HEAP_PROPERTIES hp{};
    hp.Type = D3D12_HEAP_TYPE_DEFAULT;
    D3D12_CLEAR_VALUE cv{};
    cv.Format = format;
    x->state = depth ? D3D12_RESOURCE_STATE_DEPTH_WRITE : D3D12_RESOURCE_STATE_RENDER_TARGET;
    if (!device_ok(dev.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, x->state, &cv, IID_PPV_ARGS(x->res.put())),
                   "CreateCommittedResource (a render target)"))
        return nullptr;
    ID3D12GraphicsCommandList* c = cmd();
    if (depth) {
        if (!dsv_heap.alloc(&x->view)) return nullptr;
        dev.dev->CreateDepthStencilView(x->res.get(), nullptr, x->view);
        if (c)
            c->ClearDepthStencilView(x->view, (D3D12_CLEAR_FLAGS)(D3D12_CLEAR_FLAG_DEPTH | (stencil ? D3D12_CLEAR_FLAG_STENCIL : 0)),
                                     0.0f, 0, 0, nullptr);
    } else {
        if (!rtv_heap.alloc(&x->view)) return nullptr;
        dev.dev->CreateRenderTargetView(x->res.get(), nullptr, x->view);
        const float zero[4] = {0, 0, 0, 0};
        if (c) c->ClearRenderTargetView(x->view, zero, 0, nullptr);
    }
    x->used = ++use_count;
    n_targets++;
    at.push_back(std::move(x));
    return at.back().get();
}

// ReadTexels / WriteTexels: the CPU's copy of a region of a texture's storage in guest memory (block linear: the Switch 2's
// GOB swizzle; or pitch linear). As gpu/vk/vk_texture.cpp texture_read_texels, with the host's layout functions.
void texels(const nvn_tex* t, unsigned level, unsigned layer0, const NVNcopyRegion* r, uint8_t* data, uint64_t row,
            uint64_t img, bool write) {
    if (!t || !t->gpu || !r || !data) return;
    int bw = 1, bh = 1;
    const int bpb = host->fmt_bpb(t->d.format, &bw, &bh);
    if (bpb <= 0 || bw <= 0 || bh <= 0) return;
    const nvn_texdesc& d = t->d;
    const uint32_t lw = (std::max(1u, d.width >> level) + bw - 1) / bw;
    const uint32_t lh = d.target == NVN_TEXTURE_TARGET_1D || d.target == NVN_TEXTURE_TARGET_1D_ARRAY
                            ? 1
                            : (std::max(1u, d.height >> level) + bh - 1) / bh;
    const bool vol = d.target == NVN_TEXTURE_TARGET_3D;
    const uint64_t base = t->gpu + host->tex_level_offset(&d, level);
    unsigned th = 0, td = 0;
    host->tex_level_tiles(&d, level, &th, &td);
    const uint32_t x0 = (uint32_t)std::max(0, r->xoffset) / bw, y0 = (uint32_t)std::max(0, r->yoffset) / bh;
    const uint32_t w = (uint32_t)(std::max(0, r->width) + bw - 1) / bw, h = (uint32_t)(std::max(0, r->height) + bh - 1) / bh;
    const uint32_t z0 = (uint32_t)std::max(0, r->zoffset), dd = (uint32_t)std::max(1, r->depth);
    const uint64_t pitch = row ? row : (uint64_t)w * bpb, image = img ? img : pitch * h;
    const bool linear = nvn_tex_is_linear(&d);
    const uint32_t stride = linear ? (d.stride ? d.stride : host->tex_linear_stride(&d)) : 0;
    const uint64_t gobs_x = ((uint64_t)lw * bpb + 63) >> 6;
    const uint64_t rows_y = (lh + (8u << th) - 1) >> (3 + th);
    const uint64_t block = 512ull << (th + td);
    for (uint32_t k = 0; k < dd; k++) {
        const uint32_t z = vol ? z0 + k : 0;
        const uint64_t layer_base = base + (vol ? 0 : (uint64_t)(layer0 + z0 + k) * t->L.layer_size);
        for (uint32_t y = 0; y < h && y0 + y < lh; y++) {
            uint8_t* line = data + k * image + y * pitch;
            const uint32_t yy = y0 + y;
            for (uint32_t xb = 0; xb < (uint64_t)w * bpb;) {
                const uint32_t xbyte = x0 * bpb + xb;
                uint64_t off;
                uint32_t run;
                if (linear) {
                    off = (uint64_t)yy * stride + xbyte;
                    run = w * bpb - xb;
                } else {   // (16 bytes of a GOB row are contiguous)
                    const uint64_t gob = ((xbyte & 63) >> 5) << 8 | ((yy & 7) >> 2) << 7 | ((xbyte & 31) >> 4) << 6 |
                                         ((yy >> 1) & 1) << 5 | (yy & 1) << 4 | (xbyte & 15);
                    off = (uint64_t)(z >> td) * gobs_x * rows_y * block + (uint64_t)(yy >> (3 + th)) * gobs_x * block +
                          (uint64_t)(xbyte >> 6) * block + ((uint64_t)(z & ((1u << td) - 1)) << (9 + th)) +
                          ((uint64_t)((yy >> 3) & ((1u << th) - 1)) << 9) + gob;
                    run = std::min<uint32_t>(16 - (xbyte & 15), w * bpb - xb);
                }
                if (write) host->gpu_write(layer_base + off, line + xb, run);
                else host->gpu_read(layer_base + off, line + xb, run);
                xb += run;
            }
        }
    }
}

}  // namespace d3d
