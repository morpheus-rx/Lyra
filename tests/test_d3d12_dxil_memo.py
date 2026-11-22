"""The Direct3D 12 back end's shader translator converts each SPIR-V to DXIL once a run (to_dxil's memo, d3d_shader.cpp).

Programs share stages (a fragment stage behind several vertex stages), and Mesa's DXIL depends on the SPIR-V and the stage alone
(the conversion's settings are the run's): in the save's program cache 30 % of the stages are another stage's DXIL byte for
byte. A stage whose SPIR-V Mesa converted in this run takes that DXIL, and one whose SPIR-V is being converted on another thread
waits for that conversion rather than converting it again (docs/d3d12.md section 3.6).

to_dxil and the memo (DxilMemo, memo_find, MemoFill) are cut out of d3d_shader.cpp, with its Mesa record and log, and run with a
stand-in for Mesa's spirv_to_dxil that counts its conversions and makes a DXIL container of the SPIR-V and stage it was given.
Checked:
  - the same SPIR-V and stage twice: one conversion; the second stage takes the first's DXIL (the BYPASS hash set) and Mesa's
    runtime data flag, and what its DXIL binds is checked against its own registers (dxil_binds_given) as the first's was;
  - the same SPIR-V as another stage, other SPIR-V, and two SPIR-Vs of the same hash: each converted, each its own DXIL;
  - a failed conversion is not kept (the next converts again, failing with Mesa's log), and a conversion that throws leaves no
    entry to wait for;
  - a stage asked for while another thread converts its SPIR-V waits for that conversion and takes its DXIL: one conversion,
    the wait counted;
  - RX_D3D12_DXIL_MEMO=0: each stage converted.
It does not run Mesa, Eden or the game, nor fill the memo past its 96 MB: that the DXIL is the same for the same SPIR-V and stage
is Mesa's, and how many stages take it in the game is the replay's line's count.

    python -I -B tests/test_d3d12_dxil_memo.py [--cxx clang++]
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

ROOT = Path(__file__).resolve().parents[1]
SHADER = ROOT / "gpu" / "d3d12" / "d3d_shader.cpp"
MESA_INCLUDE = ROOT / "third_party" / "mesa-spirv-to-dxil" / "include"

HARNESS = r"""
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "spirv_to_dxil.h"

namespace d3d {

constexpr uint32_t kPushSpace = 30, kRuntimeSpace = 31;
struct {
    struct {
        uint32_t shader_model_minor = 6;
    } caps;
} dev;
int memo_switch = 1;   // (RX_D3D12_DXIL_MEMO's value)
int env_int(const char* name, int otherwise) { return !std::strcmp(name, "RX_D3D12_DXIL_MEMO") ? memo_switch : otherwise; }

bool collide = false;   // (every SPIR-V the same hash: the memo compares the SPIR-V itself)
uint64_t hash_bytes(const void* p, size_t n, uint64_t h = 0xcbf29ce484222325ull) {
    if (collide) return 7;
    const uint8_t* b = (const uint8_t*)p;
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 0x100000001b3ull;
    return h;
}

enum Work { kWorkDxil, kWorkDxilSame, kWorkN };
std::mutex work_mu;
int64_t work_n[kWorkN], work_ns[kWorkN], work_amount[kWorkN];
void work_add(Work kind, int64_t ns, int64_t amount = 0) {
    std::lock_guard<std::mutex> g(work_mu);
    work_n[kind]++, work_ns[kind] += ns, work_amount[kind] += amount;
}
thread_local bool second_thread = false;   // (waits_for_one_being_made's second thread)
std::atomic<bool> second_clocked{false};   // (it read the clock: to_dxil reads it before Mesa, the memo before a wait)
std::atomic<int64_t> clock_now{0};
int64_t work_clock() {
    if (second_thread) second_clocked = true;
    return clock_now += 1000;
}

struct Stage {
    std::vector<uint8_t> dxil;
    uint16_t count[4]{};
    bool push = false, runtime_data = false;
    int checked = 0;   // (dxil_binds_given's calls for it)
};
bool dxil_binds_given(Stage& st, std::string& why) {
    st.checked++;
    if (st.count[0] == 99) return why = "past the registers given", false;
    return true;
}

// ---------------------------------------------------------------- Mesa's spirv_to_dxil, a stand-in
std::atomic<int> converts{0};
std::atomic<bool> hold{false}, in_convert{false};   // (hold: a conversion waits in Mesa until it is let go)
bool throw_once = false;

/// The stand-in's DXIL: a container of the stage and the SPIR-V, Mesa's hash in it
std::vector<uint8_t> container(const uint32_t* w, size_t n, dxil_spirv_shader_stage stage) {
    std::vector<uint8_t> c(36 + 4 * n);
    std::memcpy(c.data(), "DXBC", 4);
    std::memset(c.data() + 4, 0xAB, 16);
    const uint32_t size = (uint32_t)c.size(), st = (uint32_t)stage;
    std::memcpy(c.data() + 24, &size, 4);
    std::memcpy(c.data() + 32, &st, 4);
    if (n) std::memcpy(c.data() + 36, w, 4 * n);
    return c;
}
bool fake_convert(const uint32_t* words, size_t n, dxil_spirv_specialization*, unsigned, dxil_spirv_shader_stage stage,
                  const char*, dxil_validator_version, const dxil_spirv_debug_options*, const dxil_spirv_runtime_conf*,
                  const dxil_spirv_logger* logger, dxil_spirv_object* obj) {
    converts++;
    in_convert = true;
    while (hold) std::this_thread::yield();
    if (n && words[0] == 0xBAD) {
        logger->log(logger->priv, "the stand-in fails it");
        return false;
    }
    if (n && words[0] == 0x7407 && throw_once) {
        throw_once = false;
        throw std::runtime_error("thrown in Mesa");
    }
    const std::vector<uint8_t> c = container(words, n, stage);
    obj->binary.buffer = std::malloc(c.size());
    std::memcpy(obj->binary.buffer, c.data(), c.size());
    obj->binary.size = c.size();
    obj->metadata.requires_runtime_data = n && (words[0] & 1);
    return true;
}
void fake_release(dxil_spirv_object* obj) { std::free(obj->binary.buffer); }

%(mesa_record)s
const Mesa& mesa() {
    static const Mesa m = [] {
        Mesa r;
        r.convert = fake_convert;
        r.release = fake_release;
        return r;
    }();
    return m;
}

%(mesa_log)s

%(memo)s
%(to_dxil)s

}  // namespace d3d

using namespace d3d;

int fails = 0;
void expect(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL: %%s\n", what);
        fails++;
    }
}

/// What to_dxil leaves of the stand-in's DXIL: the BYPASS hash set
std::vector<uint8_t> made(const std::vector<uint32_t>& w, dxil_spirv_shader_stage stage) {
    std::vector<uint8_t> c = container(w.data(), w.size(), stage);
    std::memset(c.data() + 4, 1, 16);
    return c;
}

bool run(const std::vector<uint32_t>& w, dxil_spirv_shader_stage stage, Stage& st, std::string* why_out = nullptr) {
    std::string why;
    const bool ok = to_dxil(w, stage, st, why);
    if (why_out) *why_out = why;
    return ok;
}

void same_spirv_once() {
    const std::vector<uint32_t> a{0x07230203, 1, 2, 3};   // (an odd first word: the stand-in's DXIL reads Mesa's runtime data)
    Stage s1, s2;
    const int c0 = converts;
    const bool ok = run(a, DXIL_SPIRV_SHADER_FRAGMENT, s1) && run(a, DXIL_SPIRV_SHADER_FRAGMENT, s2);
    expect(ok, "the same SPIR-V and stage twice: both made");
    expect(converts - c0 == 1, "the same SPIR-V and stage twice: Mesa converts it once");
    expect(s1.dxil == made(a, DXIL_SPIRV_SHADER_FRAGMENT) && s2.dxil == s1.dxil,
           "the second stage takes the first's DXIL, the BYPASS hash set in it");
    expect(s1.runtime_data && s2.runtime_data, "the second stage takes Mesa's runtime data flag");
    expect(s1.checked == 1 && s2.checked == 1, "what each stage's DXIL binds is checked against its own registers");
    expect(work_n[kWorkDxilSame] == 1 && work_amount[kWorkDxilSame] == (int64_t)s2.dxil.size() && work_ns[kWorkDxilSame] == 0,
           "counted: one stage that took the same SPIR-V's DXIL, its bytes, no wait");
    expect(work_n[kWorkDxil] == 1, "one conversion timed");
}

void each_its_own() {
    const std::vector<uint32_t> a{0x07230203, 1, 2, 3}, b{0x07230202, 1, 2, 4};
    Stage s1, s2;
    const int c0 = converts;
    run(a, DXIL_SPIRV_SHADER_VERTEX, s1);   // (a's fragment stage is in the memo: same_spirv_once)
    run(b, DXIL_SPIRV_SHADER_VERTEX, s2);
    expect(converts - c0 == 2, "the same SPIR-V as another stage, and other SPIR-V: each converted");
    expect(s1.dxil == made(a, DXIL_SPIRV_SHADER_VERTEX) && s2.dxil == made(b, DXIL_SPIRV_SHADER_VERTEX) && !s2.runtime_data,
           "each its own DXIL and runtime data flag");
}

void same_hash_other_spirv() {
    collide = true;
    const std::vector<uint32_t> c{0x07230202, 7, 7}, d{0x07230202, 7, 8};
    Stage s1, s2, s3, s4;
    const int c0 = converts;
    run(c, DXIL_SPIRV_SHADER_VERTEX, s1);
    run(d, DXIL_SPIRV_SHADER_VERTEX, s2);
    run(c, DXIL_SPIRV_SHADER_VERTEX, s3);
    run(d, DXIL_SPIRV_SHADER_VERTEX, s4);
    expect(converts - c0 == 2, "two SPIR-Vs of the same hash: each converted once");
    expect(s3.dxil == made(c, DXIL_SPIRV_SHADER_VERTEX) && s4.dxil == made(d, DXIL_SPIRV_SHADER_VERTEX),
           "two SPIR-Vs of the same hash: each takes its own SPIR-V's DXIL");
    Stage s5;
    run(c, DXIL_SPIRV_SHADER_FRAGMENT, s5);
    collide = false;
    expect(converts - c0 == 3 && s5.dxil == made(c, DXIL_SPIRV_SHADER_FRAGMENT),
           "the same SPIR-V as another stage, of the same hash: converted, its own stage's DXIL");
}

void failed_not_kept() {
    const std::vector<uint32_t> bad{0xBAD, 1};
    Stage s1, s2;
    std::string why1, why2;
    const int c0 = converts;
    const bool ok1 = run(bad, DXIL_SPIRV_SHADER_FRAGMENT, s1, &why1);
    const bool ok2 = run(bad, DXIL_SPIRV_SHADER_FRAGMENT, s2, &why2);
    expect(!ok1 && !ok2 && why1.find("the stand-in fails it") != std::string::npos && why2 == why1,
           "a failed conversion fails, with Mesa's log");
    expect(converts - c0 == 2, "a failed conversion is not kept: the next one converts again");
}

void thrown_not_kept() {
    const std::vector<uint32_t> t{0x7407, 2};
    Stage s1, s2;
    throw_once = true;
    bool threw = false;
    try {
        run(t, DXIL_SPIRV_SHADER_COMPUTE, s1);
    } catch (const std::runtime_error&) {
        threw = true;
    }
    const int c0 = converts;
    const bool ok = run(t, DXIL_SPIRV_SHADER_COMPUTE, s2);   // (an entry left being made: waited for here for ever)
    expect(threw, "the stand-in's throw comes through to_dxil");
    expect(ok && converts - c0 == 1 && s2.dxil == made(t, DXIL_SPIRV_SHADER_COMPUTE),
           "a conversion that threw leaves no entry: the next one converts");
}

void waits_for_one_being_made() {
    const std::vector<uint32_t> g{0x07230202, 5, 5, 5};
    Stage s1, s2;
    const int c0 = converts;
    const int64_t same0 = work_n[kWorkDxilSame], waited0 = work_ns[kWorkDxilSame];
    hold = true;
    in_convert = false;
    std::thread first([&] { run(g, DXIL_SPIRV_SHADER_COMPUTE, s1); });
    while (!in_convert) std::this_thread::yield();
    std::thread second([&] {
        second_thread = true;
        run(g, DXIL_SPIRV_SHADER_COMPUTE, s2);
    });
    const auto give_up = std::chrono::steady_clock::now() + std::chrono::seconds(20);
    while (!second_clocked && std::chrono::steady_clock::now() < give_up) std::this_thread::yield();
    hold = false;
    first.join();
    second.join();
    expect(second_clocked, "a stage asked for while its SPIR-V is being converted waits");
    expect(converts - c0 == 1, "a stage asked for while its SPIR-V is being converted: one conversion");
    expect(s1.dxil == made(g, DXIL_SPIRV_SHADER_COMPUTE) && s2.dxil == s1.dxil && s2.checked == 1,
           "the stage that waited takes the conversion's DXIL, its own registers checked");
    expect(work_n[kWorkDxilSame] - same0 == 1 && work_ns[kWorkDxilSame] > waited0, "the wait counted, with its time");
}

void switched_off() {
    memo_switch = 0;
    const std::vector<uint32_t> a{0x07230203, 1, 2, 3};
    Stage s1, s2;
    run(a, DXIL_SPIRV_SHADER_FRAGMENT, s1);
    run(a, DXIL_SPIRV_SHADER_FRAGMENT, s2);
    expect(converts == 2 && s2.dxil == s1.dxil && s2.dxil == made(a, DXIL_SPIRV_SHADER_FRAGMENT) && !work_n[kWorkDxilSame],
           "RX_D3D12_DXIL_MEMO=0: each stage converted");
}

int main(int argc, char** argv) {
    if (argc > 1 && !std::strcmp(argv[1], "off")) {   // (the switch is read once a process)
        switched_off();
        return fails ? 1 : 0;
    }
    same_spirv_once();
    each_its_own();
    same_hash_other_spirv();
    failed_not_kept();
    thrown_not_kept();
    waits_for_one_being_made();
    std::fflush(stdout);
    return fails ? 1 : 0;
}
"""


def run(command):
    r = subprocess.run(command, capture_output=True, text=True, timeout=120)
    out = (r.stdout + r.stderr).strip()
    if out:
        print(out)
    return r.returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    args = p.parse_args()
    fails = []
    src = SHADER.read_text(encoding="utf-8")
    code = HARNESS % {
        "mesa_record": between(src, "typedef bool (*spirv_to_dxil_fn)", "\nstd::wstring own_folder() {"),
        "mesa_log": block(src, "void mesa_log(void* priv, const char* msg) {"),
        "memo": between(src, "struct DxilMemo {", "\n/// SPIR-V to DXIL, the hash set"),
        "to_dxil": block(src, "bool to_dxil(const std::vector<uint32_t>& spirv, dxil_spirv_shader_stage stage, Stage& st, "
                              "std::string& why) {"),
    }
    static = ["-static"] if os.name == "nt" else ["-pthread"]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
    with tempfile.TemporaryDirectory(prefix="d3d12-dxil-memo-") as temporary:
        folder = Path(temporary)
        (folder / "dxil_memo_test.cpp").write_text(code, encoding="utf-8")
        exe = folder / "d3d12_dxil_memo_test.exe"
        if run([args.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                "-I", str(MESA_INCLUDE), str(folder / "dxil_memo_test.cpp"), "-o", str(exe)] + static):
            fails.append("to_dxil and its memo do not build")
        else:
            try:
                if run([str(exe)]):
                    fails.append("a stage's DXIL is not made once for its SPIR-V")
                if run([str(exe), "off"]):
                    fails.append("RX_D3D12_DXIL_MEMO=0 does not convert each stage")
            except subprocess.TimeoutExpired:
                fails.append("to_dxil waited for ever (an entry left being made)")
    for f in fails:
        print("FAIL: " + f)
    if not fails:
        print("ok: Mesa converts each SPIR-V and stage once a run, and a stage being converted is waited for")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
