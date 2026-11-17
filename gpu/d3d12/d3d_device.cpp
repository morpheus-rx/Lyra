// (longshot) The Direct3D 12 back end's device: the adapter, the device, one direct queue and its timeline, the command lists,
// the debug layer (RX_D3D12_DEBUG) and DRED's account of a removed device. docs/d3d12.md, sections 6 and 10.
#include "d3d_internal.h"

#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>

// (ID3D12InfoQueue::GetMessage is declared after windows.h's GetMessage macro, so under the macro's name: calls keep the macro)

namespace d3d {

const MkwVkHost* host;
Device dev;
ViewHeap rtv_heap, dsv_heap;

void logf(const char* fmt, ...) {
    char b[2048];
    va_list a;
    va_start(a, fmt);
    vsnprintf(b, sizeof b, fmt, a);
    va_end(a);
    if (host && host->log) host->log(b);
}
bool env_on(const char* name) {
    const char* e = getenv(name);
    return e && *e && strcmp(e, "0") != 0;
}
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}
std::string narrow(const wchar_t* text) {
    const int n = WideCharToMultiByte(CP_UTF8, 0, text, -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return {};
    std::string s((size_t)n - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, text, -1, s.data(), n, nullptr, nullptr);
    return s;
}
std::wstring widen(const char* text) {
    const int n = MultiByteToWideChar(CP_UTF8, 0, text, -1, nullptr, 0);
    if (n <= 1) return {};
    std::wstring s((size_t)n - 1, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text, -1, s.data(), n);
    return s;
}

template <class T>
static void move_ref(Ref<T>& to, Ref<T>& from) {
    to.reset();
    to.p = from.p;
    from.p = nullptr;
}

// RX_D3D12_DEBUG: 1 the debug layer, 2 with GPU-based validation as well (Windows' Graphics Tools: Settings, System,
// Optional features)
static int debug_level() {
    static const int level = env_int("RX_D3D12_DEBUG", 0);
    return level;
}

static void debug_layers() {
    if (const int level = debug_level(); level > 0) {
        Ref<ID3D12Debug> d;
        if (SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(d.put())))) {
            d->EnableDebugLayer();
            Ref<ID3D12Debug1> d1;
            if (level >= 2 && SUCCEEDED(d->QueryInterface(IID_PPV_ARGS(d1.put())))) d1->SetEnableGPUBasedValidation(TRUE);
            logf("d3d12: the debug layer is on%s", level >= 2 ? ", with GPU-based validation" : "");
        } else {
            logf("d3d12: RX_D3D12_DEBUG: there is no debug layer (Windows' Graphics Tools are not installed)");
        }
    }
    // (DRED: what the GPU was doing when the device was removed, and the address of a page fault: device_ok logs them)
    Ref<ID3D12DeviceRemovedExtendedDataSettings> dred;
    if (SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(dred.put())))) {
        dred->SetAutoBreadcrumbsEnablement(D3D12_DRED_ENABLEMENT_FORCED_ON);
        dred->SetPageFaultEnablement(D3D12_DRED_ENABLEMENT_FORCED_ON);
    }
}

static void dred_report() {
    Ref<ID3D12DeviceRemovedExtendedData> d;
    if (!dev.dev || FAILED(dev.dev->QueryInterface(IID_PPV_ARGS(d.put())))) return;
    D3D12_DRED_AUTO_BREADCRUMBS_OUTPUT crumbs{};
    if (SUCCEEDED(d->GetAutoBreadcrumbsOutput(&crumbs))) {
        int n = 0;
        for (const D3D12_AUTO_BREADCRUMB_NODE* node = crumbs.pHeadAutoBreadcrumbNode; node && n < 32; node = node->pNext, n++) {
            const UINT done = node->pLastBreadcrumbValue ? *node->pLastBreadcrumbValue : 0;
            if (done >= node->BreadcrumbCount) continue;   // (finished)
            logf("d3d12: device lost: command list %d: %u of its %u operations done, the next one is operation kind %d", n,
                 done, node->BreadcrumbCount, node->pCommandHistory ? (int)node->pCommandHistory[done] : -1);
        }
    }
    D3D12_DRED_PAGE_FAULT_OUTPUT fault{};
    if (SUCCEEDED(d->GetPageFaultAllocationOutput(&fault)) && fault.PageFaultVA)
        logf("d3d12: device lost: a page fault at GPU address %#llx", (unsigned long long)fault.PageFaultVA);
}

bool device_ok(HRESULT hr, const char* what) {
    if (SUCCEEDED(hr)) return true;
    const HRESULT why = dev.dev ? dev.dev->GetDeviceRemovedReason() : S_OK;
    if (FAILED(why)) {
        if (!dev.lost.exchange(true)) {
            logf("d3d12: device lost: %s failed (%#lx): the device was removed (%#lx). Nothing more is drawn", what,
                 (unsigned long)hr, (unsigned long)why);
            dred_report();
            if (host && host->log_flush) host->log_flush();
        }
        return false;
    }
    static std::atomic<int> logged{0};
    if (logged++ < 64) logf("d3d12: %s failed (%#lx)", what, (unsigned long)hr);
    return false;
}

void debug_messages() {
    if (!dev.info) return;
    static int logged;
    const UINT64 n = dev.info->GetNumStoredMessages();
    for (UINT64 i = 0; i < n; i++) {
        SIZE_T len = 0;
        if (FAILED(dev.info->GetMessage(i, nullptr, &len)) || !len) continue;
        std::vector<uint64_t> m((len + 7) / 8);
        auto* msg = reinterpret_cast<D3D12_MESSAGE*>(m.data());
        if (FAILED(dev.info->GetMessage(i, msg, &len))) continue;
        static const char* const severity[] = {"corruption", "error", "warning", "info", "message"};
        if (logged < 1000)
            logf("d3d12: debug layer: %s %d: %s", (unsigned)msg->Severity < 5 ? severity[msg->Severity] : "?", (int)msg->ID,
                 msg->pDescription ? msg->pDescription : "");
        else if (logged == 1000)
            logf("d3d12: debug layer: the messages after the first 1000 are not logged");
        logged++;
    }
    dev.info->ClearStoredMessages();
}

bool ViewHeap::create(D3D12_DESCRIPTOR_HEAP_TYPE type, UINT n) {
    D3D12_DESCRIPTOR_HEAP_DESC d{};
    d.Type = type;
    d.NumDescriptors = n;
    if (!device_ok(dev.dev->CreateDescriptorHeap(&d, IID_PPV_ARGS(heap.put())), "CreateDescriptorHeap")) return false;
    step = dev.dev->GetDescriptorHandleIncrementSize(type);
    count = n;
    return true;
}
bool ViewHeap::alloc(D3D12_CPU_DESCRIPTOR_HANDLE* out) {
    UINT i;
    if (!free_slots.empty()) {
        i = free_slots.back();
        free_slots.pop_back();
    } else if (heap && next < count) {
        i = next++;
    } else {
        return false;
    }
    *out = cpu_start(heap.get());
    out->ptr += (SIZE_T)i * step;
    return true;
}
void ViewHeap::release(D3D12_CPU_DESCRIPTOR_HANDLE h) {
    if (!heap || !h.ptr) return;
    free_slots.push_back((UINT)((h.ptr - cpu_start(heap.get()).ptr) / step));
}

// ---- command lists: a pool, each with its own allocator, taken again once the GPU is past it ----
namespace {
struct Slot {
    Ref<ID3D12CommandAllocator> alloc;
    Ref<ID3D12GraphicsCommandList> list;
    uint64_t done_at = 0;
};
std::vector<std::unique_ptr<Slot>> slots;
Slot* open_slot;
}  // namespace

ID3D12GraphicsCommandList* cmd() {
    if (open_slot) return open_slot->list.get();
    if (dev.lost) return nullptr;
    const uint64_t done = dev.fence->GetCompletedValue();
    Slot* s = nullptr;
    for (auto& x : slots)
        if (x->done_at <= done) {
            s = x.get();
            break;
        }
    if (!s && slots.size() >= 64) {   // (all in flight: the oldest, once the GPU is past it)
        s = slots[0].get();
        for (auto& x : slots)
            if (x->done_at < s->done_at) s = x.get();
        gpu_wait(s->done_at);
    }
    if (!s) {
        auto n = std::make_unique<Slot>();
        if (!device_ok(dev.dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(n->alloc.put())),
                       "CreateCommandAllocator") ||
            !device_ok(dev.dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, n->alloc.get(), nullptr,
                                                  IID_PPV_ARGS(n->list.put())),
                       "CreateCommandList"))
            return nullptr;
        n->list->Close();
        s = n.get();
        slots.push_back(std::move(n));
    }
    if (!device_ok(s->alloc->Reset(), "ID3D12CommandAllocator::Reset") ||
        !device_ok(s->list->Reset(s->alloc.get(), nullptr), "ID3D12GraphicsCommandList::Reset"))
        return nullptr;
    open_slot = s;
    return s->list.get();
}

uint64_t cmd_flush() {
    if (Slot* s = open_slot) {
        open_slot = nullptr;
        if (device_ok(s->list->Close(), "ID3D12GraphicsCommandList::Close") && !dev.lost) {
            ID3D12CommandList* lists[] = {s->list.get()};
            dev.queue->ExecuteCommandLists(1, lists);
            if (device_ok(dev.queue->Signal(dev.fence.get(), dev.signaled + 1), "ID3D12CommandQueue::Signal")) dev.signaled++;
        }
        s->done_at = dev.signaled;
        rings_flushed(dev.signaled);
        debug_messages();
    }
    return dev.signaled;
}

void gpu_wait(uint64_t value) {
    if (!dev.fence || dev.fence->GetCompletedValue() >= value) return;
    dev.fence->SetEventOnCompletion(value, nullptr);   // (no event: blocks until then; a removed device ends it)
}

bool device_create() {
    debug_layers();
    if (FAILED(CreateDXGIFactory2(debug_level() > 0 ? DXGI_CREATE_FACTORY_DEBUG : 0, IID_PPV_ARGS(dev.factory.put()))) &&
        FAILED(CreateDXGIFactory2(0, IID_PPV_ARGS(dev.factory.put())))) {
        logf("d3d12: no DXGI factory: this back end draws nothing");
        return false;
    }
    // (the adapter: the high-performance one first, the discrete card; RX_D3D12_ADAPTER=<text>: the first whose name has it)
    const char* want = getenv("RX_D3D12_ADAPTER");
    for (UINT i = 0;; i++) {
        Ref<IDXGIAdapter1> a;
        if (dev.factory->EnumAdapterByGpuPreference(i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, IID_PPV_ARGS(a.put())) ==
            DXGI_ERROR_NOT_FOUND)
            break;
        DXGI_ADAPTER_DESC1 desc{};
        if (!a || FAILED(a->GetDesc1(&desc)) || (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) continue;
        const std::string name = narrow(desc.Description);
        if (want && *want && name.find(want) == std::string::npos) continue;
        Ref<ID3D12Device> d;
        if (FAILED(D3D12CreateDevice(a.get(), D3D_FEATURE_LEVEL_12_0, IID_PPV_ARGS(d.put())))) {
            logf("d3d12: %s makes no Direct3D 12 device of feature level 12_0", name.c_str());
            continue;
        }
        move_ref(dev.adapter, a);
        move_ref(dev.dev, d);
        dev.name = name;
        dev.vendor = desc.VendorId;
        dev.device_id = desc.DeviceId;
        LARGE_INTEGER umd{};
        if (SUCCEEDED(dev.adapter->CheckInterfaceSupport(__uuidof(IDXGIDevice), &umd))) {
            char v[64];
            snprintf(v, sizeof v, "%u.%u.%u.%u", (unsigned)HIWORD(umd.HighPart), (unsigned)LOWORD(umd.HighPart),
                     (unsigned)HIWORD(umd.LowPart), (unsigned)LOWORD(umd.LowPart));
            dev.driver = v;
        }
        break;
    }
    if (!dev.dev) {
        logf("d3d12: no adapter%s%s makes a Direct3D 12 device: this back end draws nothing", want && *want ? " named " : "",
             want && *want ? want : "");
        return false;
    }
    D3D12_COMMAND_QUEUE_DESC q{};
    q.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    if (!device_ok(dev.dev->CreateCommandQueue(&q, IID_PPV_ARGS(dev.queue.put())), "CreateCommandQueue") ||
        !device_ok(dev.dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(dev.fence.put())), "CreateFence") ||
        !rtv_heap.create(D3D12_DESCRIPTOR_HEAP_TYPE_RTV, 4096) || !dsv_heap.create(D3D12_DESCRIPTOR_HEAP_TYPE_DSV, 1024))
        return false;
    {
        Ref<IDXGIFactory5> f5;
        BOOL allow = FALSE;
        if (SUCCEEDED(dev.factory->QueryInterface(IID_PPV_ARGS(f5.put()))) &&
            SUCCEEDED(f5->CheckFeatureSupport(DXGI_FEATURE_PRESENT_ALLOW_TEARING, &allow, sizeof allow)))
            dev.tearing = allow != FALSE;
    }
    if (debug_level() > 0 && SUCCEEDED(dev.dev->QueryInterface(IID_PPV_ARGS(dev.info.put())))) {
        D3D12_MESSAGE_SEVERITY deny[] = {D3D12_MESSAGE_SEVERITY_INFO, D3D12_MESSAGE_SEVERITY_MESSAGE};
        // (989: CheckFeatureSupport is superseded by CheckFeatureSupport1, which takes an Agility SDK version: this back end
        // runs on the OS's runtime, so the capabilities it reports are the ones it has. 820, 821: a clear to another value
        // than the target's optimized clear value, which the game does at most clears: a hint about speed, over 1000 in the
        // first two minutes)
        D3D12_MESSAGE_ID ids[] = {D3D12_MESSAGE_ID_DEPRECATED_API, D3D12_MESSAGE_ID_CLEARRENDERTARGETVIEW_MISMATCHINGCLEARVALUE,
                                  D3D12_MESSAGE_ID_CLEARDEPTHSTENCILVIEW_MISMATCHINGCLEARVALUE};
        D3D12_INFO_QUEUE_FILTER filter{};
        filter.DenyList.NumSeverities = 2;
        filter.DenyList.pSeverityList = deny;
        filter.DenyList.NumIDs = 3;
        filter.DenyList.pIDList = ids;
        dev.info->PushStorageFilter(&filter);
    }
    // (what the later milestones need: the shader model, binding tier, wave sizes, mesh shaders, enhanced barriers)
    D3D12_FEATURE_DATA_SHADER_MODEL sm{(D3D_SHADER_MODEL)0x69};
    while (FAILED(dev.dev->CheckFeatureSupport(D3D12_FEATURE_SHADER_MODEL, &sm, sizeof sm)) && sm.HighestShaderModel > 0x60)
        sm.HighestShaderModel = (D3D_SHADER_MODEL)(sm.HighestShaderModel - 1);
    D3D12_FEATURE_DATA_D3D12_OPTIONS o0{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS1 o1{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS7 o7{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS12 o12{};
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS, &o0, sizeof o0);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS1, &o1, sizeof o1);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS7, &o7, sizeof o7);
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS12, &o12, sizeof o12);
    D3D12_FEATURE_DATA_D3D12_OPTIONS4 o4{};
    dev.dev->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS4, &o4, sizeof o4);
    dev.caps.shader_model_minor = (uint32_t)sm.HighestShaderModel & 15;
    dev.caps.binding_tier = (int)o0.ResourceBindingTier;
    dev.caps.fp64 = o0.DoublePrecisionFloatShaderOps != FALSE;
    dev.caps.fp16 = o4.Native16BitShaderOpsSupported != FALSE;
    dev.caps.int64 = o1.Int64ShaderOps != FALSE;
    // (64-bit atomics on raw buffers, the storage buffers': shader model 6.6 has them wherever it has 64-bit integers)
    dev.caps.int64_atomics = dev.caps.int64 && dev.caps.shader_model_minor >= 6;
    dev.caps.vp_rt_index_any = o0.VPAndRTArrayIndexFromAnyShaderFeedingRasterizerSupportedWithoutGSEmulation != FALSE;
    dev.caps.wave_min = o1.WaveLaneCountMin;
    dev.caps.wave_max = o1.WaveLaneCountMax;
    logf("d3d12: shaders: fp64 %d, fp16 %d, int64 %d, int64 atomics %d, viewport and layer index from any stage %d",
         dev.caps.fp64, dev.caps.fp16, dev.caps.int64, dev.caps.int64_atomics, dev.caps.vp_rt_index_any);
    logf("d3d12: %s (vendor %#x, device %#x), driver %s: shader model %d.%d, binding tier %d, waves of %u to %u lanes, mesh "
         "shader tier %d, enhanced barriers %s, tearing %s",
         dev.name.c_str(), dev.vendor, dev.device_id, dev.driver.empty() ? "?" : dev.driver.c_str(), sm.HighestShaderModel >> 4,
         sm.HighestShaderModel & 15, (int)o0.ResourceBindingTier, o1.WaveLaneCountMin, o1.WaveLaneCountMax,
         (int)o7.MeshShaderTier, o12.EnhancedBarriersSupported ? "yes" : "no", dev.tearing ? "yes" : "no");
    logf("report: gpu %s, Direct3D 12 driver %s", dev.name.c_str(), dev.driver.empty() ? "?" : dev.driver.c_str());
    return true;
}

}  // namespace d3d
