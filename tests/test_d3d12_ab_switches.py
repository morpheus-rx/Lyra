"""The Direct3D 12 back end's switches HOS_AB may flip within a run (gpu/d3d12/d3d_draw.cpp list_switches):
RX_D3D12_WHOLE_CBUFS, RX_D3D12_SEND_EVERY, RX_D3D12_UPLOAD_VRAM and RX_D3D12_MIRRORS, asked of the host's A/B
(MkwVkHost.ab_value, interface 36, host/hos_ab.c) once a command list (and after them the marks' switches,
RX_D3D12_KEEP_LIVE, RX_D3D12_SEND_IDLE, RX_D3D12_GP_TABLE_DRAWS, RX_D3D12_MEMOS and RX_D3D12_NO_FADD_DISPATCH, their normal values only: what they do is
tests/test_d3d12_mirrors.py's, test_d3d12_keep_live.py's, test_d3d12_gp_table_rule.py's and test_d3d12_memos.py's; the last, a diagnosis, leaves dispatches with float adds out); send_if_long, which sends the open list by the count the list was given; and the upload
rings RX_D3D12_UPLOAD_VRAM chooses between (upload_vram_wanted, upload_take, ring_upload, rings_flushed and the Ring).

Those are cut out of the source, with the real env_on and env_int (gpu/d3d12/d3d_device.cpp), over the real MkwVkHost (gpu/vk/vk_api.h),
a stand-in host whose A/B side the fixture sets and a GPU that finishes a list when it is waited for. Each run is a process
with an environment of its own (the switches' values are read once). It checks:
  - with no A/B host (one older than version 36, or without ab_value) the environment's values, RX_D3D12_SEND_EVERY 256 when
    unset and 0 for a count below 1, RX_D3D12_MIRRORS on unless 0, and the host never asked;
  - with one, the host asked for each switch once a list (flushes), with the environment's value as the normal one (side 0
    and the warm-up answer it; RX_D3D12_KEEP_LIVE on and RX_D3D12_SEND_IDLE 12 when unset with the recorder on, its
    default, and both off with RX_D3D12_RECORDER=0); a side flipped within a list changes nothing until the next list; a
    count below 0 from the host taken as 0;
  - send_if_long: the open list sent after the list's count of draws (none by count at 0), by the host's count on side 1;
  - setup makes the ring in VRAM (upload_vram_wanted) when RX_D3D12_UPLOAD_VRAM is on or HOS_AB flips it, else not;
  - a list's draws take the ring in VRAM when the list's RX_D3D12_UPLOAD_VRAM is on and the ring was made (the card has GPU
    upload heaps), else the one in system memory, the pointer and the address at one offset of it; a texture's copy
    (ring_upload) always takes the one in system memory; each ring goes round three times over lists that end.
Then broken variants must fail: the host asked at every read, an older host asked, another normal value handed to the host,
a negative count from the host kept, send_if_long reading the environment once, RX_D3D12_UPLOAD_VRAM or RX_D3D12_MIRRORS
from the environment only or with another switch's normal value, RX_D3D12_MIRRORS off unless set, no ring in VRAM for HOS_AB, the ring in VRAM never taken or taken where none was
made, a draw's address in the other ring, a texture's copy in the list's ring, the ring in VRAM never freed, and a send that
starts no new list.

    python -I -B tests/test_d3d12_ab_switches.py [--cxx clang++] [-v]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
DEVICE = ROOT / "gpu" / "d3d12" / "d3d_device.cpp"

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <string>
#include <utility>
#include <vector>

#include "vk_api.h"

int bad = 0;
#define CHECK(c, ...)                \
    do {                             \
        if (!(c)) {                  \
            bad++;                   \
            printf("FAIL: ");        \
            printf(__VA_ARGS__);     \
            printf("\n");            \
        }                            \
    } while (0)

namespace d3d {
uint64_t flushes = 0;
std::atomic<int> memos_now{7};   // (d3d_draw.cpp's: list_switches sets it)
%(env_on)s
%(env_int)s
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
int side = 0, ab_whole = 1, ab_every = 0, ab_vram = 1, ab_mirrors = 1;   // (the A/B's side now, and side 1's values)
struct Ask {
    std::string name;
    int normal;
    uint64_t list;
};
std::vector<Ask> asked;
int host_ab_value(const char* name, int normal) {
    asked.push_back({name, normal, flushes});
    if (side != 1) return normal;
    if (!strcmp(name, "RX_D3D12_WHOLE_CBUFS")) return ab_whole;
    if (!strcmp(name, "RX_D3D12_SEND_EVERY")) return ab_every;
    if (!strcmp(name, "RX_D3D12_UPLOAD_VRAM")) return ab_vram;
    if (!strcmp(name, "RX_D3D12_MIRRORS")) return ab_mirrors;
    return normal;
}
%(list_switches)s
%(wanted)s

// ---- the open list and its send (cmd_flush: rings_flushed with the list's fence value), the draws counted
std::atomic<int64_t> st_drawn{0};
int64_t drawn_at_send = 0;
struct OnTheWay { OnTheWay() {} };   // (a list sent on the way, RX_D3D12_KEEP_LIVE: tests/test_d3d12_keep_live.py)
int64_t st_idle_sends = 0;   // (RX_D3D12_SEND_IDLE's sends: off here, tests/test_d3d12_keep_live.py)
struct ID3D12GraphicsCommandList {};
ID3D12GraphicsCommandList open_list;
ID3D12GraphicsCommandList* cmd_open() { return &open_list; }
int sends = 0;
uint64_t cmd_flush();

// ---- the rings' world: the device and its timeline, the GPU finishing a list when it is waited for
constexpr uint64_t kNone = ~0ull;
using D3D12_GPU_VIRTUAL_ADDRESS = uint64_t;
struct ID3D12Resource {};
template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
};
enum Work { kWorkRingWait };
void work_add(Work, int64_t) {}
int64_t work_clock() { return 0; }
struct Fence {
    uint64_t done = 0;
    uint64_t GetCompletedValue() const { return done; }
};
struct Device {
    bool lost = false;
    Fence* fence = nullptr;
    // (send_if_long's RX_D3D12_SEND_IDLE: the GPU never past every list sent here, so it never sends; test_d3d12_keep_live.py's)
    uint64_t signaled = ~0ull;
};
Fence fence_table;
Device dev{false, &fence_table};
uint64_t timeline = 0;   // (the last list sent's value)
void gpu_wait(uint64_t value, bool = false) { fence_table.done = std::max(fence_table.done, std::min(value, timeline)); }
%(ring)s

constexpr uint64_t kRingBytes = 1 << 20;
constexpr uint64_t kSysVa = 0x10000000, kVramVa = 0x40000000;
Ring upload, views, storage, bounce, upload_vram;
std::vector<uint8_t> sys_bytes(kRingBytes), vram_bytes(kRingBytes);
ID3D12Resource sys_resource, vram_resource;
Ref<ID3D12Resource> upload_buf, upload_vram_buf;
uint8_t* upload_cpu = nullptr;
uint8_t* upload_vram_cpu = nullptr;
D3D12_GPU_VIRTUAL_ADDRESS upload_va = 0, upload_vram_va = 0;
bool ready = false;
bool setup() { return ready; }
%(upload_take)s
%(ring_upload)s
%(rings_flushed)s
uint64_t cmd_flush() {
    sends++;
    rings_flushed(++timeline);
    return timeline;
}
%(send_if_long)s

int draw(int n) {   // (n draws, each followed by send_if_long as the replay's ops are: the sends made)
    const int before = sends;
    for (int i = 0; i < n; i++) st_drawn++, send_if_long();
    return sends - before;
}

const char* now() {   // (the open list's values, for a failure's message)
    static char t[80];
    const ListSwitches& w = list_switches();
    snprintf(t, sizeof t, "whole %%d, every %%d, vram %%d, mirrors %%d", (int)w.whole_cbufs, w.send_every, (int)w.upload_vram,
             (int)w.mirrors);
    return t;
}

void rings_make(bool vram) {   // (setup's: the ring in system memory, and the one in VRAM when it is made)
    upload_buf.p = &sys_resource, upload_cpu = sys_bytes.data(), upload_va = kSysVa, upload.size = kRingBytes;
    if (vram)
        upload_vram_buf.p = &vram_resource, upload_vram_cpu = vram_bytes.data(), upload_vram_va = kVramVa,
        upload_vram.size = kRingBytes;
    ready = true;
}

const char* ring_name(bool vram) { return vram ? "the ring in VRAM" : "the ring in system memory"; }

// (vram: the ring the open list's draws are to take. A draw's 1000 bytes, then a texture's copy)
void rings_check(bool vram, const char* what) {
    const int64_t sys0 = upload.taken, vram0 = upload_vram.taken;
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;
    const uint8_t* p = upload_take(1000, 256, &va);
    const uintptr_t at = (uintptr_t)p - (uintptr_t)(vram ? vram_bytes.data() : sys_bytes.data());
    CHECK(p && at + 1000 <= kRingBytes && at %% 256 == 0 && va == (vram ? kVramVa : kSysVa) + at,
          "%%s: a draw's 1000 bytes not at one offset of %%s (its address %%#llx)", what, ring_name(vram), (unsigned long long)va);
    CHECK(upload.taken - sys0 == (vram ? 0 : 1000) && upload_vram.taken - vram0 == (vram ? 1000 : 0),
          "%%s: a draw's 1000 bytes: %%lld taken of the ring in system memory, %%lld of the one in VRAM, not of %%s", what,
          (long long)(upload.taken - sys0), (long long)(upload_vram.taken - vram0), ring_name(vram));
    ID3D12Resource* buffer = nullptr;
    uint64_t offset = 1;
    const int64_t sys1 = upload.taken, vram1 = upload_vram.taken;
    const uint8_t* q = ring_upload(4096, 512, &buffer, &offset);
    CHECK(q && buffer == &sys_resource && offset %% 512 == 0 && q == sys_bytes.data() + offset && upload.taken - sys1 == 4096 &&
              upload_vram.taken == vram1,
          "%%s: a texture's copy not in the ring in system memory (%%lld bytes taken there, %%lld in VRAM)", what,
          (long long)(upload.taken - sys1), (long long)(upload_vram.taken - vram1));
}

// (three times round the ring the open list's draws are to take, a fifth of it at a time, two takes a list)
void rings_round(bool vram, const char* what) {
    const int64_t sys0 = upload.taken, vram0 = upload_vram.taken;
    D3D12_GPU_VIRTUAL_ADDRESS va = 0;
    int given = 0;
    for (int i = 0; i < 15; i++) {
        given += upload_take(kRingBytes / 5, 256, &va) != nullptr;
        if (i %% 2) cmd_flush();
    }
    cmd_flush();
    const int64_t n = 15 * (int64_t)(kRingBytes / 5);
    CHECK(given == 15, "%%s: %%d of 15 takes of a fifth of %%s given", what, given, ring_name(vram));
    CHECK((vram ? upload_vram.taken - vram0 : upload.taken - sys0) == n &&
              (vram ? upload.taken - sys0 : upload_vram.taken - vram0) == 0,
          "%%s: takes not all of %%s", what, ring_name(vram));
}
}  // namespace d3d

using namespace d3d;

// argv: the host's version; 1 when it has ab_value; the environment's RX_D3D12_WHOLE_CBUFS (0 or 1), RX_D3D12_SEND_EVERY and
// RX_D3D12_UPLOAD_VRAM (0 or 1) as the run reads them; 1 when the card has GPU upload heaps; 1 when setup is to make the ring
// in VRAM; the environment's RX_D3D12_MIRRORS (0 or 1); RX_D3D12_RECORDER as the environment has it (0 or 1)
int main(int argc, char** argv) {
    if (argc < 10) return 2;
    host_table.version = (uint32_t)atoi(argv[1]);
    host_table.ab_value = atoi(argv[2]) ? host_ab_value : nullptr;
    const bool live = host_table.version >= 36 && atoi(argv[2]);
    const bool env_whole = atoi(argv[3]) != 0;
    const int env_every = atoi(argv[4]);
    const bool env_vram = atoi(argv[5]) != 0, heap = atoi(argv[6]) != 0, wanted = atoi(argv[7]) != 0;
    const bool env_mirrors = atoi(argv[8]) != 0;
    const bool recorder = atoi(argv[9]) != 0;   // (RX_D3D12_RECORDER as the environment has it: on unless 0)
    const auto sw = [](bool whole, int every, bool vram, bool mirrors) {
        const ListSwitches& w = list_switches();
        return w.whole_cbufs == whole && w.send_every == every && w.upload_vram == vram && w.mirrors == mirrors;
    };
    CHECK(upload_vram_wanted() == wanted, "setup makes the ring in VRAM: %%d, not %%d", (int)upload_vram_wanted(), (int)wanted);
    rings_make(heap && upload_vram_wanted());
    const bool made = heap && wanted;

    // (side 0: the environment's values, the host asked once for each with them as the normal ones)
    CHECK(sw(env_whole, env_every, env_vram, env_mirrors), "side 0: %%s, not the environment's %%d, %%d, %%d and %%d", now(),
          env_whole, env_every, env_vram, env_mirrors);
    if (live)
        CHECK(asked.size() == 12 && asked[0].name == "RX_D3D12_WHOLE_CBUFS" && asked[0].normal == env_whole &&
                  asked[1].name == "RX_D3D12_SEND_EVERY" && asked[1].normal == env_every &&
                  asked[2].name == "RX_D3D12_UPLOAD_VRAM" && asked[2].normal == env_vram &&
                  asked[3].name == "RX_D3D12_MIRRORS" && asked[3].normal == env_mirrors &&
                  asked[4].name == "RX_D3D12_POINTER_MARKS" && asked[4].normal == 0 &&
                  asked[5].name == "RX_D3D12_STORE_MARKS" && asked[5].normal == 1 &&
                  asked[6].name == "RX_D3D12_BACK_MARKS" && asked[6].normal == 1 &&
                  asked[7].name == "RX_D3D12_KEEP_LIVE" && asked[7].normal == (recorder ? 1 : 0) &&
                  asked[8].name == "RX_D3D12_SEND_IDLE" && asked[8].normal == (recorder ? 12 : 0) &&
                  asked[9].name == "RX_D3D12_GP_TABLE_DRAWS" && asked[9].normal == 0 &&
                  asked[10].name == "RX_D3D12_MEMOS" && asked[10].normal == 31 &&
                  asked[11].name == "RX_D3D12_NO_FADD_DISPATCH" && asked[11].normal == 0,
              "the host asked %%zu times, not for each switch with the environment's value as the normal one", asked.size());
    else
        CHECK(asked.empty(), "a host of version %%u, ab_value %%s, asked %%zu times", host_table.version,
              host_table.ab_value ? "set" : "none", asked.size());
    for (int i = 0; i < 10; i++) list_switches();
    CHECK(asked.size() == (live ? 12u : 0u), "the host asked again within the list: %%zu times", asked.size());
    // (side 1 within the list: nothing changes until the next)
    side = 1;
    CHECK(sw(env_whole, env_every, env_vram, env_mirrors), "the side flipped within a list changed its values: %%s", now());
    flushes++;
    CHECK(live ? sw(true, 0, true, true) : sw(env_whole, env_every, env_vram, env_mirrors), "side 1, the next list: %%s", now());
    CHECK(asked.size() == (live ? 24u : 0u) && (!live || (asked[12].list == 1 && asked[23].list == 1)),
          "the next list: the host asked %%zu times in all", asked.size());
    ab_every = -7, flushes++;
    CHECK(list_switches().send_every == (live ? 0 : env_every), "a count of -7 from the host: %%d", list_switches().send_every);
    ab_whole = 0, ab_every = 64, ab_vram = 0, ab_mirrors = 0, flushes++;
    CHECK(live ? sw(false, 64, false, false) : sw(env_whole, env_every, env_vram, env_mirrors), "side 1 of 0, 64, 0 and 0: %%s",
          now());

    // (send_if_long: side 0's count, then side 1's from the next list; a flip within the list leaves its count)
    side = 0, flushes++, drawn_at_send = st_drawn.load();
    int sent = draw(300);
    CHECK(sent == (env_every ? 300 / env_every : 0), "side 0: %%d sends in 300 draws at every %%d", sent, env_every);
    side = 1, ab_every = 50;
    const int64_t left = env_every ? env_every - (st_drawn.load() - drawn_at_send) : 0;   // (the open list's count still)
    if (env_every) {
        sent = draw((int)left - 1);
        CHECK(sent == 0, "side 1 within a list of side 0's: sent before its count, in its last %%d draws", (int)(left - 1));
    }
    cmd_flush(), sent = draw(300);
    const int every1 = live ? 50 : env_every;
    CHECK(sent == (every1 ? 300 / every1 : 0), "side 1: %%d sends in 300 draws, not by %%d", sent, every1);

    // (the rings: side 0's list, side 1 within it, side 1's lists of 1 and of 0; then round each ring the lists take)
    side = 0, cmd_flush();
    rings_check(env_vram && made, "side 0");
    side = 1, ab_vram = 1;
    rings_check(env_vram && made, "side 1 within a list of side 0's");
    cmd_flush();
    rings_check((live || env_vram) && made, "side 1");
    ab_vram = 0, cmd_flush();
    rings_check(!live && env_vram && made, "side 1 of 0");
    ab_vram = 1, cmd_flush();
    rings_round((live || env_vram) && made, "side 1's lists");
    side = 0, cmd_flush();
    rings_round(env_vram && made, "side 0's lists");
    if (bad) return 1;
    printf("ok\n");
    return 0;
}
"""

# (the runs: the environment, the host's version and whether it has ab_value, the values the run must read from them,
# whether the card has GPU upload heaps, whether setup is to make the ring in VRAM, and the RX_D3D12_MIRRORS the run must read)
RUNS = [
    ({}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"RX_D3D12_WHOLE_CBUFS": "1", "RX_D3D12_SEND_EVERY": "64"}, 36, 1, 1, 64, 0, 1, 0, 1),
    ({"RX_D3D12_SEND_EVERY": "0"}, 36, 1, 0, 0, 0, 1, 0, 1),
    ({"RX_D3D12_RECORDER": "0"}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"RX_D3D12_WHOLE_CBUFS": "0", "RX_D3D12_SEND_EVERY": "-5"}, 36, 1, 0, 0, 0, 1, 0, 1),
    ({"RX_D3D12_WHOLE_CBUFS": "1", "RX_D3D12_SEND_EVERY": "32"}, 35, 1, 1, 32, 0, 1, 0, 1),
    ({"RX_D3D12_SEND_EVERY": "100"}, 36, 0, 0, 100, 0, 1, 0, 1),
    ({"RX_D3D12_UPLOAD_VRAM": "1"}, 36, 1, 0, 256, 1, 1, 1, 1),
    ({"RX_D3D12_UPLOAD_VRAM": "1"}, 36, 1, 0, 256, 1, 0, 1, 1),
    ({"RX_D3D12_UPLOAD_VRAM": "1"}, 36, 0, 0, 256, 1, 1, 1, 1),
    ({"HOS_AB": "RX_D3D12_UPLOAD_VRAM=1,3,240"}, 36, 1, 0, 256, 0, 1, 1, 1),
    ({"HOS_AB": "RX_D3D12_UPLOAD_VRAM=1,3,240"}, 33, 1, 0, 256, 0, 1, 1, 1),
    ({"HOS_AB": "RX_D3D12_WHOLE_CBUFS=1,3,240", "RX_D3D12_UPLOAD_VRAM": "0"}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"RX_D3D12_MIRRORS": "1"}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"RX_D3D12_MIRRORS": "1", "RX_D3D12_UPLOAD_VRAM": "1"}, 36, 0, 0, 256, 1, 1, 1, 1),
    ({"RX_D3D12_MIRRORS": "0"}, 35, 1, 0, 256, 0, 1, 0, 0),
    ({"RX_D3D12_MIRRORS": "0"}, 36, 1, 0, 256, 0, 1, 0, 0),
    ({"RX_D3D12_MIRRORS": ""}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"HOS_AB": "RX_D3D12_MIRRORS=0,3,240"}, 36, 1, 0, 256, 0, 1, 0, 1),
    ({"HOS_AB": "RX_D3D12_MIRRORS=1,3,240", "RX_D3D12_MIRRORS": "0"}, 36, 1, 0, 256, 0, 1, 0, 0),
]

WANTED_AB = '(ab && !strncmp(ab, "RX_D3D12_UPLOAD_VRAM=", 21))'
TAKE_VRAM = "const bool vram = upload_vram.size && list_switches().upload_vram;"
BROKEN = [
    ("the host asked at every read", "list_switches", "if (w.list != flushes) {", "if (true) {"),
    ("an older host asked", "list_switches", "host->version >= 36 && host->ab_value", "host->ab_value"),
    ("another normal value handed to the host", "list_switches", 'host->ab_value("RX_D3D12_SEND_EVERY", every)',
     'host->ab_value("RX_D3D12_SEND_EVERY", 128)'),
    ("a negative count from the host kept", "list_switches", 'std::max(0, host->ab_value("RX_D3D12_SEND_EVERY", every))',
     'host->ab_value("RX_D3D12_SEND_EVERY", every)'),
    ("send_if_long reading the environment once", "send_if_long",
     "const bool due = w.send_every && held >= w.send_every;",
     'static const int64_t every = getenv("RX_D3D12_SEND_EVERY") ? std::max(0, atoi(getenv("RX_D3D12_SEND_EVERY"))) : 256;'
     "\n    const bool due = every && held >= every;"),
    ("RX_D3D12_UPLOAD_VRAM from the environment only", "list_switches",
     'w.upload_vram = ab ? host->ab_value("RX_D3D12_UPLOAD_VRAM", vram) != 0 : vram;', "w.upload_vram = vram;"),
    ("RX_D3D12_UPLOAD_VRAM with another switch's normal value", "list_switches", 'host->ab_value("RX_D3D12_UPLOAD_VRAM", vram)',
     'host->ab_value("RX_D3D12_UPLOAD_VRAM", whole)'),
    ("RX_D3D12_MIRRORS from the environment only", "list_switches",
     'w.mirrors = ab ? host->ab_value("RX_D3D12_MIRRORS", mirror) != 0 : mirror;', "w.mirrors = mirror;"),
    ("RX_D3D12_MIRRORS with another switch's normal value", "list_switches", 'host->ab_value("RX_D3D12_MIRRORS", mirror)',
     'host->ab_value("RX_D3D12_MIRRORS", vram)'),
    ("RX_D3D12_MIRRORS off unless set", "list_switches", 'static const bool mirror = env_int("RX_D3D12_MIRRORS", 1) != 0,',
     'static const bool mirror = env_on("RX_D3D12_MIRRORS"),'),
    ("no ring in VRAM for HOS_AB", "wanted", WANTED_AB, "(ab && false)"),
    ("the ring in VRAM never taken", "upload_take", TAKE_VRAM, "const bool vram = false;"),
    ("the ring in VRAM taken where none was made", "upload_take", TAKE_VRAM, "const bool vram = list_switches().upload_vram;"),
    ("a draw's address in the other ring", "upload_take", "*va = (vram ? upload_vram_va : upload_va) + at;",
     "*va = upload_va + at;"),
    ("RX_D3D12_SEND_IDLE off with the recorder on", "list_switches", 'env_int("RX_D3D12_SEND_IDLE", recorder ? 12 : 0)',
     'env_int("RX_D3D12_SEND_IDLE", 0)'),
    ("RX_D3D12_KEEP_LIVE on with the recorder off", "list_switches", 'env_int("RX_D3D12_KEEP_LIVE", recorder ? 1 : 0)',
     'env_int("RX_D3D12_KEEP_LIVE", 1)'),
    ("a texture's copy in the list's ring", "ring_upload", "const uint64_t at = upload.alloc(n, align);",
     "const uint64_t at = (upload_vram.size && list_switches().upload_vram ? upload_vram : upload).alloc(n, align);"),
    ("the ring in VRAM never freed", "rings_flushed", "    upload_vram.flushed(value);\n", ""),
    ("a send that starts no new list", "rings_flushed", "    flushes++;\n", ""),
]


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


def check(cxx, folder, cuts, name):
    """What is wrong with the switches and rings built from these cuts (none: they do what the docstring says)"""
    (folder / (name + ".cpp")).write_text(HARNESS % cuts, encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-I", str(ROOT / "gpu" / "vk"), str(folder / (name + ".cpp")),
                   "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    if rc:
        return ["it does not build:\n" + out[:3000]]
    problems = []
    for env, version, has_ab, whole, every, vram, heap, wanted, mirrors in RUNS:
        recorder = 0 if env.get("RX_D3D12_RECORDER") == "0" else 1
        e = {k: v for k, v in os.environ.items() if not k.startswith("RX_D3D12_") and k != "HOS_AB"}
        e.update(env)
        rc, out = run([str(exe), str(version), str(has_ab), str(whole), str(every), str(vram), str(heap), str(wanted),
                       str(mirrors), str(recorder)], env=e)
        if rc:
            problems.append("%s, a host of version %d%s, %s: %s" % (
                env or "no switches set", version, "" if has_ab else " without ab_value",
                "GPU upload heaps" if heap else "no GPU upload heap", out[:600]))
    return problems


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each broken variant's first failure")
    args = p.parse_args()
    draw = DRAW.read_text(encoding="utf-8")
    cuts = {
        "env_on": block(DEVICE.read_text(encoding="utf-8"), "bool env_on(const char* name) {"),
        "env_int": block(DEVICE.read_text(encoding="utf-8"), "int env_int(const char* name, int otherwise) {"),
        "list_switches": block(draw, "struct ListSwitches {") + ";\n" + block(draw, "const ListSwitches& list_switches() {"),
        "wanted": block(draw, "bool upload_vram_wanted() {"),
        "ring": block(draw, "struct Ring {") + ";",
        "upload_take": block(draw, "uint8_t* upload_take(uint64_t n, uint64_t align, D3D12_GPU_VIRTUAL_ADDRESS* va) {"),
        "ring_upload": block(draw, "uint8_t* ring_upload(uint64_t n, uint64_t align, ID3D12Resource** buffer, uint64_t* offset) {"),
        "rings_flushed": block(draw, "void rings_flushed(uint64_t value) {"),
        "send_if_long": block(draw, "void send_if_long() {"),
    }
    failed = []
    with tempfile.TemporaryDirectory(prefix="d3d12-ab-switches-") as temporary:
        folder = Path(temporary)
        problems = check(args.cxx, folder, cuts, "switches")
        failed += ["the switches: " + x for x in problems]
        if not problems:
            for i, (what, part, old, new) in enumerate(BROKEN):
                if cuts[part].count(old) != 1:
                    failed.append("the broken variant %r no longer applies (%r is not in the source once): update the test"
                                  % (what, old))
                    continue
                found = check(args.cxx, folder, dict(cuts, **{part: cuts[part].replace(old, new)}), "broken%d" % i)
                if not found:
                    failed.append("a broken variant passes: " + what)
                elif found[0].startswith("it does not build"):   # (a variant must fail by what it does)
                    failed.append("the broken variant %r does not build: update the test\n%s" % (what, found[0]))
                elif args.verbose:
                    print("%s: %s" % (what, found[0].splitlines()[0]))
    for f in failed:
        print("FAIL: " + f)
    if failed:
        return 1
    print("PASS: RX_D3D12_WHOLE_CBUFS, RX_D3D12_SEND_EVERY, RX_D3D12_UPLOAD_VRAM and RX_D3D12_MIRRORS asked of the host's A/B "
          "once a list, the "
          "environment's without one; send_if_long sends by the list's count; a list's draws take the ring its "
          "RX_D3D12_UPLOAD_VRAM names, a texture's copy the one in system memory; %d broken variants fail" % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
