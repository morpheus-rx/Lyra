/* Mods, in the layout emulators use, so RomFS mods made for them work as they are:
     <mods>/<name>/romfs/...          files that replace (or add to) the game's RomFS
     <mods>/<name>/exefs/*.ips        ExeFS patches (IPS, IPS32, IPSwitch .pchtxt) for the game's code
     <mods>/<name>/cheats/<id>.txt    Atmosphere cheats (game/cheats.c), <id> the first 8 bytes of the code's build id
   <mods> is the "mods" folder beside the executable, or HOS_MODS=<dir>. A mod may sit deeper, as emulators keep them
   (<mods>/contents/<title id>/<name>/romfs): any folder holding a romfs, exefs or cheats folder is a mod. Folders whose names
   start with '-' or '_' are left out (off).
   (hookshot) The order and the switches: the Insert menu's Mods tab, kept in mods.json beside the player's settings file (in
   the profile, else in the game folder: state_file; mods_list.h has the file's shape: "mods", an entry a mod with its
   id "local/<name>" and "enabled", in the list's order, and "cheats" for the cheats' switches). A mod the file does not name
   goes after the named ones, by name, and is on: with no file the order is the folders' names. When two mods have the same
   file, the one lower in the list wins (with no file: the one whose name sorts last, as before). A change in the menu
   applies at the next start (what the game reads is indexed at the start). The game folder's mods.json is copied into the
   profile once, as the settings are (carry_state).
   Every mod file is indexed once at the start (no disk lookups per open); nn_fs.c asks hos_mods_romfs for each rom:
   path and lists a folder's mod-only entries with the game's own (hos_mods_dir_extras). HOS_FS_OVERLAY (nn_fs.c) is
   looked at after this, so a test overlay wins over mods.
   (hookshot) The resource size table (restbl.h): when the mods serve files, the game's table (the button prompts' font entry
   raised in it, host/prompts.c) is served with every enabled mod's own table merged in (an entry larger than the game's wins)
   and the entry of every file a mod serves raised to what its size needs: two mods that each grow files load together. Written to
   modcache/rsizetable.zs in the game folder at each start that needs it (merge_sizes).
   (hookshot) ExeFS patches are applied when the game is built (builder/crates/game-files/src/patches.rs: the code is compiled ahead of time from
   the patched instructions, their data writes are in image.bin), and only a manifest mod's: the builder reads no mod in this
   layout (docs/dev/reference/mods.md, "One mod format": `Lyra.exe mod import` makes one a manifest mod). The build lists
   what it applied in exefs_patches.txt in the game folder; a patch file the list does not have with the same contents is not
   in the game, and the menu says so.
   From Skybound's loader (NotRexed/SkyboundTotk a64-kit/hos/mods.c, MIT): its RomFS part. The list, its order and switches and
   the size table's merge after valentderah/totk-pc-recomp runtime/mods.c and romfs.c (MIT, Copyright (c) 2026 Valiantsin
   Dzerakh; the notice is in restbl.h). */
#include "game_host.h"   /* (what the host gives the game: host/game_host.h) */
#include "mods_list.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

uint8_t *hos_zs_read(const char *path, size_t *n, size_t limit);   /* zs.c */
uint64_t hos_zs_content_size(const char *path);
uint8_t *hos_zs_read_romfs(const char *rel, size_t *n, size_t limit);
uint64_t hos_zs_romfs_content_size(const char *rel);
int hos_zs_write(const char *path, const uint8_t *data, size_t n);

typedef struct { char *key; char *host; char *rel; uint64_t size; int is_dir, logged, mod; } Entry;   /* key: romfs path, lower case, '/' */
static Entry *table;
static size_t table_cap, table_n;

static uint64_t hash_str(const char *s) {
    uint64_t h = 0xcbf29ce484222325ull;
    for (; *s; s++) h = (h ^ (uint8_t)*s) * 0x100000001b3ull;
    return h;
}
static void lower_slash(char *s) {
    for (; *s; s++) *s = *s == '\\' ? '/' : (char)hos_romfs_fold((unsigned char)*s);
}
static const char *last_sep(const char *s) {   /* (a host path: '\' on Windows, '/' from host/posix) */
    const char *b = strrchr(s, '\\'), *f = strrchr(s, '/');
    return b > f ? b : f;
}
static Entry *find(const char *key) {
    if (!table_cap) return NULL;
    for (size_t i = hash_str(key) & (table_cap - 1);; i = (i + 1) & (table_cap - 1)) {
        if (!table[i].key) return NULL;
        if (!strcmp(table[i].key, key)) return &table[i];
    }
}

/* ---- the mods: the folders under root, in the list's order (a mod: a folder holding romfs, exefs or cheats) */
typedef struct {
    char path[HOS_PATH_CAP], name[HOS_PATH_CAP];
    int enabled, start_enabled;
    int romfs, exefs, cheats;               /* what it has */
    int files, replaced, added, overridden; /* its RomFS files; those the game has, those it has not; those a mod below takes */
    int exefs_files, exefs_built, exefs_waiting, exefs_other, exefs_bad;   /* its ExeFS patch files, by their state */
    char exefs_note[160];
    int cheat_count;                        /* cheats.c: the cheats of its file */
    char detail[320], note[320];            /* the Mods tab's lines (mod_text) */
} Mod;
static Mod *mods;
static int nmods, cap_mods;
static char root_dir[HOS_PATH_CAP], state_path[HOS_PATH_CAP], cache_dir[HOS_PATH_CAP];
#define MODS_KEY_NONE 0xcbf29ce484222325ull   /* (state_key with no mods: FNV-1a's offset basis) */
/* the order and the switches at the start: state_key. With no mods folder, or none in it, hos_mods_init returns before
   it takes it, so it starts as state_key's answer for no mods: else the menu counted "the mods" as changed at every
   close and asked to restart (found on Hookshot, their pull request 3007) */
static uint64_t start_key = MODS_KEY_NONE;

static void put(const char *key, const char *host, const char *rel, uint64_t size, int is_dir, int mod) {
    if ((table_n + 1) * 2 > table_cap) {   /* (grow: rehash) */
        Entry *old = table;
        const size_t old_cap = table_cap;
        table_cap = table_cap ? table_cap * 2 : 1024;
        table = (Entry *)calloc(table_cap, sizeof *table);
        table_n = 0;
        for (size_t i = 0; i < old_cap; i++)
            if (old[i].key) {
                size_t j = hash_str(old[i].key) & (table_cap - 1);
                while (table[j].key) j = (j + 1) & (table_cap - 1);
                table[j] = old[i];
                table_n++;
            }
        free(old);
    }
    size_t i = hash_str(key) & (table_cap - 1);
    while (table[i].key && strcmp(table[i].key, key)) i = (i + 1) & (table_cap - 1);
    if (!table[i].key) {
        table[i].key = _strdup(key), table_n++;
    } else {
        if (!is_dir && !table[i].is_dir && table[i].mod >= 0 && table[i].mod != mod) mods[table[i].mod].overridden++;
        free(table[i].host);
        free(table[i].rel);
    }
    table[i].host = _strdup(host);
    table[i].rel = _strdup(rel);
    table[i].size = size;
    table[i].is_dir = is_dir;
    table[i].mod = mod;
}

/* (hookshot) the size tables the mods carry: those for this game version (the game's own name) are merged into it, those for
   another version give only their entries for the files their own mod serves */
typedef struct { char *host, *key; int mod, other; } Shipped;
static Shipped *shipped;
static int nshipped;
static char sizes_rel[HOS_ROMFS_PATH];   /* the game's table, its RomFS path ("System/Resource/ResourceSizeTable...zs"), "" none */
static char sizes_key[HOS_ROMFS_PATH];   /* the same, lower case */
static char sizes_served[HOS_PATH_CAP];   /* the table served in the game's place: the merged one, or a mod's as it is (merge_failed) */
static int sizes_merged;              /* sizes_served is the merged table */
static char sizes_fallback[HOS_PATH_CAP]; /* no merge: the last enabled mod's own table for this version, served as host/prompts.c makes it */
static int is_sizes(const char *key) {   /* (any version's: lower case) */
    const size_t n = strlen(key);
    return !strncmp(key, "system/resource/resourcesizetable.", 34) && n > 14 && !strcmp(key + n - 14, ".rsizetable.zs");
}

/* the game file a RomFS path names, its letters in any case (a mod may ship ui/... where the game has UI/...): 1 with
   its spelling in the game's files (spelled) and its size (romfs.h) */
static int game_file(const char *rel, char *spelled, size_t cap, uint64_t *size) {
    return hos_romfs_case(rel, spelled, cap) && hos_romfs_stat(spelled, size) == 1;
}

/* a RomFS path in the game's own case: the size table's keys are CRC32s of the game's paths. The path as it is where the
   game has no such file */
static void game_case(const char *rel, char *out, size_t cap) { hos_romfs_case(rel, out, cap); }

/* a mod's romfs folder, recursively: rel is the path inside the RomFS so far ("" at its root) */
static int index_romfs(const char *host_dir, const char *rel, int depth, int mod) {
    if (depth > 32) return 0;   /* (longshot: no RomFS is this deep) */
    if (!depth) {   /* (longshot) the romfs folder itself a link (to / in a mod's archive): the walk covered the whole disk */
        const DWORD at = GetFileAttributesA(host_dir);
        if (at != INVALID_FILE_ATTRIBUTES && (at & FILE_ATTRIBUTE_REPARSE_POINT)) {
            hos_log("mods: %s is a link to a folder: left out", host_dir);
            return 0;
        }
    }
    char pat[HOS_PATH_CAP];
    if ((size_t)snprintf(pat, sizeof pat, "%s\\*", host_dir) >= sizeof pat) {
        hos_log("mods: %s: its path is too long: left out", host_dir);
        return 0;
    }
    WIN32_FIND_DATAA fd;
    HANDLE f = FindFirstFileA(pat, &fd);
    if (f == INVALID_HANDLE_VALUE) return 0;
    int files = 0;
    do {
        if (!strcmp(fd.cFileName, ".") || !strcmp(fd.cFileName, "..")) continue;
        char host[HOS_PATH_CAP], key[MAX_PATH], sub_rel[MAX_PATH];   /* (key, sub_rel: in the RomFS) */
        /* (a path that does not fit is left out, said: a cut one would serve another file, or none) */
        if ((size_t)snprintf(host, sizeof host, "%s\\%s", host_dir, fd.cFileName) >= sizeof host ||
            (size_t)snprintf(sub_rel, sizeof sub_rel, "%s%s%s", rel, *rel ? "/" : "", fd.cFileName) >= sizeof sub_rel) {
            hos_log("mods: %s\\%s: its path is too long: left out", host_dir, fd.cFileName);
            continue;
        }
        /* (longshot) a link to a folder is not followed (two links back up made the walk endless); links to files are
           (mod managers place files as links) */
        if ((fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) && (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) {
            hos_log("mods: %s is a link to a folder: left out", host);
            continue;
        }
        snprintf(key, sizeof key, "%s", sub_rel);
        lower_slash(key);
        const int is_dir = (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
        if (!is_dir && is_sizes(key)) {   /* (a size table: merged, never served as it is) */
            shipped = (Shipped *)realloc(shipped, sizeof *shipped * (size_t)(nshipped + 1));
            shipped[nshipped++] = (Shipped){_strdup(host), _strdup(key), mod, strcmp(key, sizes_key) != 0};
            for (char *p = shipped[nshipped - 1].host; *p; p++) if (*p == '\\') *p = '/';   /* (read with fopen: hos_zs_read) */
            continue;   /* (not one of its files: the merged table is served in the game's) */
        }
        put(key, host, sub_rel, ((uint64_t)fd.nFileSizeHigh << 32) | fd.nFileSizeLow, is_dir, mod);
        if (is_dir) {
            files += index_romfs(host, sub_rel, depth + 1, mod);
        } else {
            char game[HOS_PATH_CAP];
            if (game_file(sub_rel, game, sizeof game, NULL)) mods[mod].replaced++;
            else mods[mod].added++;
            files++;
        }
    } while (FindNextFileA(f, &fd));
    FindClose(f);
    return files;
}

static int dir_exists(const char *path) {
    const DWORD at = GetFileAttributesA(path);
    return at != INVALID_FILE_ATTRIBUTES && (at & FILE_ATTRIBUTE_DIRECTORY);
}

static void find_mods(const char *dir, const char *name, int depth) {
    char probe[HOS_PATH_CAP];
    snprintf(probe, sizeof probe, "%s\\romfs", dir);
    const int has_romfs = dir_exists(probe);
    snprintf(probe, sizeof probe, "%s\\exefs", dir);
    const int has_exefs = dir_exists(probe);
    snprintf(probe, sizeof probe, "%s\\cheats", dir);
    const int has_cheats = dir_exists(probe);
    if ((has_romfs || has_exefs || has_cheats) && depth > 0) {
        if (nmods == cap_mods) mods = (Mod *)realloc(mods, sizeof *mods * (size_t)(cap_mods = cap_mods ? cap_mods * 2 : 16));
        Mod *m = &mods[nmods++];
        memset(m, 0, sizeof *m);
        snprintf(m->path, sizeof m->path, "%s", dir);
        snprintf(m->name, sizeof m->name, "%s", name);
        m->romfs = has_romfs, m->exefs = has_exefs, m->cheats = has_cheats;
        m->enabled = 1;
        return;
    }
    if (depth >= 4) return;
    char pat[HOS_PATH_CAP];
    snprintf(pat, sizeof pat, "%s\\*", dir);
    WIN32_FIND_DATAA fd;
    HANDLE f = FindFirstFileA(pat, &fd);
    if (f == INVALID_HANDLE_VALUE) return;
    do {
        if (!(fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) || fd.cFileName[0] == '.') continue;
        if (fd.cFileName[0] == '-' || fd.cFileName[0] == '_') {
            hos_log("mods: %s\\%s is off (its name starts with %c)", dir, fd.cFileName, fd.cFileName[0]);
            continue;
        }
        char sub[HOS_PATH_CAP], sub_name[HOS_PATH_CAP];
        snprintf(sub, sizeof sub, "%s\\%s", dir, fd.cFileName);
        snprintf(sub_name, sizeof sub_name, "%s%s%s", name, *name ? "/" : "", fd.cFileName);
        find_mods(sub, sub_name, depth + 1);
    } while (FindNextFileA(f, &fd));
    FindClose(f);
}
static int mod_cmp(const void *a, const void *b) { return _stricmp(((const Mod *)a)->name, ((const Mod *)b)->name); }

/* ---- mods.json: the order and the switches (and the cheats', cheats.c). mods_list.h reads and writes its text */
static ModsList list;   /* the file as last read or written: every entry, those of mods that are not there too, and what else it holds */
typedef struct { char *key; int on; } CheatSwitch;
static CheatSwitch *cheat_switches;   /* the cheats switched in this run (the others' switches are the list's) */
static int ncheat_switches;
typedef struct { char *name; int enabled; } Synced;
static Synced *synced;   /* the Mods tab's order and switches when the list was last read or written: what differs is this run's change */
static int nsynced;
static int list_bad, unsaved;           /* mods.json is not a list; the last change could not be written: the Mods tab says so (mod_text) */

/* A file under limit bytes, a NUL after it, *len its length. NULL with *why: it cannot be opened or held (which may pass), or
   is too large (which does not) */
static const char cannot_open[] = "it cannot be opened", too_large[] = "it is too large";
static char *read_bytes(const char *path, long limit, size_t *len, const char **why) {
    FILE *f = fopen(path, "rb");
    if (!f) {
        *why = cannot_open;
        return NULL;
    }
    fseek(f, 0, SEEK_END);
    const long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    char *s = n >= 0 && n < limit ? (char *)malloc((size_t)n + 1) : NULL;
    if (s) s[*len = fread(s, 1, (size_t)n, f)] = 0;
    else *why = n >= limit ? too_large : cannot_open;
    fclose(f);
    return s;
}
static char *read_text(const char *path) {
    size_t len;
    const char *why;
    return read_bytes(path, 16 << 20, &len, &why);
}
static int path_exists(const char *path) { return GetFileAttributesA(path) != INVALID_FILE_ATTRIBUTES; }
static int same_path(const char *a, const char *b) {
#ifdef _WIN32
    return !_stricmp(a, b);
#else
    return !strcmp(a, b);
#endif
}
/* text as the file at path, whole or not at all: written beside it and moved over it. Another program that has the file open
   (a launcher reading it, a scanner) stops the move on Windows for a moment: tried again for about a tenth of a second */
static int write_file(const char *path, const char *text, size_t len) {
    char tmp[HOS_PATH_CAP + 8];
    snprintf(tmp, sizeof tmp, "%s.new", path);
    FILE *f = fopen(tmp, "wb");
    if (!f) return 0;
    const int written = fwrite(text, 1, len, f) == len, closed = fclose(f) == 0;
    for (int i = 0; written && closed && i < 8; i++) {
        if (i) Sleep(15);
        if (MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING)) return 1;
    }
    remove(tmp);
    return 0;
}

/* Where mods.json is: beside the player's settings file (host/options_path.c chose it: the profile's, the same for every
   build it plays), and in the game folder when the settings are there (no profile) or nowhere. One rule for both files: an
   update into a new folder keeps the list */
static void state_file(const char *game_dir) {
    const char *options = hos_options_file(), *sep = options[0] ? last_sep(options) : NULL;
    const int n = sep ? snprintf(state_path, sizeof state_path, "%.*smods.json", (int)(sep + 1 - options), options) : -1;
    if (n < 0 || n >= (int)sizeof state_path) snprintf(state_path, sizeof state_path, "%smods.json", game_dir);
}

/* The game folder's list into the profile, once: a player who started the game by itself and plays a profile now keeps their order and switches, as they keep their settings (host/options_path.c hos_options_carry, and by its
   rules: when the profile has no list, a copy that leaves the game folder's file as it is, which is the list again when the
   game is started without a profile). Only a file that is a list is carried */
static void carry_state(const char *game_dir) {
    const char *why = "";
    char beside[HOS_PATH_CAP];
    snprintf(beside, sizeof beside, "%smods.json", game_dir);
    if (same_path(beside, state_path) || path_exists(state_path) || !path_exists(beside)) return;
    size_t len = 0;
    char *text = read_bytes(beside, MODS_LIST_MAX, &len, &why);
    ModsList carried;
    if (!text || !mods_list_parse(&carried, text, len, &why)) {
        hos_log("mods: %s is not a list of mods (%s): not copied to %s", beside, why, state_path);
    } else {
        mods_list_free(&carried);
        if (write_file(state_path, text, len)) {
            hos_log("mods: the list in %s was copied to %s, where every build the launcher starts reads it now (the game "
                    "folder's copy is left as it is: it is the list when the game is started by itself)", beside, state_path);
        } else {   /* (a profile that cannot be written: this run reads and keeps the game folder's, as the settings do) */
            hos_log("mods: %s could not be copied to %s: this run keeps the game folder's", beside, state_path);
            snprintf(state_path, sizeof state_path, "%s", beside);
        }
    }
    free(text);
}

/* A mod's id in mods.json: "local/" and its path under the mods folder, until mods have manifests. The game's file names
   are UTF-8 (on Windows by the exe's manifest: builder/crates/build-compile/src/generated/res.rs), which is what the file holds. 0 (out "") for a name
   that is not (bytes of a Linux folder's name; a name outside ASCII on a Windows from before the manifest's code page):
   that mod is never named in the file, so it is on and after the named ones. An id is the folder's name exactly as the disk
   has it: compared byte for byte, here and in the build, on every system */
static int mod_id(const char *name, char *out, size_t cap) {
    if (mods_list_utf8(name) && snprintf(out, cap, "local/%s", name) < (int)cap) return 1;
    out[0] = 0;
    return 0;
}

/* The Mods tab's order and switches as the list has them now: from here on, what differs is a change of this run */
static void sync_tab(void) {
    for (int i = 0; i < nsynced; i++) free(synced[i].name);
    Synced *grown = (Synced *)realloc(synced, sizeof *synced * (size_t)(nmods + 1));
    nsynced = 0;
    if (!grown) return;
    synced = grown;
    for (; nsynced < nmods; nsynced++) synced[nsynced] = (Synced){_strdup(mods[nsynced].name), mods[nsynced].enabled};
}
static int tab_moved(void) {   /* the tab's order is not the one last read or written */
    if (nsynced != nmods) return 1;
    for (int i = 0; i < nmods; i++)
        if (!synced[i].name || strcmp(synced[i].name, mods[i].name)) return 1;
    return 0;
}
static int tab_switched(const Mod *m) {   /* this mod's switch is not the one last read or written */
    for (int i = 0; i < nsynced; i++)
        if (synced[i].name && !strcmp(synced[i].name, m->name)) return synced[i].enabled != m->enabled;
    return 1;
}

/* What a mod's note on the Mods tab says first about the list itself, on every mod: the file is not a list (every mod is on,
   which the tab would not show otherwise); the last change is not saved */
static void list_note(Mod *m) {
    if (!list_bad && !unsaved) return;
    char own[sizeof m->note];
    snprintf(own, sizeof own, "%s", m->note);
    snprintf(m->note, sizeof m->note, "%s%s%s", list_bad ? "mods.json is not a list of mods, so every mod is on (the log says why). " : "",
             unsaved ? "The last change is not saved yet: mods.json could not be written. " : "", own);
    const size_t n = strlen(m->note);
    if (n && m->note[n - 1] == ' ') m->note[n - 1] = 0;
}

/* the list in the file's order (the named first, the rest by name, on), the switches as it says */
static void read_state(void) {
    qsort(mods, (size_t)nmods, sizeof *mods, mod_cmp);
    const int there = path_exists(state_path);
    size_t len = 0;
    const char *why = "";
    char *text = there ? read_bytes(state_path, MODS_LIST_MAX, &len, &why) : NULL;
    if (text && mods_list_parse(&list, text, len, &why)) {
        hos_log("mods: the list (the order and the switches) is %s", state_path);
    } else if (there) {
        /* (not a list: nothing of it is used, and it is not written over here. write_state keeps it aside first) */
        list_bad = 1;
        hos_log("mods: %s is not a list of mods (%s): every mod is on, in the order of the folders' names, until the Mods tab "
                "changes something, which keeps this file as mods.json.bad and writes a new one", state_path, why);
    } else {
        hos_log("mods: no list yet (%s): every mod is on, in the order of the folders' names", state_path);
    }
    free(text);
    char (*ids)[HOS_PATH_CAP + 8] = malloc(sizeof *ids * (size_t)(nmods + 1));
    for (int i = 0; ids && i < nmods; i++)
        if (!mod_id(mods[i].name, ids[i], sizeof ids[i]))
            hos_log("mods: %s: mods.json cannot name this folder (its name is not UTF-8 text), so the mod is on, after the named "
                    "ones, at every start", mods[i].name);
    int placed = 0;
    for (int e = 0; ids && e < list.nmods; e++)   /* (an id twice: its first entry counts, the mod is placed by then) */
        for (int i = placed; i < nmods; i++) {
            if (!ids[i][0] || strcmp(ids[i], list.mods[e].id)) continue;
            Mod m = mods[i];
            char id[HOS_PATH_CAP + 8];
            memcpy(id, ids[i], sizeof id);
            memmove(&mods[placed + 1], &mods[placed], sizeof *mods * (size_t)(i - placed));
            memmove(&ids[placed + 1], &ids[placed], sizeof *ids * (size_t)(i - placed));
            m.enabled = list.mods[e].enabled;
            memcpy(ids[placed], id, sizeof id);
            mods[placed++] = m;
            break;
        }
    free(ids);
    sync_tab();
}

/* One mod's entry as it is written: its entry in the file with what else that holds, or a new one; the switch the tab's
   when this run changed it (or the file does not name the mod), else the file's */
static ModsListMod written_entry(int i, int entry, const char *id) {
    ModsListMod m = entry >= 0 ? list.mods[entry] : (ModsListMod){_strdup(id), 1, NULL, 0};
    if (entry < 0 || tab_switched(&mods[i])) m.enabled = mods[i].enabled;
    return m;
}

/* mods.json written again: the file as it is now (the launcher may have written it since the start) with what the Mods tab
   changed in this run, and nothing else of the tab's: a switch the tab changed is the tab's, the others stay the file's; the
   order is the tab's when the tab moved a mod, else the file's (so a mod both changed takes the tab's, and a move in the tab
   takes the whole order). An entry of a mod that is not there stays in its place, with what else it holds; an entry of a mod
   that is there goes with its mod; a mod the file did not name gets an entry, after the others. A file that is not a list
   is kept aside as mods.json.bad first, never written over. 1 when the file is written; 0 with the change kept for the next
   write (unsaved) */
static int write_state(void) {
    if (!state_path[0]) return 0;
    const DWORD at = GetFileAttributesA(state_path);
    if (at != INVALID_FILE_ATTRIBUTES) {
        size_t len = 0;
        const char *why = "";
        char *text = read_bytes(state_path, MODS_LIST_MAX, &len, &why);
        ModsList now;
        if (text && mods_list_parse(&now, text, len, &why)) {
            mods_list_free(&list);
            list = now;
        } else if (!text && why == cannot_open && !(at & FILE_ATTRIBUTE_DIRECTORY)) {   /* (another program has it for itself, or
                                                                                       no memory: not a verdict on the file) */
            hos_log("mods: %s cannot be opened now: the change is kept and written at the next one", state_path);
            unsaved = 1;
            return 0;
        } else {
            char bad[HOS_PATH_CAP + 8];
            snprintf(bad, sizeof bad, "%s.bad", state_path);
            if (!MoveFileExA(state_path, bad, MOVEFILE_REPLACE_EXISTING)) {
                hos_log("mods: %s is not a list of mods (%s) and cannot be kept aside as %s: left as it is, the change is "
                        "not saved", state_path, why, bad);
                free(text);
                unsaved = 1;
                return 0;
            }
            hos_log("mods: %s was not a list of mods (%s): kept as %s, and a new list is written", state_path, why, bad);
        }
        free(text);
    }
    const int old = list.nmods, moved = tab_moved();
    char (*ids)[HOS_PATH_CAP + 8] = malloc(sizeof *ids * (size_t)(nmods + 1));
    int *entry = (int *)malloc(sizeof *entry * (size_t)(nmods + 1));   /* each mod's entry in the file, -1 none */
    int *owner = (int *)malloc(sizeof *owner * (size_t)(old + 1));     /* each entry's mod, -1 one that is not there */
    ModsListMod *out = (ModsListMod *)calloc((size_t)(old + nmods) + 1, sizeof *out);
    if (!ids || !entry || !owner || !out) {
        free(ids), free(entry), free(owner), free(out);
        hos_log("mods: cannot write %s (out of memory)", state_path);
        unsaved = 1;
        return 0;
    }
    for (int e = 0; e < old; e++) owner[e] = -1;
    for (int i = 0; i < nmods; i++) {
        entry[i] = -1;
        if (!mod_id(mods[i].name, ids[i], sizeof ids[i])) continue;
        for (int e = 0; e < old && entry[i] < 0; e++)
            if (owner[e] < 0 && !strcmp(list.mods[e].id, ids[i])) entry[i] = e, owner[e] = i;
    }
    int n = 0, k = 0;
    for (int e = 0; e <= old; e++) {   /* (the entries' places, then what the file did not name) */
        if (e < old && owner[e] < 0) {
            out[n++] = list.mods[e];
        } else if (e < old && !moved) {   /* (the file's order stands) */
            out[n++] = written_entry(owner[e], e, ids[owner[e]]);
        } else {   /* (the tab's order: a mod's place is filled with the next mod of the tab's list; after the last place, the rest) */
            for (; k < nmods; k++) {
                if (!ids[k][0] || (!moved && entry[k] >= 0)) continue;   /* (a name the file cannot hold; a mod written in its place) */
                out[n++] = written_entry(k, entry[k], ids[k]);
                if (e < old) {
                    k++;
                    break;
                }
            }
        }
    }
    free(list.mods), free(ids), free(entry), free(owner);
    list.mods = out, list.nmods = n;
    for (int i = 0; i < ncheat_switches; i++) mods_list_cheat_set(&list, cheat_switches[i].key, cheat_switches[i].on);
    size_t len = 0;
    char *text = mods_list_write(&list, &len);
    if (text && len >= MODS_LIST_MAX) {   /* (written a line a mod, a file near the limit grows past it: never a file nobody reads) */
        hos_log("mods: %s would be %zu bytes, too large to be read again: left as it is, the change is not saved", state_path, len);
        free(text);
        unsaved = 1;
        return 0;
    }
    const int ok = text && write_file(state_path, text, len);
    free(text);
    if (ok) {
        sync_tab();
        list_bad = unsaved = 0;
        return 1;
    }
    hos_log("mods: cannot write %s: the change is kept and written at the next one", state_path);
    unsaved = 1;
    return 0;
}

/* the order and the switches as one number: what the menu compares with the start's */
static uint64_t state_key(void) {
    uint64_t h = MODS_KEY_NONE;
    for (int i = 0; i < nmods; i++) {
        for (const char *p = mods[i].name; *p; p++) h = (h ^ (uint8_t)*p) * 0x100000001b3ull;
        h = (h ^ (uint64_t)(mods[i].enabled ? 0x101 : 0x100)) * 0x100000001b3ull;
    }
    return h;
}

/* ---- ExeFS patches: what the build applied (exefs_patches.txt, builder/crates/game-files/src/patches.rs) against the files there now */
static uint32_t fnv32_file(const char *path, int *ok) {
    FILE *f = fopen(path, "rb");
    uint32_t h = 0x811C9DC5u;
    *ok = f != NULL;
    if (!f) return h;
    int c;
    while ((c = getc(f)) != EOF) h = (h ^ (uint8_t)c) * 0x01000193u;
    fclose(f);
    return h;
}
static int ends_ci(const char *s, const char *tail) {
    const size_t n = strlen(s), t = strlen(tail);
    return n >= t && !_stricmp(s + n - t, tail);
}

/* each ExeFS patch file of each mod against the build's list: applied (code, data), another game version's, unusable, or
   waiting for the next build; and the files the build applied that are no longer there as they were */
static void exefs_status(const char *game_dir) {
    char list_path[HOS_PATH_CAP];
    snprintf(list_path, sizeof list_path, "%sexefs_patches.txt", game_dir);
    char *built = read_text(list_path);
    int stale = 0;
    for (int i = 0; i < nmods; i++) {
        Mod *m = &mods[i];
        if (!m->exefs) continue;
        char pat[HOS_PATH_CAP];
        snprintf(pat, sizeof pat, "%s\\exefs\\*", m->path);
        WIN32_FIND_DATAA fd;
        HANDLE f = FindFirstFileA(pat, &fd);
        if (f == INVALID_HANDLE_VALUE) continue;
        do {
            if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) || !(ends_ci(fd.cFileName, ".ips") || ends_ci(fd.cFileName, ".pchtxt")))
                continue;
            char path[HOS_PATH_CAP], want[HOS_PATH_CAP + 64];
            snprintf(path, sizeof path, "%s/exefs/%s", m->path, fd.cFileName);
            for (char *p = path; *p; p++) if (*p == '\\') *p = '/';
            int ok;
            const uint32_t h = fnv32_file(path, &ok);
            if (!ok) continue;
            m->exefs_files++;
            snprintf(want, sizeof want, "%s\t%s\t%08x\t", m->name, fd.cFileName, h);
            const char *line = built ? strstr(built, want) : NULL;
            while (line && line != built && line[-1] != '\n') line = strstr(line + 1, want);
            const char *kind = line ? line + strlen(want) : "";
            if (!line) {
                m->exefs_waiting++;
            } else if (!strncmp(kind, "code", 4) || !strncmp(kind, "data", 4)) {
                m->exefs_built++;
                if (!m->enabled) stale++;
            } else if (!strncmp(kind, "other", 5)) {
                m->exefs_other++;
            } else if (!strncmp(kind, "empty", 5)) {
                m->exefs_built++;
            } else {
                m->exefs_bad++;
                const char *tab = strchr(kind, '\t'), *end = tab ? strchr(tab + 1, '\n') : NULL;
                if (tab && !m->exefs_note[0])
                    snprintf(m->exefs_note, sizeof m->exefs_note, "%.*s", (int)(end ? end - tab - 1 : (long)strlen(tab + 1)), tab + 1);
            }
            hos_log("mods: %s: ExeFS %s: %s", m->name, fd.cFileName, !line ? m->enabled ? "not in the game yet: it is applied when the game is built again" : "not applied: its mod is off"
                    : !strncmp(kind, "code", 4) || !strncmp(kind, "data", 4) ? "built into the game"
                    : !strncmp(kind, "other", 5) ? "for another game version: not used"
                    : !strncmp(kind, "empty", 5) ? "changes nothing in this version" : "cannot be applied");
        } while (FindNextFileA(f, &fd));
        FindClose(f);
    }
    if (built) {   /* (applied files whose mod is gone or off: their code stays in the game until it is built again) */
        for (const char *line = built; *line;) {
            const char *end = strchr(line, '\n');
            const size_t len = end ? (size_t)(end - line) : strlen(line);
            const char *tab = memchr(line, '\t', len);
            if (tab && line[0] != '#') {
                const char *kind = line;
                for (int t = 0; t < 3 && kind; t++) kind = memchr(kind, '\t', len - (size_t)(kind - line)), kind = kind ? kind + 1 : NULL;
                int found = 0;
                for (int i = 0; i < nmods && !found; i++)
                    found = strlen(mods[i].name) == (size_t)(tab - line) && !strncmp(mods[i].name, line, (size_t)(tab - line));
                if (!found && kind && (!strncmp(kind, "code", 4) || !strncmp(kind, "data", 4))) stale++;
            }
            line = end ? end + 1 : line + len;
        }
        if (stale)
            hos_log("mods: %d ExeFS patch files built into the game belong to mods that are off or gone: they stay in it until it is "
                    "built again", stale);
    }
    free(built);
}

/* ---- the size table */
static int fit_sizes(void) {
    if (!sizes_rel[0]) return 0;
    int any = nshipped > 0;
    for (size_t i = 0; i < table_cap && !any; i++) any = table[i].key && !table[i].is_dir;
    if (!any) return 0;
    const int64_t t0 = hos_now_ns();
    size_t n = 0;
    uint8_t *raw = hos_zs_read_romfs(sizes_rel, &n, 64u << 20);
    Restbl *base = raw ? restbl_parse(raw, n) : NULL;
    free(raw);
    /* (the game's own table; the button prompts' font entry raised in it as prompts.c raises it in the table it serves without
       mods (hos_prompts_font_entry, asked here, not through hos_prompts_romfs, as its first call chooses the controller's face,
       which is not known yet). Never a table the build made: another dump or game version may have made it, #1109) */
    Restbl *out = NULL;
    if ((raw = hos_zs_read_romfs(sizes_rel, &n, 64u << 20))) {
        out = restbl_parse(raw, n);
        free(raw);
    }
    uint32_t hos_prompts_font_entry(uint32_t entry);   /* prompts.c */
    uint32_t font_entry = 0, font_need = 0;
    char font_key[HOS_PATH_CAP];
    restbl_key("Font2/Scalable/External.Nin_Ounce_NVN2.bfotf.zs", font_key, sizeof font_key);
    if (base && out && restbl_get(base, font_key, &font_entry) && (font_need = hos_prompts_font_entry(font_entry)) > font_entry)
        restbl_raise(out, font_key, font_need);
    if (!base || !out) {   /* (as without the merge: the last enabled mod's own table, sizes_fallback) */
        hos_log("mods: cannot read the resource size table %s: %s", sizes_rel,
                sizes_fallback[0] ? "the last mod's own table is served" : "mod files larger than the game's may not load");
        restbl_free(base);
        restbl_free(out);
        return 0;
    }
    int tables = 0, merged = 0, raised = 0, estimated = 0;
    for (int s = 0; s < nshipped; s++) {
        raw = hos_zs_read(shipped[s].host, &n, 64u << 20);
        Restbl *t = raw ? restbl_parse(raw, n) : NULL;
        free(raw);
        if (!t) {
            hos_log("mods: %s is not a resource size table: left out", shipped[s].host);
            continue;
        }
        tables++;
        if (!shipped[s].other && mods[shipped[s].mod].enabled) {
            merged += restbl_merge(out, base, t);
        } else if (mods[shipped[s].mod].enabled) {   /* (another version's: the entries of its own mod's files) */
            for (size_t i = 0; i < table_cap; i++) {
                char key[HOS_PATH_CAP];
                uint32_t size;
                if (table[i].key && !table[i].is_dir && table[i].mod == shipped[s].mod &&
                    restbl_get(t, restbl_key(table[i].rel, key, sizeof key), &size))
                    merged += restbl_raise(out, key, size);
            }
        }
        restbl_free(t);
    }
    for (size_t i = 0; i < table_cap; i++) {   /* (each file a mod serves: the entry its size needs) */
        const Entry *e = &table[i];
        if (!e->key || e->is_dir) continue;
        char key[HOS_PATH_CAP], game[HOS_PATH_CAP], host[HOS_PATH_CAP];
        restbl_key(e->rel, key, sizeof key);
        snprintf(host, sizeof host, "%s", e->host);
        for (char *p = host; *p; p++) if (*p == '\\') *p = '/';
        const int zs = ends_ci(e->rel, ".zs");
        const uint64_t now = zs ? hos_zs_content_size(host) : e->size;
        uint32_t entry, want;
        uint64_t game_size = 0;
        if (game_file(e->rel, game, sizeof game, &game_size)) {
            if (!restbl_get(base, key, &entry)) {   /* (the mod's path in another case than the game's, or no entry at all) */
                char cased[HOS_PATH_CAP];
                game_case(e->rel, cased, sizeof cased);
                if (!strcmp(cased, e->rel) || !restbl_get(base, restbl_key(cased, key, sizeof key), &entry))
                    continue;   /* (the game sizes it without the table: streamed) */
            }
            const uint64_t was = zs ? hos_zs_romfs_content_size(game) : game_size;
            want = restbl_grow(key, entry, was, now);
        } else {   /* (a file the game has not: an estimate, unless a mod's own table gives it) */
            uint32_t have;
            if (restbl_get(out, key, &have)) continue;
            want = restbl_estimate(key, now);
            estimated += want != 0;
        }
        raised += want && restbl_raise(out, key, want);
    }
    restbl_free(base);
    int served = 0;
    if (merged || raised) {
        size_t rn = 0;
        uint8_t *bytes = restbl_write(out, &rn);
        CreateDirectoryA(cache_dir, NULL);
        snprintf(sizes_served, sizeof sizes_served, "%srsizetable.zs", cache_dir);
        served = sizes_merged = bytes && hos_zs_write(sizes_served, bytes, rn);
        free(bytes);
        if (!served) {
            hos_log("mods: cannot write %s: the last mod's own table is served, if one has it", sizes_served);
            sizes_served[0] = 0;
        }
    }
    restbl_free(out);
    hos_log("mods: resource size table: %d tables of mods merged (%d entries), %d entries raised for mod files (%d added files "
            "estimated)%s, %.0f ms", tables, merged, raised, estimated, served ? ", served from modcache" : ": the game's fits",
            (hos_now_ns() - t0) / 1e6);
    return served;
}

/* (a folder entry: System/Resource/ResourceSizeTable.*.rsizetable.zs, its letters in any case; the first listed) */
static void size_table_of(void *arg, const char *name, int is_dir, uint64_t size) {
    (void)arg, (void)size;
    if (is_dir || sizes_rel[0] || _strnicmp(name, "ResourceSizeTable.", 18) || !ends_ci(name, ".rsizetable.zs")) return;
    snprintf(sizes_rel, sizeof sizes_rel, "System/Resource/%s", name);
    snprintf(sizes_key, sizeof sizes_key, "%s", sizes_rel);
    lower_slash(sizes_key);
}

/* the game's table: the one System/Resource/ResourceSizeTable.*.rsizetable.zs of the RomFS */
static void find_sizes(void) {
    hos_romfs_list("System/Resource", size_table_of, NULL);
}

static void mod_text(Mod *m);

/* hos_main.c, once the image is loaded (image_path: unused; ExeFS patches are applied when the game is built) */
void hos_mods_init(const char *image_path) {
    (void)image_path;
    char game_dir[HOS_PATH_CAP];
    hos_game_path_a(game_dir, sizeof game_dir);
    char *slash = (char *)last_sep(game_dir);
    if (!slash) return;
    slash[1] = 0;
    if (getenv("HOS_MODS")) snprintf(root_dir, sizeof root_dir, "%s", getenv("HOS_MODS"));
    else snprintf(root_dir, sizeof root_dir, "%smods", game_dir);
    state_file(game_dir);
    snprintf(cache_dir, sizeof cache_dir, "%smodcache/", game_dir);
    carry_state(game_dir);
    if (GetFileAttributesA(root_dir) == INVALID_FILE_ATTRIBUTES) return;
    find_mods(root_dir, "", 0);
    if (!nmods) {
        hos_log("mods: none in %s (a mod: <name>\\romfs, <name>\\exefs or <name>\\cheats)", root_dir);
        return;
    }
    read_state();
    find_sizes();
    for (int i = 0; i < nmods; i++) mods[i].start_enabled = mods[i].enabled;
    start_key = state_key();
    for (int i = 0; i < nmods; i++) {
        Mod *m = &mods[i];
        if (!m->enabled) {
            hos_log("mods: %s: off (the Mods tab)", m->name);
            continue;
        }
        if (m->romfs) {
            char dir[HOS_PATH_CAP];
            snprintf(dir, sizeof dir, "%s\\romfs", m->path);
            m->files = index_romfs(dir, "", 0, i);
        }
        hos_log("mods: %s: %d RomFS files (%d replace the game's, %d added)%s%s", m->name, m->files, m->replaced, m->added,
                m->exefs ? ", ExeFS patches" : "", m->cheats ? ", cheats" : "");
    }
    exefs_status(game_dir);
    /* (the table served when no merged one is: the last enabled mod's own, host/prompts.c merging the prompts' entries into it.
       Without the game's RomFS to tell its name, the first table a mod has stands for it) */
    if (!sizes_key[0] && nshipped) {
        snprintf(sizes_key, sizeof sizes_key, "%s", shipped[0].key);
        for (int s = 0; s < nshipped; s++) shipped[s].other = strcmp(shipped[s].key, sizes_key) != 0;
    }
    for (int s = 0; s < nshipped; s++)
        if (!shipped[s].other && mods[shipped[s].mod].enabled) snprintf(sizes_fallback, sizeof sizes_fallback, "%s", shipped[s].host);
    if (fit_sizes()) {
        /* (served in the game's table's place: hos_mods_romfs) */
    }
    for (int i = 0; i < nmods; i++) mod_text(&mods[i]);
    hos_log("mods: %d mods from %s: %zu RomFS entries", nmods, root_dir, table_n);
}

/* nn_fs.c: the mod file for a RomFS path ("UI/x.zs", no mount, no leading slash), or 0 */
int hos_mods_romfs(const char *rel, char *out, size_t cap) {
    char key[HOS_PATH_CAP];
    snprintf(key, sizeof key, "%s", rel);
    lower_slash(key);
    int hos_prompts_romfs(const char *key, const char *mod, char *out, size_t cap);   /* prompts.c: the button prompts */
    int hos_texts_romfs(const char *key, const char *mod, char *out, size_t cap);   /* texts.c: the texts' PC wording */
    if (sizes_served[0] && !strcmp(key, sizes_key)) {   /* (the merged size table: the prompts' entries are in it) */
        snprintf(out, cap, "%s", sizes_served);
        static volatile LONG told;
        if (InterlockedIncrement(&told) == 1) hos_log("mods: %s <- %s (merged)", rel, sizes_served);
        return 1;
    }
    if (sizes_fallback[0] && !strcmp(key, sizes_key)) {   /* (no merge: the last mod's own table, the prompts' merged in) */
        const int merged = hos_prompts_romfs(key, sizes_fallback, out, cap);
        if (!merged) snprintf(out, cap, "%s", sizes_fallback);
        static volatile LONG told_fallback;
        if (InterlockedIncrement(&told_fallback) == 1)
            hos_log("mods: %s <- %s%s", rel, sizes_fallback, merged ? " (with the button prompts' sizes merged in)" : "");
        return 1;
    }
    Entry *e = table_n ? find(key) : NULL;
    if (!e || e->is_dir) return hos_prompts_romfs(key, NULL, out, cap) || hos_texts_romfs(key, NULL, out, cap);
    const int merged = hos_prompts_romfs(key, e->host, out, cap);   /* (the size table: the prompts' entries merged in) */
    if (!merged) snprintf(out, cap, "%s", e->host);
    static volatile LONG logged;
    if (!e->logged && InterlockedIncrement(&logged) <= 200)
        hos_log("mods: %s <- %s%s", rel, e->host, merged ? " (with the button prompts' sizes merged in)" : "");
    e->logged = 1;
    return 1;
}

/* prompts.c: the mod file for this exact RomFS path, before the prompts' replacements. The size table: none when the
   merged one is served (it keeps the prompts' entries), else the last mod's own (sizes_fallback) */
int hos_mods_file(const char *rel, char *out, size_t cap) {
    char key[HOS_PATH_CAP];
    snprintf(key, sizeof key, "%s", rel);
    lower_slash(key);
    if (sizes_key[0] && !strcmp(key, sizes_key)) {
        if (sizes_served[0] || !sizes_fallback[0]) return 0;
        snprintf(out, cap, "%s", sizes_fallback);
        return 1;
    }
    const Entry *e = table_n ? find(key) : NULL;
    if (!e || e->is_dir) return 0;
    snprintf(out, cap, "%s", e->host);
    return 1;
}

/* nn_fs.c, listing a RomFS folder: fn(arg, name, is_dir, size) for each mod entry directly in it that the game's own
   folder (base_dir, a host path; may not exist) does not have. Returns how many. */
int hos_mods_dir_extras(const char *rel, int all, void (*fn)(void *, const char *, int, uint64_t), void *arg) {
    if (!table_n) return 0;
    char prefix[HOS_PATH_CAP];
    snprintf(prefix, sizeof prefix, "%s", rel);
    lower_slash(prefix);
    size_t pn = strlen(prefix);
    while (pn && prefix[pn - 1] == '/') prefix[--pn] = 0;
    int n = 0;
    for (size_t i = 0; i < table_cap; i++) {
        const Entry *e = &table[i];
        if (!e->key) continue;
        const char *k = e->key;
        if (pn && (strncmp(k, prefix, pn) || k[pn] != '/')) continue;
        const char *name = pn ? k + pn + 1 : k;
        if (!*name || strchr(name, '/')) continue;   /* (deeper) */
        const char *real = last_sep(e->host);   /* (the name as the mod spells it) */
        real = real ? real + 1 : e->host;
        char game[HOS_ROMFS_PATH], spelled[HOS_ROMFS_PATH];
        snprintf(game, sizeof game, "%s/%s", rel, real);
        if (!all && hos_romfs_case(game, spelled, sizeof spelled)) continue;   /* (the game's folder lists it already) */
        fn(arg, real, e->is_dir, e->size);
        n++;
    }
    return n;
}

/* ---- the Mods tab (gpu/vk/vk_menu.cpp through host/rx_backend.c) and cheats.c */

/* the tab's two lines of a mod: what it has, and what of it is not used (and why) */
static void mod_text(Mod *m) {
    size_t k = 0;
    char *d = m->detail;
    const size_t dn = sizeof m->detail;
#define ADD(...) (k += (size_t)snprintf(d + k, k < dn ? dn - k : 0, __VA_ARGS__), k = k < dn ? k : dn - 1)
    if (m->romfs && m->start_enabled) ADD("RomFS: %d file%s (%d replace%s the game's, %d added). ", m->files, m->files == 1 ? "" : "s",
                                         m->replaced, m->replaced == 1 ? "s" : "", m->added);
    else if (m->romfs) ADD("RomFS files. ");
    if (m->exefs_files) ADD("ExeFS: %d patch file%s%s. ", m->exefs_files, m->exefs_files == 1 ? "" : "s",
                            m->exefs_built ? (m->exefs_built == m->exefs_files ? ", built into the game" : ", some built into the game") : "");
    else if (m->exefs) ADD("ExeFS: no patch files (.ips, .pchtxt). ");
    if (m->cheat_count) ADD("Cheats: %d. ", m->cheat_count);
    else if (m->cheats) ADD("Cheats: no file for this game version. ");
    if (k && d[k - 1] == ' ') d[--k] = 0;
    if (!k) ADD("Nothing Lyra uses.");
    k = 0, d = m->note;
    if (m->overridden) ADD("%d of its files are taken by a mod lower in the list. ", m->overridden);
    if (m->exefs_waiting && !m->enabled)   /* (the build leaves out the patches of a mod that is off) */
        ADD("Its ExeFS patches are not applied while it is off. ");
    else if (m->exefs_waiting)
        ADD("%d ExeFS patch file%s %s not in the game yet: build the game again (Lyra Builder) to apply %s. ", m->exefs_waiting,
            m->exefs_waiting == 1 ? "" : "s", m->exefs_waiting == 1 ? "is" : "are", m->exefs_waiting == 1 ? "it" : "them");
    if (m->exefs_built && !m->enabled)
        ADD("Its ExeFS patches stay in the game until it is built again. ");
    if (m->exefs_other) ADD("%d ExeFS patch file%s for another game version. ", m->exefs_other, m->exefs_other == 1 ? " is" : "s are");
    if (m->exefs_bad) ADD("ExeFS: %s. ", m->exefs_note[0] ? m->exefs_note : "a patch file cannot be applied");
    if (k && d[k - 1] == ' ') d[--k] = 0;
#undef ADD
}

int hos_mods_count(void) { return nmods; }
const char *hos_mods_dir(void) { return root_dir; }

/* mod i (the list's order): its name, its two lines, whether it is on; 0 past the end */
int hos_mod_info(int i, const char **name, const char **detail, const char **note, int *enabled) {
    if (i < 0 || i >= nmods) return 0;
    mods[i].note[0] = 0;   /* (mod_text leaves a note that has nothing to say any more as it was) */
    mod_text(&mods[i]);
    list_note(&mods[i]);
    *name = mods[i].name, *detail = mods[i].detail, *note = mods[i].note, *enabled = mods[i].enabled;
    return 1;
}

/* the menu's change of mod i: op 0 off, 1 on, 2 up a place, 3 down a place; kept in mods.json at once, applied at the next
   start */
void hos_mod_edit(int i, int op) {
    if (i < 0 || i >= nmods) return;
    if (op == 0 || op == 1) {
        if (mods[i].enabled == op) return;
        mods[i].enabled = op;
        hos_log("mods: %s switched %s (at the next start)", mods[i].name, op ? "on" : "off");
    } else {
        const int j = op == 2 ? i - 1 : i + 1;
        if (j < 0 || j >= nmods) return;
        const Mod t = mods[i];
        mods[i] = mods[j], mods[j] = t;
        for (size_t e = 0; e < table_cap; e++)   /* (the index's mod numbers follow: the size table and cheats name them) */
            if (table[e].key) table[e].mod = table[e].mod == i ? j : table[e].mod == j ? i : table[e].mod;
        for (int s = 0; s < nshipped; s++) shipped[s].mod = shipped[s].mod == i ? j : shipped[s].mod == j ? i : shipped[s].mod;
        hos_log("mods: %s moved %s (at the next start)", mods[j].name, op == 2 ? "up" : "down");
    }
    write_state();
}

/* 0 while the order and the switches are the start's, else a number for them (the menu's restart question) */
uint64_t hos_mods_changed(void) {
    const uint64_t k = state_key();
    return k == start_key ? 0 : k | 1;
}

/* cheats.c: the cheats folder of each mod that was on at the start, in the list's order, and the cheats' switches */
int hos_mod_cheats_dir(int i, char *out, size_t cap, const char **name) {
    if (i < 0 || i >= nmods || !mods[i].start_enabled || !mods[i].cheats) return 0;
    snprintf(out, cap, "%s/cheats", mods[i].path);
    for (char *p = out; *p; p++) if (*p == '\\') *p = '/';
    *name = mods[i].name;
    return 1;
}
void hos_mod_cheat_count(const char *name, int n) {
    for (int i = 0; i < nmods; i++)
        if (!strcmp(mods[i].name, name)) mods[i].cheat_count = n;
}
int hos_mods_cheat_switch(const char *key, int otherwise) {
    for (int i = 0; i < ncheat_switches; i++)
        if (!strcmp(cheat_switches[i].key, key)) return cheat_switches[i].on;
    return mods_list_cheat(&list, key, otherwise);   /* (mods.json's "cheats") */
}
void hos_mods_cheat_set(const char *key, int on) {
    int i = 0;
    while (i < ncheat_switches && strcmp(cheat_switches[i].key, key)) i++;
    if (i == ncheat_switches) {
        cheat_switches = (CheatSwitch *)realloc(cheat_switches, sizeof *cheat_switches * (size_t)(ncheat_switches + 1));
        cheat_switches[ncheat_switches++] = (CheatSwitch){_strdup(key), on};
    }
    cheat_switches[i].on = on;
    write_state();
}
