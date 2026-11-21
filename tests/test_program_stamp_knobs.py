"""Every switch the shader translation reads is in the program cache's stamp, and the stamp holds no switch that changes no program.

longshot_programs.bin keeps translated programs; vk_shader.cpp translator_stamp hashes the environment variables
gpu/vk/translator_env.h holds (names that begin with one of its families, and its names one by one), so changing one
translates the programs again. A switch that changes the translation but is left out does nothing for the programs already
cached (RX_VK_NO_INVARIANT and the NaN guard were such a case once, and several of the storage buffer pass's switches until
this check). One held that changes none translates every program again and prepares from cold for nothing: RX_VK_MESH, a
family, took the draw's RX_VK_MESH_CONV (the renderer's HOS_AB switch) and six more. Read every RX_VK_ and EDEN_ name the
translator (gpu/vk/eden/shader_recompiler) reads, and the translation's own switches in vk_shader.cpp (its key_listed
lists too), and check each against the list; check NOT_HELD's are not in it. A name that is no longer a switch (a GONE row
of gpu/vk/switches.def) is passed over by the stamp, so a run that still sets one keeps its cache.

Then translator_env.h itself, compiled alone: held() on names in and out of the list, entries() in name order whatever the
environment's, a removed switch left out. No game or GPU is needed.

    python -I -B tests/test_program_stamp_knobs.py [--cxx g++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

# The translator's switches that only log: they change no program
LOG_ONLY = {
    "RX_VK_LOG_BRX": "logs the indirect branch tables it finds",
    "RX_VK_PTR_DIAG": "counts the pointer pass's outcomes for the log",
}
# The switches vk_shader.cpp reads that change what the translator is given
SHADER_SWITCHES = ("RX_VK_ALL_GLOBAL_PROGS", "RX_VK_MESH_NOCULL")
# Switches that change no translated program and that a family once took: held, they threw every cache away
NOT_HELD = {
    "RX_VK_MESH_ARGS": "the draw's mesh arguments",
    "RX_VK_MESH_CONV": "the draw's indirect mesh conversion (HOS_AB alternates it)",
    "RX_VK_MESH_COUNT_WORD": "the draw's count word",
    "RX_VK_MESH_FIRST_WORD": "the draw's first word",
    "RX_VK_MESH_IND_COUNT_WORD": "the draw's indirect count word",
    "RX_VK_MESH_LANES": "the mesh pipelines' lanes",
    "RX_VK_MESH_OPT": "the mesh pipelines' optimisation",
    "RX_VK_GPL": "the stage libraries (the prepare's warmed_stamp holds them)",
}
# A switch a family takes that translator_env.h leaves out, and what of translator_stamp holds its value instead
HELD_BY = {"RX_VK_GP_TABLE": "graphics_table_loads"}
READ = re.compile(r'(?:getenv|env_on|env_on_or|env_int|EnvSwitch)\("((?:RX_VK|EDEN)_[A-Z0-9_]+)"')
KEY_LISTED = re.compile(r'key_listed\([^,()]+,\s*"([A-Z0-9_]+)"\)')

FIXTURE = r"""
#include <cstdio>
#include <string>
#include <vector>
#include "translator_env.h"
using namespace mkwvk;
static int bad;
static void need(bool ok, const char* what) { if (!ok) bad++, std::printf("FAIL: %s\n", what); }
static bool held(const char* n) { return translator_env::held(n, std::strlen(n)); }
int main() {
    need(held("RX_VK_MESH_FIRST") && !held("RX_VK_MESH_FIRST_WORD") && !held("RX_VK_MESH_CONV") && !held("RX_VK_MESH"),
         "RX_VK_MESH_ names one by one");
    need(held("EDEN_NX2_GM_LEGACY") && held("RX_VK_MMA_SOFTWARE") && held("RX_VK_GP_TEST") && !held("RX_VK_GPL"), "families");
    need(!held("RX_VK_ASYNC") && !held("PATH") && !held(""), "names of no family");
    need(!held("RX_VK_GP_TABLE") && held("RX_VK_GP_TEST"), "a name another input holds, left out of its family");
    const char* a[] = {"PATH=/bin", "RX_VK_NAN_GUARD=1", "RX_VK_MESH_CONV=1", "EDEN_NX2_GM_SPLIT=2", "RX_VK_MESH_FIRST=0", nullptr};
    const char* b[] = {"RX_VK_MESH_FIRST=0", "EDEN_NX2_GM_SPLIT=2", "RX_VK_NAN_GUARD=1", "HOME=/h", nullptr};
    const auto ea = translator_env::entries(a), eb = translator_env::entries(b);
    need(ea == eb, "the same switches in another order give the same entries");
    need(ea.size() == 3 && ea[0] == "EDEN_NX2_GM_SPLIT=2" && ea[1] == "RX_VK_MESH_FIRST=0" && ea[2] == "RX_VK_NAN_GUARD=1",
         "entries in name order");
    const char* c[] = {"RX_VK_MESH_FIRST=1", nullptr};
    need(translator_env::entries(c) != ea, "another value is another stamp");
    need(translator_env::entries(nullptr).empty(), "no environment");
    if (const char* g = GONE_NAME) {
        const std::string set = std::string(g) + "=1";
        const char* d[] = {set.c_str(), nullptr};
        need(translator_env::entries(d).empty(), "a removed switch of a family is left out");
    }
    std::printf("%zu families, %zu names\n", sizeof translator_env::families / sizeof *translator_env::families,
                sizeof translator_env::names / sizeof *translator_env::names);
    return bad ? 1 : 0;
}
"""


def block(text, marker):
    start = text.index(marker)
    opening = text.index("{", start)
    depth = 0
    for at in range(opening, len(text)):
        depth += text[at] == "{"
        depth -= text[at] == "}"
        if depth == 0:
            return text[start:at + 1]
    raise SystemExit("unterminated block: " + marker)


def literals(text, marker):
    """The string literals of the array that begins at marker"""
    start = text.index(marker)
    return re.findall(r'"([A-Z0-9_]+)"', text[start:text.index("};", start)])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    vk = args.source / "gpu" / "vk"
    shader = (vk / "vk_shader.cpp").read_text(encoding="utf-8")
    env_h = (vk / "translator_env.h").read_text(encoding="utf-8")
    stamp = block(shader, "uint64_t translator_stamp(")   # (disk_stamp before the program cache moved to vk_progcache.cpp)
    if "translator_env::entries(_environ)" not in stamp:
        raise SystemExit("vk_shader.cpp translator_stamp no longer hashes translator_env::entries(_environ): update this check")
    if "_environ" in stamp.replace("translator_env::entries(_environ)", ""):
        raise SystemExit("vk_shader.cpp translator_stamp walks the environment itself again: translator_env.h is the list")
    families = literals(env_h, "families[] = {")
    held_names = literals(env_h, "names[] = {")
    elsewhere = literals(env_h, "held_elsewhere[] = {")   # (held by another input of the stamp: translator_stamp's flags)
    if "EDEN_" not in families or not held_names:
        raise SystemExit("translator_env.h: its families or names were not found")

    def held(name):
        return name not in elsewhere and (any(name.startswith(f) for f in families) or name in held_names)

    for name in elsewhere:   # (its value must reach the stamp some other way: what holds it, in translator_stamp itself)
        if name not in HELD_BY:
            raise SystemExit("translator_env.h's held_elsewhere names %s: say in HELD_BY what of translator_stamp holds it" % name)
        if HELD_BY[name] not in stamp:
            raise SystemExit("%s is left out of the stamp's environment for %s, which translator_stamp no longer holds" %
                             (name, HELD_BY[name]))

    names = {}
    for path in sorted((vk / "eden" / "shader_recompiler").rglob("*")):
        if path.suffix not in (".cpp", ".h"):
            continue
        for name in READ.findall(path.read_text(encoding="utf-8", errors="replace")):
            names.setdefault(name, path.relative_to(args.source).as_posix())
    for name in SHADER_SWITCHES:
        if 'getenv("%s")' % name not in shader and 'env_on("%s")' % name not in shader:
            raise SystemExit("vk_shader.cpp no longer reads %s: update this check" % name)
        names.setdefault(name, "gpu/vk/vk_shader.cpp")
    for name in KEY_LISTED.findall(shader):   # (the programs a list names: RX_VK_ALL_GLOBAL_PROGS, EDEN_NX2_GM_PORT_PROGS)
        names.setdefault(name, "gpu/vk/vk_shader.cpp (key_listed)")
    if len(names) < 10:
        raise SystemExit("found only %d of the translator's switches: has it moved?" % len(names))

    missing = [(name, where) for name, where in sorted(names.items())
               if name not in LOG_ONLY and name not in elsewhere and not held(name)]
    if missing:
        raise SystemExit("switches that change the translation but not the program cache's stamp (gpu/vk/translator_env.h):\n" +
                         "\n".join("  %s (%s)" % m for m in missing))
    wrong = sorted(name for name in NOT_HELD if held(name))
    if wrong:
        raise SystemExit("the program cache's stamp holds switches that change no program (gpu/vk/translator_env.h): " +
                         ", ".join("%s (%s)" % (n, NOT_HELD[n]) for n in wrong))
    read_not_held = sorted(set(NOT_HELD) & set(names))
    if read_not_held:
        raise SystemExit("NOT_HELD names switches the translator reads: " + ", ".join(read_not_held))
    switches_def = (vk / "switches.def").read_text(encoding="utf-8")
    rows = set(re.findall(r'^SW\(([A-Z0-9_]+),', switches_def, re.M))
    unknown = sorted(n for n in held_names + elsewhere if n not in rows)
    if unknown:
        raise SystemExit("translator_env.h names switches switches.def has no row for: " + ", ".join(unknown))
    # (a removed switch is none of the stamp's: the names are passed over before the list is asked)
    if "switches::find_gone(" not in block(env_h, "inline std::vector<std::string> entries("):
        raise SystemExit("translator_env.h entries() hashes a set name that is no longer a switch (switches.def's GONE rows): "
                         "a run that still sets one would get a program cache of its own for nothing")
    gone = re.findall(r'^GONE\(([A-Z0-9_]+),', switches_def, re.M)
    listed_gone = sorted(set(gone) & set(families + held_names))
    if listed_gone:
        raise SystemExit("translator_env.h names removed switches: " + ", ".join(listed_gone))
    stale = [name for name in LOG_ONLY if name not in names]
    if stale:
        raise SystemExit("LOG_ONLY names a switch the translator no longer reads: " + ", ".join(stale))

    gone_held = next((g for g in gone if held(g)), None)   # (a removed name a family takes, for the fixture)
    with tempfile.TemporaryDirectory(prefix="stamp-knobs-") as tmp:
        tmp = Path(tmp)
        cpp, exe = tmp / "fixture.cpp", tmp / ("fixture.exe" if sys.platform == "win32" else "fixture")
        cpp.write_text(FIXTURE.replace("GONE_NAME", '"%s"' % gone_held if gone_held else "nullptr"), encoding="utf-8")
        r = subprocess.run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Werror", "-I" + str(vk), str(cpp), "-o", str(exe)],
                           capture_output=True, text=True)
        if r.returncode:
            raise SystemExit("FAIL: translator_env.h does not compile alone:\n" + r.stdout + r.stderr)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout, end="")
        if r.returncode:
            raise SystemExit("FAIL: translator_env.h's held() or entries()")
    print("PASS: the %d switches the translation reads are all in the program cache's stamp (%d log only), and none of the %d "
          "that change no program" % (len(names) - len(LOG_ONLY), len(LOG_ONLY), len(NOT_HELD)))


if __name__ == "__main__":
    main()
