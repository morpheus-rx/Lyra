"""The Direct3D 12 back end's memo of what a command list holds (gpu/d3d12/d3d_recorder.cpp ListMemo, RX_D3D12_MEMOS & 32;
docs/d3d12.md section 4.3): the recorder's proxy leaves out a call that sets a graphics root's constants or descriptor table,
vertex buffers or the index buffer to what its list holds already. A scene's draws set the same again and again (the same
root constants, most of their tables, the same buffers), and each such call costs the replay a packet and the driver a call.

The proxy's methods (gpu/d3d12/recorder_proxy.py makes them) are cut out of the source with the memo and run on a stand-in
for the real list that keeps what it is given as Direct3D 12 keeps it: a binding set, or undefined after another root
signature (the root arguments), other descriptor heaps (the tables), ClearState or Reset (all of it). The calls are made
with the recorder off, as rec::Pack makes them then (at once). It checks, with bit 32 of RX_D3D12_MEMOS on, off, and
flipped within lists (the switch is read each list, the memo keeps track all the same):
  - a scene's draw made twice: the second's 13 calls (2 root constants, 8 tables, 2 vertex buffer calls, the index buffer)
    are left out; after SetDescriptorHeaps the tables are made again, after SetGraphicsRootSignature the root arguments,
    after ExecuteIndirect, in the next list (cmd resets it past the proxy) and after cmd_direct (another recorder uses the
    list itself) all of them; with the bit off none is left out;
  - 200,000 random calls in each mode (draws of three root signatures' layouts, parts of a root's constants, several vertex
    buffers in a call, emptied slots and index buffer, compute calls on the same root indices, root views, bundles and
    command signatures setting any of it, ClearState, Close and Reset made at once): after every call the list holds all
    that the replay set, and a call is left out exactly when the bit is on and what it sets is what the list holds as far
    as the proxy could see it (forgotten at the points above, and at every call the proxy makes at once).
Broken variants (each forgetting point dropped, the constants compared at the root's start, the vertex buffers by their
first view, the index buffer without its format, the emptied slots kept, the bit not read, no track kept while it is off,
recorder_memo_forget forgetting the tables alone) must fail.
And read from the sources: cmd() forgets the memo after the reset it packs for the list itself and before it hands out the
proxy, cmd_direct() before it hands out the list itself; every method the proxy makes at once forgets first; list_switches
keeps bit 32 (RX_D3D12_MEMOS 63 unless set).

    python -I -B tests/test_d3d12_list_memo.py [--cxx clang++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
SOURCE = D3D12 / "d3d_recorder.cpp"
DEVICE = D3D12 / "d3d_device.cpp"
DRAW = D3D12 / "d3d_draw.cpp"
BEGIN = "    // ---- made from the headers (gpu/d3d12/recorder_proxy.py) ----\n"
END = "    // ---- end of the made part ----\n"

# (the proxy's methods the harness calls: their return types and names)
METHODS = [("HRESULT", "Close"), ("HRESULT", "Reset"), ("void", "ClearState"), ("void", "DrawInstanced"),
           ("void", "DrawIndexedInstanced"), ("void", "ExecuteBundle"), ("void", "SetDescriptorHeaps"),
           ("void", "SetComputeRootSignature"), ("void", "SetGraphicsRootSignature"),
           ("void", "SetComputeRootDescriptorTable"), ("void", "SetGraphicsRootDescriptorTable"),
           ("void", "SetGraphicsRoot32BitConstant"), ("void", "SetComputeRoot32BitConstants"),
           ("void", "SetGraphicsRoot32BitConstants"), ("void", "SetGraphicsRootConstantBufferView"),
           ("void", "SetGraphicsRootShaderResourceView"), ("void", "SetGraphicsRootUnorderedAccessView"),
           ("void", "IASetIndexBuffer"), ("void", "IASetVertexBuffers"), ("void", "ExecuteIndirect")]

PROGRAM = r"""
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>

// ---- stand-ins for the D3D12 headers' types the cut methods use ----
typedef unsigned int UINT;
typedef int INT;
typedef unsigned long long UINT64;
typedef long HRESULT;
typedef UINT64 D3D12_GPU_VIRTUAL_ADDRESS;
typedef int DXGI_FORMAT;
#define STDMETHODCALLTYPE
#define D3D12_IA_VERTEX_INPUT_RESOURCE_SLOT_COUNT 32
struct D3D12_GPU_DESCRIPTOR_HANDLE { UINT64 ptr; };
struct D3D12_VERTEX_BUFFER_VIEW { D3D12_GPU_VIRTUAL_ADDRESS BufferLocation; UINT SizeInBytes; UINT StrideInBytes; };
struct D3D12_INDEX_BUFFER_VIEW { D3D12_GPU_VIRTUAL_ADDRESS BufferLocation; UINT SizeInBytes; DXGI_FORMAT Format; };
struct ID3D12RootSignature { int id; };
struct ID3D12DescriptorHeap { int id; };
struct ID3D12PipelineState { int id; };
struct ID3D12CommandAllocator { int id; };
struct ID3D12CommandSignature { int id; };
struct ID3D12Resource { int id; };
struct ID3D12GraphicsCommandList {};   // (the proxy's base, as recorder_memo_forget takes it; ExecuteBundle's bundle)

constexpr UINT kRoots = 64, kWords = 64, kSlots = 32;   // (a root signature's most parameters and words; the input slots)

/// What a list holds, as Direct3D 12 keeps it: each binding set (to its value) or undefined
struct Held {
    const ID3D12RootSignature* groot = nullptr;
    const ID3D12RootSignature* croot = nullptr;
    const ID3D12DescriptorHeap* heaps[2]{};
    uint64_t gwords_set[kRoots]{}, cwords_set[kRoots]{};   // (a bit a word)
    uint32_t gwords[kRoots][kWords]{}, cwords[kRoots][kWords]{};
    uint64_t gtables_set = 0, ctables_set = 0, gviews_set = 0;
    UINT64 gtables[kRoots]{}, ctables[kRoots]{}, gviews[kRoots]{};
    uint32_t slots_set = 0;
    D3D12_VERTEX_BUFFER_VIEW slots[kSlots]{};
    bool index_set = false;
    D3D12_INDEX_BUFFER_VIEW index{};

    void reset() { *this = Held{}; }
    void graphics_root(const ID3D12RootSignature* r) {   // (its arguments undefined until set)
        groot = r;
        std::memset(gwords_set, 0, sizeof gwords_set);
        gtables_set = gviews_set = 0;
    }
    void compute_root(const ID3D12RootSignature* r) {
        croot = r;
        std::memset(cwords_set, 0, sizeof cwords_set);
        ctables_set = 0;
    }
    void set_heaps(UINT n, ID3D12DescriptorHeap* const* h) {   // (the tables set before: undefined)
        heaps[0] = n > 0 ? h[0] : nullptr;
        heaps[1] = n > 1 ? h[1] : nullptr;
        gtables_set = ctables_set = 0;
    }
    static void words_in(uint64_t* set, uint32_t (*w)[kWords], UINT root, UINT n, const void* src, UINT at) {
        for (UINT i = 0; i < n; i++) {
            std::memcpy(&w[root][at + i], static_cast<const uint8_t*>(src) + 4 * i, 4);
            set[root] |= 1ull << (at + i);
        }
    }
    void gconstants(UINT root, UINT n, const void* src, UINT at) { words_in(gwords_set, gwords, root, n, src, at); }
    void cconstants(UINT root, UINT n, const void* src, UINT at) { words_in(cwords_set, cwords, root, n, src, at); }
    void gtable(UINT root, UINT64 h) { gtables[root] = h, gtables_set |= 1ull << root; }
    void ctable(UINT root, UINT64 h) { ctables[root] = h, ctables_set |= 1ull << root; }
    void gview(UINT root, UINT64 a) { gviews[root] = a, gviews_set |= 1ull << root; }
    void vertex_buffers(UINT first, UINT n, const D3D12_VERTEX_BUFFER_VIEW* v) {
        for (UINT i = 0; i < n; i++) {
            slots[first + i] = v ? v[i] : D3D12_VERTEX_BUFFER_VIEW{};
            slots_set |= 1u << (first + i);
        }
    }
    void index_buffer(const D3D12_INDEX_BUFFER_VIEW* v) {
        index = v ? *v : D3D12_INDEX_BUFFER_VIEW{};
        index_set = true;
    }
};

bool same(const D3D12_VERTEX_BUFFER_VIEW& a, const D3D12_VERTEX_BUFFER_VIEW& b) {
    return a.BufferLocation == b.BufferLocation && a.SizeInBytes == b.SizeInBytes && a.StrideInBytes == b.StrideInBytes;
}
bool same(const D3D12_INDEX_BUFFER_VIEW& a, const D3D12_INDEX_BUFFER_VIEW& b) {
    return a.BufferLocation == b.BufferLocation && a.SizeInBytes == b.SizeInBytes && a.Format == b.Format;
}

/// Whether has holds all that want set, as want set it (the first difference in why)
bool covers(const Held& want, const Held& has, std::string& why) {
    char b[160];
    if (want.groot != has.groot || want.croot != has.croot) return why = "another root signature", false;
    if (want.heaps[0] != has.heaps[0] || want.heaps[1] != has.heaps[1]) return why = "other descriptor heaps", false;
    for (UINT r = 0; r < kRoots; r++) {
        for (int c = 0; c < 2; c++) {
            const uint64_t ws = c ? want.cwords_set[r] : want.gwords_set[r], hs = c ? has.cwords_set[r] : has.gwords_set[r];
            for (uint64_t m = ws; m; m &= m - 1) {
                const int k = __builtin_ctzll(m);
                const uint32_t wv = c ? want.cwords[r][k] : want.gwords[r][k], hv = c ? has.cwords[r][k] : has.gwords[r][k];
                if (!(hs >> k & 1) || wv != hv) {
                    snprintf(b, sizeof b, "%s root %u's constant %d %s", c ? "the compute" : "the graphics", r, k,
                             hs >> k & 1 ? "has another value" : "is undefined");
                    return why = b, false;
                }
            }
        }
        const struct { uint64_t ws, hs; const UINT64 *wv, *hv; const char* what; } t[3] = {
            {want.gtables_set, has.gtables_set, want.gtables, has.gtables, "the graphics table"},
            {want.ctables_set, has.ctables_set, want.ctables, has.ctables, "the compute table"},
            {want.gviews_set, has.gviews_set, want.gviews, has.gviews, "the graphics root view"}};
        for (const auto& x : t)
            if ((x.ws >> r & 1) && (!(x.hs >> r & 1) || x.wv[r] != x.hv[r])) {
                snprintf(b, sizeof b, "%s at root %u %s", x.what, r, x.hs >> r & 1 ? "is another" : "is undefined");
                return why = b, false;
            }
    }
    for (UINT s = 0; s < kSlots; s++)
        if ((want.slots_set >> s & 1) && (!(has.slots_set >> s & 1) || !same(want.slots[s], has.slots[s]))) {
            snprintf(b, sizeof b, "vertex buffer slot %u %s", s, has.slots_set >> s & 1 ? "holds another view" : "is undefined");
            return why = b, false;
        }
    if (want.index_set && (!has.index_set || !same(want.index, has.index)))
        return why = has.index_set ? "the index buffer is another" : "the index buffer is undefined", false;
    return true;
}

/// What a bundle or a command signature's arguments set (ExecuteBundle, ExecuteIndirect): the harness's, the same on the
/// list and in what the replay set
struct Effect {
    bool words = false, table = false, slot = false, ib = false;
    UINT words_root = 0, words_n = 0, table_root = 0, slot_at = 0;
    uint32_t w[kWords]{};
    UINT64 table_h = 0;
    D3D12_VERTEX_BUFFER_VIEW slot_v{};
    D3D12_INDEX_BUFFER_VIEW ib_v{};
    void apply(Held& h) const {
        if (words) h.gconstants(words_root, words_n, w, 0);
        if (table) h.gtable(table_root, table_h);
        if (slot) h.vertex_buffers(slot_at, 1, &slot_v);
        if (ib) h.index_buffer(&ib_v);
    }
};

/// The real list: what reaches it, kept as Direct3D 12 keeps it
struct ID3D12GraphicsCommandList6 : ID3D12GraphicsCommandList {
    Held held;
    long calls = 0;
    Effect effect;   // (what its next ExecuteBundle or ExecuteIndirect sets)
    HRESULT Close() { return calls++, 0; }
    HRESULT Reset(ID3D12CommandAllocator*, ID3D12PipelineState*) { return calls++, held.reset(), 0; }
    void ClearState(ID3D12PipelineState*) { calls++, held.reset(); }
    void DrawInstanced(UINT, UINT, UINT, UINT) { calls++; }
    void DrawIndexedInstanced(UINT, UINT, UINT, INT, UINT) { calls++; }
    void ExecuteBundle(ID3D12GraphicsCommandList*) { calls++, effect.apply(held); }
    void SetDescriptorHeaps(UINT n, ID3D12DescriptorHeap* const* h) { calls++, held.set_heaps(n, h); }
    void SetComputeRootSignature(ID3D12RootSignature* r) { calls++, held.compute_root(r); }
    void SetGraphicsRootSignature(ID3D12RootSignature* r) { calls++, held.graphics_root(r); }
    void SetComputeRootDescriptorTable(UINT root, D3D12_GPU_DESCRIPTOR_HANDLE h) { calls++, held.ctable(root, h.ptr); }
    void SetGraphicsRootDescriptorTable(UINT root, D3D12_GPU_DESCRIPTOR_HANDLE h) { calls++, held.gtable(root, h.ptr); }
    void SetGraphicsRoot32BitConstant(UINT root, UINT v, UINT at) { calls++, held.gconstants(root, 1, &v, at); }
    void SetComputeRoot32BitConstants(UINT root, UINT n, const void* s, UINT at) { calls++, held.cconstants(root, n, s, at); }
    void SetGraphicsRoot32BitConstants(UINT root, UINT n, const void* s, UINT at) { calls++, held.gconstants(root, n, s, at); }
    void SetGraphicsRootConstantBufferView(UINT root, UINT64 a) { calls++, held.gview(root, a); }
    void SetGraphicsRootShaderResourceView(UINT root, UINT64 a) { calls++, held.gview(root, a); }
    void SetGraphicsRootUnorderedAccessView(UINT root, UINT64 a) { calls++, held.gview(root, a); }
    void IASetIndexBuffer(const D3D12_INDEX_BUFFER_VIEW* v) { calls++, held.index_buffer(v); }
    void IASetVertexBuffers(UINT first, UINT n, const D3D12_VERTEX_BUFFER_VIEW* v) { calls++, held.vertex_buffers(first, n, v); }
    void ExecuteIndirect(ID3D12CommandSignature*, UINT, ID3D12Resource*, UINT64, ID3D12Resource*, UINT64) {
        calls++, effect.apply(held);
    }
};

namespace d3d {
std::atomic<int> memos_now{63};   // (d3d_draw.cpp's RX_D3D12_MEMOS, as list_switches sets it: the harness sets it)
namespace rec {
/// (rec::Pack with the recorder off: the arrays not copied, the call made at once)
class Pack {
public:
    explicit Pack(size_t) {}
    template <class T>
    const T* put(const T* src, size_t) { return src; }
    template <class F>
    void call(const F& f) { f(); }
};
}  // namespace rec
namespace {
void at_once(const char*) {}   // (the recorder settled first: nothing is packed here)

@memo@

class ListProxy final : public ID3D12GraphicsCommandList {
public:
    explicit ListProxy(ID3D12GraphicsCommandList6* r) : real(r) {}
@members@
@methods@
@private@
};
}  // namespace

@forget@
}  // namespace d3d

using namespace d3d;

// ---------------------------------------------------------------- the replay's calls

ID3D12RootSignature sig_g{1}, sig_m{2}, sig_x{3}, sig_c{4};
ID3D12DescriptorHeap heap_a{1}, samp_a{2}, heap_b{3}, samp_b{4};
ID3D12CommandAllocator alloc{1};
ID3D12CommandSignature draw_sig{1};
ID3D12Resource args{1};
ID3D12GraphicsCommandList bundle_list;

/// A graphics root signature's parameters (the calls are valid for the root signature set)
struct Layout {
    ID3D12RootSignature* sig = nullptr;
    UINT words[kRoots]{};   // (a root of constants: its words)
    uint64_t tables = 0;    // (a bit a descriptor table)
    uint64_t views = 0;     // (a bit a root view)
};
Layout lay_g, lay_m, lay_x;   // (the draws': push block, runtime words, 2 stages' tables and 3 root views; the mesh draws':
                              // 3 stages' tables; 40 tables and two roots of constants past them)

uint32_t pool_word(UINT n, unsigned k, UINT i) { return 0x1000u * (k + 1) + 0x100u * n + i; }
UINT64 table_value(UINT root, unsigned k) { return 0x100000ull + root * 0x40ull + k * 8ull; }
D3D12_VERTEX_BUFFER_VIEW vb_value(UINT slot, unsigned k) {   // (each differs from the first in one field)
    D3D12_VERTEX_BUFFER_VIEW v{0x200000ull + slot * 0x1000ull, 4096, 16};
    if (k == 1) v.BufferLocation += 0x100;
    if (k == 2) v.SizeInBytes = 2048;
    if (k == 3) v.StrideInBytes = 32;
    return v;
}
D3D12_INDEX_BUFFER_VIEW ib_value(unsigned k) {
    D3D12_INDEX_BUFFER_VIEW v{0x300000ull, 6000, 57};   // (57: DXGI_FORMAT_R16_UINT)
    if (k == 1) v.BufferLocation += 0x200;
    if (k == 2) v.SizeInBytes = 3000;
    if (k == 3) v.Format = 42;   // (DXGI_FORMAT_R32_UINT)
    return v;
}

int failures = 0;
void fail(const char* mode, long step, const std::string& what) {
    if (++failures <= 8) std::printf("FAIL %s, call %ld: %s\n", mode, step, what.c_str());
}

struct Run {
    const char* mode;
    std::mt19937 rng;
    ID3D12GraphicsCommandList6 list;
    ListProxy proxy{&list};
    Held want;    // what the replay set, as Direct3D 12 keeps it
    Held known;   // what the memo may know the list holds: want, forgotten where the list may hold something else
    const Layout* g = nullptr;   // (the graphics root signature the replay set: its layout)
    bool heaps = false, compute = false;
    unsigned kpush = 0, krt = 0, kslot[kSlots]{}, kib = 0, ktab[kRoots]{};   // (the pools' values the scene took last)
    long step = 0, asked = 0, held_n = 0, left = 0, emptied = 0;

    Run(const char* m, unsigned seed) : mode(m), rng(seed) {}
    unsigned pick(unsigned n) { return (unsigned)(rng() % n); }
    bool chance(unsigned percent) { return pick(100) < percent; }
    unsigned again(unsigned last, unsigned n) { return chance(75) ? last : pick(n); }

    void check() {
        std::string why;
        if (!covers(want, list.held, why)) fail(mode, step, "the list does not hold what the replay set: " + why);
    }
    /// A call the memo is asked about, made through the proxy: left out exactly when the bit is on and what it sets is held
    template <class Call>
    void ask(bool held, Call&& call, const char* what) {
        const bool on = memos_now.load() & 32;
        const long before = list.calls;
        call();
        const bool reached = list.calls != before;
        asked++, held_n += held, left += !reached;
        if (reached && on && held) fail(mode, step, std::string(what) + ": made, though the list holds what it sets");
        if (!reached && !(on && held))
            fail(mode, step, std::string(what) + (on ? ": left out, though the list may hold something else" : ": left out, bit 32 off"));
    }
    void made(const char* what, long before) {   // (a call the memo leaves alone)
        if (list.calls == before) fail(mode, step, std::string(what) + ": left out");
    }

    void constants(UINT root, UINT n, const uint32_t* v, UINT at, bool single) {
        bool held = true;
        for (UINT i = 0; i < n; i++)
            held = held && (known.gwords_set[root] >> (at + i) & 1) && known.gwords[root][at + i] == v[i];
        ask(held, [&] {
            if (single) proxy.SetGraphicsRoot32BitConstant(root, v[0], at);
            else proxy.SetGraphicsRoot32BitConstants(root, n, v, at);
        }, single ? "SetGraphicsRoot32BitConstant" : "SetGraphicsRoot32BitConstants");
        want.gconstants(root, n, v, at);
        known.gconstants(root, n, v, at);
    }
    void table(UINT root, UINT64 h) {
        const bool held = (known.gtables_set >> root & 1) && known.gtables[root] == h;
        ask(held, [&] { proxy.SetGraphicsRootDescriptorTable(root, D3D12_GPU_DESCRIPTOR_HANDLE{h}); }, "SetGraphicsRootDescriptorTable");
        want.gtable(root, h);
        known.gtable(root, h);
    }
    void vertex_buffers(UINT first, UINT n, const D3D12_VERTEX_BUFFER_VIEW* v) {
        bool held = v != nullptr;
        for (UINT i = 0; held && i < n; i++) held = (known.slots_set >> (first + i) & 1) && same(known.slots[first + i], v[i]);
        ask(held, [&] { proxy.IASetVertexBuffers(first, n, v); }, v ? "IASetVertexBuffers" : "IASetVertexBuffers (slots emptied)");
        emptied += !v;
        want.vertex_buffers(first, n, v);
        if (v) known.vertex_buffers(first, n, v);
        else
            for (UINT i = 0; i < n; i++) known.slots_set &= ~(1u << (first + i));   // (emptied slots: not kept)
    }
    void index_buffer(const D3D12_INDEX_BUFFER_VIEW* v) {
        const bool held = v && known.index_set && same(known.index, *v);
        ask(held, [&] { proxy.IASetIndexBuffer(v); }, v ? "IASetIndexBuffer" : "IASetIndexBuffer (emptied)");
        emptied += !v;
        want.index_buffer(v);
        if (v) known.index_buffer(v);
        else known.index_set = false;
    }

    void root_signature(const Layout& l) {   // (the memo forgets the root arguments)
        const long before = list.calls;
        proxy.SetGraphicsRootSignature(l.sig);
        made("SetGraphicsRootSignature", before);
        want.graphics_root(l.sig);
        known.graphics_root(l.sig);
        g = &l;
    }
    void descriptor_heaps(bool b) {   // (the memo forgets the tables)
        ID3D12DescriptorHeap* h[2] = {b ? &heap_b : &heap_a, b ? &samp_b : &samp_a};
        const long before = list.calls;
        proxy.SetDescriptorHeaps(2, h);
        made("SetDescriptorHeaps", before);
        want.set_heaps(2, h);
        known.set_heaps(2, h);
        heaps = true;
    }
    void lost() { g = nullptr, heaps = compute = false; }   // (the replay sets its root signatures and heaps again)
    void open() {   // (cmd: the list reset in a packet on the list itself, past the proxy; the proxy's memo forgotten)
        list.held.reset();
        want.reset();
        known.reset();
        recorder_memo_forget(&proxy);
        lost();
    }
    void direct() {   // (cmd_direct: the memo forgotten and the list handed out itself; another recorder sets its own)
        recorder_memo_forget(&proxy);
        ID3D12DescriptorHeap* h[2] = {&heap_b, &samp_b};
        const uint32_t w[4] = {pool_word(24, pick(3), 0), 1, 2, 3};
        const D3D12_VERTEX_BUFFER_VIEW v = vb_value(0, pick(4));
        const D3D12_INDEX_BUFFER_VIEW ib = ib_value(pick(4));
        const UINT64 t = table_value(2, pick(3));
        for (Held* x : {&list.held, &want}) {
            x->compute_root(&sig_c);
            x->set_heaps(2, h);
            x->graphics_root(&sig_g);
            x->gconstants(0, 4, w, 0);
            x->gtable(2, t);
            x->vertex_buffers(0, 1, &v);
            x->index_buffer(&ib);
        }
        known.reset();
        lost();
    }
    void close_reset() {   // (made at once by the proxy: the real list used past it)
        const long before = list.calls;
        proxy.Close();
        proxy.Reset(&alloc, nullptr);
        if (list.calls != before + 2) fail(mode, step, "Close and Reset: not both made");
        want.reset();
        known.reset();
        lost();
    }
    void clear_state() {
        const long before = list.calls;
        proxy.ClearState(nullptr);
        made("ClearState", before);
        want.reset();
        known.reset();
        lost();
    }
    UINT root_in(uint64_t bits) {   // (one of these roots, at random)
        UINT n = 0, roots[kRoots];
        for (uint64_t m = bits; m; m &= m - 1) roots[n++] = (UINT)__builtin_ctzll(m);
        return roots[pick(n)];
    }
    uint64_t constant_roots() const {
        uint64_t bits = 0;
        for (UINT r = 0; g && r < kRoots; r++)
            if (g->words[r]) bits |= 1ull << r;
        return bits;
    }
    void indirect(bool bundle, bool empty) {   // (a bundle or a command signature may set any of it: the memo forgets all)
        Effect e;
        if (!empty && g && chance(60)) {
            e.words = true, e.words_root = root_in(constant_roots()), e.words_n = g->words[e.words_root];
            for (UINT i = 0; i < e.words_n; i++) e.w[i] = pool_word(e.words_n, pick(3), i);
        }
        if (!empty && g && heaps && g->tables && chance(40))
            e.table = true, e.table_root = root_in(g->tables), e.table_h = table_value(e.table_root, pick(3));
        if (!empty && chance(50)) e.slot = true, e.slot_at = pick(3), e.slot_v = vb_value(e.slot_at, pick(4));
        if (!empty && chance(50)) e.ib = true, e.ib_v = ib_value(pick(4));
        list.effect = e;
        const long before = list.calls;
        if (bundle) proxy.ExecuteBundle(&bundle_list);
        else proxy.ExecuteIndirect(&draw_sig, 1, &args, 0, nullptr, 0);
        made(bundle ? "ExecuteBundle" : "ExecuteIndirect", before);
        e.apply(want);
        known.reset();
    }
    void draw() {
        const long before = list.calls;
        if (chance(50)) proxy.DrawInstanced(3, 1, 0, 0);
        else proxy.DrawIndexedInstanced(3, 1, 0, 0, 0);
        made("a draw", before);
    }
    void any_root_signature() {
        const unsigned x = pick(10);
        root_signature(x < 5 ? lay_g : x < 8 ? lay_m : lay_x);
    }

    /// A draw as the replay makes it: its root signature and heaps once a list, its push block and runtime words, each
    /// stage's tables, three vertex buffers and the index buffer: most of it as the draw before took it
    void scene() {
        if (!g || g == &lay_x) root_signature(chance(80) ? lay_g : lay_m);
        if (!heaps) descriptor_heaps(chance(50));
        uint32_t push[24], rt[12];
        kpush = again(kpush, 3), krt = again(krt, 3);
        for (UINT i = 0; i < 24; i++) push[i] = pool_word(24, kpush, i);
        for (UINT i = 0; i < 12; i++) rt[i] = pool_word(12, krt, i);
        if (chance(10)) push[pick(24)] ^= 1 + pick(7);
        constants(0, 24, push, 0, false);
        constants(1, 12, rt, 0, false);
        for (uint64_t m = g->tables; m; m &= m - 1) {
            const UINT root = (UINT)__builtin_ctzll(m);
            ktab[root] = again(ktab[root], 3);
            table(root, table_value(root, ktab[root]));
        }
        D3D12_VERTEX_BUFFER_VIEW v[2];
        for (UINT s = 0; s < 2; s++) kslot[s] = again(kslot[s], 4), v[s] = vb_value(s, kslot[s]);
        vertex_buffers(0, 2, v);
        kslot[16] = again(kslot[16], 4);
        const D3D12_VERTEX_BUFFER_VIEW c = vb_value(16, kslot[16]);
        vertex_buffers(16, 1, &c);
        kib = again(kib, 4);
        const D3D12_INDEX_BUFFER_VIEW ib = ib_value(kib);
        index_buffer(&ib);
        draw();
    }
    void some_constants() {   // (a root's constants whole, or a part of them at an offset, often what it holds)
        if (!g) any_root_signature();
        const UINT root = root_in(constant_roots()), n = g->words[root];
        uint32_t v[kWords];
        if (chance(60)) {
            const unsigned k = pick(3);
            for (UINT i = 0; i < n; i++) v[i] = pool_word(n, k, i);
            return constants(root, n, v, 0, false);
        }
        const UINT at = pick(n), m = 1 + pick(n - at);
        for (UINT i = 0; i < m; i++) v[i] = chance(70) ? want.gwords[root][at + i] : pool_word(n, pick(3), at + i);
        constants(root, m, v, at, m == 1 && chance(50));
    }
    void some_table() {
        if (!g) any_root_signature();
        if (!heaps) descriptor_heaps(chance(50));
        const UINT root = root_in(g->tables);
        table(root, table_value(root, chance(60) ? ktab[root] : pick(3)));
    }
    void some_vertex_buffers() {   // (several slots in a call, a view of them sometimes another; or slots emptied)
        const UINT first = pick(18), n = 1 + pick(4);
        D3D12_VERTEX_BUFFER_VIEW v[4];
        for (UINT i = 0; i < n; i++) v[i] = vb_value(first + i, chance(70) ? kslot[first + i] : pick(4));
        vertex_buffers(first, n, chance(8) ? nullptr : v);
    }
    void some_index_buffer() {
        const D3D12_INDEX_BUFFER_VIEW ib = ib_value(chance(60) ? kib : pick(4));
        index_buffer(chance(8) ? nullptr : &ib);
    }
    void some_view() {   // (a root view: made, the memo leaves it alone)
        if (g != &lay_g) return;
        const UINT root = root_in(g->views);
        const UINT64 a = 0x400000ull + pick(3) * 0x100ull;
        const long before = list.calls;
        if (root == 10) proxy.SetGraphicsRootConstantBufferView(root, a);
        else if (root == 11) proxy.SetGraphicsRootShaderResourceView(root, a);
        else proxy.SetGraphicsRootUnorderedAccessView(root, a);
        made("a root view", before);
        want.gview(root, a);
    }
    void some_compute() {   // (the compute root's calls, on the same root indices and values: the memo leaves them alone)
        const long before = list.calls;
        const unsigned x = pick(3);
        if (x == 0 || !compute) {
            proxy.SetComputeRootSignature(&sig_c);
            want.compute_root(&sig_c);
            compute = true;
        } else if (x == 1) {
            uint32_t v[24];
            const unsigned k = pick(3);
            for (UINT i = 0; i < 24; i++) v[i] = pool_word(24, k, i);
            proxy.SetComputeRoot32BitConstants(0, 24, v, 0);
            want.cconstants(0, 24, v, 0);
        } else {
            if (!heaps) descriptor_heaps(chance(50));
            const UINT root = 2 + pick(4);
            const UINT64 h = table_value(root, pick(3));
            proxy.SetComputeRootDescriptorTable(root, D3D12_GPU_DESCRIPTOR_HANDLE{h});
            want.ctable(root, h);
        }
        made("a compute call", before);
    }
};

/// A scene's draw with the pools' first values: its 13 calls the memo is asked about (2 root constants, 8 tables, 2 vertex
/// buffer calls, the index buffer), and how many of them reached the list
int same_draw(Run& r) {
    const long before = r.list.calls;
    uint32_t push[24], rt[12];
    for (UINT i = 0; i < 24; i++) push[i] = pool_word(24, 0, i);
    for (UINT i = 0; i < 12; i++) rt[i] = pool_word(12, 0, i);
    r.constants(0, 24, push, 0, false);
    r.constants(1, 12, rt, 0, false);
    for (UINT root = 2; root < 10; root++) r.table(root, table_value(root, 0));
    const D3D12_VERTEX_BUFFER_VIEW v[2] = {vb_value(0, 0), vb_value(1, 0)};
    r.vertex_buffers(0, 2, v);
    const D3D12_VERTEX_BUFFER_VIEW c = vb_value(16, 0);
    r.vertex_buffers(16, 1, &c);
    const D3D12_INDEX_BUFFER_VIEW ib = ib_value(0);
    r.index_buffer(&ib);
    const int reached = (int)(r.list.calls - before);
    r.draw();
    r.check();
    return reached;
}

void script(const char* mode, bool on) {
    memos_now.store(on ? 63 : 31);
    Run r(mode, 1);
    r.open();
    r.root_signature(lay_g);
    r.descriptor_heaps(false);
    const struct { const char* what; int on; } stage[7] = {
        {"a list's first draw", 13},
        {"the same draw again", 0},
        {"the same again after SetDescriptorHeaps (the tables made again)", 8},
        {"the same again after SetGraphicsRootSignature (the root arguments made again)", 10},
        {"the same again after ExecuteIndirect", 13},
        {"the same again in the next list", 13},
        {"the same again after cmd_direct", 13}};
    int got[7];
    got[0] = same_draw(r);
    got[1] = same_draw(r);
    r.descriptor_heaps(false);
    got[2] = same_draw(r);
    r.root_signature(lay_g);
    got[3] = same_draw(r);
    r.indirect(false, true);
    got[4] = same_draw(r);
    r.open();
    r.root_signature(lay_g);
    r.descriptor_heaps(false);
    got[5] = same_draw(r);
    r.direct();
    r.root_signature(lay_g);
    r.descriptor_heaps(false);
    got[6] = same_draw(r);
    for (int i = 0; i < 7; i++) {
        const int want = on ? stage[i].on : 13;
        if (got[i] != want)
            std::printf("FAIL %s: %s: %d of its 13 calls the memo is asked about reached the list, not %d\n", mode, stage[i].what,
                        got[i], want);
        failures += got[i] != want;
    }
}

void random_calls(const char* mode, int bit) {   // (bit: 0 off, 1 on, 2 flipped now and then)
    memos_now.store(bit ? 63 : 31);
    Run r(mode, 0x5eed + (unsigned)bit);
#if HAS_MEMO
    ListMemo::asked = ListMemo::left = 0;
#endif
    r.open();
    for (r.step = 0; r.step < 200000; r.step++) {
        if (bit == 2 && r.chance(2)) memos_now.store(memos_now.load() ^ 32);
        const unsigned x = r.pick(1000);
        if (x < 350) r.scene();
        else if (x < 450) r.some_constants();
        else if (x < 550) r.some_table();
        else if (x < 630) r.some_vertex_buffers();
        else if (x < 690) r.some_index_buffer();
        else if (x < 720) r.some_view();
        else if (x < 780) r.some_compute();
        else if (x < 820) r.draw();
        else if (x < 850) r.any_root_signature();
        else if (x < 880) r.descriptor_heaps(r.chance(50));
        else if (x < 910) r.indirect(false, false);
        else if (x < 925) r.indirect(true, false);
        else if (x < 935) r.clear_state();
        else if (x < 945) r.close_reset();
        else if (x < 970) r.open();
        else r.direct();
        r.check();
    }
    std::printf("%s: %ld calls the memo was asked about, %ld setting what the list held, %ld left out\n", mode, r.asked,
                r.held_n, r.left);
    if (bit && !r.left) fail(mode, r.step, "nothing was left out");
#if HAS_MEMO
    // (recorder_line's counts: the calls asked about but the emptying ones, which are made and not kept; those left out)
    if (ListMemo::asked != r.asked - r.emptied || ListMemo::left != r.left)
        fail(mode, r.step, "the memo counts " + std::to_string(ListMemo::left) + " of " + std::to_string(ListMemo::asked) +
                               " left out, not " + std::to_string(r.left) + " of " + std::to_string(r.asked - r.emptied));
#endif
}

int main(int argc, char** argv) {
    const std::string mode = argc > 1 ? argv[1] : "on";
    lay_g.sig = &sig_g, lay_g.words[0] = 24, lay_g.words[1] = 12, lay_g.tables = 0xffull << 2, lay_g.views = 7ull << 10;
    lay_m.sig = &sig_m, lay_m.words[0] = 24, lay_m.words[1] = 12, lay_m.tables = 0xfffull << 2;
    lay_x.sig = &sig_x, lay_x.tables = (1ull << 40) - 1, lay_x.words[40] = 4, lay_x.words[41] = 8;
    if (mode == "on") script("on", true), random_calls("on", 1);
    else if (mode == "off") script("off", false), random_calls("off", 0);
    else random_calls("flipped", 2);
    if (failures) std::printf("%s: %d failures\n", mode.c_str(), failures);
    return failures ? 1 : 0;
}
"""

MODES = ["on", "off", "flip"]

# (what, [(part, old, new)]): each must fail
BROKEN = [
    ("SetDescriptorHeaps keeps the tables", [("m:SetDescriptorHeaps", "memo.forget_tables();", "")]),
    ("SetGraphicsRootSignature keeps the root arguments", [("m:SetGraphicsRootSignature", "memo.forget_roots();", "")]),
    ("ExecuteIndirect keeps what the list held", [("m:ExecuteIndirect", "memo.forget();", "")]),
    ("ExecuteBundle keeps what the list held", [("m:ExecuteBundle", "memo.forget();", "")]),
    ("ClearState keeps what the list held", [("m:ClearState", "memo.forget();", "")]),
    ("the calls made at once keep what the list held",
     [("m:Close", "memo.forget();", ""), ("m:Reset", "memo.forget();", "")]),
    ("the constants compared at the root's start, not at their offset",
     [("memo", "!std::memcmp(&words[root][at], src, n * 4u)", "!std::memcmp(&words[root][0], src, n * 4u)")]),
    ("the vertex buffers compared by their first view", [("memo", "held && i < n;", "held && i < 1;")]),
    ("the vertex buffers compared without their stride", [("memo", " && a.StrideInBytes == b.StrideInBytes", "")]),
    ("the index buffer compared without its format", [("memo", " && a.Format == b.Format", "")]),
    ("the emptied slots kept as they were", [("memo", "slots_known &= ~bits;", "")]),
    ("the bit not read: calls left out with it off",
     [("memo", "!(memos_now.load(std::memory_order_relaxed) & 32)", "false")]),
    ("no track kept of the tables while the bit is off",
     [("memo", "if (root >= kRoots) return false;\n        const bool held = (tables_known",
       "if (root >= kRoots || !(memos_now.load(std::memory_order_relaxed) & 32)) return false;\n"
       "        const bool held = (tables_known")]),
    ("recorder_memo_forget forgets the tables alone", [("forget", "memo.forget();", "memo.forget_tables();")]),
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


def pieces(source):
    """The harness's cuts: the memo, the proxy's members and methods, recorder_memo_forget (a stand-in that forgets nothing
    while the source has none)"""
    made = between(source, BEGIN, END, where=SOURCE)
    parts = {"memo": "", "forget": "void recorder_memo_forget(ID3D12GraphicsCommandList*) {}   // (no memo in the source)"}
    if "struct ListMemo {" in source:
        parts["memo"] = block(source, "struct ListMemo {", where=SOURCE) + ";"
    if "void recorder_memo_forget(ID3D12GraphicsCommandList* proxy) {" in source:
        parts["forget"] = block(source, "void recorder_memo_forget(ID3D12GraphicsCommandList* proxy) {", where=SOURCE)
    release = "    ULONG STDMETHODCALLTYPE Release() override { return 1; }\n"
    parts["members"] = between(source, release, BEGIN, where=SOURCE)[len(release):]
    parts["private"] = between(source, END, "\n};\n}  // namespace\n", where=SOURCE)
    for ret, name in METHODS:
        parts["m:" + name] = block(made, "    %s STDMETHODCALLTYPE %s(" % (ret, name), where=SOURCE).replace(
            ") override {", ") {", 1)
    return parts


def program(parts):
    methods = "\n".join(parts["m:" + name] for _ret, name in METHODS)
    fill = dict(parts, methods=methods)
    # (HAS_MEMO: the source's ListMemo is in, its counts read)
    return "#define HAS_MEMO %d\n" % bool(parts["memo"]) + re.sub(r"@(\w+)@", lambda m: fill[m.group(1)], PROGRAM)


def run(cxx, parts, tmp, name):
    """Build the harness with these cuts and run each mode: (None when it does not build, else the failing modes; output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(program(parts), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable",
           str(cpp), "-o", str(exe)]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    failed, out = [], ""
    for mode in MODES:
        try:
            r = subprocess.run([str(exe), mode], capture_output=True, text=True, timeout=300)
            out += r.stdout + r.stderr
            if r.returncode:
                failed.append(mode)
        except subprocess.TimeoutExpired:
            out += "%s: no end in 300 s\n" % mode
            failed.append(mode)
    return failed, out


def wiring(source):
    """The memo forgotten where the list may hold something else, and its bit kept, as the sources say"""
    problems = []
    device = DEVICE.read_text(encoding="utf-8")
    opened = block(device, "ID3D12GraphicsCommandList* cmd() {", where=DEVICE)
    problems += in_order(opened, ["rec::Pack(0).call([a, l] {", "l->Reset(a, nullptr)", "recorder_memo_forget(s->proxy);",
                                  "s->now = s->proxy;"], "cmd()")
    direct = block(device, "ID3D12GraphicsCommandList* cmd_direct() {", where=DEVICE)
    problems += in_order(direct, ["rec::settle();", "recorder_memo_forget(l);", "return open_slot->list.get();"],
                         "cmd_direct()")
    made = between(source, BEGIN, END, where=SOURCE)
    at_once, keeping = 0, []
    for m in re.finditer(r"^    [^\n]* STDMETHODCALLTYPE (\w+)\([^\n]*\n((?:        [^\n]*\n)*)    }\n", made, re.M):
        if 'at_once("' in m.group(2):
            at_once += 1
            if not m.group(2).lstrip().startswith("memo.forget();"):
                keeping.append(m.group(1))
    if at_once < 10:
        problems.append("only %d of the proxy's methods are made at once: the methods are not read as they are" % at_once)
    if keeping:
        problems.append("%d of the proxy's %d methods made at once (the real list used past the proxy) keep the memo: %s"
                        % (len(keeping), at_once, ", ".join(keeping[:4]) + (", ..." if len(keeping) > 4 else "")))
    draw = DRAW.read_text(encoding="utf-8")
    switches = block(draw, "const ListSwitches& list_switches() {", where=DRAW)
    for text in ('env_int("RX_D3D12_MEMOS", 63) & 63', 'host->ab_value("RX_D3D12_MEMOS", memos) : memos) & 63'):
        if text not in switches:
            problems.append("list_switches does not keep RX_D3D12_MEMOS' bit 32 (63 unless set): no %r" % text)
    if "std::atomic<int> memos_now{63};" not in draw:
        problems.append("d3d_draw.cpp's memos_now does not start at 63 (bit 32 on)")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    source = SOURCE.read_text(encoding="utf-8")
    parts = pieces(source)
    problems = wiring(source)
    with tempfile.TemporaryDirectory(prefix="d3d12-list-memo-") as tmp:
        failed, out = run(args.cxx, parts, tmp, "memo")
        print(out.strip())
        if failed is None:
            problems.append("the harness does not build")
        elif failed:
            problems.append("the harness fails in modes " + ", ".join(failed))
        if not parts["memo"]:
            problems.append("d3d_recorder.cpp has no ListMemo: the broken variants are not run")
        else:
            for i, (what, edits) in enumerate(BROKEN):
                broken = dict(parts)
                for part, old, new in edits:
                    if broken[part].count(old) != 1:
                        problems.append("the broken variant %r no longer applies (%s): update the test" % (what, part))
                        break
                    broken[part] = broken[part].replace(old, new)
                else:
                    bfailed, bout = run(args.cxx, broken, tmp, "broken%d" % i)
                    if bfailed is None:
                        problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
                    elif not bfailed:
                        problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: the recorder's proxy leaves out a call that sets what its list holds (graphics root constants and tables, "
              "vertex and index buffers) with RX_D3D12_MEMOS & 32, none without; the list holds all the replay set after "
              "every call; forgotten at each list's reset, cmd_direct, ClearState, ExecuteBundle, ExecuteIndirect and the "
              "calls made at once, the root arguments at another root signature, the tables at other heaps; %d broken "
              "variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
