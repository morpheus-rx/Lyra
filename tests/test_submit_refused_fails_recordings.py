"""A submit the driver refuses for good still marks its recordings failed, and one taken on a later try does not
(gpu/vk/vk_replay.cpp: submit_or_retry, #2081, and the capture repairs' failed recordings, rec_seqs_failed).

A capture repair's CPU read asks its recording's exact part (vk_recording_part_state): a recording whose submit failed never
ran, so its repairs must never be published, even after a later signal passes its number. Each of the replay's three submits
(queue_flush_locked's batch, submit_recording's, part_submit's) notes a failed submit with rec_seqs_failed from the result
of submit_or_retry, which makes a submit refused for want of memory again, up to submit_retry::kTries times. No game or GPU
required: submit_or_retry, the failed-recordings list and each site's submit and note are cut from the source and compiled
against a stand-in queue whose answers are scripted:

  - refused every try: the site's recordings are failed (a batch: every recording it held, first to last);
  - refused, then taken: not failed (its work ran);
  - a lost device (not tried again): failed;
  - RX_VK_SUBMIT_RETRY=0, refused once: failed (dropped, as before #2081).

python -I -B tests/test_submit_refused_fails_recordings.py [--cxx g++] [--source <checkout>]
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <utility>
#include <vector>
#include "submit_retry.h"

enum VkResult { VK_SUCCESS = 0, VK_ERROR_OUT_OF_HOST_MEMORY = -1, VK_ERROR_OUT_OF_DEVICE_MEMORY = -2, VK_ERROR_DEVICE_LOST = -4 };
struct VkSubmitInfo2 { int sType; };
typedef void* VkFence;
typedef void* VkQueue;
#define VK_NULL_HANDLE nullptr
static struct { VkQueue queue = nullptr; } dev;
#define logf fixture_logf   // (not <cmath>'s logf)
static void logf(const char*, ...) {}
static bool retry_switch = true;
static bool env_on_or(const char* name, int) { return std::strcmp(name, "RX_VK_SUBMIT_RETRY") || retry_switch; }
static void vkQueueWaitIdle(VkQueue) {}
static void texture_memory_refused() {}
static VkResult script[8];
static int script_at = 0;
static VkResult vkQueueSubmit2(VkQueue, int, const VkSubmitInfo2*, VkFence) { return script[std::min(script_at++, 7)]; }

/* SUBMIT_OR_RETRY */

std::mutex rec_map_mu;
std::map<uint64_t, uint64_t> part_rec;
std::atomic<bool> rec_parts_failed{false};
/* FAILED */

static struct { uint64_t rec = 0, rec_lo = 0; } pend;
static VkResult site_flush() {   // (queue_flush_locked: a batch of held recordings)
    VkSubmitInfo2 si{};
    /* FLUSH */
    return res;
}
static VkResult site_recording(uint64_t seq) {   // (submit_recording)
    VkSubmitInfo2 si{};
    struct { VkFence fence = nullptr; } r;
    /* RECORDING */
    return res;
}
static VkResult site_part(uint64_t seq) {   // (part_submit: the recorder's)
    VkSubmitInfo2 si{};
    struct { VkFence fence = nullptr; } r;
    struct { uint64_t seq; } s{seq};
    /* PART */
    return res;
}

static void answers(std::initializer_list<VkResult> list) {
    int i = 0;
    for (VkResult a : list) script[i++] = a;
    for (; i < 8; i++) script[i] = VK_SUCCESS;
    script_at = 0;
}
static bool failed(uint64_t seq) {
    std::lock_guard mk(rec_map_mu);
    return rec_seq_failed(seq);
}
static int failures = 0;
static void expect(bool ok, const char* what) {
    if (!ok) failures++, std::printf("FAIL: %s\n", what);
}

int main(int argc, char** argv) {
    const std::string mode = argc > 1 ? argv[1] : "on";
    const VkResult oom = VK_ERROR_OUT_OF_DEVICE_MEMORY;
    if (mode == "on") {
        answers({oom, oom, oom});
        pend.rec_lo = 1, pend.rec = 3;
        expect(site_flush() == oom, "the batch refused every try: the refusal returned");
        expect(failed(1) && failed(2) && failed(3), "a batch refused for good: every recording it held is failed");
        answers({oom, VK_SUCCESS});
        pend.rec_lo = 4, pend.rec = 5;
        expect(site_flush() == VK_SUCCESS && !failed(4) && !failed(5), "a batch taken on its second try: not failed");
        answers({oom, oom, oom});
        expect(site_recording(6) == oom && failed(6), "submit_recording refused for good: its recording is failed");
        answers({oom, oom, VK_SUCCESS});
        expect(site_recording(7) == VK_SUCCESS && !failed(7), "submit_recording taken on its last try: not failed");
        answers({oom, oom, oom});
        expect(site_part(8) == oom && failed(8), "part_submit refused for good: its recording is failed");
        answers({VK_ERROR_OUT_OF_HOST_MEMORY, VK_SUCCESS});
        expect(site_part(9) == VK_SUCCESS && !failed(9), "part_submit taken after a host-memory refusal: not failed");
        answers({VK_ERROR_DEVICE_LOST, VK_SUCCESS});
        expect(site_part(10) == VK_ERROR_DEVICE_LOST && failed(10), "a lost device, not tried again: failed");
        expect(rec_parts_failed.load(), "a failed submit stops new repairs (rec_parts_failed)");
    } else {   // (RX_VK_SUBMIT_RETRY=0: a refusal dropped, as before)
        retry_switch = false;
        answers({oom, VK_SUCCESS});
        expect(site_part(1) == oom && failed(1), "RX_VK_SUBMIT_RETRY=0, refused once: dropped, and failed");
        answers({oom, VK_SUCCESS});
        expect(site_recording(2) == oom && failed(2), "RX_VK_SUBMIT_RETRY=0, submit_recording refused once: failed");
    }
    if (failures) return 1;
    std::printf("submit refused (%s): ok\n", mode.c_str());
    return 0;
}
"""


def site(text, marker):
    """The submit_or_retry statement of one function and the statement after it (its failed-submit note)"""
    body = block(text, marker)
    start = body.index("const VkResult res = submit_or_retry(si, ")
    lines = body[start:].split("\n")
    return lines[0] + "\n" + lines[1].strip()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cxx", default=os.environ.get("CXX", "g++"))
    p.add_argument("--source", type=Path, default=ROOT)
    a = p.parse_args()
    vk = a.source / "gpu/vk"
    replay = (vk / "vk_replay.cpp").read_text(encoding="utf-8")
    flush, recording, part = (site(replay, "void queue_flush_locked() {"),
                              site(replay[replay.index("void submit_recording("):], "void submit_recording("),
                              site(replay, "void part_submit(const PartSubmit& s) {"))
    for where, cut in (("queue_flush_locked", flush), ("submit_recording", recording), ("part_submit", part)):
        if "rec_seqs_failed(" not in cut.split("\n")[1]:
            print("FAIL: %s: the statement after submit_or_retry does not note a failed submit (rec_seqs_failed): %r"
                  % (where, cut.split("\n")[1]))
            sys.exit(1)
    source = (HARNESS.replace("/* SUBMIT_OR_RETRY */", between(replay, "bool submit_retry_on() {",
                                                                "// ---- (longshot) recordings by number"))
              .replace("/* FAILED */", between(replay, "std::vector<std::pair<uint64_t, uint64_t>> rec_failed;",
                                               "std::unordered_map<uint64_t, uint64_t> q_last;"))
              .replace("/* FLUSH */", flush).replace("/* RECORDING */", recording).replace("/* PART */", part))
    with tempfile.TemporaryDirectory(prefix="longshot-submit-refused-") as temp:
        cpp, exe = Path(temp) / "submit_refused.cpp", Path(temp) / "submit_refused.exe"
        cpp.write_text(source, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-Wno-unused-parameter", "-Wno-unused-variable", "-I" + str(vk), str(cpp), "-o", str(exe)], check=True)
        failed = 0
        env = {**os.environ, "RX_VK_TEST_SUBMIT_REFUSE": ""}
        for mode in ("on", "off"):
            failed |= subprocess.run([str(exe), mode], timeout=60, env=env).returncode
    if failed:
        sys.exit(1)
    print("ok")


if __name__ == "__main__":
    main()
