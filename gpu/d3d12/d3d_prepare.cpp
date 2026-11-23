// (longshot) The one-time preparation on the Direct3D 12 back end (docs/d3d12.md section 3.5): every program of the game's shader
// list translated ahead of play into the program cache (d3d_progcache.cpp), so that a draw finds its program kept instead of
// waiting for its translation. The list is longshot_shaders.bin beside the game, which the build writes from the game's
// archives (nx2/shader_census.py): each stage's control section and code area, and which stages make each program; the
// Vulkan back end's precompile reads the same file. RX_D3D12_PREPARE=1: on a thread of its own from the start of the run, the
// translations' back halves on the workers, while the game starts; its progress logged. A program kept already is only looked
// up, so a second run reads the list and translates what is new.
//
// Each program is translated for the state a draw has when nothing is bound (d3d_shader.cpp prepare_program): float vertex
// inputs and colour outputs, each texture as its stage reads it; a draw takes that variant while its textures answer the same
// (still_valid), else translates its own. The game's skinned models read their bone indices as unsigned integers from vertex
// attributes 6 and 7, so a vertex program that reads those is also made that way (as the Vulkan back end's seed_program); and
// most of its models store attributes 1 and 2 as packed signed normalized 10:10:10:2, so one that reads both is also made with
// them so, and that with its bone variants (prepare_variants). A
// compute stage's c0 is laid out from its own control section, its buffer tables holding buffers' addresses as in play. A
// mesh program is keyed as a draw of it with float colour outputs (no per-primitive map: the game's list has none), its two
// halves let go once both are made. Left to play: a program whose translation asks whether any other constant-buffer word
// holds a storage buffer's address (the bound state's answer, which a draw does not ask again), and one that fails here (a
// draw's state may translate it). Its progress shows over the game in a corner (vk_menu.cpp menu_shader_progress), short of
// 100 % until the last back halves are made, then "Shaders prepared" for a few seconds.
#include "d3d_prepare.h"

#include <algorithm>
#include <chrono>
#include <cstring>
#include <deque>
#include <memory>
#include <thread>

#include "d3d_internal.h"
#include "d3d_shader.h"
#include "d3d_ui.h"   // (menu_prepare_progress: the note over the game)
#include "../vk/vk_paths.h"

namespace d3d {

bool seed_list_read(FILE* f, SeedList* out) {
    out->stages.clear(), out->programs.clear(), out->why.clear();
    char magic[8];
    uint32_t n[2];
    if (_fseeki64(f, 0, SEEK_SET) || fread(magic, 1, 8, f) != 8 || std::memcmp(magic, "HKSEED01", 8) || fread(n, 4, 2, f) != 2)
        return out->why = "not a shader list (no HKSEED01 head)", false;
    if (n[0] > (1u << 20) || n[1] > (1u << 20)) return out->why = "more programs or stages than a game has", false;
    out->stages.resize(n[1]);
    int64_t at = 16;
    for (SeedStage& s : out->stages) {
        uint8_t h[20];
        if (_fseeki64(f, at, SEEK_SET) || fread(h, 1, sizeof h, f) != sizeof h) return out->why = "its stages cut short", false;
        std::memcpy(&s.key, h, 8), std::memcpy(&s.stage, h + 8, 4);
        std::memcpy(&s.control_bytes, h + 12, 4), std::memcpy(&s.code_bytes, h + 16, 4);
        if (s.control_bytes > (1u << 16) || s.code_bytes > (16u << 20)) return out->why = "a stage larger than a game's", false;
        s.at = at + (int64_t)sizeof h;
        at = s.at + s.control_bytes + s.code_bytes;
    }
    if (_fseeki64(f, at, SEEK_SET)) return out->why = "its programs cut short", false;
    out->programs.resize(n[0]);
    for (std::vector<uint32_t>& p : out->programs) {
        uint32_t c = 0;
        if (fread(&c, 4, 1, f) != 1) return out->why = "its programs cut short", false;
        if (c == 0 || c > 8) return out->why = "a program of no stages, or of more than 8", false;
        p.resize(c);
        if (fread(p.data(), 4, c, f) != c) return out->why = "its programs cut short", false;
        for (const uint32_t i : p)
            if (i >= n[1]) return out->why = "a program's stage past the list's", false;
    }
    return true;
}

namespace {

/// The back halves in flight at the most: each holds a program's translation until its worker has made it (memory, not time:
/// the workers take them as they come)
constexpr size_t kFlight = 16;

struct Counts {
    size_t looked = 0;            // programs of the list looked at
    size_t queued = 0, kept = 0;  // variants translated here; variants the cache (or this run) had already
    size_t made = 0, unmade = 0;  // back halves done: whole (kept), failed (not kept)
    size_t failed = 0, asks = 0, mesh = 0, odd = 0, bones = 0, snorm = 0;   // (mesh: mesh programs translated, of queued)
};

/// The variants of one program asked of prepare_program, `one(inputs)` each, in order: the plain one, then its bone ones (1, 2)
/// while the one before was translated here (none past one that reads nothing more, one left to play, or one kept, whose bone
/// variants are likewise); then the same from its SNORM one (kPrepareSnorm), unless the plain one is neither translated nor
/// kept (left to play, or not one: so would they be). Kept, the SNORM ones are still looked up: a cache prepared before them
/// has none. kNoCache ends it. What the plain one did, or kNoCache
template <class F>
Prepared prepare_variants(F one) {
    Prepared first = Prepared::kQueued;
    for (const int snorm : {0, kPrepareSnorm}) {
        for (int bones = 0; bones < 3; bones++) {
            const Prepared r = one(snorm | bones);
            if (!snorm && !bones) first = r;
            if (r == Prepared::kNoCache) return r;
            if (r != Prepared::kQueued) break;
        }
        if (first != Prepared::kQueued && first != Prepared::kKept) break;
    }
    return first;
}

void run() {
    thread_named(L"prepare");
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL);
    const auto t0 = std::chrono::steady_clock::now();
    const auto seconds = [&] { return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(); };
    const std::string path = mkwvk::game_folder_path() + "longshot_shaders.bin";
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) {
        logf("d3d12: the preparation: no shader list at %s (the build writes it from the game: nx2/shader_census.py)", path.c_str());
        return;
    }
    SeedList list;
    if (!seed_list_read(f, &list)) {
        fclose(f);
        logf("d3d12: the preparation: %s does not read: %s", path.c_str(), list.why.c_str());
        return;
    }
    // (the compute programs first: a dispatch waits for its program's translation, where a draw whose program is still being
    // made may be left out meanwhile (RX_D3D12_PIPE_SKIP): theirs are the waits play feels most. Then the mesh programs, each
    // the longest to translate, its draws left out meanwhile)
    std::vector<uint32_t> order;
    order.reserve(list.programs.size());
    for (int pass = 0; pass < 3; pass++)
        for (uint32_t i = 0; i < (uint32_t)list.programs.size(); i++) {
            bool compute = false, mesh = false;
            for (const uint32_t k : list.programs[i]) compute |= list.stages[k].stage == 5, mesh |= list.stages[k].stage == 7;
            if ((compute ? 0 : mesh ? 1 : 2) == pass) order.push_back(i);
        }
    logf("d3d12: the preparation: %zu programs of %zu stages in %s, each translated into the program cache unless it is kept "
         "already",
         list.programs.size(), list.stages.size(), path.c_str());
    const int64_t total = (int64_t)list.programs.size();
    menu_prepare_progress(0, total, false);
    Counts c;
    std::deque<std::unique_ptr<Program>> flight;
    // (the back halves done let go, whichever end first: a mesh program's once its native half is made too, which writes into
    // it; while more than most are in flight, a moment waited and they looked at again. Not the oldest waited for: the first
    // run did, and a program a worker took seconds over held this thread while the other workers ran dry. job_wait_for, not
    // program_wait: this thread's waits are not the replay's)
    const auto settle = [&](size_t most) {
        for (;;) {
            for (auto it = flight.begin(); it != flight.end();)
                if (program_made(**it) && job_done((*it)->mesh_native_making)) {
                    (*it)->failed ? c.unmade++ : c.made++;
                    it = flight.erase(it);
                } else {
                    ++it;
                }
            if (flight.size() <= most) return;
            const Program& oldest = *flight.front();
            (void)job_wait_for(program_made(oldest) ? oldest.mesh_native_making : oldest.making, 2);
        }
    };
    std::vector<uint8_t> bytes[8];
    PrepareStage stages[8];
    double told_at = 0.0;
    bool stopped = false;
    for (const uint32_t i : order) {
        const std::vector<uint32_t>& prog = list.programs[i];
        bool read = true;
        for (size_t k = 0; k < prog.size() && read; k++) {
            const SeedStage& s = list.stages[prog[k]];
            bytes[k].resize((size_t)s.control_bytes + s.code_bytes);
            read = s.control_bytes >= 0xd8 && !_fseeki64(f, s.at, SEEK_SET) &&
                   fread(bytes[k].data(), 1, bytes[k].size(), f) == bytes[k].size();
            stages[k] = {bytes[k].data(), bytes[k].data() + s.control_bytes, s.code_bytes};
        }
        c.looked++;
        menu_prepare_progress(std::min((int64_t)c.looked, total - 1), total, false);   // (all looked at: settle's wait still to come)
        if (!read) {
            c.odd++;
            continue;
        }
        stopped = prepare_variants([&](int inputs) {
            std::unique_ptr<Program> p;
            const Prepared r = prepare_program(stages, prog.size(), inputs, &p);
            switch (r) {
            case Prepared::kQueued:
                c.queued++, c.bones += (inputs & 3) != 0, c.snorm += (inputs & kPrepareSnorm) != 0, c.mesh += p->mesh;
                flight.push_back(std::move(p));
                settle(kFlight);
                break;
            case Prepared::kKept: c.kept++; break;
            case Prepared::kFailed: c.failed++; break;
            case Prepared::kAsksState: c.asks++; break;
            case Prepared::kNotOne: c.odd++; break;
            case Prepared::kNoCache: case Prepared::kNoVariant: break;
            }
            return r;
        }) == Prepared::kNoCache;
        if (stopped) break;
        if (seconds() - told_at >= 5.0) {
            told_at = seconds();
            logf("d3d12: the preparation: %zu of %zu programs looked at, %zu variants translated (%zu of them for bone "
                 "indices, %zu for packed attributes 1 and 2), %zu kept already, %zu left to play; %.0f s",
                 c.looked, list.programs.size(), c.queued, c.bones, c.snorm, c.kept, c.failed + c.asks, told_at);
        }
    }
    settle(0);
    fclose(f);
    if (stopped) {
        menu_prepare_progress(0, 0, false);   // (nothing kept: the note goes)
        logf("d3d12: the preparation: the program cache is off (RX_D3D12_NO_PROGRAM_CACHE, or no Mesa): nothing to keep it in");
        return;
    }
    menu_prepare_progress(total, total, true);
    logf("d3d12: the preparation: done in %.0f s: of %zu programs, %zu variants translated into the program cache (%zu for "
         "bone indices, %zu for packed attributes 1 and 2, %zu mesh programs; %zu failed in their back half, not kept), %zu "
         "kept already; left to play: %zu that ask whether a constant-buffer word is a storage buffer's address, %zu that fail "
         "with nothing bound; %zu not as the game's",
         seconds(), list.programs.size(), c.made + c.unmade, c.bones, c.snorm, c.mesh, c.unmade, c.kept, c.asks, c.failed,
         c.odd);
}

}  // namespace

void prepare_start() {
    if (!env_on("RX_D3D12_PREPARE")) return;
    std::thread(run).detach();   // (Longshot leaves through ExitProcess: a run cut short leaves its last record to be cut off)
}

}  // namespace d3d
