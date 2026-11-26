// Global controls for the game's two environment-palette fog layers. Placed effect actors and local fog volumes are
// separate systems; this page leaves them as the game loaded them.
#include "menu_module.h"

#include "menu/fog.h"

#ifndef MENU_LAYOUT_ONLY
#include "vk_internal.h"
#include "vk_paths.h"
#include "menu/fog_settings.h"
#endif

#include <array>
#include <string>

namespace mkwvk {
namespace {
constexpr char fog_about[] =
    "Controls the two environment-palette volumetric fog layers. Named presets apply globally; Custom can use one "
    "profile everywhere or save a different profile for each area. Placed mist effects and local fog volumes keep the "
    "game's settings.";

const char* fog_preset_hint(int value, int variant) {
    if (variant > 0) return nullptr;
    switch (value) {
    case 0: return "Game's: leaves both fog layers exactly as each area defines them.";
    case 1: return "Less close Fog: sets Ground fog Scattering strength to 3.0.";
    case 2: return "Clear Ground: disables the complete Ground fog layer.";
    case 3: return "Clear Sky: disables the complete Sky fog layer.";
    case 4: return "Fully clear: disables both Ground fog and Sky fog.";
    case 5: return "Custom: shows all manual controls and can save them globally or per area.";
    default: return nullptr;
    }
}

#ifdef MENU_LAYOUT_ONLY
enum Layer : size_t { ground, sky, layer_count };
enum Field : size_t {
    enabled, near_density, far_density, noise, mie, rayleigh, absorption, emission, field_count
};
using Profile = std::array<int, field_count>;
constexpr int density_loaded = -1;
constexpr int optical_loaded = -1;
constexpr int absorption_loaded = -11;
constexpr Profile layout_defaults = {
    -1, density_loaded, density_loaded, optical_loaded, optical_loaded, optical_loaded, absorption_loaded, optical_loaded
};
static int master = 0;
static int selected_preset = 0;
static int use_global = 1;
static std::array<Profile, layer_count> profiles{layout_defaults, layout_defaults};
#else
using namespace fog_settings;
#endif

std::string fog_multiplier_text(int value) {
    if (value <= density_loaded) return "Game's";
    char text[24];
    snprintf(text, sizeof text, "%.2fx", double(value) / 100);
    return text;
}

std::string fog_optical_text(int value) {
    if (value <= optical_loaded) return "Game's";
    char text[24];
    snprintf(text, sizeof text, "%.1f", double(value > 50 ? 50 : value) / 10);
    return text;
}

std::string fog_percent_text(int value) {
    if (value <= optical_loaded) return "Game's";
    char text[24];
    snprintf(text, sizeof text, "%d%%", value > 300 ? 300 : value);
    return text;
}

std::string fog_absorption_text(int value) {
    if (value <= absorption_loaded) return "Game's";
    char text[24];
    const int clamped = value < -10 ? -10 : value > 30 ? 30 : value;
    snprintf(text, sizeof text, "%.1f", double(clamped) / 10);
    return text;
}

} // namespace

#ifndef MENU_LAYOUT_ONLY
void fog_settings_init(bool has_legacy_rows) { fog_settings::load_config(has_legacy_rows); fog_settings::flush_config(); }
bool fog_settings_authoritative() { return fog_settings::config_authoritative; }
bool fog_settings_tick(int64_t now) {
    const bool was_authoritative = fog_settings::config_authoritative;
    if (fog_settings::tick(now)) menu_redraw();
    return !was_authoritative && fog_settings::config_authoritative;
}
bool fog_settings_flush() {
    const bool was_authoritative = fog_settings::config_authoritative;
    fog_settings::flush_config();
    return !was_authoritative && fog_settings::config_authoritative;
}
#else
void fog_settings_init(bool) {}
bool fog_settings_tick(int64_t) { return false; }
bool fog_settings_flush() { return false; }
bool fog_settings_authoritative() { return false; }
#endif

MENU_MODULE(fog) {
    menu::tab("graphics")
        .row({.key = "@Fog",
              .label = "Volumetric Fog",
              .help = fog_about,
              .kind = menu::Kind::Page,
              .opens = "fog_settings"}, menu::after("@Simulated turf"));

    auto page = menu::page("fog_settings");
    page.row({.key = "fog_volumetric_off",
              .label = "Disable volumetric fog",
              .help = "Globally removes volumetric fog. This can change gameplay cues, including the black fog at Lost Woods exits.",
              .kind = menu::Kind::Toggle,
              .value = &master,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .on_change = MENU_HOOK([](int) { master_changed(); })}, menu::order(10));

    page.row({.key = "fog_preset",
              .label = "Preset",
              .help = "Choose a global fog preset. Custom reveals the individual Ground and Sky controls.",
              .kind = menu::Kind::Choice,
              .value = &selected_preset,
              .lo = 0, .hi = 5,
              .choices = {"Game's", "Less close Fog", "Clear Ground", "Clear Sky", "Fully clear", "Custom"},
              .preset_exempt = true,
              .hint = fog_preset_hint,
              .on_change = MENU_HOOK([](int) { preset_changed(); })}, menu::order(20));

    page.row({.key = "fog_use_global_settings",
              .label = "Use global settings",
              .help = "Use the same Custom values in every area. Off saves a separate Custom profile for each area.",
              .kind = menu::Kind::Toggle,
              .value = &use_global,
              .lo = 0, .hi = 1,
              .preset_exempt = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .on_change = MENU_HOOK([](int) { global_changed(); })}, menu::order(30));

    page.heading("fog_ground", "Ground fog", menu::order(40)).section("fog_ground");
    page.row({.key = "fog_ground_enabled",
              .label = "Layer enabled",
              .help = "Game's keeps each palette's original state. Off removes the complete layer; zero density alone can leave optical haze.",
              .kind = menu::Kind::Choice,
              .value = &profiles[ground][enabled],
              .lo = -1, .hi = 1,
              .choices = {"Game's", "Off", "On"},
              .preset_exempt = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .on_change = MENU_HOOK([](int) { profile_changed(ground, enabled); })}, menu::order(10));
    page.row({.key = "fog_ground_near_density",
              .label = "Near density multiplier",
              .help = "Scales the game's near density from 0x to 20x. 1x is the game's amount and 0x removes this density. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][near_density],
              .lo = density_loaded, .hi = 2000,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_multiplier_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, near_density); })}, menu::order(20));
    page.row({.key = "fog_ground_far_density",
              .label = "Far density multiplier",
              .help = "Scales the game's far density from 0x to 20x. 1x is the game's amount and 0x removes this density. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][far_density],
              .lo = density_loaded, .hi = 2000,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_multiplier_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, far_density); })}, menu::order(50));
    page.row({.key = "fog_ground_noise",
              .label = "Noise strength",
              .help = "Scales the game's cloud-like variation. 0% makes the layer uniform, 100% is the game's amount and 300% triples it. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][noise],
              .lo = optical_loaded, .hi = 300,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_percent_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, noise); })}, menu::order(80));
    page.row({.key = "fog_ground_scattering",
              .label = "Scattering strength",
              .help = "Controls the layer's combined atmospheric haze and light shafts while keeping the game's colour balance. 0.0 is the weakest and 5.0 the strongest. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][mie],
              .lo = optical_loaded, .hi = 50,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_optical_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, mie); })}, menu::order(100));
    page.row({.key = "fog_ground_absorption",
              .label = "Absorption",
              .help = "How strongly the layer removes light. -1.0 is the weakest and 3.0 the strongest; high values can heavily darken or black out the scene. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][absorption],
              .lo = absorption_loaded, .hi = 30,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_absorption_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, absorption); })}, menu::order(120));
    page.row({.key = "fog_ground_emission",
              .label = "Emission attenuation",
              .help = "How strongly the game suppresses the layer's own glow. 0.0 gives the strongest visible glow; 5.0 the weakest. Higher values therefore clear the scene. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[ground][emission],
              .lo = optical_loaded, .hi = 50,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_optical_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(ground, emission); })}, menu::order(130));
    page.row({.key = "@Reset ground fog",
              .label = "Reset ground fog",
              .help = "Restore every Ground fog field to the game's value.",
              .kind = menu::Kind::Action,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* {
                  if (!custom_ready()) return "Load an area.";
                  return can_reset(ground) ? nullptr : "Already using the game's values.";
              }),
              .on_activate = MENU_HOOK([] { reset(ground); }),
              .verb = "Reset"}, menu::order(140));

    page.heading("fog_sky", "Sky fog", menu::order(50)).section("fog_sky");
    page.row({.key = "fog_sky_enabled",
              .label = "Layer enabled",
              .help = "Game's keeps each palette's original state. Off removes the complete layer; zero density alone can leave optical haze.",
              .kind = menu::Kind::Choice,
              .value = &profiles[sky][enabled],
              .lo = -1, .hi = 1,
              .choices = {"Game's", "Off", "On"},
              .preset_exempt = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .on_change = MENU_HOOK([](int) { profile_changed(sky, enabled); })}, menu::order(10));
    page.row({.key = "fog_sky_near_density",
              .label = "Near density multiplier",
              .help = "Scales the game's near density from 0x to 20x. 1x is the game's amount and 0x removes this density. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][near_density],
              .lo = density_loaded, .hi = 2000,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_multiplier_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, near_density); })}, menu::order(20));
    page.row({.key = "fog_sky_far_density",
              .label = "Far density multiplier",
              .help = "Scales the game's far density from 0x to 20x. 1x is the game's amount and 0x removes this density. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][far_density],
              .lo = density_loaded, .hi = 2000,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_multiplier_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, far_density); })}, menu::order(50));
    page.row({.key = "fog_sky_noise",
              .label = "Noise strength",
              .help = "Scales the game's cloud-like variation. 0% makes the layer uniform, 100% is the game's amount and 300% triples it. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][noise],
              .lo = optical_loaded, .hi = 300,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_percent_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, noise); })}, menu::order(80));
    page.row({.key = "fog_sky_scattering",
              .label = "Scattering strength",
              .help = "Controls the layer's combined atmospheric haze and light shafts while keeping the game's colour balance. 0.0 is the weakest and 5.0 the strongest. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][mie],
              .lo = optical_loaded, .hi = 50,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_optical_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, mie); })}, menu::order(100));
    page.row({.key = "fog_sky_absorption",
              .label = "Absorption",
              .help = "How strongly the layer removes light. -1.0 is the weakest and 3.0 the strongest; high values can heavily darken or black out the scene. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][absorption],
              .lo = absorption_loaded, .hi = 30,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_absorption_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, absorption); })}, menu::order(120));
    page.row({.key = "fog_sky_emission",
              .label = "Emission attenuation",
              .help = "How strongly the game suppresses the layer's own glow. 0.0 gives the strongest visible glow; 5.0 the weakest. Higher values therefore clear the scene. Game's leaves it untouched.",
              .kind = menu::Kind::Slider,
              .value = &profiles[sky][emission],
              .lo = optical_loaded, .hi = 50,
              .preset_exempt = true, .stops_at_ends = true,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* { return custom_ready() ? nullptr : "Load an area."; }),
              .text = [](int v) { return fog_optical_text(v); },
              .on_change = MENU_HOOK([](int) { profile_changed(sky, emission); })}, menu::order(130));
    page.row({.key = "@Reset sky fog",
              .label = "Reset sky fog",
              .help = "Restore every Sky fog field to the game's value.",
              .kind = menu::Kind::Action,
              .shown = MENU_HOOK([] { return selected_preset == custom_preset; }),
              .locked = MENU_HOOK([]() -> const char* {
                  if (!custom_ready()) return "Load an area.";
                  return can_reset(sky) ? nullptr : "Already using the game's values.";
              }),
              .on_activate = MENU_HOOK([] { reset(sky); }),
              .verb = "Reset"}, menu::order(140));
}

} // namespace mkwvk
