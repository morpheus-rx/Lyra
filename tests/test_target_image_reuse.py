"""A render target's image the GPU is done with goes to the target pool as it is evicted, not at the next present.

texture_frame evicts after it has handled the dead list. An image put in the dead list there was pooled at the next present,
after the next frame had been recorded: that frame's target of the same create info missed it and made a new image, and the
old one was destroyed unused 120 presents later (first seen in Hookshot-old's 7bba12ad). One the GPU may still read (a
timed-out write-back's source: tests/test_readback_timeout_source.py) still waits in the dead list until it is done.

Cut out of gpu/vk/vk_texture.cpp unmodified: struct Dead, destroy_later and texture_frame's loop over the dead list. They run
against stub Vulkan, VMA and pool calls; no GPU or game is involved.

python -I -B tests/test_target_image_reuse.py [--cxx g++]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))   # (tests/srccut.py: python -I leaves this folder off the path)
import srccut   # noqa: E402

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <set>
#include <unordered_map>
#include <vector>

#define VK_NULL_HANDLE nullptr
struct Obj { int id; };
typedef Obj* VkDevice;
typedef Obj* VkImage;
typedef Obj* VkImageView;
typedef Obj* VkDeviceMemory;
typedef Obj* VkBuffer;
typedef Obj* VmaAllocation;

static Obj the_device{1}, the_image{2}, the_alloc{3}, the_view{4};
struct { VkDevice device = &the_device; } dev;
static void vkDestroyImageView(VkDevice, VkImageView, const void*) {}
static void vkFreeMemory(VkDevice, VkDeviceMemory, const void*) {}

struct Texture {   // (the real one is larger; destroy_later reads these)
    VkImage image = &the_image;
    VmaAllocation allocation = &the_alloc;
    uint64_t bytes = 1 << 20, pad = 0, last_value = 0, pool_key = 0, resolved_gen = 0;
    std::vector<VkDeviceMemory> sparse_chunks;
    std::unordered_map<uint64_t, VkImageView> views;
    struct BlockAttachment { VkImage image; VmaAllocation allocation; int format; uint32_t level; };
    std::vector<BlockAttachment> block_attachments;
};
static uint64_t destroy_gen = 1, st_gone = 0, total_bytes = 0, cap = 256ull << 20;
static bool lazy = true;
static bool retire_lazy_on() { return lazy; }   // (RX_VK_RETIRE_LAZY)
static uint64_t pool_cap() { return cap; }
static std::set<VkImage> freed, pooled;
static void destroy_image(VkImage i, VmaAllocation) { if (i) freed.insert(i); }
static void destroy_buffer(VkBuffer, VmaAllocation) {}
// (vk_vma.cpp: the reaper's thread destroys it; here at once, as RX_VK_REAPER=0 does)
static void destroy_image_later(VkImage i, VmaAllocation a, std::vector<VkImageView>, VkBuffer, VmaAllocation,
                                std::vector<VkDeviceMemory>) { destroy_image(i, a); }
struct { bool in_pass = false; } compact;

namespace {
/* DEAD */
std::deque<Dead> dead;
std::atomic<uint64_t> dead_pooled_n{0};   // (vk_texture.cpp: render targets' images in the dead list on their way to the pool)
void pool_put(Dead& d) { pooled.insert(d.image); }
/* DESTROY_LATER */
void dead_list(uint64_t completed) {
/* DEAD_LOOP */
}
}

#define CHECK(c, what) do { if (!(c)) { std::printf("FAIL: %s\n", what); return 1; } } while (0)

// (an eviction at the present whose GPU has finished submission `completed`, of a texture last used in `last_value`)
static Texture evict(bool target, uint64_t last_value, uint64_t completed) {
    dead.clear(), freed.clear(), pooled.clear();
    Texture t;
    if (target) t.pool_key = 0x1235;
    t.views[7] = &the_view;
    t.last_value = last_value;
    t.resolved_gen = destroy_gen;   // (handed out in this generation, as texture_get notes it)
    total_bytes = t.bytes + t.pad;
    destroy_later(t, completed);
    return t;
}

int main() {
    {   // (a render target the GPU is done with: the pool's at once, for the next frame's target of its shape)
        const Texture t = evict(true, 5, 9);
        CHECK(pooled.count(&the_image), "a render target's image the GPU is done with was not pooled as it was evicted");
        CHECK(dead.empty(), "it also waits in the dead list, for the next present");
        CHECK(dead_pooled_n == 0, "it is counted as on its way to the pool though it is there");
        CHECK(t.views.empty(), "its views stayed with the texture, not with the image in the pool");
        CHECK(total_bytes == 0, "its bytes were not taken off the textures' total");
        CHECK(destroy_gen > 1, "what was resolved to it was not made stale (destroy_gen)");
        dead_list(9);
        CHECK(!freed.count(&the_image), "the pooled image was destroyed by the next present's dead list");
    }
    {   // (one the GPU may still read: in the dead list, pooled only once the GPU is past it)
        evict(true, 11, 9);
        CHECK(!pooled.count(&the_image) && !freed.count(&the_image), "an image the GPU may still read was pooled or destroyed");
        CHECK(dead.size() == 1 && dead.front().pool_key, "it is not in the dead list as a render target's image");
        CHECK(dead_pooled_n == 1, "it is not counted as on its way to the pool (dead_pooled_n)");
        dead_list(10);
        CHECK(!pooled.count(&the_image), "it was pooled before the GPU was past it");
        dead_list(11);
        CHECK(pooled.count(&the_image) && dead.empty(), "it was not pooled once the GPU was past it");
        CHECK(dead_pooled_n == 0, "it is still counted as on its way to the pool once pooled");
    }
    {   // (a texture not made for a target, and a target with the pool off: destroyed by the dead list, as before)
        evict(false, 5, 9);
        CHECK(!pooled.count(&the_image) && dead.size() == 1, "a sampled texture's image skipped the dead list");
        cap = 0;
        evict(true, 5, 9);
        cap = 256ull << 20;
        CHECK(!pooled.count(&the_image) && dead.size() == 1, "with the pool off, a target's image skipped the dead list");
        dead_list(9);
        CHECK(freed.count(&the_image), "it was not destroyed once the GPU was done with it");
    }
    {   // (RX_VK_RETIRE_LAZY) the end of a texture handed out in an older generation needs no new one; =0: every end raises it
        const uint64_t gen = destroy_gen, gone = st_gone;
        dead.clear();
        Texture old;
        old.resolved_gen = gen - 1;
        destroy_later(old, 9);
        CHECK(destroy_gen == gen && st_gone == gone + 1, "a texture handed out before the last invalidation raised the generation");
        Texture now;
        now.resolved_gen = gen;
        destroy_later(now, 9);
        CHECK(destroy_gen == gen + 1 && st_gone == gone + 2, "a texture handed out in this generation did not raise it");
        lazy = false;
        Texture off;
        off.resolved_gen = gen - 1;
        destroy_later(off, 9);
        CHECK(destroy_gen == gen + 2 && st_gone == gone + 3, "RX_VK_RETIRE_LAZY=0: a texture's end did not raise the generation");
        lazy = true;
    }
    std::printf("target image reuse: ok\n");
    return 0;
}
"""


def block(text, marker):
    start = text.index(marker)
    end = text.index("{", start) + 1
    depth = 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


def default_cxx():
    """The C++ compiler with no --cxx: CXX, then the configured llvm-mingw (LONGSHOT_MINGW), then clang++, g++ or c++"""
    if os.environ.get("CXX"):
        return os.environ["CXX"]
    mingw = os.environ.get("LONGSHOT_MINGW")
    for name in ("clang++.exe", "clang++"):
        if mingw and os.path.isfile(os.path.join(mingw, "bin", name)):
            return os.path.join(mingw, "bin", name)
    return next(filter(None, map(shutil.which, ("clang++", "g++", "c++"))), "c++")


SWITCH_MAIN = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include "gpu/vk/compat/longshot_env.h"
static void logf(const char*, ...) {}
@STUBS@
@FN@
int main(int, char** argv) {
    const long long first = (long long)(@CALL@);
#ifdef _WIN32
    _putenv_s(argv[1], argv[2]);
#else
    setenv(argv[1], argv[2], 1);
#endif
    const long long again = (long long)(@CALL@);   // (read once: the variable changed after the first read changes nothing)
    std::printf("%lld %lld\n", first, again);
    return 0;
}
"""
KILL_ON = ((None, 1), ("0", 0), ("1", 1), ("2", 1), ("off", 0))      # (unset: on; 0 or off: off; any other value: on)
ATTEMPT_OFF = ((None, 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0))   # (unset: off)


def check_switch_read(cxx, source, marker, call, name, cases, stubs=""):
    """The switch as the source reads it (cut with srccut), each case in a fresh process with the variable unset or set in
    the child's environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    root = Path(__file__).resolve().parents[1]
    fn = srccut.block((root / source).read_text(encoding="utf-8"), marker)
    with tempfile.TemporaryDirectory(prefix="switch-") as tmp:
        cpp, exe = Path(tmp) / "switch.cpp", Path(tmp) / "switch.exe"
        cpp.write_text(SWITCH_MAIN.replace("@STUBS@", stubs).replace("@FN@", fn).replace("@CALL@", call), encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-I", str(root), str(cpp), "-o", str(exe)], check=True)
        for value, want in cases:
            env = {k: v for k, v in os.environ.items() if k.upper() != name}
            if value is not None:
                env[name] = value
            for _ in range(2):
                out = subprocess.run([str(exe), name, "0" if want else "1"], env=env, capture_output=True, text=True,
                                     check=True).stdout.split()
                if out != [str(want), str(want)]:
                    raise SystemExit("%s=%r: read %s, want %d at both reads (fresh process, read once)" % (name, value, out, want))
    print("PASS: %s read once: %s" % (name, ", ".join("unset" if v is None else v for v, _ in cases)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default=None)
    a = p.parse_args()
    a.cxx = a.cxx or default_cxx()
    check_switch_read(a.cxx, "gpu/vk/vk_texture.cpp", "bool retire_lazy_on() {", "retire_lazy_on()", "RX_VK_RETIRE_LAZY", KILL_ON)
    source = (ROOT / "gpu/vk/vk_texture.cpp").read_text(encoding="utf-8")
    frame = block(source, "void texture_frame(uint64_t completed)")
    chosen = block(source, "size_t retire_chosen(")   # (RX_VK_RETIRE_LAZY: the pass's end, which the eviction calls)
    if "retire_chosen(evict, tally, completed)" not in frame or "destroy_later(*tex, completed);" not in chosen:
        raise SystemExit("texture_frame's eviction no longer tells destroy_later what the GPU has finished")
    fixture = (FIXTURE.replace("/* DEAD */", block(source, "struct Dead {") + ";")
               .replace("/* DESTROY_LATER */", block(source, "void destroy_later(Texture& tex, uint64_t completed)"))
               .replace("/* DEAD_LOOP */", block(frame, "    for (auto it = dead.begin(); it != dead.end();)")))
    with tempfile.TemporaryDirectory(prefix="longshot-target-reuse-") as temp:
        cpp, exe = Path(temp) / "fixture.cpp", Path(temp) / "fixture.exe"
        cpp.write_text(fixture, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                        "-Wno-unused-function", "-Wno-unused-variable", str(cpp), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=30)


if __name__ == "__main__":
    main()
