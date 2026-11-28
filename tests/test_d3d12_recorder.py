"""The Direct3D 12 back end's recorder (gpu/d3d12/d3d_recorder.h and .cpp, RX_D3D12_RECORDER; docs/d3d12.md section 6): the
replay's command list calls and descriptor writes packed into a ring and made in turn on a thread of its own.

The ring, its packets (rec::Pack), the recorder's thread and its sleep, publish, settle, the room the producer waits for and
the switch (recorder_list_opens) are cut out of the source and run against stand-ins for the system (no game, no GPU):
the ring's memory with a guard after its end, a WaitOnAddress that never wakes by its timeout (a lost wake hangs, and a
watchdog fails the run) and a host whose A/B side the program sets. It checks:
  - with RX_D3D12_RECORDER=0 the recorder stays off, no thread starts, and a call is made at once on the producer's thread;
    unset, it is on (its default);
  - with it on, every packed call is made on the recorder's thread, in the order packed, over the ring's end three
    times, with pauses the recorder sleeps through (the producer wakes it); the arrays a call points at are its own copies
    (the producer's storage is overwritten at once); a packet that does not fit before the ring's end goes to its start,
    and nothing is written past the end;
  - with the recorder slower than the producer the ring fills: the producer waits for room, and the order holds;
  - a call too big for a packet is made at once on the producer's thread, after every call packed before it;
  - the host's A/B is asked once a list; a list it turns off settles the recorder first (every call packed before it made
    when it returns), and then calls are made at once; on again, they are packed.
Broken variants (arrays not copied, no marker at the ring's end, a settle that does not wait, the sleeping recorder not woken,
turned off without settling, a big call made before those packed before it, the switch read once a run, off unless set)
must fail.
And read from the sources: no descriptor write in gpu/d3d12 but through the recorder's (d3d_recorder.h: a create and the copy
of its slot must keep their order); a list the recorder takes is reset, closed, executed and signaled through it, the value
signaled whether the list closed or not (a wait on it would never end); the present settles the recorder before XeLL's mark,
XeFG and the present; XeSS records on the list itself (cmd_direct); the proxy answers QueryInterface for the list's
interfaces up to ID3D12GraphicsCommandList6 with itself, and its methods are what gpu/d3d12/recorder_proxy.py makes from
the headers now; WriteBufferImmediate (the mesh draws' headers, every frame) is packed, not made at once.

    python -I -B tests/test_d3d12_recorder.py [--cxx clang++]
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import between, block, find   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"
HEADER = D3D12 / "d3d_recorder.h"
SOURCE = D3D12 / "d3d_recorder.cpp"
DEVICE = D3D12 / "d3d_device.cpp"
PRESENT = D3D12 / "d3d_present.cpp"
TEMPORAL = D3D12 / "d3d_temporal.cpp"

PROGRAM = r"""
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <new>
#include <string>
#include <thread>
#include <type_traits>
#include <utility>
#include <vector>
#if defined(__x86_64__) || defined(_M_X64) || defined(__i386__)
#include <immintrin.h>
#else
static inline void _mm_pause() {}
static inline void _mm_sfence() {}
#endif

// ---- the system's, stood in for ----
#define WINAPI
typedef int BOOL;
typedef void VOID;
typedef void* PVOID;
typedef size_t SIZE_T;
typedef unsigned long DWORD;
typedef void* HMODULE;
typedef void (*FARPROC)();
#define MEM_COMMIT 0x1000
#define MEM_RESERVE 0x2000
#define PAGE_READWRITE 4
struct ID3D12GraphicsCommandList;

constexpr size_t kGuard = 1 << 16;
static uint8_t* ring_mem = nullptr;
static size_t ring_size = 0;
void* VirtualAlloc(void*, size_t n, int, int) {
    ring_size = n;
    ring_mem = static_cast<uint8_t*>(::operator new(n + kGuard, std::align_val_t(64)));
    memset(ring_mem, 0, n);
    memset(ring_mem + n, 0xa5, kGuard);   // (the guard: nothing is written past the ring's end)
    return ring_mem;
}
bool guard_intact() {
    for (size_t i = 0; i < kGuard; i++)
        if (ring_mem[ring_size + i] != 0xa5) return false;
    return true;
}
DWORD GetLastError() { return 0; }
HMODULE GetModuleHandleW(const wchar_t*) { return reinterpret_cast<HMODULE>(1); }
BOOL SwitchToThread() { std::this_thread::yield(); return 1; }
void Sleep(DWORD ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
// WaitOnAddress, stricter than the system's: no wake by its timeout, so a wake the producer misses hangs the recorder
std::mutex addr_mu;
std::condition_variable addr_cv;
BOOL WINAPI fake_wait(volatile VOID* a, PVOID cmp, SIZE_T n, DWORD) {
    std::unique_lock<std::mutex> g(addr_mu);
    if (n != 8) abort();
    auto* v = reinterpret_cast<std::atomic<uint64_t>*>(const_cast<VOID*>(a));
    const uint64_t want = *static_cast<uint64_t*>(cmp);
    addr_cv.wait(g, [&] { return v->load() != want; });
    return 1;
}
VOID WINAPI fake_wake(PVOID) {
    std::lock_guard<std::mutex> g(addr_mu);
    addr_cv.notify_all();
}
FARPROC GetProcAddress(HMODULE, const char* name) {
    if (!strcmp(name, "WaitOnAddress")) return reinterpret_cast<FARPROC>(reinterpret_cast<void*>(&fake_wait));
    if (!strcmp(name, "WakeByAddressSingle")) return reinterpret_cast<FARPROC>(reinterpret_cast<void*>(&fake_wake));
    return nullptr;
}

namespace d3d {
int64_t work_clock() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
void thread_named(const wchar_t*) {}
void replay_thread_priority(const char*) {}
void logf(const char* fmt, ...) {
    va_list a;
    va_start(a, fmt);
    vprintf(fmt, a);
    va_end(a);
    printf("\n");
}
bool env_on(const char* name) {
    const char* v = getenv(name);
    return v && *v && strcmp(v, "0") != 0;
}
int env_int(const char* name, int otherwise) {
    const char* e = getenv(name);
    return e && *e ? atoi(e) : otherwise;
}
struct Host {
    int version;
    int (*ab_value)(const char* name, int normal);
};
int ab_side = -1;   // (-1: the normal value)
int asked = 0;
int ab_value(const char* name, int normal) {
    asked++;
    if (strcmp(name, "RX_D3D12_RECORDER")) abort();
    return ab_side < 0 ? normal : ab_side;
}
const Host the_host{36, ab_value};
const Host* host = &the_host;
}  // namespace d3d

// ---- cut from the source ----
namespace d3d::rec {
@rec@
}  // namespace d3d::rec

namespace d3d {
namespace rec {
Producer prod;
}
namespace {
using rec::kRingBytes;
using rec::prod;
@side@
@start@
}  // namespace
@publish@
@settle@
@reserve@
@opens@
}  // namespace d3d

// ---- the checks ----
using namespace d3d;
std::vector<uint32_t> seen;   // (the recorder's: the calls' numbers in the order made)
std::atomic<int> wrong_arrays{0}, on_producer{0};
std::atomic<int64_t> slow_ns{0};   // (each packed call takes this long)
std::thread::id producer_id;
int fails = 0;
#define CHECK(c, ...)                                  \
    do {                                               \
        if (!(c)) {                                    \
            printf("FAIL: " __VA_ARGS__);              \
            printf("\n");                              \
            fails++;                                   \
        }                                              \
    } while (0)

void spin(int64_t ns) {
    const int64_t t0 = work_clock();
    while (ns && work_clock() - t0 < ns) {
    }
}
void pack_number(uint32_t i) {
    rec::Pack(0).call([i] {
        if (std::this_thread::get_id() == producer_id) on_producer++;
        seen.push_back(i);
        spin(slow_ns.load(std::memory_order_relaxed));
    });
}
void pack_array(uint32_t i, uint32_t* src, uint32_t n) {
    for (uint32_t k = 0; k < n; k++) src[k] = i * 7 + k;
    rec::Pack p(n * sizeof(uint32_t));
    const uint32_t* a = p.put(src, n);
    p.call([i, a, n] {
        for (uint32_t k = 0; k < n; k++)
            if (a[k] != i * 7 + k) {
                wrong_arrays++;
                break;
            }
        seen.push_back(i);
    });
    for (uint32_t k = 0; k < n; k++) src[k] = 0xdeadbeefu;   // (the producer's storage reused at once)
}
bool in_order(size_t n) {
    if (seen.size() != n) return false;
    for (size_t i = 0; i < n; i++)
        if (seen[i] != i) return false;
    return true;
}

int main(int argc, char** argv) {
    producer_id = std::this_thread::get_id();
    const std::string mode = argc > 1 ? argv[1] : "main";
    std::thread([] {
        std::this_thread::sleep_for(std::chrono::seconds(15));
        printf("FAIL: hung: the recorder never made what it was handed (a wake lost, or a settle that does not end)\n");
        fflush(stdout);
        std::_Exit(3);
    }).detach();
    if (mode == "unset") {
        CHECK(recorder_list_opens(), "the recorder is off with RX_D3D12_RECORDER unset (on is its default)");
        return fails ? 1 : 0;
    }
    if (mode == "off") {
        CHECK(!recorder_list_opens(), "the recorder is on with RX_D3D12_RECORDER=0");
        CHECK(!started, "the recorder's thread started with RX_D3D12_RECORDER=0");
        bool here = false;
        bool* h = &here;
        rec::Pack(0).call([h] { *h = std::this_thread::get_id() == producer_id; });
        CHECK(here, "with the recorder off a call was not made at once on the producer's thread");
        return fails ? 1 : 0;
    }
    CHECK(recorder_list_opens(), "the recorder is off with RX_D3D12_RECORDER=1");
    CHECK(asked == 1, "the host's A/B was asked %d times for one list", asked);
    uint32_t n = 0;
    static uint32_t src[4096];
    // (1) in order, arrays copied, round the ring three times, with pauses the recorder sleeps through
    for (int round = 0; round < 6; round++) {
        for (int k = 0; k < 250000; k++) {
            if (k % 997 == 0)
                pack_array(n++, src, 1 + (uint32_t)(k % 4000));
            else
                pack_number(n++);
        }
        rec::publish();
        std::this_thread::sleep_for(std::chrono::milliseconds(3));   // (the recorder looks past its spin, and sleeps)
    }
    rec::settle();
    CHECK(in_order(n), "the calls were not all made, in order: %zu made of %u", seen.size(), n);
    CHECK(!wrong_arrays, "%d calls saw arrays the producer overwrote after packing them", wrong_arrays.load());
    CHECK(!on_producer, "%d packed calls were made on the producer's thread", on_producer.load());
    CHECK(prod.w > 3 * kRingBytes, "the ring did not go round three times (%llu bytes)", (unsigned long long)prod.w);
    CHECK(st.wakes > 0, "the recorder never slept, or was never woken");
    CHECK(guard_intact(), "a packet was written past the ring's end");
    // (1b) a packet that does not fit before the ring's end (less than 304 bytes left, a packet of 16 + 256 + 32): it goes
    // to the ring's start, a marker left at the end
    while (kRingBytes - (prod.w & (kRingBytes - 1)) >= 304) pack_number(n++);
    pack_array(n++, src, 64);
    rec::settle();
    CHECK(in_order(n), "past the ring's end the calls were not all made, in order: %zu made of %u", seen.size(), n);
    CHECK(!wrong_arrays, "past the ring's end a call saw arrays not its own");
    CHECK(guard_intact(), "a packet that did not fit before the ring's end was written past it");
    // (2) a full ring: the recorder slower than the producer
    slow_ns = 1000;
    const int64_t full_before = st.full;
    for (int k = 0; k < 550000; k++) pack_number(n++);
    rec::settle();
    slow_ns = 0;
    CHECK(st.full > full_before, "the ring never filled: the producer packed over packets not made yet?");
    CHECK(in_order(n), "with the ring full the calls were not all made, in order: %zu made of %u", seen.size(), n);
    CHECK(guard_intact(), "a packet was written past the ring's end");
    // (3) a call too big for a packet: made at once on this thread, after every call before it
    slow_ns = 50000;
    for (int k = 0; k < 100; k++) pack_number(n++);
    static uint32_t big[20000];
    size_t made_before = 0;
    bool big_here = false;
    {
        size_t* mb = &made_before;
        bool* bh = &big_here;
        rec::Pack p(sizeof big);
        const uint32_t* b = p.put(big, 20000);
        p.call([mb, bh, b] {
            *mb = seen.size();
            *bh = std::this_thread::get_id() == producer_id && b == big;
        });
    }
    slow_ns = 0;
    CHECK(big_here, "a call too big for a packet was not made at once on the producer's thread, its arrays its own");
    CHECK(made_before == n, "a call too big for a packet was made before the calls packed before it (%zu of %u made)",
          made_before, n);
    // (4) the A/B turns the next list off: the recorder settled first, then calls made at once
    slow_ns = 50000;
    for (int k = 0; k < 100; k++) pack_number(n++);
    ab_side = 0;
    CHECK(!recorder_list_opens(), "the recorder is on for a list the A/B turned off");
    CHECK(seen.size() == n, "the recorder was turned off with calls handed to it not made (%zu of %u)", seen.size(), n);
    slow_ns = 0;
    bool here = false;
    bool* h = &here;
    rec::Pack(0).call([h] { *h = std::this_thread::get_id() == producer_id; });
    CHECK(here, "with the recorder off a call was not made at once on the producer's thread");
    CHECK(asked == 2, "the host's A/B was asked %d times for two lists", asked);
    // (5) on again (the A/B's side 1)
    ab_side = 1;
    CHECK(recorder_list_opens(), "the recorder is off for a list the A/B turned on");
    for (int k = 0; k < 1000; k++) pack_number(n++);
    rec::settle();
    CHECK(in_order(n), "on again, the calls were not all made, in order: %zu made of %u", seen.size(), n);
    CHECK(!on_producer, "%d packed calls were made on the producer's thread", on_producer.load());
    if (!fails)
        printf("%u calls, %.1f MB through the ring, %lld waits for room, %lld wakes\n", n, (double)prod.w / 1048576.0,
               (long long)st.full, (long long)st.wakes);
    return fails ? 1 : 0;
}
"""

BROKEN = [
    ("arrays not copied", "rec", "        if (direct_) return src;\n        if (!src || !n) return nullptr;",
     "        return src;"),
    ("no marker at the ring's end", "reserve", "const size_t skip = at + need > kRingBytes ? kRingBytes - at : 0;",
     "const size_t skip = 0;"),
    ("a settle that does not wait", "settle",
     "for (unsigned i = 0; made.load(std::memory_order_acquire) != prod.w; i++) backoff(i);", ";"),
    ("the sleeping recorder not woken", "publish", "wake_by_address(reinterpret_cast<PVOID>(&handed));", ";"),
    ("turned off without settling", "opens", "if (!want && prod.on) rec::settle();", ";"),
    ("a big call made before those packed before it", "rec", "            settle();\n            prod.big++;",
     "            prod.big++;"),
    ("the switch read once a run", "opens",
     'bool want = (ab ? host->ab_value("RX_D3D12_RECORDER", env) != 0 : env) && !unusable;',
     'static const bool first = ab ? host->ab_value("RX_D3D12_RECORDER", env) != 0 : env;\n'
     '    bool want = first && !unusable;'),
    ("off unless set", "opens", 'env_int("RX_D3D12_RECORDER", 1) != 0', 'env_on("RX_D3D12_RECORDER")'),
]

MODES = ("main", "off", "unset")

DESCRIPTOR_WRITE = re.compile(r"->(Create(ConstantBuffer|ShaderResource|UnorderedAccess|RenderTarget|DepthStencil)View|"
                              r"CreateSampler|CopyDescriptors(Simple)?)\s*\(")


def in_order(text, marks, where):
    """Each mark in text after the one before it: the problems (one, at the first out of place)"""
    at = 0
    for i, m in enumerate(marks):
        found = text.find(m, at)
        if found < 0:
            return ["%s: %r not after %r" % (where, m, marks[i - 1] if i else "the start")]
        at = found + len(m)
    return []


def wiring():
    problems = []
    for path in sorted(D3D12.glob("*.cpp")):
        for k, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if DESCRIPTOR_WRITE.search(line.split("//")[0]):
                problems.append("%s:%d writes a descriptor itself, not through d3d_recorder.h's view_*: with the recorder on "
                                "it would overtake the writes and copies handed to it" % (path.name, k))
    device = DEVICE.read_text(encoding="utf-8")
    opened = block(device, "ID3D12GraphicsCommandList* cmd() {", where=DEVICE)
    problems += in_order(opened, ["bool rec = recorder_list_opens();", "rec::Pack(0).call([a, l] {", "a->Reset()",
                                  "l->Reset(a, nullptr)", "s->now = s->proxy;", "diag_list_opened(s->now);",
                                  "return s->now;"], "cmd()")
    flushed = block(device, "uint64_t cmd_flush() {", where=DEVICE)
    problems += in_order(flushed, ["draws_list_closing(s->now);", "if (s->now != s->list.get()) {",
                                   "const uint64_t v = ++dev.signaled;", "rec::Pack(0).call([l, v] {",
                                   "if (device_ok(l->Close(), ", "dev.queue->ExecuteCommandLists(1, lists);",
                                   "}\n                    device_ok(dev.queue->Signal(dev.fence.get(), v), ",
                                   "rec::publish();"], "cmd_flush()")
    direct = block(device, "ID3D12GraphicsCommandList* cmd_direct() {", where=DEVICE)
    problems += in_order(direct, ["rec::settle();", "return open_slot->list.get();"], "cmd_direct()")
    present = block(PRESENT.read_text(encoding="utf-8"), "void present(const nvn_tex* t, const int crop[4]) {", where=PRESENT)
    problems += in_order(present, ["const uint64_t gpu = cmd_flush();", "rec::settle();", "xell_submitted();",
                                   "xefg_present(", "swap->Present(sync, tear ? DXGI_PRESENT_ALLOW_TEARING : 0);"], "present()")
    find(TEMPORAL.read_text(encoding="utf-8"), "xess_execute(cmd_direct(), f)", where=TEMPORAL)
    source = SOURCE.read_text(encoding="utf-8")
    qi = block(source, "HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** out) override {", where=SOURCE)
    for level in ["", "1", "2", "3", "4", "5", "6"]:
        if "riid == __uuidof(ID3D12GraphicsCommandList%s)" % level not in qi:
            problems.append("the proxy does not answer QueryInterface for ID3D12GraphicsCommandList%s with itself" % level)
    for name in ["WriteBufferImmediate"]:   # (the replay's every frame: the mesh draws' headers)
        if 'at_once("%s");' % name in source:
            problems.append("the proxy makes %s at once, the recorder settled first: the replay waits for it" % name)
    made = subprocess.run([sys.executable, "-I", "-B", str(D3D12 / "recorder_proxy.py"), "--check"],
                          capture_output=True, text=True)
    if made.returncode == 3:   # (the D3D12 headers come with the build tools: CI has them, LONGSHOT_DIRECTX_HEADERS)
        print("SKIP the proxy's made part: " + made.stdout.strip())
    elif made.returncode:
        problems.append("the proxy's methods: " + (made.stdout + made.stderr).strip())
    return problems


def run(cxx, parts, tmp, name):
    """Build the program with these cuts and run each mode: (None when it does not build, else the failing modes; output)"""
    cpp = Path(tmp) / (name + ".cpp")
    cpp.write_text(re.sub(r"@(\w+)@", lambda m: parts[m.group(1)], PROGRAM), encoding="utf-8")
    exe = Path(tmp) / (name + (".exe" if sys.platform == "win32" else ""))
    cmd = [cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable",
           str(cpp), "-o", str(exe), "-pthread"]
    if sys.platform == "win32":
        cmd.insert(1, "-static")
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode:
        return None, built.stdout + built.stderr
    failed, out = [], ""
    for mode in MODES:
        env = dict(__import__("os").environ)
        env.pop("RX_D3D12_RECORDER", None)
        if mode != "unset":
            env["RX_D3D12_RECORDER"] = "0" if mode == "off" else "1"
        try:
            r = subprocess.run([str(exe), mode], capture_output=True, text=True, env=env, timeout=60)
            out += r.stdout + r.stderr
            if r.returncode:
                failed.append(mode)
        except subprocess.TimeoutExpired:
            out += "%s: no end in 60 s\n" % mode
            failed.append(mode)
    return failed, out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cxx", default="g++")
    args = parser.parse_args()
    header = HEADER.read_text(encoding="utf-8")
    source = SOURCE.read_text(encoding="utf-8")
    parts = {
        "rec": between(header, "constexpr size_t kRingBytes", "}  // namespace d3d::rec", where=HEADER),
        "side": between(source, "// (the recorder's side, and what both read)", "/// (replay_mu) The ring and the thread",
                        where=SOURCE),
        "start": block(source, "bool start() {", where=SOURCE),
        "publish": block(source, "void rec::publish() {", where=SOURCE),
        "settle": block(source, "void rec::settle() {", where=SOURCE),
        "reserve": block(source, "uint8_t* rec::reserve_slow(size_t need) {", where=SOURCE),
        "opens": block(source, "bool recorder_list_opens() {", where=SOURCE),
    }
    problems = wiring()
    with tempfile.TemporaryDirectory(prefix="d3d12-recorder-") as tmp:
        failed, out = run(args.cxx, parts, tmp, "recorder")
        print(out.strip())
        if failed is None:
            problems.append("the program does not build")
        elif failed:
            problems.append("the program fails in modes " + ", ".join(failed))
        for i, (what, part, old, new) in enumerate(BROKEN):
            if parts[part].count(old) != 1:
                problems.append("the broken variant %r no longer applies: update the test" % what)
                continue
            bfailed, bout = run(args.cxx, dict(parts, **{part: parts[part].replace(old, new)}), tmp, "broken%d" % i)
            if bfailed is None:
                problems.append("the broken variant %r does not build: update the test\n%s" % (what, bout))
            elif not bfailed:
                problems.append("a broken variant passes: " + what)
    for p in problems:
        print("FAIL: " + p)
    if not problems:
        print("ok: with RX_D3D12_RECORDER on (unless =0) the replay's calls are made on the recorder's thread in the order "
              "packed, their arrays copied, round the ring and through a full one, a big call at once after those before it, "
              "the recorder settled when the A/B turns it off; every descriptor write goes through it, the list's value "
              "signaled whether it closed or not, the present and XeSS settle it; %d broken variants fail" % len(BROKEN))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
