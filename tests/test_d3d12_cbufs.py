"""The Direct3D 12 back end copies a draw's constant buffers as far as its stages read them, and keeps the driver banks it made
for the open command list while their bindings stand.

gpu/d3d12/d3d_draw.cpp's constant_buffer copies a stage's constant buffers into the upload ring for each draw: c0 and c2 the
driver's banks (driver_bank), c1 the program's own constants, c3.. its uniform buffers (docs/d3d12.md section 4.1). cbuf_used,
driver_bank and constant_buffer are cut out of the source and run here on stand-ins for the bound state, the stages, the ring
and guest memory. The ring writes over each list's room once the list is sent, as the GPU's room is taken again, so a bank
kept past its list reads that. After each call the bytes at the place given must be what the state makes now, in room the
open list took, as long as the view (the size given, rounded up to 256). Then:
  - sizes: a bank as far as the stage reads it (rounded up to 16), a global fallback's descriptor words in; a uniform buffer
    as far as the stage reads it, at most as bound, the whole bound buffer when the stage has no count;
  - kept: c2 across a uniform buffer's bind (its textures stand), c0 across a texture's bind (its storage buffers stand), a
    compute stage's c0 while nothing is bound anew and its grid is the same; one made again that comes out the same;
  - not kept: past a list sent; across another queue's state; for a state never bound (generation 0); for a compute grid
    that changed; for a longer read than the kept bank was checked for, after it was kept for a shorter one;
  - RX_D3D12_WHOLE_CBUFS=1: each copied whole; RX_D3D12_NO_BANK_CACHE=1: each bank made and copied for each draw.
    RX_D3D12_WHOLE_CBUFS as HOS_AB flips it (list_switches, cut here too: the host's ab_value answering 1 and 0 by turns):
    the random run below, its lists taking turns at each value, each list asking once.
The open list's copies of a uniform buffer's range (cbuf_copy_slot, RX_D3D12_CBUF_DEDUP; cut from struct CbufCopy on): a
draw that binds a range a draw of the same list copied is given that copy; it is copied again once the list was sent, a CPU
write collected over it, a write of the op stream over it (cbuf_stream_write), a write the retirer made over it once the GPU
passed an earlier submit's work (cbuf_retired_note, from another thread), the virtual pool it lies in mapped pages
elsewhere, for another size of it, and for the draw RX_D3D12_WATCH_WRITES watches. A random run of draws, collected writes,
stream writes, retired writes, mappings and sends then checks that the bytes at each place given are what guest memory holds
now, in the open list's room: with the switch at 1 (the default), 0 (a copy for every draw) and 2 (a copy for every draw all
the same, compared with the list's first: a write no collection saw is counted). homes_stream_write tells the copies of each
write of the op stream, each op of the replay that writes guest memory in the stream tells homes_stream_write, and the
retirer tells them of each copy, clear and event word it writes (read here).
And the replay keeps the generations the banks are kept by (gpu/d3d12/d3d_replay.cpp bind, read here): a texture, sampler or
image bind moves the stage's tex_gen, a storage buffer bind its ssbo_gen, a texture or sampler pool every stage's tex_gen,
each from the one clock; and a graphics stage's c2 is made from its textures, samplers and images alone, its c0 from its
storage buffers (gpu/d3d12/d3d_bank.cpp driver_bank_word).

    python -I -B tests/test_d3d12_cbufs.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
REPLAY = ROOT / "gpu" / "d3d12" / "d3d_replay.cpp"
BANK = ROOT / "gpu" / "d3d12" / "d3d_bank.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <mutex>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <string>
#include <vector>

#include "vk_api.h"

namespace Shader {
struct StorageBufferDescriptor {
    uint32_t cbuf_index = 0, cbuf_offset = 0, count = 1;
};
struct Info {
    std::array<uint32_t, 18> constant_buffer_used_sizes{};
    bool uses_global_memory = false;
    std::vector<StorageBufferDescriptor> storage_buffers_descriptors;
};
}  // namespace Shader

namespace d3d {
using D3D12_GPU_VIRTUAL_ADDRESS = uint64_t;
constexpr int kNvnStages = 8;
%(bank_bytes)s;
struct nvn_p_bind_buf {
    int stage = 0, index = 0;
    uint64_t addr = 0, size = 0;
};
// The bound state as the banks see it: a stage's textures (near: the first 0x400 bytes of c2, far: the rest), its storage
// buffers (c0 the same), and compute's other bindings (its program, push constants)
struct State {
    uint64_t bind_gen = 0, tex_gen[kNvnStages]{}, ssbo_gen[kNvnStages]{};
    uint32_t grid[3]{};
    nvn_p_bind_buf ubo[kNvnStages][16]{};
    uint32_t tex_near[kNvnStages]{}, tex_far[kNvnStages]{}, ssbo_near[kNvnStages]{}, ssbo_far[kNvnStages]{}, other = 0;
};
struct Stage {
    int nvn_stage = 0;
    Shader::Info info;
    std::vector<uint8_t> c1;
};

// ---- the upload ring: the open list's room; a list sent is written over (the GPU done with it, its room taken again)
std::vector<uint8_t> ring(64u << 20);
constexpr uint64_t kRingVa = 0x100000000ull;
uint64_t ring_at = 0, flushes = 0;
std::atomic<int> memos_now{7};   // (d3d_draw.cpp's: list_switches sets it)
bool ring_full = false;
struct Taken {
    uint64_t list, at, n;
};
std::vector<Taken> taken;
uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {
    if (ring_full) return nullptr;
    ring_at = (ring_at + align - 1) / align * align;
    if (ring_at + n > ring.size()) {
        printf("FAIL: the stand-in ring is full\n");
        exit(1);
    }
    *va = kRingVa + ring_at;
    taken.push_back({flushes, ring_at, n});
    std::memset(ring.data() + ring_at, 0xEE, n);   // (what was there: not the bank)
    uint8_t* p = ring.data() + ring_at;
    ring_at += n;
    return p;
}
void send_list() {
    for (const Taken& t : taken)
        if (t.list == flushes) std::memset(ring.data() + t.at, 0xCD, t.n);
    flushes++;
}

std::string mode;   // (the run's switches: "whole", "nocache"; "flip": the host's A/B flips RX_D3D12_WHOLE_CBUFS)
bool env_on(const char* name) {
    return (!strcmp(name, "RX_D3D12_WHOLE_CBUFS") && mode == "whole") || (!strcmp(name, "RX_D3D12_NO_BANK_CACHE") && mode == "nocache");
}
int env_int(const char*, int otherwise) { return otherwise; }   // (the run's other switches unset: RX_D3D12_MIRRORS' default)
// The host (gpu/vk/vk_api.h): of version 0, no A/B, but in "flip", where its ab_value (HOS_AB, interface 36) answers
// RX_D3D12_WHOLE_CBUFS with 1 and 0 by turns: a value a list as list_switches asks, each list asked once
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
std::set<uint64_t> flip_lists;   // (the lists asked: flushes)
int flip_twice = 0, flip_answer = 0;
int flip_ab_value(const char* name, int normal) {
    if (strcmp(name, "RX_D3D12_WHOLE_CBUFS")) return normal;
    flip_twice += !flip_lists.insert(flushes).second;
    return flip_answer ^= 1;
}
%(list_switches)s

// ---- the banks as made from the state (gpu/d3d12/d3d_bank.cpp's contract: c2 from the stage's textures, c0 from its storage
//      buffers; compute's, task's and mesh's c0 from their other bindings and compute's from its grid too)
int fills = 0;
uint32_t bank_word(const State& s, int bank, int stage, uint32_t off) {
    uint32_t v = bank == 2 ? (off < 0x400 ? s.tex_near[stage] : s.tex_far[stage]) * 2654435761u
                           : (off < 0x400 ? s.ssbo_near[stage] : s.ssbo_far[stage]) * 40503u;
    if (bank == 0 && stage > 4) v ^= s.other * 0x9E3779B1u;
    if (bank == 0 && stage == 5) v ^= s.grid[0] * 7u + s.grid[1] * 131u + s.grid[2] * 8191u;
    return v ^ (off * 2246822519u) ^ ((uint32_t)bank << 28) ^ ((uint32_t)stage << 24);
}
void driver_bank_fill(const State& s, int bank, int stage, uint8_t* d, uint32_t n) {
    fills++;
    for (uint32_t off = 0; off + 4 <= n; off += 4) {
        const uint32_t w = bank_word(s, bank, stage, off);
        std::memcpy(d + off, &w, 4);
    }
}

// ---- guest memory, for the uniform buffers; and a virtual pool's (from 1 TB), its pages mapped elsewhere now and then
std::vector<uint8_t> memory(1u << 20), vmemory(1u << 18);
constexpr uint64_t kGuest = 0x200000000ull, kVirt = (1ull << 40) + 0x10000;
std::vector<uint64_t> ub_reads;
uint8_t* guest_at(uint64_t gpu, uint64_t n) {
    if (gpu >= kGuest && gpu - kGuest + n <= memory.size()) return memory.data() + (gpu - kGuest);
    if (gpu >= kVirt && gpu - kVirt + n <= vmemory.size()) return vmemory.data() + (gpu - kVirt);
    printf("FAIL: a uniform buffer read past the stand-in's memory: %%#llx + %%#llx\n", (unsigned long long)gpu,
           (unsigned long long)n);
    exit(1);
}
void ub_read(uint64_t gpu, void* out, size_t n) {
    ub_reads.push_back(n);
    std::memcpy(out, guest_at(gpu, n), n);
}
// The CPU's writes as the submits collect them (gpu/d3d12/d3d_memory.cpp): each page written stamped with the generation of
// the collection that found it
uint32_t gen_now = 1, vmap_now = 7;
std::vector<uint32_t> page_gen((1u << 20) >> 12), vpage_gen((1u << 18) >> 12);
std::vector<std::pair<bool, uint64_t>> unseen;   // (the pages written since the last collection: in the virtual pool?, page)
uint32_t memory_generation() { return gen_now; }
uint32_t vmap_generation() { return vmap_now; }
bool storage_written_since(uint64_t gpu, uint64_t size, uint32_t gen) {
    const bool v = gpu >= kVirt;
    const std::vector<uint32_t>& pages = v ? vpage_gen : page_gen;
    const uint64_t off = gpu - (v ? kVirt : kGuest);
    for (uint64_t p = off >> 12; p <= (off + size - 1) >> 12; p++)
        if (pages.at(p) > gen) return true;
    return false;
}
void logf(const char*, ...) {}
bool watch_writes_here = false;
void watch_cbuf(uint32_t, uint64_t, uint64_t, const uint8_t*) {}
enum CopyKind { kCopyVertices, kCopyIndices, kCopyCbufs, kCopyKinds };   // (RX_D3D12_COPY_CENSUS's count: off here)
void copy_census_add(int, uint64_t, uint64_t) {}
std::string* dlog = nullptr;

%(cbuf_used)s
%(bank_cache)s;
BankCache bank_cache[2][kNvnStages];
int64_t st_banks_made = 0, st_banks_kept = 0, st_banks_same = 0;
%(driver_bank)s
%(cbuf_dedup)s
%(constant_buffer)s

// ---- the replay's binds, as gpu/d3d12/d3d_replay.cpp bind keeps the generations (the Python part reads it)
uint64_t bind_clock = 0;
void bind_tex(State& s, int stage, uint32_t near, uint32_t far) {
    if (s.tex_near[stage] == near && s.tex_far[stage] == far) return;
    s.tex_near[stage] = near, s.tex_far[stage] = far;
    s.bind_gen = ++bind_clock, s.tex_gen[stage] = s.bind_gen;
}
void bind_ssbo(State& s, int stage, uint32_t near, uint32_t far) {
    if (s.ssbo_near[stage] == near && s.ssbo_far[stage] == far) return;
    s.ssbo_near[stage] = near, s.ssbo_far[stage] = far;
    s.bind_gen = ++bind_clock, s.ssbo_gen[stage] = s.bind_gen;
}
void bind_ubo(State& s, int stage, int index, uint64_t addr, uint64_t size) {
    nvn_p_bind_buf& u = s.ubo[stage][index];
    if (u.addr == addr && u.size == size) return;
    u.stage = stage, u.index = index, u.addr = addr, u.size = size;
    s.bind_gen = ++bind_clock;
}
void bind_other(State& s, uint32_t v) {   // (a program bound, push constants)
    s.other = v;
    s.bind_gen = ++bind_clock;
}

// ---- what changes guest memory: the CPU's writes (found by the next collection, at a submit), the op stream's (in its order,
//      told to homes_stream_write, whose first line is cbuf_stream_write: read below), a virtual pool's pages mapped elsewhere
void cpu_write(uint64_t gpu, uint64_t n, uint8_t seed) {
    uint8_t* p = guest_at(gpu, n);
    for (uint64_t i = 0; i < n; i++) p[i] = (uint8_t)(seed + i * 13);
    const bool v = gpu >= kVirt;
    const uint64_t off = gpu - (v ? kVirt : kGuest);
    for (uint64_t pg = off >> 12; pg <= (off + n - 1) >> 12; pg++) unseen.push_back({v, pg});
}
void collect() {
    if (unseen.empty()) return;
    gen_now++;
    for (const auto& [v, pg] : unseen) (v ? vpage_gen : page_gen).at(pg) = gen_now;
    unseen.clear();
}
void stream_write(uint64_t gpu, uint64_t n, uint8_t seed) {   // (a uniform update, a buffer copy or clear)
    cbuf_stream_write(gpu, n);
    uint8_t* p = guest_at(gpu, n);
    for (uint64_t i = 0; i < n; i++) p[i] = (uint8_t)(seed ^ (i * 29));
}
void remap(uint8_t seed) {
    vmap_now++;
    for (size_t i = 0; i < vmemory.size(); i++) vmemory[i] = (uint8_t)(seed + i * 3);
}
void retired_write(uint64_t gpu, uint64_t n, uint8_t seed) {   // (an earlier submit's buffer copy or clear, once the GPU passed it)
    uint8_t* p = guest_at(gpu, n);
    for (uint64_t i = 0; i < n; i++) p[i] = (uint8_t)(seed * 5 + i);
    cbuf_retired_note(gpu, n);
}

int bad = 0;
#define EXPECT(c, ...)                         \
    do {                                       \
        if (!(c)) {                            \
            bad++;                             \
            printf("FAIL [%%s]: ", mode.c_str()); \
            printf(__VA_ARGS__);               \
            printf("\n");                      \
        }                                      \
    } while (0)

/// constant_buffer's bank checked: its size, its bytes as the state makes them now, its place the open list's, as long as its view
uint64_t bank(const State& s, const Stage& st, uint32_t index, uint32_t want, const char* what) {
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;
    uint32_t size = 0;
    const bool ok = constant_buffer(s, st, index, &va, &size);
    EXPECT(ok, "%%s: no bank", what);
    if (!ok) return 0;
    EXPECT(size == want, "%%s: %%#x bytes, not %%#x", what, size, want);
    std::vector<uint8_t> now(kBankBytes);
    driver_bank_fill(s, (int)index, st.nvn_stage, now.data(), size);
    fills--;   // (the check's own)
    const bool same = va >= kRingVa && va - kRingVa + size <= ring.size() && !std::memcmp(ring.data() + (va - kRingVa), now.data(), size);
    EXPECT(same, "%%s: the bytes at its place are not the bank the state makes now", what);
    bool open = false;
    for (const Taken& t : taken)
        open |= t.list == flushes && va - kRingVa >= t.at && va - kRingVa + ((size + 255) & ~255u) <= t.at + t.n;
    EXPECT(open, "%%s: its place is not in room the open list took, as long as its view", what);
    return va;
}

/// a uniform buffer checked: its size, the bytes at its place guest memory's now, its place in room the open list took, as
/// long as its view; *read: guest memory was read for it (one read, of its size), not the open list's copy given
uint64_t cb(const State& s, const Stage& st, uint32_t index, uint32_t want, bool* read, const char* what) {
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;
    uint32_t size = 0;
    const size_t reads = ub_reads.size();
    const bool ok = constant_buffer(s, st, index, &va, &size);
    *read = ub_reads.size() > reads;
    EXPECT(ok, "%%s: no copy", what);
    if (!ok) return 0;
    EXPECT(size == want, "%%s: %%#x bytes, not %%#x", what, size, want);
    EXPECT(ub_reads.size() - reads <= 1 && (!*read || ub_reads.back() == want), "%%s: %%zu reads of guest memory, the last %%#llx bytes",
           what, ub_reads.size() - reads, (unsigned long long)(*read ? ub_reads.back() : 0));
    const nvn_p_bind_buf& u = s.ubo[st.nvn_stage][index - 3];
    EXPECT(va >= kRingVa && va - kRingVa + size <= ring.size() && !std::memcmp(ring.data() + (va - kRingVa), guest_at(u.addr, size), size),
           "%%s: the bytes at its place are not guest memory's now", what);
    bool open = false;
    for (const Taken& t : taken)
        open |= t.list == flushes && va - kRingVa >= t.at && va - kRingVa + ((size + 255) & ~255u) <= t.at + t.n;
    EXPECT(open, "%%s: its place is not in room the open list took, as long as its view", what);
    return va;
}
void ubo(const State& s, const Stage& st, uint32_t index, uint32_t want, const char* what) {
    bool read = false;
    cb(s, st, index, want, &read, what);
    EXPECT(read || cbuf_dedup_mode() == 1, "%%s: guest memory not read, RX_D3D12_CBUF_DEDUP=%%d", what, cbuf_dedup_mode());
}
/// a draw's uniform buffer checked (cb): with RX_D3D12_CBUF_DEDUP=1 given the open list's copy `earlier`, not read; 0 and 2,
/// or a watched draw: read and copied anew
uint64_t given(const State& s, const Stage& st, uint32_t index, uint32_t want, uint64_t earlier, const char* what) {
    bool read = false;
    const uint64_t va = cb(s, st, index, want, &read, what);
    if (cbuf_dedup_mode() != 1 || watch_writes_here)
        EXPECT(read && va != earlier, "%%s: not copied anew (RX_D3D12_CBUF_DEDUP=%%d)", what, cbuf_dedup_mode());
    else
        EXPECT(!read && va == earlier, "%%s: not given the open list's copy of the range", what);
    return va;
}
/// a draw's uniform buffer checked (cb): read and copied anew, the open list's copy `earlier` no longer what the range holds
uint64_t copied(const State& s, const Stage& st, uint32_t index, uint32_t want, uint64_t earlier, const char* what) {
    bool read = false;
    const uint64_t va = cb(s, st, index, want, &read, what);
    EXPECT(read && va != earlier, "%%s: given the open list's copy of the range, which no longer holds what the range does", what);
    return va;
}

/// The open list's copies of the uniform buffers (cbuf_copy_slot), case by case
void dedup_cases() {
    const bool whole = mode == "whole";
    const int dedup = cbuf_dedup_mode();
    State a;
    Stage fs, vs;
    fs.nvn_stage = 1, vs.nvn_stage = 0;
    fs.info.constant_buffer_used_sizes[3] = 0x100;
    fs.info.constant_buffer_used_sizes[4] = 0x40;
    vs.info.constant_buffer_used_sizes[3] = 0x100;
    const uint64_t r = kGuest + 0x8000;   // (the range: its page, the page before and the three after are the cases' own)
    const uint32_t n = whole ? 0x1000 : 0x100;
    bool read = false;
    send_list();
    bind_ubo(a, 1, 0, r, 0x1000);
    uint64_t was = cb(a, fs, 3, n, &read, "a range's first copy in the list");
    EXPECT(read, "a range's first copy in the list: guest memory not read");
    given(a, fs, 3, n, was, "the range again");

    // the range bound to another stage: given; its address with another size: copied
    bind_ubo(a, 0, 0, r, 0x1000);
    given(a, vs, 3, n, was, "the range bound to another stage");
    if (!whole) {
        bind_ubo(a, 1, 1, r, 0x1000);
        copied(a, fs, 4, 0x40, was, "the range's address with another size");
    }

    // a CPU write collected elsewhere: given; over the range: copied, and that copy given after
    cpu_write(r + 0x2000, 0x10, 1), collect();
    given(a, fs, 3, n, was, "after a CPU write elsewhere");
    cpu_write(r + 0x20, 4, 2), collect();
    was = copied(a, fs, 3, n, was, "after a CPU write over the range");
    given(a, fs, 3, n, was, "the range's new copy again");

    // a stream write that ends where the range starts, and a few elsewhere: given; one over its last byte: copied
    stream_write(r - 0x10, 0x10, 3);
    for (int i = 0; i < 8; i++) stream_write(r + 0x3000 + i * 0x10, 0x10, (uint8_t)i);
    given(a, fs, 3, n, was, "after stream writes beside the range");
    stream_write(r + n - 1, 1, 4);
    was = copied(a, fs, 3, n, was, "after a stream write over the range's last byte");
    for (int i = 0; i < 300; i++) stream_write(r + 0x3000 + (i %% 64) * 0x10, 0x10, (uint8_t)i);   // (many: looked through or not)
    was = cb(a, fs, 3, n, &read, "after many stream writes elsewhere");

    // a write the retirer made elsewhere: given; one over the range's first byte: copied; more than the retirer's ring keeps,
    // all elsewhere: right either way
    retired_write(r + n, 0x10, 6);
    given(a, fs, 3, n, was, "after a retired write beside the range");
    retired_write(r, 1, 7);
    was = copied(a, fs, 3, n, was, "after a retired write over the range's first byte");
    for (int i = 0; i < 300; i++) retired_write(r + 0x3000 + (i %% 64) * 0x10, 0x10, (uint8_t)i);
    was = cb(a, fs, 3, n, &read, "after many retired writes elsewhere");

    // the draw RX_D3D12_WATCH_WRITES watches: copied; the copy before it given after it
    watch_writes_here = true;
    copied(a, fs, 3, n, was, "a watched draw");
    watch_writes_here = false;
    given(a, fs, 3, n, was, "the range after a watched draw");

    // a full ring: the list's copy given all the same; a range not copied yet refused
    {
        ring_full = true;
        D3D12_GPU_VIRTUAL_ADDRESS va = 0;
        uint32_t size = 0;
        const bool ok = constant_buffer(a, fs, 3, &va, &size);
        if (dedup == 1) EXPECT(ok && va == was, "the open list's copy refused for a full ring");
        else EXPECT(!ok, "a uniform buffer copied with no room in the ring");
        bind_ubo(a, 1, 0, r + 0x100, 0x1000);
        EXPECT(!constant_buffer(a, fs, 3, &va, &size), "a range not copied yet given with no room in the ring");
        ring_full = false;
        bind_ubo(a, 1, 0, r, 0x1000);
    }

    // RX_D3D12_CBUF_DEDUP=2: a write no collection saw is counted
    if (dedup == 2) {
        const int64_t differ = st_cbuf_differ;
        cpu_write(r + 0x40, 4, 5);
        cb(a, fs, 3, n, &read, "after a write no collection saw");
        EXPECT(st_cbuf_differ == differ + 1, "a copy that differs from the list's first: counted %%lld times, not once",
               (long long)(st_cbuf_differ - differ));
        collect();
        cb(a, fs, 3, n, &read, "after the collection");
    }

    // the list sent: copied
    send_list();
    was = copied(a, fs, 3, n, was, "the range in the next list");

    // in a virtual pool: given while its pages stand, and after a CPU write collected elsewhere in the pool; copied after a CPU
    // write over it, and after the pool's pages were mapped elsewhere (a range outside the pool given still)
    fs.info.constant_buffer_used_sizes[5] = 0x80;
    const uint32_t nv = whole ? 0x1000 : 0x80;
    bind_ubo(a, 1, 2, kVirt + 0x1000, 0x1000);
    uint64_t vwas = cb(a, fs, 5, nv, &read, "a virtual pool's range");
    given(a, fs, 5, nv, vwas, "the virtual pool's range again");
    cpu_write(kVirt + 0x8000, 4, 6), collect();
    given(a, fs, 5, nv, vwas, "after a CPU write elsewhere in the pool");
    cpu_write(kVirt + 0x1004, 4, 7), collect();
    vwas = copied(a, fs, 5, nv, vwas, "after a CPU write over the virtual pool's range");
    remap(9);
    copied(a, fs, 5, nv, vwas, "after the virtual pool's pages were mapped elsewhere");
    given(a, fs, 3, n, was, "a range outside the pool after its mapping");

    // more ranges in a list than the table holds: each draw's bytes guest memory's all the same, and most given the second time;
    // then each address read further (a slot of the shorter copy met on the way is not the range: some are, in a full table)
    send_list();
    Stage many = fs;
    many.info.constant_buffer_used_sizes[3] = 0x10;
    int first = 0, second = 0;
    for (int pass = 0; pass < 3; pass++) {
        if (pass == 2) many.info.constant_buffer_used_sizes[3] = 0x20;
        for (int i = 0; i < 5000; i++) {
            bind_ubo(a, 1, 0, kGuest + 0x40000 + i * 0x40, 0x40);
            cb(a, many, 3, whole ? 0x40 : pass == 2 ? 0x20 : 0x10, &read, "one of 5000 ranges in a list");
            if (pass < 2) (pass ? second : first) += !read;
        }
    }
    EXPECT(first == 0, "5000 ranges: %%d given before any was copied", first);
    if (dedup == 1) EXPECT(second > 3000, "5000 ranges: %%d given the second time", second);
}

/// The open list's RX_D3D12_WHOLE_CBUFS: the mode's; in "flip", what list_switches read for the list, tallied by value
int flip_draws[2] = {0, 0};
bool whole_now() {
    if (mode != "flip") return mode == "whole";
    const bool w = list_switches().whole_cbufs;
    flip_draws[w]++;
    return w;
}

/// A random run of draws, collected CPU writes, stream writes, mappings and sends: the bytes at each draw's place are what guest
/// memory holds now
void dedup_random() {
    State a;
    Stage st[2];
    st[0].nvn_stage = 0, st[1].nvn_stage = 1;
    struct Range {
        uint64_t addr, size;
        uint32_t used;
    };
    const Range ranges[] = {
        {kGuest + 0x10000, 0x100, 0x100}, {kGuest + 0x10000, 0x100, 0x40}, {kGuest + 0x10080, 0x80, 0x80},
        {kGuest + 0x11000, 0x400, 0x200}, {kGuest + 0x11000, 0x400, 0x400}, {kGuest + 0x12FF0, 0x40, 0x20},   // (across a page)
        {kGuest + 0x14000, 0x2000, 0},    {kVirt + 0x100, 0x200, 0x200},   {kVirt + 0x10100, 0x100, 0x80},
    };
    const size_t kinds = sizeof ranges / sizeof ranges[0];
    uint64_t x = 0x2545F4914F6CDD1Dull;
    const auto rnd = [&](uint64_t m) {
        x ^= x << 13, x ^= x >> 7, x ^= x << 17;
        return x %% m;
    };
    int draws = 0, given_n = 0;
    send_list();
    for (int i = 0; i < 6000; i++) {
        const uint64_t what = rnd(100);
        const Range& g = ranges[rnd(kinds)];
        if (what < 70) {
            Stage& s = st[rnd(2)];
            const uint32_t index = 3 + (uint32_t)rnd(3);
            s.info.constant_buffer_used_sizes[index] = g.used;
            bind_ubo(a, s.nvn_stage, (int)index - 3, g.addr, g.size);
            const uint64_t used = whole_now() ? 0 : g.used;
            const uint32_t want = (uint32_t)(used ? std::min<uint64_t>(std::max<uint64_t>(used, 16), g.size) : g.size);
            bool read = false;
            cb(a, s, index, want, &read, "a draw of the random run");
            draws++, given_n += !read;
        } else if (what < 80) {
            cpu_write(g.addr + rnd(g.size), 1 + rnd(8), (uint8_t)rnd(256));
            collect();
        } else if (what < 93) {
            const uint64_t at = g.addr + rnd(g.size + 32) - 16;   // (over the range, or just beside it)
            if (rnd(2)) stream_write(at, 1 + rnd(24), (uint8_t)rnd(256));
            else retired_write(at, 1 + rnd(24), (uint8_t)rnd(256));
        } else if (what < 96) {
            remap((uint8_t)rnd(256));
        } else {
            send_list();
        }
    }
    if (cbuf_dedup_mode() == 1) EXPECT(given_n > draws / 4, "the random run: %%d of %%d draws given the open list's copy", given_n, draws);
    else EXPECT(given_n == 0, "the random run: %%d draws not read, RX_D3D12_CBUF_DEDUP=%%d", given_n, cbuf_dedup_mode());
}

void run() {
    const bool whole = mode == "whole", nocache = mode == "nocache";
    for (size_t i = 0; i < memory.size(); i++) memory[i] = (uint8_t)(i * 7 + 3);
    State a, b;
    Stage vs, fs, cs, ms;
    vs.nvn_stage = 0, fs.nvn_stage = 1, cs.nvn_stage = 5, ms.nvn_stage = 7;
    fs.info.constant_buffer_used_sizes[2] = 0x150;   // (a fragment stage's textures, as far as 0x150 of c2)
    fs.info.constant_buffer_used_sizes[0] = 0x44;    // (its storage buffers' table: 0x44 rounds to 0x50)
    vs.info.constant_buffer_used_sizes[0] = 0x200;
    cs.info.constant_buffer_used_sizes[0] = 0x40;
    ms.info.constant_buffer_used_sizes[0] = 0x8B0;
    const auto n = [&](uint32_t used) { return whole ? kBankBytes : used; };
    bind_tex(a, 1, 7, 70), bind_ssbo(a, 1, 3, 30), bind_ssbo(a, 0, 4, 40);

    // sizes: as far as the stage reads, rounded up to 16; the room the view's
    int f = fills;
    const uint64_t c2 = bank(a, fs, 2, n(0x150), "a fragment stage's c2");
    EXPECT(fills == f + 1, "the first c2: %%d fills, not 1", fills - f);
    EXPECT(!taken.empty() && taken.back().n == (whole ? kBankBytes : 0x200), "c2's room: %%#llx bytes, not the view's",
           (unsigned long long)(taken.empty() ? 0 : taken.back().n));
    bank(a, fs, 0, n(0x50), "a fragment stage's c0 (0x44 read: 0x50)");

    // kept: c2 across a uniform buffer's bind, c0 across a texture's bind
    bind_ubo(a, 1, 0, kGuest + 0x1000, 0x100);
    f = fills;
    const uint64_t c2_again = bank(a, fs, 2, n(0x150), "c2 after a uniform buffer's bind");
    if (!nocache) {
        EXPECT(c2_again == c2, "c2 not kept across a uniform buffer's bind");
        EXPECT(fills == f, "c2 made again though its textures stand");
    } else {
        EXPECT(c2_again != c2 && fills == f + 1, "RX_D3D12_NO_BANK_CACHE=1: c2 not made and copied again");
    }
    const uint64_t c0 = bank(a, fs, 0, n(0x50), "c0 before a texture's bind");
    bind_tex(a, 1, 8, 70);
    f = fills;
    const uint64_t c0_again = bank(a, fs, 0, n(0x50), "c0 after a texture's bind");
    if (!nocache) EXPECT(c0_again == c0 && fills == f, "c0 not kept across a texture's bind");
    const uint64_t c2_new = bank(a, fs, 2, n(0x150), "c2 after its textures changed");
    EXPECT(c2_new != c2, "c2 kept though its textures changed");

    // made again the same: a texture past what the stage reads changes; then a longer read must not take the shorter check
    // for the whole bank (the far texture changed after the long one was made)
    const uint64_t long_c2 = [&] {
        Stage longer = fs;
        longer.info.constant_buffer_used_sizes[2] = 0x600;
        return bank(a, longer, 2, n(0x600), "c2 read as far as 0x600");
    }();
    bind_tex(a, 1, 8, 71);   // (beyond 0x400 only)
    f = fills;
    const uint64_t short_c2 = bank(a, fs, 2, n(0x150), "c2 read as far as 0x150, a far texture changed");
    if (!nocache && !whole) {
        EXPECT(short_c2 == long_c2 && fills == f + 1, "a bank made again the same did not take the kept one's place");
    }
    {
        Stage longer = fs;
        longer.info.constant_buffer_used_sizes[2] = 0x600;
        bank(a, longer, 2, n(0x600), "c2 read as far as 0x600 again, after the far texture changed");
    }

    // not kept past a list sent
    const uint64_t before_send = bank(a, fs, 2, n(0x150), "c2 before the list is sent");
    send_list();
    const uint64_t after_send = bank(a, fs, 2, n(0x150), "c2 after the list was sent");
    EXPECT(after_send != before_send, "c2 kept past the list it was copied for");

    // another queue's state: its own banks
    bind_tex(b, 1, 99, 990);
    for (int i = 0; i < 3; i++) {
        bank(a, fs, 2, n(0x150), "c2 of queue a, between queue b's");
        bank(b, fs, 2, n(0x150), "c2 of queue b, between queue a's");
    }

    // a state never bound (generation 0), as another queue's state at the same place would be
    {
        State z;
        z.tex_near[1] = 5;
        bank(z, fs, 2, n(0x150), "c2 of a state never bound");
        z = State{};
        z.tex_near[1] = 6;
        bank(z, fs, 2, n(0x150), "c2 of another state never bound, at the same place");
    }

    // compute: kept while nothing is bound anew and its grid is the same
    a.grid[0] = 1, a.grid[1] = 1, a.grid[2] = 1;
    const uint64_t g1 = bank(a, cs, 0, n(0x40), "compute's c0, grid 1x1x1");
    f = fills;
    const uint64_t g1_again = bank(a, cs, 0, n(0x40), "compute's c0, the same dispatch again");
    if (!nocache) EXPECT(g1_again == g1 && fills == f, "compute's c0 not kept for the same dispatch");
    a.grid[0] = 2;
    const uint64_t g2 = bank(a, cs, 0, n(0x40), "compute's c0, grid 2x1x1");
    EXPECT(g2 != g1, "compute's c0 kept though its grid changed");
    bind_other(a, 5);
    bank(a, cs, 0, n(0x40), "compute's c0 after push constants");
    bind_ssbo(a, 7, 1, 2);
    bank(a, ms, 0, n(0x8B0), "a mesh stage's c0 (its pointer table to 0x8B0)");
    bind_other(a, 6);
    bank(a, ms, 0, n(0x8B0), "a mesh stage's c0 after a program's bind");

    // a global fallback's descriptor words: read past the IR's count
    {
        Stage g = vs;
        g.info.uses_global_memory = true;
        g.info.storage_buffers_descriptors.push_back({0, 0x300, 2});   // (0x300 + 2 * 16: 0x320)
        bank(a, g, 0, n(0x320), "c0 of a stage with a global fallback's table at 0x300");
        g.info.uses_global_memory = false;
        bank(a, g, 0, n(0x200), "c0 of the stage without global memory");
    }

    // a full ring: a kept bank still comes, a new one does not
    {
        const uint64_t kept = bank(a, fs, 2, n(0x150), "c2 before the ring fills");
        ring_full = true;
        D3D12_GPU_VIRTUAL_ADDRESS va = 0;
        uint32_t size = 0;
        const bool ok = constant_buffer(a, fs, 2, &va, &size);
        if (!nocache) EXPECT(ok && va == kept, "a kept bank refused for a full ring");
        else EXPECT(!ok, "a bank made with no room in the ring");
        bind_tex(a, 1, 9, 71);
        EXPECT(!constant_buffer(a, fs, 2, &va, &size), "a new bank given with no room in the ring");
        ring_full = false;
    }

    // uniform buffers: as far as the stage reads, at most as bound; the whole bound buffer when the stage has no count
    fs.info.constant_buffer_used_sizes[3] = 0x100;
    bind_ubo(a, 1, 0, kGuest + 0x4000, 0x10000);
    ubo(a, fs, 3, whole ? 0x10000 : 0x100, "a uniform buffer bound at 64 KB, 0x100 bytes read");
    fs.info.constant_buffer_used_sizes[3] = 0;
    ubo(a, fs, 3, 0x10000, "a uniform buffer with no count");
    fs.info.constant_buffer_used_sizes[3] = 0x2000;
    bind_ubo(a, 1, 0, kGuest + 0x4000, 0x400);
    ubo(a, fs, 3, 0x400, "a uniform buffer read past its bound size");
    fs.info.constant_buffer_used_sizes[3] = 0x8;
    ubo(a, fs, 3, whole ? 0x400 : 0x10, "a uniform buffer of which 8 bytes are read (16 at least)");
    fs.info.constant_buffer_used_sizes[3] = 0x80;
    bind_ubo(a, 1, 0, kGuest + 0x4000, 0);
    ubo(a, fs, 3, whole ? 0x10000 : 0x80, "a uniform buffer bound with no size");

    dedup_cases();
    dedup_random();
}

/// "flip": the random run, its lists taking turns at each value of RX_D3D12_WHOLE_CBUFS (HOS_AB); each list asked once
void flip_run() {
    host_table.version = 36, host_table.ab_value = flip_ab_value;
    dedup_random();
    EXPECT(flip_twice == 0 && flip_lists.size() > 50 && flip_draws[0] > 500 && flip_draws[1] > 500,
           "RX_D3D12_WHOLE_CBUFS asked again within %%d lists of %%zu; %%d draws as far as read, %%d whole", flip_twice,
           flip_lists.size(), flip_draws[0], flip_draws[1]);
}
}  // namespace d3d

int main(int argc, char** argv) {
    d3d::mode = argc > 1 ? argv[1] : "";
    const char* dedup = getenv("RX_D3D12_CBUF_DEDUP");
    if (!(dedup && *dedup) && d3d::cbuf_dedup_mode() != 1) {
        printf("FAIL: RX_D3D12_CBUF_DEDUP unset: the open list's uniform copies are not given (mode %%d, not 1)\n", d3d::cbuf_dedup_mode());
        return 1;
    }
    if (d3d::mode == "flip") d3d::flip_run();
    else d3d::run();
    if (d3d::bad) return 1;
    printf("PASS [%%s, RX_D3D12_CBUF_DEDUP=%%d]: constant buffers as far as read, banks and uniform copies kept for the open list\n",
           d3d::mode.c_str(), d3d::cbuf_dedup_mode());
    return 0;
}
"""


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def replay_checks():
    """The generations the banks are kept by, as gpu/d3d12/d3d_replay.cpp bind and d3d_bank.cpp driver_bank_word keep them"""
    bad = []
    replay = REPLAY.read_text(encoding="utf-8")
    bind = block(replay, "void bind(State& s, const nvn_op_hdr* h) {")
    if "bind_gen++" in replay:
        bad.append("bind_gen moves on its own somewhere in d3d_replay.cpp, not from the one clock (s.bind_gen = ++bind_clock)")
    for m in re.finditer(r"s\.bind_gen\s*=\s*([^,;\n]+)", bind):
        if m.group(1).strip() != "++bind_clock":
            bad.append("bind_gen set from something other than the clock: " + m.group(0))
    tex = between(bind, "case NOP_BIND_TEX:", "case NOP_STENCIL:")
    if "s.tex_gen[b.stage] = s.bind_gen" not in tex:
        bad.append("a texture, sampler or image bind does not move the stage's tex_gen")
    if bind.count("s.ssbo_gen[b.stage] = s.bind_gen") != 2:
        bad.append("a storage buffer bind does not move the stage's ssbo_gen (NOP_BIND_BUFS and NOP_BIND_SSBO)")
    pool = between(bind, "case NOP_SET_TEX_POOL:", "case NOP_PUSH_CONST:")
    if "s.tex_gen[k] = s.bind_gen" not in pool:
        bad.append("a texture or sampler pool does not move every stage's tex_gen")
    for name in ("s.tex[", "s.samp[", "s.img[", "s.ssbo["):
        if re.search(re.escape(name) + r"[^;\n]*\]\s*=[^=]", replay):
            bad.append(name + " is stored to outside the bind handlers' copies")
    word = block(BANK.read_text(encoding="utf-8"), "uint32_t driver_bank_word(")
    c2 = set(re.findall(r"\bs\.(\w+)", block(word, "if (bank == 2) {")))
    if c2 - {"tex", "samp", "img"}:
        bad.append("c2 is made from more than its stage's textures, samplers and images: %s" % sorted(c2))
    tail = word[word.index("const uint32_t base = kSsboTable[stage];"):]
    if set(re.findall(r"\bs\.(\w+)", tail)) - {"ssbo"}:
        bad.append("a graphics stage's c0 is made from more than its storage buffers")
    if "if (stage == 5) {" not in word[:word.index("const uint32_t base = kSsboTable[stage];")]:
        bad.append("compute's c0 is no longer apart from the graphics stages'")
    draw = DRAW.read_text(encoding="utf-8")
    if "stage > 4 ? s.bind_gen : index == 2 ? s.tex_gen[stage] : s.ssbo_gen[stage]" not in block(draw, "bool driver_bank("):
        bad.append("driver_bank does not keep a bank by the generation the replay keeps for it")
    told = block(draw, "void homes_stream_write(uint64_t dst, uint64_t n, const char* what) {")
    if not told.split("{", 1)[1].lstrip().startswith("cbuf_stream_write(dst, n);"):
        bad.append("homes_stream_write does not tell the open list's uniform copies of each write first (cbuf_stream_write)")
    ops = block(replay, "void op(Queue& q, Pending& p, const nvn_op_hdr* h) {")
    for case in re.split(r"\n\s*case ", ops)[1:]:
        if re.search(r"Deferred::(write|copy|fill)\b|\bfill_memory\(|\bub_update\(|\breport\(", case) and \
                "homes_stream_write(" not in case:
            bad.append("the replay's %s writes guest memory without telling homes_stream_write" % case.split(":", 1)[0])
    applied = block(replay, "void apply(const Retire& r) {")
    at = applied.find("cbuf_retired_write(")   # (after the switch over the kinds, in the loop: every kind but a uniform update's)
    if at < 0 or "if (d.kind != Deferred::write)" not in applied[applied.rfind("}", 0, at):at]:
        bad.append("the retirer does not tell the uniform copies of every copy, clear and event word it writes (cbuf_retired_write)")
    if "{ cbuf_retired_note(dst, n); }" not in draw:
        bad.append("cbuf_retired_write does not reach the open list's uniform copies (cbuf_retired_note)")
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    draw = DRAW.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    code = HARNESS % {
        "bank_bytes": between(internal, "constexpr uint32_t kBankBytes", ";"),
        "cbuf_used": block(draw, "uint32_t cbuf_used("),
        "list_switches": block(draw, "struct ListSwitches {") + ";\n" + block(draw, "const ListSwitches& list_switches() {"),
        "bank_cache": block(draw, "struct BankCache {"),
        "driver_bank": block(draw, "bool driver_bank("),
        "cbuf_dedup": between(draw, "struct CbufCopy {", "bool constant_buffer(const State& s, const Stage& st, uint32_t index,"),
        "constant_buffer": block(draw, "bool constant_buffer(const State& s, const Stage& st, uint32_t index,"),
    }
    failed = replay_checks()
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-cbufs-") as temporary:
        folder = Path(temporary)
        (folder / "cbufs_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_cbufs_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", "-Wno-missing-field-initializers", "-I", str(ROOT / "gpu" / "vk"), str(folder / "cbufs_test.cpp"),
                "-o", str(exe)] + static):
            print("FAIL: constant_buffer and driver_bank do not build")
            return 1
        for mode, dedup in (("", None), ("whole", None), ("nocache", None), ("", "0"), ("", "2"), ("whole", "2"), ("flip", None),
                            ("flip", "2")):
            env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_CBUF_DEDUP"}
            if dedup is not None:
                env["RX_D3D12_CBUF_DEDUP"] = dedup
            if run([str(exe), mode], env=env):
                print("FAIL: a draw's constant buffers are not copied and kept as they should be (%s)" %
                      (", ".join(filter(None, (mode, dedup and "RX_D3D12_CBUF_DEDUP=" + dedup))) or "defaults"))
                failed = 1
    if not failed:
        print("PASS: constant buffers as far as read, banks kept for the open list, by the replay's generations")
    return failed


if __name__ == "__main__":
    sys.exit(main())
