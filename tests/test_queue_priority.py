"""The queues' global priority switches, RX_VK_QUEUE_PRIORITY and RX_VK_PRESENT_QUEUE_PRIORITY: their level's read and the
family's gate (gpu/vk/device_policy.h's policy_rule), and where create_device (vk_main.cpp) uses them.

The read (parse_queue_priority) is compiled with the Vulkan headers and run on made-up values: a level's name asks that
level (low, medium, high, realtime: VkQueueGlobalPriorityKHR's 128 to 1024) in any case, spaces around it not counted; an
off word asks none (0); anything else, empty and unset included, is refused, and the caller says so. Each level has its
name for the log (queue_priority_name: none for 0, ? for a value no level has).

The family's gate (queue_priority_listed) is whether a level may be asked of a queue's family: it is in the family's list
(VkQueueFamilyGlobalPriorityPropertiesKHR's, its count of levels read and no further than the list's room), or the driver
gives no list (VK_EXT_global_priority without VK_EXT_global_priority_query: the level is then asked unlisted, and a device
refused with it is made again without it). A family that lists low and medium lets low and medium be asked, not high nor
realtime; a list read short of a level does not have it.

Then the source: create_device reads both switches through parse_queue_priority, asks nothing for an off word, reads the
family's list and lets queue_priority_listed decide, and chains the level onto the queue's create info only where it
allows it, before the device is made.

    python -I -B tests/test_queue_priority.py --headers <Vulkan-Headers/include> [--cxx g++]
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{vulkan_headers}"]

ROOT = Path(__file__).resolve().parents[1]
VK = ROOT / "gpu" / "vk"

LOW, MEDIUM, HIGH, REALTIME = 128, 256, 512, 1024

# (a switch's value, nullptr for unset; whether it is taken; the level it asks, -1 where it is refused)
PARSE = [
    ('"low"', 1, LOW), ('"medium"', 1, MEDIUM), ('"high"', 1, HIGH), ('"realtime"', 1, REALTIME),
    ('"LOW"', 1, LOW), ('"High"', 1, HIGH), ('"RealTime"', 1, REALTIME),          # (any case)
    ('" medium "', 1, MEDIUM), ('"\\tlow\\r\\n"', 1, LOW),                          # (spaces around it not counted)
    ('"0"', 1, 0), ('"off"', 1, 0), ('"OFF"', 1, 0), ('"false"', 1, 0), ('"no"', 1, 0),   # (an off word: none asked)
    ('""', 0, -1), ("nullptr", 0, -1),                                              # (unset or empty: nothing read)
    ('"lo"', 0, -1), ('"lowest"', 0, -1), ('"real time"', 0, -1), ('"1"', 0, -1), ('"128"', 0, -1),
    ('"low medium"', 0, -1), ('"yes"', 0, -1),
]
NAMES = [(0, "none"), (LOW, "low"), (MEDIUM, "medium"), (HIGH, "high"), (REALTIME, "realtime"), (99, "?")]
# (the level asked; the family's list, None where the driver gives none; the count of levels it says it has; whether the
# level may be asked)
LISTED = [
    (LOW, None, 0, 1), (REALTIME, None, 0, 1),                    # (no list: asked unlisted)
    (LOW, [LOW, MEDIUM], 2, 1), (MEDIUM, [LOW, MEDIUM], 2, 1),     # (an RTX 4090's families, 621.24)
    (HIGH, [LOW, MEDIUM], 2, 0), (REALTIME, [LOW, MEDIUM], 2, 0),
    (MEDIUM, [LOW, MEDIUM], 1, 0),                                 # (the count read, no further)
    (LOW, [], 0, 0),                                               # (a family that lists none)
    (REALTIME, [LOW, MEDIUM, HIGH, REALTIME], 4, 1),
    (HIGH, [MEDIUM] * 16 + [HIGH], 17, 0),                         # (no further than the list's 16 places)
]

FIXTURE = r"""
#include <cstdio>
#include "device_policy.h"
using namespace mkwvk;
static void parse(int i, const char* text) {
    uint32_t level = 77;
    const bool ok = policy_rule::parse_queue_priority(text, level);
    std::printf("PARSE %d %d %lld\n", i, (int)ok, ok ? (long long)level : -1LL);
}
static void listed(int i, uint32_t level, const VkQueueGlobalPriorityKHR* levels, uint32_t count) {
    std::printf("LISTED %d %d\n", i, (int)policy_rule::queue_priority_listed(level, levels, count));
}
int main() {
@@CASES@@
    return 0;
}
"""


def check_source():
    """create_device reads both switches by the rules and asks a level only where the family's gate lets it"""
    main = (VK / "vk_main.cpp").read_text(encoding="utf-8")
    create = block(main, "bool create_device() {", "vk_main.cpp")
    steps = ('const char* const names[2] = {"RX_VK_QUEUE_PRIORITY", "RX_VK_PRESENT_QUEUE_PRIORITY"};',
             "const char* const e = getenv(names[k]);",
             "if (!policy_rule::parse_queue_priority(e, level)) {",
             "if (!level) continue;",
             "if (family_of[k] == UINT32_MAX) {",
             "gp.assign(count, ",
             "props2(dev.physical, &count, fp.data());",
             "const VkQueueFamilyGlobalPriorityPropertiesKHR* const g = gp.empty() ? nullptr : &gp[family_of[k]];",
             "const bool in_list = policy_rule::queue_priority_listed(level, g ? g->priorities : nullptr, g ? g->priorityCount : 0);",
             "if (!in_list) continue;",
             "queue_priority[k].globalPriority = (VkQueueGlobalPriorityKHR)level;",
             "x.pNext = &queue_priority[k];",
             "vkCreateDevice(dev.physical, &ci")
    at = [create.find(s) for s in steps]
    if -1 in at:
        raise SystemExit("FAIL: create_device: the queues' global priority is not read by device_policy.h's "
                         "parse_queue_priority, nor asked where its queue_priority_listed lets it: no %s"
                         % steps[at.index(-1)])
    if at != sorted(at):
        raise SystemExit("FAIL: create_device: the queues' global priority's steps are out of order: %s" % ", ".join(steps))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headers", type=Path, required=True)
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    header = (VK / "device_policy.h").read_text(encoding="utf-8")
    rules = block(header, "namespace policy_rule {", "device_policy.h")
    for name in ("parse_queue_priority(", "queue_priority_name(", "queue_priority_listed("):
        if name not in rules:
            raise SystemExit("FAIL: device_policy.h's policy_rule has no %s(): RX_VK_QUEUE_PRIORITY and "
                             "RX_VK_PRESENT_QUEUE_PRIORITY's level and the family's gate are decided inline in create_device, "
                             "untested" % name.rstrip("("))

    cases = ["    parse(%d, %s);" % (i, text) for i, (text, _, _) in enumerate(PARSE)]
    cases += ['    std::printf("NAME %d %%s\\n", policy_rule::queue_priority_name(%du));' % (i, level)
              for i, (level, _) in enumerate(NAMES)]
    for i, (level, levels, count, _) in enumerate(LISTED):
        if levels is None:
            cases.append("    listed(%d, %du, nullptr, %d);" % (i, level, count))
        else:
            room = ", ".join("(VkQueueGlobalPriorityKHR)%d" % v for v in levels + [0] * (17 - len(levels)))
            cases.append("    { const VkQueueGlobalPriorityKHR l[17] = {%s}; listed(%d, %du, l, %d); }" % (room, i, level, count))
    source = FIXTURE.replace("@@CASES@@", "\n".join(cases))
    with tempfile.TemporaryDirectory(prefix="queue-priority-") as tmp:
        tmp = Path(tmp)
        cpp, exe = tmp / "fixture.cpp", tmp / "fixture"
        cpp.write_text(source, encoding="utf-8")
        r = subprocess.run([args.cxx, "-std=c++20", "-O1", "-Wall", "-I" + str(VK), "-I" + str(args.headers), str(cpp), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
        if r.returncode:
            print(r.stdout + r.stderr)
            raise SystemExit("the fixture did not build")
        out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout.splitlines()

    failures = []
    got = {}
    for line in out:
        word, i, rest = line.split(" ", 2)
        got[(word, int(i))] = rest
    for i, (text, ok, level) in enumerate(PARSE):
        if got.get(("PARSE", i)) != "%d %d" % (ok, level):
            failures.append("parse_queue_priority(%s): %s, expected %d %d (taken, level)" % (text, got.get(("PARSE", i)), ok, level))
    for i, (level, name) in enumerate(NAMES):
        if got.get(("NAME", i)) != name:
            failures.append("queue_priority_name(%d): %s, expected %s" % (level, got.get(("NAME", i)), name))
    for i, (level, levels, count, ok) in enumerate(LISTED):
        if got.get(("LISTED", i)) != str(ok):
            failures.append("queue_priority_listed(%d, %s, %d): %s, expected %d" % (level, levels, count, got.get(("LISTED", i)), ok))
    if failures:
        raise SystemExit("FAIL:\n  " + "\n  ".join(failures))
    check_source()
    print("ok: %d values read, %d names, %d family lists, and create_device asks by them" % (len(PARSE), len(NAMES), len(LISTED)))


if __name__ == "__main__":
    main()
