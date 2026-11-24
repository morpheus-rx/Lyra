// (longshot) Intel XeSS Frame Generation (XeSS-FG) on the Direct3D 12 back end (docs/d3d12.md section 9): frames made between
// the game's from the depth and motion of its gameplay upscale (d3d_temporal.cpp, as Intel XeSS takes them), shown between the
// game's by XeSS-FG's proxy swapchain, which stands in for the plain one (d3d_present.cpp swap_make) and makes and paces them at
// each Present. XeLL (d3d_xell.cpp) paces the game's frames, and XeSS-FG takes the same frame ids for its present ids.
//
// Intel's XeSS-FG headers carry Intel's proprietary notice: they are never in the repository. scripts/fetch.py xefg fetches
// them beside the build, and a build that finds them (LONGSHOT_XEFG_SDK, gpu/d3d12/build.py) has XeSS-FG; one without them
// says so when it is asked for. Intel's library is loaded at run time, its functions taken by name with the headers' types, as
// XeSS's (d3d_xess.cpp): a PC without libxess_fg.dll runs as before.
//
// The Insert menu's Frame generation row chooses it in the game: its swapchain is made at the start whenever Intel's library
// is here (it stands in for the plain one from the first frame: no swapchain is made again later), and the row turns the
// frame generation on and off and sets how many frames it makes at each present, Off none, Auto and 2x one, 3x two, 4x and
// up three, as far as Intel's library makes on this GPU (options_framegen; the swapchain is made for the most it makes).
// RX_D3D12_XEFG over the row: 1 one frame made between two of the game's (2x), =2 two, =3 three; =0 no XeSS-FG at all.
// While the Insert menu is open its frames are the game's own, so the menu is not interpolated. The inputs, as XeSS takes them: depth R32F 0 near to 1 far (no XEFG_SWAPCHAIN_INIT_FLAG_INVERTED_DEPTH); motion RG16F
// at the render size (XeSS-FG's low resolution motion vectors), in render pixels towards the frame before, the jitter not in it
// (no _USE_NDC_VELOCITY nor _JITTERED_MV; the scale 1, 1); valid until the present (XEFG_SWAPCHAIN_RV_UNTIL_NEXT_PRESENT: the
// next frame's upscale writes them after it). The camera without its jitter: the projection made Direct3D's (depth 0 to 1, as
// the depth is), the view the projection's inverse times the view-projection, both in Intel's row-vector order (the
// transpose of the scene block's, as the Vulkan back end gives DLSS Frame Generation its). The HUD is interpolated with the
// scene (XeSS-FG's default: no UI composition). A frame without the gameplay upscale (the menus, the movies; XeSS off) has the
// frame generation off: the game's frame alone.
#include "d3d_xefg.h"

#include <cmath>
#include <mutex>
#include <utility>

#include "d3d_options.h"
#include "d3d_xell.h"
#include "../vk/dlss_math.h"

#if __has_include("xess_fg/xefg_swapchain_d3d12.h")
#define LONGSHOT_XEFG 1
// (XEFG_SWAPCHAIN_EXPORT_API not defined: the prototypes declared, for their types; nothing calls them by name)
#include "xess_fg/xefg_swapchain.h"
#include "xess_fg/xefg_swapchain_d3d12.h"
#else
#define LONGSHOT_XEFG 0
#endif

namespace d3d {

namespace {
/// The frames XeSS-FG is asked to make between two of the game's now: RX_D3D12_XEFG over the Frame generation row (0 to 3)
int xefg_wanted() { return options_framegen(); }

/// a = b^-1 for a 4x4 row major matrix, in doubles (a projection with its far plane in the thousands loses too much in floats,
/// as vk_dlss.cpp's fg_inverse says); false when singular
bool inverse(const float* b, double* a) {
    double m[4][8];
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 8; c++) m[r][c] = c < 4 ? b[r * 4 + c] : (c - 4 == r ? 1.0 : 0.0);
    for (int c = 0; c < 4; c++) {   // (Gauss-Jordan with partial pivoting, as dlss_math.h reprojection)
        int p = c;
        for (int r = c + 1; r < 4; r++)
            if (std::fabs(m[r][c]) > std::fabs(m[p][c])) p = r;
        if (!(std::fabs(m[p][c]) > 1e-12)) return false;
        if (p != c)
            for (int k = 0; k < 8; k++) std::swap(m[p][k], m[c][k]);
        const double inv = 1.0 / m[c][c];
        for (int k = 0; k < 8; k++) m[c][k] *= inv;
        for (int r = 0; r < 4; r++) {
            if (r == c || m[r][c] == 0.0) continue;
            const double f = m[r][c];
            for (int k = 0; k < 8; k++) m[r][k] -= f * m[c][k];
        }
    }
    for (int r = 0; r < 4; r++)
        for (int c = 0; c < 4; c++) a[r * 4 + c] = m[r][c + 4];
    return true;
}
}  // namespace

bool xefg_camera(const XefgFrame& f, float view_rows[16], float projection_rows[16]) {
    float p[16], vp[16];
    std::memcpy(p, f.projection, sizeof p), std::memcpy(vp, f.view_projection, sizeof vp);
    mkwvk::dlss_math::unjitter(p, f.clip_jitter), mkwvk::dlss_math::unjitter(vp, f.clip_jitter);
    double ip[16];
    if (!inverse(p, ip)) return false;
    float view[16], proj[16];
    for (int r = 0; r < 4; r++)   // (view = P^-1 * VP: the camera without its projection)
        for (int c = 0; c < 4; c++) {
            double s = 0;
            for (int k = 0; k < 4; k++) s += ip[r * 4 + k] * vp[k * 4 + c];
            view[r * 4 + c] = (float)s;
        }
    // (OpenGL's clip z, -w to w, made Direct3D's, 0 to w, as the depth XeSS-FG reads is: z' = (z + w) / 2)
    std::memcpy(proj, p, sizeof proj);
    for (int c = 0; c < 4; c++) proj[2 * 4 + c] = 0.5f * (p[2 * 4 + c] + p[3 * 4 + c]);
    for (int r = 0; r < 4; r++)   // (Intel's row-vector order: the transpose of the block's column-vector one)
        for (int c = 0; c < 4; c++) view_rows[r * 4 + c] = view[c * 4 + r], projection_rows[r * 4 + c] = proj[c * 4 + r];
    for (int i = 0; i < 16; i++)
        if (!std::isfinite(view_rows[i]) || !std::isfinite(projection_rows[i])) return false;
    return true;
}

#if LONGSHOT_XEFG
namespace {

constexpr const char* kLibrary = "libxess_fg.dll";
constexpr int kReportEvery = 600;   // (presents between the log's counts)
// (the inputs as the file's head says: XeSS-FG's defaults)
constexpr uint32_t kInitFlags = XEFG_SWAPCHAIN_INIT_FLAG_NONE;

struct Fg {
    std::mutex mu;
    bool started = false, ok = false, proxy = false;
    bool tried = false;          // (asked for, Intel's file here: a false since is a failure, xefg_state)
    uint32_t most = 0;           // (Intel's properties: the most frames made on this GPU, xefg_most)
    HMODULE lib = nullptr;
    xefg_swapchain_handle_t h = nullptr;
    decltype(&xefgSwapChainD3D12CreateContext) create = nullptr;
    decltype(&xefgSwapChainD3D12BuildPipelines) build = nullptr;
    decltype(&xefgSwapChainD3D12InitFromSwapChainDesc) init = nullptr;
    decltype(&xefgSwapChainD3D12GetSwapChainPtr) swapchain = nullptr;
    decltype(&xefgSwapChainD3D12TagFrameResource) tag = nullptr;
    decltype(&xefgSwapChainTagFrameConstants) constants = nullptr;
    decltype(&xefgSwapChainSetEnabled) enable = nullptr;
    decltype(&xefgSwapChainSetPresentId) present_id = nullptr;
    decltype(&xefgSwapChainGetLastPresentStatus) status = nullptr;
    decltype(&xefgSwapChainSetLatencyReduction) latency = nullptr;
    decltype(&xefgSwapChainGetProperties) properties = nullptr;
    decltype(&xefgSwapChainGetVersion) version = nullptr;
    decltype(&xefgSwapChainDestroy) destroy = nullptr;
    decltype(&xefgSwapChainSetLoggingCallback) logging = nullptr;   // (optional)
    decltype(&xefgSwapChainSetNumInterpolatedFrames) set_count = nullptr;   // (optional: without it, frames alone)
    uint32_t frames = 1;         // (made between two of the game's at the most: as initialised)
    uint32_t count = 0;          // (made now: xefgSwapChainSetNumInterpolatedFrames's last, frames until it is called)
    bool enabled = false;        // (xefgSwapChainSetEnabled's last)
    uint32_t tagged = 0;         // (the frame whose inputs were given last)
    // (the log's counts since its last line)
    uint64_t presents = 0, made = 0, off = 0, failed = 0, toggles = 0;   // (off: asked for, none made)
    int last_failure = 0;
};
// (never destroyed: Longshot leaves through ExitProcess with the device alive, as d3d_xess.cpp's)
Fg& fg() {
    static Fg& g = *new Fg;
    return g;
}

const char* result_name(int r) {
    switch (r) {
    case XEFG_SWAPCHAIN_RESULT_WARNING_OLD_DRIVER: return "an old driver";
    case XEFG_SWAPCHAIN_RESULT_WARNING_TOO_FEW_FRAMES: return "too few frames";
    case XEFG_SWAPCHAIN_RESULT_WARNING_FRAMES_ID_MISMATCH: return "frame ids out of order";
    case XEFG_SWAPCHAIN_RESULT_WARNING_MISSING_PRESENT_STATUS: return "no status for the last present";
    case XEFG_SWAPCHAIN_RESULT_WARNING_RESOURCE_SIZES_MISMATCH: return "inputs of another size than the frame before's";
    case XEFG_SWAPCHAIN_RESULT_SUCCESS: return "success";
    case XEFG_SWAPCHAIN_RESULT_ERROR_UNSUPPORTED_DEVICE: return "an unsupported device";
    case XEFG_SWAPCHAIN_RESULT_ERROR_UNSUPPORTED_DRIVER: return "an unsupported driver";
    case XEFG_SWAPCHAIN_RESULT_ERROR_UNINITIALIZED: return "not initialised";
    case XEFG_SWAPCHAIN_RESULT_ERROR_INVALID_ARGUMENT: return "an invalid argument";
    case XEFG_SWAPCHAIN_RESULT_ERROR_DEVICE_OUT_OF_MEMORY: return "out of video memory";
    case XEFG_SWAPCHAIN_RESULT_ERROR_DEVICE: return "a device error";
    case XEFG_SWAPCHAIN_RESULT_ERROR_NOT_IMPLEMENTED: return "not implemented";
    case XEFG_SWAPCHAIN_RESULT_ERROR_INVALID_CONTEXT: return "an invalid context";
    case XEFG_SWAPCHAIN_RESULT_ERROR_OPERATION_IN_PROGRESS: return "an operation in progress";
    case XEFG_SWAPCHAIN_RESULT_ERROR_UNSUPPORTED: return "unsupported";
    case XEFG_SWAPCHAIN_RESULT_ERROR_CANT_LOAD_LIBRARY: return "a library it cannot load";
    case XEFG_SWAPCHAIN_RESULT_ERROR_MISMATCH_INPUT_RESOURCES: return "inputs the UI mode does not take";
    case XEFG_SWAPCHAIN_RESULT_ERROR_INCORRECT_OUTPUT_RESOURCES: return "outputs it does not take";
    case XEFG_SWAPCHAIN_RESULT_ERROR_INCORRECT_INPUT_RESOURCES: return "too few inputs";
    case XEFG_SWAPCHAIN_RESULT_ERROR_LATENCY_REDUCTION_UNSUPPORTED: return "XeLL's latency reduction not as it needs";
    case XEFG_SWAPCHAIN_RESULT_ERROR_LATENCY_REDUCTION_FUNCTION_MISSING: return "an XeLL without the functions it needs";
    case XEFG_SWAPCHAIN_RESULT_ERROR_HRESULT_FAILURE: return "a Windows call failed";
    case XEFG_SWAPCHAIN_RESULT_ERROR_DXGI_INVALID_CALL: return "DXGI's invalid call";
    case XEFG_SWAPCHAIN_RESULT_ERROR_POINTER_STILL_IN_USE: return "its swapchain still in use";
    case XEFG_SWAPCHAIN_RESULT_ERROR_INVALID_DESCRIPTOR_HEAP: return "no descriptor heap";
    case XEFG_SWAPCHAIN_RESULT_ERROR_WRONG_CALL_ORDER: return "the wrong call order";
    default: return "an unknown error";
    }
}

void on_message(const char* message, xefg_swapchain_logging_level_t level, void*) {   // (any thread: logf is)
    logf("d3d12: Intel XeSS-FG: Intel's %s: %s", level >= XEFG_SWAPCHAIN_LOGGING_LEVEL_ERROR ? "error" : "warning",
         message ? message : "");
}

/// The frame's constants (xefgSwapChainTagFrameConstants) from its camera: false when the camera does not read (singular)
bool camera_constants(const XefgFrame& f, xefg_swapchain_frame_constant_data_t* out) {
    if (!xefg_camera(f, out->viewMatrix, out->projectionMatrix)) return false;
    out->jitterOffsetX = f.jitter[0], out->jitterOffsetY = f.jitter[1];
    out->motionVectorScaleX = out->motionVectorScaleY = 1.0f;
    out->resetHistory = f.reset ? 1u : 0u;
    out->frameRenderTime = 0.0f;   // (not known; Intel: 0 when it is not)
    return true;
}

}  // namespace

bool xefg_built() { return true; }

bool xefg_start() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (g.started) return g.ok;
    g.started = true;
    // (RX_D3D12_XEFG chooses for the run, its 0 none at all; else made when the Frame generation row asks for frames at the
    // start and Intel's library is here, the row choosing in the game from then on. Off at the start: no proxy swapchain and no
    // XeLL forced on, the presents as without Intel's file; turned on later, it applies at the next start (the row says so))
    const bool env = options_framegen_env();
    const int want = xefg_wanted();
    if (!want) return false;
    if (!env && !intel_library_found(kLibrary)) {
        logf("d3d12: Intel XeSS-FG: the Frame generation row asks for frames, and no %s is beside the game: none made", kLibrary);
        return false;
    }
    g.tried = true;   // (from here a false is a failure: xefg_state 2)
    xell_start(XellMode::kReduce);   // (XeSS-FG paces through XeLL and does not run without it)
    void* xell = xell_context();
    if (!xell) {
        logf("d3d12: Intel XeSS-FG: no XeLL (it paces the frames XeSS-FG makes, which does not run without it): off");
        return false;
    }
    g.lib = (HMODULE)intel_library(kLibrary, "Intel XeSS-FG");
    if (!g.lib) return false;
    const auto get = [&](const char* name) { return (void*)GetProcAddress(g.lib, name); };
    g.create = (decltype(g.create))get("xefgSwapChainD3D12CreateContext");
    g.build = (decltype(g.build))get("xefgSwapChainD3D12BuildPipelines");
    g.init = (decltype(g.init))get("xefgSwapChainD3D12InitFromSwapChainDesc");
    g.swapchain = (decltype(g.swapchain))get("xefgSwapChainD3D12GetSwapChainPtr");
    g.tag = (decltype(g.tag))get("xefgSwapChainD3D12TagFrameResource");
    g.constants = (decltype(g.constants))get("xefgSwapChainTagFrameConstants");
    g.enable = (decltype(g.enable))get("xefgSwapChainSetEnabled");
    g.present_id = (decltype(g.present_id))get("xefgSwapChainSetPresentId");
    g.status = (decltype(g.status))get("xefgSwapChainGetLastPresentStatus");
    g.latency = (decltype(g.latency))get("xefgSwapChainSetLatencyReduction");
    g.properties = (decltype(g.properties))get("xefgSwapChainGetProperties");
    g.version = (decltype(g.version))get("xefgSwapChainGetVersion");
    g.destroy = (decltype(g.destroy))get("xefgSwapChainDestroy");
    g.logging = (decltype(g.logging))get("xefgSwapChainSetLoggingCallback");
    g.set_count = (decltype(g.set_count))get("xefgSwapChainSetNumInterpolatedFrames");
    if (!g.create || !g.build || !g.init || !g.swapchain || !g.tag || !g.constants || !g.enable || !g.present_id || !g.status ||
        !g.latency || !g.properties || !g.version || !g.destroy) {
        logf("d3d12: Intel XeSS-FG: %s lacks XeSS-FG's Direct3D 12 entry points: off", kLibrary);
        return false;
    }
    xefg_swapchain_version_t v{};
    if (g.version(&v) == XEFG_SWAPCHAIN_RESULT_SUCCESS) logf("d3d12: Intel XeSS-FG: XeSS-FG %u.%u.%u", v.major, v.minor, v.patch);
    xefg_swapchain_handle_t h = nullptr;
    const xefg_swapchain_result_t r = g.create(dev.dev.get(), &h);
    if (r < 0 || !h) {
        logf("d3d12: Intel XeSS-FG: no XeSS-FG context on this GPU (%d, %s): off", (int)r, result_name(r));
        return false;
    }
    if (g.logging) g.logging(h, XEFG_SWAPCHAIN_LOGGING_LEVEL_WARNING, &on_message, nullptr);
    const xefg_swapchain_result_t l = g.latency(h, xell);
    if (l < 0) {
        logf("d3d12: Intel XeSS-FG: XeLL refused (%d, %s): off", (int)l, result_name(l));
        g.destroy(h);
        return false;
    }
    xefg_swapchain_properties_t props{};
    uint32_t most = 1;
    if (g.properties(h, &props) >= 0 && props.maxSupportedInterpolations) most = props.maxSupportedInterpolations;
    g.most = most;
    // (made for the most this GPU makes, so the row can go up to it in the game; RX_D3D12_XEFG's own number for its run, or
    // without Intel's call that sets how many, the row's number now)
    g.frames = env || !g.set_count ? std::min<uint32_t>((uint32_t)std::max(want, 1), most) : most;
    g.count = g.frames;
    // (its kernels compiled in the background while the game loads: the swapchain's initialisation waits for them)
    const xefg_swapchain_result_t b = g.build(h, nullptr, 0, kInitFlags);
    logf("d3d12: Intel XeSS-FG: up to %u frame%s made between two of the game's (%u at the most on this GPU), %s%s", g.frames,
         g.frames == 1 ? "" : "s", most, env ? "as RX_D3D12_XEFG says" : "as the Frame generation row says, from the next frames",
         b < 0 ? "; its pipelines not built ahead" : "");
    g.h = h, g.ok = true;
    return true;
}

int xefg_state() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    return g.ok ? 1 : g.tried ? 2 : 0;
}

int xefg_most() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    return g.ok && g.most ? (int)g.most : 3;
}

bool xefg_swap_make(HWND window, const DXGI_SWAP_CHAIN_DESC1& d, IDXGISwapChain3** out) {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (!g.ok || g.proxy) return false;
    xefg_swapchain_d3d12_init_params_t p{};
    p.pApplicationSwapChain = nullptr;   // (InitFromSwapChainDesc makes the swapchain: no swapchain of the window's before it)
    p.initFlags = kInitFlags;
    p.maxInterpolatedFrames = g.frames;
    p.uiMode = XEFG_SWAPCHAIN_UI_MODE_AUTO;   // (UI composition is off unless turned on: the HUD interpolated with the scene)
    const xefg_swapchain_result_t r = g.init(g.h, window, &d, nullptr, dev.queue.get(), dev.factory.get(), &p);
    if (r < 0) {
        logf("d3d12: Intel XeSS-FG: its swapchain was not made (%d, %s): the plain one, no frame generation", (int)r,
             result_name(r));
        g.destroy(std::exchange(g.h, nullptr));   // (Intel: a failed initialisation's context destroyed)
        g.ok = false;
        return false;
    }
    const xefg_swapchain_result_t s = g.swapchain(g.h, IID_PPV_ARGS(out));
    if (s < 0 || !*out) {
        logf("d3d12: Intel XeSS-FG: no swapchain from it (%d, %s): no frame generation from now on", (int)s, result_name(s));
        g.ok = false;   // (its context kept: its swapchain may hold the window)
        return false;
    }
    g.proxy = true;
    logf("d3d12: Intel XeSS-FG: the swapchain is XeSS-FG's (%ux%u): frames made between the game's whenever its gameplay "
         "upscale gives their depth and motion", d.Width, d.Height);
    return true;
}

void xefg_stop() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (g.h && g.destroy) g.destroy(std::exchange(g.h, nullptr));
    g.ok = false, g.proxy = false, g.enabled = false;
}

bool xefg_proxy() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    return g.proxy;
}

void xefg_tag(const XefgFrame& f) {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (!g.proxy || !f.depth || !f.motion || !f.render_w || !f.render_h) return;
    const uint32_t id = xell_frame();
    if (!id) return;
    xefg_swapchain_frame_constant_data_t c{};
    if (!camera_constants(f, &c)) return;
    xefg_swapchain_d3d12_resource_data_t r{};
    r.validity = XEFG_SWAPCHAIN_RV_UNTIL_NEXT_PRESENT;
    r.resourceBase = {0, 0};
    r.resourceSize = {f.render_w, f.render_h};
    r.incomingState = f.state;
    r.type = XEFG_SWAPCHAIN_RES_DEPTH, r.pResource = f.depth;
    const xefg_swapchain_result_t a = g.tag(g.h, nullptr, id, &r);
    r.type = XEFG_SWAPCHAIN_RES_MOTION_VECTOR, r.pResource = f.motion;
    const xefg_swapchain_result_t b = g.tag(g.h, nullptr, id, &r);
    const xefg_swapchain_result_t k = g.constants(g.h, id, &c);
    if (a < 0 || b < 0 || k < 0) {
        static int told;
        if (told++ < 3)
            logf("d3d12: Intel XeSS-FG: frame %u's inputs refused (%d, %d, %d: %s)", id, (int)a, (int)b, (int)k,
                 result_name(a < 0 ? a : b < 0 ? b : k));
        return;
    }
    g.tagged = id;
}

void xefg_present(uint32_t id, bool picture_ok) {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (!g.proxy) return;
    // (the row now: how many, and none while it is Off or the Insert menu is open, which is not to be interpolated)
    const uint32_t want = std::min<uint32_t>((uint32_t)xefg_wanted(), g.frames);
    const bool menu = options_menu_open();
    const bool on = want && !menu && id && g.tagged == id && picture_ok;
    if (on && g.set_count && want != g.count) {   // (Intel: it may build pipelines again, so only as the row changes)
        const xefg_swapchain_result_t r = g.set_count(g.h, want);
        logf("d3d12: Intel XeSS-FG: %u frame%s made between two of the game's from frame %u (the Frame generation row)%s", want,
             want == 1 ? "" : "s", id, r < 0 ? ": refused" : "");
        if (r >= 0) g.count = want;
    }
    if (on != g.enabled) {
        const xefg_swapchain_result_t r = g.enable(g.h, on ? 1u : 0u);
        if (r >= 0) g.enabled = on, g.toggles++;
        if (g.toggles <= 4 || r < 0 || !want)
            logf("d3d12: Intel XeSS-FG: frame generation %s at frame %u%s%s", on ? "on" : "off", id,
                 on           ? ""
                 : !want      ? " (the Frame generation row: Off)"
                 : menu       ? " (the Insert menu is open)"
                 : picture_ok ? " (no gameplay upscale gave its depth and motion)"
                              : " (a picture format it does not take)",
                 r < 0 ? ": refused" : "");
    }
    if (!on && want) g.off++;
    if (id) g.present_id(g.h, id);
}

bool xefg_making() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    return g.proxy && g.enabled;
}

void xefg_presented() {
    Fg& g = fg();
    std::lock_guard<std::mutex> lk(g.mu);
    if (!g.proxy) return;
    xefg_swapchain_present_status_t s{};
    if (g.status(g.h, &s) >= 0) {
        if (s.framesPresented > 1) {
            g.made += s.framesPresented - 1;
            options_note_made_frames((int)s.framesPresented - 1);   // (the FPS counter's shown frames, beside the game's)
        }
        if (s.isFrameGenEnabled && s.frameGenResult < 0) g.failed++, g.last_failure = (int)s.frameGenResult;
    }
    if (++g.presents % kReportEvery) return;
    if (g.made || g.off || g.failed)   // (nothing to say while the row is Off: no line every 600 frames for it)
        logf("d3d12: Intel XeSS-FG: over the game's last %d frames, %llu made between them; %llu asked for with none made (the "
             "Insert menu open, or no gameplay upscale's depth and motion: Intel XeSS on the Upscaler row gives them); %llu "
             "failed%s%s",
             kReportEvery, (unsigned long long)g.made, (unsigned long long)g.off, (unsigned long long)g.failed,
             g.failed ? ", the last: " : "", g.failed ? result_name(g.last_failure) : "");
    g.made = g.off = g.failed = 0;
}

#else   // (no XeSS-FG headers at the build: scripts/fetch.py xefg)

bool xefg_built() { return false; }

bool xefg_start() {
    static bool told;
    if (xefg_wanted() && !told) {   // (asked for, by the switch or the row)
        told = true;
        logf("d3d12: Intel XeSS-FG: this build has none (Intel's XeSS-FG headers were not there: scripts/fetch.py xefg, then "
             "build again)");
    }
    return false;
}

int xefg_state() { return 0; }
int xefg_most() { return 3; }
bool xefg_swap_make(HWND, const DXGI_SWAP_CHAIN_DESC1&, IDXGISwapChain3**) { return false; }
void xefg_stop() {}
bool xefg_proxy() { return false; }
void xefg_tag(const XefgFrame&) {}
void xefg_present(uint32_t, bool) {}
void xefg_presented() {}
bool xefg_making() { return false; }

#endif

}  // namespace d3d
