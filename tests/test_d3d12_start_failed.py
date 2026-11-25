"""The Direct3D 12 back end lets the window go when it does not start (gpu/d3d12/d3d_api.cpp mkwvk_init and api_start,
d3d_present.cpp present_start, swap_make and buffers_get): host/rx_backend.c starts Vulkan instead, on the same window, and
nothing of this back end's keeps working beside it.

A start that failed after the swapchain was made (a buffer DXGI did not give, no RTV for it, XeSS-FG's swapchain made and
its pointer not given) returned 0 with the swapchain, XeSS-FG's context and XeLL's still made: a flip-model swapchain held
the window, so Vulkan's swapchain could fail on it and nothing was drawn. And mkwvk_init had started Intel XeSS and the
shader preparation's thread (RX_D3D12_PREPARE=1) before the start, which went on beside Vulkan for the whole session.
  - mkwvk_init, api_start, present_start, swap_make, buffers_get, the present's globals and what a failed start lets go
    (present_stop, when the source has it) are cut out of the source and run here on stand-ins for DXGI's swapchains, which
    count their references, a window a swapchain holds, and XeSS-FG's and XeLL's contexts;
  - the second buffer not given; the RTV heap full; XeSS-FG's swapchain made and its second buffer not given; XeSS-FG's
    context made with no swapchain pointer from it (it holds the window, the plain swapchain fails on it): each start
    returns 0, and after it no swapchain holds the window and no XeSS-FG or XeLL context is left, and Intel XeSS and the
    preparation were not started;
  - a start that works (plainly, and with XeSS-FG's swapchain) keeps its swapchain and buffers, and starts XeSS and the
    preparation once.

    python -I -B tests/test_d3d12_start_failed.py [--cxx clang++]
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
API = ROOT / "gpu" / "d3d12" / "d3d_api.cpp"
PRESENT = ROOT / "gpu" / "d3d12" / "d3d_present.cpp"
STOP = "void present_stop() {"

HARNESS = r"""
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

// ---- stand-ins for Windows', DXGI's and D3D12's: what the cuts call
typedef long HRESULT;
typedef unsigned int UINT;
typedef long LONG;
typedef void* HANDLE;
struct HWND__ { int held = 0; };   // (the swapchains that hold the window)
typedef HWND__* HWND;
struct RECT { LONG left, top, right, bottom; };
enum DXGI_FORMAT { DXGI_FORMAT_UNKNOWN = 0, DXGI_FORMAT_R8G8B8A8_UNORM = 28 };
enum { DXGI_USAGE_RENDER_TARGET_OUTPUT = 0x20, DXGI_SCALING_STRETCH = 0, DXGI_SWAP_EFFECT_FLIP_DISCARD = 4,
       DXGI_ALPHA_MODE_IGNORE = 3, DXGI_MWA_NO_ALT_ENTER = 2, DXGI_MWA_NO_WINDOW_CHANGES = 1 };
struct DXGI_SAMPLE_DESC { UINT Count, Quality; };
struct DXGI_SWAP_CHAIN_DESC1 {
    UINT Width, Height; DXGI_FORMAT Format; int Stereo; DXGI_SAMPLE_DESC SampleDesc; UINT BufferUsage, BufferCount;
    int Scaling, SwapEffect, AlphaMode; UINT Flags;
};
struct D3D12_CPU_DESCRIPTOR_HANDLE { size_t ptr; };
#define IID_PPV_ARGS(pp) reinterpret_cast<void**>(pp)
static int failures;
#define CHECK(c, ...) do { if (!(c)) { std::printf("FAIL: "); std::printf(__VA_ARGS__); std::printf("\n"); failures++; } } while (0)

struct Unknown {
    int refs = 1;
    virtual ~Unknown() = default;
    void Release() { if (--refs == 0) released(); }
    virtual void released() {}
};
struct ID3D12Resource : Unknown {};
static std::vector<Unknown*> live;   // (made in a start: what is left after it)
static int buffers_given;            // (GetBuffer succeeds this many times, then fails)
static HANDLE waitable_open;
struct IDXGISwapChain3 : Unknown {
    HWND w = nullptr;
    void released() override { if (w) w->held--, w = nullptr; }
    HRESULT GetBuffer(UINT, void** out) {
        if (buffers_given-- <= 0) return -1;
        auto* b = new ID3D12Resource;
        live.push_back(b);
        *out = b;
        return 0;
    }
    HRESULT SetMaximumFrameLatency(UINT) { return 0; }
    HANDLE GetFrameLatencyWaitableObject() { return waitable_open = (HANDLE)this; }
    HRESULT QueryInterface(void** out) {
        refs++;
        *out = this;
        return 0;
    }
};
typedef IDXGISwapChain3 IDXGISwapChain1;
struct ID3D12CommandQueue : Unknown {};
static bool plain_refused_when_held = true;
struct IDXGIFactory6 : Unknown {
    HRESULT CreateSwapChainForHwnd(ID3D12CommandQueue*, HWND w, const DXGI_SWAP_CHAIN_DESC1*, void*, void*, IDXGISwapChain1** out) {
        if (plain_refused_when_held && w->held) return -1;   // (DXGI: one flip-model swapchain a window)
        auto* s = new IDXGISwapChain3;
        s->w = w, w->held++;
        live.push_back(s);
        *out = s;
        return 0;
    }
    HRESULT MakeWindowAssociation(HWND, UINT) { return 0; }
};
static bool close_handle(HANDLE h) {
    if (h == waitable_open) waitable_open = nullptr;
    return true;
}
#define CloseHandle(h) close_handle(h)

namespace d3d {   // (the back end's own, which the cuts call unqualified)
template <class T>
@@REF@@;

struct DeviceStandIn {
    Ref<IDXGIFactory6> factory;
    Ref<ID3D12CommandQueue> queue;
    bool tearing = false;
    std::string name = "a stand-in GPU";
} dev;
static int rtv_left;
struct { bool alloc(D3D12_CPU_DESCRIPTOR_HANDLE* h) { if (rtv_left <= 0) return false; rtv_left--; h->ptr = 1; return true; } } rtv_heap;
static void view_rtv(ID3D12Resource*, const void*, D3D12_CPU_DESCRIPTOR_HANDLE) {}
static bool device_ok(HRESULT hr, const char*) { return hr >= 0; }
static void logf(const char* f, ...) {
    va_list a;
    va_start(a, f);
    std::vprintf(f, a);
    va_end(a);
    std::printf("\n");
}
std::mutex replay_mu;
static void menu_swapchain_made() {}
static UINT frame_latency() { return 2; }
static UINT swap_buffers() { return 3; }
static UINT swap_flags(bool) { return 0; }
static int env_int(const char*, int d) { return d; }
static bool options_xell() { return false; }
static void GetClientRect(HWND, RECT* r) { *r = {0, 0, 1280, 720}; }

// (XeSS-FG and XeLL: a context each; XeSS-FG's swapchain holds the window from its initialisation)
enum class XellMode { kOff, kReduce, kMarkers };
static bool fg_wanted, fg_pointer_given = true;
struct Fg { bool ctx = false; IDXGISwapChain3* own = nullptr; } fg;
static bool xell_ctx;
static bool xefg_start() {
    if (!fg_wanted) return false;
    xell_ctx = true;   // (XeSS-FG paces through XeLL: started for it)
    fg.ctx = true;
    return true;
}
static bool xefg_swap_make(HWND w, const DXGI_SWAP_CHAIN_DESC1&, IDXGISwapChain3** out) {
    if (!fg.ctx) return false;
    fg.own = new IDXGISwapChain3;   // (Intel's: its context's reference)
    fg.own->w = w, w->held++;
    live.push_back(fg.own);
    if (!fg_pointer_given) return false;   // (its context kept: its swapchain holds the window)
    fg.own->refs++;
    *out = fg.own;
    return true;
}
void xefg_stop() {
    if (fg.own) fg.own->Release(), fg.own = nullptr;
    fg.ctx = false;
}
static void xell_start(XellMode m) { if (m != XellMode::kOff) xell_ctx = true; }
void xell_stop() { xell_ctx = false; }
static int replay_started;
static void replay_start() { replay_started++; }
static void menu_window_known() {}
static int temporal_started, prepare_started;
void temporal_start() { temporal_started++; }
void prepare_start() { prepare_started++; }
}   // namespace d3d

namespace mkwvk::switches { template <class F> void report(char**, F) {} }
static char** environ_stand_in = nullptr;
#undef _environ
#define _environ environ_stand_in

// ---- the host's side of mkwvk_init
#define MKWVK_API_VERSION 77
struct MkwVkHost { unsigned version; };
struct MkwVkRenderer { unsigned version; int (*start)(void*); };
namespace d3d {
const MkwVkHost* host;
static bool translator_found() { return true; }   // (Mesa's spirv_to_dxil.dll there: tests/test_d3d12_mesa_missing.py)
static bool loaded_as_vulkan() { return false; }   // (the DLL under its own name: tests/test_d3d12_swap_report.py)
static bool device_create() { return true; }
static void settings_load() {}
}

// ---- the cuts
namespace d3d {
@@PRESENT_GLOBALS@@
@@BUFFERS_GET@@
@@SWAP_MAKE@@
@@PRESENT_START@@
@@PRESENT_STOP@@
std::string description;
@@API_START@@
const MkwVkRenderer table = {MKWVK_API_VERSION, api_start};
}   // namespace d3d
@@MKWVK_INIT@@

// ---- each start in a fresh state
static HWND__ the_window;
static void fresh() {
    for (Unknown* u : live) delete u;
    live.clear();
    the_window = HWND__{};
    d3d::window = nullptr;
    d3d::swap.p = nullptr;
    for (auto& b : d3d::buffers) b.p = nullptr;
    for (auto& v : d3d::buffer_views) v.ptr = 0;
    d3d::waitable = nullptr, waitable_open = nullptr;
    d3d::fg = d3d::Fg{}, d3d::xell_ctx = false, d3d::fg_wanted = false, d3d::fg_pointer_given = true;
    buffers_given = 100, d3d::rtv_left = 100;
    d3d::replay_started = d3d::temporal_started = d3d::prepare_started = 0;
    static IDXGIFactory6 factory;
    static ID3D12CommandQueue queue;
    factory.refs = queue.refs = 1000;
    d3d::dev.factory.p = &factory, d3d::dev.queue.p = &queue;
}
static int start() {
    const MkwVkHost h{MKWVK_API_VERSION};
    const MkwVkRenderer* r = mkwvk_init(&h);
    if (!r) return -1;
    return r->start(&the_window);
}
static void failed(const char* what) {
    const int ok = start();
    CHECK(ok == 0, "%s: the start returned %d", what, ok);
    CHECK(the_window.held == 0, "%s: a swapchain still holds the window (%d): Vulkan's swapchain is made on it next", what,
          the_window.held);
    int left = 0;
    for (Unknown* u : live) left += u->refs > 0;
    CHECK(left == 0, "%s: %d of the swapchains and buffers it made are still held", what, left);
    CHECK(!d3d::fg.ctx, "%s: XeSS-FG's context is left", what);
    CHECK(!d3d::xell_ctx, "%s: XeLL's context is left", what);
    CHECK(!waitable_open, "%s: the swapchain's waitable object is still open", what);
    CHECK(!d3d::temporal_started && !d3d::prepare_started,
          "%s: Intel XeSS (%d) or the shader preparation's thread (%d) started for a back end that does not run", what,
          d3d::temporal_started, d3d::prepare_started);
    CHECK(!d3d::replay_started, "%s: the replay started", what);
}

// (api_start starts once a process: each start that works runs in a process of its own, "plain" or "fg"; "failed" runs the
// starts that fail, one after the other, as a start that fails leaves the next one to try)
int main(int argc, char** argv) {
    const std::string what = argc > 1 ? argv[1] : "failed";
    if (what != "failed") {
        const bool with_fg = what == "fg";
        fresh(), d3d::fg_wanted = with_fg;
        const int ok = start();
        CHECK(ok == 1, "a start that works (%s) returned %d", with_fg ? "XeSS-FG" : "plain", ok);
        CHECK(the_window.held == 1 && d3d::swap.p && d3d::swap.p->refs >= 1, "a start that works (%s) lost its swapchain",
              with_fg ? "XeSS-FG" : "plain");
        int buffers = 0;
        for (auto& b : d3d::buffers) buffers += b.p != nullptr;
        CHECK(buffers == 3, "a start that works holds %d buffers, not 3", buffers);
        CHECK(d3d::temporal_started == 1 && d3d::prepare_started == 1 && d3d::replay_started == 1,
              "a start that works started XeSS %d, the preparation %d and the replay %d times, not once each",
              d3d::temporal_started, d3d::prepare_started, d3d::replay_started);
        std::printf("%d failures\n", failures);
        return failures ? 1 : 0;
    }
    fresh(), buffers_given = 1;
    failed("the second buffer not given");
    fresh(), d3d::rtv_left = 2;
    failed("the RTV heap full at the third buffer");
    fresh(), d3d::fg_wanted = true, buffers_given = 1;
    failed("XeSS-FG's swapchain made, its second buffer not given");
    fresh(), d3d::fg_wanted = true, d3d::fg_pointer_given = false;
    failed("XeSS-FG's context made, no swapchain pointer from it (it holds the window)");
    std::printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


def run(command):
    print("+", " ".join(str(c) for c in command), flush=True)
    return subprocess.run(command, timeout=600).returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    api = API.read_text(encoding="utf-8")
    present = PRESENT.read_text(encoding="utf-8")
    internal = (ROOT / "gpu" / "d3d12" / "d3d_internal.h").read_text(encoding="utf-8")
    cuts = {
        "@@REF@@": block(internal, "struct Ref {").replace("if (!process_ending) reset();", "reset();"),
        "@@PRESENT_GLOBALS@@": between(present, "constexpr UINT kMaxBuffers = 8;", "// RX_D3D12_SWAP_BUFFERS"),
        "@@BUFFERS_GET@@": block(present, "bool buffers_get() {"),
        "@@SWAP_MAKE@@": block(present, "bool swap_make(UINT w, UINT h) {"),
        "@@PRESENT_START@@": block(present, "bool present_start(void* hwnd) {"),
        "@@PRESENT_STOP@@": block(present, STOP) if STOP in present else "",
        "@@API_START@@": block(api, "int api_start(void* hwnd) {"),
        "@@MKWVK_INIT@@": block(api, "const MkwVkRenderer* mkwvk_init(const MkwVkHost* host) {"),
    }
    code = HARNESS.replace("static BOOL_stand_in_unused;\n", "")
    for k, v in cuts.items():
        code = code.replace(k, v)
    static = ["-static"] if os.name == "nt" else []   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-start-failed-") as temporary:
        folder = Path(temporary)
        (folder / "start_failed.cpp").write_text(code, encoding="utf-8")
        exe = folder / "start_failed.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-Wno-format-security",
                str(folder / "start_failed.cpp"), "-o", str(exe)] + static):
            print("FAIL: the start does not build")
            return 1
        failed = []
        for case in ("failed", "plain", "fg"):
            if run([str(exe), case]):
                failed.append(case)
        if "failed" in failed:
            print("FAIL: a start that failed keeps the window's swapchain, Intel's contexts or its threads")
        for case in failed[failed[:1] == ["failed"]:]:
            print("FAIL: a start that works (%s) does not keep its swapchain, its buffers or its threads" % case)
        if failed:
            return 1
    print("PASS: a start that failed lets the window go and starts nothing; one that works keeps its swapchain")
    return 0


if __name__ == "__main__":
    sys.exit(main())
