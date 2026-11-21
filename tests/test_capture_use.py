"""What the captures' copies are for (gpu/vk/vk_memory.cpp: cap_slot_read, cap_slot_unread, cap_skip_check, cap_buf_retire)
and RX_VK_CAPTURE_SKIP's choice (capture_leaves_out), against a model; and copy_part passing over the pages it leaves out.

The counts and the per-page tables are cut out of the source and driven through random captures as take_capture and the
readers drive them: each capture's copied pages replace the copies of the same pages before them, readers (mirror syncs,
new mirrors, the replay's reads as submitted, the texture shadow) take some of the current copies, and the oldest buffers
are let go past 24. Checked against a model of the same run: every copy ends counted once, read first by one reader, replaced
unread or let go unread, by its kind; each page's run of unread copies; which pages a capture with RX_VK_CAPTURE_SKIP=n
leaves out (never a late page or the texture storage's, every 32nd capture of a page copied); and a reader that finds no
copy of a page the last capture left out is counted. copy_part (cut out too) given a list with the left-out pages past the
guest's end copies every other page, in its slot, and marks the left-out ones not copied.

python -I -B tests/test_capture_use.py --cxx <compiler>
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))   # (tests/srccut.py: python -I leaves this folder off the path)
import srccut   # noqa: E402

FIXTURE = r"""
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <random>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
typedef struct VkBuffer_T* VkBuffer;
typedef struct VmaAllocation_T* VmaAllocation;
typedef size_t SIZE_T;
#define VK_NULL_HANDLE nullptr
constexpr uint64_t kPageShift = 12;
static void logf(const char*, ...) {}
static bool env_on(const char*) { return false; }
static int64_t freed = 0;
static void cap_buf_free(VkBuffer, VmaAllocation, void*, uint64_t) { freed++; }
@CHUNK@
@CAPBUF@
@USE@
@RETIRE@
// (copy_part, as the capture runs it: guest memory and its copies)
static std::vector<uint8_t> guest(4096 * 512);
struct Host { void* guest_base() { return guest.data(); } uint64_t guest_size() { return guest.size(); } } host_obj, *host = &host_obj;
static bool guarded_copy(void* d, const void* s, size_t n) { std::memcpy(d, s, n); return true; }
static void copy_fence() {}
static void* (*const capture_copy)(void*, const void*, size_t) = std::memcpy;
@COPYPAIR@
@COPYPART@
@PARTFN@
int main() {
    std::mt19937_64 rng(4242);
    // ---- the counts and the tables, against a model ----
    struct Model { int64_t read[4][4]{}, replaced[4]{}, retired[4]{}, missed = 0; std::map<uint32_t, int> run; } m;
    std::map<uint32_t, CapEntry> table;   // (take_capture's cap_entry_set: page -> its newest copy)
    struct Slot { uint32_t page; uint8_t kind; bool copied, ended; };
    std::map<uint32_t, std::vector<Slot>> slots;   // (by generation)
    std::map<uint32_t, uint8_t> left;               // (the last capture left the page out)
    uint32_t gen = 0, serial = 0;
    const uint8_t after = 3;
    int64_t copies = 0, left_out = 0;
    for (int take = 0; take < 4000; take++) {
        serial++;
        // (a capture: 1-60 pages of 400, a kind each; some late; the ones RX_VK_CAPTURE_SKIP leaves out)
        const int n = 1 + (int)(rng() % 60);
        std::vector<uint32_t> pages;
        for (int i = 0; i < n; i++) pages.push_back((uint32_t)(rng() % 400) + 1000);
        std::sort(pages.begin(), pages.end());
        pages.erase(std::unique(pages.begin(), pages.end()), pages.end());
        CapBuf b{0, nullptr, nullptr, 4096, nullptr};
        b.st.assign(pages.size(), 0), b.pages = pages;
        std::vector<Slot> mine;
        for (size_t i = 0; i < pages.size(); i++) {
            const uint32_t p = pages[i];
            const uint8_t kind = (uint8_t)(p % 7 == 0 ? kCapTexture : p % 5 == 0 ? kCapPool : p % 11 == 0 ? kCapOther : kCapMirror);
            const bool late = rng() % 23 == 0;
            const uint8_t st = (uint8_t)(kind | (kind == kCapTexture ? kCapInTex : 0));
            const bool want = after && !late && kind != kCapTexture && (serial + p) % 32 != 0 && m.run[p] >= after;
            const bool skip = capture_leaves_out(st, late, serial, p, after);
            CHECK(skip == want);
            cap_byte_set(cap_left_out, p, skip ? 1 : 0);
            left[p] = skip;
            const bool copied = !skip && rng() % 41 != 0;   // (a copy that failed: not copied either)
            b.st[i] = (uint8_t)(st | (copied ? kCapCopied : 0));
            mine.push_back({p, kind, copied, false});
            left_out += skip, copies += copied;
        }
        // (take_capture: the copies these replace, if nothing read them; then the table)
        gen++;
        for (size_t i = 0; i < pages.size(); i++) {
            if (!mine[i].copied) continue;
            const auto old = table.find(pages[i]);
            if (old != table.end()) {
                if (const auto ob = cap_bufs.find(old->second.gen); ob != cap_bufs.end()) {
                    cap_slot_unread(ob->second, old->second.slot, pages[i], true);
                    Slot& s = slots[old->second.gen][old->second.slot];
                    if (!s.ended) s.ended = true, m.replaced[s.kind]++, m.run[s.page] = std::min(m.run[s.page] + 1, 255);
                }
            }
        }
        cap_bytes += cap_bufs.emplace(gen, std::move(b)).first->second.size;
        slots[gen] = mine;
        for (size_t i = 0; i < pages.size(); i++) {
            if (mine[i].copied) table[pages[i]] = CapEntry{gen, (uint32_t)i};
            else table.erase(pages[i]);   // (stamped: an older copy no longer holds)
        }
        // (readers: some pages, each by one of the four; a page with no current copy is read from guest memory)
        const int reads = (int)(rng() % 30);
        for (int r = 0; r < reads; r++) {
            const uint32_t p = (uint32_t)(rng() % 400) + 1000;
            const int by = (int)(rng() % 4);
            const auto e = table.find(p);
            if (e == table.end() || !cap_bufs.count(e->second.gen)) {
                cap_skip_check(p);
                if (left.count(p) && left[p]) m.missed++, m.run[p] = 0;
                continue;
            }
            cap_slot_read(cap_bufs.at(e->second.gen), e->second.slot, p, by);
            Slot& s = slots[e->second.gen][e->second.slot];
            if (!s.ended) s.ended = true, m.read[by][s.kind]++, m.run[p] = 0;
        }
        while (cap_bufs.size() > 24) {   // (the oldest let go: their copies nothing read)
            const auto oldest = cap_bufs.begin();
            for (Slot& s : slots[oldest->first])
                if (s.copied && !s.ended) s.ended = true, m.retired[s.kind]++, m.run[s.page] = std::min(m.run[s.page] + 1, 255);
            for (auto t = table.begin(); t != table.end();) t = t->second.gen == oldest->first ? table.erase(t) : std::next(t);
            slots.erase(oldest->first);
            cap_buf_retire(oldest);
        }
        for (const auto& [p, run] : m.run) CHECK(cap_byte_get(cap_unread, p) == (uint8_t)run);
    }
    while (!cap_bufs.empty()) {
        const auto oldest = cap_bufs.begin();
        for (Slot& s : slots[oldest->first])
            if (s.copied && !s.ended) s.ended = true, m.retired[s.kind]++;
        cap_buf_retire(oldest);
    }
    int64_t ended = 0;
    for (int k = 0; k < 4; k++) {
        for (int by = 0; by < 4; by++) {
            CHECK(st_cap_read[by][k] == m.read[by][k]);
            ended += m.read[by][k];
        }
        CHECK(st_cap_replaced[k] == m.replaced[k] && st_cap_retired[k] == m.retired[k]);
        ended += m.replaced[k] + m.retired[k];
    }
    CHECK(ended == copies && st_cap_skip_missed == m.missed && cap_bytes == 0);
    std::printf("PASS %lld copies, each counted once: %lld read, %lld replaced unread, %lld let go unread; %lld left out, "
                "%lld reads of a left-out page\n", (long long)copies,
                (long long)(copies - m.replaced[0] - m.replaced[1] - m.replaced[2] - m.replaced[3] - m.retired[0] - m.retired[1] -
                            m.retired[2] - m.retired[3]),
                (long long)(m.replaced[0] + m.replaced[1] + m.replaced[2] + m.replaced[3]),
                (long long)(m.retired[0] + m.retired[1] + m.retired[2] + m.retired[3]), (long long)left_out, (long long)m.missed);

    // ---- copy_part with the left-out pages past the guest's end ----
    for (size_t i = 0; i < guest.size(); i++) guest[i] = (uint8_t)(i * 131 + (i >> 12));
    for (int round = 0; round < 300; round++) {
        std::vector<uint32_t> pages;
        for (uint32_t p = (uint32_t)(rng() % 8); p < 500 && pages.size() < 120; p += 1 + (uint32_t)(rng() % 3 == 0 ? rng() % 9 : 0))
            pages.push_back(p);
        std::vector<uint32_t> list = pages;
        for (auto& p : list) if (rng() % 4 == 0) p = UINT32_MAX;
        std::vector<uint8_t> out(list.size() * 4096, 0xA5), ok(list.size(), 0);
        CopyPart w{list.data(), 0, (int64_t)list.size(), out.data(), ok.data()};
        copy_part(w);
        for (size_t i = 0; i < list.size(); i++) {
            if (list[i] == UINT32_MAX) {
                CHECK(!ok[i]);
                for (size_t b = 0; b < 4096; b++) CHECK(out[i * 4096 + b] == 0xA5);
            } else {
                CHECK(ok[i] && !std::memcmp(out.data() + i * 4096, guest.data() + (uint64_t)list[i] * 4096, 4096));
            }
        }
    }
    std::printf("PASS copy_part: the pages left out not copied, every other one in its slot\n");
    return 0;
}
"""


def block(text, marker, tail=""):
    """srccut's cut from marker, and the text after it up to tail (a struct's ;)"""
    cut = srccut.block(text, marker)
    return cut + text[text.index(cut) + len(cut):].split(tail, 1)[0] + tail if tail else cut


def default_cxx():
    """The C++ compiler with no --cxx: CXX, then the configured llvm-mingw (LONGSHOT_MINGW), then clang++, g++ or c++"""
    if os.environ.get("CXX"):
        return os.environ["CXX"]
    mingw = os.environ.get("LONGSHOT_MINGW")
    for name in ("clang++.exe", "clang++"):
        if mingw and os.path.isfile(os.path.join(mingw, "bin", name)):
            return os.path.join(mingw, "bin", name)
    return next(filter(None, map(shutil.which, ("clang++", "g++", "c++"))), "c++")


SWITCH_MAIN = r"""
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include "gpu/vk/compat/longshot_env.h"
static void logf(const char*, ...) {}
@STUBS@
@FN@
int main(int, char** argv) {
    const long long first = (long long)(@CALL@);
#ifdef _WIN32
    _putenv_s(argv[1], argv[2]);
#else
    setenv(argv[1], argv[2], 1);
#endif
    const long long again = (long long)(@CALL@);   // (read once: the variable changed after the first read changes nothing)
    std::printf("%lld %lld\n", first, again);
    return 0;
}
"""
KILL_ON = ((None, 1), ("0", 0), ("1", 1), ("2", 1), ("off", 0))      # (unset: on; 0 or off: off; any other value: on)
ATTEMPT_OFF = ((None, 0), ("0", 0), ("1", 1), ("2", 1), ("off", 0))   # (unset: off)


def check_switch_read(cxx, source, marker, call, name, cases, stubs=""):
    """The switch as the source reads it (cut with srccut), each case in a fresh process with the variable unset or set in
    the child's environment, twice (a repeat); the variable flipped after the first read must not change the answer"""
    root = Path(__file__).resolve().parents[1]
    fn = srccut.block((root / source).read_text(encoding="utf-8"), marker)
    with tempfile.TemporaryDirectory(prefix="switch-") as tmp:
        cpp, exe = Path(tmp) / "switch.cpp", Path(tmp) / "switch.exe"
        cpp.write_text(SWITCH_MAIN.replace("@STUBS@", stubs).replace("@FN@", fn).replace("@CALL@", call), encoding="utf-8")
        subprocess.run([cxx, "-std=c++20", "-I", str(root), str(cpp), "-o", str(exe)], check=True)
        for value, want in cases:
            env = {k: v for k, v in os.environ.items() if k.upper() != name}
            if value is not None:
                env[name] = value
            for _ in range(2):
                out = subprocess.run([str(exe), name, "0" if want else "1"], env=env, capture_output=True, text=True,
                                     check=True).stdout.split()
                if out != [str(want), str(want)]:
                    raise SystemExit("%s=%r: read %s, want %d at both reads (fresh process, read once)" % (name, value, out, want))
    print("PASS: %s read once: %s" % (name, ", ".join("unset" if v is None else v for v, _ in cases)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=None)
    args = parser.parse_args()
    args.cxx = args.cxx or default_cxx()
    check_switch_read(args.cxx, "gpu/vk/vk_memory.cpp", "uint8_t capture_skip_after() {", "capture_skip_after()", "RX_VK_CAPTURE_SKIP", ((None, 0), ("0", 0), ("4", 4), ("abc", 0), ("-1", 0), ("999", 255), ("99999999999999999999", 255)))
    skip = srccut.block((ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8"), "uint8_t capture_skip_after() {")
    check_switch_read(args.cxx, "gpu/vk/vk_memory.cpp", "bool capture_use_on() {", "capture_use_on()", "RX_VK_CAPTURE_USE", ATTEMPT_OFF, skip)
    mem = (ROOT / "gpu/vk/vk_memory.cpp").read_text(encoding="utf-8")
    use = mem[mem.index("enum : uint8_t { kCapMirror, kCapTexture, kCapPool, kCapOther };"):
              mem.index("// (retired buffers, for the next captures")]
    chunk = "\n".join(mem[mem.index(m):mem.index("\n", mem.index(m))] for m in ("struct CapEntry {", "constexpr uint64_t kCapChunkPages"))
    capbuf = block(mem, "struct CapBuf {", ";") + "\nstd::map<uint64_t, CapBuf> cap_bufs;\nuint64_t cap_bytes = 0;\n"
    retire = block(mem, "void cap_buf_retire(std::map<uint64_t, CapBuf>::iterator it) {")
    if "cap_slot_unread(it->second, s, it->second.pages[s], false);" not in retire:
        raise SystemExit("vk_memory.cpp: cap_buf_retire no longer counts the copies nothing read")
    # (the capture and take sides as the model drives them)
    make = block(mem, "std::unique_ptr<Capture> capture_make() {")
    for needle in ("const bool skip = capture_leaves_out(c->st[(size_t)i], late, serial, pages[i], after);",
                   "cap_byte_set(cap_left_out, pages[i], skip ? 1 : 0);", "if (skip) keep[(size_t)i] = UINT32_MAX, left_out++;",
                   "copy_pages(copy_list, n,", "const uint32_t* copy_list = pages;"):
        if needle not in make:
            raise SystemExit("vk_memory.cpp capture_make no longer has: " + needle)
    take = block(mem, "bool take_capture(")
    for needle in ("cap_slot_unread(ob->second, old.slot, c->copied[i], true);", "b.st.swap(c->st), b.pages = c->pages;",
                   "st_cap_read[kByTexture][c->st[c->slots[i]] & 3]++;"):
        if needle not in take:
            raise SystemExit("vk_memory.cpp take_capture no longer has: " + needle)
    if take.index("cap_slot_unread(ob->second") > take.index("cap_entry_set(c->copied[i], CapEntry{g, c->slots[i]});"):
        raise SystemExit("vk_memory.cpp take_capture: the copies replaced are counted after the table moved on")
    for fn, needle in (("void mirror_sync(Pool& p) {", "cap_slot_read(b->second, e.slot, page, kByMirrorSync);"),
                       ("void mirror_sync(Pool& p) {", "cap_skip_check(page);"),
                       ("void cap_pages_over(Pool& p, uint64_t lo, uint64_t hi, std::map<VkBuffer, std::vector<VkBufferCopy>>& over) {",
                        "cap_slot_read(b->second, e.slot, page, kByNewMirror);"),
                       ("int64_t submitted_read_locked(uint64_t guest, void* dst, uint64_t n) {",
                        "cap_slot_read(b->second, e.slot, page, kByCpuRead);"),
                       ("int64_t submitted_read_locked(uint64_t guest, void* dst, uint64_t n) {",
                        "if (capture_skip_after()) cap_skip_check(page);")):
        if needle not in block(mem, fn):
            raise SystemExit("vk_memory.cpp %s no longer has: %s" % (fn, needle))
    pair = mem[mem.index("struct CopyPair {"):mem.index("\n", mem.index("struct CopyPair {"))]
    fixture = (FIXTURE.replace("@CHUNK@", chunk).replace("@CAPBUF@", capbuf).replace("@USE@", use).replace("@RETIRE@", retire)
               .replace("@COPYPAIR@", pair).replace("@COPYPART@", block(mem, "struct CopyPart {", ";"))
               .replace("@PARTFN@", block(mem, "void copy_part(const CopyPart& w)")))
    with tempfile.TemporaryDirectory(prefix="capture-use-") as tmp:
        src = Path(tmp) / "use.cpp"
        src.write_text(fixture, encoding="utf-8")
        exe = Path(tmp) / "use"
        subprocess.run([args.cxx, "-std=c++20", "-O1", "-Wall", str(src), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    main()
