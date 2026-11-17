// (longshot) The Direct3D 12 back end's replay of the op stream (gpu/render/rx_nvn.h). M1 (docs/d3d12.md, section 10): what the
// CPU can see of it, as the Vulkan back end does it when it replays on the submitting thread (gpu/vk/vk_replay.cpp,
// RX_VK_ASYNC=0), and the clears.
//
//  - A submit is replayed on the thread that submits, under one lock with presents and the CPU's event signals.
//  - A NOP_WAIT_EVENT that does not hold stops its queue there (parked); the queue's later submits wait behind it. It goes on
//    when a submit or a CPU signal makes the wait hold, at a present, after 3 ms of a fence wait, or after 50 ms stopped.
//  - What the GPU's timeline writes to memory (event signals, buffer updates, copies and fills) is written once the GPU passed
//    the work before it, by the retire thread, in fence order; then the fence value counts as replayed. Counter reports and
//    render conditions are read and written in stream order, as the Vulkan back end does (the game gates clears with them).
#include "d3d_draw.h"

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <thread>
#include <unordered_map>

namespace d3d {

std::mutex replay_mu;

namespace {

// A memory operation of the GPU's timeline, done on the CPU once the GPU passed the work before it
struct Deferred {
    enum Kind : uint8_t { write32, add32, write, copy, fill } kind;
    uint32_t value;
    uint64_t dst, size;
    const uint8_t* data;   // (write) the record's bytes: alive until the value they belong to counts as replayed
    uint64_t src;          // (copy) the source's GPU address
};

struct Retire {
    uint64_t value = 0;   // the fence value it completes
    uint64_t gpu = 0;     // the GPU timeline value that ends its work and all work before it
    bool ready = false;   // (retire_mu) replayed to its end: one stopped at a wait is not
    std::vector<Deferred> ops;
    std::vector<std::function<void()>> after;   // (once the GPU got there and ops are done: shots)
};

struct Pending {   // a submit of one queue, replayed up to at / off
    uint64_t value = 0;
    std::vector<uint64_t> handles;
    size_t at = 0, off = 0;   // the recording, and the byte offset of its next record in it (0: its NOP_BEGIN)
    Retire* retire = nullptr;
};

struct Queue {
    std::deque<Pending> pending;
    bool parked = false;          // stopped at a NOP_WAIT_EVENT that does not hold
    int64_t parked_ns = 0;        // (the host's clock) since when
    uint64_t last_value = 0;      // its last submit's fence value
    bool render_enabled = true;   // NOP_RENDER_ENABLE, NOP_RENDER_COND: clears and draws are left out while false
    Attachment color[8] = {};     // NOP_SET_RT's, through the game's views of them
    Attachment depth;
    State s;                      // what its draws read: the bindings and the fixed-function state
};

std::unordered_map<uint64_t, Queue> queues;      // (replay_mu) by the host's queue (its nvn_queue's address; 0: nvn_submit)
std::unordered_map<uint64_t, uint32_t> events;   // (replay_mu) the replay's view of the events' values
std::atomic<uint64_t> pushed{0};                 // fence values handed out: one a submit, one a present
std::atomic<uint64_t> completed{0};              // the last value whose GPU work and memory writes are done
std::atomic<int> parked_count{0};
std::atomic<int64_t> draws{0};                   // draws recorded (the control bridge guesses the game's state from them)
std::atomic<int64_t> skipped{0};                 // draws and dispatches left out (M1 draws none)
std::atomic<int64_t> masked_clears{0};
std::atomic<int64_t> forced_waits{0};
uint64_t ts_anchor_ns;                           // (replay_mu) the last present's time: counter reports scale from it

std::mutex retire_mu;
std::condition_variable retire_cv;
std::deque<std::unique_ptr<Retire>> retire_q;    // (retire_mu) in fence order
std::mutex done_mu;
std::condition_variable done_cv;                 // (done_mu) completed moved
std::condition_variable_any watch_cv;            // (replay_mu) a queue parked: the watcher looks every millisecond

template <class T>
const T* payload(const nvn_op_hdr* h) {
    return h->size >= sizeof(nvn_op_hdr) + sizeof(T) ? reinterpret_cast<const T*>(h + 1) : nullptr;
}
/// A record's payload as T: the bytes it has, the rest 0 (a state record may be shorter than its struct: the viewports, the
/// handles; gpu/vk/vk_replay.cpp payload)
template <class T>
T payload_or_zero(const nvn_op_hdr* h) {
    T v{};
    std::memcpy(&v, h + 1, std::min(sizeof v, (size_t)h->size - sizeof(nvn_op_hdr)));
    return v;
}

uint32_t read32(uint64_t gpu) {
    uint32_t v = 0;
    host->gpu_read(gpu, &v, 4);
    return v;
}
uint32_t event_value(uint64_t gpu) {
    const auto it = events.find(gpu);
    return it != events.end() ? it->second : read32(gpu);
}
bool wait_holds(const nvn_p_wait_event& w) {
    const uint32_t have = event_value(w.gpu);
    switch (w.mode) {
    case 0: return have == w.value;                      // (EQUAL)
    case 1: return (int32_t)(have - w.value) >= 0;       // (GEQUAL_WRAP)
    default: return true;
    }
}

void fill_memory(uint64_t dst, uint64_t size, uint32_t value) {
    std::vector<uint32_t> chunk((size_t)std::min<uint64_t>((size + 3) / 4, 16384), value);
    for (uint64_t done = 0; done < size;) {
        const uint64_t n = std::min<uint64_t>(size - done, chunk.size() * 4);
        host->gpu_write(dst + done, chunk.data(), n);
        done += n;
    }
}
void copy_memory(uint64_t dst, uint64_t src, uint64_t size) {
    std::vector<uint8_t> chunk((size_t)std::min<uint64_t>(size, 1u << 20));
    for (uint64_t done = 0; done < size;) {
        const uint64_t n = std::min<uint64_t>(size - done, chunk.size());
        host->gpu_read(src + done, chunk.data(), n);
        host->gpu_write(dst + done, chunk.data(), n);
        done += n;
    }
}

// A counter report: 16 bytes {counter, timestamp} in stream order, as the Vulkan back end writes them (vk_replay.cpp
// NOP_REPORT_COUNTER): SetRenderEnableConditional reads these words at replay time, and the game gates clears with them.
// doc: docs/design.md#4-the-lessons-from-mkw-as-rules-here (rule 4: GPU timestamps drive dynamic resolution)
// (the GPU's time as the game measures it: from the frame's present on, at a tenth of the real clock, as the Vulkan back end's
// default; in counter ticks, 19.2 MHz. Every samples-passed count is 4096: everything visible)
void report(const nvn_p_counter& c) {
    const bool flag_written = (c.type & NVN_COUNTER_WRITTEN) != 0;
    const bool samples = (uint32_t)c.type == NVN_COUNTER_TYPE_SAMPLES_PASSED;
    uint64_t ns = host->ticks() * 32;
    const uint64_t base = std::min(ns, ts_anchor_ns ? ts_anchor_ns : ns);
    ns = base + (ns - base) / 10;
    const uint64_t rec[2] = {samples ? 4096ull : 0ull, ns * 12 / 625};
    if (flag_written) host->gpu_write(c.addr + 8, rec + 1, 8);
    else host->gpu_write(c.addr, rec, sizeof rec);
}

void clear_color(Queue& q, const nvn_p_clear_color& c) {
    if (!q.render_enabled || c.index < 0 || c.index >= 8) return;
    const Attachment& a = q.color[c.index];
    Target* t = a.t;
    if (!t || t->depth) return;
    if ((c.mask & 15) != 15) {   // (a clear of some channels is a draw: M2)
        masked_clears++;
        return;
    }
    target_state(t, D3D12_RESOURCE_STATE_RENDER_TARGET);
    if (ID3D12GraphicsCommandList* l = cmd()) l->ClearRenderTargetView(a.view, c.rgba, 0, nullptr);
}
void clear_ds(Queue& q, const nvn_p_clear_ds& c) {
    Target* t = q.depth.t;
    if (!q.render_enabled || !t || !t->depth) return;
    const int flags = (c.depth_mask ? D3D12_CLEAR_FLAG_DEPTH : 0) | (c.stencil_mask && t->stencil ? D3D12_CLEAR_FLAG_STENCIL : 0);
    if (!flags) return;
    target_state(t, D3D12_RESOURCE_STATE_DEPTH_WRITE);
    if (ID3D12GraphicsCommandList* l = cmd())
        l->ClearDepthStencilView(q.depth.view, (D3D12_CLEAR_FLAGS)flags, std::clamp(c.depth, 0.0f, 1.0f), (UINT8)c.stencil, 0,
                                 nullptr);
}
void clear_tex(const nvn_p_clear_tex& c) {   // (not gated by the render condition: the Vulkan back end's either)
    Target* t = target_for(c.tex);
    if (!t || t->depth) return;
    if ((c.mask & 15) != 15) {
        masked_clears++;
        return;
    }
    const Attachment a = target_view(t, c.has_view ? &c.view : nullptr);
    if (!a.t) return;
    float rgba[4];
    for (int i = 0; i < 4; i++) rgba[i] = c.is_uint ? (float)c.c.u[i] : c.c.f[i];
    const D3D12_RECT rect{c.r.xoffset, c.r.yoffset, c.r.xoffset + c.r.width, c.r.yoffset + c.r.height};
    target_state(t, D3D12_RESOURCE_STATE_RENDER_TARGET);
    if (ID3D12GraphicsCommandList* l = cmd()) l->ClearRenderTargetView(a.view, rgba, 1, &rect);
}

// The op stream's bindings and fixed-function state into s (gpu/vk/vk_replay.cpp, the same ops; what is not state, nothing)
void bind(State& s, const nvn_op_hdr* h) {
    switch (h->op) {
    case NOP_VIEWPORTS: {
        const auto v = payload_or_zero<nvn_p_viewports>(h);
        for (int i = 0; i < v.n && i < 16 && v.first >= 0 && v.first + i < 16; i++) std::memcpy(s.viewport[v.first + i], v.v[i], 16);
        break;
    }
    case NOP_SCISSOR: {
        const auto c = payload_or_zero<nvn_p_scissor>(h);
        s.scissor[0] = c.x, s.scissor[1] = c.y, s.scissor[2] = c.w, s.scissor[3] = c.h;
        break;
    }
    case NOP_DEPTH_RANGE: {
        const auto d = payload_or_zero<nvn_p_depth_range>(h);
        s.depth_near = d.n, s.depth_far = d.f;
        break;
    }
    case NOP_BIND_PROGRAM: {
        const auto b = payload_or_zero<nvn_p_bind_program>(h);
        const bool same = b.prog && s.has_prog ? std::memcmp(&s.prog, b.prog, sizeof s.prog) == 0 : !b.prog && !s.has_prog;
        if (!same) s.bind_gen++;
        if (b.prog) s.prog = *b.prog;
        s.has_prog = b.prog != nullptr && b.prog->nstage > 0;
        break;
    }
    case NOP_BIND_STATE: {
        const auto b = payload_or_zero<nvn_p_bind_state>(h);
        switch (b.kind) {
        case 0: {
            nvn_blend_st st;
            std::memcpy(&st, b.bytes, sizeof st);
            s.blend[st.target & 7] = st;
            break;
        }
        case 1: std::memcpy(&s.color, b.bytes, sizeof s.color); break;
        case 2: std::memcpy(&s.chmask, b.bytes, sizeof s.chmask); break;
        case 3: std::memcpy(&s.ms, b.bytes, sizeof s.ms); break;
        case 4: std::memcpy(&s.poly, b.bytes, sizeof s.poly); break;
        case 5: std::memcpy(&s.ds, b.bytes, sizeof s.ds); break;
        default: break;
        }
        break;
    }
    case NOP_BIND_VATTR: {
        const auto v = payload_or_zero<nvn_p_bind_vattr>(h);
        std::memset(s.vattr, 0, sizeof s.vattr);
        for (int i = 0; i < v.n && i < 16; i++) s.vattr[i] = v.st[i];
        s.nvattr = std::clamp(v.n, 0, 16);
        break;
    }
    case NOP_BIND_VSTREAM: {
        const auto v = payload_or_zero<nvn_p_bind_vstream>(h);
        for (int i = 0; i < v.n && i < 16; i++) s.vstream[i] = v.st[i];
        break;
    }
    case NOP_BIND_VBUF: {
        const auto v = payload_or_zero<nvn_p_bind_vbuf>(h);
        for (int i = 0; i < v.n && i < 16 && v.first >= 0 && v.first + i < 16; i++) s.vbuf[v.first + i] = v.r[i];
        break;
    }
    case NOP_BIND_BUFS: {
        const auto b = payload_or_zero<nvn_p_bind_bufs>(h);
        for (int i = 0; i < b.n && i < 16; i++) {
            const int index = b.first + i;
            if (b.stage < 0 || b.stage >= kNvnStages || index < 0 || index >= 16) continue;
            nvn_p_bind_buf& u = (b.ssbo ? s.ssbo : s.ubo)[b.stage][index];
            if (u.addr != b.r[i].address || u.size != b.r[i].size) s.bind_gen++;
            u.stage = b.stage, u.index = index, u.addr = b.r[i].address, u.size = b.r[i].size;
        }
        break;
    }
    case NOP_BIND_UBO: case NOP_BIND_SSBO: {
        const auto b = payload_or_zero<nvn_p_bind_buf>(h);
        if (b.stage < 0 || b.stage >= kNvnStages || b.index < 0 || b.index >= 16) break;
        nvn_p_bind_buf& u = (h->op == NOP_BIND_UBO ? s.ubo : s.ssbo)[b.stage][b.index];
        if (u.addr != b.addr || u.size != b.size) s.bind_gen++;
        u = b;
        break;
    }
    case NOP_BIND_TEX: case NOP_BIND_SAMP: case NOP_BIND_IMG: {
        const auto b = payload_or_zero<nvn_p_bind_handles>(h);
        if (b.stage < 0 || b.stage >= kNvnStages || b.first < 0) break;
        uint64_t* to = h->op == NOP_BIND_TEX ? s.tex[b.stage] : h->op == NOP_BIND_SAMP ? s.samp[b.stage] : s.img[b.stage];
        const int lim = h->op == NOP_BIND_IMG ? 32 : 128;
        const int n = std::max(0, std::min({b.n, 32, lim - b.first}));
        if (std::memcmp(to + b.first, b.h, (size_t)n * 8) != 0) s.bind_gen++;
        std::memcpy(to + b.first, b.h, (size_t)n * 8);
        break;
    }
    case NOP_STENCIL: {
        const auto st = payload_or_zero<nvn_p_stencil>(h);
        for (int f = 0; f < 2; f++) {
            if (!(st.face & (1 << f))) continue;
            if (st.which == 0) s.stencil_value_mask[f] = (uint32_t)st.value_mask;
            else if (st.which == 1) s.stencil_mask[f] = (uint32_t)st.mask;
            else s.stencil_ref[f] = (uint32_t)st.ref;
        }
        break;
    }
    case NOP_POLY_OFFSET: {
        const auto o = payload_or_zero<nvn_p_poly_offset>(h);
        s.poly_offset[0] = o.factor, s.poly_offset[1] = o.units, s.poly_offset[2] = o.clamp;
        break;
    }
    case NOP_BLEND_COLOR: std::memcpy(s.blend_color, payload_or_zero<nvn_p_blend_color>(h).rgba, 16); break;
    case NOP_PRIMITIVE_RESTART: {
        const auto r = payload_or_zero<nvn_p_restart>(h);
        s.restart = r.enable != 0, s.restart_index = (uint32_t)r.index;
        break;
    }
    case NOP_DEPTH_CLAMP: s.depth_clamp = payload_or_zero<nvn_p_flag>(h).value != 0; break;
    case NOP_RASTER_DISCARD: s.raster_discard = payload_or_zero<nvn_p_flag>(h).value != 0; break;
    case NOP_SET_TEX_POOL: case NOP_SET_SAMP_POOL: s.bind_gen++; break;
    case NOP_PUSH_CONST: {   // (compute push constants: d3d_bank.cpp serves them from c0)
        const auto u = payload_or_zero<nvn_p_push_const>(h);
        const size_t avail = h->size - sizeof(nvn_op_hdr);
        if (u.size && avail >= sizeof u && u.size <= avail - sizeof u && (uint64_t)u.offset + u.size <= sizeof s.cs_push) {
            const uint8_t* src = reinterpret_cast<const uint8_t*>(h + 1) + sizeof u;
            std::memcpy(s.cs_push + u.offset, src, u.size);
            s.cs_push_n = std::max<uint32_t>(s.cs_push_n, u.offset + u.size);
            s.bind_gen++;
        }
        break;
    }
    case NOP_COPY_STRIDE: s.copy_stride = payload_or_zero<nvn_p_copy_stride>(h).stride; break;
    default: break;
    }
}

// ---------------------------------------------------------------- where the replay's time goes (d3d_internal.h, Work)

enum OpKind { kOpDraw, kOpIndexed, kOpIndirect, kOpMesh, kOpDispatch, kOpDispatchIndirect, kOpMaskedClear, kOpLeftOut, kOpKinds };

std::mutex work_mu;
struct WorkWindow {
    int64_t start = 0, replay = 0, runs = 0, longest_run = 0;
    int64_t ns[kWorkN]{}, n[kWorkN]{}, longest[kWorkN]{}, amount[kWorkN]{};
    int64_t ops[kOpKinds]{};   // (replay_mu) what the op stream asked for in the window
} work;   // (work_mu)

void work_ran(int64_t ns) {
    std::lock_guard<std::mutex> g(work_mu);
    work.replay += ns, work.runs++, work.longest_run = std::max(work.longest_run, ns);
}

/// The window's line once it is 5 s old: when it had new programs or pipelines, or a second of replay
void work_report() {
    const int64_t now = work_clock();
    std::lock_guard<std::mutex> g(work_mu);
    if (!work.start) work.start = now;
    if (now - work.start < 5'000'000'000) return;
    if (work.n[kWorkTranslate] || work.n[kWorkPipeline] || work.n[kWorkCompute] || work.replay >= 1'000'000'000) {
        static const char* const names[kWorkN] = {"programs translated",  "pipelines made",    "compute pipelines made",
                                                  "waits for ring space", "storage snapshots", "storage buffers in place",
                                                  "texture uploads",      "ASTC decodes"};
        char line[1600];
        int n = snprintf(line, sizeof line, "d3d12: the replay's last %.1f s: %.0f ms in %lld runs (longest %.0f ms)",
                         (double)(now - work.start) / 1e9, (double)work.replay / 1e6, (long long)work.runs,
                         (double)work.longest_run / 1e6);
        for (int k = 0; k < kWorkN && n < (int)sizeof line - 400; k++) {
            if (!work.n[k]) continue;
            n += snprintf(line + n, sizeof line - n, "; %lld %s %.0f ms (longest %.1f)", (long long)work.n[k], names[k],
                          (double)work.ns[k] / 1e6, (double)work.longest[k] / 1e6);
            if (work.amount[k]) n += snprintf(line + n, sizeof line - n, " %.1f MB", (double)work.amount[k] / 1048576.0);
        }
        const int64_t* o = work.ops;
        snprintf(line + n, sizeof line - n,
                 "; ops: %lld draws, %lld indexed, %lld indirect, %lld mesh, %lld dispatches, %lld indirect dispatches, "
                 "%lld masked clears; %lld draws and dispatches left out",
                 (long long)o[kOpDraw], (long long)o[kOpIndexed], (long long)o[kOpIndirect], (long long)o[kOpMesh],
                 (long long)o[kOpDispatch], (long long)o[kOpDispatchIndirect], (long long)o[kOpMaskedClear],
                 (long long)o[kOpLeftOut]);
        logf("%s", line);
    }
    work = WorkWindow{};
    work.start = now;
}

const char* tex_name(const nvn_tex* t, char* b, size_t n) {   // (the draw log's: where a texture is, and its shape)
    if (!t) return "none";
    snprintf(b, n, "%#llx %ux%ux%u fmt %#x", (unsigned long long)t->gpu, t->d.width, t->d.height, t->d.depth, (unsigned)t->d.format);
    return b;
}

void op(Queue& q, Pending& p, const nvn_op_hdr* h) {
    switch (h->op) {
    case NOP_SIGNAL_EVENT:
        if (const auto* s = payload<nvn_p_signal>(h)) {   // (mode 0 WRITE, 1 ADD: the add is the GPU's, on memory, when it gets there)
            events[s->gpu] = s->mode == 1 ? event_value(s->gpu) + s->value : s->value;
            p.retire->ops.push_back({s->mode == 1 ? Deferred::add32 : Deferred::write32, s->value, s->gpu, 4, nullptr, 0});
        }
        break;
    case NOP_REPORT_COUNTER:
        if (const auto* c = payload<nvn_p_counter>(h)) report(*c);
        break;
    case NOP_COPY_B2B:
        if (const auto* c = payload<nvn_p_copy_bb>(h); c && c->size) {
            if (draw_log_on())
                logf("d3d12: buffer copy %#llx -> %#llx, %#llx bytes", (unsigned long long)c->src, (unsigned long long)c->dst,
                     (unsigned long long)c->size);
            p.retire->ops.push_back({Deferred::copy, 0, c->dst, c->size, nullptr, c->src});
        }
        break;
    case NOP_UPDATE_UB:
        if (const auto* u = payload<nvn_p_update_ub>(h)) {
            const uint64_t room = h->size - sizeof(nvn_op_hdr) - sizeof(nvn_p_update_ub);
            if (draw_log_on())
                logf("d3d12: uniform update %#llx, %#llx bytes", (unsigned long long)u->dst, (unsigned long long)u->size);
            if (const uint64_t n = std::min<uint64_t>(u->size, room)) {
                p.retire->ops.push_back({Deferred::write, 0, u->dst, n, reinterpret_cast<const uint8_t*>(u + 1), 0});
                ub_update(p.value, u->dst, n, u + 1);   // (the draws after it read it, before the GPU's timeline wrote it)
            }
        }
        break;
    case NOP_CLEAR_BUF:
        if (const auto* c = payload<nvn_p_clear_buf>(h); c && c->size) {
            if (draw_log_on())
                logf("d3d12: buffer clear %#llx, %#llx bytes to %#x", (unsigned long long)c->dst, (unsigned long long)c->size, c->value);
            if (c->size <= 256) fill_memory(c->dst, c->size, c->value);   // (as the Vulkan back end: small ones in stream order too)
            p.retire->ops.push_back({Deferred::fill, c->value, c->dst, c->size, nullptr, 0});
        }
        break;
    case NOP_RENDER_ENABLE:
        if (const auto* f = payload<nvn_p_flag>(h)) q.render_enabled = f->value != 0;
        break;
    case NOP_RENDER_COND:
        if (const auto* r = payload<nvn_p_render_cond>(h)) {
            uint64_t x = r->x, y = r->y;
            if (!r->snapped) {
                host->gpu_read(r->addr, &x, 8);
                host->gpu_read(r->addr + 16, &y, 8);
            }
            q.render_enabled = r->mode == 0 ? x == y : x != y;
        }
        break;
    case NOP_SET_RT:
        if (const auto* s = payload<nvn_p_set_rt>(h)) {
            for (int i = 0; i < 8; i++)
                q.color[i] = i < s->n && s->color[i] ? target_view(target_for(s->color[i]), s->has_cview[i] ? &s->cview[i] : nullptr)
                                                     : Attachment{};
            q.depth = s->depth ? target_view(target_for(s->depth), s->has_dview ? &s->dview : nullptr) : Attachment{};
            if (draw_log_on()) {
                std::string line = "d3d12: targets:";
                char b[160];
                for (int i = 0; i < 8 && i < s->n; i++)
                    if (s->color[i])
                        line += " c" + std::to_string(i) + " " + tex_name(s->color[i], b, sizeof b) + (q.color[i].t ? ";" : " (none);");
                if (s->depth) line += std::string(" ds ") + tex_name(s->depth, b, sizeof b) + (q.depth.t ? "" : " (none)");
                logf("%s", line.c_str());
            }
        }
        break;
    case NOP_CLEAR_COLOR:
        if (const auto* c = payload<nvn_p_clear_color>(h)) {
            if ((c->mask & 15) != 15) work.ops[kOpMaskedClear]++;
            if (draw_log_on())
                logf("d3d12: clear c%d to (%g %g %g %g) mask %#x%s", c->index, c->rgba[0], c->rgba[1], c->rgba[2], c->rgba[3],
                     (unsigned)c->mask, q.render_enabled ? "" : " (render condition: off)");
            clear_color(q, *c);
        }
        break;
    case NOP_CLEAR_DS:
        if (const auto* c = payload<nvn_p_clear_ds>(h)) {
            if (draw_log_on())
                logf("d3d12: clear ds to %g / %d (masks %d %d)%s", c->depth, (int)c->stencil, (int)c->depth_mask,
                     (int)c->stencil_mask, q.render_enabled ? "" : " (render condition: off)");
            clear_ds(q, *c);
        }
        break;
    case NOP_CLEAR_TEX:
        if (const auto* c = payload<nvn_p_clear_tex>(h)) {
            if ((c->mask & 15) != 15) work.ops[kOpMaskedClear]++;
            if (draw_log_on()) {
                char b[160];
                logf("d3d12: clear texture %s to (%g %g %g %g) mask %#x", tex_name(c->tex, b, sizeof b), c->c.f[0], c->c.f[1],
                     c->c.f[2], c->c.f[3], (unsigned)c->mask);
            }
            clear_tex(*c);
        }
        break;
    case NOP_COPY_B2T:
        if (const auto* c = payload<nvn_p_copy_bt>(h)) {
            if (draw_log_on()) {
                char b[160];
                logf("d3d12: copy buffer %#llx -> texture %s", (unsigned long long)c->buf, tex_name(c->tex, b, sizeof b));
            }
            copy_b2t(*c, q.s.copy_stride);
        }
        break;
    case NOP_COPY_T2B:
        if (const auto* c = payload<nvn_p_copy_bt>(h)) {
            if (draw_log_on()) {
                char b[160];
                logf("d3d12: copy texture %s -> buffer %#llx (left out)", tex_name(c->tex, b, sizeof b), (unsigned long long)c->buf);
            }
            copy_t2b(*c);
        }
        break;
    case NOP_COPY_T2T:
        if (const auto* c = payload<nvn_p_copy_tt>(h)) {
            if (draw_log_on()) {
                char a[160], b[160];
                logf("d3d12: copy texture %s (%dx%d) -> %s (%dx%d)", tex_name(c->src, a, sizeof a), (int)c->sr.width,
                     (int)c->sr.height, tex_name(c->dst, b, sizeof b), (int)c->dr.width, (int)c->dr.height);
            }
            copy_t2t(*c);
        }
        break;
    case NOP_DRAW: {
        draws++;
        work.ops[kOpDraw]++;
        const auto d = payload_or_zero<nvn_p_draw>(h);
        if (!q.render_enabled || q.s.raster_discard) break;
        DrawArgs a;
        a.prim = d.prim, a.first = d.first, a.count = d.count, a.base_instance = d.base_instance, a.instances = d.instances;
        if (!draw(q.s, q.color, q.depth, a)) skipped++, work.ops[kOpLeftOut]++;
        break;
    }
    case NOP_DRAW_IDX: {
        draws++;
        work.ops[kOpIndexed]++;
        const auto d = payload_or_zero<nvn_p_draw_idx>(h);
        if (!q.render_enabled || q.s.raster_discard) break;
        DrawArgs a;
        a.prim = d.prim, a.indexed = true, a.itype = d.itype, a.count = d.count, a.base_vertex = d.base_vertex;
        a.base_instance = d.base_instance, a.instances = d.instances, a.ibuf = d.ibuf;
        if (!draw(q.s, q.color, q.depth, a)) skipped++, work.ops[kOpLeftOut]++;
        break;
    }
    case NOP_DRAW_INDIRECT: case NOP_DRAW_MESH:   // (M3)
        draws++;
        work.ops[h->op == NOP_DRAW_MESH ? kOpMesh : kOpIndirect]++;
        if (draw_log_on()) {
            // (what the draw asks for: a mesh draw's groups, or where its arguments are and what guest memory holds there now)
            char what[160] = "";
            if (h->op == NOP_DRAW_MESH) {
                const auto m = payload_or_zero<nvn_p_draw_mesh>(h);
                uint32_t g[3]{};
                if (m.indirect) ub_read(m.indirect, g, sizeof g);
                snprintf(what, sizeof what, " (kind %d: %s %d %d %d; max %d, stride %d%s)", m.kind,
                         m.indirect ? "indirect, now" : "groups", m.indirect ? (int)g[0] : m.x, m.indirect ? (int)g[1] : m.y,
                         m.indirect ? (int)g[2] : m.z, m.max, m.stride, m.count_addr ? ", a count" : "");
            } else {
                const auto d = payload_or_zero<nvn_p_draw_indirect>(h);
                snprintf(what, sizeof what, " (%s, max %d, stride %d%s)", d.indexed ? "indexed" : "arrays", d.max, d.stride,
                         d.count_addr ? ", a count" : "");
            }
            logf("d3d12: %s draw, program %llu: left out%s%s", h->op == NOP_DRAW_MESH ? "a mesh" : "an indirect",
                 (unsigned long long)q.s.prog.serial, what,
                 q.render_enabled && !q.s.raster_discard ? "" : " (not drawn here either)");
        }
        if (q.render_enabled && !q.s.raster_discard) skipped++, work.ops[kOpLeftOut]++;
        break;
    case NOP_DISPATCH: {
        work.ops[kOpDispatch]++;
        const auto d = payload_or_zero<nvn_p_dispatch>(h);
        if (!q.render_enabled) break;
        q.s.grid[0] = (uint32_t)d.x, q.s.grid[1] = (uint32_t)d.y, q.s.grid[2] = (uint32_t)d.z;
        if (!dispatch(q.s)) skipped++, work.ops[kOpLeftOut]++;
        break;
    }
    case NOP_DISPATCH_INDIRECT: {
        work.ops[kOpDispatchIndirect]++;
        const auto d = payload_or_zero<nvn_p_dispatch_indirect>(h);
        if (!q.render_enabled) break;
        if (!d.addr || !dispatch_indirect(q.s, d.addr)) skipped++, work.ops[kOpLeftOut]++;
        break;
    }
    case NOP_BARRIER:
        barrier();
        break;
    default:
        bind(q.s, h);
        break;
    }
}

// A submit replayed from where it stopped; false when it stops at a wait that does not hold. force: the first wait goes by
bool replay(Queue& q, Pending& p, bool force) {
    for (; p.at < p.handles.size(); p.at++, p.off = 0) {
        const uint8_t* rec = reinterpret_cast<const uint8_t*>((uintptr_t)p.handles[p.at]);
        if (!rec) continue;
        for (size_t off = p.off;;) {
            const nvn_op_hdr* h = reinterpret_cast<const nvn_op_hdr*>(rec + off);
            if (h->op == NOP_END || h->size < sizeof(nvn_op_hdr)) break;
            if (h->op == NOP_WAIT_EVENT) {
                const auto* w = payload<nvn_p_wait_event>(h);
                if (w && !wait_holds(*w)) {
                    if (!force) {
                        p.off = off;
                        return false;
                    }
                    if (forced_waits++ < 20)
                        logf("d3d12: a queue's wait for an event (mode %u, %u) went on without it", w->mode, w->value);
                }
                force = false;
            } else {
                op(q, p, h);
            }
            off += h->size;
        }
    }
    return true;
}

void retired_ready(Retire* r, uint64_t gpu) {
    r->gpu = gpu;
    {
        std::lock_guard<std::mutex> g(retire_mu);
        r->ready = true;
    }
    retire_cv.notify_one();
}

// (replay_mu) a queue's submits replayed as far as they go; false when it stopped at a wait
bool run(Queue& q, bool force) {
    struct Timed {
        int64_t t0 = work_clock();
        ~Timed() { work_ran(work_clock() - t0); }
    } timed;
    while (!q.pending.empty()) {
        Pending& p = q.pending.front();
        const size_t at = p.at, off = p.off;
        if (!replay(q, p, force)) {
            const bool moved = p.at != at || p.off != off;
            if (!q.parked) {
                q.parked = true;
                parked_count++;
                watch_cv.notify_all();
            }
            if (!q.parked_ns || moved || force) q.parked_ns = host->now_ns();
            return false;
        }
        force = false;
        if (q.parked) {
            q.parked = false;
            q.parked_ns = 0;
            parked_count--;
        }
        retired_ready(p.retire, cmd_flush());
        q.pending.pop_front();
    }
    return true;
}

// (replay_mu) whether a parked queue went on: its wait holds now, or (force) past it
bool step(Queue& q, bool force) {
    const size_t n = q.pending.size(), at = q.pending.front().at, off = q.pending.front().off;
    run(q, force);
    return !q.parked || q.pending.size() != n ||
           (!q.pending.empty() && (q.pending.front().at != at || q.pending.front().off != off));
}

// (replay_mu) the parked queues whose waits hold go on, and one stopped 50 ms goes on past its wait (the Vulkan back end's
// hold_ms)
void settle() {
    for (bool progress = true; progress && parked_count > 0;) {
        progress = false;
        const int64_t now = host->now_ns();
        for (auto& [key, q] : queues)
            if (q.parked && !q.pending.empty() && step(q, now - q.parked_ns >= 50'000'000)) progress = true;
    }
}

// (replay_mu) every parked queue on, as the Vulkan back end's drain: those whose waits hold first; when all of them wait, the
// one with the oldest submit goes past its wait, and again, until none is parked
void drain() {
    for (;;) {
        settle();
        Queue* oldest = nullptr;
        for (auto& [key, q] : queues)
            if (q.parked && !q.pending.empty() && (!oldest || q.pending.front().value < oldest->pending.front().value))
                oldest = &q;
        if (!oldest) return;
        run(*oldest, true);
    }
}

void apply(const Retire& r) {
    for (const Deferred& d : r.ops) {
        switch (d.kind) {
        case Deferred::write32: host->gpu_write(d.dst, &d.value, 4); break;
        case Deferred::add32: {
            uint64_t avail = 0;
            uint8_t* p = host->gpu_ptr ? host->gpu_ptr(d.dst, &avail) : nullptr;
            if (p && avail >= 4 && ((uintptr_t)p & 3) == 0) {
                InterlockedAdd(reinterpret_cast<volatile LONG*>(p), (LONG)d.value);
            } else {
                const uint32_t v = read32(d.dst) + d.value;
                host->gpu_write(d.dst, &v, 4);
            }
            break;
        }
        case Deferred::write: host->gpu_write(d.dst, d.data, d.size); break;
        case Deferred::copy: copy_memory(d.dst, d.src, d.size); break;
        case Deferred::fill: fill_memory(d.dst, d.size, d.value); break;
        }
    }
}

void retirer() {
    for (;;) {
        std::unique_ptr<Retire> r;
        {
            std::unique_lock<std::mutex> lk(retire_mu);
            retire_cv.wait(lk, [] { return !retire_q.empty() && retire_q.front()->ready; });
            r = std::move(retire_q.front());
            retire_q.pop_front();
        }
        gpu_wait(r->gpu);
        apply(*r);
        for (auto& f : r->after) f();
        {
            std::lock_guard<std::mutex> g(done_mu);
            completed.store(r->value);
        }
        done_cv.notify_all();
    }
}

void watcher() {
    std::unique_lock<std::mutex> lk(replay_mu);
    for (;;) {
        if (parked_count <= 0) {
            watch_cv.wait(lk);
            continue;
        }
        watch_cv.wait_for(lk, std::chrono::milliseconds(1));
        settle();
    }
}

}  // namespace

void replay_start() {
    std::thread(retirer).detach();
    std::thread(watcher).detach();
}

uint64_t push_value() { return pushed.fetch_add(1) + 1; }

void retire_add(uint64_t value, uint64_t gpu, std::function<void()> after) {
    auto r = std::make_unique<Retire>();
    r->value = value;
    r->gpu = gpu;
    r->ready = true;
    if (after) r->after.push_back(std::move(after));
    {
        std::lock_guard<std::mutex> g(retire_mu);
        retire_q.push_back(std::move(r));
    }
    retire_cv.notify_one();
}

void force_parked() {
    if (parked_count > 0) drain();
}
void present_anchor() { ts_anchor_ns = host->ticks() * 32; }
int64_t draws_skipped() { return skipped.load(); }
int64_t draws_recorded() { return draws.load(); }

void submit(const uint64_t* handles, int n, uint64_t queue) {
    std::lock_guard<std::mutex> lk(replay_mu);
    memory_collect_written();   // (what the CPU wrote before this submit: the textures its draws sample are uploaded again)
    Queue& q = queues[queue];
    auto r = std::make_unique<Retire>();
    r->value = push_value();
    Pending p;
    p.value = r->value;
    p.handles.assign(handles, handles + std::max(n, 0));
    p.retire = r.get();
    {
        std::lock_guard<std::mutex> g(retire_mu);
        retire_q.push_back(std::move(r));
    }
    q.last_value = p.value;
    q.pending.push_back(std::move(p));
    if (q.pending.size() == 1) run(q, false);   // (a queue stopped at a wait keeps its later submits behind it)
    if (parked_count > 0) settle();       // (this submit's signals may be what another queue waits for)
    work_report();
}

int64_t work_clock() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

void work_add(Work kind, int64_t ns, int64_t amount) {
    std::lock_guard<std::mutex> g(work_mu);
    work.ns[kind] += ns, work.n[kind]++, work.amount[kind] += amount;
    work.longest[kind] = std::max(work.longest[kind], ns);
}

uint64_t fence_now() { return pushed.load(); }
uint64_t fence_of(uint64_t queue) {
    std::lock_guard<std::mutex> lk(replay_mu);
    const auto it = queues.find(queue);
    return it != queues.end() && it->second.last_value ? it->second.last_value : pushed.load();
}
uint64_t pushed_now() { return pushed.load(); }
uint64_t replayed_now() { return completed.load(); }

int wait_for(uint64_t fence, uint64_t timeout_ns) {
    if (fence == 0 || completed.load() >= fence) return 1;
    if (!timeout_ns) return 0;
    using clock = std::chrono::steady_clock;
    const auto start = clock::now();
    uint64_t forced_at = 0;
    std::unique_lock<std::mutex> lk(done_mu);
    for (;;) {
        if (completed.load() >= fence) return 1;
        const uint64_t waited = (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(clock::now() - start).count();
        if (waited >= timeout_ns) return 0;
        if (parked_count.load() > 0 && waited - forced_at >= 3'000'000) {
            // (a queue stopped at a wait holds the fence back: it goes on past it, as the Vulkan back end's after 3 ms)
            lk.unlock();
            {
                std::lock_guard<std::mutex> g(replay_mu);
                force_parked();
            }
            forced_at = waited;
            lk.lock();
            continue;
        }
        done_cv.wait_for(lk, std::chrono::nanoseconds(std::min<uint64_t>(timeout_ns - waited, 1'000'000)));
    }
}

void finish() { wait_for(pushed.load(), UINT64_MAX); }

void event_signal(uint64_t gpu, uint32_t value) {
    std::lock_guard<std::mutex> lk(replay_mu);
    events[gpu] = value;   // (the host wrote the memory already)
    if (parked_count > 0) settle();
}

}  // namespace d3d
