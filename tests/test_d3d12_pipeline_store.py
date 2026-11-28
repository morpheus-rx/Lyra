"""The Direct3D 12 back end's pipeline store (gpu/d3d12/d3d_pipestore.cpp, docs/d3d12.md section 3.7) gives the driver back
the blob of a pipeline an earlier run made (CachedPSO), so that it compiles nothing, and it finds that blob by a key of what
made the pipeline (d3d_draw.cpp pipe_key), the same in every run.

Intel's own cache of compiled shaders stops at 512 MB, which a few hours of play fill: past it, pipelines made in an earlier
run were compiled again, up to 10 s for one in a 12-minute session. The store keeps the driver's blobs in the game folder's
cache/longshot_d3d12_pipelines.bin.

Cut out of the sources and run here:
- the file (PipeFile): the records added read back, in the run that added them and in the next; a key the store has is not
  added again, unless again (a blob the driver refused), and then its last record is the one read; a record a run's end cut
  short is cut off and the records added after it read; a record with a damaged byte reads as none and is forgotten, and the
  pipeline made again takes its place; a record whose size runs past the file ends the file there; another stamp, magic or
  layout, or a file too short for its head, starts again, empty; past its size nothing is added, and a file larger than its
  size is kept and read;
- the stamp (store_stamp): another vendor, device, driver, adapter name or root signatures make another;
- the key (pipe_key), on d3d12.h's own structs: the same for a description whose padding differs, whose shaders, input
  elements, stream output entries and their names lie elsewhere, and whose root signature and CachedPSO differ; another for
  a change in any byte of any field, of a shader, of an input element or stream output entry, of a name, a stride or a count;
  a fixed pipeline's key is the one GOLDEN holds for the file's layout (kFormat), so that a key changed raises kFormat;
- make_pipeline, on a device that answers as told: a pipeline the store has none of is made from its shaders and kept
  once; one it has is made from the blob, and nothing is kept; a blob the driver refuses is made again from its shaders and
  kept again (replacing it); a pipeline that is not made is not kept; the caller's description is left as it was;
- the store's graphics pipelines made again from their shaders (remake_later, pipes_remade), as Intel's GPUs draw slower
  with one its blob made: each waits on the idle lane, is made from its shaders alone (not the blob the store has), and is
  put in place at a present once its first making's job has ended; the blob's pipeline is let go only once the GPU passed
  the work executed before the present that put it out of use, each once; a remake the device refuses leaves the blob's;
  the line that says all are in place comes once all are.

Read from the sources: that every member of the pipeline descriptions d3d12.h has is in the key but the root signature (in
the stamp) and CachedPSO (what the store gives); that graphics_pipeline's and stage_pipeline's jobs make their pipelines with
make_pipeline and count the store's apart, and graphics_pipeline's makes the store's again (remake_later); that the present
puts them in place right after its list is executed (no list open); that make_root hashes the graphics and compute root
signatures for the stamp; and that the store's switches are read where it opens.

    python -I -B tests/test_d3d12_pipeline_store.py --dx-headers <DirectX-Headers/include> [--cxx clang++]

The headers are Microsoft's DirectX-Headers, which come with the build tools and are not in the repository (the CPM
packages' directx-headers, or LONGSHOT_DIRECTX_HEADERS): tests/run_all.py's {directx_headers}, which skips this check
where they are not.
"""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block, between   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--dx-headers", "{directx_headers}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
DRAW = D3D12 / "d3d_draw.cpp"
STORE = D3D12 / "d3d_pipestore.cpp"
INTERNAL = D3D12 / "d3d_internal.h"
PRESENT = D3D12 / "d3d_present.cpp"
HEADERS = []   # (d3d12.h, dxgicommon.h and dxgiformat.h of --dx-headers: main)

# d3d12.h's structs a pipeline's description is made of, each after those it holds; and the cut of d3d_draw.cpp that keys
# their members (None: a struct the key leaves out whole)
STRUCTS = {
    "DXGI_SAMPLE_DESC": "graphics",
    "D3D12_SHADER_BYTECODE": "keyer",
    "D3D12_SO_DECLARATION_ENTRY": "graphics",
    "D3D12_STREAM_OUTPUT_DESC": "graphics",
    "D3D12_RENDER_TARGET_BLEND_DESC": "graphics",
    "D3D12_BLEND_DESC": "graphics",
    "D3D12_RASTERIZER_DESC": "graphics",
    "D3D12_DEPTH_STENCILOP_DESC": "graphics",
    "D3D12_DEPTH_STENCIL_DESC": "graphics",
    "D3D12_INPUT_ELEMENT_DESC": "graphics",
    "D3D12_INPUT_LAYOUT_DESC": "graphics",
    "D3D12_CACHED_PIPELINE_STATE": None,
    "D3D12_GRAPHICS_PIPELINE_STATE_DESC": "graphics",
    "D3D12_COMPUTE_PIPELINE_STATE_DESC": "compute",
}
# Members the key leaves out: why
NOT_KEYED = {
    ("D3D12_GRAPHICS_PIPELINE_STATE_DESC", "pRootSignature"): "the root signatures' bytes are in the store's stamp (roots_hash)",
    ("D3D12_GRAPHICS_PIPELINE_STATE_DESC", "CachedPSO"): "the blob the store gives",
    ("D3D12_COMPUTE_PIPELINE_STATE_DESC", "pRootSignature"): "the root signatures' bytes are in the store's stamp (roots_hash)",
    ("D3D12_COMPUTE_PIPELINE_STATE_DESC", "CachedPSO"): "the blob the store gives",
}
# d3d12.h's types as the Windows SDK has them (x64)
BASIC = {"UINT": "unsigned int", "INT": "int", "BOOL": "int", "FLOAT": "float", "BYTE": "unsigned char",
         "UINT8": "unsigned char", "SIZE_T": "unsigned long long", "LPCSTR": "const char*"}
SAL = re.compile(r"\b_[A-Za-z_]+_\s*\([^()]*\)")   # (_Field_size_full_(NumEntries) and the like)

# A fixed pipeline's key, for each layout of the file (d3d_pipestore.cpp kFormat): the key of the same pipeline changed
# (pipe_key, or the hash under it) leaves every record of a file no key finds, so a key changed raises kFormat
GOLDEN = {
    1: {"graphics": "8600f5d3f3965d2d1aded4d7a15f6e7a", "compute": "6ca9472c7e28d1a758d147a21795d9d1"},
}

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <random>
#include <string>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <vector>

#ifdef _WIN32
#include <io.h>
#else
#include <unistd.h>
#define _fseeki64 fseeko
#define _ftelli64 ftello
#define _fileno fileno
static int _chsize_s(int fd, long long size) { return ftruncate(fd, (off_t)size); }
#endif

#include "d3d12_structs.inc"   // (d3d12.h's and dxgicommon.h's own, as they are there)

typedef int32_t HRESULT;
#define SUCCEEDED(hr) ((HRESULT)(hr) >= 0)
#define FAILED(hr) ((HRESULT)(hr) < 0)
#define IID_PPV_ARGS(pp) 0, reinterpret_cast<void**>(pp)
constexpr HRESULT kRefused = (HRESULT)0x887E0003u;   // (D3D12_ERROR_DRIVER_VERSION_MISMATCH)
constexpr HRESULT kNotMade = (HRESULT)0x80070057u;   // (E_INVALIDARG)

struct ID3D12PipelineState {
    static int live;
    unsigned Release() {
        live--;
        delete this;
        return 0;
    }
};
int ID3D12PipelineState::live = 0;

static int fails = 0;
#define EXPECT(ok, ...)                                                                                                     \
    do {                                                                                                                   \
        if (!(ok) && fails++ < 40) {                                                                                       \
            std::printf("FAIL: ");                                                                                         \
            std::printf(__VA_ARGS__);                                                                                      \
            std::printf("\n");                                                                                             \
        }                                                                                                                  \
    } while (0)

namespace d3d {
std::vector<std::string> logged;
void logf(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
void logf(const char* fmt, ...) {
    char b[512];
    va_list a;
    va_start(a, fmt);
    std::vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    logged.push_back(b);
}

#include "ref.inc"       // (d3d_internal.h's Ref)
#include "pipekey.inc"   // (d3d_internal.h's PipeKey)

/// The device: what make_pipeline asks of it, and what the store's stamp reads of it
struct FakeDevice {
    HRESULT with_blob = 0, without = 0;    // (what a creation from a blob, and one from the shaders alone, answers)
    std::vector<std::vector<uint8_t>> given;   // (each creation's CachedPSO, its bytes)
    std::vector<bool> from_blob;
    int graphics = 0, compute = 0;
    HRESULT make(const D3D12_CACHED_PIPELINE_STATE& c, void** out) {
        from_blob.push_back(c.pCachedBlob != nullptr);
        given.emplace_back((const uint8_t*)c.pCachedBlob, (const uint8_t*)c.pCachedBlob + (c.pCachedBlob ? c.CachedBlobSizeInBytes : 0));
        const HRESULT hr = c.pCachedBlob ? with_blob : without;
        *out = nullptr;
        if (SUCCEEDED(hr)) *out = new ID3D12PipelineState, ID3D12PipelineState::live++;
        return hr;
    }
    HRESULT CreateGraphicsPipelineState(const D3D12_GRAPHICS_PIPELINE_STATE_DESC* d, int, void** out) {
        graphics++;
        return make(d->CachedPSO, out);
    }
    HRESULT CreateComputePipelineState(const D3D12_COMPUTE_PIPELINE_STATE_DESC* d, int, void** out) {
        compute++;
        return make(d->CachedPSO, out);
    }
};
/// The queue's timeline, as far as the GPU has come
struct FakeFence {
    uint64_t completed = 0;
    uint64_t GetCompletedValue() const { return completed; }
};
struct Device {
    FakeDevice* dev = nullptr;
    FakeFence* fence = nullptr;
    uint64_t signaled = 0;
    std::string name = "an adapter", driver = "32.0.101.1";
    uint32_t vendor = 0x8086, device_id = 0xe20b;
} dev;
uint64_t roots_now = 0x1234;
uint64_t roots_hash() { return roots_now; }

/// The store, as make_pipeline sees it
std::map<std::pair<uint64_t, uint64_t>, std::vector<uint8_t>> kept;
struct Added {
    PipeKey key;
    ID3D12PipelineState* pso;
    bool again;
};
std::vector<Added> added;
std::vector<PipeKey> asked;
bool pipestore_find(const PipeKey& key, std::vector<uint8_t>& blob) {
    asked.push_back(key);
    const auto it = kept.find({key.a, key.b});
    if (it == kept.end()) return false;
    blob = it->second;
    return true;
}
void pipestore_add(const PipeKey& key, ID3D12PipelineState* pso, bool again) { added.push_back({key, pso, again}); }

/// The workers, as remake_later and pipes_remade see them: a job's end, and the idle lane's work run when the test says
struct Job {
    bool done = false;
};
using JobRef = std::shared_ptr<Job>;
bool job_done(const JobRef& j) { return !j || j->done; }
std::vector<std::function<void()>> idle_lane;
void job_push_idle(std::function<void()> run) { idle_lane.push_back(std::move(run)); }
static void idle_lane_run() {
    std::vector<std::function<void()>> now;
    now.swap(idle_lane);
    for (auto& f : now) f();
}
enum Work { kWorkRemade };
int remakes_timed = 0;
void work_add(Work kind, int64_t, int64_t = 0) { remakes_timed += kind == kWorkRemade; }
int64_t work_clock() { return 0; }
void name_object(ID3D12PipelineState*, const char*, ...) {}

namespace {
#include "hash.inc"            // (d3d_draw.cpp's hash_bytes and hash_of)
#include "pipe_key.inc"        // (d3d_draw.cpp's PipeKeyer and pipe_key)
#include "make_pipeline.inc"   // (d3d_draw.cpp's make_pipeline)
#include "pipefile.inc"        // (d3d_pipestore.cpp's file: its constants, check_of, PipeFile)
#include "stamp.inc"           // (d3d_pipestore.cpp's store_stamp)
#include "pipe.inc"            // (d3d_draw.cpp's Pipe and pipe_made)
#include "remake.inc"          // (d3d_draw.cpp's Remade, Retired and remake_later)
#include "pipes_remade.inc"    // (d3d_draw.cpp's pipes_remade)
}  // namespace
}  // namespace d3d

using namespace d3d;
using Rng = std::mt19937_64;

static void random_bytes(void* d, size_t n, Rng& rng) {
    for (size_t i = 0; i < n; i++) ((uint8_t*)d)[i] = (uint8_t)rng();
}
static std::vector<uint8_t> random_blob(Rng& rng, size_t n) {
    std::vector<uint8_t> b(n);
    random_bytes(b.data(), n, rng);
    return b;
}

// ---------------------------------------------------------------- the file

struct Rec {
    PipeKey key;
    std::vector<uint8_t> blob;
    int64_t at;   // (where its record starts in the file)
};

static int64_t size_of(const std::string& p) {
    FILE* f = std::fopen(p.c_str(), "rb");
    if (!f) return -1;
    int64_t n = -1;
    if (!_fseeki64(f, 0, SEEK_END)) n = _ftelli64(f);
    std::fclose(f);
    return n;
}
static void cut_to(const std::string& p, int64_t n) {
    FILE* f = std::fopen(p.c_str(), "r+b");
    EXPECT(f && !_chsize_s(_fileno(f), n), "the file cut to %lld bytes", (long long)n);
    if (f) std::fclose(f);
}
static void write_at(const std::string& p, int64_t at, const void* b, size_t n) {
    FILE* f = std::fopen(p.c_str(), "r+b");
    EXPECT(f && !_fseeki64(f, at, SEEK_SET) && std::fwrite(b, 1, n, f) == n, "the file written at %lld", (long long)at);
    if (f) std::fclose(f);
}
static bool reads(PipeFile& f, const Rec& r) {
    std::vector<uint8_t> out;
    return f.find(r.key, out) && out == r.blob;
}

static void test_file(const std::string& dir, Rng& rng) {
    const std::string p = dir + "/longshot_d3d12_pipelines.bin";
    std::remove(p.c_str());
    const uint64_t stamp = rng() | 1;
    const int64_t most = 1ll << 30;
    std::vector<Rec> recs;
    int64_t end = kFileHead;
    const auto add = [&](PipeFile& f, const PipeKey& key, size_t n, bool again) {
        Rec r{key, random_blob(rng, n), end};
        EXPECT(f.add(r.key, r.blob.data(), r.blob.size(), again), "a record added");
        end += kRecordHead + (int64_t)n;
        return r;
    };

    // A new file: the records added read back in the run that added them, and in the next
    {
        PipeFile f;
        EXPECT(f.open(p.c_str(), stamp, most), "a new file opens");
        EXPECT(f.started && !f.cut && f.kept == 0 && f.kept_bytes == 0, "a new file starts empty");
        for (int i = 0; i < 40; i++) recs.push_back(add(f, {rng(), rng()}, 1 + rng() % 150000, false));
        for (const Rec& r : recs) EXPECT(reads(f, r), "a record reads back in the run that added it");
        f.close();
    }
    EXPECT(size_of(p) == end, "the file holds its head and each record (%lld bytes, not %lld)", (long long)end,
           (long long)size_of(p));
    {
        PipeFile f;
        EXPECT(f.open(p.c_str(), stamp, most) && !f.started && !f.cut, "the file opens again as it was");
        EXPECT(f.kept == recs.size(), "its records listed: %zu of %zu", f.kept, recs.size());
        for (const Rec& r : recs) EXPECT(reads(f, r), "a record reads back in the next run");
        std::vector<uint8_t> out;
        EXPECT(!f.find({rng(), rng()}, out), "a key never added: none");
        // A key the store has: not added again, unless again (a blob the driver refused), and then the new record is the key's
        const std::vector<uint8_t> other = random_blob(rng, 777);
        EXPECT(f.add(recs[3].key, other.data(), other.size()) && size_of(p) == end && reads(f, recs[3]),
               "a key the store has is not added again");
        const Rec again = add(f, recs[3].key, 900, true);
        EXPECT(reads(f, again), "again: the new record is the key's, in the run that added it");
        recs[3] = again;
        f.close();
    }
    {
        PipeFile f;
        f.open(p.c_str(), stamp, most);
        EXPECT(f.kept == recs.size(), "a key with two records is one pipeline kept (%zu, not %zu)", f.kept, recs.size());
        for (const Rec& r : recs) EXPECT(reads(f, r), "the last record of a key is the one read in the next run");
        f.close();
    }

    // A run that ended while writing a record: the file cut back to its last whole record, and the records added after read
    for (const int64_t into : {(int64_t)1, (int64_t)31, (int64_t)32, (int64_t)33, (int64_t)400}) {
        const int64_t before = end;
        {
            PipeFile f;
            f.open(p.c_str(), stamp, most);
            const Rec lost = add(f, {rng(), rng()}, 1000, false);
            f.close();
            cut_to(p, before + into);
            end = before;
            PipeFile g;
            EXPECT(g.open(p.c_str(), stamp, most) && g.cut && g.kept == recs.size(), "a record cut %lld bytes in: cut off",
                   (long long)into);
            EXPECT(size_of(p) == before, "a record cut %lld bytes in: the file ends at the last whole record", (long long)into);
            std::vector<uint8_t> out;
            EXPECT(!g.find(lost.key, out), "a record cut short reads as none");
            recs.push_back(add(g, {rng(), rng()}, 1 + rng() % 5000, false));
            g.close();
        }
        PipeFile f;
        EXPECT(f.open(p.c_str(), stamp, most) && !f.cut && f.kept == recs.size(),
               "a record cut %lld bytes in: the record added after it is listed", (long long)into);
        for (const Rec& r : recs) EXPECT(reads(f, r), "a record cut %lld bytes in: every other record reads", (long long)into);
        f.close();
    }

    // A record with a damaged byte reads as none, and is forgotten: the pipeline made again takes its place
    {
        const Rec& r = recs[5];
        const uint8_t b = r.blob[r.blob.size() / 2] ^ 0x40;
        write_at(p, r.at + kRecordHead + (int64_t)r.blob.size() / 2, &b, 1);
        PipeFile f;
        f.open(p.c_str(), stamp, most);
        std::vector<uint8_t> out;
        EXPECT(!f.find(r.key, out) && out.empty(), "a record with a damaged byte reads as none");
        EXPECT(!f.find(r.key, out), "a record with a damaged byte reads as none again");
        const Rec fixed = add(f, r.key, 500, false);
        EXPECT(reads(f, fixed), "a record with a damaged byte: the pipeline made again is kept in its place");
        recs[5] = fixed;
        f.close();
        PipeFile g;
        g.open(p.c_str(), stamp, most);
        for (const Rec& q : recs) EXPECT(reads(g, q), "a record with a damaged byte: the others, and the one in its place, read");
        g.close();
    }

    // A record whose size runs past the file: the file ends there (the records before it read)
    {
        const int64_t at = recs[10].at;
        const uint64_t huge = 1ull << 40;
        write_at(p, at + 16, &huge, 8);
        PipeFile f;
        EXPECT(f.open(p.c_str(), stamp, most) && f.cut && size_of(p) == at,
               "a record whose size runs past the file: the file cut there");
        for (const Rec& r : recs) EXPECT(reads(f, r) == (r.at < at), "a record before it reads, and none after it");
        f.close();
    }

    // Another stamp, magic or layout, or a file too short for its head: started again, empty
    const char* const kCases[] = {"another stamp", "another magic", "another layout", "a file too short for its head"};
    for (int c = 0; c < 4; c++) {
        std::remove(p.c_str());
        end = kFileHead;
        {
            PipeFile f;
            f.open(p.c_str(), stamp, most);
            for (int i = 0; i < 3; i++) add(f, {rng(), rng()}, 100, false);
            f.close();
        }
        const uint32_t other = 0x12345678;
        if (c == 1) write_at(p, 0, &other, 4);
        if (c == 2) write_at(p, 4, &other, 4);
        if (c == 3) cut_to(p, 10);
        PipeFile f;
        EXPECT(f.open(p.c_str(), c == 0 ? stamp + 2 : stamp, most) && f.started && f.kept == 0 && size_of(p) == kFileHead,
               "%s: started again, empty", kCases[c]);
        f.close();
    }

    // Past its size nothing is added; a file larger than its size is kept and read, and nothing is added to it
    {
        std::remove(p.c_str());
        end = kFileHead;
        PipeFile f;
        f.open(p.c_str(), stamp, kFileHead + kRecordHead + 1000 + kRecordHead + 500);
        const Rec a = add(f, {rng(), rng()}, 1000, false);
        const Rec b = add(f, {rng(), rng()}, 500, false);
        EXPECT(!f.full && size_of(p) == end, "records up to the size are added");
        const std::vector<uint8_t> one = random_blob(rng, 1);
        const PipeKey past{rng(), rng()};
        std::vector<uint8_t> out;
        EXPECT(f.add(past, one.data(), one.size()) && f.full && size_of(p) == end && !f.find(past, out),
               "a record past the size: not added, and the store full");
        f.close();
        PipeFile g;
        EXPECT(g.open(p.c_str(), stamp, kFileHead) && !g.cut && g.kept == 2 && reads(g, a) && reads(g, b),
               "a file larger than its size: kept, and read");
        EXPECT(g.add({rng(), rng()}, one.data(), one.size()) && g.full && size_of(p) == end,
               "a file larger than its size: nothing added to it");
        g.close();
    }
    std::remove(p.c_str());
}

// ---------------------------------------------------------------- the stamp

static void test_stamp() {
    const uint64_t s0 = store_stamp();
    EXPECT(store_stamp() == s0, "the stamp: the same for the same adapter, driver and root signatures");
    dev.vendor ^= 1;
    EXPECT(store_stamp() != s0, "another vendor: another stamp");
    dev.vendor ^= 1;
    dev.device_id ^= 1;
    EXPECT(store_stamp() != s0, "another device: another stamp");
    dev.device_id ^= 1;
    dev.driver[dev.driver.size() - 1]++;
    EXPECT(store_stamp() != s0, "another driver: another stamp");
    dev.driver[dev.driver.size() - 1]--;
    dev.name += " 2";
    EXPECT(store_stamp() != s0, "another adapter name: another stamp");
    dev.name.resize(dev.name.size() - 2);
    roots_now ^= 1;
    EXPECT(store_stamp() != s0, "other root signatures: another stamp");
    roots_now ^= 1;
    EXPECT(store_stamp() == s0, "the stamp: the same again");
}

// ---------------------------------------------------------------- the key

/// A field of a struct: its name, where it lies and its size
struct Leaf {
    std::string name;
    size_t at, n;
};
template <class S>
struct Leaves {
    std::vector<Leaf> v;
    S s{};
    void add(std::string name, const void* p, size_t n) { v.push_back({std::move(name), (size_t)((const char*)p - (const char*)&s), n}); }
};
#define LEAF(m) t.add(#m, &t.s.m, sizeof t.s.m)

/// Every field of a graphics pipeline's description the key reads as a value (the pointers and their counts are the
/// fixture's: point)
static std::vector<Leaf> graphics_leaves() {
    Leaves<D3D12_GRAPHICS_PIPELINE_STATE_DESC> t;
    LEAF(StreamOutput.RasterizedStream);
    LEAF(BlendState.AlphaToCoverageEnable);
    LEAF(BlendState.IndependentBlendEnable);
    for (int i = 0; i < 8; i++) {
#define RT(m) t.add("BlendState.RenderTarget[" + std::to_string(i) + "]." #m, &t.s.BlendState.RenderTarget[i].m, sizeof t.s.BlendState.RenderTarget[i].m)
        RT(BlendEnable);
        RT(LogicOpEnable);
        RT(SrcBlend);
        RT(DestBlend);
        RT(BlendOp);
        RT(SrcBlendAlpha);
        RT(DestBlendAlpha);
        RT(BlendOpAlpha);
        RT(LogicOp);
        RT(RenderTargetWriteMask);
#undef RT
    }
    LEAF(SampleMask);
    LEAF(RasterizerState.FillMode);
    LEAF(RasterizerState.CullMode);
    LEAF(RasterizerState.FrontCounterClockwise);
    LEAF(RasterizerState.DepthBias);
    LEAF(RasterizerState.DepthBiasClamp);
    LEAF(RasterizerState.SlopeScaledDepthBias);
    LEAF(RasterizerState.DepthClipEnable);
    LEAF(RasterizerState.MultisampleEnable);
    LEAF(RasterizerState.AntialiasedLineEnable);
    LEAF(RasterizerState.ForcedSampleCount);
    LEAF(RasterizerState.ConservativeRaster);
    LEAF(DepthStencilState.DepthEnable);
    LEAF(DepthStencilState.DepthWriteMask);
    LEAF(DepthStencilState.DepthFunc);
    LEAF(DepthStencilState.StencilEnable);
    LEAF(DepthStencilState.StencilReadMask);
    LEAF(DepthStencilState.StencilWriteMask);
    LEAF(DepthStencilState.FrontFace.StencilFailOp);
    LEAF(DepthStencilState.FrontFace.StencilDepthFailOp);
    LEAF(DepthStencilState.FrontFace.StencilPassOp);
    LEAF(DepthStencilState.FrontFace.StencilFunc);
    LEAF(DepthStencilState.BackFace.StencilFailOp);
    LEAF(DepthStencilState.BackFace.StencilDepthFailOp);
    LEAF(DepthStencilState.BackFace.StencilPassOp);
    LEAF(DepthStencilState.BackFace.StencilFunc);
    LEAF(IBStripCutValue);
    LEAF(PrimitiveTopologyType);
    LEAF(NumRenderTargets);
    for (int i = 0; i < 8; i++) t.add("RTVFormats[" + std::to_string(i) + "]", &t.s.RTVFormats[i], sizeof t.s.RTVFormats[i]);
    LEAF(DSVFormat);
    LEAF(SampleDesc.Count);
    LEAF(SampleDesc.Quality);
    LEAF(NodeMask);
    LEAF(Flags);
    return t.v;
}
static std::vector<Leaf> element_leaves() {
    Leaves<D3D12_INPUT_ELEMENT_DESC> t;
    LEAF(SemanticIndex);
    LEAF(Format);
    LEAF(InputSlot);
    LEAF(AlignedByteOffset);
    LEAF(InputSlotClass);
    LEAF(InstanceDataStepRate);
    return t.v;
}
static std::vector<Leaf> entry_leaves() {
    Leaves<D3D12_SO_DECLARATION_ENTRY> t;
    LEAF(Stream);
    LEAF(SemanticIndex);
    LEAF(StartComponent);
    LEAF(ComponentCount);
    LEAF(OutputSlot);
    return t.v;
}
static std::vector<Leaf> compute_leaves() {
    Leaves<D3D12_COMPUTE_PIPELINE_STATE_DESC> t;
    LEAF(NodeMask);
    LEAF(Flags);
    return t.v;
}
static void copy_leaves(void* to, const void* from, const std::vector<Leaf>& leaves) {
    for (const Leaf& l : leaves) std::memcpy((uint8_t*)to + l.at, (const uint8_t*)from + l.at, l.n);
}

/// A graphics pipeline's description, every byte of it random, whose pointers point at its own shaders, input elements,
/// stream output entries, strides and names
struct Graphics {
    std::vector<uint8_t> code[5];
    std::vector<std::string> element_names, entry_names;
    std::vector<D3D12_INPUT_ELEMENT_DESC> elements;
    std::vector<D3D12_SO_DECLARATION_ENTRY> entries;
    std::vector<UINT> strides;
    D3D12_GRAPHICS_PIPELINE_STATE_DESC d;
    void point() {
        D3D12_SHADER_BYTECODE* s[5] = {&d.VS, &d.PS, &d.DS, &d.HS, &d.GS};
        for (int i = 0; i < 5; i++) s[i]->pShaderBytecode = code[i].data(), s[i]->BytecodeLength = code[i].size();
        for (size_t i = 0; i < elements.size(); i++) elements[i].SemanticName = element_names[i].c_str();
        d.InputLayout.pInputElementDescs = elements.data();
        d.InputLayout.NumElements = (UINT)elements.size();
        for (size_t i = 0; i < entries.size(); i++) entries[i].SemanticName = entry_names[i].c_str();
        d.StreamOutput.pSODeclaration = entries.data();
        d.StreamOutput.NumEntries = (UINT)entries.size();
        d.StreamOutput.pBufferStrides = strides.data();
        d.StreamOutput.NumStrides = (UINT)strides.size();
    }
};
static const char* const kNames[] = {"POSITION", "TEXCOORD", "COLOR", "NORMAL", "A_NAME_LONGER_THAN_SIXTEEN_BYTES"};

static std::unique_ptr<Graphics> make_graphics(Rng& rng) {
    auto g = std::make_unique<Graphics>();
    random_bytes(&g->d, sizeof g->d, rng);
    for (auto& c : g->code) c = random_blob(rng, 16 + rng() % 3000);
    for (int i = 0; i < 6; i++) {
        g->elements.emplace_back();
        random_bytes(&g->elements.back(), sizeof g->elements.back(), rng);
        g->element_names.push_back(kNames[rng() % 5]);
    }
    for (int i = 0; i < 3; i++) {
        g->entries.emplace_back();
        random_bytes(&g->entries.back(), sizeof g->entries.back(), rng);
        g->entry_names.push_back(kNames[rng() % 5]);
    }
    g->strides = {(UINT)rng(), (UINT)rng()};
    g->point();
    return g;
}

/// The same pipeline: each field copied onto other random bytes (padding, and the root signature and CachedPSO), what each
/// pointer points to copied elsewhere
static std::unique_ptr<Graphics> same_elsewhere(const Graphics& a, Rng& rng) {
    auto b = std::make_unique<Graphics>();
    random_bytes(&b->d, sizeof b->d, rng);
    copy_leaves(&b->d, &a.d, graphics_leaves());
    for (int i = 0; i < 5; i++) b->code[i] = a.code[i];
    b->element_names = a.element_names;
    b->entry_names = a.entry_names;
    for (const D3D12_INPUT_ELEMENT_DESC& e : a.elements) {
        b->elements.emplace_back();
        random_bytes(&b->elements.back(), sizeof e, rng);
        copy_leaves(&b->elements.back(), &e, element_leaves());
    }
    for (const D3D12_SO_DECLARATION_ENTRY& e : a.entries) {
        b->entries.emplace_back();
        random_bytes(&b->entries.back(), sizeof e, rng);
        copy_leaves(&b->entries.back(), &e, entry_leaves());
    }
    b->strides = a.strides;
    b->point();
    return b;
}

static bool differs(const PipeKey& a, const PipeKey& b) { return !(a == b); }

static void test_graphics_key(Rng& rng) {
    for (int round = 0; round < 20; round++) {
        const auto a = make_graphics(rng);
        const PipeKey k0 = pipe_key(a->d);
        EXPECT(pipe_key(a->d) == k0, "a key: the same twice");
        const auto b = same_elsewhere(*a, rng);
        EXPECT(pipe_key(b->d) == k0 && (const void*)b->d.VS.pShaderBytecode != (const void*)a->d.VS.pShaderBytecode,
               "the same pipeline with other padding, root signature and CachedPSO, its shaders, input elements, stream output "
               "entries and names elsewhere: the same key");
        // Each byte of each field
        for (const Leaf& l : graphics_leaves())
            for (size_t i = 0; i < l.n; i++) {
                D3D12_GRAPHICS_PIPELINE_STATE_DESC m = a->d;
                ((uint8_t*)&m)[l.at + i] ^= (uint8_t)(1u << (round + i) % 8);
                EXPECT(differs(pipe_key(m), k0), "another %s (its byte %zu): another key", l.name.c_str(), i);
            }
        // What the pointers point to, and their counts
        for (int s = 0; s < 5; s++) {
            const size_t at = rng() % a->code[s].size();
            a->code[s][at] ^= 0x01;
            EXPECT(differs(pipe_key(a->d), k0), "another byte of shader %d: another key", s);
            a->code[s][at] ^= 0x01;
            D3D12_GRAPHICS_PIPELINE_STATE_DESC m = a->d;
            D3D12_SHADER_BYTECODE* sh[5] = {&m.VS, &m.PS, &m.DS, &m.HS, &m.GS};
            sh[s]->BytecodeLength--;
            EXPECT(differs(pipe_key(m), k0), "shader %d a byte shorter: another key", s);
            sh[s]->pShaderBytecode = nullptr;
            const PipeKey none = pipe_key(m);
            sh[s]->BytecodeLength = 0;
            EXPECT(pipe_key(m) == none && differs(none, k0), "no shader %d: one key, whatever its length says", s);
        }
        for (size_t e = 0; e < a->elements.size(); e++) {
            for (const Leaf& l : element_leaves())
                for (size_t i = 0; i < l.n; i++) {
                    uint8_t* p = (uint8_t*)&a->elements[e] + l.at + i;
                    *p ^= 0x10;
                    EXPECT(differs(pipe_key(a->d), k0), "input element %zu's %s (its byte %zu): another key", e, l.name.c_str(), i);
                    *p ^= 0x10;
                }
            a->element_names[e][1] ^= 0x20;
            EXPECT(differs(pipe_key(a->d), k0), "input element %zu's semantic name: another key", e);
            a->element_names[e][1] ^= 0x20;
        }
        for (size_t e = 0; e < a->entries.size(); e++) {
            for (const Leaf& l : entry_leaves())
                for (size_t i = 0; i < l.n; i++) {
                    uint8_t* p = (uint8_t*)&a->entries[e] + l.at + i;
                    *p ^= 0x04;
                    EXPECT(differs(pipe_key(a->d), k0), "stream output entry %zu's %s (its byte %zu): another key", e, l.name.c_str(), i);
                    *p ^= 0x04;
                }
            a->entry_names[e][2] ^= 0x20;
            EXPECT(differs(pipe_key(a->d), k0), "stream output entry %zu's semantic name: another key", e);
            a->entry_names[e][2] ^= 0x20;
        }
        for (UINT& s : a->strides) {
            s ^= 0x100;
            EXPECT(differs(pipe_key(a->d), k0), "another stream output stride: another key");
            s ^= 0x100;
        }
        {
            D3D12_GRAPHICS_PIPELINE_STATE_DESC m = a->d;
            m.InputLayout.NumElements--;
            EXPECT(differs(pipe_key(m), k0), "an input element fewer: another key");
            m = a->d;
            m.StreamOutput.NumEntries--;
            EXPECT(differs(pipe_key(m), k0), "a stream output entry fewer: another key");
            m = a->d;
            m.StreamOutput.NumStrides--;
            EXPECT(differs(pipe_key(m), k0), "a stream output stride fewer: another key");
        }
        EXPECT(pipe_key(a->d) == k0, "the description as it was: its key again");
    }
}

static void test_compute_key(Rng& rng) {
    for (int round = 0; round < 20; round++) {
        std::vector<uint8_t> code = random_blob(rng, 16 + rng() % 3000);
        D3D12_COMPUTE_PIPELINE_STATE_DESC a;
        random_bytes(&a, sizeof a, rng);
        a.CS = {code.data(), code.size()};
        const PipeKey k0 = pipe_key(a);
        std::vector<uint8_t> copy = code;
        D3D12_COMPUTE_PIPELINE_STATE_DESC b;
        random_bytes(&b, sizeof b, rng);
        copy_leaves(&b, &a, compute_leaves());
        b.CS = {copy.data(), copy.size()};
        EXPECT(pipe_key(b) == k0, "the same compute pipeline with other padding, root signature and CachedPSO, its shader "
                                  "elsewhere: the same key");
        for (const Leaf& l : compute_leaves())
            for (size_t i = 0; i < l.n; i++) {
                D3D12_COMPUTE_PIPELINE_STATE_DESC m = a;
                ((uint8_t*)&m)[l.at + i] ^= 0x02;
                EXPECT(differs(pipe_key(m), k0), "another compute %s (its byte %zu): another key", l.name.c_str(), i);
            }
        code[rng() % code.size()] ^= 0x80;
        EXPECT(differs(pipe_key(a), k0), "another byte of the compute shader: another key");
        D3D12_COMPUTE_PIPELINE_STATE_DESC m = b;
        m.CS.BytecodeLength--;
        EXPECT(differs(pipe_key(m), k0), "the compute shader a byte shorter: another key");
    }
}

/// A fixed pipeline's keys, for GOLDEN
static void print_golden() {
    static const uint8_t code[] = {0x44, 0x58, 0x42, 0x43, 1, 2, 3, 4, 5, 6, 7, 8, 9};
    static const D3D12_INPUT_ELEMENT_DESC element = {"ATTRIBUTE", 3, (DXGI_FORMAT)28, 1, 16, (D3D12_INPUT_CLASSIFICATION)0, 0};
    D3D12_GRAPHICS_PIPELINE_STATE_DESC g;
    std::memset(&g, 0, sizeof g);
    g.VS = {code, sizeof code};
    g.PS = {code, 9};
    g.InputLayout = {&element, 1};
    g.SampleMask = 0xffffffffu;
    g.NumRenderTargets = 1;
    g.RTVFormats[0] = (DXGI_FORMAT)28;
    g.DSVFormat = (DXGI_FORMAT)45;
    g.SampleDesc.Count = 1;
    const PipeKey kg = pipe_key(g);
    D3D12_COMPUTE_PIPELINE_STATE_DESC c;
    std::memset(&c, 0, sizeof c);
    c.CS = {code, sizeof code};
    const PipeKey kc = pipe_key(c);
    std::printf("golden graphics %016llx%016llx\n", (unsigned long long)kg.a, (unsigned long long)kg.b);
    std::printf("golden compute %016llx%016llx\n", (unsigned long long)kc.a, (unsigned long long)kc.b);
}

// ---------------------------------------------------------------- make_pipeline

static void test_make(Rng& rng) {
    FakeDevice fd;
    dev.dev = &fd;
    const auto g = make_graphics(rng);
    g->d.CachedPSO = {};   // (as graphics_pipeline's description has it)
    const D3D12_GRAPHICS_PIPELINE_STATE_DESC before = g->d;
    const PipeKey key = pipe_key(g->d);
    const std::vector<uint8_t> blob = random_blob(rng, 5000);
    const auto reset = [&](HRESULT with_blob, HRESULT without, bool have) {
        fd = FakeDevice{};
        fd.with_blob = with_blob, fd.without = without;
        kept.clear(), added.clear(), asked.clear();
        if (have) kept[{key.a, key.b}] = blob;
    };
    const auto same_desc = [&] { return std::memcmp(&before, &g->d, sizeof before) == 0; };

    {   // none kept: made from its shaders, and kept once
        reset(0, 0, false);
        Ref<ID3D12PipelineState> out;
        bool stored = true;
        const HRESULT hr = make_pipeline(g->d, out, &stored);
        EXPECT(SUCCEEDED(hr) && out && !stored, "none kept: the pipeline made, not from the store");
        EXPECT(asked.size() == 1 && asked[0] == key, "the store is asked for the pipeline's key");
        EXPECT(fd.graphics == 1 && fd.compute == 0 && fd.from_blob.size() == 1 && !fd.from_blob[0],
               "none kept: made once, from its shaders alone");
        EXPECT(added.size() == 1 && added[0].key == key && added[0].pso == out.get() && !added[0].again,
               "none kept: the pipeline kept under its key, once");
    }
    EXPECT(ID3D12PipelineState::live == 0, "every pipeline made is released");
    {   // kept: made from the blob, and nothing kept
        reset(0, 0, true);
        Ref<ID3D12PipelineState> out;
        bool stored = false;
        const HRESULT hr = make_pipeline(g->d, out, &stored);
        EXPECT(SUCCEEDED(hr) && out && stored, "kept: the pipeline made from the store");
        EXPECT(fd.from_blob.size() == 1 && fd.from_blob[0] && fd.given[0] == blob, "kept: made once, from the store's blob");
        EXPECT(added.empty(), "kept: nothing kept again");
    }
    {   // kept, and the driver refuses the blob: made from its shaders, and kept again in its place
        reset(kRefused, 0, true);
        Ref<ID3D12PipelineState> out;
        bool stored = true;
        const HRESULT hr = make_pipeline(g->d, out, &stored);
        EXPECT(SUCCEEDED(hr) && out && !stored, "a blob refused: the pipeline made, not from the store");
        EXPECT(fd.from_blob.size() == 2 && fd.from_blob[0] && !fd.from_blob[1] && fd.given[1].empty(),
               "a blob refused: made again from its shaders alone");
        EXPECT(added.size() == 1 && added[0].key == key && added[0].pso == out.get() && added[0].again,
               "a blob refused: the pipeline kept again, in its place");
        EXPECT(ID3D12PipelineState::live == 1, "a blob refused: one pipeline held");
    }
    {   // not made: nothing kept
        reset(kRefused, kNotMade, true);
        Ref<ID3D12PipelineState> out;
        bool stored = true;
        const HRESULT hr = make_pipeline(g->d, out, &stored);
        EXPECT(hr == kNotMade && !out && !stored && added.empty(), "a blob refused and no pipeline made: nothing kept");
        reset(0, kNotMade, false);
        EXPECT(make_pipeline(g->d, out, &stored) == kNotMade && !out && !stored && added.empty(),
               "no pipeline made: nothing kept");
    }
    EXPECT(ID3D12PipelineState::live == 0, "every pipeline made is released");
    EXPECT(same_desc(), "the caller's description is left as it was (its CachedPSO too)");
    {   // a compute pipeline: the same, by the device's compute call
        std::vector<uint8_t> code = random_blob(rng, 300);
        D3D12_COMPUTE_PIPELINE_STATE_DESC c;
        random_bytes(&c, sizeof c, rng);
        c.CS = {code.data(), code.size()};
        c.CachedPSO = {};
        const PipeKey ck = pipe_key(c);
        fd = FakeDevice{};
        kept.clear(), added.clear(), asked.clear();
        Ref<ID3D12PipelineState> out;
        bool stored = true;
        EXPECT(SUCCEEDED(make_pipeline(c, out, &stored)) && out && !stored && fd.compute == 1 && fd.graphics == 0 &&
                   added.size() == 1 && added[0].key == ck,
               "a compute pipeline none kept: made by the device's compute call, and kept");
        kept[{ck.a, ck.b}] = blob;
        EXPECT(SUCCEEDED(make_pipeline(c, out, &stored)) && out && stored && fd.compute == 2 && fd.from_blob[1] &&
                   fd.given[1] == blob && added.size() == 1,
               "a compute pipeline kept: made from the store's blob");
    }
    EXPECT(ID3D12PipelineState::live == 0, "every pipeline made is released");
    dev.dev = nullptr;
}

// ---------------------------------------------------------------- the store's pipelines made again

static ID3D12PipelineState* new_pso() {
    ID3D12PipelineState::live++;
    return new ID3D12PipelineState;
}
static bool said(const char* what) {
    for (const std::string& l : logged)
        if (l.find(what) != std::string::npos) return true;
    return false;
}

static void test_remade(Rng& rng) {
    FakeDevice fd;
    FakeFence fence;
    dev.dev = &fd;
    dev.fence = &fence;
    fence.completed = dev.signaled = 10;
    const auto g = make_graphics(rng);
    g->d.CachedPSO = {};   // (as graphics_pipeline's description has it)
    const PipeKey key = pipe_key(g->d);
    kept.clear(), added.clear(), asked.clear(), logged.clear();
    kept[{key.a, key.b}] = random_blob(rng, 700);   // (the store has its blob: a remake must not take it)
    const int live0 = ID3D12PipelineState::live;
    // three pipelines the store's blobs made; the second's job has not ended yet
    Pipe pipes[3];
    ID3D12PipelineState* blobs[3];
    for (int i = 0; i < 3; i++) {
        pipes[i].job = std::make_shared<Job>();
        pipes[i].job->done = i != 1;
        pipes[i].pso.p = blobs[i] = new_pso();
    }
    for (Pipe& p : pipes) remake_later(&p, g->d, 0x1234);
    EXPECT(idle_lane.size() == 3 && fd.graphics == 0, "each remake waits on the idle lane: none made where it is asked for");
    pipes_remade(1);
    EXPECT(pipes[0].pso.p == blobs[0] && pipes[1].pso.p == blobs[1] && pipes[2].pso.p == blobs[2],
           "none made again yet: the blobs' pipelines stay");
    idle_lane_run();
    EXPECT(fd.graphics == 3 && fd.from_blob == std::vector<bool>({false, false, false}) && asked.empty() && added.empty(),
           "each made again from its shaders alone: not the store's blob, nothing asked of the store or kept");
    EXPECT(remakes_timed == 3, "each remake timed as one (kWorkRemade)");
    EXPECT(ID3D12PipelineState::live == live0 + 6, "the remakes held until put in place");
    dev.signaled = 12;   // (lists executed since, which drew with the blobs' pipelines)
    pipes_remade(2);
    EXPECT(pipes[0].pso.p && pipes[0].pso.p != blobs[0] && pipes[2].pso.p && pipes[2].pso.p != blobs[2],
           "made again: in place of the blob's at the present");
    EXPECT(pipes[1].pso.p == blobs[1], "made again before its first making's job ended: the blob's stays for now");
    EXPECT(ID3D12PipelineState::live == live0 + 6, "the blobs' pipelines held while the GPU may draw with them");
    EXPECT(!said("made again from their shaders and in place"), "not all in place: nothing said yet");
    fence.completed = 11;
    pipes_remade(3);
    EXPECT(ID3D12PipelineState::live == live0 + 6, "held until the GPU passed the work executed before their present");
    pipes[1].job->done = true;
    dev.signaled = 14;
    pipes_remade(4);
    EXPECT(pipes[1].pso.p && pipes[1].pso.p != blobs[1], "once its job ended, the next present puts it in place");
    EXPECT(ID3D12PipelineState::live == live0 + 6, "none let go before the GPU passed them");
    EXPECT(said("3 of its graphics pipelines made again from their shaders and in place, at present 4"),
           "all in place: said, at the present that put the last");
    fence.completed = 12;
    pipes_remade(5);
    EXPECT(ID3D12PipelineState::live == live0 + 4, "the two put out of use at fence 12 let go once the GPU passed it");
    fence.completed = 14;
    pipes_remade(6);
    pipes_remade(7);
    EXPECT(ID3D12PipelineState::live == live0 + 3, "the last let go once the GPU passed it, once");
    {   // a remake the device refuses: the blob's stays, nothing waits for it
        Pipe p;
        p.job = std::make_shared<Job>();
        p.job->done = true;
        ID3D12PipelineState* blob = p.pso.p = new_pso();
        fd.without = kNotMade;
        const size_t lines = logged.size();
        remake_later(&p, g->d, 0x5678);
        idle_lane_run();
        pipes_remade(8);
        EXPECT(p.pso.p == blob && remade.empty() && remakes_left == 0, "a remake refused: the blob's pipeline stays");
        EXPECT(logged.size() == lines, "a remake refused: nothing said of it here");
        fd.without = 0;
    }
    for (Pipe& p : pipes) p.pso.reset();
    EXPECT(ID3D12PipelineState::live == live0, "every pipeline let go once");
    dev.dev = nullptr;
    dev.fence = nullptr;
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    Rng rng(20261121);
    test_file(argv[1], rng);
    test_stamp();
    test_graphics_key(rng);
    test_compute_key(rng);
    test_make(rng);
    test_remade(rng);
    print_golden();
    if (fails) {
        std::printf("%d checks failed\n", fails);
        return 1;
    }
    return 0;
}
"""


def struct_body(text, name, where):
    """The members' text of d3d12.h's typedef struct name { ... } name;"""
    m = re.search(r"typedef struct %s\s*\{(.*?)\}\s*%s\s*;" % (name, name), text, re.S)
    if not m:
        raise SystemExit("FAIL: %s is not a struct in %s" % (name, where))
    return SAL.sub("", m.group(1))


def members(body):
    """(type, name) of each member"""
    out = []
    for piece in body.split(";"):
        piece = " ".join(piece.split())
        if not piece:
            continue
        m = re.match(r"(.*?)\b([A-Za-z_]\w*)\s*(\[\s*\w+\s*\])?$", piece)
        if not m:
            raise SystemExit("FAIL: d3d12.h: a member the check does not read: %r" % piece)
        out.append((m.group(1).strip(), m.group(2)))
    return out


def structs_inc(fails):
    """d3d12.h's pipeline description structs as they are there, with the types they name"""
    text = "\n".join(h.read_text(encoding="utf-8", errors="replace") for h in HEADERS)
    bodies = {name: struct_body(text, name, "d3d12.h or dxgicommon.h") for name in STRUCTS}
    named = set()
    for body in bodies.values():
        for type_, _ in members(body):
            named |= set(re.findall(r"[A-Za-z_]\w*", type_))
    enums = sorted(n for n in named - set(BASIC) - set(STRUCTS) - {"const", "void", "ID3D12RootSignature"})
    for n in enums:
        if not re.search(r"typedef\s+enum\s+%s\b" % n, text):
            fails.append("d3d12.h: %s, which a pipeline description names, is neither a struct here nor an enum" % n)
    out = ["// (cut from %s by tests/test_d3d12_pipeline_store.py)" % ", ".join(h.name for h in HEADERS)]
    out += ["typedef %s %s;" % (c, n) for n, c in BASIC.items()]
    out += ["struct ID3D12RootSignature;"] + ["enum %s : int {};" % n for n in enums]
    out += ["typedef struct %s {%s} %s;" % (name, body, name) for name, body in bodies.items()]
    return "\n".join(out) + "\n", bodies


def wiring(fails, bodies, draw, store, internal, present):
    """What is read from the sources rather than run"""
    keyer = block(draw, "struct PipeKeyer {", DRAW)
    cuts = {"keyer": keyer,
            "graphics": block(draw, "PipeKey pipe_key(const D3D12_GRAPHICS_PIPELINE_STATE_DESC& d) {", DRAW),
            "compute": block(draw, "PipeKey pipe_key(const D3D12_COMPUTE_PIPELINE_STATE_DESC& d) {", DRAW)}
    for name, cut in STRUCTS.items():
        for _, member in members(bodies[name]):
            why = NOT_KEYED.get((name, member))
            used = cut and re.search(r"(\.|->)%s\b" % member, cuts[cut])
            if cut is None or why:
                if used and why:
                    fails.append("pipe_key keys %s.%s, which it should leave out: %s" % (name, member, why))
            elif not used:
                fails.append("pipe_key (%s) does not key %s.%s (d3d12.h): a pipeline that differs only there would take "
                             "another's blob; key it, or say in NOT_KEYED why not" % (cut, name, member))
    # The workers' jobs make their pipelines with make_pipeline and count those from the store apart
    # (graphics_pipeline_keyed: the pipeline graphics_pipeline asks for, made when its memo has none)
    for marker, kind, create in (("Pipe* graphics_pipeline_keyed(", "kWorkPipeline", "CreateGraphicsPipelineState"),
                                 ("std::unique_ptr<Pipe> compute_pipe_make(", "kWorkCompute", "CreateComputePipelineState")):
        cut = block(draw, marker, DRAW)
        for want in ("make_pipeline(d, pe->pso, &stored)", "work_add(stored ? kWorkStored : %s, ns)" % kind):
            if want not in cut:
                fails.append("%s's job: no %s" % (marker.split("(")[0].split()[-1], want))
        if create in cut:
            fails.append("%s's job calls %s itself, not through make_pipeline" % (marker.split("(")[0].split()[-1], create))
    # The store's graphics pipelines made again (Intel's GPUs draw slower with the blob's), put in place with no list open
    if "if (stored && SUCCEEDED(hr)) remake_later(pe, d, pkey);" not in block(draw, "Pipe* graphics_pipeline_keyed(", DRAW):
        fails.append("graphics_pipeline's job does not make the store's pipelines again (remake_later)")
    if "remake_later" in block(draw, "std::unique_ptr<Pipe> compute_pipe_make(", DRAW):
        fails.append("compute_pipe_make's job makes the store's compute pipelines again: they run as fast from the blob")
    # (RX_D3D12_RECORDER's settle may come between: it opens no list)
    if not re.search(r"= cmd_flush\(\);\n(?:\s*//[^\n]*\n|\s*rec::settle\(\);\n)*\s*pipes_remade\(number\);", present):
        fails.append("d3d_present.cpp: pipes_remade is not called right after the present's cmd_flush (no list open): a list "
                     "still open could draw with a pipeline let go")
    # The root signatures in the stamp: each hashed as serialized, before it is made
    root = block(draw, "ID3D12RootSignature* make_root(bool compute) {", DRAW)
    hashed = root.find("root_hashes[compute] = hash_bytes(blob->GetBufferPointer(), blob->GetBufferSize())")
    if hashed < 0 or hashed > root.find("CreateRootSignature"):
        fails.append("make_root does not hash the root signature it serialized (root_hashes) before making it")
    if "uint64_t roots_hash() { return hash_of(root_hashes," not in draw:
        fails.append("roots_hash is not the hash of make_root's root_hashes")
    # Where the store opens: its switches, the debug layer's, the file and the stamp
    opening = block(store, "void file_open() {", STORE)
    for want in ('env_on("RX_D3D12_NO_PIPELINE_STORE")', "debug_level() > 0", 'env_int("RX_D3D12_PIPELINE_STORE_MB", 4096)',
                 '"longshot_d3d12_pipelines.bin"', "store_stamp()"):
        if want not in opening:
            fails.append("d3d_pipestore.cpp file_open: no %s" % want)
    for fn in ("bool pipestore_find(const PipeKey& key, std::vector<uint8_t>& blob) {",
               "void pipestore_add(const PipeKey& key, ID3D12PipelineState* pso, bool again) {"):
        if "std::lock_guard<std::mutex> lk(store_mu);" not in block(store, fn, STORE):
            fails.append("d3d_pipestore.cpp %s: the file is not used under store_mu" % fn.split("(")[0])
    return {
        "ref.inc": between(internal, "inline bool process_ending", "\n", INTERNAL) + "\ntemplate <class T>\n" +
        block(internal, "struct Ref {", INTERNAL) + ";\n",
        "pipekey.inc": block(internal, "struct PipeKey {", INTERNAL) + ";\n",
        "hash.inc": block(draw, "uint64_t hash_bytes(const void* p, size_t n, uint64_t h", DRAW) +
        "\ntemplate <class T>\n" + block(draw, "uint64_t hash_of(const T& v, uint64_t h) {", DRAW) + "\n",
        "pipe_key.inc": between(draw, "struct PipeKeyer {", "/// A pipeline made on a worker:", DRAW),
        "make_pipeline.inc": "template <class Desc>\n" +
        block(draw, "HRESULT make_pipeline(const Desc& d, Ref<ID3D12PipelineState>& out, bool* stored) {", DRAW) + "\n",
        "pipefile.inc": between(store, "constexpr uint32_t kMagic", "std::mutex store_mu;", STORE),
        "stamp.inc": block(store, "uint64_t store_stamp() {", STORE) + "\n",
        "pipe.inc": block(draw, "struct Pipe {", DRAW) + ";\n" + block(draw, "bool pipe_made(const Pipe& pe) {", DRAW) + "\n",
        "remake.inc": between(draw, "struct Remade {", "uint64_t fixed_key(const Fixed& f, uint64_t h) {", DRAW),
        "pipes_remade.inc": block(draw, "void pipes_remade(int64_t present) {", DRAW) + "\n",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    parser.add_argument("--dx-headers", required=True, type=Path,
                        help="the include folder of Microsoft's DirectX-Headers (directx/d3d12.h in it)")
    args = parser.parse_args()
    HEADERS[:] = [args.dx_headers / "directx" / n for n in ("d3d12.h", "dxgicommon.h", "dxgiformat.h")]
    for h in HEADERS:
        if not h.is_file():
            raise SystemExit("FAIL: --dx-headers: no %s" % h)
    fails = []
    draw = DRAW.read_text(encoding="utf-8")
    store = STORE.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    structs, bodies = structs_inc(fails)
    pieces = wiring(fails, bodies, draw, store, internal, PRESENT.read_text(encoding="utf-8"))
    pieces["d3d12_structs.inc"] = structs
    layout = re.search(r"constexpr uint32_t kFormat = (\d+);", store)
    if not layout:
        raise SystemExit("FAIL: d3d_pipestore.cpp: no kFormat")
    k_format = int(layout.group(1))
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    golden = {}
    with tempfile.TemporaryDirectory(prefix="d3d12-pipeline-store-") as temporary:
        folder = Path(temporary)
        for name, text in pieces.items():
            (folder / name).write_text(text, encoding="utf-8")
        (folder / "test.cpp").write_text(HARNESS, encoding="utf-8")
        exe = folder / "d3d12_pipeline_store_test.exe"
        compile_ = [args.cxx, "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                    "-I" + str(folder), str(folder / "test.cpp"), "-o", str(exe)] + \
            (["-static"] if os.name == "nt" else [])   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
        for command in (compile_, [str(exe), str(folder)]):
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=600)
            for line in result.stdout.splitlines():
                m = re.match(r"golden (\w+) ([0-9a-f]{32})$", line)
                if m:
                    golden[m.group(1)] = m.group(2)
                else:
                    print(line)
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
    if golden and golden != GOLDEN.get(k_format):
        fails.append("the key of a fixed pipeline is not GOLDEN's for kFormat %d (pipe_key or hash_bytes changed?): raise kFormat in "
                     "gpu/d3d12/d3d_pipestore.cpp, so that a file of the old keys starts again rather than holding records no "
                     "key finds, and put %r in GOLDEN for it" % (k_format, golden))
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the pipeline store keeps each pipeline's blob under a key of what made it, and gives it back")


if __name__ == "__main__":
    main()
