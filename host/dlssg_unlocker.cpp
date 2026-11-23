// Experimental standalone Linux NGX companion. Never edits the provider on disk.
// Longshot auto-loads it for an experimental build; manual runs can use
// LONGSHOT_DLSSG_UNLOCK=1 and LD_PRELOAD=... .
#include "../gpu/vk/gpu_arch.h"
#include <vulkan/vulkan.h>
#include <dlfcn.h>
#include <link.h>
#include <sys/mman.h>
#include <unistd.h>

#include <array>
#include <atomic>
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <vector>

#ifdef DLSSG_DEBUG_MARKER
extern "C" __attribute__((noinline)) void longshot_dlssg_debug_provider(void* base) {
    asm volatile("" : : "r"(base) : "memory");
}
#endif

namespace {
constexpr std::array<unsigned char, 32> kProviderSha256{
    0x57,0x48,0x39,0xca,0xe0,0x1c,0x83,0x5d,0xe4,0xd5,0x84,0x5c,0x36,0xca,0x9c,0xf7,
    0x53,0x61,0xf8,0x16,0x0b,0xd5,0x23,0x97,0x14,0x2c,0x36,0xa2,0x4e,0x29,0xe6,0xf7};
constexpr std::array<unsigned char, 20> kBuildId{
    0xa1,0xb3,0x20,0xaa,0x77,0x8a,0xaf,0xdd,0x79,0x00,
    0x2b,0xfb,0x2f,0x1f,0x0f,0x76,0xa8,0xa9,0x55,0xe1};
constexpr size_t kMaxFatbin = 64u * 1024u * 1024u;
std::atomic<bool> selected_rtx30{false};
bool enabled() { return selected_rtx30.load(std::memory_order_relaxed); }

uint16_t u16(const uint8_t* p) { uint16_t v; std::memcpy(&v, p, sizeof v); return v; }
uint32_t u32(const uint8_t* p) { uint32_t v; std::memcpy(&v, p, sizeof v); return v; }
uint64_t u64(const uint8_t* p) { uint64_t v; std::memcpy(&v, p, sizeof v); return v; }
void put32(uint8_t* p, uint32_t v) { std::memcpy(p, &v, sizeof v); }
void put64(uint8_t* p, uint64_t v) { std::memcpy(p, &v, sizeof v); }

// Small SHA-256 implementation for the pinned provider check; no system crypto package is needed.
constexpr std::array<uint32_t, 64> kSha256Round{
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};

uint32_t rotr(uint32_t x, unsigned n) { return (x >> n) | (x << (32 - n)); }

struct Sha256 {
    std::array<uint32_t, 8> h{0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
                              0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    std::array<uint8_t, 64> block{};
    uint64_t bytes = 0;
    size_t used = 0;

    void compress() {
        uint32_t w[64];
        for (unsigned i = 0; i < 16; ++i)
            w[i] = uint32_t(block[4*i]) << 24 | uint32_t(block[4*i+1]) << 16 |
                   uint32_t(block[4*i+2]) << 8 | block[4*i+3];
        for (unsigned i = 16; i < 64; ++i) {
            uint32_t a = w[i-15], b = w[i-2];
            w[i] = w[i-16] + (rotr(a,7) ^ rotr(a,18) ^ (a >> 3)) +
                   w[i-7] + (rotr(b,17) ^ rotr(b,19) ^ (b >> 10));
        }
        auto a=h[0], b=h[1], c=h[2], d=h[3], e=h[4], f=h[5], g=h[6], z=h[7];
        for (unsigned i = 0; i < 64; ++i) {
            uint32_t t1 = z + (rotr(e,6) ^ rotr(e,11) ^ rotr(e,25)) +
                          ((e & f) ^ (~e & g)) + kSha256Round[i] + w[i];
            uint32_t t2 = (rotr(a,2) ^ rotr(a,13) ^ rotr(a,22)) +
                          ((a & b) ^ (a & c) ^ (b & c));
            z=g; g=f; f=e; e=d+t1; d=c; c=b; b=a; a=t1+t2;
        }
        h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d;
        h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=z;
    }

    void update(const void* data, size_t length) {
        const auto* p = static_cast<const uint8_t*>(data);
        bytes += length;
        while (length) {
            size_t take = std::min(length, block.size() - used);
            std::memcpy(block.data() + used, p, take);
            p += take; length -= take; used += take;
            if (used == block.size()) { compress(); used = 0; }
        }
    }

    std::array<unsigned char, 32> finish() {
        const uint64_t bits = bytes * 8;
        const uint8_t one = 0x80, zero = 0;
        update(&one, 1);
        while (used != 56) update(&zero, 1);
        uint8_t length[8];
        for (unsigned i = 0; i < 8; ++i) length[7-i] = static_cast<uint8_t>(bits >> (8*i));
        update(length, 8);
        std::array<unsigned char, 32> result{};
        for (unsigned i = 0; i < 8; ++i)
            for (unsigned j = 0; j < 4; ++j)
                result[4*i+j] = static_cast<unsigned char>(h[i] >> (24-8*j));
        return result;
    }
};

bool known_provider(const char* path) {
    if (!path || !*path) return false;
    std::ifstream file(path, std::ios::binary);
    if (!file) return false;
    Sha256 digest;
    std::array<char, 65536> block{};
    while (file) {
        file.read(block.data(), block.size());
        auto count = file.gcount();
        if (count > 0) digest.update(block.data(), static_cast<size_t>(count));
    }
    bool okay = file.eof();
    auto hash = digest.finish();
    if (okay && hash == kProviderSha256) return true;
    if (!std::strstr(path, "/proc/self/fd/")) return false;
    file.clear(); file.seekg(0, std::ios::end);
    auto length = file.tellg();
    if (length < 0 || length > 16 * 1024 * 1024) return false;
    file.seekg(0);
    std::vector<unsigned char> image(static_cast<size_t>(length));
    if (!file.read(reinterpret_cast<char*>(image.data()), length)) return false;
    // NGX's secure loader rewrites its temporary ELF, so its whole-file hash
    // differs. Require the source build ID and the audited instruction shapes.
    return std::search(image.begin(), image.end(), kBuildId.begin(), kBuildId.end()) != image.end();
}

bool replace_byte(uint8_t* byte, uint8_t expected, uint8_t replacement) {
    if (!byte || *byte != expected) return false;
    const auto page_size = static_cast<uintptr_t>(sysconf(_SC_PAGESIZE));
    if (!page_size || (page_size & (page_size - 1))) return false;
    void* page = reinterpret_cast<void*>(reinterpret_cast<uintptr_t>(byte) & ~(page_size - 1));
    if (mprotect(page, page_size, PROT_READ | PROT_WRITE | PROT_EXEC)) return false;
    *byte = replacement;
    __builtin___clear_cache(reinterpret_cast<char*>(byte), reinterpret_cast<char*>(byte + 1));
    return mprotect(page, page_size, PROT_READ | PROT_EXEC) == 0;
}

bool replace_instruction(uint8_t* address, const std::array<uint8_t, 6>& expected,
                         const std::array<uint8_t, 6>& replacement) {
    if (!address || std::memcmp(address, expected.data(), expected.size())) return false;
    const auto page_size = static_cast<uintptr_t>(sysconf(_SC_PAGESIZE));
    if (!page_size || (page_size & (page_size - 1))) return false;
    const auto start = reinterpret_cast<uintptr_t>(address);
    if ((start & (page_size - 1)) + expected.size() > page_size) return false;
    void* page = reinterpret_cast<void*>(start & ~(page_size - 1));
    if (mprotect(page, page_size, PROT_READ | PROT_WRITE | PROT_EXEC)) return false;
    std::memcpy(address, replacement.data(), replacement.size());
    __builtin___clear_cache(reinterpret_cast<char*>(address), reinterpret_cast<char*>(address + replacement.size()));
    return mprotect(page, page_size, PROT_READ | PROT_EXEC) == 0;
}

void inspect_provider(void* handle, const char* path) {
    if (!enabled() || !handle) return;
    if (!known_provider(path)) {
        static std::atomic_flag said = ATOMIC_FLAG_INIT;
        if (path && std::strstr(path, "nvidia-ngx-dlss") && !std::strstr(path, "nvidia-ngx-dlssg") &&
            !said.test_and_set(std::memory_order_relaxed)) {
            std::fprintf(stderr, "dlssg-unlocker: not applied: unknown provider, %s\n", path);
        }
        return;
    }
    auto* arch = static_cast<uint8_t*>(dlsym(handle, "NVSDK_NGX_GetGPUArchitecture"));
    auto* req = static_cast<uint8_t*>(dlsym(handle, "NVSDK_NGX_VULKAN_GetFeatureRequirements"));
    if (!arch || !req || arch[0] != 0xb8 || arch[1] != 0x90 || arch[2] != 0x01 || arch[5] != 0xc3) {
        std::fprintf(stderr, "dlssg-unlocker: not applied: the architecture check moved\n");
        return;
    }
    uint8_t* minimum = nullptr;
    for (size_t i = 0; i + 16 < 64; ++i)
        if (req[i] == 0xc7 && req[i + 1] == 0x44 && req[i + 2] == 0x24 && req[i + 4] == 0x0b &&
            req[i + 8] == 0xc7 && req[i + 9] == 0x44 && req[i + 10] == 0x24 && req[i + 12] == 0x90 && req[i + 13] == 0x01) {
            if (minimum) return;
            minimum = req + i + 12;
        }
    if (!minimum) {
        std::fprintf(stderr, "dlssg-unlocker: not applied: the feature requirement moved\n");
        return;
    }
    if (replace_byte(arch + 1, 0x90, 0x70) && replace_byte(minimum, 0x90, 0x70)) {
        std::fprintf(stderr, "dlssg-unlocker: prepared local provider image\n");
#ifdef DLSSG_DEBUG_MARKER
        longshot_dlssg_debug_provider(arch - 0x11680);
#endif
        const char* mfg = std::getenv("LONGSHOT_DLSSG_MFG_PROBE");
        if (mfg && !std::strcmp(mfg, "1")) {
            // Exact 310.9.16 Linux policy: max=1 after the architecture scan.
            auto* direct_maximum = arch + (0x12c2b - 0x11680);
            auto* scanned_maximum = arch + (0x12d13 - 0x11680);
            auto* single_frame_branch = arch + (0x7d15e - 0x11680);
            const auto shape = [](const uint8_t* instruction) {
                return instruction[0] == 0xbb && instruction[1] == 1 && instruction[2] == 0 &&
                    instruction[3] == 0 && instruction[4] == 0;
            };
            constexpr std::array<uint8_t, 6> single_frame_only{0x0f, 0x85, 0xc4, 0, 0, 0};
            constexpr std::array<uint8_t, 6> multi_frame_path{0xe9, 0xc5, 0, 0, 0, 0x90};
            if (!shape(direct_maximum) || !shape(scanned_maximum) ||
                std::memcmp(single_frame_branch, single_frame_only.data(), single_frame_only.size())) {
                std::fprintf(stderr, "dlssg-unlocker: multi-frame policy not applied: the policy moved\n");
            } else if (replace_byte(direct_maximum + 1, 1, 5) && replace_byte(scanned_maximum + 1, 1, 5) &&
                       replace_instruction(single_frame_branch, single_frame_only, multi_frame_path)) {
                std::fprintf(stderr, "dlssg-unlocker: experimental multi-frame policy prepared\n");
            } else {
                std::fprintf(stderr, "dlssg-unlocker: multi-frame policy not applied: the patch failed\n");
            }
        }
    } else {
        std::fprintf(stderr, "dlssg-unlocker: not applied: the in-memory patch failed\n");
    }
}

bool decompress(const uint8_t* source, size_t compressed, std::vector<uint8_t>& output, size_t raw_size) {
    if (!source || !compressed || !raw_size || raw_size > kMaxFatbin) return false;
    output.clear(); output.reserve(raw_size);
    size_t in = 0;
    while (in < compressed) {
        uint8_t token = source[in++];
        size_t literals = token >> 4;
        if (literals == 15) {
            uint8_t extension;
            do {
                if (in == compressed) return false;
                extension = source[in++];
                if (extension > raw_size || literals > raw_size - extension) return false;
                literals += extension;
            } while (extension == 255);
        }
        if (literals > compressed - in || literals > raw_size - output.size()) return false;
        output.insert(output.end(), source + in, source + in + literals); in += literals;
        if (in == compressed) break;
        if (compressed - in < 2) return false;
        size_t back = static_cast<size_t>(source[in]) | (static_cast<size_t>(source[in + 1]) << 8); in += 2;
        if (!back || back > output.size()) return false;
        size_t match = 4 + (token & 15);
        if ((token & 15) == 15) {
            uint8_t extension;
            do {
                if (in == compressed) return false;
                extension = source[in++];
                if (extension > raw_size || match > raw_size - extension) return false;
                match += extension;
            } while (extension == 255);
        }
        if (match > raw_size - output.size()) return false;
        while (match--) output.push_back(output[output.size() - back]);
    }
    return in == compressed && output.size() == raw_size;
}

bool retarget(const void* data, size_t size, std::vector<uint8_t>& output) {
    if (!data || size < 80 || size > kMaxFatbin) return false;
    auto* source = static_cast<const uint8_t*>(data);
    if (u32(source) != 0xba55ed50) return false;
    const size_t outer = u16(source + 6);
    if (outer < 16 || outer > size || u64(source + 8) != size - outer) return false;
    size_t cursor = outer, entry = 0, image_header = 0, padded = 0, raw_size = 0, compressed = 0;
    uint64_t flags = 0;
    unsigned matches = 0;
    while (cursor + 64 <= size) {
        const size_t header = u32(source + cursor + 4);
        const uint64_t payload = u64(source + cursor + 8);
        if (header < 64 || header > size - cursor || payload > size - cursor - header) return false;
        if (u16(source + cursor) == 1 && u32(source + cursor + 28) == 89) {
            ++matches; entry = cursor; image_header = header; padded = static_cast<size_t>(payload);
            compressed = u32(source + cursor + 16); flags = u64(source + cursor + 40);
            raw_size = (flags & 0x2000) ? static_cast<size_t>(u64(source + cursor + 56))
                : compressed && compressed <= padded ? compressed : padded;
        }
        cursor += header + static_cast<size_t>(payload);
    }
    if (cursor != size || matches != 1 || !raw_size || raw_size > kMaxFatbin) return false;
    const uint8_t* payload = source + entry + image_header;
    std::vector<uint8_t> ptx;
    if (flags & 0x2000) {
        if (!compressed || compressed > padded || !decompress(payload, compressed, ptx, raw_size)) return false;
    } else ptx.assign(payload, payload + raw_size);
    static constexpr char from[] = ".target sm_89";
    static constexpr char to[] = ".target sm_86";
    auto* begin = ptx.data();
    auto* found = std::search(begin, begin + ptx.size(), from, from + sizeof(from) - 1);
    if (found == begin + ptx.size() || std::search(found + 1, begin + ptx.size(), from, from + sizeof(from) - 1) != begin + ptx.size()) return false;
    for (const char* unsupported : {".e4m3", ".e5m2", "wgmma.", "tcgen05.", "mma.sp::ordered_metadata", "sm_90", "sm_120"}) {
        size_t length = std::strlen(unsupported);
        if (std::search(begin, begin + ptx.size(), unsupported, unsupported + length) != begin + ptx.size()) return false;
    }
    std::memcpy(found, to, sizeof(to) - 1);
    const size_t aligned = (ptx.size() + 7) & ~size_t{7};
    if (outer > kMaxFatbin - image_header || aligned > kMaxFatbin - outer - image_header) return false;
    output.assign(source, source + outer);
    output.insert(output.end(), source + entry, source + entry + image_header);
    output.insert(output.end(), ptx.begin(), ptx.end());
    output.resize(outer + image_header + aligned);
    put64(output.data() + 8, image_header + aligned);
    auto* out_entry = output.data() + outer;
    put64(out_entry + 8, aligned);
    put32(out_entry + 16, 0);
    put32(out_entry + 28, 86);
    put64(out_entry + 40, flags & ~uint64_t{0x2000});
    put64(out_entry + 56, 0);
    return true;
}

PFN_vkGetDeviceProcAddr real_device_proc() {
    static auto real = [] {
        auto symbol = dlsym(RTLD_NEXT, "vkGetDeviceProcAddr");
        if (!symbol) {
            void* loader = dlopen("libvulkan.so.1", RTLD_NOW | RTLD_LOCAL);
            if (loader) symbol = dlsym(loader, "vkGetDeviceProcAddr");
        }
        return reinterpret_cast<PFN_vkGetDeviceProcAddr>(symbol);
    }();
    return real;
}

using CreateModule = PFN_vkCreateCuModuleNVX;
VkResult VKAPI_CALL create_module(VkDevice device, const VkCuModuleCreateInfoNVX* info,
                                  const VkAllocationCallbacks* allocator, VkCuModuleNVX* module) {
    auto real = real_device_proc();
    auto original_create = reinterpret_cast<CreateModule>(real ? real(device, "vkCreateCuModuleNVX") : nullptr);
    if (!original_create) return VK_ERROR_EXTENSION_NOT_PRESENT;
    VkResult result = original_create(device, info, allocator, module);
    if (!enabled() || result != VK_ERROR_INITIALIZATION_FAILED || !info) return result;
    std::vector<uint8_t> replacement;
    if (!retarget(info->pData, info->dataSize, replacement)) {
        std::fprintf(stderr, "dlssg-unlocker: PTX retarget not applied\n");
        return result;
    }
    auto revised = *info;
    revised.pData = replacement.data(); revised.dataSize = replacement.size();
    result = original_create(device, &revised, allocator, module);
    std::fprintf(stderr, "dlssg-unlocker: retargeted local module, Vulkan result %d\n", result);
    return result;
}
} // namespace

extern "C" void* dlopen(const char* path, int flags) {
    using Fn = void* (*)(const char*, int);
    static auto real = reinterpret_cast<Fn>(dlsym(RTLD_NEXT, "dlopen"));
    void* handle = real(path, flags);
    inspect_provider(handle, path);
    return handle;
}

extern "C" void* dlmopen(Lmid_t id, const char* path, int flags) {
    using Fn = void* (*)(Lmid_t, const char*, int);
    static auto real = reinterpret_cast<Fn>(dlsym(RTLD_NEXT, "dlmopen"));
    void* handle = real(id, path, flags);
    inspect_provider(handle, path);
    return handle;
}

extern "C" PFN_vkVoidFunction VKAPI_CALL longshot_dlssg_vkGetDeviceProcAddr(VkDevice device, const char* name) {
    auto real = real_device_proc();
    auto function = real ? real(device, name) : nullptr;
    if (enabled() && name && !std::strcmp(name, "vkCreateCuModuleNVX") && function) {
        return reinterpret_cast<PFN_vkVoidFunction>(create_module);
    }
    return function;
}

extern "C" PFN_vkGetDeviceProcAddr longshot_dlssg_select_gpu(uint32_t vendor, uint32_t device, const char* name) {
    // Ampere PCI ranges also include workstation cards such as the RTX A6000.
    const bool rtx30 = mkwvk::classify_gpu_arch(vendor, device, name) == mkwvk::GpuArch::NvidiaAmpere &&
                       name && std::strstr(name, "GeForce RTX 30");
    selected_rtx30.store(rtx30, std::memory_order_relaxed);
    return rtx30 ? longshot_dlssg_vkGetDeviceProcAddr : nullptr;
}
