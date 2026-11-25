"""The Direct3D 12 back end's caches, its program cache (gpu/d3d12/d3d_progcache.cpp) and its pipeline store
(d3d_pipestore.cpp), are its own: in the game folder's cache/, whatever folder the Vulkan back end's caches are in, and used
by one Longshot at a time.

- Own folder: mkwvk::cache_path may name a folder of the Vulkan translator's (#2286: LONGSHOT_SHADER_CACHE, set by the
  builder, <cache>/shaders/<Vulkan's translator stamp>/<driver>/). A Direct3D 12 file there is lost at each change of the
  Vulkan translator, shared by builds of other Direct3D 12 stamps (each makes the file again for its own), and pruned by
  a builder that does not know it. The files are opened in <game folder>/cache/ here, with cache_path standing for a
  builder's folder.
- One at a time: both files are appended to at the end each run listed at its start, and cut back to the last whole record
  when they open. A second Longshot on the same game folder wrote over the first's records, or cut them off, under it (the
  program cache's records have no check of their own: a record written over is read as a program). As the Vulkan back end
  locks its program cache (LockFileEx on <file>.lock, held until the process ends), a run that finds the lock held keeps
  the file closed: no cache for that run, and the log says why.

The two file_open functions and the files' own code (ProgramFile, PipeFile) are cut out of the sources and run in two
processes, with stand-ins for the switches, the stamps and the log; the lock and the folder are the back end's own code
(d3d_cachefile.cpp, when it is there). Windows only: the lock is Windows' (the back end is Windows' alone).

    python -I -B tests/test_d3d12_cache_lock.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]
RUN_ALL_SKIP = {"linux": "LockFileEx and the game folder's path are Windows': the Direct3D 12 back end is Windows' alone"}

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
PROG, STORE, INTERNAL = D3D12 / "d3d_progcache.cpp", D3D12 / "d3d_pipestore.cpp", D3D12 / "d3d_internal.h"
OWN = D3D12 / "d3d_cachefile.cpp"

HARNESS = r'''#include <windows.h>
#include <io.h>
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>
#if __has_include("d3d_cachefile.h")
#include "d3d_cachefile.h"
#endif

namespace mkwvk {
/// (a builder's shader cache folder, as #2286's cache_path takes LONGSHOT_SHADER_CACHE: the Vulkan translator's)
std::string cache_path(const char* name) {
    const char* v = std::getenv("TEST_SHARED_CACHE");
    return std::string(v ? v : ".") + "/" + name;
}
}  // namespace mkwvk

namespace d3d {
void logf(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    std::printf("log: ");
    std::vprintf(fmt, a);
    std::printf("\n");
    va_end(a);
    std::fflush(stdout);
}
bool env_on(const char*) { return false; }
int env_int(const char*, int fallback) { return fallback; }
int debug_level() { return 0; }
int64_t work_clock() { return 0; }
uint64_t translator_stamp() { return 0x1234; }
#include "pipekey.inc"

namespace prog {
#include "prog.inc"
}  // namespace prog

namespace pipes {
uint64_t store_stamp() { return 0x5678; }
#include "pipes.inc"
}  // namespace pipes
}  // namespace d3d

int main(int argc, char** argv) {
    const char* mode = argc > 1 ? argv[1] : "try";
    d3d::prog::file_open();
    d3d::pipes::file_open();
    std::printf("%s programs=%d pipelines=%d\n", mode, d3d::prog::file.f != nullptr, d3d::pipes::file.f != nullptr);
    std::fflush(stdout);
    if (!std::strcmp(mode, "hold")) {   // (the files kept open, and their locks held, until the check says)
        char line[8];
        if (!std::fgets(line, sizeof line, stdin)) return 0;
    }
    return 0;
}
'''


def pieces():
    """The harness's cuts: each file's own code and its file_open, with the definitions file_open uses (the program
    file's records read and written with their check, check_of)"""
    prog, store = PROG.read_text(encoding="utf-8"), STORE.read_text(encoding="utf-8")
    internal = INTERNAL.read_text(encoding="utf-8")
    consts = "".join(between(prog, decl, "\n", PROG) + "\n" for decl in (
        "constexpr uint32_t kMagic", "constexpr uint32_t kFormat", "constexpr int64_t kFileHead",
        "constexpr int64_t kRecordHead", "constexpr uint64_t kPayloadMost"))
    return {
        "pipekey.inc": block(internal, "struct PipeKey {", INTERNAL) + ";\n",
        "prog.inc": consts + block(prog, "uint64_t check_of(", PROG) + "\n" +
        block(prog, "struct ProgramFile {", PROG) + ";\n" +
        "ProgramFile file;\nbool file_tried = false;\n" + block(prog, "void file_open() {", PROG) + "\n",
        "pipes.inc": between(store, "constexpr uint32_t kMagic", "/// The file: its records listed by key", STORE) +
        block(store, "struct PipeFile {", STORE) + ";\nPipeFile file;\nbool file_tried = false;\n" +
        block(store, "void file_open() {", STORE) + "\n",
    }


def run(exe, mode, env, fails, want):
    """A run of the harness: its last line as `mode programs=P pipelines=S`, against want; its log lines returned"""
    r = subprocess.run([str(exe), mode], capture_output=True, text=True, env=env, timeout=60)
    lines = r.stdout.splitlines()
    got = lines[-1] if lines else "(nothing: %s)" % r.stderr.strip()[-300:]
    if r.returncode or got != want:
        fails.append("%s: %r, not %r (exit %d)" % (mode, got, want, r.returncode))
    return [line for line in lines if line.startswith("log: ")]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default="c++")
    a = p.parse_args()
    if os.name != "nt":
        print("skip: LockFileEx and the game folder's path are Windows'")
        return
    fails = []
    with tempfile.TemporaryDirectory(prefix="d3d12-cache-lock-") as tmp:
        t = Path(tmp)
        game, shared = t / "game", t / "shared"
        game.mkdir()
        shared.mkdir()
        for name, text in pieces().items():
            (t / name).write_text(text, encoding="utf-8")
        (t / "harness.cpp").write_text(HARNESS, encoding="utf-8")
        exe = game / "harness.exe"   # (the game folder is the executable's: vk_paths.h game_module_path)
        srcs = [str(t / "harness.cpp")] + ([str(OWN)] if OWN.is_file() else [])
        c = subprocess.run([a.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Wno-unused-function",
                            "-Wno-missing-field-initializers", "-I", str(t), "-I", str(D3D12)] + srcs + ["-o", str(exe)],
                           capture_output=True, text=True)
        if c.returncode:
            print(c.stdout + c.stderr)
            raise SystemExit("FAIL: the harness does not build")
        env = dict(os.environ, TEST_SHARED_CACHE=str(shared))
        # (the first run: both files opened, in the game folder's cache/, its locks held while it runs)
        first = subprocess.Popen([str(exe), "hold"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        said = []
        for line in first.stdout:
            said.append(line.rstrip("\n"))
            if line.startswith("hold "):
                break
        if not said or said[-1] != "hold programs=1 pipelines=1":
            fails.append("the first run: %r, not 'hold programs=1 pipelines=1'" % (said[-1:] or ["(nothing)"]))
        for name in ("longshot_d3d12_programs.bin", "longshot_d3d12_pipelines.bin"):
            if (shared / name).exists():
                fails.append("%s was made in the folder mkwvk::cache_path names (a builder's, of the Vulkan "
                             "translator's), not in the game folder's cache/" % name)
            elif not (game / "cache" / name).is_file():
                fails.append("%s is not in the game folder's cache/" % name)
        # (a second Longshot on the same folder while the first runs: no cache for it, and the log says why)
        logs = run(exe, "try", env, fails, "try programs=0 pipelines=0")
        for what in ("the program cache", "the pipeline store"):
            if not any(what in line and "another Longshot" in line for line in logs):
                fails.append("the second run's log does not say that another Longshot holds %s: %s" % (what, logs))
        try:
            first.stdin.write("\n")
            first.stdin.close()
        except OSError:   # (it ended already)
            pass
        try:
            first.wait(30)
        except subprocess.TimeoutExpired:
            first.kill()
            fails.append("the first run did not end when told")
        # (the first run ended, its locks let go with it: the next run has both files)
        run(exe, "try", env, fails, "try programs=1 pipelines=1")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: the program cache and the pipeline store in the game folder's cache/, one Longshot at a time on them")


if __name__ == "__main__":
    main()
