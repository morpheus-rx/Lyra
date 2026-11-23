"""The Direct3D 12 back end's sampler tables (gpu/d3d12/d3d_draw.cpp sampler_table) are never written over while the GPU may
still read them, and a full sampler heap does not make the replay wait for the work it is recording.

A stage's samplers are a table of a shader-visible sampler heap (2,048 at most), kept while the same samplers come again.
When the one heap was full it was used again from its start once the GPU was idle: the open list was sent and waited
for, and the GPU ran dry. In Castle Town's market, walking, that was 8 to 11 times a second, up to 265 ms of 5 s. The
heaps go round now: a full one goes to the GPU with the open list, the next takes the tables from its start once the GPU
is past the last list that read it, and the tables that come again are made again there. sampler_table and what it
reaches are cut out of the source and run here on stand-ins for the device: heaps that remember each slot's sampler and
the newest list that read it, lists sent as the replay sends them, each binding the heap in use when it opened, and a GPU
two frames behind:
  - each table holds the samplers asked for; the same samplers again take the same table while it is kept, and a table
    taken again after the heaps moved on holds them too;
  - no slot is written while a list that read it is not done on the GPU, and a draw's tables are in the heap its list
    binds (each draw takes its stages' tables as take_all does, again when a list went or the heaps moved on meanwhile);
  - frames that take about 300 new samplers each, and frames that fill a heap each: the replay never waits for the GPU
    (at the commit before, it waited at each full heap for the list it was recording, and the GPU was idle after);
  - a heap holds 2,048 samplers before the next is taken;
  - frames that take more than a heap each: the replay waits at most twice a frame, never until the GPU is idle, and the
    tables stay whole; at six heaps a frame, each taken again in the frame, it waits only for the lists that read it.

    python -I -B tests/test_d3d12_sampler_heap.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// (the D3D12 parts the cut reaches, as d3d12.h lays them out)
enum D3D12_FILTER { D3D12_FILTER_MIN_MAG_MIP_POINT = 0, D3D12_FILTER_MIN_MAG_MIP_LINEAR = 0x15 };
enum D3D12_TEXTURE_ADDRESS_MODE { D3D12_TEXTURE_ADDRESS_MODE_WRAP = 1, D3D12_TEXTURE_ADDRESS_MODE_CLAMP = 3,
                                  D3D12_TEXTURE_ADDRESS_MODE_BORDER = 4 };
enum D3D12_COMPARISON_FUNC { D3D12_COMPARISON_FUNC_NEVER = 1 };
struct D3D12_SAMPLER_DESC {
    D3D12_FILTER Filter;
    D3D12_TEXTURE_ADDRESS_MODE AddressU, AddressV, AddressW;
    float MipLODBias;
    unsigned MaxAnisotropy;
    D3D12_COMPARISON_FUNC ComparisonFunc;
    float BorderColor[4];
    float MinLOD, MaxLOD;
};
struct D3D12_CPU_DESCRIPTOR_HANDLE { size_t ptr; };
typedef size_t SIZE_T;

namespace d3d {
int bad = 0;
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
void logf(const char*, ...) {}
enum Work { kWorkRingWait };
int64_t clock_ns = 0;
int64_t work_clock() { return clock_ns; }
void work_add(Work, int64_t, int64_t = 0) {}
std::atomic<int64_t> st_sampler_resets{0};
%(samplers_const)s
%(heaps_const)s
constexpr size_t kStep = 32;                 // (a slot's bytes in the stand-in heaps)
constexpr size_t kHeapBytes = 1u << 20;      // (heap k starts at kBase + k * kHeapBytes)
constexpr size_t kBase = 1u << 24;

// ---- the GPU: lists signal values in order, and it is done with them up to `completed`
struct Fence {
    uint64_t completed = 0;
    uint64_t GetCompletedValue() const { return completed; }
};
Fence fence_object;
struct Slot {
    D3D12_SAMPLER_DESC d{};
    bool made = false;
    uint64_t read_by = 0;   // (the newest list that reads it)
};
std::vector<std::vector<Slot>> heap_slots(kSamplerHeaps, std::vector<Slot>(kSamplers));
struct Device {
    void CreateSampler(const D3D12_SAMPLER_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE at);
};
Device device_object;
struct {
    Device* dev = &device_object;
    Fence* fence = &fence_object;
    uint64_t signaled = 0;
    std::atomic<bool> lost{false};
} dev;
// (gpu/d3d12/d3d_recorder.h's, with the recorder off: the view made at once)
void view_sampler(const D3D12_SAMPLER_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE h) { dev.dev->CreateSampler(d, h); }
D3D12_CPU_DESCRIPTOR_HANDLE samp_cpu{kBase};
unsigned samp_step = kStep;
uint32_t heap_in_use = 0;          // (the heap sampler_heap_use made the one in use)
bool list_open = false;
uint32_t list_heap = 0;            // (the heap the open list binds: the one in use when it opened, as set_heaps binds it)
int64_t waits = 0, waits_idle = 0, waits_this_frame = 0, most_in_a_frame = 0;
uint64_t flushes = 0;
void sampler_heap_use(uint32_t k) {
    CHECK(k < kSamplerHeaps, "heap %%u of %%u", k, kSamplerHeaps);
    heap_in_use = k;
    samp_cpu.ptr = kBase + k * kHeapBytes;
}
void Device::CreateSampler(const D3D12_SAMPLER_DESC* d, D3D12_CPU_DESCRIPTOR_HANDLE at) {
    const size_t heap = (at.ptr - kBase) / kHeapBytes, k = (at.ptr - kBase - heap * kHeapBytes) / kStep;
    if (at.ptr < kBase || heap >= kSamplerHeaps || (at.ptr - kBase - heap * kHeapBytes) %% kStep || k >= kSamplers) {
        CHECK(false, "a sampler made outside the heaps (heap %%zu, slot %%zu)", heap, k);
        return;
    }
    Slot& s = heap_slots[heap][k];
    CHECK(s.read_by <= fence_object.completed,
          "heap %%zu's slot %%zu written while list %%llu reads it and the GPU is done to %%llu: a table written over in use",
          heap, k, (unsigned long long)s.read_by, (unsigned long long)fence_object.completed);
    s.d = *d, s.made = true;
}
uint64_t cmd_flush() {
    if (list_open) {
        list_open = false;
        dev.signaled++;
        flushes++;
    }
    return dev.signaled;
}
void gpu_wait(uint64_t value, bool = false) {
    if (fence_object.completed >= value) return;
    waits++, waits_this_frame++;
    if (value == dev.signaled) waits_idle++;   // (for the newest list: the GPU has nothing left after it)
    if (value > dev.signaled) CHECK(false, "a wait for value %%llu, past the last signaled (%%llu): it never ends",
                                    (unsigned long long)value, (unsigned long long)dev.signaled);
    else fence_object.completed = value;   // (the GPU done to there)
}

// ---- gpu/d3d12/d3d_draw.cpp, cut
%(hash_bytes)s
%(border_seen)s borders;
%(samples_border)s
%(border_mode)s
%(border_fix)s
%(tables)s samplers;
%(sampler_table)s

// ---- the checks
D3D12_SAMPLER_DESC sampler(uint32_t id) {   // (a sampler of its own for each id)
    D3D12_SAMPLER_DESC d{};
    d.Filter = D3D12_FILTER_MIN_MAG_MIP_LINEAR;
    d.AddressU = d.AddressV = d.AddressW = D3D12_TEXTURE_ADDRESS_MODE_WRAP;
    d.MipLODBias = (float)id;
    d.MaxAnisotropy = 1;
    d.ComparisonFunc = D3D12_COMPARISON_FUNC_NEVER;
    d.MaxLOD = 1000.0f;
    return d;
}
std::vector<D3D12_SAMPLER_DESC> table_of(uint32_t id, uint32_t n) {   // (table id: n samplers of their own)
    std::vector<D3D12_SAMPLER_DESC> v;
    for (uint32_t k = 0; k < n; k++) v.push_back(sampler(id * 64 + k));
    return v;
}
bool holds(uint32_t heap, uint32_t first, const std::vector<D3D12_SAMPLER_DESC>& v) {
    if (heap >= kSamplerHeaps || first + v.size() > kSamplers) return false;
    for (size_t k = 0; k < v.size(); k++)
        if (!heap_slots[heap][first + k].made || std::memcmp(&heap_slots[heap][first + k].d, &v[k], sizeof v[k])) return false;
    return true;
}

// A draw of two stages, as take_all takes them: again when a list went or the heaps moved on while it took them. It is
// recorded in the open list, which binds the heap in use when it opened, and reads its tables until the GPU is past it
bool draw(uint32_t a, uint32_t b, uint32_t n) {
    const auto ta = table_of(a, n), tb = table_of(b, n);
    for (int attempt = 0; attempt < 4; attempt++) {
        const uint64_t f0 = flushes, r0 = samplers.resets;
        const uint32_t sa = sampler_table(ta.data(), n);
        const uint32_t sb = sampler_table(tb.data(), n);
        if (flushes != f0 || samplers.resets != r0) continue;
        if (!list_open) list_open = true, list_heap = heap_in_use;
        CHECK(list_heap == heap_in_use, "a draw's tables in heap %%u, its list binds heap %%u", heap_in_use, list_heap);
        CHECK(holds(list_heap, sa, ta), "table %%u does not hold its samplers", a);
        CHECK(holds(list_heap, sb, tb), "table %%u does not hold its samplers", b);
        for (uint32_t k = 0; k < n; k++) heap_slots[list_heap][sa + k].read_by = heap_slots[list_heap][sb + k].read_by = dev.signaled + 1;
        return true;
    }
    CHECK(false, "a draw took its tables 4 times and kept none");
    return false;
}

std::vector<uint64_t> frame_ends;
void end_frame() {   // (the frame's last list sent; the GPU two frames behind)
    frame_ends.push_back(cmd_flush());
    if (frame_ends.size() >= 3) fence_object.completed = std::max(fence_object.completed, frame_ends[frame_ends.size() - 3]);
    most_in_a_frame = std::max(most_in_a_frame, waits_this_frame);
    waits_this_frame = 0;
}

void reset_all() {
    for (auto& h : heap_slots)
        for (Slot& s : h) s = Slot{};
    samplers = SamplerTables{};
    sampler_heap_use(0);
    fence_object.completed = 0, dev.signaled = 0, list_open = false, flushes = 0;
    waits = waits_idle = waits_this_frame = most_in_a_frame = 0;
    frame_ends.clear();
}

void same_samplers() {
    reset_all();
    std::vector<D3D12_SAMPLER_DESC> t = table_of(1, 4);
    const uint32_t a = sampler_table(t.data(), 4);
    CHECK(holds(heap_in_use, a, t), "a table does not hold its samplers");
    const uint32_t b = sampler_table(t.data(), 4);
    CHECK(b == a, "the same samplers again: another table (%%u, then %%u)", a, b);
    std::vector<D3D12_SAMPLER_DESC> u = table_of(2, 4);
    const uint32_t c = sampler_table(u.data(), 4);
    CHECK(c != a && holds(heap_in_use, c, u) && holds(heap_in_use, a, t), "other samplers: not a table of their own");
}

// A heap holds 2,048 samplers before the next is taken, and a table taken after holds its samplers there
void fills() {
    reset_all();
    std::vector<uint32_t> at;
    for (uint32_t i = 0; i < kSamplers / 4; i++) at.push_back(sampler_table(table_of(10 + i, 4).data(), 4));
    CHECK(samplers.resets == 0 && heap_in_use == 0, "%%u tables of 4: the heaps moved on %%llu times before the first was full",
          kSamplers / 4, (unsigned long long)samplers.resets);
    bool whole = true;
    for (uint32_t i = 0; i < at.size(); i++) whole = whole && holds(0, at[i], table_of(10 + i, 4));
    CHECK(whole, "a full heap's tables do not hold their samplers");
    const auto more = table_of(5000, 4);
    const uint32_t m = sampler_table(more.data(), 4);
    CHECK(samplers.resets == 1 && heap_in_use == 1 && m == 0 && holds(1, m, more),
          "a table past the first heap: in heap %%u at %%u, the heaps moved on %%llu times", heap_in_use, m,
          (unsigned long long)samplers.resets);
    const auto first = table_of(10, 4);
    const uint32_t again = sampler_table(first.data(), 4);
    CHECK(again == 4 && holds(1, again, first), "the first table taken again after the heaps moved on: at %%u of heap %%u", again,
          heap_in_use);
}

// Frames of draws: each takes `fresh` new tables of n and draws the last frame's again, the lists sent every 50 draws
void frames(int count, uint32_t fresh, uint32_t n, uint32_t* next_id) {
    std::vector<uint32_t> last;
    for (int f = 0; f < count; f++) {
        std::vector<uint32_t> now;
        for (uint32_t i = 0; i < fresh; i++) now.push_back((*next_id)++);
        for (size_t i = 0; i < now.size(); i++) {
            draw(now[i], last.empty() ? now[(i + 1) %% now.size()] : last[i %% last.size()], n);
            if (i %% 50 == 49) cmd_flush();
        }
        end_frame();
        last = now;
    }
}

void steady() {
    reset_all();
    uint32_t id = 1000;
    frames(120, 75, 4, &id);   // (300 new samplers a frame: a heap fills every few frames)
    CHECK(samplers.resets >= 10, "the heaps went round %%llu times (the check's frames are too small)",
          (unsigned long long)samplers.resets);
    CHECK(waits == 0, "300 new samplers a frame, the GPU two frames behind: the replay waited for the GPU %%lld times (%%lld "
          "until it was idle), %%lld of them in one frame", (long long)waits, (long long)waits_idle, (long long)most_in_a_frame);
}

void a_heap_a_frame() {
    reset_all();
    uint32_t id = 400000;
    frames(80, 100, 10, &id);   // (1,000 new samplers a frame, and the last frame's made again in each heap: about a heap)
    CHECK(samplers.resets >= 60, "the heaps went round %%llu times in 80 frames (the check's frames are too small)",
          (unsigned long long)samplers.resets);
    CHECK(waits == 0, "a heap filled about each frame, the GPU two frames behind: the replay waited for the GPU %%lld times "
          "(%%lld until it was idle), %%lld of them in one frame", (long long)waits, (long long)waits_idle, (long long)most_in_a_frame);
}

void heavy() {
    reset_all();
    uint32_t id = 900000;
    frames(60, 160, 8, &id);   // (1,280 new samplers a frame and the last frame's 1,280: more than a heap)
    CHECK(waits_idle == 0, "more than a heap a frame: the replay waited %%lld times until the GPU was idle", (long long)waits_idle);
    CHECK(most_in_a_frame <= 2, "more than a heap a frame: %%lld waits in one frame", (long long)most_in_a_frame);
}

void heavier() {
    reset_all();
    uint32_t id = 2000000;
    frames(8, 400, 16, &id);   // (6,400 new samplers a frame and the last frame's: six heaps, each taken again in the frame)
    CHECK(waits > 0, "six heaps a frame: the replay never waited for the GPU (the check's frames are too small)");
    CHECK(waits_idle == 0, "six heaps a frame: the replay waited %%lld times until the GPU was idle", (long long)waits_idle);
}
}  // namespace d3d

int main() {
    d3d::same_samplers();
    d3d::fills();
    d3d::steady();
    d3d::a_heap_a_frame();
    d3d::heavy();
    d3d::heavier();
    if (d3d::bad) return 1;
    printf("PASS: sampler tables hold their samplers, none is written in use, and a full heap does not wait for the open list\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    src = DRAW.read_text(encoding="utf-8")
    samplers = re.search(r"constexpr uint32_t kSamplers = \d+;", src)
    if not samplers:
        print("FAIL: gpu/d3d12/d3d_draw.cpp has no kSamplers")
        return 1
    heaps = re.search(r"constexpr uint32_t kSamplerHeaps = \d+;", src)
    code = HARNESS % {
        "samplers_const": samplers.group(0),
        # (none at the commit before: its one heap)
        "heaps_const": heaps.group(0) if heaps else "constexpr uint32_t kSamplerHeaps = 1;",
        "hash_bytes": block(src, "uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {"),
        "border_seen": block(src, "struct BorderSeen {"),
        "samples_border": block(src, "bool samples_border(const D3D12_SAMPLER_DESC& d) {"),
        "border_mode": block(src, "int border_mode() {"),
        "border_fix": block(src, "void border_fix(D3D12_SAMPLER_DESC& d, int mode) {"),
        "tables": block(src, "struct SamplerTables {"),
        "sampler_table": block(src, "uint32_t sampler_table(const D3D12_SAMPLER_DESC* d, uint32_t n) {"),
    }
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-sampler-heap-") as temporary:
        folder = Path(temporary)
        (folder / "sampler_heap_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_sampler_heap_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", str(folder / "sampler_heap_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: sampler_table does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: a sampler table is written in use, holds other samplers, or a full heap waits for the open list")
            return 1
    print("PASS: sampler_table keeps its tables whole and a full heap waits only for work the GPU still holds it for")
    return 0


if __name__ == "__main__":
    sys.exit(main())
