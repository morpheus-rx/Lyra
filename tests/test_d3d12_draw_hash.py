"""The Direct3D 12 back end's in-memory keys (gpu/d3d12/d3d_draw.cpp hash_bytes): the keys each draw makes of its pipeline's
state and of its stages' sampler tables are hashed several bytes at a time, and keep apart the states they are made of.

Each draw hashes its state into the key of its pipeline (graphics_pipeline, fixed_key: 440 bytes of blend, rasterizer and
depth state in 17 pieces) and each stage's samplers into the key of their table (sampler_table: 52 bytes a sampler, a
table of 12 to 33 of them in Castle Town's market). A byte at a time, with a multiply after each, those keys took 8.9 % of
the replay threads' time on the CPU standing still there. hash_bytes is cut out of the source and run here against a
byte-at-a-time FNV-1a, in turn, on the same bytes:
  - a table of 27 samplers (1,404 bytes in one piece, as sampler_table hashes it) and a pipeline's fixed state (440
    bytes in fixed_key's pieces) hash at least three times as fast as a byte at a time (the fastest of 45 tries of 2000
    keys, taken in turn with the other: a busy machine slows both alike);
  - a million samplers that differ in their last field, and a million that differ in two others, give a million keys
    each; 0 to 16 zero bytes give 17 keys; the same bytes with another seed, and two values hashed in turn in the other
    order, give another key.

    python -I -B tests/test_d3d12_draw_hash.py [--cxx clang++]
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

HARNESS = r"""
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <unordered_set>
#include <vector>

namespace d3d {
int bad = 0;
volatile uint64_t keep;   // (the keys timed: kept, so none is left out)
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

// ---- gpu/d3d12/d3d_draw.cpp, cut
%(hash_bytes)s
%(hash_of)s

// ---- the checks
uint64_t fnv(const void* p, size_t n, uint64_t h) {   // (a byte at a time, as before)
    const uint8_t* b = (const uint8_t*)p;
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 0x100000001b3ull;
    return h;
}
typedef uint64_t (*Hash)(const void* p, size_t n, uint64_t h);
template <Hash F, class T>
uint64_t of(const T& v, uint64_t h) {   // (hash_of, with either)
    return F(&v, sizeof v, h);
}
struct Sampler {   // (D3D12_SAMPLER_DESC's 52 bytes)
    uint32_t filter, u, v, w;
    float bias;
    uint32_t aniso, compare;
    float border[4];
    float min_lod, max_lod;
};
static_assert(sizeof(Sampler) == 52, "a sampler's description is 52 bytes");
struct Fixed {   // (what fixed_key hashes, 440 bytes)
    uint32_t alpha_to_coverage, independent_blend;
    uint32_t blend[8][10];   // (a target's blend, field by field)
    uint32_t raster[11];
    uint32_t depth[6], front[4], back[4];
    uint32_t sample_mask, topology_type, strip_cut;
};
static_assert(sizeof(Fixed) == 440, "a pipeline's fixed state is 440 bytes");
// A pipeline's fixed state as fixed_key hashes it: 17 pieces in turn, each a size the compiler knows
template <Hash F>
uint64_t fixed_key_with(const Fixed& f, uint64_t h) {
    h = of<F>(f.alpha_to_coverage, h);
    h = of<F>(f.independent_blend, h);
    for (const auto& w : f.blend) h = of<F>(w, h);
    h = of<F>(f.raster, h);
    h = of<F>(f.depth, h);
    h = of<F>(f.front, h);
    h = of<F>(f.back, h);
    h = of<F>(f.sample_mask, h);
    h = of<F>(f.topology_type, h);
    return of<F>(f.strip_cut, h);
}
// A sampler table as sampler_table hashes it: in one piece, its size known at run time
template <Hash F>
uint64_t table_key_with(const std::vector<Sampler>& t, uint64_t h) {
    return F(t.data(), sizeof(Sampler) * t.size(), h ^ t.size());
}
// The time of one key, the fastest of 2000 keys made 15 times. The bytes count as written before each key (so the compiler
// mixes them in again each time, as the draws' state is new each time)
template <class K, class T>
double ns_per_key(K&& key, T& bytes) {
    double best = 1e30;
    uint64_t sink = 0;
    for (int trial = 0; trial < 15; trial++) {
        const auto t0 = std::chrono::steady_clock::now();
        for (int i = 0; i < 2000; i++) {
            asm volatile("" : : "r"(&bytes) : "memory");
            sink += key((uint64_t)i);
        }
        const auto t1 = std::chrono::steady_clock::now();
        best = std::min(best, std::chrono::duration<double, std::nano>(t1 - t0).count() / 2000);
    }
    keep = sink;
    return best;
}
template <class A, class B, class T>
void speed(A&& ours_key, B&& theirs_key, T& bytes, const char* what) {
    double ours = 1e30, theirs = 1e30;
    for (int round = 0; round < 3; round++) {   // (in turn: a busy machine slows both alike)
        ours = std::min(ours, ns_per_key(ours_key, bytes));
        theirs = std::min(theirs, ns_per_key(theirs_key, bytes));
    }
    CHECK(theirs >= 3 * ours, "%%s: %%.0f ns, a byte at a time %%.0f (%%.1f times as fast; 3 at least)", what, ours, theirs,
          theirs / ours);
    printf("%%s: %%.0f ns, a byte at a time %%.0f\n", what, ours, theirs);
}
void speeds() {
    std::vector<Sampler> table(27);
    for (size_t i = 0; i < table.size(); i++)
        for (size_t k = 0; k < sizeof(Sampler); k++) ((uint8_t*)&table[i])[k] = (uint8_t)(i * 52 + k * 37 + 11);
    speed([&](uint64_t h) { return table_key_with<hash_bytes>(table, h); }, [&](uint64_t h) { return table_key_with<fnv>(table, h); },
          table, "a table of 27 samplers (1,404 bytes in one piece)");
    Fixed f;
    for (size_t k = 0; k < sizeof f; k++) ((uint8_t*)&f)[k] = (uint8_t)(k * 37 + 11);
    speed([&](uint64_t h) { return fixed_key_with<hash_bytes>(f, h); }, [&](uint64_t h) { return fixed_key_with<fnv>(f, h); }, f,
          "a pipeline's fixed state (440 bytes in fixed_key's 17 pieces)");
}
void apart() {
    std::unordered_set<uint64_t> keys;
    Sampler s{};
    s.filter = 0x15, s.u = s.v = s.w = 1, s.aniso = 1, s.compare = 1, s.max_lod = 1000.0f;
    for (uint32_t i = 0; i < 1000000; i++) {   // (MaxLOD: the last 4 bytes, past the last 8 whole)
        Sampler x = s;
        x.max_lod = (float)i * 0.25f;
        keys.insert(hash_bytes(&x, sizeof x));
    }
    CHECK(keys.size() == 1000000, "a million samplers apart in their MaxLOD: %%zu keys", keys.size());
    keys.clear();
    for (uint32_t i = 0; i < 1000; i++)
        for (uint32_t j = 0; j < 1000; j++) {
            Sampler x = s;
            x.u = i, x.border[3] = (float)j;
            keys.insert(hash_bytes(&x, sizeof x));
        }
    CHECK(keys.size() == 1000000, "a million samplers apart in an address mode and a border colour: %%zu keys", keys.size());
    keys.clear();
    const uint8_t zeros[16] = {};
    for (size_t n = 0; n <= 16; n++) keys.insert(hash_bytes(zeros, n));
    CHECK(keys.size() == 17, "0 to 16 zero bytes: %%zu keys (17)", keys.size());
    CHECK(hash_bytes(&s, sizeof s, 1) != hash_bytes(&s, sizeof s, 2), "the same bytes with another seed: the same key");
    const uint32_t a = 7, b = 9;
    CHECK(hash_of(a, hash_of(b, 5)) != hash_of(b, hash_of(a, 5)), "two values in turn: the same key in either order");
}
}  // namespace d3d

int main() {
    d3d::speeds();
    d3d::apart();
    if (d3d::bad) return 1;
    printf("PASS: the draw's keys hash several bytes at a time and keep their states apart\n");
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
    code = HARNESS % {
        "hash_bytes": block(src, "uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {"),
        "hash_of": "template <class T>\n" + block(src, "uint64_t hash_of(const T& v, uint64_t h) {"),
    }
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-draw-hash-") as temporary:
        folder = Path(temporary)
        (folder / "draw_hash_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_draw_hash_test.exe"
        # (-O2: as the renderer is built)
        if run([args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                str(folder / "draw_hash_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: hash_bytes does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: the draw's keys are hashed a byte at a time, or keep their states apart less well")
            return 1
    print("PASS: hash_bytes hashes the draw's keys several bytes at a time and keeps their states apart")
    return 0


if __name__ == "__main__":
    sys.exit(main())
