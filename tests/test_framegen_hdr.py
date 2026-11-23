"""Check the shared frame-generation image formats without a game or Vulkan device.

Run framegen_record's setup and ensure_size from vk_framegen.cpp. Two adjacent
10-bit PQ codes must remain distinct in the history and output image formats the
renderer actually allocates. SDR still uses RGBA8, including after an HDR frame
of the same size. A device without HDR storage images presents the original HDR
frame instead of running frame generation with an 8-bit copy.

python -I -B tests/test_framegen_hdr.py [--cxx clang++]
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import between, block  # noqa: E402


RUN_ALL_ARGS = ["--cxx", "{cxx}"]
ROOT = Path(__file__).resolve().parents[1]

TYPES = r'''
#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <map>
#include <mutex>
using VkImage = int;
using VkImageView = int;
using VkCommandBuffer = int;
using VkDescriptorSetLayout = int;
using VkPipelineLayout = int;
using VkPipeline = int;
using VkSampler = int;
using VmaAllocation = void*;
constexpr int VK_NULL_HANDLE = 0, kMaxMult = 8;
enum VkFormat {
    VK_FORMAT_UNDEFINED,
    VK_FORMAT_R8G8B8A8_UNORM,
    VK_FORMAT_A2B10G10R10_UNORM_PACK32,
    VK_FORMAT_R16_SFLOAT,
    VK_FORMAT_R16G16B16A16_SFLOAT,
};
using VkImageUsageFlags = unsigned;
constexpr unsigned VK_IMAGE_USAGE_STORAGE_BIT = 1, VK_IMAGE_USAGE_SAMPLED_BIT = 2;
constexpr unsigned VK_IMAGE_USAGE_TRANSFER_SRC_BIT = 4, VK_IMAGE_USAGE_TRANSFER_DST_BIT = 8;
'''

SHIM = r'''
struct { std::mutex present_mu; } dev;
struct PresentSourceRect { uint32_t x, y, w, h; };
PresentSourceRect present_source_rect(uint32_t w, uint32_t h, const int*) { return {0, 0, w, h}; }
std::map<VkImage, VkFormat> images;
int allocations = 0;
bool pq_supported = true;
bool init() { return true; }
bool init_pq_framegen() { return pq_supported; }
int multiplier() { return 2; }
void device_wait_idle_locked() {}
void drop_setup() {}
void to_general(VkCommandBuffer, VkImage) {}
void logf(const char*, ...) {}
bool make_img(Img& image, uint32_t, uint32_t, VkFormat format, VkImageUsageFlags) {
    image.image = ++allocations;
    images.emplace(image.image, format);
    return true;
}
void drop_img(Img& image) {
    images.erase(image.image);
    image = {};
}
'''

FIXTURE = r'''
constexpr auto sdr = VK_FORMAT_R8G8B8A8_UNORM;
constexpr auto pq = VK_FORMAT_A2B10G10R10_UNORM_PACK32;
int failures = 0;
void expect(bool value, const char* reason) {
    if (!value) {
        std::printf("FAIL: %s\n", reason);
        ++failures;
    }
}
bool frame_formats_are(VkFormat expected) {
    for (const Img& image : fg.frames)
        if (images.at(image.image) != expected) return false;
    for (const OutSet& set : fg.sets)
        for (int i = 0; i < multiplier(); ++i)
            if (images.at(set.frame[i].image) != expected) return false;
    return true;
}
long stored_code(int pq_code, VkFormat format) {
    return std::lround(pq_code * (format == pq ? 1023.0 : 255.0) / 1023.0);
}
int main() {
    expect(framegen_record(0, 1, 3840, 2160, nullptr, false), "SDR can record");
    expect(frame_formats_are(sdr), "SDR allocates RGBA8 history and output");
    expect(framegen_record(0, 1, 3840, 2160, nullptr, true), "Native HDR can record");
    expect(frame_formats_are(pq), "Native HDR allocates RGB10A2 history and output");
    for (const Img& image : {fg.frames[0], fg.sets[0].frame[0]}) {
        const auto format = images.at(image.image);
        expect(stored_code(400, format) != stored_code(401, format), "adjacent 10-bit PQ codes survive storage");
    }
    int before = allocations;
    framegen_record(0, 1, 3840, 2160, nullptr, true);
    expect(allocations == before, "a second HDR frame reuses its images");
    framegen_record(0, 1, 3840, 2160, nullptr, false);
    expect(frame_formats_are(sdr), "same-sized SDR after HDR returns to RGBA8");
    pq_supported = false;
    before = allocations;
    expect(!framegen_record(0, 1, 3840, 2160, nullptr, true), "unsupported HDR storage bypasses generation");
    expect(allocations == before, "unsupported HDR storage allocates no fallback images");
    if (!failures) std::puts("PASS: HDR retains adjacent PQ codes, SDR uses RGBA8, and unsupported HDR bypasses FG");
    return failures != 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="clang++")
    args = parser.parse_args()
    framegen = (ROOT / "gpu/vk/vk_framegen.cpp").read_text(encoding="utf-8")
    types = "\n".join(block(framegen, f"struct {name} {{") + ";" for name in ("Img", "OutSet", "Job", "Pipe"))
    state = block(framegen, "struct State {") + " fg;"
    allocation = "\n".join(block(framegen, name) for name in ("void drop_size()", "bool ensure_size("))
    setup = between(framegen, "bool framegen_record(", "    if (!fg.thread_started)") + "    return true;\n}\n"
    with tempfile.TemporaryDirectory(prefix="framegen-hdr-") as temp:
        cpp, exe = Path(temp) / "fixture.cpp", Path(temp) / "fixture.exe"
        cpp.write_text("\n".join((TYPES, types, state, SHIM, allocation, setup, FIXTURE)), encoding="utf-8")
        subprocess.run([args.cxx, "-std=c++20", "-O1", str(cpp), "-o", str(exe)], check=True)
        return subprocess.run([str(exe)]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
