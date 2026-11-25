"""The Direct3D 12 back end looks texture and sampler ids, and the pool of a storage buffer in place, up without a lock while
what they resolve to stays as it was, and never answers with what an id or a pool resolved to before it changed.

gpu/d3d12/d3d_bank.cpp keeps the game's texture and sampler registrations under reg_mu, and a version an id that each
registration of it moves (a sampler's only when its contents change). texture_of and sampler_of answer from a thread's own
copy while the id's version is the copy's, and take the lock to copy it again when it is not. gpu/d3d12/d3d_memory.cpp's
inplace_buffer keeps a thread's last pool while the host's maps generation and the opened pools' generation stay
(docs/d3d12.md section 4.2). Those functions are cut out of the sources and run here on stand-ins for the host and the opened
pools:
  - an id never registered is none; one registered is what was registered last, also after it was registered again (the
    same texture with another view, a sampler with other contents), and the same contents again keep answering;
  - two ids that share a place in a thread's copies (4096 apart) answer each its own;
  - while one thread registers ids over and over, with every word of a registration from the same round, the threads that
    look them up get whole registrations, never an older round than one they got before, and the last round once the
    registering is over;
  - a storage buffer's pool: the pool that holds it, opened once; another pool; the first again; after the maps change (a
    pool grown at the same start) the new pool's opening, not the kept one; a newer opening of the same pool once it is
    made; none past the pools, above the virtual base, or once the device is lost;
  - views in turn in five pools, each looked up once since they were opened, answer with their own pool and take no lock:
    a thread keeps its last eight pools (at the commit before, its last one, and 1,000 such views took 2,000 locks);
  - RX_D3D12_LOCKED_LOOKUPS=1: the same answers, each lookup under the locks.
And each function that changes the opened pools moves their generation after (read here): open_pool's opened_set, as it
adds one or takes one back, and a present's, as it retires those the game freed (their buffers stay until they close, 30 s
later at the least, so a thread's last pools never point at one gone).

    python -I -B tests/test_d3d12_lookups.py [--cxx clang++]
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
BANK = ROOT / "gpu" / "d3d12" / "d3d_bank.cpp"
MEMORY = ROOT / "gpu" / "d3d12" / "d3d_memory.cpp"

HARNESS = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <shared_mutex>
#include <string>
#include <thread>
#include <vector>

// (stand-ins for gpu/render/rx_nvn.h's objects: every word of one is from the same round in the threads' checks)
struct nvn_texdesc { uint32_t width, height, format, words[13]; };
struct nvn_tex { uint32_t magic; nvn_texdesc d; uint32_t pad0; uint64_t gpu, serial; uint32_t tail[24]; };   // (no padding)
struct nvn_view { uint8_t base_level, nlevels, target, pad; uint16_t min_layer, nlayers, format; uint8_t swz[4]; uint16_t pad1; };
struct nvn_samp_par { uint8_t minf, magf, ws, wt, wr, cmp_mode, cmp_func, reduction; float lod_min, lod_max, lod_bias, aniso,
                      border[4], lod_snap; };
struct ID3D12Resource { int id; };
struct ID3D12Heap {};
template <class T> struct Ref {
    std::unique_ptr<T> p;
    T* get() const { return p.get(); }
};

namespace d3d {
bool locked_mode = false;
bool env_on(const char* name) { return !strcmp(name, "RX_D3D12_LOCKED_LOOKUPS") && locked_mode; }
void logf(const char*, ...) {}
const void* descriptor_ok(const void* p, size_t) { return p; }
struct Host {
    std::mutex mu;
    std::vector<std::array<uint64_t, 2>> table;   // (start, size)
    std::atomic<uint32_t> gen{1};
    int gpu_pools(uint64_t (*out)[2], int max) {
        std::lock_guard<std::mutex> lk(mu);
        for (int i = 0; i < (int)table.size() && i < max; i++) out[i][0] = table[i][0], out[i][1] = table[i][1];
        return (int)table.size();
    }
    uint32_t maps_generation() { return gen.load(); }
};
Host host_object;
Host* host = &host_object;
struct {
    std::atomic<bool> lost{false};
} dev;
int bad = 0;
std::atomic<long> pool_locks{0};   // (the pools' and the opened pools' locks taken, shared or not)
struct CountedMutex {
    std::shared_mutex m;
    void lock() { pool_locks++; m.lock(); }
    void unlock() { m.unlock(); }
    void lock_shared() { pool_locks++; m.lock_shared(); }
    void unlock_shared() { m.unlock_shared(); }
};
#define CHECK(c, ...) do { if (!(c)) { bad++; if (bad < 20) { printf("FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)

// ---- gpu/d3d12/d3d_bank.cpp, cut
%(texreg)s;
%(sampreg)s;
std::mutex reg_mu;
std::vector<TexReg> tex_regs;
std::vector<SampReg> samp_regs;
%(versions)s
%(register_texture)s
%(register_sampler)s
%(lookups_locked)s
%(texture_of)s
%(sampler_of)s

// ---- gpu/d3d12/d3d_memory.cpp, cut
%(pool)s;
%(pools)s
%(pools_refresh)s
%(pool_of)s
constexpr uint64_t kVirtualBase = 1ull << 40;
%(opened)s;
%(opened_vars)s
int opens = 0;
Opened* open_pool(uint64_t lo, uint64_t hi) {   // (stands in: the real one opens a heap; its generation is read apart)
    auto o = std::make_unique<Opened>();
    o->lo = lo & ~0xFFFFull, o->hi = (hi + 0xFFFF) & ~0xFFFFull;
    o->buf.p = std::make_unique<ID3D12Resource>();
    o->buf.p->id = ++opens;
    std::unique_lock lk(opened_mu);
    Opened* raw = o.get();
    opened[lo] = raw;
    opened_gen.fetch_add(1, std::memory_order_release);
    opened_all.push_back(std::move(o));
    return raw;
}
%(inplace_buffer)s

// ---- the checks
nvn_tex tex_of(int id, uint32_t round) {
    nvn_tex t;
    std::memset(&t, (int)(round & 0xff), sizeof t);
    t.magic = (uint32_t)id, t.gpu = ((uint64_t)id << 32) | round, t.serial = round;
    return t;
}
nvn_view view_of(uint32_t round) {
    nvn_view v;
    std::memset(&v, (int)((round * 7) & 0xff), sizeof v);
    return v;
}
nvn_samp_par samp_of(uint32_t round) {
    nvn_samp_par p;
    std::memset(&p, 0, sizeof p);
    p.minf = (uint8_t)round;
    p.lod_min = p.lod_max = p.lod_bias = p.aniso = p.lod_snap = (float)round;
    for (float& b : p.border) b = (float)round;
    return p;
}
// (a whole registration of one round, or -1: torn)
int64_t round_of(int id, const nvn_tex& t, const nvn_view& v) {
    const nvn_tex want = tex_of(id, (uint32_t)t.serial);
    const nvn_view want_v = view_of((uint32_t)t.serial);
    if (std::memcmp(&t, &want, sizeof t) || std::memcmp(&v, &want_v, sizeof v)) return -1;
    return (int64_t)t.serial;
}
int64_t round_of(const nvn_samp_par& p) {
    const nvn_samp_par want = samp_of(p.minf);
    return std::memcmp(&p, &want, sizeof p) ? -1 : p.minf;
}

void registrations() {
    nvn_tex t;
    nvn_view v;
    bool hv = false;
    nvn_samp_par p;
    CHECK(!texture_of(5, &t, &v, &hv), "an id never registered resolves to a texture");
    CHECK(!texture_of(5, &t, &v, &hv), "an id never registered resolves to a texture (asked again)");
    CHECK(!sampler_of(3, &p), "a sampler id never registered resolves to a sampler");
    nvn_tex a = tex_of(5, 1);
    nvn_view av = view_of(1);
    register_texture(5, &a, &av);
    CHECK(texture_of(5, &t, &v, &hv) && hv && round_of(5, t, v) == 1, "a registered id does not resolve to its registration");
    nvn_view bv = view_of(2);
    register_texture(5, &a, &bv);   // (the same texture, another view)
    CHECK(texture_of(5, &t, &v, &hv) && !std::memcmp(&v, &bv, sizeof v), "an id registered again with another view keeps the old view");
    register_texture(5, &a, nullptr);
    CHECK(texture_of(5, &t, &v, &hv) && !hv, "an id registered again with no view keeps the old view");
    nvn_tex b = tex_of(5, 3);
    nvn_view b3 = view_of(3);
    register_texture(5, &b, &b3);
    CHECK(texture_of(5, &t, &v, &hv) && round_of(5, t, v) == 3, "an id registered again resolves to the old registration");
    // (two ids at one place of the thread's copies)
    nvn_tex c = tex_of(7, 4), d = tex_of(7 + 4096, 5);
    nvn_view c4 = view_of(4), d5 = view_of(5);
    register_texture(7, &c, &c4);
    register_texture(7 + 4096, &d, &d5);
    for (int k = 0; k < 3; k++) {
        CHECK(texture_of(7, &t, &v, &hv) && round_of(7, t, v) == 4, "id 7 answers with another id's registration");
        CHECK(texture_of(7 + 4096, &t, &v, &hv) && round_of(7 + 4096, t, v) == 5, "id 4103 answers with another id's registration");
    }
    CHECK(!texture_of(7 + 8192, &t, &v, &hv), "an id never registered answers with another id's registration at its place");
    CHECK(!texture_of(-1, &t, &v, &hv) && !texture_of(1 << 20, &t, &v, &hv), "an id out of range resolves to a texture");
    // samplers
    nvn_samp_par s1 = samp_of(1), s2 = samp_of(2);
    register_sampler(3, &s1);
    CHECK(sampler_of(3, &p) && round_of(p) == 1, "a registered sampler id does not resolve to its registration");
    register_sampler(3, &s1);
    CHECK(sampler_of(3, &p) && round_of(p) == 1, "a sampler registered again the same no longer resolves to it");
    register_sampler(3, &s2);
    CHECK(sampler_of(3, &p) && round_of(p) == 2, "a sampler registered again with other contents resolves to the old ones");
    CHECK(!sampler_of(4, &p) && !sampler_of(-1, &p) && !sampler_of(1 << 12, &p), "a sampler id never registered resolves");
}

void threads() {
    constexpr int kIds = 64, kRounds = 3000;
    std::atomic<bool> done{false};
    std::atomic<int> torn{0}, older{0};
    auto reader = [&] {
        std::vector<int64_t> seen(kIds, 0), seen_s(kIds, 0);
        nvn_tex t;
        nvn_view v;
        bool hv;
        nvn_samp_par p;
        while (!done.load()) {
            for (int id = 0; id < kIds; id++) {
                const int tid = id * 4096 + 9;   // (every one at the same place of the thread's copies)
                if (texture_of(tid, &t, &v, &hv)) {
                    const int64_t r = round_of(tid, t, v);
                    if (r < 0) torn++;
                    else if (r < seen[id]) older++;
                    else seen[id] = r;
                }
                if (sampler_of(id, &p)) {
                    const int64_t r = round_of(p);
                    if (r < 0) torn++;
                    else if (r < seen_s[id]) older++;
                    else seen_s[id] = r;
                }
            }
        }
    };
    std::thread r1(reader), r2(reader);
    for (uint32_t round = 1; round <= kRounds; round++) {
        for (int id = 0; id < kIds; id++) {
            const int tid = id * 4096 + 9;
            nvn_tex t = tex_of(tid, round);
            nvn_view v = view_of(round);
            register_texture(tid, &t, &v);
            nvn_samp_par p = samp_of(round & 0xff ? round & 0xff : 1);
            if (round <= 200) register_sampler(id, &p);
        }
        if (round %% 500 == 0 || round == 1)   // (the writing thread's own copies follow what it registered)
            for (int id = 0; id < kIds; id++) {
                const int tid = id * 4096 + 9;
                nvn_tex t;
                nvn_view v;
                bool hv;
                CHECK(texture_of(tid, &t, &v, &hv) && round_of(tid, t, v) == round, "id %%d: not the round just registered", tid);
            }
    }
    done = true;
    r1.join(), r2.join();
    CHECK(!torn.load(), "%%d lookups answered with a registration torn between two rounds", torn.load());
    CHECK(!older.load(), "%%d lookups answered with an older round than one the thread had got", older.load());
    // (this thread looked them all up before: its copies must have followed to the last round)
    for (int id = 0; id < kIds; id++) {
        const int tid = id * 4096 + 9;
        nvn_tex t;
        nvn_view v;
        bool hv;
        nvn_samp_par p;
        CHECK(texture_of(tid, &t, &v, &hv) && round_of(tid, t, v) == kRounds, "id %%d does not resolve to its last round", tid);
        CHECK(sampler_of(id, &p) && round_of(p) == 200, "sampler id %%d does not resolve to its last round", id);
    }
}

void pools_in_place() {
    uint64_t off = 0, avail = 0;
    {
        std::lock_guard<std::mutex> lk(host->mu);
        host->table = {{0x10000, 0x10000}, {0x30000, 0x20000}};
    }
    host->gen++;
    ID3D12Resource* a = inplace_buffer(0x10010, &off, &avail);
    CHECK(a && off == 0x10 && avail == 0x10000 - 0x10 && opens == 1, "a view in the first pool: not its opening");
    ID3D12Resource* a2 = inplace_buffer(0x10020, &off, &avail);
    CHECK(a2 == a && off == 0x20 && opens == 1, "a second view in the first pool: not the same opening");
    CHECK(!inplace_buffer(0x20000, &off, &avail), "a view at the first pool's end is given a pool");
    ID3D12Resource* b = inplace_buffer(0x30000, &off, &avail);
    CHECK(b && b != a && off == 0 && avail == 0x20000 && opens == 2, "a view in the second pool: not its opening");
    CHECK(inplace_buffer(0x10010, &off, &avail) == a && off == 0x10, "the first pool again: not its opening");
    CHECK(!inplace_buffer(0x28000, &off, &avail), "a view past every pool is given one");
    CHECK(!inplace_buffer(kVirtualBase + 0x10, &off, &avail), "a view above the virtual base is given a pool");
    // (the maps change: the first pool grown at the same start)
    {
        std::lock_guard<std::mutex> lk(host->mu);
        host->table = {{0x10000, 0x20000}, {0x30000, 0x20000}};
    }
    host->gen++;
    ID3D12Resource* a3 = inplace_buffer(0x10010, &off, &avail);
    CHECK(a3 && a3 != a && off == 0x10 && avail == 0x20000 - 0x10 && opens == 3,
          "after the maps changed, a view in the grown pool kept the old opening");
    CHECK(inplace_buffer(0x28000, &off, &avail) == a3 && off == 0x18000, "a view in the grown part: not the new opening");
    // (a newer opening of the second pool, made elsewhere: the newest is the one)
    CHECK(inplace_buffer(0x30010, &off, &avail) == b, "the second pool: not its opening");
    Opened* newer = open_pool(0x30000, 0x50000);
    CHECK(inplace_buffer(0x30010, &off, &avail) == newer->buf.get(), "a newer opening of the pool is not the one taken");
    dev.lost = true;
    CHECK(!inplace_buffer(0x30010, &off, &avail), "a view in place once the device is lost");
    dev.lost = false;
}

void pools_in_turn() {   // (a draw's views go from pool to pool; pools at 4 KB starts, opened from the 64 KB below)
    uint64_t off = 0, avail = 0;
    uint64_t start[5];
    for (int k = 0; k < 5; k++) start[k] = 0x100000ull * (k + 1) + 0x1000ull * k;
    {
        std::lock_guard<std::mutex> lk(host->mu);
        host->table.clear();
        for (int k = 0; k < 5; k++) host->table.push_back({start[k], 0x10000});
    }
    host->gen++;
    ID3D12Resource* want[5];
    for (int k = 0; k < 5; k++) want[k] = inplace_buffer(start[k] + 0x10, &off, &avail);   // (each opened)
    for (int k = 0; k < 5; k++) inplace_buffer(start[k] + 0x10, &off, &avail);   // (each looked up since)
    const long locks0 = pool_locks.load();
    int wrong = 0;
    for (int i = 0; i < 1000; i++) {
        const int k = i %% 5;
        const uint64_t at = start[k] + 0x20, lo = start[k] & ~0xFFFFull, hi = (start[k] + 0x10000 + 0xFFFF) & ~0xFFFFull;
        if (!want[k] || inplace_buffer(at, &off, &avail) != want[k] || off != at - lo || avail != hi - at) wrong++;
    }
    CHECK(!wrong, "%%d views in turn in five pools answered with another pool or place", wrong);
    if (!locked_mode)
        CHECK(pool_locks.load() == locks0, "1,000 views in turn in five pools, each looked up since they were opened: %%ld locks "
              "taken", pool_locks.load() - locks0);
    else
        CHECK(pool_locks.load() - locks0 >= 2000, "RX_D3D12_LOCKED_LOOKUPS=1: 1,000 views in turn took %%ld locks, not 2 each",
              pool_locks.load() - locks0);
}
}  // namespace d3d

int main(int argc, char** argv) {
    d3d::locked_mode = argc > 1 && !strcmp(argv[1], "locked");
    d3d::registrations();
    d3d::threads();
    d3d::pools_in_place();
    d3d::pools_in_turn();
    if (d3d::bad) return 1;
    printf("PASS%%s: lookups answer with what ids and pools resolve to now\n", d3d::locked_mode ? " (locked)" : "");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def counted(cut):
    """A cut that starts with a lock's declaration, the lock made one that counts what takes it"""
    assert cut.startswith("std::shared_mutex ")
    return "CountedMutex " + cut[len("std::shared_mutex "):]


def source_checks(bank, memory):
    """What the stand-ins above take as given"""
    bad = []
    changes = [m.start() for m in re.finditer(r"\bopened(\[|\.(erase|clear|emplace|insert|swap)\b)", memory)]
    if not changes:
        bad.append("opened is changed nowhere: the check reads the source wrong")
    for at in changes:   # (the function around each change: from the brace closing the one before to its own)
        start, end = memory.rfind("\n}\n", 0, at), memory.find("\n}\n", at)
        name = re.search(r"\n(?:[\w:<>*&]+ )+(\w+)\(", memory[start:at])
        if not re.search(r"opened_gen\.fetch_add\(1, std::memory_order_release\)", memory[at:end]):
            bad.append("%s changes opened without moving opened_gen after" % (name.group(1) if name else "a function"))
    rest = bank
    for marker in ("void register_texture(int id, const nvn_tex* t, const nvn_view* v) {",
                   "void register_sampler(int id, const nvn_samp_par* p) {",
                   "bool texture_of(int id, nvn_tex* t, nvn_view* v, bool* has_view) {", "bool sampler_of(int id, nvn_samp_par* p) {"):
        rest = rest.replace(block(bank, marker), "")
    for name in ("tex_regs", "samp_regs"):
        if len(re.findall(r"\b" + name + r"\b", rest)) != 1:
            bad.append("%s is used outside register_texture, register_sampler and the lookups (where the versions move)" % name)
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    bank = BANK.read_text(encoding="utf-8")
    memory = MEMORY.read_text(encoding="utf-8")
    code = HARNESS % {
        "texreg": block(bank, "struct TexReg {"),
        "sampreg": block(bank, "struct SampReg {"),
        "versions": between(bank, "std::atomic<uint64_t> reg_gen{1};", "\n\n"),
        "register_texture": block(bank, "void register_texture(int id, const nvn_tex* t, const nvn_view* v) {"),
        "register_sampler": block(bank, "void register_sampler(int id, const nvn_samp_par* p) {"),
        "lookups_locked": block(bank, "bool lookups_locked() {"),
        "texture_of": block(bank, "bool texture_of(int id, nvn_tex* t, nvn_view* v, bool* has_view) {"),
        "sampler_of": block(bank, "bool sampler_of(int id, nvn_samp_par* p) {"),
        "pool": block(memory, "struct Pool {"),
        "pools": counted(between(memory, "std::shared_mutex pools_mu;", "\n\n")),
        "pools_refresh": block(memory, "void pools_refresh() {"),
        "pool_of": block(memory, "const Pool* pool_of(uint64_t gpu) {"),
        "opened": block(memory, "struct Opened {"),
        "opened_vars": counted(between(memory, "std::shared_mutex opened_mu;", "Ref<ID3D12Device13> dev13;")),
        "inplace_buffer": block(memory, "ID3D12Resource* inplace_buffer(uint64_t gpu, uint64_t* offset, uint64_t* avail) {"),
    }
    failed = source_checks(bank, memory)
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-lookups-") as temporary:
        folder = Path(temporary)
        (folder / "lookups_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_lookups_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-Wno-unused-variable", str(folder / "lookups_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: the lookups do not build")
            return 1
        for mode in ("", "locked"):
            if run([str(exe), mode]):
                print("FAIL: a lookup answers with what an id or a pool resolved to before it changed%s" %
                      (" (" + mode + ")" if mode else ""))
                failed = 1
    if not failed:
        print("PASS: texture, sampler and pool lookups without a lock answer with what is registered and opened now")
    return failed


if __name__ == "__main__":
    sys.exit(main())
