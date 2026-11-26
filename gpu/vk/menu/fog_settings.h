#pragma once

// The Fog page's state and live environment-palette edits. Included once by menu/fog.cpp; the game-free fixture
// includes the same implementation over a sparse host stand-in.
#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#ifdef _WIN32
#include <windows.h>
#else
#include <dlfcn.h>
#include <cerrno>
#include <fcntl.h>
#include <unistd.h>
#endif

namespace mkwvk::fog_settings {

enum Layer : size_t { ground, sky, layer_count };
enum Field : size_t {
    enabled, near_density, far_density, noise, mie, rayleigh, absorption, emission, field_count
};

constexpr int legacy_signed_loaded = -1001;
constexpr int density_loaded = -1;
constexpr int optical_loaded = -1;
constexpr int absorption_loaded = -11;
struct FieldSpec {
    uint64_t offset, presence;
    int minimum, maximum;
    double fine;
};
constexpr FieldSpec fields[] = {
    {0, 0, -1, 1, 0},
    {0x8c, 0xa9, density_loaded, 2000, 0.1},
    {0x68, 0xac, density_loaded, 2000, 0.1},
    {0x98, 0xb1, optical_loaded, 300, 0.01},
    {0x88, 0xaf, optical_loaded, 50, 0.1},
    {0x9c, 0xb2, optical_loaded, 50, 0.1},
    {0x48, 0xb3, absorption_loaded, 30, 0.1},
    {0x64, 0xb5, optical_loaded, 50, 0.1},
};
static_assert(std::size(fields) == field_count);

using Profile = std::array<int, field_count>;
constexpr Profile defaults = [] {
    Profile profile{};
    for (size_t i = 0; i < profile.size(); ++i) profile[i] = fields[i].minimum;
    return profile;
}();

using Profiles = std::array<Profile, layer_count>;
enum Preset : int {
    games_preset,
    less_close_fog_preset,
    clear_ground_preset,
    clear_sky_preset,
    fully_clear_preset,
    custom_preset,
    preset_count,
};

int master = 0;
int selected_preset = games_preset;
int use_global = 1;
Profiles profiles{defaults, defaults};
Profiles global_profiles{defaults, defaults};
std::map<std::string, Profiles> area_profiles;
std::string area;
bool apply_requested = false;
bool config_dirty = false;
bool save_failed = false;
bool config_authoritative = false;
int64_t dirty_at = 0;
int64_t retry_save_at = 0;
constexpr int64_t save_retry_delay = 1'000'000'000;

// The fixture changes a target after a field read to prove the immediate identity checks below reject it. The real
// game can still change it after that final check; closing that interval needs synchronization with resource lifetime.
#ifdef FOG_SETTINGS_TEST_HOOKS
inline void (*write_revalidate_hook)(uint64_t) = nullptr;
#endif
inline void before_write_revalidate(uint64_t address) {
#ifdef FOG_SETTINGS_TEST_HOOKS
    if (write_revalidate_hook) write_revalidate_hook(address);
#else
    (void)address;
#endif
}

template<class T> bool read(uint64_t address, T& out) {
    // menu_tick runs on the presenting thread while the game's resource threads can free or reuse palette storage.
    // The guest window itself lives for the process, so keep guest offsets rather than host pointers and let a failed
    // or changed Target::matches() reject storage whose resource identity changed during a transition.
    if (!host || !host->guest_base || !host->guest_size) return false;
    const auto size = host->guest_size();
    if (size < sizeof(T) || address > size - sizeof(T)) return false;
#ifdef _WIN32
    SIZE_T got = 0;
    return ReadProcessMemory(GetCurrentProcess(), host->guest_base() + address, &out, sizeof(T), &got) && got == sizeof(T);
#else
    // On Linux the guest window is one readable mapping; returned pages read as zero (host/hos_main.c).
    std::memcpy(&out, host->guest_base() + address, sizeof(T));
    return true;
#endif
}

template<class T> bool write(uint64_t address, const T& value) {
    if (!host || !host->guest_base || !host->guest_size) return false;
    const auto size = host->guest_size();
    if (size < sizeof(T) || address > size - sizeof(T)) return false;
    auto* target = host->guest_base() + address;
#ifdef _WIN32
    SIZE_T wrote = 0;
    if (!WriteProcessMemory(GetCurrentProcess(), target, &value, sizeof(T), &wrote) || wrote != sizeof(T)) return false;
#else
    std::memcpy(target, &value, sizeof(T));
#endif
    if (host->mark_written) host->mark_written(target, sizeof(T));
    return true;
}

double multiplier_value(int position) { return double(std::clamp(position, 0, 2000)) / 100; }
double tenths_value(int position, int minimum, int maximum) {
    return double(std::clamp(position, minimum, maximum)) / 10;
}

int normalized_profile_value(size_t field, int value);
bool normalize_profiles(Profiles& saved);

std::filesystem::path config_path() {
    const std::string options = options_path();
    if (options.empty()) return {};
    const std::u8string utf8(reinterpret_cast<const char8_t*>(options.data()), options.size());
    return std::filesystem::path(utf8).parent_path() / "fog_settings.ini";
}

void write_profiles(std::ostream& out, const Profiles& saved) {
    for (const auto& profile : saved)
        for (const int value : profile) out << ' ' << value;
}

bool read_profiles(std::istream& in, Profiles& saved) {
    for (auto& profile : saved)
        for (int& value : profile)
            if (!(in >> value)) return false;
    return true;
}

int64_t config_now() {
    return host && host->now_ns ? host->now_ns() : 0;
}

void mark_dirty() {
    config_dirty = true;
    dirty_at = config_now();
}

void load_config(bool has_legacy_rows = false) {
    const auto migrated = profiles;
    global_profiles = migrated;
    const auto path = config_path();
    std::ifstream in(path);
    std::string key;
    int version = 0;
    const bool valid = in >> key >> version && key == "version" && version == 1;
    // With no legacy rows, there is no shared state to retain, even before the first edit.
    config_authoritative = valid || !has_legacy_rows;
    if (valid) {
        while (in >> key) {
            if (key == "master") {
                int value = 0;
                if (!(in >> value)) break;
                master = value != 0;
            } else if (key == "preset") {
                int value = games_preset;
                if (!(in >> value)) break;
                selected_preset = std::clamp(value, int(games_preset), int(custom_preset));
            } else if (key == "use_global") {
                int value = 1;
                if (!(in >> value)) break;
                use_global = value != 0;
            } else if (key == "global") {
                Profiles saved;
                if (!read_profiles(in, saved)) break;
                global_profiles = saved;
            } else if (key == "area") {
                std::string name;
                Profiles saved;
                if (!(in >> std::quoted(name)) || !read_profiles(in, saved)) break;
                if (!name.empty() && name.size() < 100) area_profiles[std::move(name)] = saved;
            } else {
                std::getline(in, key);
            }
        }
    } else if (has_legacy_rows) {
        if (migrated != Profiles{defaults, defaults} && selected_preset == games_preset) {
            // Before presets and per-area storage, these rows were one global Custom profile.
            selected_preset = custom_preset;
            use_global = 1;
        }
        // Establish the dedicated file before dropping legacy rows from the shared options file.
        mark_dirty();
    }
    bool normalized = normalize_profiles(global_profiles);
    for (auto& [name, saved] : area_profiles) normalized |= normalize_profiles(saved);
    if (normalized) mark_dirty();
    profiles = use_global ? global_profiles : Profiles{defaults, defaults};
}

void flush_config(int64_t now = config_now()) {
    if (!config_dirty || now < retry_save_at) return;
    const auto path = config_path();
    if (path.empty()) {
        save_failed = true;
        retry_save_at = now + save_retry_delay;
        return;
    }
    auto temp = path;
#ifdef _WIN32
    temp += L".tmp." + std::to_wstring(GetCurrentProcessId());
#else
    temp += ".tmp." + std::to_string((long long)getpid());
#endif
    std::ofstream out(temp, std::ios::trunc);
    out << "version 1\nmaster " << (master != 0) << "\npreset " << selected_preset << "\nuse_global " << (use_global != 0) << "\nglobal";
    write_profiles(out, global_profiles);
    out << '\n';
    for (const auto& [name, saved] : area_profiles) {
        out << "area " << std::quoted(name);
        write_profiles(out, saved);
        out << '\n';
    }
    out.close();
    bool moved = !!out;
#ifdef _WIN32
    if (moved) moved = MoveFileExW(temp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
    const unsigned error = moved ? 0 : (unsigned)GetLastError();
    if (!moved) DeleteFileW(temp.c_str());
#else
    std::error_code error;
    if (moved) std::filesystem::rename(temp, path, error), moved = !error;
    if (!moved) std::filesystem::remove(temp, error);
#endif
    save_failed = !moved;
    if (moved) {
        config_dirty = false;
        config_authoritative = true;
        retry_save_at = 0;
        return;
    }
    retry_save_at = now + save_retry_delay;
#ifdef _WIN32
    logf("fog: could not save settings (Windows error %u)", error);
#else
    logf("fog: could not save settings");
#endif
}

constexpr uint64_t guest_end = 0x8000000000ull;
constexpr uint64_t resource_start = guest_end - 0x100000000ull;
constexpr uint64_t palette_type = 0x84c12f90;
constexpr uint64_t layer_type = 0x84c133e0;

enum class TargetKind { palette, ground, sky };
struct Target {
    using Header = std::array<uint64_t, 7>;
    uint64_t root = 0, child = 0, link = 0;
    Header root_header{}, child_header{};
    TargetKind kind = TargetKind::palette;

    uint64_t address() const { return child ? child : root; }
    bool operator==(const Target&) const = default;
    // A palette can disappear between menu ticks. Its full resource headers, root-to-child link and child address are
    // the identity token; reuse at the same guest address must match all of them before any field is restored or edited.
    bool matches() const {
        Header header;
        if (!read(root, header) || header != root_header) return false;
        if (!child) return true;
        uint64_t current = 0;
        return read(root + link, current) && current == child && read(child, header) && header == child_header;
    }
};

std::vector<Target> targets, discovered;
std::unordered_set<uint64_t> shared_children;
uint64_t scan_cursor = 0;
int64_t scan_at = 0;

void capture_child(const Target& root, uint64_t link, TargetKind kind) {
    auto target = root;
    if (!read(root.root + link, target.child) || target.child < resource_start || target.child >= guest_end ||
        !read(target.child, target.child_header) || target.child_header[0] != layer_type) return;
    target.link = link;
    target.kind = kind;
    discovered.push_back(target);
}

void capture_root(uint64_t address) {
    Target root;
    root.root = address;
    if (!read(address, root.root_header) || root.root_header[0] != palette_type ||
        root.root_header[6] != address + 0x2a8) return;
    discovered.push_back(root);
    capture_child(root, 0x40, TargetKind::ground);
    capture_child(root, 0x48, TargetKind::sky);
}

void finish_scan(int64_t now) {
    // A scan is deliberately time-sliced and can miss a palette while the game is changing resource mappings. Keep a
    // previously found target when its complete identity still matches; dropping it for one pass would make apply() restore
    // the game's value, only to rediscover and override it again on the next pass. Relinked or reused storage still fails
    // matches() and is discarded immediately.
    for (const auto& target : targets)
        if (target.matches() && std::ranges::find(discovered, target) == discovered.end()) discovered.push_back(target);

    // Keep each live palette link as evidence of the child's lifetime, even if the child is edited only once.
    std::unordered_set<uint64_t> ground_children;
    shared_children.clear();
    for (const auto& target : discovered)
        if (target.kind == TargetKind::ground) ground_children.insert(target.child);
    for (const auto& target : discovered)
        if (target.kind == TargetKind::sky && ground_children.contains(target.child)) shared_children.insert(target.child);
    targets.swap(discovered);
    discovered.clear();
    scan_cursor = 0;
    scan_at = now + 250'000'000;
    apply_requested = true;
}

void scan_step(int64_t now) {
    if (!host || !host->guest_base || !host->guest_size || host->guest_size() <= resource_start) {
        scan_cursor = 0;
        scan_at = now + 250'000'000;
        return;
    }
    const auto* base = host->guest_base();
    const uint64_t limit = std::min<uint64_t>(host->guest_size(), guest_end);
    static std::vector<uint64_t> words((2u << 20) / sizeof(uint64_t));
    const auto deadline = (host->now_ns ? host->now_ns() : now) + 1'500'000;
    int reads = 0;
#ifdef _WIN32
    for (int regions = 0; regions < 64 && reads < 8 && scan_cursor < limit; ++regions) {
        if (regions && host->now_ns && host->now_ns() >= deadline) break;
        MEMORY_BASIC_INFORMATION info{};
        const auto* current = base + scan_cursor;
        if (!VirtualQuery(current, &info, sizeof info)) {
            scan_cursor = limit;
            break;
        }
        const auto end = reinterpret_cast<uintptr_t>(info.BaseAddress) + info.RegionSize;
        if (end <= reinterpret_cast<uintptr_t>(current)) {
            scan_cursor = limit;
            break;
        }
        const uint64_t high = std::min<uint64_t>(limit, end - reinterpret_cast<uintptr_t>(base));
        const auto protect = info.Protect & 0xff;
        if (info.State != MEM_COMMIT || info.Protect & PAGE_GUARD ||
            (protect != PAGE_READWRITE && protect != PAGE_WRITECOPY &&
             protect != PAGE_EXECUTE_READWRITE && protect != PAGE_EXECUTE_WRITECOPY)) {
            scan_cursor = high;
            continue;
        }
        const auto bytes = std::min<uint64_t>(high - scan_cursor, words.size() * sizeof(uint64_t));
        SIZE_T got = 0;
        if (ReadProcessMemory(GetCurrentProcess(), current, words.data(), bytes, &got) && got == bytes) {
            for (size_t i = 0; i < bytes / sizeof(uint64_t); ++i)
                if (words[i] == palette_type) capture_root(scan_cursor + i * sizeof(uint64_t));
        }
        scan_cursor += bytes;
        ++reads;
    }
#else
    // The shared guest memfd's holes acquire real pages when read. Seek its data extents; for an
    // anonymous window, pagemap identifies present or swapped pages without faulting empty ones in.
    using MemfdFn = int (*)();
    const auto memfd_fn = reinterpret_cast<MemfdFn>(dlsym(RTLD_DEFAULT, "hos_posix_guest_memfd"));
    int memfd = memfd_fn ? memfd_fn() : -1;
    static const int pagemap = open("/proc/self/pagemap", O_RDONLY | O_CLOEXEC);
    while (reads < 8 && scan_cursor < limit) {
        uint64_t high = limit;
        if (memfd >= 0) {
            const auto data = lseek(memfd, static_cast<off_t>(scan_cursor), SEEK_DATA);
            if (data < 0) {
                if (errno == ENXIO) { scan_cursor = limit; break; }
                memfd = -1;
                continue;
            }
            scan_cursor = static_cast<uint64_t>(data);
            if (scan_cursor >= limit) break;
            const auto hole = lseek(memfd, data, SEEK_HOLE);
            if (hole <= data) { memfd = -1; continue; }
            high = std::min<uint64_t>(limit, static_cast<uint64_t>(hole));
        } else {
            std::array<uint64_t, 512> entries{};
            const uint64_t page = reinterpret_cast<uintptr_t>(base + scan_cursor) / 4096;
            const size_t count = std::min<uint64_t>(entries.size(), (limit - scan_cursor + 4095) / 4096);
            const size_t bytes = count * sizeof(uint64_t);
            if (pagemap < 0 || pread(pagemap, entries.data(), bytes, static_cast<off_t>(page * sizeof(uint64_t))) != static_cast<ssize_t>(bytes)) {
                scan_cursor = limit;
                break;
            }
            for (size_t i = 0; i < count; ++i) {
                if (!(entries[i] & ((uint64_t{1} << 63) | (uint64_t{1} << 62)))) continue;
                const uint64_t address = scan_cursor + i * 4096;
                const size_t page_bytes = std::min<uint64_t>(4096, limit - address);
                std::memcpy(words.data(), base + address, page_bytes);
                for (size_t j = 0; j < page_bytes / sizeof(uint64_t); ++j)
                    if (words[j] == palette_type) capture_root(address + j * sizeof(uint64_t));
            }
            scan_cursor += count * 4096;
            ++reads;
            if (host->now_ns && host->now_ns() >= deadline) break;
            continue;
        }
        const auto bytes = std::min<uint64_t>(high - scan_cursor, words.size() * sizeof(uint64_t));
        std::memcpy(words.data(), base + scan_cursor, bytes);
        for (size_t i = 0; i < bytes / sizeof(uint64_t); ++i)
            if (words[i] == palette_type) capture_root(scan_cursor + i * sizeof(uint64_t));
        scan_cursor += bytes;
        ++reads;
        if (host->now_ns && host->now_ns() >= deadline) break;
    }
#endif
    if (scan_cursor >= limit) finish_scan(now);
}

struct SavedWrite {
    Target target;
    uint32_t original = 0, applied = 0;
    uint8_t width = 0;
    bool presence = false;
};
std::unordered_map<uint64_t, SavedWrite> written;

bool read_value(uint64_t address, uint8_t width, uint32_t& value) {
    if (width == 4) return read(address, value);
    uint8_t byte = 0;
    if (!read(address, byte)) return false;
    value = byte;
    return true;
}

bool write_value(uint64_t address, uint8_t width, uint32_t value) {
    return width == 4 ? write(address, value) : write(address, static_cast<uint8_t>(value));
}

bool has_live_reference(const Target& target) {
    if (target.matches()) return true;
    if (!target.child) return false;
    // A different live palette can still identify the same child allocation after the first link is gone.
    const auto same_live_child = [&](const Target& candidate) {
        return candidate.child == target.child && candidate.child_header == target.child_header && candidate.matches();
    };
    return std::ranges::any_of(targets, same_live_child) || std::ranges::any_of(discovered, same_live_child);
}

uint32_t loaded(uint64_t address, uint32_t current) {
    const auto saved = written.find(address);
    if (saved == written.end()) return current;
    const auto& change = saved->second;
    if (!has_live_reference(change.target)) return current;
    if (change.presence)
        return ((change.applied ^ current) & 1) ? current : (current & ~1u) | (change.original & 1);
    return change.applied == current ? change.original : current;
}

uint64_t layer_parent(uint64_t address) {
    // Resource inheritance resolves a parent through the child's handle link and matching generation.
    uint64_t handle = 0, link = 0, found = 0, type = 0;
    uint32_t generation = 0, linked_generation = 0;
    if (!read(address + 0x10, handle) || !handle || !read(address + 0x18, link) || !link ||
        !read(address + 0x20, generation) || !read(link + 0xc, linked_generation) ||
        generation != linked_generation || !read(link, found) || found < resource_start || found >= guest_end ||
        !read(found, type) || type != layer_type) return 0;
    return found;
}

bool effective_original_float(const Target& target, size_t index, float& result) {
    const auto& field = fields[index];
    uint64_t address = target.address();
    uint32_t bits = 0;
    for (int depth = 0; depth < 8; ++depth) {
        uint32_t presence = 0;
        if (!read_value(address + field.offset, 4, bits) ||
            !read_value(address + field.presence, 1, presence)) return false;
        bits = loaded(address + field.offset, bits);
        presence = loaded(address + field.presence, presence);
        if (presence & 1) break;
        const auto parent = layer_parent(address);
        if (!parent || parent == address) break;
        address = parent;
    }
    result = std::bit_cast<float>(bits);
    return std::isfinite(result);
}

struct Edit {
    const Target* target = nullptr;
    uint32_t value = 0;
    uint8_t width = 0;
    uint64_t requires_value_at = 0;
};
using Edits = std::map<uint64_t, Edit>;

void add_edit(Edits& edits, const Target& target, unsigned offset, uint32_t value, uint8_t width, unsigned presence) {
    const auto address = target.address() + offset;
    edits.try_emplace(address, Edit{&target, value, width, 0});
    edits.try_emplace(target.address() + presence, Edit{&target, 1, 1, address});
}

void add_float(Edits& edits, const Target& target, size_t index, float value) {
    const auto& field = fields[index];
    add_edit(edits, target, (unsigned)field.offset, std::bit_cast<uint32_t>(value), 4, (unsigned)field.presence);
}

void add_scattering(Edits& edits, const Target& target, int strength) {
    float original_mie = 0, original_rayleigh = 0;
    if (!effective_original_float(target, mie, original_mie) ||
        !effective_original_float(target, rayleigh, original_rayleigh)) return;

    // The two native fields affect the same illuminated volume and are primarily distinguishable by colour in play.
    // Present one strength control, shifting both coefficients by the same amount so their palette-authored difference
    // (and therefore its hue balance) survives until an endpoint has to clamp it.
    original_mie = std::clamp(original_mie, 0.0f, 5.0f);
    original_rayleigh = std::clamp(original_rayleigh, 0.0f, 5.0f);
    const float target_mean = 5.0f - static_cast<float>(tenths_value(strength, 0, 50));
    const float delta = target_mean - (original_mie + original_rayleigh) * 0.5f;
    add_float(edits, target, mie, std::clamp(original_mie + delta, 0.0f, 5.0f));
    add_float(edits, target, rayleigh, std::clamp(original_rayleigh + delta, 0.0f, 5.0f));
}

Profiles named_preset(int preset) {
    Profiles result{defaults, defaults};
    switch (preset) {
    case less_close_fog_preset: result[ground][mie] = 30; break;
    case clear_ground_preset: result[ground][enabled] = 0; break;
    case clear_sky_preset: result[sky][enabled] = 0; break;
    case fully_clear_preset:
        result[ground][enabled] = 0;
        result[sky][enabled] = 0;
        break;
    default: break;
    }
    return result;
}

Profiles active_profiles() {
    return selected_preset == custom_preset ? profiles : named_preset(selected_preset);
}

Edits plan() {
    Edits edits;
    const auto active = active_profiles();
    if (!master && active[ground] == defaults && active[sky] == defaults) return edits;
    std::unordered_set<uint64_t> edited_children;
    for (const auto& target : targets) {
        if (!target.matches()) continue;
        if (target.kind == TargetKind::palette) {
            if (master) add_edit(edits, target, 0x24c, 0, 1, 0x264);
            else {
                if (active[ground][enabled] >= 0)
                    add_edit(edits, target, 0x24a, active[ground][enabled], 1, 0x26c);
                if (active[sky][enabled] >= 0)
                    add_edit(edits, target, 0x24b, active[sky][enabled], 1, 0x26e);
            }
            continue;
        }
        if (master || shared_children.contains(target.child) || !edited_children.insert(target.child).second) continue;
        const size_t layer = target.kind == TargetKind::ground ? ground : sky;
        const auto& profile = active[layer];
        for (size_t field = 0; field < field_count; ++field) {
            if (!fields[field].fine || profile[field] <= fields[field].minimum) continue;
            if (field == near_density || field == far_density) {
                float original = 0;
                if (effective_original_float(target, field, original))
                    add_float(edits, target, field, original * static_cast<float>(multiplier_value(profile[field])));
            } else if (field == noise) {
                float original = 0;
                if (effective_original_float(target, field, original))
                    add_float(edits, target, field, original * static_cast<float>(multiplier_value(profile[field])));
            } else if (field == mie) {
                add_scattering(edits, target, profile[field]);
            } else if (field == rayleigh) {
                // The Mie profile position owns the combined player-facing scattering control.
                continue;
            } else if (field == emission) {
                add_float(edits, target, field, static_cast<float>(tenths_value(profile[field], 0, 50)));
            } else if (field == absorption) {
                // The game's coefficient runs opposite to the effect players expect from a control named Absorption:
                // lower engine values remove more light. Reverse the same -1..3 interval so the menu's higher values
                // consistently mean stronger light absorption.
                add_float(edits, target, field,
                          static_cast<float>(tenths_value(20 - profile[field], -10, 30)));
            }
        }
    }
    return edits;
}

void apply() {
    const auto edits = plan();
    // Clear presence bits before restoring their underlying values.
    for (const bool presence : {true, false}) {
        std::erase_if(written, [&](const auto& entry) {
            const auto& [address, saved] = entry;
            if (saved.presence != presence || edits.contains(address)) return false;
            uint32_t value = 0;
            if (!has_live_reference(saved.target) || !read_value(address, saved.width, value)) return true;
            // Close the read/write window once more: the game may have freed or reused the resource after the read.
            before_write_revalidate(address);
            if (!has_live_reference(saved.target)) return true;
            if (presence) return !(value & 1) || write_value(address, 1, (value & ~1u) | (saved.original & 1));
            return value != saved.applied || write_value(address, saved.width, saved.original);
        });
    }
    // Publish a presence bit only after the value it enables has been written.
    for (const bool presence : {false, true}) {
        for (const auto& [address, edit] : edits) {
            if (presence != bool(edit.requires_value_at) || !edit.target->matches()) continue;
            uint32_t value = 0;
            if (!read_value(address, edit.width, value)) continue;
            if (presence) {
                const auto dependency = edits.find(edit.requires_value_at);
                uint32_t data = 0;
                if (dependency == edits.end() || !read_value(dependency->first, dependency->second.width, data) ||
                    data != dependency->second.value) continue;
            }
            const uint32_t desired = presence ? value | 1 : edit.value;
            if (value == desired) continue;
            const uint32_t original = loaded(address, value);
            before_write_revalidate(address);
            if (!edit.target->matches()) continue;
            if (write_value(address, edit.width, desired))
                written.insert_or_assign(address, SavedWrite{*edit.target, original, desired, edit.width, presence});
        }
    }
}

bool overrides() {
    const auto active = active_profiles();
    return master || active[ground] != defaults || active[sky] != defaults;
}

int normalized_profile_value(size_t field, int value) {
    if (value == fields[field].minimum) return value;
    if ((field == near_density || field == far_density) && value == legacy_signed_loaded) return density_loaded;
    if ((field == noise || field == mie || field == rayleigh || field == absorption || field == emission) &&
        value == legacy_signed_loaded)
        return fields[field].minimum;
    if (field == near_density || field == far_density) return std::clamp(value, 0, 2000);
    if (field == noise) return std::clamp(value, 0, 300);
    if (field == mie || field == rayleigh || field == emission) return std::clamp(value, 0, 50);
    if (field == absorption) return std::clamp(value, -10, 30);
    return std::clamp(value, fields[field].minimum, fields[field].maximum);
}

bool normalize_profiles(Profiles& saved) {
    bool changed = false;
    for (auto& profile : saved) {
        for (size_t field = 0; field < field_count; ++field) {
            const int value = normalized_profile_value(field, profile[field]);
            if (profile[field] == value) continue;
            profile[field] = value;
            changed = true;
        }
    }
    return changed;
}

bool normalize_profiles() {
    const bool changed = normalize_profiles(profiles);
    if (!changed) return false;
    if (use_global) global_profiles = profiles;
    else if (!area.empty()) area_profiles[area] = profiles;
    mark_dirty();
    return true;
}

std::string observe_area() {
    if (!host || !host->perf_info) return {};
    char area[100]{};
    int64_t movies[5]{};
    float pose[5]{};
    int has_pose = 0;
    host->perf_info(area, sizeof area, movies, pose, &has_pose);
    return area;
}

void request_scan(int64_t now) {
    scan_cursor = 0;
    discovered.clear();
    scan_at = now ? now : 1;
}

bool tick(int64_t now) {
    static int64_t next_sample = 0;
    static bool was_overridden = false;
    if (config_dirty) {
        // The renderer's scan clock can have a different epoch from the host's settings clock.
        const auto save_now = config_now();
        if (!dirty_at || save_now - dirty_at >= 250'000'000) flush_config(save_now);
    }
    bool changed = normalize_profiles();
    bool restart_scan = false;
    bool stop_scan = false;
    if (changed) apply_requested = true;
    if (now >= next_sample) {
        next_sample = now + 250'000'000;
        const auto observed = observe_area();
        changed = observed != area;
        if (changed) {
            area = observed;
            if (selected_preset == custom_preset && !use_global) {
                const auto saved = area_profiles.find(area);
                profiles = saved == area_profiles.end() ? Profiles{defaults, defaults} : saved->second;
            }
            apply_requested = true;
        }
        const bool wanted = overrides();
        restart_scan = wanted && (!was_overridden || changed);
        if (!wanted && was_overridden) {
            scan_cursor = scan_at = 0;
            stop_scan = true;
            apply_requested = true;
        }
        was_overridden = wanted;
    }
    if (!restart_scan) {
        if (overrides() && !scan_cursor && scan_at && now >= scan_at) {
            discovered.clear();
            scan_cursor = resource_start;
            scan_at = 0;
        }
        if (scan_cursor) scan_step(now);
    }
    if (apply_requested) {
        apply();
        apply_requested = false;
    }
    // Use any surviving owner found by a partial scan before discarding it on stop or area change.
    if (restart_scan) request_scan(now);
    else if (stop_scan) discovered.clear();
    return changed;
}

void master_changed() {
    mark_dirty();
    apply_requested = true;
}

void preset_changed() {
    selected_preset = std::clamp(selected_preset, int(games_preset), int(custom_preset));
    if (selected_preset == custom_preset) {
        if (use_global) profiles = global_profiles;
        else {
            const auto saved = area_profiles.find(area);
            profiles = saved == area_profiles.end() ? Profiles{defaults, defaults} : saved->second;
        }
    }
    mark_dirty();
    apply_requested = true;
    menu_redraw();
}

void global_changed() {
    use_global = use_global != 0;
    if (use_global) profiles = global_profiles;
    else {
        const auto saved = area_profiles.find(area);
        profiles = saved == area_profiles.end() ? Profiles{defaults, defaults} : saved->second;
    }
    mark_dirty();
    apply_requested = true;
    menu_redraw();
}

bool custom_ready() { return use_global || !area.empty(); }

void profile_changed(size_t layer, size_t field) {
    if (layer >= layer_count || field >= field_count) return;
    selected_preset = custom_preset;
    profiles[layer][field] = normalized_profile_value(field, profiles[layer][field]);
    if (use_global) global_profiles = profiles;
    else if (!area.empty()) area_profiles[area] = profiles;
    mark_dirty();
    apply_requested = true;
    menu_redraw();
}

void reset(size_t layer) {
    if (layer >= layer_count || profiles[layer] == defaults) return;
    profiles[layer] = defaults;
    if (use_global) global_profiles = profiles;
    else if (!area.empty()) {
        if (profiles == Profiles{defaults, defaults}) area_profiles.erase(area);
        else area_profiles[area] = profiles;
    }
    mark_dirty();
    apply_requested = true;
    menu_save_options();
    menu_redraw();
}

bool can_reset(size_t layer) {
    return selected_preset == custom_preset && custom_ready() && layer < layer_count && profiles[layer] != defaults;
}

} // namespace mkwvk::fog_settings
