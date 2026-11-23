// The Insert menu (vk_menu.cpp): options that apply while the game runs, kept in longshot_options.ini in the user folder
// (vk_paths.h options_path, host/options_path.c).
#pragma once
#include "auto_settings.h"

// (MENU_LAYOUT_ONLY: the options alone, no Vulkan. The menu's rows built for their keys and limits, as the modules' checks
// build them (tests/menu_model_fixture.py), and as the Direct3D 12 back end reads the options file (gpu/d3d12/d3d_options.cpp))
#ifndef MENU_LAYOUT_ONLY
#include "vk_internal.h"
#endif

struct GameMenuRow;   // (game/game.h)

namespace mkwvk {

// (out of the box every feature is off: what the game does on its own. The ini beside the executable keeps a player's choices)
struct Options {
    int framegen = 0;     // made frames: 0 off, 1 Auto (to the display's refresh), or 2 to 8 times the game's frames
    int framegen_by = 0;  // (longshot) who makes them at 2x and up: 0 DLSS FG (NVIDIA DLSS Frame Generation), 1 Built-in FG
                          // (the renderer's own, vk_framegen.cpp; vk_dlss.cpp dlss_fg_wanted), 2 FSR 3.1 FG (AMD FSR 3.1's
                          // frame interpolation, vk_fsr3fi.cpp asked). At 0, FSR 3.1 makes what DLSS-G does not (Frame
                          // generation's Auto); where DLSS-G cannot run, 0 is FSR 3.1 FG and the row has it and Built-in FG.
                          // An options file's 0 from before was Auto, DLSS FG where it runs: the same default
    int pace = 0;         // frames shown on an even line (vk_framegen.cpp)
    int vsync = 0;        // (longshot) V-Sync, the swapchain's present mode (vk_main.cpp create_swapchain, made again at once): 0 Auto
                          // (mailbox where the driver has it), 1 On (FIFO), 2 Off (immediate). RX_VK_FIFO / RX_VK_IMMEDIATE over it
    int threaded_rendering = 0;   // (longshot) Threaded rendering (threaded_rendering.h): 0 Auto (by the CPU's cores: both threads
                          // from 4 when buffer pools are mirrored, the recorder thread alone with 6 or more without mirrors, off
                          // with fewer; off everywhere were threaded::kAutoEnabled off), 1 On (the
                          // render thread and the recorder thread), 2 Off. Read once, at the start (menu_render_thread,
                          // menu_recorder_thread); RX_VK_ASYNC and RX_VK_RECORDER, when set, over it
    int hdr = 0;          // (longshot) HDR10 out (vk_framegen.cpp framegen_hdr): 0 off, 1 the SDR picture expanded, 2 the game's own (native) HDR; when the display has it (the swapchain made again at once)
    int hdr_white = 200;  // HDR paper white, nits (the picture's white)
    int hdr_peak = 1000;  // HDR peak brightness, nits (its brightest highlights)
    int colour_vision = 0;  // (colour vision correction: Off, Protan, Deutan, Tritan)
    int hdr_contrast = 100;   // HDR contrast in percent around mid grey, as RenoDX grades it; 100 none (vk_framegen.cpp framegen_hdr)
    int hdr_tonemap = 0;  // (longshot) the scene's tone mapper with Native HDR: 0 the game's (Vanilla), 1 PsychoV35, as RenoDX's zelda-oot-oz
                          // (ir_opt/scene_tonemap_pass.h; vk_shader.cpp scene_tonemap_for)
    int fps_cap = 0;      // (longshot) Frame rate cap: 0 60 (the console's), 90, 120, 144, 165, 240, 6 Uncapped (host/nn_vi.c: frame_rate_cap= at the start, then HOS_OPT_FPS_CAP in play)
    int resolution = 0;   // the 3D's (Render resolution): 0 Auto (the game's dynamic resolution), else a share of the output,
                          // 1..6 = 100%, 75%, 67%, 50%, 58%, 33% (upscaler_rows.h; the hook sites dynres.*, render.fixedScale*)
    int output_res = 0;   // the game's whole frame, docked: 0 its 2048x1152, then the sizes the screen offers (vk_menu.cpp outputs,
                          // display_modes.h), then the player's own (custom_output); saved as the size (output_res=3840x2160) and read
                          // once, at the start (host/nn_applet.c)
    int upscale = 0;      // to the window (Window scaling filter, saved as upscaling): 0 off (the plain copy), 1 Catmull-Rom, 2 Lanczos
    int crt_filter = 0;   // finished SDR picture: 0 Off, 1 Lottes aperture grille, 2 Lottes consumer TV, 3 Hyllian Fast, 4 zfast CRT
    int crt_lines = 0;    // virtual raster: 0 240, 1 480, 2 720 lines; at most half the destination height, at least one line
    int reflex = 0;       // NVIDIA Reflex: 0 off, 1 on, 2 on + boost (vk_reflex.cpp; NVIDIA GPUs with VK_NV_low_latency2)
    int antilag = 0;      // AMD Anti-Lag 2: 0 off, 1 on (vk_antilag.cpp; AMD GPUs with VK_AMD_anti_lag)
    int xell = 0;         // Intel XeLL: 0 off, 1 latency reduction (the Direct3D 12 back end's d3d_xell.cpp, with libxell.dll)
    int dlss = 0;         // the Upscaler (its name from before FSR: options files and the tests' stand-ins keep it): 0 the game's
                          // own network, 1 NVIDIA DLSS, 2 NVIDIA DLAA (a build with NVIDIA's SDK only), 3 AMD FSR 3.1 (vk_fsr3.cpp),
                          // 4 AMD FSR 4, 5 its native AA (a build with FSR 4 only). upscaler_rows.h; vk_temporal.cpp. Saved as dlss
    int dlss_model = 0;   // DLSS's network, by its preset: 0 K (transformer; E, the CNN, under 7 GB of video memory), 1 M, 2 L
                          // (second-generation transformer), 3 NVIDIA's default (upscaler_rows.h model_preset; vk_dlss.cpp).
                          // RX_VK_DLSS_PRESET over it
    int fsr4_model = 0;   // (longshot) AMD FSR 4's network: 0 Auto (AMD's own pick for this GPU), 1 Lite (the faster INT8
                          // network; upscaler_rows.h FSR4_MODEL_LITE; vk_fsr4.cpp). RX_VK_FSR4_MODEL over it
    int dlss_pre_bloom = 0;   // (longshot) DLAA before the bloom: 0 off (DLAA after the game's bloom and tone map), 1 on
                              // (vk_temporal.cpp pre_bloom_wanted; DLAA only). Saved as dlss_pre_bloom; RX_VK_DLSS_PRE_BLOOM over it
    int sharpness = 0;    // 0 to 100
    // (longshot) DLSS 5, NVIDIA's neural rendering after the upscaler (gpu/vk/menu/dlss5.cpp: its rows, shown only with NVIDIA's
    // nvngx_dlssnr.dll found; vk_dlss.cpp dlss_nr_chain). Its values at first are the Default preset's (menu/dlss5.h);
    // a row that shows 0 to 2 holds hundredths
    int dlss5 = 0;                     // Off, On (RX_VK_DLSS_NR over it)
    int dlss5_resolution = 65;         // the model's working size: 25 to 100 % of the picture, in fives
    int dlss5_detail = 164;            // how far the picture moves to the model's, 0 to 200
    int dlss5_colour = 126;            // how much of the model's colour comes too, 0 to 200
    int dlss5_style = 2;               // 0 Standard, 1 Natural, 2 Cinematic
    int dlss5_strengths = 2;           // 0 as in OptiScaler, 1 the model's defaults, 2 applied (the four below reach it)
    int dlss5_intensity = 162;         // the model's own strength, 0 to 200
    int dlss5_local_structure = 122;   // 0 to 200
    int dlss5_local_tone = 114;        // 0 to 200
    int dlss5_skin = 74;               // -100 follows the local structure, else 0 to 200
    int dlss5_auto_mask = 1;           // the model's automatic skin mask: Off, On
    int dlss5_highlight = 17;          // the most the model may brighten or darken a pixel: 10 to 80 tenths (1.7x)
    int dlss5_model = 0;               // the file that runs it on an RTX 50 with both (dlss_nr_model.h): 0 Auto (NVIDIA's),
                                       // 1 NVIDIA's, 2 the community FP16 one; after a restart (RX_VK_DLSS_NR_MODEL over it)
    int anisotropy = 4;   // (longshot) Anisotropic filtering: 0 the game's own (1x or 2x), 1 2x, 2 4x, 3 8x, 4 16x (the
                          // device's limit at most; gpu/vk/vk_draw.cpp aniso_override, RX_VK_ANISO over it)
    int grass_distance = 0;   // short blades: 0 the game's, 1 2x, 2 3x, 3 4x (RX_VK_GRASS_DISTANCE over it)
    int shadow_res = 0;   // (longshot) Shadow resolution, the sun's cascades: 0 Auto (the size for the card's memory,
                          // menu_shadow_res), 1 the game's (1600), 2 2200, 3 3072 (game/oot_shadow.c: HOS_OPT_SHADOW_RES, 56).
                          // The Quality presets set it back to Auto (apply_preset)
    int realtime = 1;     // game time follows the clock (host/nn_vi.c); 0: per frame (slower frames, slower game)
    int handheld = 0;     // the game's handheld profile: ~4 fps, softer; read once, at the start (host/nn_applet.c)
    int ultrawide = 1;    // the Aspect ratio row. Saved as ultrawide=, read once, at the start (host/hos_main.c): 1 the monitor's own
                          // shape (the default), 0 the game's 16:9 (an older file's 0 on a screen narrower than 16:9 moves to 1,
                          // options_version 6: host/hos_wide_size.h hos_aspect_on). In the menu, from menu_init on: a place in
                          // vk_menu.cpp's output_shapes, the shapes of the sizes offered, the monitor's own marked; another shape than
                          // 16:9 and the monitor's is output_res's own (outputs_sync, save)
    int hud_layout = 0;   // edges, middle 16:9, custom
    int hud_health_x = 0, hud_health_y = 0, hud_health_scale = 100;
    int hud_buttons_x = 0, hud_buttons_y = 0, hud_buttons_scale = 100;
    int hud_minimap_x = 0, hud_minimap_y = 0, hud_minimap_scale = 100;
    int show_fps = 0;     // (longshot) the FPS counter: 0 Off, 1 FPS, 2 Frame time, 3 Graph, 4 Breakdown (fps_stats.h; saved as fps_counter=, an old On is 1)
    int fps_corner = 0;   // (longshot) its corner: 0 top right, 1 top left, 2 bottom right, 3 bottom left
    int fps_size = 0;     // (longshot) its size: 0 Auto (the window's height and Menu size), 1 Small, 2 Medium, 3 Large (fixed)
    int fps_version_always = 0;   // (longshot) the version and the hardware lines at every level of the counter, not only at Dev
    // (longshot) which of the Dev level's lines show: fps_stats.h's DevLine order, then the CPU, GPU and driver lines; all by default
    int fps_dev_show[13] = {1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1};   // (the Dev lines, then the footer's CPU, GPU and driver, and its render lines)
    int menu_shortcut = 2;   // 0 Insert or F1, 1 F1 only, 2 Insert, F1 or Esc (F1 always opens the menu). 2 by default, as a PC
                             // game's pause menu; an older file's 0, the default it then was, moves to 2 (options_version 5)
    int compact_menu_key = 0; // 0 Right Shift, 1 Right Ctrl (key to switch to or open the compact menu)
    int menu_theme = 0;   // (longshot) the overlays' look: 0 Modern dark, 1 Classic (the game's tan and gold; gpu/vk/vk_ui.h set_theme)
    int menu_size = 2;   // (longshot) the overlays' size: 1 Small, 2 Medium, 3 Large (gpu/vk/vk_ui.h unit; an older file's 0 Auto: Medium)
    int fullscreen = 0;   // borderless, at the monitor's size: F11 is the same setting
    int gpu_device = 0;   // graphics card index: 0 Auto, 1..N device 0..N-1 (gpu/vk/vk_main.cpp; RX_VK_DEVICE)
    int pad_background = 0;   // the controllers count while another window has the focus (host/nn_hid.c; HOS_INPUT_BACKGROUND)
    int mouse_native = 0; // the mouse turns the camera's own angles (host/mouse_native.c); 0: as the right stick; 2: off (never captured)
    int disable_camera_centering = 0; // 0: stock movement-follow turning; 1: keep the player's horizontal direction
    int sprint = 0; // 1: Sprint's key and button run (game/oot_sprint.c, HOS_OPT_SPRINT), and turning it on gave them
                    // Shift and the left stick's press (vk_menu.cpp apply_sprint_layout); 0, the default: they do nothing
    int sprint_toggle = 1; // the Controls page's Toggle for Sprint (toggle_sprint=, HOS_OPT_SPRINT_TOGGLE): 1, the default, a
                           // press turns it on and the next or Link's state off; 0: Sprint while its key or button is held
    int mouse_sens = 100; // the mouse's sensitivity in percent: 0.1 degrees a count at 100 with native look (host/nn_hid.c)
    int mouse_invert = 0; // the mouse's up and down swapped
    int mouse_invert_x = 0; // the mouse's left and right swapped (HOS_OPT_MOUSE_INVERT_X, 61)
    int walk_mode = 0;    // (longshot) the Walk key (the Controls page): 0 Link walks while it is held, 1 one press walks and the next
                          // runs again (host/nn_hid.c walk_held: HOS_OPT_WALK_MODE, 49)
    int walk_speed = 45;  // (longshot) how far the movement keys tilt the left stick while Link walks, percent, 15 to 90
                          // (host/nn_hid.c: HOS_OPT_WALK_SPEED, 50)
    int transition_autosave = 1;
    int damage_taken = 1; // 0 Half, 1 Normal, 2 Double, 3 Quadruple (game/oot_damage.c)
    int input_replay_sync = 1;   // Drift correction (menu/input_recording.cpp): 0 Off, 1 every update, 2 every second, 3 every 5 s
    int camera_speed = 100;   // (longshot) the right stick's camera turn in percent of the game's, 50 to 400 (host/nn_vi.c, the hook sites camera.*Speed*: HOS_OPT_CAMERA_SPEED, 48)
    int invert_cam_x = 0; // right-stick camera horizontal inversion: 0 normal, 1 inverted
    int invert_cam_y = 0; // right-stick camera vertical inversion: 0 normal, 1 inverted
    int rumble = 100;     // Vibration strength: percent of what the game asks for, 25 to 200 (host/pad_sdl.c; rumble_strength=)
    int vibration = 0;    // (longshot) Vibration: 0 Auto, 1 Basic (the motors), 2 Off (host/vibration.h)
    int ds_hd_haptics = 1;   // (longshot) DualSense HD Haptics: its speaker and triggers too, 1 on (HOS_OPT_DS_HD_HAPTICS)
    int stick_dead_zone = 0;  // circular stick cutoff: 0 XInput's 7849 (~24%), 1..5 5% to 30% (host/nn_hid.c)
    int stick_range = 100;    // a pad's stick counts as fully tilted at this percent of its own range, 70 to 100 (100: as the
                              // pad reports it; host/nn_hid.c hos_stick_range: HOS_OPT_STICK_RANGE, 77)
    int hold_toggle = 0;  // enabled Switch buttons (1 << HOS_SW_*); persisted as toggle_<button>, not one mask entry
    int pad_layout = 0;   // 0 Nintendo (default), 1 Xbox / PC, 2 Swap Face Buttons, 3 Switch 2 Pro (every button the pad's own), 4 Custom
    int pad_menu = 1;     // the controller's button that opens and closes the Insert menu: 0 none, 1 Home, 2 GL, 3 GR (the back buttons)
    int gyro = 1;         // motion controls from a pad's gyroscope (host/pad_sdl.c, host/hos_motion.h); on by default
    int gyro_sens_x = 100;   // the motion aim's horizontal sensitivity in percent
    int gyro_sens_y = 100;   // the motion aim's vertical sensitivity in percent
    int gyro_inv_x = 0;   // the motion aim's horizontal turned around
    int gyro_inv_y = 0;   // the motion aim's vertical turned around
    int gyro_deadzone = 1;   // the motion's deadzone: 0 tight, 1 standard (the console's default), 2 loose
    // (longshot) the Controller speaker page: a DualSense's own speaker (host/pad_speaker.c; HOS_OPT_PAD_SPEAKER_*)
    int pad_speaker_sync = 0;   // -100 to 150 ms: above 0 the controller waits (a later TV), below 0 the TV's copy of the Controller + TV sounds does
    int pad_speaker_volume = 100;   // its volume in percent, 0 to 200: 100 is twice the mixer's level (a small speaker)
    int pad_speaker_headphones = 2;   // headphones in its jack: 0 left out, 1 the controller's sounds there, 2 all sound there (the TV silent)
    int pad_speaker_headphone_volume = 80;   // their volume in percent, 0 to 100 (the pad's own headphone volume)
    // where each kind of sound plays, host/audio_source.h's classes in order from Navi's voice: 0 Off (the game's
    // sound alone), 1 the controller only, 2 the controller and the TV
    int pad_speaker[12] = {1, 2, 1, 2, 1, 2, 2, 1, 1, 1, 1, 1};
    int prompts = 0;      // the button icons: 0 Auto (the controller), 1 Switch, 2 Xbox, 3 PS4, 4 PS5, 5 Steam Deck (host/prompts.c)
    int robust = 0;       // bounds-checked buffer access: 0 Auto (on), 1 Off, 2 On (gpu/vk/vk_main.cpp; RX_VK_ROBUST)
    int present_queue = 0;   // (longshot) Present queue (Debug tab): 0 Off, 1 On, the presents on a compute family's queue of
                             // their own (gpu/vk/vk_main.cpp create_device; RX_VK_PRESENT_QUEUE over it). Read once, at the start
    int descriptor_reuse = 1;  // (on by default since options_version 4) a draw keeps its descriptors through other slots' registrations (gpu/vk/vk_draw.cpp; RX_VK_DESC_REUSE)
    int sampler_cache = 0;     // sampler ids answer their parameters without the registrations' lock (gpu/vk/vk_draw.cpp; RX_VK_SAMPLER_CACHE)
    int astc_rgba8 = 0;   // (longshot) big ASTC textures kept as decoded RGBA8, not re-encoded to BC3 (gpu/vk/vk_texture.cpp bc_ready;
                          // RX_VK_ASTC_RGBA8 over it): the AMD texture workaround. Read once, at the start
    int intel_compiles = 0;   // (longshot) Intel's shader compiler on Windows: 0 Auto (side by side where it was measured,
                              // intel_compiles.h, else one thread at a time), 1 side by side, 2 one at a time (vk_internal.h
                              // IntelDriverGate; RX_VK_NO_INTEL_SERIAL over it). Read once, at the start
    int intel_quick = 1;   // (longshot) Intel's one-at-a-time compute builds: a dispatch's pipeline first without the optimizer,
                           // the optimized one bound once made (vk_draw.cpp compute_optimize; RX_VK_COMPUTE_QUICK_FIRST over it)
    int preset = 0;       // quality preset: 0 Custom, 1 Minimum (4GB), 2 Low (6GB), 3 Balanced (8GB), 4 High (12GB), 5 Ultra (16GB+),
                          // 6 Auto (this PC), kAutoPreset (its tier: budget)
    int budget = 0;       // the preset the settings came from, kept when another row turns the preset to Custom: Minimum's (1)
                          // trims the textures' mips on a small card (vk_texture.cpp low_vram_texture_mips). Saved as memory_budget;
                          // 0: none, and Custom goes by Auto (this PC)'s tier (menu_memory_tier). No preset or row sets the
                          // VRAM budgets: one rule by the card (texture_budget.h, mirror_budget.h)
    int audio_output = 0; // (longshot) the speakers the game mixes for: 0 Auto (the default output's), 1 Stereo, 2 5.1, 3 Mono; layout read at the start (host/nn_audio.c; HOS_AUDIO_CHANNELS)
    int debug_tools = 0;   // (longshot) the Debug tab's tools (flight, free camera, teleport, inventory): 0 off; HOS_OOT_CHEATS=1 also turns them on
    int volume = 100;     // (longshot) the game's sound in percent, 0 to 100 (host/nn_audio.c: HOS_OPT_VOLUME, 27)
    int mute_background = 0;   // (longshot) no sound while another window has the focus (host/nn_audio.c: HOS_OPT_MUTE_BACKGROUND, 28)
    int game_lang = 0;    // the game's language (vk_menu_i18n.h game_lang_code): language.txt's, not kept in the options file
    int menu_lang = 0;    // this menu's language: 0 Auto (the game's own, language.txt), else menu_i18n::kLangs[menu_lang - 1]
                          // (vk_menu_i18n.cpp). Saved as menu_language
    int mic = 1;          // (longshot) the ocarina's microphone: 0 Off, 1 the system's default, 2.. a device as host->mic_name lists it (host/nn_audio_in.c)
    int microphone_gain = 100; // software capture gain, 0..400%; leaves the system's input volume alone
    int reshade = 0;      // (longshot) the ReShade preset: 0 Off, 1 Warm, 2 Cool, 3 User (its file in reshade/selected.txt), 4.. the others (reshade/fx_builtin.h)
};
extern Options opts;
// (the game's rows of the menu keep their values apart, by option id: Field of view, Text speed and size, Skip title screen,
// Skip opening, Discord status, Ultrawide menus. game/menu/, gpu/vk/menu/game_rows.cpp)
int* menu_game_value(int id);   // (the value of the game's row with this option id, game/options.h; nullptr: no such row)
bool menu_game_option(int id, int* out);   // (the option callback's answer for it, a Toggle's 0 or 1; false: not a game row's)
const ::GameMenuRow* menu_game_row(const int* value);   // (the game's row whose value this is, nullptr for another)
constexpr int kAutoPreset = 6;   // (the Quality preset Auto (this PC): menu_auto_for_gpu, auto_settings.h)

#ifndef MENU_LAYOUT_ONLY
void menu_init();             // (the options from the file, once)
void menu_auto_for_gpu(const VkPhysicalDeviceProperties& props, ::auto_settings::Hardware hw);   // (the card chosen: Auto's profile)
void menu_auto_tune(double gpu_ms, double draws, double fps);   // (the replay's 120-present windows: Auto (this PC) measured in play)
/// (longshot) The V-Sync row as this run applies it: RX_VK_FIFO=1 is On and RX_VK_IMMEDIATE=1 Off, whatever the row says
/// (for the run only: the row keeps the player's choice). 0 Auto, 1 On, 2 Off
int menu_vsync();
/// The persisted colour correction mode, shared between menu edits and presentation.
void menu_colour_vision_changed(int mode);
int menu_colour_vision_mode();
/// The live AMD Anti-Lag 2 row, shared atomically between menu edits and presentation threads.
void menu_antilag_changed(int on);
int menu_antilag();
/// (longshot) The Threaded rendering row as this run resolved it, once, at the start (threaded_rendering.h's rule: On, or what
/// Auto picks for this PC), in its two halves: menu_render_thread, the render thread (On; Auto from 4 cores when buffer pools
/// are mirrored), and menu_recorder_thread, the recorder thread (On; Auto from 4 cores with mirrors, or alone with serial
/// replay at 6 or more cores when only buffer-pool mirrors are absent). What the row says,
/// not the environment's switches: RX_VK_ASYNC and RX_VK_RECORDER, when set, are read over it by their own readers
/// (vk_replay.cpp render_thread_mode, vk_recorder.h mode_from_env). A change of the row applies at the next start. Any thread
bool menu_render_thread();
bool menu_recorder_thread();
void menu_set_gpu_count(int count);
std::string driver_text();   // (vk_main.cpp: the driver as it names itself, for the log and Save my pipeline list)
std::string device_name_text();   // (vk_main.cpp: the GPU the game runs on, as its driver names it)
bool output_preview_request(uint32_t width, uint32_t height);
int output_preview_seconds();
/// Whether the Sharpness and Window scaling filter rows show: the Vulkan back end's present draws them; the Direct3D 12 back
/// end's scaling pass has neither (d3d_menu.cpp)
bool window_filters_shown();
bool output_preview_answer(bool keep);
uint64_t output_preview_take_rebuilt_size();
void menu_tick();             // (each frame shown: the keys, while the game's window has the focus)
bool menu_is_open();
int menu_grass_distance();   // renderer's atomic snapshot of the live row
/// (longshot) The game's scene tone mapped by PsychoV35: HDR set to Native on an HDR display, and the Tone mapper row so
bool scene_tonemap_on();
bool resolution_auto();       // (the game's dynamic resolution: Resolution Auto)
int resolution_scale();       // (the fixed path's scale in 1/10000: the Resolution row's, as a twelfth of the output)
void menu_option_set(int id, int value);   // (from the game's side: 7 the mouse's sensitivity, the - and = keys)
int menu_setting(int index, MkwVkSetting* out);   // (the control bridge, host/control.c: the rows with a value)
int menu_setting_set(const char* key, int value, MkwVkSetting* out);
int menu_heart_protection();
int menu_player_flight();
int menu_free_camera();
int menu_link_speed();   // (Movement speed in percent, 100 while the tools are off)
int menu_transition_autosave();
void menu_sync_hud_placement();
int menu_hud_option(int id);
/// The memory tier the settings go by (1 Minimum ... 5 Ultra): the preset Custom came from (memory_budget), else the preset's,
/// else, for Custom with none (Custom chosen on the preset row, or an options file from before memory_budget), Auto (this PC)'s
/// tier for this PC; 0 before the card is known
int menu_memory_tier();
int menu_shadow_res();   // (Shadow resolution, HOS_OPT_SHADOW_RES: the size drawn, Auto resolved)
int menu_damage_taken();   // (Damage taken, HOS_OPT_DAMAGE_TAKEN: 1, Normal, while the tools are off)
int menu_take_cheat_action();
int menu_vibration_status_option();   // (longshot) what plays the controller used last (HOS_OPT_VIBRATION_STATUS)
void menu_note_frame(bool game_frame, int shown = 1);   // (the frame rates the FPS counter shows)
/// The game's picture's size (the Output resolution, its crop) and the window's, at each present: the Window scaling filter
/// row says when it is not needed
void menu_note_present_sizes(uint32_t picture_w, uint32_t picture_h, uint32_t window_w, uint32_t window_h);
/// Over the window's image `index` (TRANSFER_DST_OPTIMAL before and after), w x h: the start-up screen, the menu and the FPS
/// counter, drawn with Dear ImGui (vk_imgui.h, vk_ui.h). Nothing recorded while none of them shows
void menu_record(VkCommandBuffer cmd, uint32_t index, uint32_t w, uint32_t h, int colour_vision);
void menu_rumble_tick();   // (once a present: the Rumble strength row's own rumble)
/// (longshot) A shader preparation beside the game (the Direct3D 12 back end's RX_D3D12_PREPARE, d3d_prepare.cpp): done of
/// total programs, shown in a corner over the game (menu_record) until finished, then "Shaders prepared" for a few seconds
/// (shader_note.h). Any thread
void menu_shader_progress(int64_t done, int64_t total, bool finished);
/// (headless shots, RX_VK_SHOT_MENU) The menu and the counter over another image: TRANSFER_DST_OPTIMAL before and after,
/// R8G8B8A8_UNORM with colour-attachment use, view a view of it
void menu_record_image(VkCommandBuffer cmd, VkImage image, VkImageView view, uint32_t w, uint32_t h);
/// (longshot) The start-up screen while the shaders are prepared (vk_main.cpp, vk_progress.h), drawn by menu_record under the
/// counter and the menu. Null takes it away.
struct StartupView;
void startup_screen(const StartupView* view);
/// The start-up screen's fade to black as it ends: 0 none, 1 black (vk_main.cpp prepare_with_screen)
void startup_fade_to(float f);
/// (longshot) The Upscaler row's one-time questions (NGX's start among them) asked on a thread of their own, once a run, as the
/// start-up screen asks them: for a run with no window, whose start-up screen never shows (vk_temporal.cpp temporal_prewarm)
void upscalers_probe_start();
#endif   // (MENU_LAYOUT_ONLY)

} // namespace mkwvk
