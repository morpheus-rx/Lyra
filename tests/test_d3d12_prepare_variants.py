"""The vertex-input variants of the preparation on the Direct3D 12 back end (gpu/d3d12/d3d_shader.cpp prepare_attributes,
gpu/d3d12/d3d_prepare.cpp prepare_variants; docs/d3d12.md section 3.5): a program of the game's shader list is made for a
draw with nothing bound, and also with the vertex formats its draws read that change its key: bone indices as RGBA8UI at
attribute 6, or 6 and 7, and packed signed normalized 10:10:10:2 (RGB10A2SN) at attributes 1 and 2, alone and with the
bone ones. Without the SNORM ones, most graphics programs a walk draws matched no prepared variant.

Cut out of the sources and run on made-up stages (no game data):
  - prepare_attributes: the plain variant all float; each variant only for a stage that reads its attributes (6; 6 and 7;
    1 and 2), the formats it sets and nothing else; and its key (graphics_key, with attribute_type_of and
    snorm_packed_locations) the key of a draw whose attributes are stored that way at offsets and streams of their own,
    with float formats elsewhere, where the plain variant's key is not;
  - prepare_variants, with a stand-in prepare_program: the plain variant, its bone ones while each is translated, then the
    SNORM one and its bone ones, also when the plain one is kept (a cache prepared before them); nothing past a variant
    that reads nothing more or is kept; no SNORM one when the plain one is left to play or not one; kNoCache ends it.

    python -I -B tests/test_d3d12_prepare_variants.py [--cxx clang++]
"""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
SHADER = D3D12 / "d3d_shader.cpp"
SHADER_H = D3D12 / "d3d_shader.h"
PREPARE = D3D12 / "d3d_prepare.cpp"
RX_NVN = ROOT / "gpu" / "render" / "rx_nvn.h"
NVN_API = ROOT / "gpu" / "render" / "nvn_api.h"

PROGRAM = r'''
#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>
#include "%(nvn_api)s"

static int failed = 0;
#define CHECK(what, ok, ...) \
    do { \
        if (!(ok)) { \
            std::printf("FAIL: %%s: ", what); \
            std::printf(__VA_ARGS__); \
            std::printf("\n"); \
            failed++; \
        } \
    } while (0)

%(va_st)s

namespace Shader {
enum class AttributeType : uint8_t { Float, SignedInt, UnsignedInt, SignedScaled, UnsignedScaled, Disabled };
}

// (a stage's key and the generic attributes its header says it reads)
struct Header {
    struct {
        uint32_t reads = 0;
        std::array<bool, 4> InputGeneric(size_t g) const {
            const bool r = (reads >> g) & 1;
            return {r, false, r, false};
        }
    } vtg;
    struct {
        bool HasOutputComponents(int i) const { return i == 0; }
    } ps;
};
struct Code {
    uint64_t key = 0;
    Header h;
};
static const Header& header_of(const Code& c) { return c.h; }
static uint64_t hash_bytes(const void* p, size_t n, uint64_t h) {
    for (size_t i = 0; i < n; i++) h = (h ^ ((const uint8_t*)p)[i]) * 1099511628211ull;
    return h;
}

%(prepared)s;
%(snorm_bit)s;

%(attributes)s
%(packed)s
%(type_of)s
%(graphics_key)s

namespace {
%(variants)s
}  // namespace

static uint32_t word(uint32_t fmt, uint32_t offset = 0, uint32_t stream = 0) {
    nvn_va_st a{};
    a.fmt = fmt, a.offset = offset, a.stream = stream;
    uint32_t w;
    std::memcpy(&w, &a, sizeof w);
    return w;
}
static uint32_t fmt_at(const uint32_t v[16], int i) {
    nvn_va_st a;
    std::memcpy(&a, &v[i], sizeof a);
    return a.fmt;
}

static void attributes() {
    const uint32_t all = 0xffff, normals = 1u << 0 | 1u << 1 | 1u << 2 | 1u << 3, bones = 1u << 6 | 1u << 7;
    uint32_t v[16];
    std::memset(v, 0xff, sizeof v);
    CHECK("the plain variant", prepare_attributes(0, all, v) && fmt_at(v, 1) == 0 && fmt_at(v, 6) == 0 && v[15] == 0,
          "not all float");
    // (each variant only where the stage reads its attributes)
    CHECK("SNORM, reading 1 and 2", prepare_attributes(kPrepareSnorm, normals, v), "refused");
    for (int i = 0; i < 16; i++)
        CHECK("SNORM's formats", fmt_at(v, i) == (i == 1 || i == 2 ? (uint32_t)NVN_FORMAT_RGB10A2SN : 0u), "attribute %%d: %%u", i,
              fmt_at(v, i));
    CHECK("SNORM's packed locations", snorm_packed_locations(v) == 6u, "%%x", snorm_packed_locations(v));
    CHECK("SNORM, reading 1 alone", !prepare_attributes(kPrepareSnorm, 1u << 0 | 1u << 1, v), "made");
    CHECK("SNORM, reading 2 alone", !prepare_attributes(kPrepareSnorm, 1u << 0 | 1u << 2, v), "made");
    CHECK("bones at 6, reading 6", prepare_attributes(1, 1u << 6, v) && fmt_at(v, 6) == NVN_FORMAT_RGBA8UI && fmt_at(v, 7) == 0,
          "6: %%u, 7: %%u", fmt_at(v, 6), fmt_at(v, 7));
    CHECK("bones at 6, reading 7 alone", !prepare_attributes(1, 1u << 7, v), "made");
    CHECK("bones at 6 and 7, reading 6 alone", !prepare_attributes(2, 1u << 6, v), "made");
    CHECK("SNORM with bones at 6 and 7", prepare_attributes(kPrepareSnorm | 2, normals | bones, v) &&
          fmt_at(v, 1) == NVN_FORMAT_RGB10A2SN && fmt_at(v, 2) == NVN_FORMAT_RGB10A2SN && fmt_at(v, 6) == NVN_FORMAT_RGBA8UI &&
          fmt_at(v, 7) == NVN_FORMAT_RGBA8UI && fmt_at(v, 0) == 0, "formats %%u %%u %%u %%u", fmt_at(v, 1), fmt_at(v, 2),
          fmt_at(v, 6), fmt_at(v, 7));
    CHECK("SNORM with bones, no bones read", !prepare_attributes(kPrepareSnorm | 1, normals, v), "made");
    CHECK("SNORM with bones, no 2 read", !prepare_attributes(kPrepareSnorm | 1, 1u << 1 | bones, v), "made");

    // (its key: a draw's, whose attributes sit at offsets and streams of their own, float formats elsewhere)
    Code vs, fs;
    vs.key = 0x1234, fs.key = 0x5678;
    const uint8_t outputs[8]{};
    for (const bool skinned : {false, true}) {
        vs.h.vtg.reads = normals | (skinned ? bones : 0);
        uint32_t draw[16]{};
        draw[0] = word(NVN_FORMAT_RGB32F, 0, 0);
        draw[1] = word(NVN_FORMAT_RGB10A2SN, 12, 0);
        draw[2] = word(NVN_FORMAT_RGB10A2SN, 16, 1);
        draw[3] = word(NVN_FORMAT_RG16F, 0, 2);
        draw[9] = word(NVN_FORMAT_RGBA8UI, 4, 3);   // (not read: not keyed)
        if (skinned) draw[6] = word(NVN_FORMAT_RGBA8UI, 20, 1), draw[7] = word(NVN_FORMAT_RGBA8UI, 24, 1);
        uint32_t plain[16], snorm[16];
        prepare_attributes(0, vs.h.vtg.reads, plain);
        prepare_attributes(kPrepareSnorm | (skinned ? 2 : 0), vs.h.vtg.reads, snorm);
        const uint64_t want = graphics_key(vs, &fs, draw, outputs);
        CHECK(skinned ? "a skinned draw's key" : "a draw's key", graphics_key(vs, &fs, snorm, outputs) == want,
              "the SNORM variant's key is not the draw's");
        CHECK(skinned ? "a skinned draw's key" : "a draw's key", graphics_key(vs, &fs, plain, outputs) != want,
              "the plain variant's key is the draw's (no SNORM variant needed?)");
    }
}

static void variants() {
    struct Case {
        const char* what;
        std::vector<Prepared> answers;   // (what the stand-in prepare_program says, in the order it is asked)
        std::vector<int> asked;
        Prepared first;
    };
    using P = Prepared;
    const int S = kPrepareSnorm;
    const Case cases[] = {
        {"a plain program, nothing more read", {P::kQueued, P::kNoVariant, P::kNoVariant}, {0, 1, S}, P::kQueued},
        {"a skinned SNORM program, all translated", {P::kQueued, P::kQueued, P::kQueued, P::kQueued, P::kQueued, P::kQueued},
         {0, 1, 2, S, S | 1, S | 2}, P::kQueued},
        {"bones at 6 only, SNORM", {P::kQueued, P::kQueued, P::kNoVariant, P::kQueued, P::kQueued, P::kNoVariant},
         {0, 1, 2, S, S | 1, S | 2}, P::kQueued},
        {"kept (a cache prepared before the SNORM variants)", {P::kKept, P::kQueued, P::kQueued, P::kNoVariant},
         {0, S, S | 1, S | 2}, P::kKept},
        {"kept, SNORM kept too", {P::kKept, P::kKept}, {0, S}, P::kKept},
        {"left to play", {P::kAsksState}, {0}, P::kAsksState},
        {"failing with nothing bound", {P::kFailed}, {0}, P::kFailed},
        {"not one", {P::kNotOne}, {0}, P::kNotOne},
        {"a bone variant failing, SNORM still made", {P::kQueued, P::kFailed, P::kQueued, P::kNoVariant}, {0, 1, S, S | 1},
         P::kQueued},
        {"no cache", {P::kNoCache}, {0}, P::kNoCache},
        {"no cache at the SNORM one", {P::kQueued, P::kNoVariant, P::kNoCache}, {0, 1, S}, P::kNoCache},
    };
    for (const Case& c : cases) {
        std::vector<int> asked;
        const Prepared r = prepare_variants([&](int inputs) {
            const Prepared a = asked.size() < c.answers.size() ? c.answers[asked.size()] : P::kNoVariant;
            asked.push_back(inputs);
            return a;
        });
        std::string got, want;
        for (const int i : asked) got += std::to_string(i) + " ";
        for (const int i : c.asked) want += std::to_string(i) + " ";
        CHECK(c.what, asked == c.asked, "asked for %%s, not %%s", got.c_str(), want.c_str());
        CHECK(c.what, r == c.first, "returned %%d, not %%d", (int)r, (int)c.first);
    }
}

int main() {
    attributes();
    variants();
    if (!failed) std::printf("ok: the preparation's vertex-input variants (bones, packed SNORM, both) key as draws do\n");
    return failed ? 1 : 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    shader, header, prepare, rx_nvn = (p.read_text(encoding="utf-8") for p in (SHADER, SHADER_H, PREPARE, RX_NVN))
    va_at = find(rx_nvn, "typedef struct { uint32_t fmt : 8, offset : 19, stream : 5; } nvn_va_st;", where=RX_NVN)
    parts = {
        "nvn_api": NVN_API.as_posix(),
        "va_st": rx_nvn[va_at:rx_nvn.index("\n", va_at)],
        "prepared": block(header, "enum class Prepared {", where=SHADER_H),
        "snorm_bit": header[find(header, "constexpr int kPrepareSnorm", where=SHADER_H):].split(";", 1)[0],
        "attributes": block(shader, "bool prepare_attributes(int inputs, uint32_t reads, uint32_t vattr[16]) {", where=SHADER),
        "packed": block(shader, "uint32_t snorm_packed_locations(const uint32_t vattr[16]) {", where=SHADER),
        "type_of": block(shader, "Shader::AttributeType attribute_type_of(uint32_t vattr) {", where=SHADER),
        "graphics_key": block(shader, "uint64_t graphics_key(const Code& vs, const Code* fs, const uint32_t vattr[16], "
                                      "const uint8_t color_types[8]) {", where=SHADER),
        "variants": "template <class F>\n" + block(prepare, "Prepared prepare_variants(F one) {", where=PREPARE),
    }
    with tempfile.TemporaryDirectory(prefix="d3d12-prepare-variants-") as tmp:
        cpp = Path(tmp) / "variants.cpp"
        cpp.write_text(PROGRAM % parts, encoding="utf-8")
        exe = Path(tmp) / ("variants.exe" if sys.platform == "win32" else "variants")
        cmd = [args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
        if sys.platform == "win32":
            cmd.insert(1, "-static")
        subprocess.run(cmd, check=True)
        r = subprocess.run([str(exe)])
    return 1 if r.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
