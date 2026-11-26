// SPDX-License-Identifier: GPL-3.0-or-later
// The global Ground/Sky environment-fog edits over a sparse guest-window stand-in, without Vulkan or the game.
#define NOMINMAX
#define FOG_SETTINGS_TEST_HOOKS
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#endif

#include <array>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <string_view>

#include "vk_api.h"

namespace mkwvk {
static uint8_t* memory;
static int64_t clock_ns;
static std::string test_area = "KokiriForest_Adult";
static std::string test_options_file;
static unsigned writes, saves, save_errors;

static uint8_t* mock_base() { return memory; }
static uint64_t mock_size() { return 0x8000000000ull; }
static int64_t mock_now() { return clock_ns; }
static const char* mock_perf(char* out, int size, int64_t[5], float[5], int* has_pose) {
    std::snprintf(out, size, "%s", test_area.c_str());
    *has_pose = 0;
    return "fixture";
}
static void mock_written(const void*, uint64_t) { writes++; }
static MkwVkHost mock;
const MkwVkHost* host = &mock;
void logf(const char* format, ...) {
    if (std::string_view(format).starts_with("fog: could not save settings")) ++save_errors;
}
void menu_redraw() {}
void menu_save_options() { saves++; }
std::string options_path() { return test_options_file; }
} // namespace mkwvk

#include "menu/fog_settings.h"

namespace {
using namespace mkwvk;
using namespace mkwvk::fog_settings;

constexpr uint64_t root = resource_start + 0x10000;
constexpr uint64_t ground_child = resource_start + 0x20000;
constexpr uint64_t sky_child = resource_start + 0x30000;

template<class T> void put(uint64_t at, T value) { std::memcpy(memory + at, &value, sizeof value); }
template<class T> T get(uint64_t at) {
    T value{};
    assert(read(at, value));
    return value;
}

void commit(uint64_t at, uint64_t size) {
#ifdef _WIN32
    assert(VirtualAlloc(memory + at, size, MEM_COMMIT, PAGE_READWRITE));
#else
    assert(mprotect(memory + at, size, PROT_READ | PROT_WRITE) == 0);
#endif
}

void child_data(uint64_t address, float density) {
    put(address, layer_type);
    put(address + fields[near_density].offset, density);
    put(address + fields[far_density].offset, density * 2);
    put(address + fields[noise].offset, 0.75f);
    put(address + fields[mie].offset, 0.7f);
    put(address + fields[rayleigh].offset, 1.0f);
    put(address + fields[emission].offset, 1.6f);
    for (const auto& field : fields)
        if (field.presence) put(address + field.presence, uint8_t{1});
}

void palette_data(uint64_t root, uint64_t ground_child, uint64_t sky_child) {
    put(root, palette_type);
    put(root + 0x30, root + 0x2a8);
    put(root + 0x40, ground_child);
    put(root + 0x48, sky_child);
    put(root + 0x24c, uint8_t{1});
    put(root + 0x264, uint8_t{0});
    put(root + 0x24a, uint8_t{1});
    put(root + 0x24b, uint8_t{1});
    put(root + 0x26c, uint8_t{0});
    put(root + 0x26e, uint8_t{0});
}

} // namespace

int main(int argc, char** argv) {
    assert(argc == 2);
    test_options_file = (std::filesystem::path(argv[1]) / "longshot_options.ini").string();
    using namespace mkwvk;
    using namespace mkwvk::fog_settings;

    assert(fields[mie].minimum == optical_loaded && fields[mie].maximum == 50);
    assert(fields[rayleigh].minimum == optical_loaded && fields[rayleigh].maximum == 50);
    assert(fields[absorption].minimum == absorption_loaded && fields[absorption].maximum == 30);
    assert(fields[emission].minimum == optical_loaded && fields[emission].maximum == 50);
    assert(fields[noise].offset == 0x98 && fields[noise].presence == 0xb1);
    assert(fields[noise].minimum == optical_loaded && fields[noise].maximum == 300);
    assert(fields[near_density].minimum == density_loaded && fields[near_density].maximum == 2000);
    assert(fields[far_density].minimum == density_loaded && fields[far_density].maximum == 2000);

    mock.guest_base = mock_base;
    mock.guest_size = mock_size;
    mock.now_ns = mock_now;
    mock.perf_info = mock_perf;
    mock.mark_written = mock_written;
#ifdef _WIN32
    memory = static_cast<uint8_t*>(VirtualAlloc(nullptr, mock_size(), MEM_RESERVE, PAGE_READWRITE));
    assert(memory);
#else
    void* reserved = mmap(nullptr, mock_size(), PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    assert(reserved != MAP_FAILED);
    memory = static_cast<uint8_t*>(reserved);
#endif
    commit(root, 0x40000);
    child_data(ground_child, 0.25f);
    child_data(sky_child, 1.0f);
    palette_data(root, ground_child, sky_child);
    capture_root(root);
    targets = discovered;
    discovered.clear();
    assert(targets.size() == 3);

    // The master switch edits only the palette's own switch, then restores its value and non-explicit presence bit.
    master = 1;
    apply();
    assert(get<uint8_t>(root + 0x24c) == 0 && (get<uint8_t>(root + 0x264) & 1));
    assert(get<float>(ground_child + fields[near_density].offset) == 0.25f);
    master = 0;
    apply();
    assert(get<uint8_t>(root + 0x24c) == 1 && !(get<uint8_t>(root + 0x264) & 1));

    // Named presets are global and leave the stored Custom values untouched.
    const Profiles stored_custom = [] {
        Profiles value{defaults, defaults};
        value[sky][near_density] = 175;
        return value;
    }();
    profiles = global_profiles = stored_custom;
    selected_preset = less_close_fog_preset;
    preset_changed();
    assert(named_preset(less_close_fog_preset)[ground][mie] == 30);
    apply();
    assert(std::abs(get<float>(ground_child + fields[mie].offset) - 1.85f) < 0.0001f);
    assert(std::abs(get<float>(ground_child + fields[rayleigh].offset) - 2.15f) < 0.0001f);
    assert(get<float>(sky_child + fields[mie].offset) == 0.7f);
    selected_preset = clear_ground_preset;
    preset_changed();
    apply();
    assert(get<uint8_t>(root + 0x24a) == 0 && get<uint8_t>(root + 0x24b) == 1);
    selected_preset = clear_sky_preset;
    preset_changed();
    apply();
    assert(get<uint8_t>(root + 0x24a) == 1 && get<uint8_t>(root + 0x24b) == 0);
    selected_preset = fully_clear_preset;
    preset_changed();
    apply();
    assert(get<uint8_t>(root + 0x24a) == 0 && get<uint8_t>(root + 0x24b) == 0);
    selected_preset = games_preset;
    preset_changed();
    apply();
    assert(get<uint8_t>(root + 0x24a) == 1 && get<uint8_t>(root + 0x24b) == 1);
    selected_preset = custom_preset;
    preset_changed();
    assert(profiles == stored_custom);
    profiles = global_profiles = Profiles{defaults, defaults};

    // Layer Off is distinct from zero distance density; both overrides publish their presence bits.
    profiles[ground][enabled] = 0;
    profiles[ground][near_density] = 0;
    apply();
    assert(get<uint8_t>(root + 0x24a) == 0 && (get<uint8_t>(root + 0x26c) & 1));
    assert(get<float>(ground_child + fields[near_density].offset) == 0.0f);
    assert(get<float>(sky_child + fields[near_density].offset) == 1.0f);

    // Reset restores the layer switch, density data and their original non-explicit presence.
    reset(ground);
    apply();
    assert(saves == 1);
    assert(get<float>(ground_child + fields[near_density].offset) == 0.25f);
    assert(!(get<uint8_t>(root + 0x26c) & 1));

    // Both distance densities are relative to the game's effective value, including inheritance, and never compound.
    constexpr uint64_t ground_parent = resource_start + 0x38000;
    constexpr uint64_t parent_link = resource_start + 0x3f000;
    child_data(ground_parent, 0.5f);
    put(ground_child + fields[near_density].presence, uint8_t{0});
    put(ground_child + fields[far_density].presence, uint8_t{0});
    put(ground_parent + fields[noise].offset, 1.5f);
    put(ground_child + fields[noise].presence, uint8_t{0});
    put(ground_child + 0x10, uint64_t{1});
    put(ground_child + 0x18, parent_link);
    put(ground_child + 0x20, uint32_t{7});
    put(parent_link, ground_parent);
    put(parent_link + 0xc, uint32_t{7});
    targets.clear();
    discovered.clear();
    capture_root(root);
    targets = discovered;
    discovered.clear();
    profiles[ground][near_density] = 200;
    profiles[ground][far_density] = 200;
    profiles[ground][noise] = 50;
    apply();
    assert(get<float>(ground_child + fields[near_density].offset) == 1.0f);
    assert(get<float>(ground_child + fields[far_density].offset) == 2.0f);
    assert(get<float>(ground_child + fields[noise].offset) == 0.75f);
    profiles[ground][near_density] = -400;
    profiles[ground][far_density] = -400;
    profiles[ground][noise] = -400;
    assert(normalize_profiles());
    assert(profiles[ground][near_density] == 0);
    assert(profiles[ground][far_density] == 0);
    assert(profiles[ground][noise] == 0);
    apply();
    assert(get<float>(ground_child + fields[near_density].offset) == 0.0f);
    assert(get<float>(ground_child + fields[far_density].offset) == 0.0f);
    assert(get<float>(ground_child + fields[noise].offset) == 0.0f);
    profiles[ground][noise] = 500;
    profile_changed(ground, noise);
    assert(profiles[ground][noise] == 300);
    apply();
    assert(get<float>(ground_child + fields[noise].offset) == 4.5f);
    reset(ground);
    apply();
    assert(saves == 2);
    assert(get<float>(ground_child + fields[near_density].offset) == 0.25f);
    assert(get<float>(ground_child + fields[far_density].offset) == 0.5f);
    assert(get<float>(ground_child + fields[noise].offset) == 0.75f);
    assert(!(get<uint8_t>(ground_child + fields[near_density].presence) & 1));
    assert(!(get<uint8_t>(ground_child + fields[far_density].presence) & 1));
    assert(!(get<uint8_t>(ground_child + fields[noise].presence) & 1));

    // The compact optical scales normalize old saved positions immediately instead of retaining hidden ranges.
    profiles[sky][mie] = 500;
    profiles[sky][rayleigh] = -50;
    profiles[sky][noise] = legacy_signed_loaded;
    profiles[sky][absorption] = -50;
    profiles[sky][emission] = legacy_signed_loaded;
    assert(normalize_profiles());
    assert(profiles[sky][mie] == 50);
    assert(profiles[sky][rayleigh] == 0);
    assert(profiles[sky][noise] == optical_loaded);
    assert(profiles[sky][absorption] == -10);
    assert(profiles[sky][emission] == optical_loaded);
    profiles[sky][mie] = -50;
    profile_changed(sky, mie);
    assert(profiles[sky][mie] == 0);
    profiles[sky][rayleigh] = -50;
    profile_changed(sky, rayleigh);
    assert(profiles[sky][rayleigh] == 0);
    profiles[sky][mie] = 25;
    profiles[sky][rayleigh] = optical_loaded;
    profiles[sky][absorption] = 30;
    profiles[sky][emission] = 50;
    apply();
    assert(std::abs(get<float>(sky_child + fields[mie].offset) - 2.35f) < 0.0001f);
    assert(std::abs(get<float>(sky_child + fields[rayleigh].offset) - 2.65f) < 0.0001f);
    assert(get<float>(sky_child + fields[absorption].offset) == -1.0f);
    assert(get<float>(sky_child + fields[emission].offset) == 5.0f);
    profiles[sky][mie] = 0;
    apply();
    assert(std::abs(get<float>(sky_child + fields[mie].offset) - 4.85f) < 0.0001f);
    assert(get<float>(sky_child + fields[rayleigh].offset) == 5.0f);
    profiles[sky][mie] = 50;
    apply();
    assert(get<float>(sky_child + fields[mie].offset) == 0.0f);
    assert(std::abs(get<float>(sky_child + fields[rayleigh].offset) - 0.15f) < 0.0001f);
    profiles[sky][absorption] = -10;
    apply();
    assert(get<float>(sky_child + fields[absorption].offset) == 3.0f);

    // Custom can retain one global profile or separate profiles for each loaded area.
    profiles = global_profiles = Profiles{defaults, defaults};
    area_profiles.clear();
    area = "KokiriForest_Adult";
    use_global = 1;
    profiles[ground][near_density] = 250;
    profile_changed(ground, near_density);
    assert(selected_preset == custom_preset && global_profiles[ground][near_density] == 250);
    use_global = 0;
    global_changed();
    assert((profiles == Profiles{defaults, defaults}));
    profiles[ground][near_density] = 375;
    profile_changed(ground, near_density);
    assert(area_profiles.at("KokiriForest_Adult")[ground][near_density] == 375);
    area = "HyruleField_Adult";
    global_changed();
    assert((profiles == Profiles{defaults, defaults}));
    area = "KokiriForest_Adult";
    global_changed();
    assert(profiles[ground][near_density] == 375);
    use_global = 1;
    global_changed();
    assert(profiles[ground][near_density] == 250);

    // A target whose identity changes after a value read is neither edited nor restored through that stale identity.
    // The final identity-check-to-write interval remains a lifetime-synchronization question for the host.
    written.clear();
    put(root + 8, uint64_t{0});
    palette_data(root, ground_child, sky_child);
    targets.clear();
    discovered.clear();
    capture_root(root);
    targets = discovered;
    discovered.clear();
    profiles = {defaults, defaults};
    profiles[sky][enabled] = 0;
    write_revalidate_hook = +[](uint64_t) {
        write_revalidate_hook = nullptr;
        put(root + 8, uint64_t{0x1234});
    };
    apply();
    assert(get<uint8_t>(root + 0x24b) == 1 && written.empty());

    put(root + 8, uint64_t{0});
    targets.clear();
    discovered.clear();
    capture_root(root);
    targets = discovered;
    discovered.clear();
    apply();
    assert(get<uint8_t>(root + 0x24b) == 0);
    profiles[sky] = defaults;
    write_revalidate_hook = +[](uint64_t) {
        write_revalidate_hook = nullptr;
        put(root + 8, uint64_t{0x5678});
    };
    apply();
    assert(get<uint8_t>(root + 0x24b) == 0);
    assert(write_revalidate_hook == nullptr);
    assert(writes > 0);

    // The dedicated file keeps both the hidden global Custom profile and every area's Custom profile.
    selected_preset = custom_preset;
    use_global = 0;
    global_profiles = Profiles{defaults, defaults};
    global_profiles[sky][noise] = 225;
    area_profiles.clear();
    area_profiles["KokiriForest_Adult"] = Profiles{defaults, defaults};
    area_profiles["KokiriForest_Adult"][ground][mie] = 0;
    mark_dirty();
    flush_config();
    assert(!config_dirty && !save_failed);
    selected_preset = games_preset;
    use_global = 1;
    global_profiles = Profiles{defaults, defaults};
    area_profiles.clear();
    load_config();
    assert(selected_preset == custom_preset && use_global == 0);
    assert(global_profiles[sky][noise] == 225);
    assert(area_profiles.at("KokiriForest_Adult")[ground][mie] == 0);

    // A completed scan always schedules another, even after finding a palette and after three seconds.
    const auto scan = [](int64_t now) {
        discovered.clear();
        scan_cursor = resource_start;
        while (scan_cursor) scan_step(now);
    };
    scan(1'000'000'000);
    assert(scan_at == 1'250'000'000);
    constexpr uint64_t late_root = resource_start + 0x50000;
    constexpr uint64_t late_child = resource_start + 0x60000;
    commit(late_root, 0x20000);
    palette_data(late_root, 0, 0);
    scan(5'000'000'000);
    assert(scan_at == 5'250'000'000 && targets.size() == 4);
    child_data(late_child, 0.5f);
    put(late_root + 0x40, late_child);
    scan(6'000'000'000);
    assert(targets.size() == 5);
    selected_preset = clear_ground_preset;
    master = 0;
    apply();
    assert(get<uint8_t>(late_root + 0x24a) == 0);
    selected_preset = custom_preset;
    profiles = Profiles{defaults, defaults};
    profiles[ground][near_density] = 200;
    apply();
    assert(get<float>(late_child + fields[near_density].offset) == 1.0f);

    // A completed time-sliced scan can transiently miss a live palette. Keep every still-matching target so its active
    // override is not restored for one scan interval, but drop a child as soon as its palette link no longer identifies it.
    const auto complete_targets = targets;
    discovered.clear();
    finish_scan(6'500'000'000);
    assert(targets == complete_targets && scan_at == 6'750'000'000);
    apply();
    assert(get<float>(late_child + fields[near_density].offset) == 1.0f);
    put(late_root + 0x40, uint64_t{0});
    discovered.clear();
    finish_scan(7'000'000'000);
    assert(targets.size() == complete_targets.size() - 1);
    assert(std::ranges::find_if(targets, [](const Target& target) { return target.child == late_child; }) == targets.end());
    put(late_root + 0x40, late_child);

    // After legacy rows have been removed, deleting the dedicated file resets either saved preset.
    for (const int preset : {int(custom_preset), int(clear_sky_preset)}) {
        selected_preset = preset;
        master = 1;
        mark_dirty();
        flush_config();
        assert(std::filesystem::remove(config_path()));
        master = 0;
        selected_preset = games_preset;
        use_global = 1;
        profiles = global_profiles = Profiles{defaults, defaults};
        area_profiles.clear();
        load_config();
        assert(master == 0 && selected_preset == games_preset && use_global == 1);
        assert((profiles == Profiles{defaults, defaults}));
    }

    int regressions = 0;
    const auto check = [&](bool pass, const char* message) {
        if (pass) return;
        std::fprintf(stderr, "FAIL: %s\n", message);
        ++regressions;
    };

    // Two palettes can keep the same Ground layer alive over a transition. Losing the first link
    // changes which palette identifies the same child, and must not change the child's original.
    constexpr uint64_t alias_root = resource_start + 0x70000;
    commit(alias_root, 0x10000);
    const auto density_address = late_child + fields[near_density].offset;
    enum class AliasTest { after_rescan, known_alias, partial_scan, reused_address, area_change };
    for (const auto scenario : {AliasTest::after_rescan, AliasTest::known_alias,
                               AliasTest::partial_scan, AliasTest::reused_address, AliasTest::area_change}) {
        const bool partial = scenario == AliasTest::partial_scan || scenario == AliasTest::area_change;
        targets.clear();
        discovered.clear();
        written.clear();
        put(late_child + 8, uint64_t{0});
        child_data(late_child, 0.5f);
        palette_data(late_root, late_child, 0);
        palette_data(alias_root, late_child, 0);
        capture_root(late_root);
        if (!partial) capture_root(alias_root);
        finish_scan(8'000'000'000);
        selected_preset = custom_preset;
        profiles[ground][near_density] = 200;
        apply();
        assert(get<float>(density_address) == 1.0f);

        const int64_t scan_tick = scenario == AliasTest::area_change ? 12'000'000'000 : 9'000'000'000;
        if (partial) {
            config_dirty = false;
            tick(scan_tick);
            std::erase_if(targets, [](const Target& target) { return target.root == alias_root; });
            discovered.clear();
            capture_root(alias_root);
            scan_cursor = resource_start + 0x80000;
            scan_at = 0;
        }
        put(late_root + 0x40, uint64_t{0});
        if (scenario == AliasTest::after_rescan) {
            capture_root(alias_root);
            finish_scan(8'500'000'000);
            apply();
            check(get<float>(density_address) == 1.0f, "a surviving palette must not compound the density override");
        }
        if (scenario == AliasTest::reused_address) {
            child_data(late_child, 0.75f);
            put(late_child + 8, uint64_t{1});
            capture_root(alias_root);
            finish_scan(8'500'000'000);
        }
        if (scenario == AliasTest::area_change) {
            test_area = "HyruleField_Child";
            tick(scan_tick + 250'000'000);
            capture_root(alias_root);
            finish_scan(scan_tick + 500'000'000);
            apply();
            check(get<float>(density_address) == 1.0f, "restarting a scan on area change must not compound the override");
        }
        selected_preset = games_preset;
        if (scenario == AliasTest::partial_scan) tick(scan_tick + 250'000'000);
        else apply();
        if (scenario == AliasTest::reused_address)
            check(get<float>(density_address) == 0.75f, "an alias must not restore into a replacement at the same address");
        else
            check(get<float>(density_address) == 0.5f, "Game's must restore the original through a surviving palette");
    }

    profiles = global_profiles = Profiles{defaults, defaults};
    config_dirty = config_authoritative = false;
    load_config();
    flush_config();
    check(!std::filesystem::exists(config_path()), "starting with the defaults must not create a fog settings file");
    std::filesystem::remove(config_path());

    // A directory at the destination forces replacement to fail even when the fixture runs as root.
    assert(std::filesystem::create_directory(config_path()));
    clock_ns = 10'000'000'000;
    const auto render_tick = [] { tick(clock_ns + 60'000'000'000); };
    use_global = 0;
    global_changed();
    flush_config();
    check(save_errors == 1 && save_failed && config_dirty, "a failed save must leave the changed settings pending");
    clock_ns += 250'000'000;
    render_tick();
    check(save_errors == 1, "a forced-save failure must back off even when the render clock has a different epoch");
    assert(std::filesystem::remove(config_path()));
    use_global = 1;
    global_changed();
    clock_ns += 300'000'000;
    render_tick();
    flush_config();
    check(!std::filesystem::exists(config_path()), "another edit must not cancel the save retry backoff");
    clock_ns += 2'000'000'000;
    render_tick();
    check(!config_dirty && !save_failed && std::filesystem::is_regular_file(config_path()),
          "the pending settings must save after the retry deadline when the path is writable again");

    assert(std::filesystem::remove(config_path()));
    profiles[ground][near_density] = 175;
    load_config(true);
    check(config_dirty && !config_authoritative && selected_preset == custom_preset,
          "legacy values must be kept until their dedicated file is written");
    flush_config();
    check(!config_dirty && config_authoritative && std::filesystem::is_regular_file(config_path()),
          "successful migration must make the dedicated file authoritative");

#ifdef _WIN32
    assert(VirtualFree(memory, 0, MEM_RELEASE));
#else
    assert(munmap(memory, mock_size()) == 0);
#endif
    if (regressions) return 1;
    std::puts("PASS: fog master, Ground/Sky overrides, restoration and stale targets");
}
