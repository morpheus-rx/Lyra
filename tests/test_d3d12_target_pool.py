"""The Direct3D 12 back end's pool of the dead render targets' resources (gpu/d3d12/d3d_texture.cpp: pool_put, pool_take,
pool_trim; docs/d3d12.md section 8.4; RX_D3D12_TARGET_POOL_MB).

OoT makes a frame's render targets one after another in a scratch heap whose offsets shift from frame to frame, so each is a
new target and as many of the frame before go (targets_dead). Each made a committed resource on the replay's thread, through
the kernel; now a dead target's resource is kept, and the next target asked of the same description and format takes it.

The pool is cut out of the source and run against stand-ins for D3D12's resources (each counts its references: none let go
twice, none left over), the host's table and the presents counted (no game, no GPU):
  - a dead target's resource moves to the pool (the target keeps none), its levels' states, VRAM, casting and storage use
    with it; a target asked of the same description and format takes it, as its last target left it;
  - another format, or a description that differs in any one field (its size, levels, samples, dimension, flags, layout,
    alignment), takes none; of two alike the newest is taken;
  - past RX_D3D12_TARGET_POOL_MB the oldest go first; one larger than the most is not kept; one kept 60 presents goes at the
    60th (59: kept);
  - RX_D3D12_TARGET_POOL_MB=0, side 1 of HOS_AB=RX_D3D12_TARGET_POOL_MB=0, or a lost device: nothing kept, nothing taken, the
    resource let go with its target; the pool emptied at the next take while off; on again, it keeps them again;
  - a host older than version 36 is not asked for the A/B's value.
Broken variants (the format not compared, the flags not compared, the oldest taken, no aging, no most at a put, the states not
carried, the reference left in the target as well) must fail.
And read from the source: target_for asks the pool before it makes a resource, makes none for a pooled one, keeps a new one's
VRAM, states and storage use only when it made it, and puts a target in RENDER_TARGET or DEPTH_WRITE before its first clear;
target_free pools a dead target's resource once its views are back, before the target goes; textures_frame lets the pooled
ones kept 60 presents go at each present.

    python -I -B tests/test_d3d12_target_pool.py [--cxx clang++]
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
TEXTURE = ROOT / "gpu" / "d3d12" / "d3d_texture.cpp"

PROGRAM = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

namespace d3d {

// ---- D3D12's descriptions and resources: each resource counts its references
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB = 29,
                   DXGI_FORMAT_D32_FLOAT = 40 };
enum D3D12_RESOURCE_DIMENSION { D3D12_RESOURCE_DIMENSION_TEXTURE2D = 3, D3D12_RESOURCE_DIMENSION_TEXTURE3D = 4 };
enum D3D12_TEXTURE_LAYOUT { D3D12_TEXTURE_LAYOUT_UNKNOWN = 0, D3D12_TEXTURE_LAYOUT_64KB_UNDEFINED_SWIZZLE = 2 };
enum D3D12_RESOURCE_FLAGS { D3D12_RESOURCE_FLAG_NONE = 0, D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET = 1,
                            D3D12_RESOURCE_FLAG_ALLOW_DEPTH_STENCIL = 2, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS = 4 };
enum D3D12_RESOURCE_STATES { D3D12_RESOURCE_STATE_COMMON = 0, D3D12_RESOURCE_STATE_RENDER_TARGET = 4,
                             D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE = 0x80 };
struct DXGI_SAMPLE_DESC {
    unsigned Count, Quality;
};
struct D3D12_RESOURCE_DESC {
    D3D12_RESOURCE_DIMENSION Dimension;
    uint64_t Alignment, Width;
    unsigned Height;
    uint16_t DepthOrArraySize, MipLevels;
    DXGI_FORMAT Format;
    DXGI_SAMPLE_DESC SampleDesc;
    D3D12_TEXTURE_LAYOUT Layout;
    D3D12_RESOURCE_FLAGS Flags;
};
int live_resources = 0, bad_releases = 0;
struct ID3D12Resource {
    int refs = 1;
    ID3D12Resource() { live_resources++; }
    void Release() {
        if (refs <= 0) {
            bad_releases++;
            return;
        }
        if (--refs == 0) live_resources--;
    }
};
template <class T> struct Ref {   // (d3d_internal.h's: released when it goes, never copied)
    T* p = nullptr;
    Ref() = default;
    Ref(const Ref&) = delete;
    Ref& operator=(const Ref&) = delete;
    ~Ref() { reset(); }
    void reset() {
        if (p) p->Release(), p = nullptr;
    }
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};
struct Device {
    bool lost = false;
} dev;
struct Target {   // (d3d_internal.h's: what the pool reads and writes of it)
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_DESC asked{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    std::vector<D3D12_RESOURCE_STATES> level_states;
    uint64_t bytes = 0;
    bool castable = false, uav = false;
};

// ---- the host: its A/B, the presents counted
struct MkwVkHost {
    uint32_t version;
    int (*ab_value)(const char* name, int normal);
};
int side = 0, ab_asked = 0;   // (HOS_AB=RX_D3D12_TARGET_POOL_MB=0: side 1 reads 0)
int ab_fn(const char* name, int normal) {
    ab_asked++;
    return !strcmp(name, "RX_D3D12_TARGET_POOL_MB") && side ? 0 : normal;
}
MkwVkHost the_host = {36, ab_fn};
const MkwVkHost* host = &the_host;
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}
uint64_t targets_now = 0;

namespace {
@pool@
}  // namespace

// ---- the checks
int failures = 0;
#define CHECK(c) do { if (!(c)) { printf("check failed, line %d: %s\n", __LINE__, #c); failures++; } } while (0)

D3D12_RESOURCE_DESC colour(uint64_t w, unsigned h) {
    D3D12_RESOURCE_DESC d{};
    d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D, d.Width = w, d.Height = h, d.DepthOrArraySize = 1, d.MipLevels = 1;
    d.Format = DXGI_FORMAT_R8G8B8A8_UNORM, d.SampleDesc = {1, 0}, d.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
    d.Flags = (D3D12_RESOURCE_FLAGS)(D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS);
    return d;
}
// (a dead target of that description, format and VRAM, its resource new, left in PIXEL_SHADER_RESOURCE)
std::unique_ptr<Target> dead(const D3D12_RESOURCE_DESC& d, DXGI_FORMAT f, uint64_t bytes) {
    auto t = std::make_unique<Target>();
    t->res.p = new ID3D12Resource;
    t->asked = d, t->format = f, t->bytes = bytes, t->castable = true, t->uav = true;
    t->level_states.assign(d.MipLevels, D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
    return t;
}
// (target_free's part: the resource pooled, then the target goes)
ID3D12Resource* let_go(const D3D12_RESOURCE_DESC& d, DXGI_FORMAT f, uint64_t bytes) {
    auto t = dead(d, f, bytes);
    ID3D12Resource* r = t->res.get();
    pool_put(*t);
    return r;
}
// (target_for's part: what a new target asked of d and f takes; null for none)
ID3D12Resource* ask(const D3D12_RESOURCE_DESC& d, DXGI_FORMAT f, Target* into = nullptr) {
    Target x;
    if (!pool_take(d, f, x)) return nullptr;
    ID3D12Resource* r = x.res.get();
    if (into) into->level_states = x.level_states, into->bytes = x.bytes, into->castable = x.castable, into->uav = x.uav;
    return r;   // (x goes: the resource is let go, as a target made of it would one day)
}

void main_mode(bool ab) {
    const D3D12_RESOURCE_DESC a = colour(1280, 720);
    {   // (put: the resource moves; take: it comes back as it was left)
        auto t = dead(a, DXGI_FORMAT_R8G8B8A8_UNORM, 2 << 20);
        ID3D12Resource* r = t->res.get();
        pool_put(*t);
        CHECK(!t->res && pool.size() == 1 && pool_bytes == (2u << 20) && live_resources == 1);
        t.reset();
        CHECK(live_resources == 1);   // (the target went; its resource is the pool's)
        Target got;
        CHECK(ask(a, DXGI_FORMAT_R8G8B8A8_UNORM, &got) == r && pool.empty() && pool_bytes == 0 && st_pool_taken == 1);
        CHECK(got.bytes == (2u << 20) && got.castable && got.uav && got.level_states.size() == 1 &&
              got.level_states[0] == D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        CHECK(live_resources == 0);
    }
    {   // (another format, or any one field of the description: none)
        let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        CHECK(!ask(a, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB));
        D3D12_RESOURCE_DESC b[11];
        for (auto& d : b) d = a;
        b[0].Width = 1281, b[1].Height = 719, b[2].MipLevels = 2, b[3].SampleDesc.Count = 4, b[4].SampleDesc.Quality = 1;
        b[5].Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE3D, b[6].DepthOrArraySize = 6, b[7].Format = DXGI_FORMAT_D32_FLOAT;
        b[8].Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET, b[9].Layout = D3D12_TEXTURE_LAYOUT_64KB_UNDEFINED_SWIZZLE;
        b[10].Alignment = 65536;
        for (int i = 0; i < 11; i++)
            if (ask(b[i], DXGI_FORMAT_R8G8B8A8_UNORM)) printf("field %d not compared\n", i), failures++;
        CHECK(pool.size() == 1 && st_pool_taken == 1);
        CHECK(ask(a, DXGI_FORMAT_R8G8B8A8_UNORM) && pool.empty());
    }
    {   // (of two alike, the newest)
        let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        targets_now = 1;
        ID3D12Resource* newer = let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        CHECK(ask(a, DXGI_FORMAT_R8G8B8A8_UNORM) == newer && pool.size() == 1);
        CHECK(ask(a, DXGI_FORMAT_R8G8B8A8_UNORM) && pool.empty());
    }
    {   // (aged: kept 59 presents, gone at the 60th)
        targets_now = 100;
        let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        targets_now = 159;
        pool_trim(pool_most());
        CHECK(pool.size() == 1);
        targets_now = 160;
        pool_trim(pool_most());
        CHECK(pool.empty() && pool_bytes == 0 && live_resources == 0);
    }
    {   // (past the most, 3 MB here: the oldest go first; one larger than the most is not kept)
        ID3D12Resource* first = let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        (void)first;
        const D3D12_RESOURCE_DESC c = colour(640, 360);
        let_go(c, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        let_go(c, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        CHECK(pool.size() == 3 && pool_bytes == (3u << 20));
        let_go(c, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        CHECK(pool.size() == 3 && pool_bytes == (3u << 20) && live_resources == 3);
        CHECK(!ask(a, DXGI_FORMAT_R8G8B8A8_UNORM));   // (the oldest, a's, went)
        auto big = dead(colour(4096, 4096), DXGI_FORMAT_R8G8B8A8_UNORM, 64 << 20);
        pool_put(*big);
        CHECK(big->res && pool.size() == 3);
        big.reset();
        CHECK(live_resources == 3);
    }
    if (ab) {   // (off by HOS_AB's side 1: nothing kept or taken, the pool emptied at a take; on again, kept again)
        side = 1;
        auto t = dead(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        pool_put(*t);
        CHECK(t->res && pool.empty() && pool_bytes == 0 && live_resources == 1);   // (put trims to 0: the others went)
        t.reset();
        CHECK(live_resources == 0);
        side = 0;
        let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        side = 1;
        CHECK(!ask(a, DXGI_FORMAT_R8G8B8A8_UNORM) && pool.empty() && live_resources == 0);
        side = 0;
        let_go(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        CHECK(pool.size() == 1);
    }
    {   // (a lost device: nothing kept)
        dev.lost = true;
        const size_t had = pool.size();
        auto t = dead(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
        pool_put(*t);
        CHECK(t->res && pool.size() == had);
        dev.lost = false;
    }
    if (ab) CHECK(ab_asked > 0);
}

void off_mode() {   // (RX_D3D12_TARGET_POOL_MB=0)
    const D3D12_RESOURCE_DESC a = colour(1280, 720);
    auto t = dead(a, DXGI_FORMAT_R8G8B8A8_UNORM, 1 << 20);
    pool_put(*t);
    CHECK(t->res && pool.empty());
    CHECK(!ask(a, DXGI_FORMAT_R8G8B8A8_UNORM));
}

}  // namespace d3d

int main(int argc, char** argv) {
    using namespace d3d;
    const std::string mode = argc > 1 ? argv[1] : "main";
    if (mode == "old") the_host.version = 35;
    if (mode == "off") off_mode();
    else main_mode(mode == "main");
    if (mode == "old") CHECK(ab_asked == 0);
    pool.clear();
    CHECK(live_resources == 0 && bad_releases == 0);
    printf("target pool %s: %s\n", mode.c_str(), failures ? "FAILED" : "all passed");
    return failures ? 1 : 0;
}
"""

MODES = (("main", {"RX_D3D12_TARGET_POOL_MB": "3"}), ("old", {"RX_D3D12_TARGET_POOL_MB": "3"}),
         ("off", {"RX_D3D12_TARGET_POOL_MB": "0"}))

# (what, the text, what it becomes: each must make the program fail)
BROKEN = [
    ("the format not compared", "if (p.format != format || !same_ask(p.asked, asked)) continue;",
     "if ((void)format, !same_ask(p.asked, asked)) continue;"),
    ("the flags not compared", " &&\n           a.Flags == b.Flags;", ";"),
    ("the oldest taken", "for (size_t i = pool.size(); i-- > 0;) {", "for (size_t i = 0; i < pool.size(); i++) {"),
    ("no aging", " || pool[n]->pooled_at + kPoolPresents <= targets_now",
     " || pool[n]->pooled_at + kPoolPresents * 1000000 <= targets_now"),
    ("no most at a put", "    pool.push_back(std::move(p));\n    pool_trim(most);", "    pool.push_back(std::move(p));"),
    ("the states not carried", "x.level_states = std::move(p.level_states);", ""),
    ("the reference left in the target as well", "p->res.p = y.res.p, y.res.p = nullptr;", "p->res.p = y.res.p;"),
]


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def wiring(texture):
    problems = []
    making = block(texture, "Target* target_for(const nvn_tex* t) {", where=TEXTURE)
    problems += in_order(making, [
        "x->asked = rd;", "const bool pooled = pool_take(rd, format, *x);", "HRESULT hr = pooled ? S_OK : E_FAIL;",
        "if (!pooled && dev.caps.relaxed_casting", "CreateCommittedResource3(", "if (!pooled && !x->castable)",
        "CreateCommittedResource(", 'if (!device_ok(hr, "CreateCommittedResource (a render target)")) return nullptr;',
        "if (!pooled) {", "GetResourceAllocationInfo", "x->bytes =",
        "x->level_states.assign(x->levels, x->castable ? D3D12_RESOURCE_STATE_COMMON : initial);",
        "x->uav = (rd.Flags & D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS) != 0;\n    }",
        "CreateDepthStencilView(", "if (c) target_state(x.get(), D3D12_RESOURCE_STATE_DEPTH_WRITE);",
        "c->ClearDepthStencilView(", "CreateRenderTargetView(",
        "if (c) target_state(x.get(), D3D12_RESOURCE_STATE_RENDER_TARGET);", "if (c) c->ClearRenderTargetView("],
        "target_for")
    # (every resource made there is made only when none was pooled: the casting one, the plain one, and the one without
    # unordered access after a refusal, which a pooled one's S_OK never reaches)
    if len(re.findall(r"CreateCommittedResource3?\(", making)) != 3:
        problems.append("target_for makes a render target's resource in a place this check does not know")
    freeing = block(texture, "void target_free(Target* y) {", where=TEXTURE)
    problems += in_order(freeing, ["h.release(y->view);", "dsv_heap.release(v);", "pool_put(*y);", "at.erase("],
                         "target_free")
    frame = block(texture, "void textures_frame(int64_t present) {", where=TEXTURE)
    problems += in_order(frame, ["pool_trim(pool_most());", "targets_dead("], "textures_frame")
    return problems


def run(cxx, pool, tmp, name):
    """Build the program with this cut and run each mode: (None when it does not build, else the failing modes; output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(PROGRAM.replace("@pool@", pool), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    failed, out = [], ""
    for mode, extra in MODES:
        env = {k: v for k, v in os.environ.items() if k != "RX_D3D12_TARGET_POOL_MB"}
        env.update(extra)
        r = subprocess.run([str(exe), mode], capture_output=True, text=True, env=env)
        out += r.stdout + r.stderr
        if r.returncode:
            failed.append(mode)
    return failed, out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    texture = TEXTURE.read_text(encoding="utf-8")
    pool = between(texture, "constexpr uint64_t kPoolPresents = 60;", "}  // namespace\n\nsize_t target_count()", where=TEXTURE)
    problems = wiring(texture)
    with tempfile.TemporaryDirectory(prefix="d3d12-target-pool-") as tmp:
        failed, out = run(args.cxx, pool, tmp, "target_pool")
        print(out.strip())
        if failed is None:
            problems.append("the program does not build")
        elif failed:
            problems.append("the program fails in modes " + ", ".join(failed))
        for i, (what, old, new) in enumerate(BROKEN):
            if pool.count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            bfailed, bout = run(args.cxx, pool.replace(old, new), tmp, "broken%d" % i)
            if bfailed is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif not bfailed:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: a dead render target's resource is kept for the next target of its description and format, the newest "
              "first, to the most and 60 presents; none with the pool off; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
