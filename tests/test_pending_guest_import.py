"""Check which guest pages a live or retiring GPU import still holds."""
import argparse
from pathlib import Path
import subprocess
import tempfile

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    source = (ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8")
    start = source.index("int memory_guest_imported(")
    function = source[start:source.index("\n}", start) + 2]
    fixture = r"""
#include <cassert>
#include <cstdint>
#include <deque>
#include <map>
#include <mutex>
#include <vector>

struct Pool { uint64_t lo, hi, memory; Pool* held_next; };
std::map<uint64_t, Pool> imported;
std::deque<decltype(imported)::node_type> retired_pools, evicted_pools;
Pool* retired_held = nullptr;   // (RX_VK_RETIRED_HELD's list: =0's walk here; tests/test_retired_held.py checks the list)
uint64_t retired_walk_frees, retired_walk_free_seen;
bool retired_held_on() { return false; }
std::mutex pools_mu, bg_mu;
std::map<uint64_t, uint64_t> bg_inflight;
std::vector<std::pair<uint64_t, Pool>> bg_ready;
struct DeadImport { uint64_t lo, bytes; };
std::deque<DeadImport> dead_imports;
""" + function + r"""

int main() {
    auto check = [] {
        assert(!memory_guest_imported(0x1000, 0x2000));
        assert(!memory_guest_imported(0x5000, 0x6000));
        assert(!memory_guest_imported(0x6000, 0x7000));
        assert(memory_guest_imported(0x2000, 0x3000));
        assert(memory_guest_imported(0x4000, 0x6000));
        assert(memory_guest_imported(0x1000, 0x6000));
    };
    dead_imports.push_back({0x2000, 0x3000});
    check();
    dead_imports.clear();
    bg_inflight.emplace(0x2000, 0x5000);
    check();
    bg_inflight.clear();
    bg_ready.emplace_back(0x2000, Pool{0x2000, 0x5000, 1});
    check();
    bg_ready.clear();
    assert(!memory_guest_imported(0x2000, 0x5000));
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        cpp = Path(tmp) / "check.cpp"
        exe = Path(tmp) / "check.exe"
        cpp.write_text(fixture, encoding="utf-8")
        subprocess.run([args.cxx, "-std=c++17", str(cpp), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], cwd=tmp, check=True)


if __name__ == "__main__":
    main()
