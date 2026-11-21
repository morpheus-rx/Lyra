"""RX_VK_NO_DMABUF=1 leaves the Linux guest window anonymous memory, so the renderer's host-pointer imports can take its
pools.

With the switch, the renderer makes no dma-bufs (gpu/vk/vk_memory.cpp import_dma_buf), so it hands the GPU host
pointers into the guest window. reserve_guest in host/hos_main.c made that window a memfd's shared mapping whenever
/dev/udmabuf opened, whatever the switch said. RADV refuses a shared mapping's pages as host-pointer imports
(VK_ERROR_INVALID_EXTERNAL_HANDLE): no pool was imported, every one was copied. HeyListen measured 2-5 fps for ~15 s
after a save loads, on an RX 9070 XT (https://github.com/Sacrappy/HeyListen/pull/75).

The check cuts the condition that chooses the memfd window out of reserve_guest by its text. It compiles that condition
with longshot_env.h's on/off rule, the rule the renderer reads the switch by, and runs it for each case:
- /dev/udmabuf opened or not;
- HOS_GUEST_MEMFD unset, on or off;
- RX_VK_NO_DMABUF unset, on, or set to a word that says off.

    python -I -B tests/test_no_dmabuf_window.py [--cc gcc]
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import block

RUN_ALL_ARGS = ["--cc", "gcc"]
ROOT = Path(__file__).resolve().parents[1]

FIXTURE = r'''
#include <stdio.h>
#include <stdlib.h>
/* argv[1]: whether /dev/udmabuf opened (reserve_guest's usable); the switches come from the environment */
int main(int argc, char **argv) {
    const char *e = getenv("HOS_GUEST_MEMFD");
    int usable = argc > 1 && atoi(argv[1]);
    printf("%d\n", (@@COND@@) ? 1 : 0);
    return 0;
}
'''

# (udmabuf opened, HOS_GUEST_MEMFD, RX_VK_NO_DMABUF) -> the window is a memfd's
CASES = [
    # the bug: the switch asks for host pointers, so no memfd window
    ((True, None, "1"), False),
    ((True, None, "yes"), False),
    ((True, None, "on"), False),
    # the default is unchanged: a memfd window wherever udmabuf opens
    ((True, None, None), True),
    # a word that says off is off, by the renderer's rule (env_on), so dma-bufs and the memfd window stay
    ((True, None, "0"), True),
    ((True, None, "off"), True),
    ((True, None, ""), True),
    # HOS_GUEST_MEMFD decides when it is set
    ((True, "1", "1"), True),
    ((True, "0", None), False),
    ((True, "0", "1"), False),
    ((False, "1", None), True),
    # no udmabuf: no memfd window, the switch or not
    ((False, None, None), False),
    ((False, None, "1"), False),
]


def memfd_condition(src):
    """The condition of the if in reserve_guest whose branch makes the memfd window"""
    body = block(src, "static int reserve_guest(void) {")
    at = body.index("syscall(SYS_memfd_create")
    head = body.rindex("if (", 0, at)
    end = body.rindex(") {", head, at)
    return body[head + len("if ("):end]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="gcc")
    args = parser.parse_args()
    cond = memfd_condition((ROOT / "host/hos_main.c").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="no-dmabuf-window-") as tmp:
        c, exe = Path(tmp) / "fixture.c", Path(tmp) / "fixture.exe"
        c.write_text(FIXTURE.replace("@@COND@@", cond), encoding="utf-8")
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-include", str(ROOT / "gpu/vk/compat/longshot_env.h"), str(c), "-o", str(exe)], check=True)
        failed = []
        for (opened, memfd, no_dmabuf), want in CASES:
            env = {k: v for k, v in os.environ.items() if k not in ("HOS_GUEST_MEMFD", "RX_VK_NO_DMABUF")}
            if memfd is not None:
                env["HOS_GUEST_MEMFD"] = memfd
            if no_dmabuf is not None:
                env["RX_VK_NO_DMABUF"] = no_dmabuf
            out = subprocess.run([str(exe), "1" if opened else "0"], capture_output=True, text=True, check=True, env=env)
            got = out.stdout.strip() == "1"
            if got != want:
                failed.append(f"udmabuf {'opened' if opened else 'not opened'}, HOS_GUEST_MEMFD={memfd}, "
                              f"RX_VK_NO_DMABUF={no_dmabuf!r}: the window is {'a memfd' if got else 'anonymous'}, "
                              f"should be {'a memfd' if want else 'anonymous'}")
    if failed:
        print(f"FAIL: reserve_guest's memfd choice ({cond.strip()}):\n  " + "\n  ".join(failed))
        sys.exit(1)
    print(f"PASS: RX_VK_NO_DMABUF on -> anonymous window (host-pointer imports), off or unset -> as before; "
          f"HOS_GUEST_MEMFD decides when set ({len(CASES)} cases)")


if __name__ == "__main__":
    main()
