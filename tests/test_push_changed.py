"""A draw leaves out a block of push constants its command buffer already has (RX_VK_BIND_CHANGED, gpu/vk/vk_draw.cpp).

push_constants pushed the whole block (page table, first, render area, fallback addresses) at every draw that reads it,
though the draws of a pass push the same block one after another. It now leaves the push out when the last block this
thread recorded (vk_work.h counts every vkCmdPushConstants in push_epoch) was the same bytes, for the same stages, into the
same command buffer. A stale block is a wrong picture with no error, so:

  - push_standing is cut out of the source and run: true only when every one of the five things is the same;
  - the source keeps what it counts on: vk_work.h counts every vkCmdPushConstants; push_constants checks before it
    pushes and keeps what it sent; the block is forgotten at each recording's begin, a masked clear, the temporal
    upscalers' stand-ins, whatever disturbs the descriptors (a library's own pipelines) and at each dispatch's end; a
    direct mesh draw's first in entry 0 is pushed again only where the block may not hold it; the switch is on by
    default with its row in gpu/vk/switches.def.

python -I -B tests/test_push_changed.py [--cxx g++]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r"""
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
@STANDING@
int main() {
    uint8_t sent[8] = {1, 2, 3, 4, 5, 6, 7, 8}, data[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    CHECK(push_standing(true, 5, 5, 9, 9, 0x11, 0x11, sent, data, 8));
    CHECK(!push_standing(false, 5, 5, 9, 9, 0x11, 0x11, sent, data, 8));   // (none sent on this command buffer yet)
    CHECK(!push_standing(true, 5, 6, 9, 9, 0x11, 0x11, sent, data, 8));    // (another command buffer)
    CHECK(!push_standing(true, 5, 5, 9, 10, 0x11, 0x11, sent, data, 8));   // (a push recorded since: of other bytes, stages or layout)
    CHECK(!push_standing(true, 5, 5, 9, 9, 0x11, 0x91, sent, data, 8));    // (a layout of other stages)
    data[7] = 0;
    CHECK(!push_standing(true, 5, 5, 9, 9, 0x11, 0x11, sent, data, 8));    // (another block)
    std::puts("ok");
    return 0;
}
"""


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


# (the switch: its reader cut from the source and run in fresh processes, each case twice, the variable set as the case says
# (unset: taken out of the child's environment); then set to the other answer after the first read: read once, the first
# answer stands, logged once)
SWITCH_FIXTURE = r"""#include "longshot_env.h"
#include <cstdio>
#include <cstdlib>
namespace t {
int logs = 0;
void logf(const char*, ...) { logs++; }
@READER@
}  // namespace t
int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const bool first = t::@FN@();
#ifdef _WIN32
    _putenv_s("@NAME@", argv[1]);
#else
    setenv("@NAME@", argv[1], 1);
#endif
    const bool again = t::@FN@();
    std::printf("%d %d %d\n", first, again, t::logs);
    return 0;
}
"""


def check_switch(cxx, source, fn, name, default, logs_off, tmp):
    """Unset gives default; 0, off and false give off; 1, on and a value no rule names give on; logged once (logs_off: also
    when off)"""
    c, exe = Path(tmp) / "switch.cpp", Path(tmp) / ("switch.exe" if os.name == "nt" else "switch")
    c.write_text(SWITCH_FIXTURE.replace("@READER@", block(source, "bool %s() {" % fn)).replace("@FN@", fn).replace("@NAME@", name),
                 encoding="utf-8")
    subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "gpu" / "vk" / "compat"), str(c),
                    "-o", str(exe)], check=True, timeout=120)
    clean = {k: v for k, v in os.environ.items() if k.upper() != name}
    for value, want in ((None, default), ("0", 0), ("off", 0), ("false", 0), ("1", 1), ("on", 1), ("sometimes", 1)):
        env = clean if value is None else dict(clean, **{name: value})
        for _ in range(2):
            got = subprocess.run([str(exe), "0" if want else "1"], env=env, capture_output=True, text=True, check=True,
                                 timeout=30).stdout.split()
            logged = 1 if want or logs_off else 0
            if got != [str(want), str(want), str(logged)]:
                raise SystemExit("FAIL: %s %s: read %s, after a flip %s, logged %s; wanted %d, %d, %d"
                                 % (name, "unset" if value is None else "=" + value, *got, want, want, logged))
    print("ok: %s unset is %s; 0, off and false are off; 1, on and any other value on; read once"
          % (name, "on" if default else "off"))


def compiler(given):
    """The C++ compiler: --cxx, else CXX, else the configured llvm-mingw's clang++ (LONGSHOT_MINGW), else clang++, g++ or c++
    from the path"""
    for c in (given, os.environ.get("CXX")):
        if c:
            return shutil.which(c) or c
    mingw = os.path.join(os.environ.get("LONGSHOT_MINGW", ""), "bin", "clang++.exe")
    if os.environ.get("LONGSHOT_MINGW") and os.path.isfile(mingw):
        return mingw
    for name in ("clang++", "g++", "c++"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("no C++ compiler: give --cxx or set CXX")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", help="the C++ compiler (else CXX, then llvm-mingw's clang++, then clang++, g++ or c++)")
    a = p.parse_args()
    a.cxx = compiler(a.cxx)
    draw = (ROOT / "gpu" / "vk" / "vk_draw.cpp").read_text(encoding="utf-8")
    work = (ROOT / "gpu" / "vk" / "vk_work.h").read_text(encoding="utf-8")
    need("inline thread_local uint64_t push_epoch = 0;" in work and "inline void note_push() { push_epoch++; }" in work,
         "vk_work.h has no count of the thread's pushes")
    need("#define vkCmdPushConstants(...) (::mkwvk::note_push()," in work, "vk_work.h does not count every vkCmdPushConstants")
    need("SW(RX_VK_BIND_CHANGED, kill, bool," in (ROOT / "gpu" / "vk" / "switches.def").read_text(encoding="utf-8"),
         "gpu/vk/switches.def has no kill row for the switch")
    push = block(draw, "void push_constants(")
    need("push_standing(" in push and "push_epoch" in push and push.index("push_standing(") < push.index("vkCmdPushConstants("),
         "push constants are sent before checking the block the command buffer has")
    sent = push[push.index("vkCmdPushConstants("):]
    need("push_sent.on = keep;" in sent and "push_sent.cmd = cmd, push_sent.epoch = push_epoch, push_sent.stages = p.push_stages;" in sent
         and "std::memcpy(push_sent.data, data, kPushSize);" in sent, "the block sent is not kept whole after its push")
    need("binds_begin_recording();" in block(draw, "void draw_begin_recording(") and
         "push_forget();" in block(draw, "void binds_begin_recording() {"), "a new command buffer keeps the block sent to the last one")
    need("push_forget();" in block(draw, "void descriptors_disturbed() {"), "what disturbs the descriptors keeps the block")
    stand_in = draw.index("bool temporal_stand_in(")
    for name, body in (("a masked clear", block(draw, "void clear_color_target(")),
                       ("a temporal upscaler's stand-in", block(draw, "bool temporal_stand_in(")),
                       ("a rejected network's stand-in", block(draw[stand_in:], "static bool temporal_rejected_network("))):
        need("push_forget();" in body and "bound().reset" in body and body.index("push_forget();") > body.index("bound().reset"),
             name + " resets the bound state but keeps the push constants sent before it")
    need("PushForget push_forgotten;" in block(draw, "void dispatch("), "a dispatch's stand-ins may push their own: the block must go")
    need("if (at || !p.uses_push || p.fallback_task || !bind_changed_on())" in block(draw, "void draw(VkCommandBuffer cmd, NvnState& s, const DrawArgs& d) {"),
         "a direct mesh draw's first is left out where the block sent may not hold it")
    with tempfile.TemporaryDirectory(prefix="push-changed-") as tmp:
        c = Path(tmp) / "fixture.cpp"
        exe = Path(tmp) / ("fixture.exe" if os.name == "nt" else "fixture")
        c.write_text(FIXTURE.replace("@STANDING@", block(draw, "bool push_standing(")), encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", str(c), "-o", str(exe)], check=True, timeout=120)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
        print(r.stdout, end="")
        if r.returncode or "ok" not in r.stdout:
            raise SystemExit("FAIL: push_standing")
        check_switch(a.cxx, draw, "bind_changed_on", "RX_VK_BIND_CHANGED", 1, True, tmp)
    print("PASS: a draw leaves out a block of push constants its command buffer has, and forgets it where it may not")


if __name__ == "__main__":
    main()
