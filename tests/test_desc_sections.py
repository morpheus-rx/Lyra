"""A draw keeps the texture and storage sections of its descriptors while what they were made from stands (gpu/vk/vk_draw.cpp).

A draw keeps the descriptors of the draw before it only while nothing at all was bound since, and the game binds a uniform
buffer for nearly every draw, so most draws built every descriptor again. The sectional rebuild (RX_VK_DESC_SECTIONS=1, off
unless set: an attempt, not measured) keeps the textures with their samplers and the storage buffers of a draw of the same
program, and builds the uniform buffers only; RX_VK_DESC_REFRESH (on under it) then resolves those in the writes the writer
already holds. A kept section must be what building it again would give, and with the switch unset or 0 the build must be
main's, so:

  - compiled and run, cut out of the source: the rules for which descriptors can be kept (desc_handle_in_c2,
    desc_ssbo_in_c0, desc_sections_of: texel buffers, written images and storage buffers, tables, other banks and every stage
    but 0-4 left out, the answer kept only for a program that is ready), the two checks against what a section was made from
    (desc_tex_kept, desc_ssbo_kept: each part of the record moved alone fails them; a texture that went, on a page taken away
    after destroy_later's generation moved, fails the check without being read; one evicted and made again over the same
    memory, alike in all else, fails it on the generation alone), and the refresh (DescWriter's can_refresh_uniforms,
    refresh_uniform_descriptors: only the uniform buffers resolved again, in the build's order, every write and every other
    info left where it was);
  - the two switches' readers, cut out and run in fresh processes: unset, 0, off, false, no, 1, on and another value, each
    twice, set the other way after the first read (RX_VK_DESC_SECTIONS unset is off and says nothing; RX_VK_DESC_REFRESH
    unset is on); RX_VK_DESC_SECTIONS=1 off with each per-binding diagnostic set;
  - read from the source: the words the rules rely on come from the stage's own bindings alone (vk_bank.cpp
    driver_bank_word), a texture leaves the texture table only after destroy_later moved the destroy generation
    (vk_texture.cpp), draw() keeps a section only over the build that was bound, for the same program, in the same
    recording, never for the mesh fallback or in a frame dump, build_descriptors takes nothing on trust, leaves a kept
    section's record alone, looks nothing up for a kept section, and binds a virtual pool's storage buffer again; with the
    switch off, every statement of build_descriptors and draw() that names the sections' own state (their counters, the
    build number, the record, the kept infos) is under the switch or a kept section; the rows in gpu/vk/switches.def.

python -I -B tests/test_desc_sections.py [--cxx g++]
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, between   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <csignal>
#include <new>
#ifdef _WIN32
#ifdef _WIN64
#define PAGE_API
#else
#define PAGE_API __stdcall
#endif
extern "C" __declspec(dllimport) void* PAGE_API VirtualAlloc(void*, std::size_t, unsigned long, unsigned long);
extern "C" __declspec(dllimport) int PAGE_API VirtualProtect(void*, std::size_t, unsigned long, unsigned long*);
#else
#include <sys/mman.h>
#endif
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
#define TLS_OBJECT(name, ...) __VA_ARGS__& name() { static thread_local __VA_ARGS__ o; return o; }

constexpr int kNvnStages = 8;
struct Texture { bool gpu_written = false; };
struct NvnState { uint64_t revision = 0; uint64_t tex_gen[kNvnStages]{}, ssbo_gen[kNvnStages]{}; };
namespace Shader {
using u32 = uint32_t;
@SIMTURF@
struct Desc {
    uint32_t index = 0, count = 1, handle_program = ~0u, cbuf_index = 2, cbuf_offset = 0x110, secondary_cbuf_index = 2;
    bool has_secondary = false, is_written = false;
};
struct Info {
    std::vector<Desc> constant_buffer_descriptors, storage_buffers_descriptors, texture_buffer_descriptors,
        image_buffer_descriptors, texture_descriptors, image_descriptors;
};
}  // namespace Shader
struct Stage { int nvn_stage = 0; Shader::Info info; };
struct Program {
    std::vector<Stage> stages;
    std::atomic<bool> ready{true};
    @FIELD@
};
uint64_t g_destroy = 10, g_samp = 20, g_stamp = 30;
uint32_t g_epoch = 40, versions[64];
uint64_t texture_destroy_generation() { return g_destroy; }
uint64_t sampler_registrations_generation() { return g_samp; }
uint32_t texture_epoch() { return g_epoch; }
uint32_t texture_slot_version(int id) { return versions[id & 63]; }
uint64_t gpu_bind_stamp() { return g_stamp; }

using VkBufferView = uint64_t;
struct VkDescriptorBufferInfo { uint64_t buffer, offset, range; };
struct VkDescriptorImageInfo { uint64_t sampler, imageView, imageLayout; };
enum { UNIFORM, STORAGE, TEXTURE, IMAGE, TEXEL, STORAGE_TEXEL };
struct VkWriteDescriptorSet {
    int descriptorType;
    uint32_t dstBinding, descriptorCount;
    const VkDescriptorBufferInfo* pBufferInfo;
    const VkDescriptorImageInfo* pImageInfo;
    const VkBufferView* pTexelBufferView;
};

@FP@
@KSECT@
@C2@
@C0@
@OF@
@RECORD@
@TEXKEPT@
@SSBOKEPT@
@WRITER@;
std::vector<uint32_t> uniform_reads;
template <bool kRefresh>
VkDescriptorBufferInfo uniform_range(const NvnState& s, const Stage& st, uint32_t index) {
    uniform_reads.push_back((uint32_t)st.nvn_stage * 100 + index);
    return {s.revision * 100 + (uint64_t)st.nvn_stage, index * 16ull, s.revision * 10 + index};
}
bool slow_desc_timing() { return false; }
void slow_descriptor(std::chrono::steady_clock::time_point, const char*, uint64_t, uint64_t) {}
@REFRESH@

Shader::Desc D(uint32_t index, uint32_t count) { Shader::Desc d; d.index = index, d.count = count; return d; }
Shader::Desc ssbo0() { Shader::Desc d; d.cbuf_index = 0; return d; }   // (one read-only entry of c0's table)
VkWriteDescriptorSet W(int type, uint32_t binding, uint32_t count, const VkDescriptorBufferInfo* b, const VkDescriptorImageInfo* i,
                       const VkBufferView* v) {
    VkWriteDescriptorSet w;
    w.descriptorType = type, w.dstBinding = binding, w.descriptorCount = count, w.pBufferInfo = b, w.pImageInfo = i,
    w.pTexelBufferView = v;
    return w;
}

// (one stage with a texture in c2 (and a read-only storage buffer of c0), changed as the case says: which sections are left)
template <class F> uint32_t one_stage(int ns, F change) {
    Program p;
    p.stages.resize(1);
    p.stages[0].nvn_stage = ns;
    p.stages[0].info.texture_descriptors = {Shader::Desc{}};
    p.stages[0].info.storage_buffers_descriptors = {ssbo0()};
    change(p.stages[0]);
    return desc_sections_of(p) & (kSectTex | kSectSsbo);
}

void sections_of() {
    CHECK(desc_handle_in_c2(~0u, 2, false, 0) && desc_handle_in_c2(~0u, 2, true, 2));
    CHECK(!desc_handle_in_c2(0, 2, false, 0) && !desc_handle_in_c2(~0u, 3, false, 0) && !desc_handle_in_c2(~0u, 2, true, 1));
    CHECK(desc_ssbo_in_c0(0, 0x110, 1, false) && desc_ssbo_in_c0(0, 0x510, 1, false));
    CHECK(!desc_ssbo_in_c0(0, 0x110, 1, true) && !desc_ssbo_in_c0(0, 0x110, 2, false) && !desc_ssbo_in_c0(1, 0x110, 1, false));
    CHECK(!desc_ssbo_in_c0(0, 0xff0, 1, false) && !desc_ssbo_in_c0(4, 0xe0, 1, false));
    CHECK(!desc_ssbo_in_c0(0, Shader::kSimTurfStorageBit | 0x110, 1, false));   // (a simulated-turf private buffer)
    CHECK(!desc_ssbo_in_c0(0, Shader::kSimTurfStorageBit | Shader::kSimTurfStoragePool | 0x110, 1, false));
    {   // (nothing to build: both can be kept, for no stage)
        Program p;
        p.stages.resize(2);
        p.stages[1].nvn_stage = 4;
        p.stages[0].info.constant_buffer_descriptors = {D(3, 2)};
        CHECK(desc_sections_of(p) == (kSectTex | kSectSsbo));
    }
    {   // (each section with the stages it is read from)
        Program p;
        p.stages.resize(3);
        p.stages[0].nvn_stage = 0, p.stages[1].nvn_stage = 2, p.stages[2].nvn_stage = 4;
        p.stages[0].info.texture_descriptors = {Shader::Desc{}, D(0, 2)};
        p.stages[1].info.storage_buffers_descriptors = {ssbo0()};
        p.stages[2].info.image_descriptors = {Shader::Desc{}};   // (read only, its handle in c2)
        p.stages[2].info.storage_buffers_descriptors = {ssbo0(), ssbo0()};
        const uint32_t want = kSectTex | 1u | 1u << 4 | kSectSsbo | (1u << 2 | 1u << 4) << 8;
        CHECK(desc_sections_of(p) == want && p.desc_sections.load() == want);
        p.stages[0].info.texture_descriptors[0].handle_program = 1;   // (kept with the program: worked out once)
        CHECK(desc_sections_of(p) == want);
    }
    {   // (a program not ready yet: worked out each time, not kept)
        Program p;
        p.ready = false;
        p.stages.resize(1);
        p.stages[0].info.texture_descriptors = {Shader::Desc{}};
        CHECK(desc_sections_of(p) == (kSectTex | 1u | kSectSsbo) && p.desc_sections.load() == ~0u);
        p.stages[0].info.texture_descriptors[0].cbuf_index = 3;
        CHECK(desc_sections_of(p) == kSectSsbo && p.desc_sections.load() == ~0u);
    }
    const uint32_t both = kSectTex | kSectSsbo;
    CHECK(one_stage(4, [](Stage&) {}) == both);
    for (int ns : {0, 1, 2, 3, 4}) CHECK(one_stage(ns, [](Stage&) {}) == both);
    for (int ns : {-1, 5, 6, 7}) CHECK(one_stage(ns, [](Stage&) {}) == 0);   // (compute, task, mesh: neither)
    // (the texture section: a handle program, another bank, a secondary handle from another bank, a texel buffer, a written
    // image or an image through a handle program leave it out; the storage section stays)
    CHECK(one_stage(4, [](Stage& s) { s.info.texture_descriptors[0].handle_program = 0; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.texture_descriptors[0].cbuf_index = 3; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.texture_descriptors[0].has_secondary = true; }) == both);
    CHECK(one_stage(4, [](Stage& s) { s.info.texture_descriptors[0].has_secondary = true, s.info.texture_descriptors[0].secondary_cbuf_index = 1; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.texture_buffer_descriptors = {Shader::Desc{}}; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.image_buffer_descriptors = {Shader::Desc{}}; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.image_descriptors = {Shader::Desc{}}; }) == both);
    CHECK(one_stage(4, [](Stage& s) { s.info.image_descriptors = {Shader::Desc{}}, s.info.image_descriptors[0].is_written = true; }) == kSectSsbo);
    CHECK(one_stage(4, [](Stage& s) { s.info.image_descriptors = {Shader::Desc{}}, s.info.image_descriptors[0].handle_program = 2; }) == kSectSsbo);
    // (the storage section: written, a table, another bank, the miss log's slot leave it out; the texture section stays)
    CHECK(one_stage(4, [](Stage& s) { s.info.storage_buffers_descriptors[0].is_written = true; }) == kSectTex);
    CHECK(one_stage(4, [](Stage& s) { s.info.storage_buffers_descriptors[0].count = 2; }) == kSectTex);
    CHECK(one_stage(4, [](Stage& s) { s.info.storage_buffers_descriptors[0].cbuf_index = 1; }) == kSectTex);
    CHECK(one_stage(4, [](Stage& s) { s.info.storage_buffers_descriptors[0].cbuf_offset = 0xff0; }) == kSectTex);
    CHECK(one_stage(4, [](Stage& s) { s.info.storage_buffers_descriptors[0].cbuf_offset = Shader::kSimTurfStorageBit | 0x110; }) == kSectTex);
    {   // (a compute stage beside a vertex stage: the sections its descriptors are in go)
        Program p;
        p.stages.resize(2);
        p.stages[0].nvn_stage = 0, p.stages[1].nvn_stage = 5;
        p.stages[0].info.texture_descriptors = {Shader::Desc{}};
        p.stages[1].info.storage_buffers_descriptors = {ssbo0()};
        CHECK(desc_sections_of(p) == (kSectTex | 1u));
    }
}

// (the record a build makes of what its texture section was made from: desc_fp's entries, the generations, the textures)
Texture texs[2];
void made(const NvnState& s) {
    std::memcpy(desc_tex_gen, s.tex_gen, sizeof desc_tex_gen);
    desc_destroy_seen = g_destroy, desc_samp_seen = g_samp, desc_epoch_seen = g_epoch, desc_reg_seen = 7;
    desc_fp_on = true, desc_fp_dummy = false;
    desc_fp() = {(uint64_t)versions[3] << 20 | 3, (uint64_t)versions[5] << 20 | 5};
    desc_tex_seen().clear();
    for (const Texture& t : texs) desc_tex_seen().push_back({&t, t.gpu_written});
}
void tex_kept() {
    const uint32_t stages = 1u | 1u << 4;
    NvnState s;
    for (int k = 0; k < kNvnStages; k++) s.tex_gen[k] = 100 + k;
    auto fresh = [&] {
        g_destroy = 10, g_samp = 20, g_epoch = 40, versions[3] = 1, versions[5] = 2;
        texs[0].gpu_written = false, texs[1].gpu_written = true;
        made(s);
    };
    for (bool slotgen : {true, false}) {
        fresh();
        CHECK(desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), s.tex_gen[0]++;
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), s.tex_gen[2]++;   // (a stage the program does not read textures in)
        CHECK(desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), s.tex_gen[4]++;
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh();
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy + 1, slotgen));   // (the draw's destroy generation)
        fresh(), g_destroy++;
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy - 1, slotgen));   // (and the one now)
        fresh(), g_samp++;
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), g_epoch++;
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), texs[0].gpu_written = true;   // (written by the GPU since: the hazards' list would have it)
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
        fresh(), texs[1].gpu_written = false;   // (and one no longer written by it)
        CHECK(!desc_tex_kept(s, stages, 7, g_destroy, slotgen));
    }
    // (Descriptor reuse on: the slots' versions; the registrations' generation only for a handle read as 0)
    fresh();
    CHECK(desc_tex_kept(s, stages, 8, g_destroy, true));
    fresh(), versions[5]++;
    CHECK(!desc_tex_kept(s, stages, 7, g_destroy, true));
    fresh(), versions[9]++;   // (a slot it did not resolve)
    CHECK(desc_tex_kept(s, stages, 7, g_destroy, true));
    fresh(), desc_fp_dummy = true;
    CHECK(desc_tex_kept(s, stages, 7, g_destroy, true) && !desc_tex_kept(s, stages, 8, g_destroy, true));
    fresh(), desc_fp_on = false;   // (made with the row off: no versions to check)
    CHECK(!desc_tex_kept(s, stages, 7, g_destroy, true));
    // (off: the registrations' generation, not the versions)
    fresh();
    CHECK(!desc_tex_kept(s, stages, 8, g_destroy, false));
    fresh(), versions[5]++;
    CHECK(desc_tex_kept(s, stages, 7, g_destroy, false));
}

// (a texture on a page of its own, which a case takes away when the texture goes: the address stays reserved, so nothing
// else is put there, and reading it ends the run with the message below)
void* page_new() {
#ifdef _WIN32
    void* p = VirtualAlloc(nullptr, 4096, 0x3000 /* MEM_COMMIT | MEM_RESERVE */, 0x04 /* PAGE_READWRITE */);
#else
    void* p = mmap(nullptr, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) p = nullptr;
#endif
    CHECK(p);
    return p;
}
void page_gone(void* p) {
#ifdef _WIN32
    unsigned long was = 0;
    CHECK(VirtualProtect(p, 4096, 0x01 /* PAGE_NOACCESS */, &was));
#else
    CHECK(mprotect(p, 4096, PROT_NONE) == 0);
#endif
}
extern "C" void read_a_texture_that_went(int) {
    std::fputs("FAIL: desc_tex_kept read a texture that went (its Texture* read before, or without, the destroy generation's "
               "check)\n", stderr);
    std::_Exit(1);
}
// (a texture that went while a kept section's record held it (issue 1126): destroy_later moves the destroy generation, then
// the texture table lets the Texture go. Nothing else the record holds moved: the check must fail on the generation, whether
// the draw read it before the texture went or after, and never read the Texture)
void tex_gone() {
    NvnState s;
    for (int k = 0; k < kNvnStages; k++) s.tex_gen[k] = 100 + k;
    std::signal(SIGSEGV, read_a_texture_that_went);
    for (bool slotgen : {true, false})
        for (bool after : {false, true}) {
            g_destroy = 10, g_samp = 20, g_epoch = 40, versions[3] = 1, versions[5] = 2;
            texs[0].gpu_written = false, texs[1].gpu_written = true;
            void* page = page_new();
            const Texture* t = new (page) Texture{true};
            made(s);
            desc_tex_seen().push_back({t, t->gpu_written});
            CHECK(desc_tex_kept(s, 1u, 7, g_destroy, slotgen));   // (while it stands: kept, the pointer read)
            const uint64_t before = g_destroy;
            g_destroy++;      // (destroy_later)
            page_gone(page);  // (then the Texture freed: unique_ptr's erase from the texture table)
            CHECK(!desc_tex_kept(s, 1u, 7, after ? g_destroy : before, slotgen));
        }
    std::signal(SIGSEGV, SIG_DFL);
}
// (an eviction whose memory is made into another texture at once: the same address, as written by the GPU as the one that
// went, no slot version moved and no stage bound anew. Only the destroy generation tells the two apart, so the check must fail
// on it)
void tex_reused() {
    NvnState s;
    for (int k = 0; k < kNvnStages; k++) s.tex_gen[k] = 100 + k;
    for (bool slotgen : {true, false})
        for (bool written : {false, true}) {
            g_destroy = 10, g_samp = 20, g_epoch = 40, versions[3] = 1, versions[5] = 2;
            texs[0].gpu_written = false, texs[1].gpu_written = true;
            alignas(Texture) unsigned char memory[sizeof(Texture)];
            Texture* t = new (memory) Texture{written};
            made(s);
            desc_tex_seen().push_back({t, t->gpu_written});
            const uint64_t before = g_destroy;
            CHECK(desc_tex_kept(s, 1u, 7, before, slotgen));
            t->~Texture();   // (evicted: destroy_later, then freed)
            const Texture* again = new (memory) Texture{written};   // (made again in the same memory)
            CHECK(again == t && desc_tex_kept(s, 1u, 7, before, slotgen));   // (all but the generation as it was: not told apart)
            g_destroy++;   // (the generation destroy_later moved)
            CHECK(!desc_tex_kept(s, 1u, 7, before, slotgen) && !desc_tex_kept(s, 1u, 7, g_destroy, slotgen));
        }
}
void ssbo_kept() {
    const uint32_t stages = 1u << 1 | 1u << 4;
    NvnState s;
    for (int k = 0; k < kNvnStages; k++) s.ssbo_gen[k] = 200 + k;
    auto fresh = [&] {
        for (int k = 0; k < kNvnStages; k++) s.ssbo_gen[k] = 200 + k;
        g_stamp = 30;
        std::memcpy(desc_ssbo_gen, s.ssbo_gen, sizeof desc_ssbo_gen);
        desc_stamp_seen = g_stamp, desc_ssbo_again = false;
    };
    fresh();
    CHECK(desc_ssbo_kept(s, stages));
    fresh(), desc_ssbo_again = true;   // (one came out unbound, or is in a virtual pool)
    CHECK(!desc_ssbo_kept(s, stages));
    fresh(), g_stamp++;
    CHECK(!desc_ssbo_kept(s, stages));
    fresh(), s.ssbo_gen[1]++;
    CHECK(!desc_ssbo_kept(s, stages));
    fresh(), s.ssbo_gen[4]++;
    CHECK(!desc_ssbo_kept(s, stages));
    fresh(), s.ssbo_gen[0]++, s.ssbo_gen[2]++;
    CHECK(desc_ssbo_kept(s, stages));
}

void refresh() {
    Program p;
    p.stages.resize(3);
    p.stages[0].nvn_stage = 0;
    p.stages[0].info.constant_buffer_descriptors = {D(3, 2), D(8, 1)};
    p.stages[0].info.storage_buffers_descriptors = {D(0, 2)};
    p.stages[0].info.texture_descriptors = {D(0, 1)};
    p.stages[1].nvn_stage = 2;   // (a stage with no uniform buffer still moves past every other write)
    p.stages[1].info.storage_buffers_descriptors = {D(0, 1)};
    p.stages[1].info.texture_buffer_descriptors = {D(0, 1)};
    p.stages[1].info.image_buffer_descriptors = {D(0, 1)};
    p.stages[1].info.image_descriptors = {D(0, 1)};
    p.stages[2].nvn_stage = 4;
    p.stages[2].info.constant_buffer_descriptors = {D(1, 2)};
    DescWriter out;
    out.prog = &p;
    out.has_storage_buffers = true;
    out.bufs.assign(8, {777, 32, 64});
    out.imgs = {{41, 42, 43}, {0, 52, 53}};
    out.views = {61, 62};
    const VkDescriptorBufferInfo* b = out.bufs.data();
    out.writes = {W(UNIFORM, 0, 2, b, nullptr, nullptr), W(UNIFORM, 1, 1, b + 2, nullptr, nullptr),
                  W(STORAGE, 2, 2, b + 3, nullptr, nullptr), W(TEXTURE, 3, 1, nullptr, out.imgs.data(), nullptr),
                  W(STORAGE, 4, 1, b + 5, nullptr, nullptr), W(TEXEL, 5, 1, nullptr, nullptr, out.views.data()),
                  W(STORAGE_TEXEL, 6, 1, nullptr, nullptr, out.views.data() + 1),
                  W(IMAGE, 7, 1, nullptr, out.imgs.data() + 1, nullptr), W(UNIFORM, 8, 2, b + 6, nullptr, nullptr)};
    CHECK(out.can_refresh_uniforms(true, true));
    CHECK(!out.can_refresh_uniforms(false, true));   // (textures and texel views not kept)
    CHECK(!out.can_refresh_uniforms(true, false));   // (storage buffers not kept)
    CHECK(!out.can_refresh_uniforms(false, false));  // (nothing kept: a dispatch, the fallback, the first build)
    const std::vector<VkWriteDescriptorSet> writes = out.writes;
    const VkDescriptorImageInfo* imgs = out.imgs.data();
    const VkBufferView* views = out.views.data();
    for (uint64_t revision : {1, 2}) {
        uniform_reads.clear();
        NvnState s;
        s.revision = revision;
        refresh_uniform_descriptors(s, p, out);
        CHECK((uniform_reads == std::vector<uint32_t>{3, 4, 8, 401, 402}));   // (each once, in the build's order)
        CHECK(out.bufs.data() == b && out.imgs.data() == imgs && out.views.data() == views && out.writes.size() == writes.size());
        for (size_t i = 0; i < out.writes.size(); i++) {
            const VkWriteDescriptorSet& w = out.writes[i];
            CHECK(w.dstBinding == i && w.descriptorType == writes[i].descriptorType && w.descriptorCount == writes[i].descriptorCount);
            CHECK(w.pBufferInfo == writes[i].pBufferInfo && w.pImageInfo == writes[i].pImageInfo &&
                  w.pTexelBufferView == writes[i].pTexelBufferView);
            for (uint32_t k = 0; k < w.descriptorCount && w.descriptorType == UNIFORM; k++) {
                const uint32_t index = (i == 0 ? 3 : i == 1 ? 8 : 1) + k;
                CHECK(w.pBufferInfo[k].buffer == revision * 100 + (i == 8 ? 4 : 0));
                CHECK(w.pBufferInfo[k].offset == index * 16 && w.pBufferInfo[k].range == revision * 10 + index);
            }
            for (uint32_t k = 0; k < w.descriptorCount && w.descriptorType == STORAGE; k++)
                CHECK(w.pBufferInfo[k].buffer == 777 && w.pBufferInfo[k].offset == 32 && w.pBufferInfo[k].range == 64);
        }
        CHECK(out.writes[3].pImageInfo->sampler == 41 && out.writes[3].pImageInfo->imageView == 42);
        CHECK(out.writes[7].pImageInfo->imageView == 52);
        CHECK(*out.writes[5].pTexelBufferView == 61 && *out.writes[6].pTexelBufferView == 62);
    }
    out.imgs.clear();
    CHECK(!out.can_refresh_uniforms(false, true));   // (texel views are the texture section's too)
    out.views.clear();
    CHECK(out.can_refresh_uniforms(false, true));    // (no texture section at all)
    out.has_storage_buffers = false;
    CHECK(out.can_refresh_uniforms(true, false));    // (no storage section at all)
    out.has_storage_buffers = true;
    out.reset();
    CHECK(out.writes.empty() && out.bufs.empty() && out.imgs.empty() && out.views.empty() && !out.has_storage_buffers);
}

int main() {
    sections_of();
    tex_kept();
    tex_gone();
    tex_reused();
    ssbo_kept();
    refresh();
    std::printf("ok: the sections' rules, their checks and the refresh, as cut from the source\n");
    return 0;
}
"""

# (a switch's reader cut from the source and run in a fresh process: its first answer, its answer after the variable named in
# argv[1] is set to argv[2], and how many lines it logged)
SWITCH_FIXTURE = r"""#include "longshot_env.h"
#include <cstdio>
#include <cstdlib>
namespace t {
int logs = 0;
void logf(const char*, ...) { logs++; }
@READER@
}  // namespace t
int main(int argc, char** argv) {
    if (argc < 3) return 2;
    const bool first = t::@FN@();
#ifdef _WIN32
    _putenv_s(argv[1], argv[2]);
#else
    setenv(argv[1], argv[2], 1);
#endif
    const bool again = t::@FN@();
    std::printf("%d %d %d\n", first, again, t::logs);
    return 0;
}
"""

# (the diagnostics that look at every binding of every build, or change what a storage buffer is bound to: each turns the
# sections off when set, whatever its value)
WHOLE = ("RX_VK_DRAW_STATS", "RX_VK_DRAW_STATS_PROGS", "RX_VK_SLOW_DESC", "RX_VK_WATCH_PROG", "RX_VK_PEEK_PROG",
         "RX_VK_TRACE_TEX", "RX_VK_LOG_IMG", "RX_VK_LOG_HITS", "RX_VK_SSBO_STRETCH", "RX_VK_SSBO_WIDE", "RX_VK_ASYNC_IMPORT",
         "RX_VK_GP_TABLE")


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: the sectional rebuild: " + why)


# (the sections' own state, by name: their counters, the build number, the record a build makes, the kept infos and what
# reads them; with RX_VK_DESC_SECTIONS unset or 0 none of it is touched)
SECTION_STATE = re.compile(
    r"\b(desc_build_no|st_desc_builds|st_desc_tex_kept|st_desc_ssbo_kept|desc_count|has_storage_buffers|desc_tex_dummies|"
    r"desc_ssbo_again|desc_stamp_seen|desc_ssbo_gen|desc_tex_gen|desc_reg_seen|desc_epoch_seen|desc_prev|desc_tex_seen|tex_seen|"
    r"prev|desc_sections_of|desc_tex_kept|desc_ssbo_kept|desc_refresh_on|refresh_uniform_descriptors|page_table_cover_wanted)\b")
# (what may guard them: the switch, or a section kept (only the switch lets one be), not their negations)
SECTION_ON = re.compile(r"(?<![!\w])(?:sections|keep_tex|keep_ssbo|refresh|prev|desc_sections_on\(\))(?!\w)")


def conditions(text):
    """The conditions in a statement's text: each if's parenthesis, what comes before a ?, and the left of an assignment's
    first &&"""
    out = []
    for m in re.finditer(r"\bif \(", text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        out.append(text[m.end():i - 1])
    out += [t.rsplit("=", 1)[-1] for t in re.findall(r"[^;?]*\?", text)]
    out += [t.split("&&", 1)[0] for t in re.findall(r"=\s*\(([^;]*)&&", text)]
    return " ".join(out)


def off_path_unguarded(code):
    """The lines of a function cut from the source that name the sections' own state where neither their own condition nor
    a block around them is the switch or a kept section: what would run with RX_VK_DESC_SECTIONS unset or 0"""
    bad, openers, pending = [], [], ""
    for n, raw in enumerate(code.split("\n")):
        line = re.sub(r"//.*", "", re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', raw))
        stmt = pending + " " + line
        if n and SECTION_STATE.search(line) and not SECTION_ON.search(conditions(stmt)) and \
                not any(SECTION_ON.search(o) for o in openers):
            bad.append(raw.strip())
        for ch in line:   # (the function's own braces and an else's guard nothing)
            if ch == "{":
                openers.append("" if not n or line.lstrip().startswith("}") else conditions(stmt))
            elif ch == "}" and openers:
                openers.pop()
        pending = "" if not line.strip() or line.rstrip().endswith((";", "{", "}")) else stmt
    return bad


def compiler(given):
    """The C++ compiler: --cxx, else CXX, else the configured llvm-mingw's clang++ (LONGSHOT_MINGW), else clang++, g++ or c++
    from the path"""
    for c in (given, os.environ.get("CXX")):
        if c:
            return shutil.which(c) or c
    mingw = os.path.join(os.environ.get("LONGSHOT_MINGW", ""), "bin", "clang++.exe")
    if os.environ.get("LONGSHOT_MINGW") and os.path.isfile(mingw):
        return mingw
    for name in ("clang++", "g++", "c++"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("no C++ compiler: give --cxx or set CXX")


def exe_name(tmp, stem):
    return Path(tmp) / (stem + ".exe" if os.name == "nt" else stem)


def check_switches(cxx, src, tmp):
    """Each reader: 0, off, false and no off; 1, on and a value no rule names on; read once (a flip after the first read
    changes nothing), one line logged. Unset: RX_VK_DESC_SECTIONS off with no line (main's build, an attempt),
    RX_VK_DESC_REFRESH on with its line. The sections' reader, set on: off with any WHOLE switch set, whatever its value"""
    for fn, name, unset in (("desc_sections_on", "RX_VK_DESC_SECTIONS", (0, 0)), ("desc_refresh_on", "RX_VK_DESC_REFRESH", (1, 1))):
        c, exe = Path(tmp) / (fn + ".cpp"), exe_name(tmp, fn)
        c.write_text(SWITCH_FIXTURE.replace("@READER@", block(src, "bool %s() {" % fn)).replace("@FN@", fn), encoding="utf-8")
        subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "gpu" / "vk" / "compat"), str(c),
                        "-o", str(exe)], check=True, timeout=120)
        clean = {k: v for k, v in os.environ.items() if k.upper() != name and k.upper() not in WHOLE}

        def run(env, flip):
            out = subprocess.run([str(exe), name, flip], env=env, capture_output=True, text=True, check=True, timeout=30)
            return out.stdout.split()

        for value, want, logged in ((None, *unset), ("0", 0, 1), ("off", 0, 1), ("false", 0, 1), ("no", 0, 1), ("1", 1, 1),
                                    ("on", 1, 1), ("sometimes", 1, 1)):
            env = clean if value is None else dict(clean, **{name: value})
            for _ in range(2):
                got = run(env, "0" if want else "1")
                need(got == [str(want), str(want), str(logged)], "%s %s: read %s, after a flip %s, logged %s; wanted %d, %d, %d"
                     % (name, "unset" if value is None else "=" + value, *got, want, want, logged))
        if fn == "desc_sections_on":
            for other in WHOLE:
                for value in ("1", "0"):
                    got = run(dict(clean, **{name: "1", other: value}), "1")
                    need(got == ["0", "0", "1"], "%s=%s leaves the sections on (read %s, %s, logged %s)" % (other, value, *got))
        print("ok: %s unset is %s; 0, off, false and no are off; 1, on and any other value on; read once"
              % (name, "off, nothing logged" if unset == (0, 0) else "on"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", help="the C++ compiler (else CXX, then llvm-mingw's clang++, then clang++, g++ or c++)")
    a = p.parse_args()
    a.cxx = compiler(a.cxx)
    vk = ROOT / "gpu" / "vk"
    src = (vk / "vk_draw.cpp").read_text(encoding="utf-8")
    bank = (vk / "vk_bank.cpp").read_text(encoding="utf-8")
    shader = (vk / "vk_shader.cpp").read_text(encoding="utf-8")
    header = (vk / "vk_shader.h").read_text(encoding="utf-8")
    shader_info = (vk / "eden" / "shader_recompiler" / "shader_info.h").read_text(encoding="utf-8")
    switches = (vk / "switches.def").read_text(encoding="utf-8")

    # ---- the words the rules rely on come from the stage's own bindings (the word path: handles and addresses read through it)
    stage_cbuf = block(shader, "uint32_t stage_cbuf_word(const NvnState& s, const Stage& st, uint32_t index, uint32_t offset) {")
    need("if (index == 0 || index == 2) return driver_bank_word(s, (int)index, st.nvn_stage, offset);" in stage_cbuf,
         "c0 and c2 are not read from the driver banks (vk_shader.cpp stage_cbuf_word)")
    word = block(bank, "uint32_t driver_bank_word(const NvnState& s, int bank, int stage, uint32_t offset) {")
    c2 = block(word, "if (bank == 2) {")
    need(not set(re.findall(r"\bs\.(\w+)", c2)) - {"tex", "img", "samp"}, "c2's words are read from more than tex_gen covers")
    need(c2.rstrip("}").rstrip().endswith("return 0;"), "c2's branch falls through to another bank's words")
    tail = word[word.index("static constexpr uint32_t kSsboTable"):]
    need(set(re.findall(r"\bs\.(\w+)", tail)) == {"ssbo"}, "a graphics stage's c0 words are read from more than ssbo_gen covers")
    need(tail.count("pointer_table(") == 1 and tail.index("if ((stage == 6 || stage == 7)") < tail.index("pointer_table("),
         "the pointer table reaches a stage the storage section is kept for")
    need("if (stage == 5) {" in word[:word.index("static constexpr uint32_t kSsboTable")], "compute's c0 is no longer apart from the graphics stages'")
    replay = (vk / "vk_replay.cpp").read_text(encoding="utf-8")
    need("s.tex_gen[b.stage] = s.bind_gen;" in replay and "if (h.op == NOP_BIND_SSBO) s.ssbo_gen[b.stage] = s.bind_gen;" in replay
         and "for (int k = 0; k < kNvnStages; k++) s.tex_gen[k] = s.bind_gen;" in replay,
         "a binding of textures, samplers, images or storage buffers (or a new pool) does not move its stage's generation")
    texture = (vk / "vk_texture.cpp").read_text(encoding="utf-8")
    later = block(texture, "void destroy_later(Texture& tex, uint64_t completed) {")
    # (since main's #2343 the generation moves in gone_note, which notes the texture that went with it, called first)
    need(later.split("{", 1)[1].lstrip().startswith("gone_note(tex.id);") and
         block(texture, "void gone_note(uint32_t id) {").rstrip().rstrip("}").rstrip().endswith("destroy_gen++;") and
         "return destroy_gen;" in block(texture, "uint64_t texture_destroy_generation() {"),
         "destroy_later does not move the destroy generation before anything else (what a section's texture pointers rely on)")
    erases = [m.start() for m in re.finditer(r"\btextures\.erase\(", texture)]
    need(erases and not re.search(r"\btextures\.(clear|extract|swap)\(|\btextures = ", texture),
         "the texture table lets textures go other than by erase")
    for at in erases:
        need("destroy_later(" in texture[texture.rfind("\n}\n", 0, at):at],
             "a texture leaves the texture table with no destroy_later before it in its function (vk_texture.cpp line %d): "
             "a section's texture pointer could outlive it with the destroy generation unmoved" % (texture.count("\n", 0, at) + 1))

    # ---- draw(): when a section may be kept ----
    draw = block(src, "void draw(VkCommandBuffer cmd, NvnState& s, const DrawArgs& d) {")
    at = draw.index("static const bool sections = desc_sections_on();")
    call = draw.index("build_descriptors(s, p, keep_tex, keep_ssbo);", at)
    cond = draw[at:call]
    for term, why in (
        ("if (sections) {", "the switch"),
        ("!no_reuse", "RX_VK_DESC_REUSE=never"),
        ("cb.desc.valid", "a new recording, or anything else that bound descriptors"),
        ("cb.desc.prog == &p", "another program's draw"),
        ("dw().prog == &p", "a dispatch's build in the writer (issue 640's rule)"),
        ("cb.desc.build == desc_build_no", "a build that was never bound"),
        ("!p.fallback", "the mesh fallback"),
        ("!dump_on()", "a frame dump"),
    ):
        need(term in cond, "a section is kept through " + why + " (not found: " + term + ")")
    need("keep_tex = (sect & kSectTex) && (sect & 0xFF) && desc_tex_kept(s, sect & 0xFF, reg_gen, dgen, slotgen);" in cond,
         "the texture section's check")
    need("keep_ssbo = (sect & kSectSsbo) && (sect >> 8 & 0xFF) && desc_ssbo_kept(s, sect >> 8 & 0xFF);" in cond,
         "the storage section's check")
    asked = draw.index("if (sections) {", at)
    need(at < draw.rfind("if (!same_desc) {", 0, asked) and draw.rfind("const bool same_desc =", 0, asked) <
         draw.rfind("if (!same_desc) {", 0, asked), "the sections are asked about where no descriptor is built")
    bound = draw.index("if (!bind_descriptors(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, p)) SKIP_HERE();", call)
    need("cb.desc.build = desc_build_no" in draw[bound:bound + 400], "the build that was bound is not noted once it is bound")
    need(src.count("desc.build = ") == 1, "the bound build is noted somewhere else too")
    need("gfx_sampled() = draw_sampled();" in draw[call:bound], "the hazards' list is no longer the builder's")
    cmd_bound = block(src, "struct CmdBound {")
    need("bound().reset();" in block(src, "void draw_begin_recording(") and
         "reset_keeping_index();" in block(cmd_bound, "void reset() {") and
         "desc.valid = false" in block(cmd_bound, "void reset_keeping_index() {"),
         "a section could be kept from one recording to the next")
    need("uint64_t build = 0;" in block(src, "struct DescBound {"), "DescBound does not note the build that was bound")

    # ---- the build ----
    build = block(src, "void build_descriptors(const NvnState& s, const Program& p, bool keep_tex = false, bool keep_ssbo = false) {")
    need(src.count("build_descriptors(s, p);") == 1 and src.count("build_descriptors(s, p, keep_tex, keep_ssbo);") == 1,
         "build_descriptors is called from more than draw() (which keeps) and dispatch() (which keeps nothing)")
    head = build[: build.index("out.bufs.reserve(nbuf)")]
    need(src.count("static const bool sections = desc_sections_on();") == 2, "the switch is not read once by the build and once by draw()")
    guard = "if (!sections || out.prog != &p || out.bufs.size() != nbuf || out.imgs.size() != nimg || out.views.size() != nview)"
    need(guard in head and head.index("if (kept != ~0ull) {") < head.index(guard) < head.index("prev->bufs.swap(out.bufs)") <
         head.index("out.reset();"), "a section is taken from a writer that is not this program's whole last build")
    need("keep_tex = keep_ssbo = false;" in head[head.index(guard):head.index(guard) + len(guard) + 60], "the guard keeps nothing back")
    need("const bool refresh = (keep_tex || keep_ssbo) && desc_refresh_on() && out.can_refresh_uniforms(keep_tex, keep_ssbo);" in head,
         "the refresh is taken without a kept section, its switch or its rule")
    need(head.index("const bool refresh =") > head.index(guard), "the refresh is decided before the guard")
    unrefreshed = block(head, "if (!refresh) {")
    need("if (prev) prev->bufs.swap(out.bufs), prev->imgs.swap(out.imgs), prev->views.swap(out.views);" in unrefreshed and
         "out.reset();" in unrefreshed and
         "DescKept* const prev = keep_tex || keep_ssbo ? &desc_prev() : nullptr;" in head,
         "a refresh moves the writer's infos, or a build that is no refresh keeps the writer as it was")
    made_tex = block(head, "if (!keep_tex) {")
    for term in ("desc_fp().clear(), desc_fp_dummy = false;", "desc_fp_on = desc_slotgen_on();",
                 "desc_samp_seen = sampler_registrations_generation();", "desc_destroy_seen = texture_destroy_generation();",
                 "desc_reg_seen = registrations_generation();", "desc_epoch_seen = texture_epoch();",
                 "std::memcpy(desc_tex_gen, s.tex_gen, sizeof desc_tex_gen);", "tex_seen->clear(), desc_tex_dummies = 0;",
                 "draw_sampled().clear();"):
        need(term in made_tex and build.count(term) == 1, "a kept texture section's record is made again (or never made): " + term)
    noted = block(made_tex, "if (sections) {")   # (RX_VK_DESC_SECTIONS=0: the build as it was, nothing noted for the sections)
    for term in ("desc_reg_seen = ", "desc_epoch_seen = ", "desc_tex_gen", "tex_seen->clear()"):
        need(term in noted and term not in made_tex.replace(noted, ""), "the sections' own record is made with the switch off: " + term)
    made_ssbo = block(head, "if (sections && !keep_ssbo) {")
    for term in ("desc_stamp_seen = gpu_bind_stamp();", "std::memcpy(desc_ssbo_gen, s.ssbo_gen, sizeof desc_ssbo_gen);",
                 "desc_ssbo_again = false;"):
        need(term in made_ssbo and build.count(term) == 1, "a kept storage section's record is made again (or never made): " + term)
    first_stage = build.index("for (const Stage& st : p.stages) {\n        const Shader::Info& info")
    need(build.index("desc_stamp_seen = gpu_bind_stamp();") < first_stage, "the stamp is read after a binding")
    refreshed = block(build, "if (refresh) {")
    need(build.index("out.bufs.reserve(nbuf)") < build.index("if (refresh) {") < build.index("auto write = [&]") < first_stage and
         "refresh_uniform_descriptors(s, p, out);" in refreshed and "return;" in refreshed and
         "if (keep_tex) st_dummy_textures += desc_tex_dummies;" in refreshed,
         "the refresh is not the whole build for every section kept (before the first write, after the reserve)")
    need("if (sections && type == VK_DESCRIPTOR_TYPE_STORAGE_BUFFER) out.has_storage_buffers = true;" in block(build, "auto write = [&]"),
         "the writer does not note its storage buffer writes (the refresh would leave them as they were)")
    ubo = build[build.index("for (const auto& d : info.constant_buffer_descriptors) {"):
                build.index("for (const auto& d : info.storage_buffers_descriptors) {")]
    need("keep_" not in ubo and "uniform_range<false>(s, st, d.index + k)" in ubo, "the uniform buffers are not built at every build")
    need("uniform_range<true>(s, st, d.index + k)" in block(src, "void refresh_uniform_descriptors(") and
         src.count("uniform_range<false>(") == 1 and src.count("uniform_range<true>(") == 1,
         "uniform_range is not one copy for the build and one for the refresh (one function called from both is not "
         "inlined into the build, as main's is)")
    loops = (
        ("for (const auto& d : info.storage_buffers_descriptors) {", "auto texel_views = ", "if (keep_ssbo) {", "prev->bufs.begin() + first",
         ("stage_cbuf_word(", "gpu_buffer_bind(", "memory_stamp_gpu(", "gp_table_cover(")),
        ("auto texel_views = ", "texel_views(info.texture_buffer_descriptors", "if (keep_tex) {", "prev->views.begin() + first",
         ("handle_of(", "texel_buffer_view(")),
        ("for (const auto& d : info.texture_descriptors) {", "for (const auto& d : info.image_descriptors) {", "if (keep_tex) {",
         "prev->imgs.begin() + first", ("handle_of(", "texture_view_of(", "sampler_for(")),
        ("for (const auto& d : info.image_descriptors) {", None, "if (keep_tex) {", "prev->imgs.begin() + first",
         ("handle_of(", "texture_view_of(", "texture_written(")),
    )
    for begin, end, keep, copy, lookups in loops:
        loop = build[build.index(begin): build.index(end) if end else len(build)]
        need(keep in loop and copy in loop, "this loop builds a kept section again: " + begin)
        kept = block(loop, keep, unique=False)
        need(copy in kept and "out.writes.push_back(w);" in kept and "continue;" in kept,
             "a kept section's write is not made from the last build's infos: " + begin)
        for lookup in lookups:
            need(loop.index(keep) < loop.index(lookup), "a kept section looks something up (" + lookup + "): " + begin)
    need("if (sections && view && tex) tex_seen->push_back({tex, tex->gpu_written});" in build,
         "the textures a section resolved are not noted with whether the GPU wrote them")
    need("desc_tex_dummies += handle != 0" in build and build.rstrip().rstrip("}").rstrip().endswith(
        "if (keep_tex) st_dummy_textures += desc_tex_dummies;"), "a kept section's dummies are not counted as a build counts them")
    need("desc_ssbo_again = true;" in block(build, "if (addr && plausible && !b) {"), "a storage buffer that came out unbound is kept")
    cover = build.index("if (b) gp_table_cover(p.key, st, base, n, b);")
    need("if (sections && page_table_cover_wanted(base, false)) desc_ssbo_again = true;" in build[cover:cover + 500],
         "a storage buffer in a virtual pool is kept (gp_table_cover looks at its pages at every binding)")

    # ---- RX_VK_DESC_SECTIONS unset or 0: main's build. No statement of the build or of draw() that names the sections' own
    # state may run: each is under the switch or a kept section (which the switch alone lets be) ----
    for name, code in (("build_descriptors", build), ("draw()", draw)):
        bad = off_path_unguarded(code)
        need(not bad, "%s does the sections' work with the switch off: %s" % (name, "; ".join(bad)))

    # ---- the program's word, the switches' rows, the log ----
    need("mutable std::atomic<uint32_t> desc_sections{~0u};" in header, "Program::desc_sections must start as ~0 (not worked out)")
    need("desc_sections_report(frames)" in block(src, "void draw_skip_report("), "the frame log has no line for the sections")
    need("SW(RX_VK_DESC_SECTIONS, attempt, bool," in switches, "gpu/vk/switches.def has no attempt row for RX_VK_DESC_SECTIONS")
    need("SW(RX_VK_DESC_REFRESH, kill, bool," in switches, "gpu/vk/switches.def has no kill row for RX_VK_DESC_REFRESH")
    need(all(name in block(src, "bool desc_sections_on() {") for name in WHOLE), "the sections' reader does not name every WHOLE switch")

    fixture = (FIXTURE.replace("@FIELD@", "mutable std::atomic<uint32_t> desc_sections{~0u};")
               .replace("@FP@", between(src, "TLS_OBJECT(desc_fp, std::vector<uint64_t>)", "void desc_fp_note("))
               .replace("@KSECT@", between(src, "constexpr uint32_t kSectTex", "\n"))
               .replace("@C2@", block(src, "bool desc_handle_in_c2("))
               .replace("@C0@", block(src, "bool desc_ssbo_in_c0("))
               .replace("@SIMTURF@", between(shader_info, "inline constexpr u32 kSimTurfStorageBit", "\n"))
               .replace("@OF@", block(src, "uint32_t desc_sections_of("))
               .replace("@RECORD@", between(src, "thread_local uint64_t desc_build_no", "// (draws that built descriptors;"))
               .replace("@TEXKEPT@", block(src, "bool desc_tex_kept("))
               .replace("@SSBOKEPT@", block(src, "bool desc_ssbo_kept("))
               .replace("@WRITER@", block(src, "struct DescWriter {"))
               .replace("@REFRESH@", block(src, "void refresh_uniform_descriptors(")))
    with tempfile.TemporaryDirectory(prefix="desc-sections-") as tmp:
        c, exe = Path(tmp) / "fixture.cpp", exe_name(tmp, "fixture")
        c.write_text(fixture, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)], check=True, timeout=120)
        subprocess.run([str(exe)], check=True, timeout=60)
        check_switches(a.cxx, src, tmp)
    print("PASS: a draw's texture and storage sections are kept only where building them again gives the same")


if __name__ == "__main__":
    main()
