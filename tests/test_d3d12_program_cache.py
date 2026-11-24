"""The Direct3D 12 back end keeps the programs it translates between runs (gpu/d3d12/d3d_progcache.cpp, docs/d3d12.md section
3.5): a program read from the cache is the program translation made, and the cache is used only by the translator that made it.

At the save, translation stopped the frames for 4 to 15 s at a time after loading, 30 to 90 s in all, in every run. The cache
file (cache/longshot_d3d12_programs.bin in the game folder) holds each program translate_into and translate_mesh_into made, as
a record: each stage's DXIL, Eden's Shader::Info, its registers and own constants, the texture answers its variant was made for.
program_for (d3d_shader.cpp) reads a key's records at the key's first want, and writes each program it translates.

Its record code (Reader to ProgramFile) is cut out of d3d_progcache.cpp and run here against Eden's own shader_info.h, with
d3d_shader.h's Stage and Program:
- programs made up at random (every field, Shader::Info's bytes and containers) read back as they were, and written again to
  the same bytes;
- a record cut short, or with a byte more, reads as none, and one damaged anywhere reads without a byte read past its end (the
  bytes end where a page no read may touch starts) or a count past its bytes; one with a descriptor array of more than
  kMaxDescriptorCount reads as none;
- a record with a texture answer past its program's stages, or past its stage's descriptors, reads as none (one within
  reads), and a record damaged anywhere that reads has none such;
- the file: its records listed when it opens again, each read once and in its order; a record added in a run listed and read
  in it too (the preparation's, d3d_prepare.cpp, by the run's draws); a record cut short by a run's end cut off, the records
  added after it read; another stamp, magic or layout, or a file too short to have a head, started again;
- a record damaged on the disk, a byte of a stage's DXIL or of its key: not read, the records beside it read.

A record damaged on the disk was read as it lay: a stage's DXIL went to the driver unchecked (its hash the BYPASS value,
docs/d3d12.md section 3.5: nothing on the way checks it), and an answer whose stage or descriptor no longer was one of the
program's had d3d_shader.cpp canonical_answer and still_valid index past its stages or their descriptors at the next draw.

Read from the sources: that Shader::Info's members but INFO_CONTAINERS are plain data (its bytes are written as they lie, an
address of this run in them none); that every member of Stage and Program is in the records but the key and this run's
pipelines; program_for's wiring; and the stamp (translator_stamp, gpu/d3d12/build.py STAMPED): the translator's sources, what
it is told of the GPU and the environment, and each switch it reads in the stamp, or the cache off while it is set; and
the RX_VK_ and EDEN_ switches it takes (kTranslation) exactly the ones the translator's sources read. The DLL builds the
menu, the FPS counter and the performance summary from gpu/vk too, which read RX_VK_ switches of their own: a stamp that
took every RX_VK_ switch set made the cache again for a run with one of them (RX_VK_PERF_INTERVAL, the summaries' period).

    python -I -B tests/test_d3d12_program_cache.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, between, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / "gpu"
D3D12 = GPU / "d3d12"
SHADER = D3D12 / "d3d_shader.cpp"
SHADER_H = D3D12 / "d3d_shader.h"
CACHE = D3D12 / "d3d_progcache.cpp"
BUILD = D3D12 / "build.py"
INFO_H = GPU / "vk" / "eden" / "shader_recompiler" / "shader_info.h"
# (the translator's sources, as gpu/d3d12/build.py shader_stamp hashes them: every switch they read is an RX_VK_ or EDEN_ one)
TRANSLATOR = [GPU / "vk" / "eden", GPU / "vk" / "sirit", GPU / "vk" / "compat"]
# (gpu/d3d12/build.py translator_includes, the ones Eden's shader_info.h reads, and FORCED)
INCLUDES = [GPU / "vk" / "compat", GPU / "compat", GPU / "vk" / "eden", GPU / "third_party" / "suyu"]
FORCED = ["algorithm", "cstdio", "cstdlib", "cstring", "functional", "string", "vector"]

# Switches the stamped sources read that are not in the stamp and do not turn the cache off: why not
NOT_TRANSLATION = {
    "RX_D3D12_LOG_SIGS": "it logs the stages' signatures",
    "RX_D3D12_MESA": "the Mesa DLL it names: its version and the DLL's size and time are in the stamp",
    "RX_D3D12_DXC": "the DXC it names: its version and the DLL's size and time are in the stamp (dxc_stamp)",
    "RX_D3D12_BLOCKS_NAN": "it patches only while RX_D3D12_BLOCKS is set, which turns the cache off",
    "RX_D3D12_NO_PROGRAM_CACHE": "the cache's own switch",
    "RX_D3D12_LOCKED_LOOKUPS": "it takes the registrations' lock for each lookup: the answers are the same",
    "RX_D3D12_DXIL_MEMO": "a stage takes the DXIL Mesa made of the same SPIR-V earlier in the run: the same DXIL",
    "RX_D3D12_PROGRAM_CACHE_FILE": "the cache's own switch: which file of cache/ it keeps",
}
# Switches the stamped sources read whose value the stamp holds: the reader it calls for it, and that reader's first line
IN_STAMP = {"RX_D3D12_NO_WAVE_FADD": ("(uint64_t)wave_fadd() |", "bool wave_fadd() {"),
            "RX_D3D12_NO_GROUP_FADD": ("(uint64_t)group_fadd() << 1,", "bool group_fadd() {"),
            "RX_D3D12_GM_LOOP": ("(uint64_t)global_table_loop << 5", "void translator_init() {"),
            "RX_D3D12_GP_TABLE": ("(uint64_t)gp_table_mode() << 6", "int gp_table_mode() {"),
            "RX_D3D12_SSBO_LOOP": ("(uint64_t)storage_search_loop << 9", "void translator_init() {"),
            "RX_D3D12_FRAGZ_NUDGE": ("(uint64_t)frag_z_nudge,", "uint32_t frag_z_nudge_for(uint32_t vendor) {")}
# Members of d3d_shader.h's Program not in a record
PROGRAM_NOT_KEPT = {"key": "the record's head", "pipelines": "this run's pipelines (d3d_draw.cpp)",
                    "making": "this run's worker job (d3d_jobs.cpp): a kept program is whole",
                    "mesh_native_making": "this run's worker job for its native half: a kept program is whole",
                    "prepared": "this run's: the preparation translated it (d3d_prepare.cpp); read back, a draw's like any"}
STAMPED = {"d3d_shader.cpp", "d3d_shader.h", "d3d_bank.cpp", "d3d_progcache.cpp", "d3d_hlsl.cpp", "d3d_hlsl.h"}
ENV_READ = re.compile(r"\b(?:getenv|env_on|env_int|EnvSwitch)\s*\(\s*\"([A-Za-z0-9_]+)\"")

HARNESS = r"""
#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <string>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <vector>

#include "shader_recompiler/runtime_info.h"
#include "shader_recompiler/shader_info.h"

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <io.h>
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#define _fseeki64 fseeko
#define _ftelli64 ftello
#define _fileno fileno
static int _chsize_s(int fd, long long size) { return ftruncate(fd, (off_t)size); }
#endif

namespace d3d {
struct Job;   // (d3d_internal.h's: a program's back half on a worker, never kept)
using JobRef = std::shared_ptr<Job>;
#include "shader_types.inc"
namespace {
#include "progcache.inc"
}  // namespace
}  // namespace d3d

// Plain data: bytes that are the value wherever they lie (no address in them). libc++'s std::pair is not trivially copyable (its
// assignment is its own), and a pair of plain data is plain
template <class T> struct plain : std::bool_constant<std::is_trivially_copyable_v<T>> {};
template <class A, class B> struct plain<std::pair<A, B>> : std::bool_constant<plain<A>::value && plain<B>::value> {};
template <class T, size_t N> struct plain<std::array<T, N>> : plain<T> {};
template <class T, size_t N> struct plain<T[N]> : plain<T> {};

#include "info_members.inc"

using namespace d3d;
using Rng = std::mt19937_64;

static int fails = 0;
#define EXPECT(ok, ...)                                                                                                     \
    do {                                                                                                                   \
        if (!(ok) && fails++ < 30) {                                                                                       \
            std::printf("FAIL: ");                                                                                         \
            std::printf(__VA_ARGS__);                                                                                      \
            std::printf("\n");                                                                                             \
        }                                                                                                                  \
    } while (0)

static void random_bytes(void* d, size_t n, Rng& rng) {
    for (size_t i = 0; i < n; i++) ((uint8_t*)d)[i] = (uint8_t)rng();
}

// The bytes of Shader::Info that are its containers' (INFO_CONTAINERS): the rest is plain data
static std::vector<bool> container_bytes() {
    static const Shader::Info i{};
    std::vector<bool> mask(sizeof(Shader::Info));
#define MASK(m)                                                                                                            \
    for (size_t k = 0; k < sizeof i.m; k++) mask[(size_t)((const uint8_t*)&i.m - (const uint8_t*)&i) + k] = true;
    INFO_CONTAINERS(MASK)
#undef MASK
    return mask;
}

// Each kind of container INFO_CONTAINERS names: a map, a list of lists, a list of descriptors (plain, each with its count)
template <class V> void fill_container(V& v, Rng& rng) {
    using T = typename V::value_type;
    if constexpr (requires { typename V::mapped_type; }) {
        v.clear();
        for (int n = (int)(rng() % 4); n > 0; n--) v[(typename V::key_type)(rng() % 300)] = (typename V::mapped_type)(rng() % 300);
    } else if constexpr (requires(T t) { t.data(); t.size(); }) {
        v.clear();
        v.resize(rng() % 4);
        for (auto& h : v) {
            h.resize(rng() % 6);
            random_bytes(h.data(), h.size() * sizeof(typename T::value_type), rng);
        }
    } else {
        static_assert(std::is_trivially_copyable_v<T>, "a kind of container this test does not fill");
        v.clear();
        v.resize(rng() % 4);   // (filled in place: their bytes, padding too, are what the record holds)
        random_bytes(v.data(), v.size() * sizeof(T), rng);
        for (T& d : v) d.count = (uint32_t)(rng() % 9);
    }
}

template <class V> bool same_container(const V& a, const V& b) {
    using T = typename V::value_type;
    if constexpr (requires { typename V::mapped_type; } || requires(T t) { t.data(); }) {
        return a == b;
    } else {
        return a.size() == b.size() && (a.empty() || !std::memcmp(a.data(), b.data(), a.size() * sizeof(T)));
    }
}

static void fill_info(Shader::Info& i, Rng& rng, const std::vector<bool>& mask) {
    uint8_t* raw = (uint8_t*)&i;
    for (size_t k = 0; k < sizeof i; k++)
        if (!mask[k]) raw[k] = (uint8_t)rng();
#define FILL(m) fill_container(i.m, rng);
    INFO_CONTAINERS(FILL)
#undef FILL
}

static bool same_info(const Shader::Info& a, const Shader::Info& b, const std::vector<bool>& mask, std::string& why) {
    const uint8_t *x = (const uint8_t*)&a, *y = (const uint8_t*)&b;
    for (size_t k = 0; k < sizeof a; k++)
        if (!mask[k] && x[k] != y[k]) return why = "Shader::Info's byte " + std::to_string(k), false;
#define SAME(m)                                                                                                            \
    if (!same_container(a.m, b.m)) return why = "Shader::Info::" #m, false;
    INFO_CONTAINERS(SAME)
#undef SAME
    return true;
}

static void fill_stage(Stage& st, Rng& rng, const std::vector<bool>& mask) {
    st.nvn_stage = (int)(rng() % 8);
    st.push = rng() & 1, st.runtime_data = rng() & 1, st.storage_atomics = rng() & 1;
    for (uint16_t& c : st.count) c = (uint16_t)rng();
    st.c1.resize(rng() % 3 ? rng() % 300 : 0);
    random_bytes(st.c1.data(), st.c1.size(), rng);
    st.dxil.resize(rng() % 2000);
    random_bytes(st.dxil.data(), st.dxil.size(), rng);
    for (std::vector<uint16_t>* regs : {&st.cbuf_reg, &st.ssbo_reg, &st.texbuf_reg, &st.imgbuf_reg, &st.tex_reg, &st.img_reg}) {
        regs->resize(rng() % 5);
        for (uint16_t& r : *regs) r = (uint16_t)rng();
    }
    fill_info(st.info, rng, mask);
}

/// The stage an answer numbers: the program's stages, then a mesh program's mesh_cs (d3d_shader.cpp stage_at)
static const Stage& stage_of(const Program& p, size_t k) {
    return k < p.stages.size() ? p.stages[k] : p.mesh_cs[k - p.stages.size()];
}

/// Each answer names one of its program's stages and one of that stage's descriptors: what d3d_shader.cpp canonical_answer and
/// still_valid index by it
static bool answers_within(const Program& p) {
    for (const Program::Answer& a : p.answers) {
        if (a.stage >= p.stages.size() + p.mesh_cs.size()) return false;
        const Shader::Info& info = stage_of(p, a.stage).info;
        if (a.desc >= (a.image ? info.image_descriptors.size() : info.texture_descriptors.size())) return false;
    }
    return true;
}

static std::unique_ptr<Program> random_program(Rng& rng, const std::vector<bool>& mask) {
    auto p = std::make_unique<Program>();
    p->key = rng();
    p->compute = rng() & 1, p->failed = rng() % 8 == 0, p->mesh = rng() & 1, p->mesh_task = rng() & 1;
    for (uint32_t& w : p->workgroup) w = (uint32_t)rng();
    p->vertex_inputs = (uint32_t)rng();
    p->mesh_task_threads = (uint32_t)rng();
    p->mesh_payload_words = (uint32_t)rng();
    p->mesh_prim = (int)rng();
    p->stages.resize(rng() % 4);   // (made in place: no Shader::Info is copied)
    for (Stage& st : p->stages) fill_stage(st, rng, mask);
    p->mesh_cs.resize(rng() % 3);
    for (Stage& st : p->mesh_cs) fill_stage(st, rng, mask);
    // (each answer a descriptor of one of its stages, as record_answers makes them)
    const size_t total = p->stages.size() + p->mesh_cs.size();
    for (int n = total ? (int)(rng() % 6) : 0; n > 0; n--) {
        const size_t k = rng() % total;
        const bool image = rng() & 1;
        const Shader::Info& info = stage_of(*p, k).info;
        const size_t descs = image ? info.image_descriptors.size() : info.texture_descriptors.size();
        if (descs) p->answers.push_back({(uint16_t)k, (uint16_t)(rng() % descs), (uint8_t)rng(), image});
    }
    return p;
}

static bool same_stage(const Stage& a, const Stage& b, const std::vector<bool>& mask, std::string& why) {
    if (a.nvn_stage != b.nvn_stage) return why = "nvn_stage", false;
    if (a.push != b.push || a.runtime_data != b.runtime_data || a.storage_atomics != b.storage_atomics) return why = "a flag", false;
    if (std::memcmp(a.count, b.count, sizeof a.count)) return why = "count", false;
    if (a.c1 != b.c1) return why = "c1", false;
    if (a.dxil != b.dxil) return why = "dxil", false;
    if (a.cbuf_reg != b.cbuf_reg || a.ssbo_reg != b.ssbo_reg || a.texbuf_reg != b.texbuf_reg || a.imgbuf_reg != b.imgbuf_reg ||
        a.tex_reg != b.tex_reg || a.img_reg != b.img_reg)
        return why = "a register list", false;
    return same_info(a.info, b.info, mask, why);
}

static bool same_program(const Program& a, const Program& b, const std::vector<bool>& mask, std::string& why) {
    if (a.key != b.key) return why = "key", false;
    if (a.compute != b.compute || a.failed != b.failed || a.mesh != b.mesh || a.mesh_task != b.mesh_task) return why = "a flag", false;
    if (std::memcmp(a.workgroup, b.workgroup, sizeof a.workgroup)) return why = "workgroup", false;
    if (a.vertex_inputs != b.vertex_inputs) return why = "vertex_inputs", false;
    if (a.mesh_task_threads != b.mesh_task_threads || a.mesh_payload_words != b.mesh_payload_words || a.mesh_prim != b.mesh_prim)
        return why = "a mesh word", false;
    if (a.answers.size() != b.answers.size() ||
        (!a.answers.empty() && std::memcmp(a.answers.data(), b.answers.data(), a.answers.size() * sizeof(Program::Answer))))
        return why = "answers", false;
    if (b.pipelines) return why = "pipelines (this run's)", false;
    for (int list = 0; list < 2; list++) {
        const std::vector<Stage>& x = list ? a.mesh_cs : a.stages;
        const std::vector<Stage>& y = list ? b.mesh_cs : b.stages;
        if (x.size() != y.size()) return why = list ? "mesh_cs" : "stages", false;
        for (size_t k = 0; k < x.size(); k++)
            if (!same_stage(x[k], y[k], mask, why)) return why = (list ? "mesh_cs " : "stage ") + std::to_string(k) + ": " + why, false;
    }
    return true;
}

// Bytes that end where a page no read may touch starts: a read past them stops the test
struct Guarded {
    uint8_t* base = nullptr;
    size_t room = 0;
    explicit Guarded(size_t most) {
#ifdef _WIN32
        SYSTEM_INFO si;
        GetSystemInfo(&si);
        const size_t page = si.dwPageSize;
        room = (most + page - 1) / page * page;
        base = (uint8_t*)VirtualAlloc(nullptr, room + page, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
        DWORD was = 0;
        if (!base || !VirtualProtect(base + room, page, PAGE_NOACCESS, &was)) std::printf("FAIL: no guard page\n"), std::exit(1);
#else
        const size_t page = (size_t)sysconf(_SC_PAGESIZE);
        room = (most + page - 1) / page * page;
        void* m = mmap(nullptr, room + page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (m == MAP_FAILED || mprotect((uint8_t*)m + room, page, PROT_NONE)) std::printf("FAIL: no guard page\n"), std::exit(1);
        base = (uint8_t*)m;
#endif
    }
    const uint8_t* place(const uint8_t* d, size_t n) {
        uint8_t* at = base + room - n;
        if (n) std::memcpy(at, d, n);
        return at;
    }
};

static int64_t file_size(const std::string& path) {
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return -1;
    int64_t n = -1;
    if (!_fseeki64(f, 0, SEEK_END)) n = _ftelli64(f);
    fclose(f);
    return n;
}

static void write_file(const std::string& path, const char* mode, const void* d, size_t n) {
    FILE* f = fopen(path.c_str(), mode);
    if (!f) return (void)std::printf("FAIL: %s does not open\n", path.c_str()), (void)fails++;
    if (n) fwrite(d, 1, n, f);
    fclose(f);
}

/// A byte of a file written over with its complement (damaged on the disk)
static void flip_byte(const std::string& path, int64_t at) {
    FILE* f = fopen(path.c_str(), "r+b");
    int c = EOF;
    if (f && !_fseeki64(f, at, SEEK_SET)) c = fgetc(f);
    if (c == EOF || _fseeki64(f, at, SEEK_SET) || fputc(c ^ 0xFF, f) == EOF)
        std::printf("FAIL: byte %lld of %s not written over\n", (long long)at, path.c_str()), fails++;
    if (f) fclose(f);
}

using Payloads = std::vector<std::vector<uint8_t>>;

// A record with a descriptor array of count elements in a list of a stage's Shader::Info: it reads only within kMaxDescriptorCount
// (a count of billions wraps a table's size)
template <class F> static void count_case(Rng& rng, Guarded& g, const std::vector<bool>& mask, const char* what, F list_of) {
    for (const uint32_t count : {kMaxDescriptorCount, kMaxDescriptorCount + 1}) {
        const auto p = random_program(rng, mask);
        if (p->stages.empty()) p->stages.resize(1), p->answers.clear();   // (its answers numbered its stages without it)
        auto& list = list_of(p->stages[0].info);
        if (list.empty()) list.resize(1);
        list[0].count = count;
        const std::vector<uint8_t> rec = record_of(*p);
        const bool read = program_of(p->key, g.place(rec.data(), rec.size()), rec.size()) != nullptr;
        EXPECT(read == (count <= kMaxDescriptorCount), "%s: an array of %u %s", what, count, read ? "reads" : "does not read");
    }
}

static void records(Rng& rng, Guarded& g, const std::vector<bool>& mask) {
    size_t most = 0, programs = 0;
    for (int t = 0; t < 300; t++) {
        const auto p = random_program(rng, mask);
        const std::vector<uint8_t> rec = record_of(*p);
        most = std::max(most, rec.size());
        const auto q = program_of(p->key, g.place(rec.data(), rec.size()), rec.size());
        std::string why;
        EXPECT(q && same_program(*p, *q, mask, why), "program %d (%zu bytes) read back with another %s", t, rec.size(),
              q ? why.c_str() : "nothing: it does not read");
        if (q) EXPECT(record_of(*q) == rec, "program %d read back writes other bytes", t);
        programs += q != nullptr;
        // cut short (the head, the last bytes, anywhere): none, and no byte read past the cut
        for (int c = 0; c < 48; c++) {
            const size_t n = c < 12 ? std::min<size_t>(c, rec.size() - 1) : c < 24 ? rec.size() - 1 - (c - 12) % rec.size()
                                                                                    : rng() % rec.size();
            EXPECT(!program_of(p->key, g.place(rec.data(), n), n), "program %d cut to %zu of %zu bytes reads", t, n, rec.size());
        }
        std::vector<uint8_t> more = rec;
        more.push_back((uint8_t)rng());
        EXPECT(!program_of(p->key, g.place(more.data(), more.size()), more.size()), "program %d with a byte more reads", t);
        // damaged: what it reads as is not checked, only that it reads within its bytes and its counts, its answers within its
        // stages and their descriptors
        for (int c = 0; c < 24; c++) {
            std::vector<uint8_t> bad = rec;
            for (int k = 1 + (int)(rng() % 4); k > 0; k--) bad[rng() % bad.size()] = (uint8_t)rng();
            const auto q = program_of(p->key, g.place(bad.data(), bad.size()), bad.size());
            EXPECT(!q || answers_within(*q), "program %d damaged reads with an answer past its stages or their descriptors", t);
        }
    }
#define COUNT_CASE(m) count_case(rng, g, mask, #m, [](Shader::Info& i) -> auto& { return i.m; });
    COUNT_CASE(constant_buffer_descriptors) COUNT_CASE(storage_buffers_descriptors) COUNT_CASE(texture_buffer_descriptors)
    COUNT_CASE(image_buffer_descriptors) COUNT_CASE(texture_descriptors) COUNT_CASE(image_descriptors)
#undef COUNT_CASE
    // every byte of a few records at 0xFF and at 0 (the counts' highest bytes among them)
    for (int t = 0; t < 4; t++) {
        const auto p = random_program(rng, mask);
        const std::vector<uint8_t> rec = record_of(*p);
        for (size_t at = 0; at < rec.size(); at++)
            for (const uint8_t v : {(uint8_t)0xFF, (uint8_t)0}) {
                std::vector<uint8_t> bad = rec;
                bad[at] = v;
                const auto q = program_of(p->key, g.place(bad.data(), bad.size()), bad.size());
                EXPECT(!q || answers_within(*q),
                       "a record with its byte %zu at %02x reads with an answer past its stages or their descriptors", at,
                       (unsigned)v);
            }
    }
    std::printf("records: %zu programs of 300 read back, the largest record %zu bytes\n", programs, most);
}

// A texture answer past its program's stages, or past its stage's descriptors: the record reads as none (canonical_answer and
// still_valid index the stages and their descriptors by it); one within reads
static void answer_cases(Rng& rng, Guarded& g, const std::vector<bool>& mask) {
    struct Case {
        size_t stage, desc;
        bool reads;
        const char* what;
    };
    int programs = 0;
    for (int t = 0; t < 400 && programs < 40; t++) {
        const auto p = random_program(rng, mask);
        const size_t total = p->stages.size() + p->mesh_cs.size();
        if (!total) continue;
        const size_t k = rng() % total;
        const bool image = rng() & 1;
        const Shader::Info& info = stage_of(*p, k).info;
        const size_t n = image ? info.image_descriptors.size() : info.texture_descriptors.size();
        if (!n) continue;
        programs++;
        const std::vector<Program::Answer> answers = p->answers;
        const Case cases[] = {{k, n - 1, true, "its stage's last descriptor"},
                              {total, 0, false, "a stage past its stages"},
                              {k, n, false, "a descriptor past its stage's"},
                              {0xFFFF, 0xFFFF, false, "stage and descriptor 0xFFFF"}};
        for (const Case& c : cases) {
            p->answers = answers;
            p->answers.insert(p->answers.begin() + (ptrdiff_t)(rng() % (answers.size() + 1)),
                              Program::Answer{(uint16_t)c.stage, (uint16_t)c.desc, (uint8_t)rng(), image});
            const std::vector<uint8_t> rec = record_of(*p);
            const bool read = program_of(p->key, g.place(rec.data(), rec.size()), rec.size()) != nullptr;
            EXPECT(read == c.reads, "an answer of %s (%s: stage %zu of %zu, descriptor %zu of %zu) %s", c.what,
                   image ? "an image" : "a texture", c.stage, total, c.desc, n, read ? "reads" : "does not read");
        }
    }
    EXPECT(programs == 40, "answers: %d programs with a descriptor to answer for", programs);
    std::printf("answers: one past its program's stages or their descriptors reads as none, in %d programs\n", programs);
}

static void file(Rng& rng, const std::string& folder, const std::vector<bool>& mask) {
    const std::string path = folder + "/programs.bin";
    const uint64_t stamp = 0x1234567890abcdefull, other = 0x0fedcba987654321ull;
    std::vector<uint8_t> a(100), b(7), c(3000), d, e(50);
    for (std::vector<uint8_t>* v : {&a, &b, &c, &e}) random_bytes(v->data(), v->size(), rng);
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.started && !f.cut && f.kept == 0 && f.end == kFileHead, "a new file");
        EXPECT(f.add(1, a) && f.add(2, b) && f.add(1, c), "records added");
        // (the preparation's records, read by the same run's draws: progcache_has and progcache_load look in unread)
        EXPECT(f.unread.count(2) == 1 && f.take(2) == Payloads{b} && f.unread.count(2) == 0,
               "a record added in this run listed and read back in it");
        f.close();
        EXPECT(file_size(path) == kFileHead + 3 * kRecordHead + 3107, "a new file's size: %lld", (long long)file_size(path));
    }
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && !f.started && !f.cut && f.kept == 3 && f.kept_bytes == 3107,
              "opened again: its records listed (%zu)", f.kept);
        EXPECT(f.take(1) == (Payloads{a, c}), "a key's records, in their order");
        EXPECT(f.take(1).empty(), "a record read once");
        EXPECT(f.take(3).empty(), "a key with no record");
        EXPECT(f.add(3, d), "an empty record added");
        EXPECT(f.take(2) == Payloads{b}, "a record read after one was added");
        f.close();
    }
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.kept == 4 && !f.cut, "the record added is listed");
        EXPECT(f.take(3) == Payloads{std::vector<uint8_t>{}}, "an empty record");
        f.close();
    }
    const int64_t whole = file_size(path);
    // a run's end in a record: its head and part of its payload, or part of its head
    const uint64_t head[2] = {9, 1000};
    write_file(path, "ab", head, sizeof head);
    write_file(path, "ab", a.data(), 10);
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.cut && !f.started && f.kept == 4 && f.end == whole, "a record cut short is cut off");
        EXPECT(file_size(path) == whole, "the file cut back to its last whole record: %lld of %lld", (long long)file_size(path),
              (long long)whole);
        EXPECT(f.add(4, e), "a record added after the cut");
        f.close();
    }
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && !f.cut && f.kept == 5, "the record added after the cut is listed");
        EXPECT(f.take(4) == Payloads{e} && f.take(9).empty() && f.take(1) == (Payloads{a, c}), "the records after a cut");
        f.close();
    }
    const int64_t five = file_size(path);
    write_file(path, "ab", "xyz", 3);
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.cut && f.kept == 5 && file_size(path) == five, "part of a record's head is cut off");
        f.close();
    }
    const uint64_t huge[2] = {9, kPayloadMost + 1};
    write_file(path, "ab", huge, sizeof huge);
    write_file(path, "ab", c.data(), c.size());
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.cut && f.kept == 5 && file_size(path) == five, "a record of more than kPayloadMost");
        f.close();
    }
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), other) && f.started && f.kept == 0 && file_size(path) == kFileHead, "another stamp: started again");
        f.close();
        ProgramFile g;
        EXPECT(g.open(path.c_str(), other) && !g.started && g.kept == 0, "started again: its own stamp");
        g.close();
    }
    for (int k = 0; k < 3; k++) {
        const uint32_t h[2] = {k == 0 ? kMagic ^ 1 : kMagic, k == 1 ? kFormat + 1 : kFormat};
        write_file(path, "wb", h, sizeof h);
        write_file(path, "ab", &stamp, k == 2 ? 4 : 8);
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.started && f.kept == 0, "%s: started again",
              k == 0 ? "another magic" : k == 1 ? "another format" : "a file shorter than its head");
        f.close();
    }
    {
        ProgramFile f;
        EXPECT(!f.open((folder + "/none/programs.bin").c_str(), stamp), "a folder that is not there");
        EXPECT(!f.add(1, a) && f.take(1).empty(), "a file that did not open: nothing added or read");
    }
    // programs through the file
    std::remove(path.c_str());
    std::vector<std::unique_ptr<Program>> kept;
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp), "a new file");
        for (int t = 0; t < 60; t++) {
            kept.push_back(random_program(rng, mask));
            EXPECT(f.add(kept.back()->key, record_of(*kept.back())), "program %d written", t);
        }
        f.close();
    }
    {
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && f.kept == kept.size(), "the programs listed (%zu of %zu)", f.kept, kept.size());
        for (const auto& p : kept) {
            const Payloads got = f.take(p->key);
            const auto q = got.size() == 1 ? program_of(p->key, got[0].data(), got[0].size()) : nullptr;
            std::string why;
            EXPECT(q && same_program(*p, *q, mask, why), "a program through the file: %s", q ? why.c_str() : "not read");
        }
        f.close();
    }
    std::remove(path.c_str());
    // a record damaged on the disk: none of it read, the records beside it read. A byte of a stage's DXIL, which would go to
    // the driver as it lies (its hash the BYPASS value: nothing on the way checks it), and a byte of a record's key
    {
        auto p = random_program(rng, mask);
        while (p->stages.empty()) p = random_program(rng, mask);
        std::vector<uint8_t>& dxil = p->stages[0].dxil;
        dxil.resize(1500);
        random_bytes(dxil.data(), dxil.size(), rng);
        const std::vector<uint8_t> rec = record_of(*p);
        const int64_t in = std::search(rec.begin(), rec.end(), dxil.begin(), dxil.end()) - rec.begin();
        {
            ProgramFile f;
            EXPECT(f.open(path.c_str(), stamp) && f.add(7, a) && f.add(p->key, rec) && f.add(9, c) && f.add(8, e),
                   "a new file");
            f.close();
        }
        const int64_t second = kFileHead + kRecordHead + (int64_t)a.size();   // (p's record)
        const int64_t third = second + kRecordHead + (int64_t)rec.size();     // (key 9's)
        flip_byte(path, second + kRecordHead + in + 700);   // (a byte of its first stage's DXIL)
        flip_byte(path, third);                             // (its key's lowest byte: 9 is 0xF6)
        ProgramFile f;
        EXPECT(f.open(path.c_str(), stamp) && !f.cut && f.kept == 4, "a file with damaged records opens: %zu listed", f.kept);
        const Payloads got = f.take(p->key);
        const auto q = got.size() == 1 ? program_of(p->key, got[0].data(), got[0].size()) : nullptr;
        const bool other = q && !q->stages.empty() && q->stages[0].dxil != dxil;
        EXPECT(got.empty(), "a record whose DXIL was damaged on the disk is read%s",
               other ? ": its program's DXIL is not the DXIL translation made" : "");
        EXPECT(f.take(9 ^ 0xFF).empty(), "a record whose key was damaged on the disk is read, under the key it has now");
        EXPECT(f.take(7) == Payloads{a} && f.take(8) == Payloads{e}, "the records beside damaged ones are read");
        f.close();
    }
    std::remove(path.c_str());
    std::printf("file: listed, read once each, cut back after a run's end, started again for another stamp or layout; a record "
                "damaged on the disk not read\n");
}

int main(int argc, char** argv) {
    if (argc < 2) return std::printf("usage: test <folder>\n"), 2;
    Rng rng(20261117);
    const std::vector<bool> mask = container_bytes();
    Guarded g(1 << 20);
    records(rng, g, mask);
    answer_cases(rng, g, mask);
    file(rng, argv[1], mask);
    if (fails) return 1;
    std::printf("ok: program cache records\n");
    return 0;
}
"""


def named(path):
    """A source as srccut's messages name it: from the repo root when it is in it"""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def drop_blocks(text, where):
    """text without its { } blocks (nested types' and inline functions' bodies, brace initializers): srccut's block cuts
    each from its {"""
    out = []
    while "{" in text:
        at = text.index("{")
        out.append(text[:at])
        text = text[at + len(block(text[at:], "{", where, unique=False)):]
    return "".join(out) + text


def masked_groups(text):
    """text with each < > and [ ] group written over with _, innermost first: the same length, and a comma in one is not
    a declarator's end"""
    while True:
        masked = re.sub(r"<[^<>\[\]]*>|\[[^<>\[\]]*\]", lambda m: "_" * len(m.group(0)), text)
        if masked == text:
            return text
        text = masked


def without_brackets(text):
    """text without its [ ] groups (array bounds, attributes), innermost first"""
    while True:
        dropped = re.sub(r"\[[^\[\]]*\]", "", text)
        if dropped == text:
            return text
        text = dropped


def declared(statement):
    """The names a member declaration declares (none for a nested type, a static, a function)"""
    s = re.sub(r"\b(public|private|protected)\s*:", " ", " ".join(statement.split())).strip()
    if not s or re.match(r"(static|struct|enum|using|typedef|template|friend|class|union)\b", s):
        return []
    if "(" in s:
        return []
    ends = [m.start() for m in re.finditer(",", masked_groups(s))]
    parts = [s[a + 1:b] for a, b in zip([-1] + ends, ends + [len(s)])]
    names = []
    for part in parts:
        m = re.search(r"([A-Za-z_]\w*)\s*$", without_brackets(part.split("=")[0]))
        if m:
            names.append(m.group(1))
    return names


def members_of(body, where):
    """The data members a struct's body (block's cut, from `struct X {` to its closing brace) declares, in order"""
    inner = drop_blocks(strip_comments(body[body.index("{") + 1:-1]), where)   # (initializers, nested bodies)
    return [name for statement in inner.split(";") for name in declared(statement)]


def py_function(text, name):
    """A top-level Python function of text, from its def to the last line indented under it ("" when there is none)"""
    m = re.search(r"^def %s\(.*\n(?:(?:[ \t]+[^\n]*)?\n)*" % re.escape(name), text, re.M)
    return m.group(0) if m else ""


def info_containers(cache):
    m = re.search(r"#define INFO_CONTAINERS\(X\)((?:[^\n]*\\\n)*[^\n]*)", cache)
    return re.findall(r"X\((\w+)\)", m.group(1)) if m else []


def env_reads(paths):
    found = {}
    for p in paths:
        files = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.suffix in (".c", ".cpp", ".h", ".hpp", ".inc"))
        for f in files:
            for name in ENV_READ.findall(strip_comments(f.read_text(encoding="utf-8", errors="replace"))):
                found.setdefault(name, f.relative_to(ROOT).as_posix())
    return found


def wiring(fails):
    src, header, cache = (p.read_text(encoding="utf-8") for p in (SHADER, SHADER_H, CACHE))
    in_src, in_header, in_cache = (named(p) for p in (SHADER, SHADER_H, CACHE))
    # program_for: a key's kept variants read at its first want, before the variants are asked; each program translated kept
    pf = block(src, "const Program* program_for(const State& s, bool compute, const uint8_t color_types[8]) {", in_src)
    if pf.find("std::lock_guard<std::mutex> lk(shader_mu);") < 0:
        fails.append("program_for: shader_mu held (progcache_load and progcache_save run under it)")
    no_stages = "if (compute ? !stage_code[5] : !stage_code[0]) return nullptr;"
    mesh = between(pf, "if (!compute && stage_code[7]) {", no_stages, in_src)
    rest = pf[find(pf, no_stages, in_src):]
    for what, part, translate in (("a mesh program", mesh, "translate_mesh_into(*p, "), ("a program", rest, "translate_into(*p, ")):
        at = [part.find(t) for t in ("if (variants.empty()) progcache_load(key, variants);", "for (auto& p : variants) {",
                                     translate, "progcache_save(*p);", "variants.push_back(std::move(p));")]
        if min(at) < 0 or at != sorted(at):
            fails.append("program_for, %s: its kept variants read before they are asked, and a program translated kept "
                         "before it joins them" % what)
    # (a program's back half, on a worker, keeps it once it is whole: after each stage's DXIL, failed or not; program_for keeps
    # one whose front end failed, which has no back half)
    if "if (!p->making) progcache_save(*p);" not in rest:
        fails.append("program_for: a program whose front end failed (no back half) is kept as failed")
    back = block(src, "void translate_back(Program& p, Back& b) {", in_src)
    at = [back.find(t) for t in ("finish_stage(", "} catch (const std::exception& e) {", "progcache_save(p);")]
    if min(at) < 0 or at != sorted(at):
        fails.append("translate_back: the program kept once its stages' DXIL is made, failed or not")
    into = block(src, "void translate_into(Program& p, const State& s,", in_src)
    if "p.making = job_push(" not in into or into.find("record_answers(p, s);") > into.find("p.making = job_push("):
        fails.append("translate_into: the back half pushed to the workers after the answers are recorded")
    # the stamp
    stamp = block(src, "uint64_t translator_stamp() {", in_src)
    off = re.search(r"for \(const char\* e : \{([^}]*)\}\)\s*if \(const char\* v = getenv\(e\); v && \*v\) return 0;", stamp)
    off = set(re.findall(r"\"(\w+)\"", off.group(1))) if off else set()
    if not off:
        fails.append("translator_stamp: 0 (no cache) while a switch that patches or dumps the translation is set")
    if "if (!m.convert) return 0;" not in stamp:
        fails.append("translator_stamp: 0 with no Mesa")
    for word in ("LONGSHOT_D3D12_SHADER_STAMP", "m.version", "m.file", "dev.vendor", "host->depth_minus_w()",
                 "sizeof(Shader::Info)", "sizeof(Program)", "sizeof(Stage)", "_LIBCPP_VERSION",
                 "for (const char* name : kTranslation)"):
        if word not in stamp:
            fails.append("translator_stamp: %s in the stamp" % word)
    outside = src.replace(stamp, "")
    for fact in sorted(set(re.findall(r"\bdev\.caps\.\w+", outside))):
        if fact not in stamp:
            fails.append("translator_stamp: the translation reads %s: put it in the stamp" % fact)
    init = block(src, "void translator_init() {", in_src)
    for setting in re.findall(r"Shader::Backend::SPIRV::(\w+)\s*=", init):
        if not re.search(r"\b%s\b" % setting, stamp):
            fails.append("translator_stamp: translator_init sets %s: put it in the stamp" % setting)
    # every switch the stamped sources and the translator read: in the stamp, turning the cache off, or not the translation's
    stamped_sources = [D3D12 / n for n in sorted(STAMPED) if n.endswith(".cpp")]
    # (gpu/vk's RX_VK_ and EDEN_ switches the stamp takes, kTranslation: those the translator and the stamped sources read, no
    # more, no fewer. Every one set was taken before: the menu's, the FPS counter's and the performance summary's, which no
    # translation reads, made the cache again)
    reads = env_reads(stamped_sources + TRANSLATOR)
    if re.search(r"strncmp\(\*e, \"(?:RX_VK_|EDEN_)\"", stamp):
        fails.append("translator_stamp takes every RX_VK_ and EDEN_ switch set, whatever reads it: a run with "
                     "RX_VK_PERF_INTERVAL (gpu/vk/perf_report.cpp, the performance summaries' period) made the program cache "
                     "again. Name the translation's one by one (kTranslation), as the Vulkan back end's stamp does")
    taken = re.search(r"kTranslation\[\] = \{([^}]*)\}", stamp)
    taken = re.findall(r"\"(\w+)\"", taken.group(1)) if taken else []
    if not taken:
        fails.append("translator_stamp: the translation's RX_VK_ and EDEN_ switches named one by one (kTranslation)")
    elif taken != sorted(taken):
        fails.append("translator_stamp: kTranslation in order")
    wanted = sorted(n for n in reads if n.startswith(("RX_VK_", "EDEN_")))
    for name in wanted:
        if taken and name not in taken:
            fails.append("translator_stamp: %s reads %s: put it in kTranslation" % (reads[name], name))
    for name in taken:
        if name not in reads:
            fails.append("translator_stamp: kTranslation names %s, which no translator source reads" % name)
    if taken and "getenv(name)" not in stamp:
        fails.append("translator_stamp: each kTranslation switch's value read (getenv(name))")
    for name, where in sorted(reads.items()):
        if name in off or name in NOT_TRANSLATION or name.startswith(("RX_VK_", "EDEN_")):
            continue
        if name in IN_STAMP:
            word, reader = IN_STAMP[name]
            if word not in stamp or reader not in src or name not in block(src, reader, in_src):
                fails.append("translator_stamp: %s's value is not in the stamp (%s, read by %s)" % (name, word, reader))
            continue
        fails.append("%s reads %s: fold it into translator_stamp (d3d_shader.cpp), turn the cache off while it is set there, "
                     "or name it in this test's NOT_TRANSLATION with why it does not change a translation" % (where, name))
    # gpu/d3d12/build.py: the stamp's sources
    build = BUILD.read_text(encoding="utf-8")
    m = re.search(r"^STAMPED = \(([^)]*)\)", build, re.M)
    listed = set(re.findall(r"\"([\w.]+)\"", m.group(1))) if m else set()
    if listed != STAMPED:
        fails.append("gpu/d3d12/build.py STAMPED: %s (expected %s)" % (sorted(listed), sorted(STAMPED)))
    shader_stamp = py_function(build, "shader_stamp")
    if 'for top in ("eden", "sirit", "compat")' not in shader_stamp or "STAMPED" not in shader_stamp:
        fails.append("gpu/d3d12/build.py shader_stamp: hashes gpu/vk's eden, sirit and compat folders and STAMPED")
    if '"-DLONGSHOT_D3D12_SHADER_STAMP=0x%sull" % shader_stamp()' not in py_function(build, "own_flags"):
        fails.append("gpu/d3d12/build.py own_flags: -DLONGSHOT_D3D12_SHADER_STAMP")
    # the cache's switches, and what it is off for
    opened = block(cache, "void file_open() {", in_cache)
    if 'env_on("RX_D3D12_NO_PROGRAM_CACHE")' not in opened or "if (!stamp) return" not in opened:
        fails.append("file_open: off for RX_D3D12_NO_PROGRAM_CACHE=1 and for a stamp of 0")
    # every member of Stage and Program in the records
    for struct, put, get, var_put, var_get, not_kept in (
            ("struct Stage {", "void put_stage(std::vector<uint8_t>& o, const Stage& st) {",
             "void get_stage(Reader& r, Stage& st) {", "st.", "st.", {}),
            ("struct Program {", "std::vector<uint8_t> record_of(const Program& p) {",
             "std::unique_ptr<Program> program_of(uint64_t key, const uint8_t* d, size_t n) {", "p.", "p->",
             PROGRAM_NOT_KEPT)):
        names = members_of(block(header, struct, in_header), in_header)
        writes, reads = block(cache, put, in_cache), block(cache, get, in_cache)
        for name in names:
            if name in not_kept:
                continue
            if not re.search(r"%s%s\b" % (re.escape(var_put), name), writes) or \
                    not re.search(r"%s%s\b" % (re.escape(var_get), name), reads):
                fails.append("d3d_shader.h %s's member %s is not in the records: write and read it (d3d_progcache.cpp), "
                             "or name it in PROGRAM_NOT_KEPT" % (struct.split()[1], name))
        if len(names) < 8:
            fails.append("d3d_shader.h %s: %d members read (%s): the test's reading of it" % (struct, len(names), names))
    # Shader::Info: its members but INFO_CONTAINERS plain data (the harness asserts each)
    info = members_of(block(INFO_H.read_text(encoding="utf-8"), "struct Info {", named(INFO_H)), named(INFO_H))
    containers = info_containers(cache)
    if len(info) < 80 or "is_task" not in info or "image_descriptors" not in info:
        fails.append("shader_info.h struct Info: %d members read: the test's reading of it" % len(info))
    if not containers:
        fails.append("d3d_progcache.cpp: no INFO_CONTAINERS")
    for name in containers:
        if name not in info:
            fails.append("INFO_CONTAINERS names %s, not a member of Shader::Info" % name)
    asserts = "".join(
        "static_assert(plain<decltype(Shader::Info::%s)>::value, \"Shader::Info::%s is not plain data: name it in "
        "INFO_CONTAINERS (gpu/d3d12/d3d_progcache.cpp) and write it on its own\");\n" % (n, n)
        for n in info if n not in containers)
    pieces = {
        "shader_types.inc": between(header, "enum RegClass", "/// The program variant for the bound state", in_header),
        "progcache.inc": between(cache, "constexpr uint32_t kMagic", "ProgramFile file;", in_cache),
        "info_members.inc": asserts,
    }
    return pieces


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    args = parser.parse_args()
    fails = []
    pieces = wiring(fails)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-program-cache-") as temporary:
        folder = Path(temporary)
        for name, text in pieces.items():
            (folder / name).write_text(text, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_program_cache_test.exe"
        compile_ = [args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                    "-I" + str(folder)] + \
            [f for d in INCLUDES for f in ("-isystem", str(d))] + [f for h in FORCED for f in ("-include", h)] + \
            [str(folder / "test.cpp"), "-o", str(exe)] + (["-static"] if os.name == "nt" else [])   # (-static: llvm-mingw's C++
        for command in (compile_, [str(exe), str(folder)]):                                         # runtime is a DLL off PATH)
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=600)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the program cache reads back the programs translation made, and only for the translator that made them")


if __name__ == "__main__":
    main()
