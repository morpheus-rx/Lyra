"""Exercise the real Linux MFG relaunch helper with failed and successful exec, without starting the game."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

RUN_ALL_ARGS = ["--cc", "{cc}"]
RUN_ALL_SKIP = {"windows": "the MFG relaunch helper is Linux-only"}

ROOT = Path(__file__).resolve().parents[1]


def function(source, signature):
    start = source.index(signature)
    first = source.index("{", start)
    depth, at = 1, first + 1
    while depth:
        if source[at] == "{":
            depth += 1
        elif source[at] == "}":
            depth -= 1
        at += 1
    return source[start:at]


HARNESS = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
typedef unsigned long DWORD;
#define MAX_PATH 260
static int attempts;
static DWORD hos_game_path_a(char *out, DWORD size) {
    const char *path = "/local/test/image.bin";
    if (strlen(path) >= size) return size;
    strcpy(out, path);
    return strlen(path);
}
#define GetModuleFileNameA(module, out, size) hos_game_path_a(out, size)
static int env_on(const char *name) {
    const char *value = getenv(name);
    return value && strcmp(value, "1") == 0;
}
static int fake_access(const char *path, int mode) {
    (void)mode;
    return strstr(path, ".longshot_linux_dlssg_mfg") ||
           strstr(path, "liblongshot_dlssg_unlocker.so") ? 0 : -1;
}
static int fake_execv(const char *path, char *const argv[]) {
    (void)argv;
    if (strcmp(path, "/proc/self/exe") != 0) abort();
    ++attempts;
    errno = ENOENT;
    return -1;
}
#define access fake_access
#define execv fake_execv
/*ACTUAL_HELPER*/
#undef execv
#undef access
static void check(int okay, const char *what) {
    if (!okay) { fprintf(stderr, "FAIL: %s\n", what); exit(1); }
}
int main(void) {
    char *argv[] = {"game", NULL};
    unsetenv("LONGSHOT_DLSSG_UNLOCK");
    unsetenv("LONGSHOT_DLSSG_MFG_PROBE");
    unsetenv("LONGSHOT_DLSSG_AUTOLOADED");
    setenv("LD_PRELOAD", "existing.so", 1);
    linux_mfg_autoload(argv);
    check(attempts == 1, "the first start tried the relaunch");
    check(getenv("LD_PRELOAD") && strcmp(getenv("LD_PRELOAD"), "existing.so") == 0,
          "a failed relaunch restored the previous preload");
    check(!getenv("LONGSHOT_DLSSG_UNLOCK") && !getenv("LONGSHOT_DLSSG_MFG_PROBE") &&
          !getenv("LONGSHOT_DLSSG_AUTOLOADED"), "a failed relaunch cleared its switches");
    unsetenv("LD_PRELOAD");
    linux_mfg_autoload(argv);
    check(attempts == 2 && !getenv("LD_PRELOAD"), "a failed relaunch restored an absent preload");
    setenv("LONGSHOT_DLSSG_AUTOLOADED", "1", 1);
    linux_mfg_autoload(argv);
    check(attempts == 2 && getenv("LONGSHOT_DLSSG_UNLOCK") &&
          getenv("LONGSHOT_DLSSG_MFG_PROBE"), "the relaunch guard did not exec again");
    puts("linux MFG autoload: failure cleanup and guard passed");
    return 0;
}
'''


SUCCESS = r'''
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
#include "longshot_exit.h"
typedef unsigned long DWORD;
#define MAX_PATH 4096
#define HOS_PATH_CAP MAX_PATH
static DWORD GetModuleFileNameA(void *module, char *out, DWORD size) {
    (void)module;
    ssize_t n = readlink("/proc/self/exe", out, size);
    if (n < 0 || (DWORD)n >= size) return size;
    out[n] = 0;
    return (DWORD)n;
}
static int env_on(const char *name) {
    return getenv(name) && !strcmp(getenv(name), "1");
}
static int hand_over_is_file(const char *path) { return access(path, F_OK) == 0; }
static void hos_tracy_start(void) {
    if (!env_on("LONGSHOT_DLSSG_AUTOLOADED")) {
        fputs("Tracy started before the MFG exec\n", stderr);
        exit(8);
    }
}
static void hos_relaunch_keep_env(void) {}
#define hos_game_layout() ((void)0)
#include "hos_relaunch.h"
#define profile_start_slot() ((void)0)
/*FUNCTIONS*/
int main(int argc, char **argv) {
/*STARTUP*/
    if (argc == 2 && !strcmp(argv[1], "restart")) {
        if (!env_on("LONGSHOT_DLSSG_AUTOLOADED")) return 2;
        if (access("restarted", F_OK) == 0)
            return !(env_on("HOS_FIXTURE_EDIT") && !getenv("HOS_FIXTURE_REMOVE"));
        if (!env_on("HOS_FIXTURE_REMOVE") || !getenv("HOS_FIXTURE_EDIT") ||
            strcmp(getenv("HOS_FIXTURE_EDIT"), "0")) return 3;
        FILE *f = fopen("longshot_env.txt", "w");
        if (!f) return 4;
        fputs("HOS_FIXTURE_EDIT=1\n", f);
        if (fclose(f) || close(creat("restarted", 0600))) return 5;
        HosRelaunch r;
        if (!hos_relaunch_command("/proc/self/cmdline", "/proc/self/environ", &r)) return 6;
        execve("/proc/self/exe", r.argv, r.envp);
        return 7;
    }
    return !(env_on("LONGSHOT_DLSSG_AUTOLOADED") && bc_claim() == 1 &&
             !getenv(LONGSHOT_BUILDER_CHANNEL) && dlsym(RTLD_DEFAULT, "fixture_companion") &&
             dlsym(RTLD_DEFAULT, "fixture_original"));
}
'''


def check_exec(root, cc, source, actual):
    paths = (ROOT / "host/hos_paths.h").read_text()
    path_fn = function(paths[paths.index("#include <unistd.h>"):], "static inline DWORD hos_game_path_a")
    startup = source[source.index("int main(int argc, char **argv)", source.index(actual)):]
    startup = startup[startup.index("{") + 1:startup.index("    hos_profiling_env();")]
    harness = SUCCESS.replace("/*FUNCTIONS*/", "\n".join(
        (path_fn, function(source, "static int env_line_allowed"), function(source, "static void load_longshot_env"),
         function(source, "static void hand_over(int argc"), actual))).replace("/*STARTUP*/", startup)
    src = root / "success.c"
    src.write_text(harness)
    exe = root / "success"
    subprocess.run([cc, "-std=c11", "-D_GNU_SOURCE", "-DTRACY_ENABLE", "-I", str(ROOT / "host"), str(src),
                    str(ROOT / "host/builder_channel.c"), "-ldl", "-o", str(exe)], check=True)
    version = root / "version"
    game = version / "builds" / "name with spaces:and colon"
    (game / "bin").mkdir(parents=True)
    builder = version / "Longshot.x86_64"
    builder.write_text("#!/bin/sh\nexit 71\n")
    builder.chmod(0o755)
    (game / "image.bin").touch()
    (game / ".longshot_linux_dlssg_mfg").touch()
    original = root / "original.so"
    for library, symbol in ((game / "liblongshot_dlssg_unlocker.so", "fixture_companion"),
                            (original, "fixture_original")):
        subprocess.run([cc, "-shared", "-fPIC", "-x", "c", "-", "-o", str(library)],
                       input=f"int {symbol}(void) {{ return 1; }}", text=True, check=True)
    standalone = root / "standalone"
    standalone.mkdir()
    for name in (".longshot_linux_dlssg_mfg", "liblongshot_dlssg_unlocker.so"):
        shutil.copy2(game / name, standalone / name)
    shutil.copy2(exe, standalone / "longshot")
    (standalone / "longshot_env.txt").write_text("HOS_FIXTURE_EDIT=0\nHOS_FIXTURE_REMOVE=1\n")
    subprocess.run([str(standalone / "longshot"), "restart"], cwd=standalone, env={}, check=True, timeout=10)
    with open(os.devnull, "rb") as rd, open(os.devnull, "wb") as wr:
        fds = rd.fileno(), wr.fileno()
        env = {k: v for k, v in os.environ.items() if not k.startswith("LONGSHOT_DLSSG_")}
        env.update(LD_PRELOAD=str(original), LONGSHOT_BUILDER_CHANNEL=f"{fds[0]},{fds[1]}")
        for program in (game / "longshot", game / "bin/longshot"):
            shutil.copy2(exe, program)
            subprocess.run([str(program)], pass_fds=fds, env=env, check=True, timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    args = parser.parse_args()
    cc = shutil.which(args.cc)
    if not cc:
        raise SystemExit("C compiler not found: " + args.cc)
    source = (ROOT / "host/hos_main.c").read_text(encoding="utf-8")
    actual = function(source, "static void linux_mfg_autoload(char **argv)")
    with tempfile.TemporaryDirectory(prefix="longshot-mfg-autoload-") as folder:
        root = Path(folder)
        c_file, exe = root / "autoload.c", root / "autoload"
        c_file.write_text(HARNESS.replace("/*ACTUAL_HELPER*/", actual), encoding="utf-8")
        build = subprocess.run([cc, "-std=c11", "-O0", "-Wall", "-Wextra", "-Werror", str(c_file), "-o", str(exe)],
                               capture_output=True, text=True, timeout=30)
        if build.returncode:
            raise SystemExit(build.stdout + build.stderr)
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10,
                             env={k: v for k, v in os.environ.items() if k != "LD_PRELOAD"})
        print(run.stdout.strip())
        if run.returncode:
            raise SystemExit(run.stderr or "MFG autoload fixture failed")
        check_exec(root, cc, source, actual)
        print("linux MFG autoload: restart honored edited and removed settings; both layouts loaded both libraries and retained the builder channel")


if __name__ == "__main__":
    main()
