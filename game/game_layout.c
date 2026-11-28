/* The game folder's two folders of what the game makes as it runs (game_layout.h):
   - cache/: the shader and pipeline caches (the program cache, the pipeline notes and lists, the Vulkan pipeline cache and its
     play files, the prepare's record, the driver's faults) and the button prompts made from the player's controls (cache/prompts,
     host/prompts.c). Made for this build and this GPU, several GB: its name says it can be deleted, and the next start makes it
     again;
   - logs/: lyra_log.txt and the runs before it, and the other logs and traces a run writes.
   Both are made at the start, before anything writes there; the renderer finds them by gpu/vk/vk_paths.h's cache_path and
   log_path. What a build from before left loose beside the game is moved into them once: renames in the same folder, never over
   a file already there (one that cannot move stays, and the log says so). The Vulkan pipeline cache is renamed on the way, from
   mkw-recomp's mkw_vk_pipelines*.bin to longshot_vk_pipelines*.bin, and what a write of it cut short left (a .tmp) is deleted;
   the button prompts an older build made in prompts/ are deleted, as they are made again in cache/prompts. The build's own files
   stay where the build put them (image.bin, romfs, longshot_shaders.bin, the shipped pipeline list, prompts/<face>/, texts/, language.txt),
   and so do the settings (lyra_options.ini; in the user folder when --user names one: host/options_path.c),
   lyra_env.txt and the saves (user/). */
#include "game_host.h"   /* (what the host gives the game: host/game_host.h) */
#include <stdio.h>
#include <string.h>
#include "game_layout.h"

#ifdef _WIN32
#define SEP_S "\\"
#else
#define SEP_S "/"
#endif

void hos_log(const char *fmt, ...);   /* (hos.h; declared here so tests/test_game_layout.py builds this file alone) */

/* The logs into logs/, the caches into cache/ */
static const char *const to_logs[] = {
    "lyra_log.txt", "longshot_log.1.txt", "longshot_log.2.txt", "longshot_log.3.txt", "longshot_log.4.txt",
    "longshot_startup.log", "longshot_frames.csv",
};
static const char *const to_cache[] = {
    "longshot_programs.bin", "longshot_programs.idx", "longshot_programs.zst.bin", "longshot_programs.zst.idx",
    "longshot_module_ids.bin", "longshot_pipelines.bin", "longshot_pipelines.bin.predicted",
    "longshot_pipelines.bin.predicted_keys", "longshot_pipelines.bin.built", "longshot_pipelines.bin.running",
    "longshot_pipelines.bin.predicting", "longshot_pipelines.bin.built.warming", "longshot_computes.bin",
    "longshot_compute_variants.bin", "longshot_pipeline_states.bin", "longshot_pipeline_states_v1.bin", "longshot_prepared.bin",
    "longshot_prepared.bin.warming", "longshot_prepare_skipped", "longshot_driver_faults.txt", "longshot_load_start.txt",
    "longshot_load_start.txt.waited",
};
/* The Vulkan pipeline cache, mkw_vk_pipelines.bin, its stamp and its play files mkw_vk_pipelines_play_<n>.bin (mkw-recomp's
   names), renamed longshot_vk_pipelines* as they move into cache/ (gpu/vk/vk_draw.cpp, pcache_stamp.h) */
static const char old_pcache[] = "mkw_vk_pipelines", new_pcache[] = "longshot_vk_pipelines";
/* The program cache's lock files beside it (gpu/vk/vk_progcache.cpp): the game locks cache/'s now, and nothing holds these: deleted */
static const char *const old_locks[] = {"longshot_programs.bin.lock", "longshot_programs.zst.bin.lock"};
/* Made from the player's choices and made again when missing (host/prompts.c): deleted from the game folder */
static const char *const made_again[] = {
    "prompts" SEP_S "Common.bntx.zs", "prompts" SEP_S "Common.blarc.zs", "prompts" SEP_S "Common.key",
    "prompts" SEP_S "Common.blarc.key", "prompts" SEP_S "External.bfotf.zs", "prompts" SEP_S "rsizetable.mod.zs",
};

static int done, moved, kept;
static char kept_first[HOS_PATH_CAP];

static int exists(const char *p) { return GetFileAttributesA(p) != INVALID_FILE_ATTRIBUTES; }
static int is_dir(const char *p) {
    const DWORD a = GetFileAttributesA(p);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

/* game's file name into dir (both with their separator) as as: never over one there, never a folder */
static void move_as(const char *game, const char *name, const char *dir, const char *as) {
    char from[HOS_PATH_CAP], to[HOS_PATH_CAP];
    if (snprintf(from, sizeof from, "%s%s", game, name) >= (int)sizeof from || !exists(from) || is_dir(from)) return;
    if (snprintf(to, sizeof to, "%s%s", dir, as) >= (int)sizeof to) return;
    if (!exists(to) && MoveFileExA(from, to, 0)) {
        moved++;
        return;
    }
    if (!kept++) snprintf(kept_first, sizeof kept_first, "%s", from);
}

/* the game folder's files whose names start with old_pcache and end with suffix: each renamed into cache (rename: 1) or deleted */
static void each_old_pcache(const char *game, const char *cache, const char *suffix, int rename) {
    char pattern[HOS_PATH_CAP];
    snprintf(pattern, sizeof pattern, "%s%s*%s", game, old_pcache, suffix);
    WIN32_FIND_DATAA fd;
    HANDLE h = FindFirstFileA(pattern, &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (strncmp(fd.cFileName, old_pcache, sizeof old_pcache - 1)) continue;
        if (rename) {
            char as[HOS_PATH_CAP];
            snprintf(as, sizeof as, "%s%s", new_pcache, fd.cFileName + sizeof old_pcache - 1);
            move_as(game, fd.cFileName, cache, as);
        } else {
            char path[HOS_PATH_CAP];
            snprintf(path, sizeof path, "%s%s", game, fd.cFileName);
            DeleteFileA(path);
        }
    } while (FindNextFileA(h, &fd));
    FindClose(h);
}

void hos_game_layout(void) {
    if (done) return;
    done = 1;
    char game[HOS_PATH_CAP], cache[HOS_PATH_CAP], logs[HOS_PATH_CAP], prompts[HOS_PATH_CAP];
    DWORD n = hos_game_path_a(game, HOS_PATH_CAP);
    if (!n || n >= HOS_PATH_CAP) return;
    while (n && game[n - 1] != '\\' && game[n - 1] != '/') n--;
    if (!n) return;
    game[n] = 0;   /* (the game folder, with its separator) */
    if (snprintf(cache, sizeof cache, "%scache" SEP_S, game) >= (int)sizeof cache ||
        snprintf(logs, sizeof logs, "%s%slogs" SEP_S, game, hos_organized_build() ? "diagnostics/" : "") >= (int)sizeof logs ||
        snprintf(prompts, sizeof prompts, "%scache" SEP_S "prompts", game) >= (int)sizeof prompts)
        return;
    CreateDirectoryA(cache, NULL);
    CreateDirectoryA(logs, NULL);
    CreateDirectoryA(prompts, NULL);
    for (size_t i = 0; i < sizeof to_logs / sizeof *to_logs; i++) move_as(game, to_logs[i], logs, to_logs[i]);
    for (size_t i = 0; i < sizeof to_cache / sizeof *to_cache; i++) move_as(game, to_cache[i], cache, to_cache[i]);
    each_old_pcache(game, cache, ".bin", 1);
    move_as(game, "mkw_vk_pipelines.stamp", cache, "longshot_vk_pipelines.stamp");   /* (which translator made them) */
    each_old_pcache(game, cache, ".tmp", 0);     /* (a write cut short: never read) */
    each_old_pcache(game, cache, ".tmp-*", 0);   /* (one with its writer's own name, gpu/vk/pipeline_cache_file.h) */
    for (size_t i = 0; i < sizeof old_locks / sizeof *old_locks; i++) {
        char path[HOS_PATH_CAP];
        snprintf(path, sizeof path, "%s%s", game, old_locks[i]);
        DeleteFileA(path);
    }
    for (size_t i = 0; i < sizeof made_again / sizeof *made_again; i++) {
        char path[HOS_PATH_CAP];
        snprintf(path, sizeof path, "%s%s", game, made_again[i]);
        DeleteFileA(path);
    }
}

void hos_game_layout_log(void) {
    if (moved) hos_log("game folder: %d logs and shader caches moved into its logs and cache folders", moved);
    if (kept) hos_log("game folder: %d files stayed where they were (one of that name was there already): %s, ...", kept, kept_first);
}
