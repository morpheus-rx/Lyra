"""The Direct3D 12 back end's switches HOS_AB may flip within a run (gpu/d3d12/d3d_draw.cpp list_switches):
RX_D3D12_WHOLE_CBUFS and RX_D3D12_SEND_EVERY, asked of the host's A/B (MkwVkHost.ab_value, interface 36, host/hos_ab.c) once a
command list, and send_if_long, which sends the open list by the count the list was given.

list_switches and send_if_long are cut out of the source, with the real env_on (gpu/d3d12/d3d_device.cpp), over the real
MkwVkHost (gpu/vk/vk_api.h) and a stand-in host whose A/B side the fixture sets. Each run is a process with an environment
of its own (the switches' values are read once). It checks:
  - with no A/B host (one older than version 36, or without ab_value) the environment's values, RX_D3D12_SEND_EVERY 128 when
    unset and 0 for a count below 1, and the host never asked;
  - with one, the host asked for each switch once a list (flushes), with the environment's value as the normal one (side 0
    and the warm-up answer it); a side flipped within a list changes nothing until the next list; a count below 0 from the
    host taken as 0;
  - send_if_long: the open list sent after the list's count of draws (none by count at 0), by the host's count on side 1.
Then broken variants must fail: the host asked at every read, an older host asked, another normal value handed to the host,
a negative count from the host kept, send_if_long reading the environment once.
And rings_flushed, the end of each send, moves the list (flushes) and drawn_at_send as the fixture's cmd_flush does (read
from the source).

    python -I -B tests/test_d3d12_ab_switches.py [--cxx clang++]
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
#include <string>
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
%(env_on)s
MkwVkHost host_table{};
const MkwVkHost* host = &host_table;
int side = 0, ab_whole = 1, ab_every = 0;   // (the A/B's side now, and side 1's values)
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
    return normal;
}
%(list_switches)s

// ---- send_if_long's: the draws counted, the open list, its send (rings_flushed's first two lines, read from the source)
std::atomic<int64_t> st_drawn{0};
int64_t drawn_at_send = 0;
struct ID3D12GraphicsCommandList {};
ID3D12GraphicsCommandList open_list;
ID3D12GraphicsCommandList* cmd_open() { return &open_list; }
int sends = 0;
uint64_t cmd_flush() {
    sends++;
    flushes++;
    drawn_at_send = st_drawn.load(std::memory_order_relaxed);
    return flushes;
}
%(send_if_long)s

int draw(int n) {   // (n draws, each followed by send_if_long as the replay's ops are: the sends made)
    const int before = sends;
    for (int i = 0; i < n; i++) st_drawn++, send_if_long();
    return sends - before;
}
}  // namespace d3d

using namespace d3d;

// argv: the host's version, 1 when it has ab_value, the environment's RX_D3D12_WHOLE_CBUFS (0 or 1) and RX_D3D12_SEND_EVERY
// as the run reads them
int main(int argc, char** argv) {
    if (argc < 5) return 2;
    host_table.version = (uint32_t)atoi(argv[1]);
    host_table.ab_value = atoi(argv[2]) ? host_ab_value : nullptr;
    const bool live = host_table.version >= 36 && atoi(argv[2]);
    const bool env_whole = atoi(argv[3]) != 0;
    const int env_every = atoi(argv[4]);
    const auto sw = [](bool whole, int every) { return list_switches().whole_cbufs == whole && list_switches().send_every == every; };

    // (side 0: the environment's values, the host asked once for each with them as the normal ones)
    CHECK(sw(env_whole, env_every), "side 0: whole %%d, every %%d, not the environment's %%d and %%d", list_switches().whole_cbufs,
          list_switches().send_every, env_whole, env_every);
    if (live)
        CHECK(asked.size() == 2 && asked[0].name == "RX_D3D12_WHOLE_CBUFS" && asked[0].normal == env_whole &&
                  asked[1].name == "RX_D3D12_SEND_EVERY" && asked[1].normal == env_every,
              "the host asked %%zu times, not for each switch with the environment's value as the normal one", asked.size());
    else
        CHECK(asked.empty(), "a host of version %%u, ab_value %%s, asked %%zu times", host_table.version,
              host_table.ab_value ? "set" : "none", asked.size());
    for (int i = 0; i < 10; i++) list_switches();
    CHECK(asked.size() == (live ? 2u : 0u), "the host asked again within the list: %%zu times", asked.size());
    // (side 1 within the list: nothing changes until the next)
    side = 1;
    CHECK(sw(env_whole, env_every), "the side flipped within a list changed its values: whole %%d, every %%d",
          list_switches().whole_cbufs, list_switches().send_every);
    flushes++;
    CHECK(live ? sw(true, 0) : sw(env_whole, env_every), "side 1, the next list: whole %%d, every %%d", list_switches().whole_cbufs,
          list_switches().send_every);
    CHECK(asked.size() == (live ? 4u : 0u) && (!live || (asked[2].list == 1 && asked[3].list == 1)),
          "the next list: the host asked %%zu times in all", asked.size());
    ab_every = -7, flushes++;
    CHECK(list_switches().send_every == (live ? 0 : env_every), "a count of -7 from the host: %%d", list_switches().send_every);
    ab_whole = 0, ab_every = 64, flushes++;
    CHECK(live ? sw(false, 64) : sw(env_whole, env_every), "side 1 of 0 and 64: whole %%d, every %%d", list_switches().whole_cbufs,
          list_switches().send_every);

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
    if (bad) return 1;
    printf("ok\n");
    return 0;
}
"""

# (the runs: the environment, the host's version and whether it has ab_value, and the values the run must read from them)
RUNS = [
    ({}, 36, 1, 0, 128),
    ({"RX_D3D12_WHOLE_CBUFS": "1", "RX_D3D12_SEND_EVERY": "64"}, 36, 1, 1, 64),
    ({"RX_D3D12_SEND_EVERY": "0"}, 36, 1, 0, 0),
    ({"RX_D3D12_WHOLE_CBUFS": "0", "RX_D3D12_SEND_EVERY": "-5"}, 36, 1, 0, 0),
    ({"RX_D3D12_WHOLE_CBUFS": "1", "RX_D3D12_SEND_EVERY": "32"}, 35, 1, 1, 32),
    ({"RX_D3D12_SEND_EVERY": "100"}, 36, 0, 0, 100),
]

BROKEN = [
    ("the host asked at every read", "list_switches", "if (w.list != flushes) {", "if (true) {"),
    ("an older host asked", "list_switches", "host->version >= 36 && host->ab_value", "host->ab_value"),
    ("another normal value handed to the host", "list_switches", 'host->ab_value("RX_D3D12_SEND_EVERY", every)',
     'host->ab_value("RX_D3D12_SEND_EVERY", 128)'),
    ("a negative count from the host kept", "list_switches", 'std::max(0, host->ab_value("RX_D3D12_SEND_EVERY", every))',
     'host->ab_value("RX_D3D12_SEND_EVERY", every)'),
    ("send_if_long reading the environment once", "send_if_long", "const int64_t every = list_switches().send_every;",
     'static const int64_t every = getenv("RX_D3D12_SEND_EVERY") ? std::max(0, atoi(getenv("RX_D3D12_SEND_EVERY"))) : 128;'),
]


def run(command, env=None):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300, env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


def check(cxx, folder, cuts, name):
    """What is wrong with the switches built from these cuts (none: they do what the docstring says)"""
    (folder / (name + ".cpp")).write_text(HARNESS % cuts, encoding="utf-8")
    exe = folder / (name + ".exe")
    rc, out = run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                   "-Wno-missing-field-initializers", "-I", str(ROOT / "gpu" / "vk"), str(folder / (name + ".cpp")),
                   "-o", str(exe)] + (["-static"] if os.name == "nt" else []))   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    if rc:
        return ["it does not build:\n" + out[:3000]]
    problems = []
    for env, version, has_ab, whole, every in RUNS:
        e = {k: v for k, v in os.environ.items() if not k.startswith("RX_D3D12_")}
        e.update(env)
        rc, out = run([str(exe), str(version), str(has_ab), str(whole), str(every)], env=e)
        if rc:
            problems.append("%s, a host of version %d%s: %s" % (env or "no switches set", version,
                                                                 "" if has_ab else " without ab_value", out[:600]))
    return problems


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    p.add_argument("-v", "--verbose", action="store_true", help="each broken variant's first failure")
    args = p.parse_args()
    draw = DRAW.read_text(encoding="utf-8")
    cuts = {
        "env_on": block(DEVICE.read_text(encoding="utf-8"), "bool env_on(const char* name) {"),
        "list_switches": block(draw, "struct ListSwitches {") + ";\n" + block(draw, "const ListSwitches& list_switches() {"),
        "send_if_long": block(draw, "void send_if_long() {"),
    }
    failed = []
    flushed = block(draw, "void rings_flushed(uint64_t value) {")
    if "    flushes++;\n    drawn_at_send = st_drawn.load(std::memory_order_relaxed);\n" not in flushed:
        failed.append("rings_flushed does not move the list and drawn_at_send as the fixture's cmd_flush does: update the test")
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
    print("PASS: RX_D3D12_WHOLE_CBUFS and RX_D3D12_SEND_EVERY asked of the host's A/B once a list, the environment's without "
          "one; send_if_long sends by the list's count; %d broken variants fail" % len(BROKEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
