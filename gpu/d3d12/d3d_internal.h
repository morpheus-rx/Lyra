// (longshot) The Direct3D 12 back end (longshot_d3d12.dll): what its files share. The plan is docs/d3d12.md. The seam is
// gpu/vk/vk_api.h, the table the Vulkan back end fills too: host/rx_backend.c loads this DLL in its place with RX_D3D12=1.
//
// The first milestone (docs/d3d12.md, section 10, M1): a device, the swapchain, the op stream's CPU-visible operations, clears and
// presents. Nothing is drawn yet: the game boots on what the CPU can see, and the window shows the presented texture's clears.
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <d3d12.h>   // (third_party/directx-headers: gpu/d3d12/build.py puts it before llvm-mingw's)
#include <dxgi1_6.h>
#include <dxguids/dxguids.h>   // (the D3D12 interfaces' IDs for MinGW's __uuidof)

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "../vk/vk_api.h"

namespace d3d {

extern const MkwVkHost* host;

// (MinGW: Microsoft's headers declare a method that returns a struct with the result's address as its parameter, as the
// Windows ABI passes it, where MSVC's return the struct)
inline D3D12_CPU_DESCRIPTOR_HANDLE cpu_start(ID3D12DescriptorHeap* h) {
#if defined(_MSC_VER) || !defined(_WIN32)
    return h->GetCPUDescriptorHandleForHeapStart();
#else
    D3D12_CPU_DESCRIPTOR_HANDLE r;
    return *h->GetCPUDescriptorHandleForHeapStart(&r);
#endif
}
inline D3D12_GPU_DESCRIPTOR_HANDLE gpu_start(ID3D12DescriptorHeap* h) {
#if defined(_MSC_VER) || !defined(_WIN32)
    return h->GetGPUDescriptorHandleForHeapStart();
#else
    D3D12_GPU_DESCRIPTOR_HANDLE r;
    return *h->GetGPUDescriptorHandleForHeapStart(&r);
#endif
}
inline D3D12_RESOURCE_DESC desc_of(ID3D12Resource* res) {
#if defined(_MSC_VER) || !defined(_WIN32)
    return res->GetDesc();
#else
    D3D12_RESOURCE_DESC r;
    return *res->GetDesc(&r);
#endif
}

void logf(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
bool env_on(const char* name);           // set, and not "0"
int env_int(const char* name, int otherwise);
std::string narrow(const wchar_t* text);  // UTF-16 to UTF-8
std::wstring widen(const char* text);     // UTF-8 to UTF-16

// A COM reference: released when it goes
template <class T>
struct Ref {
    T* p = nullptr;
    Ref() = default;
    Ref(const Ref&) = delete;
    Ref& operator=(const Ref&) = delete;
    ~Ref() { reset(); }
    void reset() {
        if (p) p->Release(), p = nullptr;
    }
    T** put() {
        reset();
        return &p;
    }
    void** put_void() { return reinterpret_cast<void**>(put()); }
    T* operator->() const { return p; }
    T* get() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};

// ---- d3d_device.cpp: the adapter, the device, its queue and command lists. Everything but gpu_wait and the fields marked
//      otherwise is used under the replay lock (d3d_replay.cpp) ----
struct Device {
    Ref<IDXGIFactory6> factory;
    Ref<IDXGIAdapter1> adapter;
    Ref<ID3D12Device> dev;
    Ref<ID3D12CommandQueue> queue;
    Ref<ID3D12Fence> fence;      // the queue's timeline: each execution signals the next value
    Ref<ID3D12InfoQueue> info;   // (RX_D3D12_DEBUG) the debug layer's messages
    uint64_t signaled = 0;       // the last value signaled on the queue
    std::string name;            // the adapter's name, UTF-8
    std::string driver;          // the user-mode driver's version, a.b.c.d
    uint32_t vendor = 0, device_id = 0;
    bool tearing = false;               // DXGI_FEATURE_PRESENT_ALLOW_TEARING
    std::atomic<bool> lost{false};      // (any thread) the device was removed: nothing more goes to the GPU
};
extern Device dev;
bool device_create();                   // (mkwvk_init) false when there is no usable D3D12 device
ID3D12GraphicsCommandList* cmd();       // the open command list (one is opened when none is); null once the device is lost
uint64_t cmd_flush();                   // the open list executed, if any: the timeline value that ends all work so far
void gpu_wait(uint64_t value);          // (any thread) until the GPU passed value
bool device_ok(HRESULT hr, const char* what);   // false and logged on a failure; a removed device says why (DRED)
void debug_messages();                  // (RX_D3D12_DEBUG) the debug layer's new messages into the log

// Render target and depth views, in CPU-only descriptor heaps
struct ViewHeap {
    Ref<ID3D12DescriptorHeap> heap;
    UINT step = 0, count = 0, next = 0;
    std::vector<UINT> free_slots;
    bool create(D3D12_DESCRIPTOR_HEAP_TYPE type, UINT n);
    bool alloc(D3D12_CPU_DESCRIPTOR_HANDLE* out);
    void release(D3D12_CPU_DESCRIPTOR_HANDLE h);
};
extern ViewHeap rtv_heap, dsv_heap;

// ---- d3d_texture.cpp: render targets (clears and presents: M1), and the CPU's texel copies ----
struct Target {
    uint64_t gpu = 0;
    nvn_texdesc d{};
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool depth = false, stencil = false;
    Ref<ID3D12Resource> res;
    D3D12_RESOURCE_STATES state = D3D12_RESOURCE_STATE_COMMON;
    D3D12_CPU_DESCRIPTOR_HANDLE view{};   // RTV or DSV of the whole first level
    uint64_t used = 0;                    // a use count: the newest at an address is the one a present takes
};
DXGI_FORMAT dxgi_format(int nvn_format, bool* depth, bool* stencil);
Target* target_for(const nvn_tex* t);   // the render target for a texture, made (cleared to 0) on first use; null: none
void target_state(Target* t, D3D12_RESOURCE_STATES to);   // a transition barrier on the open list
size_t target_count();
uint32_t format_bytes(DXGI_FORMAT f);   // bytes per pixel of the formats a present or a shot copies; 0 others
void texels(const nvn_tex* t, unsigned level, unsigned layer0, const NVNcopyRegion* r, uint8_t* data, uint64_t row,
            uint64_t img, bool write);

// ---- d3d_replay.cpp: the op stream, the fences, the queues' waits ----
extern std::mutex replay_mu;   // submits, presents and CPU signals, one at a time (the Vulkan back end's sync_order_mu)
void replay_start();           // its threads (start)
uint64_t push_value();         // (replay_mu) the next fence value: one a submit, one a present
// (replay_mu) work for the timeline at value, which the GPU ends at gpu: after runs once the GPU got there and everything
// before value retired, then value counts as replayed
void retire_add(uint64_t value, uint64_t gpu, std::function<void()> after);
void force_parked();           // (replay_mu) a queue stopped at a wait goes on past it (a present, a long wait)
void present_anchor();         // (replay_mu) the counters' timestamps are scaled from this present on
int64_t draws_skipped();
int64_t draws_recorded();   // (draws seen in the op stream, drawn or not: frame_info)

void submit(const uint64_t* handles, int n, uint64_t queue);
uint64_t fence_now();
uint64_t fence_of(uint64_t queue);
uint64_t pushed_now();
uint64_t replayed_now();
int wait_for(uint64_t fence, uint64_t timeout_ns);
void finish();
void event_signal(uint64_t gpu, uint32_t value);

// ---- d3d_present.cpp: the swapchain, the window, shots ----
bool present_start(void* hwnd);
void present_resize(int width, int height);
void present(const nvn_tex* t, const int crop[4]);
void frame_info(int64_t* presents, int64_t* draws, int* width, int* height);
int shot(const char* path, int64_t after, void (*done)(void* ctx, int64_t present, int ok), void* ctx);

}  // namespace d3d
