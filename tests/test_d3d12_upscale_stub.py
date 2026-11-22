"""The Direct3D 12 back end's upscale stand-in (gpu/d3d12/d3d_draw.cpp upscale_stub): a compute pass that does not translate
here and writes the frame larger than it reads it (the game's upscale networks) is replaced by a pass of the back end's own
that writes the picture, which is black when nothing writes it.

At Resolution 100 % the gameplay network's full-size pass reads the 3D (RGB9E5, the square root of the scene's colour) at the
output's own size and writes the picture (R11G11B10F) the frame is drawn over. The stand-in took only an output larger than
its input: that pass was turned away, nothing wrote the picture, and the 3D was black under the HUD at 100 %, and only there
(the Vulkan back end's stand-in takes it: gpu/vk/vk_draw.cpp upscale_stub).

upscale_stub, the stand-ins' struct and their two definitions are cut out of the source, with the bound state's struct
(d3d_internal.h State) and the root constants' sizes, and run on stand-ins for the textures a pass binds, the views it
makes and the command list it records on:
  - the gameplay pass at each Resolution share (100, 75, 66.7 and 50 %; RGB9E5 in, R11G11B10F out, beside the network's
    smaller image of its own) is stood in for: the gameplay stand-in, its texture the input and its two images (the output
    and its history) the output as R11G11B10F, its push constants the output's size and FXAA without history, one dispatch
    over the output in 8x8 groups and a UAV barrier after it;
  - the movie's (RGBA8 in, RGBA8 out, larger) is stood in for: the linear upscale, one image as RGBA8;
  - turned away, nothing recorded: the same size when the formats are not the gameplay pass's (RGBA8 into RGBA8, R11G11B10F
    into R11G11B10F, RGB9E5 into RGBA8), an output smaller than its input, and a pass whose only image it also samples;
  - with Intel XeSS on (d3d_temporal.cpp, stood in for here): the gameplay pass goes to XeSS first, with the pass's input and
    output, and when XeSS draws it the stand-in records nothing; when XeSS does not this frame, the stand-in draws it as
    before; the movie's pass and the passes turned away never reach XeSS;
  - the Upscaler row followed at each pass (d3d_temporal.cpp temporal_follow, stood in for): Intel XeSS chosen there draws
    the very next gameplay pass; the row's Off draws the gameplay pass as a plain linear stretch (no FXAA, as the Vulkan
    back end's Off), said in the log, the movie's pass as before; the game's own again, the edge smoothing again.

    python -I -B tests/test_d3d12_upscale_stub.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
DRAW = ROOT / "gpu" / "d3d12" / "d3d_draw.cpp"
INTERNAL = ROOT / "gpu" / "d3d12" / "d3d_internal.h"
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.h"
RENDER = ROOT / "gpu" / "render"   # (rx_nvn.h: the textures' and the program's structs, NVN's formats)

HARNESS = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unordered_set>
#include <vector>

#include "rx_nvn.h"

namespace d3d {
// ---- the source's own constants and structs (cut)
@push_words@
@runtime_words@
@none@
@reg_class@
@stages@
@state@
@tables@

// ---- stand-ins for the Direct3D 12 types upscale_stub uses (no Windows, no device): the list holds what is set on it
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R11G11B10_FLOAT = 26, DXGI_FORMAT_R8G8B8A8_UNORM = 28 };
enum D3D12_SRV_DIMENSION { D3D12_SRV_DIMENSION_TEXTURE2D = 4 };
enum D3D12_TEXTURE_ADDRESS_MODE { D3D12_TEXTURE_ADDRESS_MODE_WRAP = 1, D3D12_TEXTURE_ADDRESS_MODE_CLAMP = 3 };
enum D3D12_RESOURCE_BARRIER_TYPE { D3D12_RESOURCE_BARRIER_TYPE_TRANSITION = 0, D3D12_RESOURCE_BARRIER_TYPE_UAV = 2 };
struct D3D12_CPU_DESCRIPTOR_HANDLE {
    size_t ptr;
};
struct D3D12_SAMPLER_DESC {
    D3D12_TEXTURE_ADDRESS_MODE AddressU, AddressV, AddressW;
    float MaxLOD;
};
struct D3D12_RESOURCE_BARRIER {
    D3D12_RESOURCE_BARRIER_TYPE Type;
};
struct dxil_spirv_compute_runtime_data {   // (dxil-spirv's: 28 bytes)
    uint32_t group_count_x, group_count_y, group_count_z, padding0, base_group_x, base_group_y, base_group_z;
};
template <class T>
struct Ref {
    T* p = nullptr;
    T* get() const { return p; }
};
struct Program {
    int translated = 1;
};
struct ID3D12RootSignature {};
struct ID3D12PipelineState {
    const char* name = nullptr;   // (the stand-in it was made for)
};
struct ID3D12GraphicsCommandList {
    const ID3D12PipelineState* pso = nullptr;
    uint32_t push[kPushWords]{};
    uint32_t groups[3]{};
    int dispatches = 0, uav_barriers_after = 0;
    void SetComputeRootSignature(ID3D12RootSignature*) {}
    void SetPipelineState(ID3D12PipelineState* p) { pso = p; }
    void SetComputeRoot32BitConstants(unsigned index, unsigned n, const void* data, unsigned offset) {
        if (index == 0 && !offset && n <= kPushWords) std::memcpy(push, data, n * 4);
    }
    void Dispatch(unsigned x, unsigned y, unsigned z) {
        groups[0] = x, groups[1] = y, groups[2] = z;
        dispatches++;
    }
    void ResourceBarrier(unsigned n, const D3D12_RESOURCE_BARRIER* b) {
        for (unsigned i = 0; i < n; i++)
            if (b[i].Type == D3D12_RESOURCE_BARRIER_TYPE_UAV && dispatches) uav_barriers_after++;
    }
};

// ---- the back end around it (stand-ins): the pools' textures by id, the views made, the open list, the log
std::vector<nvn_tex> textures(1);   // (id 0: none)
bool texture_of(int id, nvn_tex* t, nvn_view* v, bool* has_view) {
    if (id <= 0 || id >= (int)textures.size()) return false;
    *t = textures[id];
    *v = nvn_view{};
    *has_view = false;
    return true;
}
uint32_t tex_slots = 0, img_slots = 0;   // (the program's own, which cs_slot_counts reads from its c0)
void cs_slot_counts(const State&, uint32_t* tex, uint32_t* img) { *tex = tex_slots, *img = img_slots; }
struct Views {
    uint64_t next = 0;
    uint64_t alloc(uint64_t n, uint64_t) {
        const uint64_t at = next;
        next += n;
        return at;
    }
} views;
D3D12_CPU_DESCRIPTOR_HANDLE view_at(uint64_t slot) { return {(size_t)slot}; }
struct ImageUse {
    DXGI_FORMAT as = DXGI_FORMAT_UNKNOWN;
    bool written = false;
};
struct Made {
    uint64_t slot, gpu;
    DXGI_FORMAT as;
    bool written;
};
std::vector<Made> srvs, uavs;
bool texture_srv(const nvn_tex* t, const nvn_view*, D3D12_SRV_DIMENSION, D3D12_CPU_DESCRIPTOR_HANDLE at) {
    srvs.push_back({at.ptr, t->gpu, DXGI_FORMAT_UNKNOWN, false});
    return true;
}
bool texture_uav(const nvn_tex* t, const nvn_view*, const ImageUse& u, D3D12_CPU_DESCRIPTOR_HANDLE at) {
    uavs.push_back({at.ptr, t->gpu, u.as, u.written});
    return true;
}
D3D12_SAMPLER_DESC default_sampler() {
    return {D3D12_TEXTURE_ADDRESS_MODE_WRAP, D3D12_TEXTURE_ADDRESS_MODE_WRAP, D3D12_TEXTURE_ADDRESS_MODE_WRAP, 1000.0f};
}
uint32_t sampler_table(const D3D12_SAMPLER_DESC*, uint32_t) { return 0; }
template <class F>
bool take_all(F&& take, int = 0) { return take(); }
ID3D12GraphicsCommandList list;
ID3D12GraphicsCommandList* cmd() { return &list; }
void diag_dispatch(const char*, uint64_t) {}
void set_heaps(ID3D12GraphicsCommandList*) {}
void set_tables(ID3D12GraphicsCommandList*, bool, const Program&, const Tables*) {}
uint64_t flushes = 0, compute_root_at = kNone;
Ref<ID3D12RootSignature> root_compute;
bool env_on(const char*) { return false; }   // (RX_D3D12_NO_UPSCALE_STUB: not set)
// (Intel XeSS, d3d_temporal.cpp: the Upscaler row, which temporal_follow turns XeSS on or off by at each pass; whether XeSS
// draws the pass it is given; the row's Off, a plain linear stretch while XeSS does not draw)
bool row_xess = false, row_off = false, temporal_on = false, xess_draws = false;
int xess_calls = 0, follows = 0;
void temporal_follow() { follows++, temporal_on = row_xess; }
bool temporal_stretch() { return row_off && !temporal_on; }
uint64_t xess_in = 0, xess_out = 0;
bool temporal_upscale(uint64_t, const nvn_tex& in, const nvn_view*, const nvn_tex& out, const nvn_view*) {
    xess_calls++, xess_in = in.gpu, xess_out = out.gpu;
    return xess_draws;
}
std::vector<std::string> lines;
void logf(const char* f, ...) {
    char b[1024];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    lines.push_back(b);
}
bool said(const char* what) {   // (a line of the last pass's)
    return std::any_of(lines.begin(), lines.end(), [&](const std::string& l) { return l.find(what) != std::string::npos; });
}

// ---- the stand-ins (cut), their programs translated and pipelines made here
const uint32_t MOVIE_UPSCALE_COMP_SPV[1]{0x07230203u}, TAAU_UPSCALE_COMP_SPV[1]{0x07230203u};
@stub@
@stub_movie@
@stub_gameplay@
const Program* stub_program(Stub& stub) {
    static ID3D12PipelineState made[2];
    if (!stub.pso.p) stub.pso.p = &made[&stub == &stub_gameplay], stub.pso.p->name = stub.name;
    return &stub.p;
}

@set_pso@
@upscale_stub@

// ---- the passes
int bad = 0;
uint64_t serial = 0;

int texture(int format, uint32_t w, uint32_t h) {
    nvn_tex t{};
    t.d.target = NVN_TEXTURE_TARGET_2D, t.d.format = format, t.d.width = w, t.d.height = h, t.d.depth = 1, t.d.levels = 1;
    t.gpu = 0x100000ull * textures.size();
    textures.push_back(t);
    return (int)textures.size() - 1;
}

const char* format_name(int f) {
    return f == NVN_FORMAT_RGB9E5F ? "RGB9E5" : f == NVN_FORMAT_R11G11B10F ? "R11G11B10F" : f == NVN_FORMAT_RGBA8 ? "RGBA8" : "RG16UI";
}

std::string named(const char* what, int in, int out) {
    const nvn_tex &i = textures[in], &o = textures[out];
    char b[256];
    snprintf(b, sizeof b, "%s (%s %ux%u into %s %ux%u)", what, format_name(i.d.format), i.d.width, i.d.height,
             format_name(o.d.format), o.d.width, o.d.height);
    return b;
}

// One pass that does not translate: the textures it samples and the images it binds, in its slots (a sampler beside each
// texture, in the handle's high bits)
bool pass(const std::vector<int>& tex, const std::vector<int>& img) {
    static State s;
    s = State{};
    s.prog.serial = ++serial;
    for (size_t i = 0; i < tex.size(); i++) s.tex[5][i] = (uint64_t)tex[i] | 3ull << 20;
    for (size_t i = 0; i < img.size(); i++) s.img[5][i] = (uint64_t)img[i];
    tex_slots = (uint32_t)tex.size(), img_slots = (uint32_t)img.size();
    list = ID3D12GraphicsCommandList{}, flushes++;   // (a list of its own, as cmd_flush leaves one: set_pso sets its pipeline)
    srvs.clear(), uavs.clear(), lines.clear();
    xess_calls = 0, xess_in = xess_out = 0, follows = 0;
    return upscale_stub(s);
}

void stood_in(const char* what, const std::vector<int>& tex, const std::vector<int>& img, int in, int out) {
    const std::string name = named(what, in, out);
    const nvn_tex &i = textures[in], &o = textures[out];
    const bool gameplay = o.d.format == NVN_FORMAT_R11G11B10F;
    const bool stretch = gameplay && row_off && !row_xess;   // (the row's Off: no FXAA)
    const uint32_t w = o.d.width, h = o.d.height;
    const char* why = nullptr;
    char b[256];
    if (!pass(tex, img)) {
        snprintf(b, sizeof b, "not stood in for: %s", lines.empty() ? "(no line)" : lines.back().c_str());
        why = b;
    } else if (!list.pso || strcmp(list.pso->name, gameplay ? stub_gameplay.name : stub_movie.name)) {
        why = gameplay ? "not the gameplay stand-in" : "not the movie stand-in";
    } else if (srvs.size() != 1 || srvs[0].gpu != i.gpu) {
        why = "its texture is not the pass's input";
    } else if (uavs.size() != (gameplay ? 2u : 1u)) {
        why = gameplay ? "not two images (the output and its history)" : "not one image";
    } else if (std::any_of(uavs.begin(), uavs.end(), [&](const Made& m) {
                   return m.gpu != o.gpu || !m.written ||
                          m.as != (gameplay ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM);
               })) {
        why = "an image is not the pass's output, written, in the output's format";
    } else if (list.push[0] != w || list.push[1] != h || list.push[2] != (gameplay && !stretch ? 2u : 0u)) {
        snprintf(b, sizeof b, "its push constants are %u %u %u", list.push[0], list.push[1], list.push[2]);
        why = b;
    } else if (list.dispatches != 1 || list.groups[0] != (w + 7) / 8 || list.groups[1] != (h + 7) / 8 || list.groups[2] != 1) {
        snprintf(b, sizeof b, "%d dispatches, the last %ux%ux%u groups", list.dispatches, list.groups[0], list.groups[1],
                 list.groups[2]);
        why = b;
    } else if (list.uav_barriers_after != 1) {
        why = "no UAV barrier after its dispatch";
    } else if (follows != 1) {
        why = "the Upscaler row not followed once at the pass";
    }
    if (why) printf("FAIL: %s: %s\n", name.c_str(), why), bad++;
}

void turned_away(const char* what, const std::vector<int>& tex, const std::vector<int>& img, int in, int out) {
    const std::string name = named(what, in, out);
    const bool taken = pass(tex, img);
    if (taken || list.dispatches || list.pso || !srvs.empty() || !uavs.empty())
        printf("FAIL: %s: stood in for (%s, %d dispatches, %zu textures and %zu images bound)\n", name.c_str(),
               list.pso ? list.pso->name : "no pipeline", list.dispatches, srvs.size(), uavs.size()),
            bad++;
    if (xess_calls) printf("FAIL: %s: given to XeSS\n", name.c_str()), bad++;
}

// With XeSS on and drawing: the pass is XeSS's, given its input and output, and the stand-in records nothing
void drawn_by_xess(const char* what, const std::vector<int>& tex, const std::vector<int>& img, int in, int out) {
    const std::string name = named(what, in, out);
    if (!pass(tex, img)) printf("FAIL: %s: not drawn with XeSS drawing it\n", name.c_str()), bad++;
    else if (xess_calls != 1 || xess_in != textures[in].gpu || xess_out != textures[out].gpu)
        printf("FAIL: %s: XeSS given %d calls, not the pass's input and output\n", name.c_str(), xess_calls), bad++;
    else if (list.dispatches || list.pso || !srvs.empty() || !uavs.empty())
        printf("FAIL: %s: the stand-in drew over XeSS's picture\n", name.c_str()), bad++;
}
}  // namespace d3d

int main() {
    using namespace d3d;
    const int R11 = NVN_FORMAT_R11G11B10F, E5 = NVN_FORMAT_RGB9E5F, RGBA8 = NVN_FORMAT_RGBA8, RG16UI = NVN_FORMAT_RG16UI;
    // (the gameplay network at each Resolution share: the 3D into the picture, beside a smaller image of the network's own)
    const struct {
        const char* name;
        uint32_t w, h;
    } shares[] = {{"the gameplay pass at 100 %", 2560, 1440}, {"the gameplay pass at 75 %", 1920, 1080},
                  {"the gameplay pass at 66.7 %", 1707, 960}, {"the gameplay pass at 50 %", 1280, 720}};
    for (const auto& sh : shares) {
        const int in = texture(E5, sh.w, sh.h), side = texture(RG16UI, sh.w / 4, sh.h / 4), out = texture(R11, 2560, 1440);
        stood_in(sh.name, {in}, {side, out}, in, out);
    }
    int in = texture(RGBA8, 1280, 720), out = texture(RGBA8, 2560, 1440);
    stood_in("the movie's pass", {in}, {out}, in, out);

    in = texture(RGBA8, 2560, 1440), out = texture(RGBA8, 2560, 1440);
    turned_away("a pass the same size, not the gameplay pass's formats", {in}, {out}, in, out);
    in = texture(R11, 2560, 1440), out = texture(R11, 2560, 1440);
    turned_away("a pass the same size, not the gameplay pass's input", {in}, {out}, in, out);
    in = texture(E5, 2560, 1440), out = texture(RGBA8, 2560, 1440);
    turned_away("a pass the same size, not the gameplay pass's output", {in}, {out}, in, out);
    in = texture(E5, 2560, 1440), out = texture(R11, 1920, 1080);
    turned_away("an output smaller than its input", {in}, {out}, in, out);
    in = texture(E5, 1280, 720), out = texture(R11, 2560, 1440);
    turned_away("a pass whose only image it also samples", {in, out}, {out}, in, out);

    // Intel XeSS chosen at the row: from the very next pass, the gameplay pass at each share is XeSS's when it draws it
    row_xess = true, xess_draws = true;
    for (const auto& sh : shares) {
        const int i = texture(E5, sh.w, sh.h), side = texture(RG16UI, sh.w / 4, sh.h / 4), o = texture(R11, 2560, 1440);
        drawn_by_xess(sh.name, {i}, {side, o}, i, o);
    }
    // XeSS not drawing this frame (no scene camera, say): the stand-in draws it, after XeSS was asked
    xess_draws = false;
    in = texture(E5, 1920, 1080), out = texture(R11, 2560, 1440);
    stood_in("the gameplay pass, XeSS not drawing it", {in}, {out}, in, out);
    if (xess_calls != 1) printf("FAIL: the gameplay pass with XeSS on: XeSS not asked first\n"), bad++;
    // the movie's pass is never XeSS's, nor a pass turned away
    xess_draws = true;
    in = texture(RGBA8, 1280, 720), out = texture(RGBA8, 2560, 1440);
    stood_in("the movie's pass with XeSS on", {in}, {out}, in, out);
    if (xess_calls) printf("FAIL: the movie's pass given to XeSS\n"), bad++;
    in = texture(E5, 2560, 1440), out = texture(R11, 1920, 1080);
    turned_away("an output smaller than its input, with XeSS on", {in}, {out}, in, out);

    // the row's Off from the next pass: XeSS off, the gameplay pass a plain linear stretch (push[2] 0, no FXAA), said in the
    // log; the movie's pass as before
    row_xess = false, row_off = true;
    in = texture(E5, 1920, 1080), out = texture(R11, 2560, 1440);
    stood_in("the gameplay pass at the row's Off", {in}, {out}, in, out);
    if (xess_calls) printf("FAIL: the gameplay pass at the row's Off given to XeSS\n"), bad++;
    if (!said("plain linear stretch")) printf("FAIL: the row's Off: no line says the gameplay upscale is a plain stretch\n"), bad++;
    in = texture(RGBA8, 1280, 720), out = texture(RGBA8, 2560, 1440);
    stood_in("the movie's pass at the row's Off", {in}, {out}, in, out);
    // the game's own again: the stand-in's edge smoothing again
    row_off = false;
    in = texture(E5, 1920, 1080), out = texture(R11, 2560, 1440);
    stood_in("the gameplay pass, the row back at the game's own", {in}, {out}, in, out);
    if (!said("edge smoothing")) printf("FAIL: the row back at the game's own: no line says the edge smoothing is back\n"), bad++;
    if (bad) return 1;
    printf("PASS: the upscale stand-in takes the gameplay pass at every Resolution share (100 %% too) and the movie's, and "
           "turns away a pass the same size that is not the gameplay pass; with XeSS chosen, the gameplay pass is XeSS's first "
           "from the next pass; at the row's Off, a plain linear stretch\n");
    return 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def harness():
    draw = DRAW.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    shader = SHADER.read_text(encoding="utf-8")
    cuts = {
        "push_words": between(shader, "constexpr uint32_t kPushWords", ";") + ";",
        "runtime_words": between(draw, "constexpr uint32_t kRuntimeWords", ";") + ";",
        "none": between(draw, "constexpr uint64_t kNone", ";") + ";",
        "reg_class": between(shader, "enum RegClass", ";") + ";",
        "stages": between(internal, "constexpr int kNvnStages", ";") + ";",
        "state": block(internal, "struct State {") + ";",
        "tables": block(draw, "struct Tables {") + ";",
        "stub": block(draw, "struct Stub {") + ";",
        "stub_movie": between(draw, "Stub stub_movie{", "\n"),
        "stub_gameplay": between(draw, "Stub stub_gameplay{", "\n"),
        "upscale_stub": block(draw, "bool upscale_stub(const State& s) {"),
        "set_pso": "ID3D12PipelineState* pso_set = nullptr;\nuint64_t pso_at = ~0ull;\nint64_t st_pso_sets = 0, st_pso_kept = 0;\n" +
                   block(draw, "void set_pso(ID3D12GraphicsCommandList* l, ID3D12PipelineState* pso) {"),   # (6e7b2991)
    }
    code = HARNESS
    for name, cut in cuts.items():
        marker = "@" + name + "@"
        assert code.count(marker) == 1, marker
        code = code.replace(marker, cut)
    return code


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    code = harness()
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-upscale-stub-") as temporary:
        folder = Path(temporary)
        (folder / "upscale_stub_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_upscale_stub_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-I", str(RENDER),
                str(folder / "upscale_stub_test.cpp"), "-o", str(exe)] + static):
            print("FAIL: the upscale stand-in does not build")
            return 1
        if run([str(exe)]):
            print("FAIL: the upscale stand-in turns away a pass it is for, or takes one it is not for")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
