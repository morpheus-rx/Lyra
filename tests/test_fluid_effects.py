"""Run the fluid simulation's acquire callback against fake guest memory and the saved toggle's option."""
import argparse
import subprocess
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cc", "{cc}"]
ROOT = Path(__file__).resolve().parents[1]

HOST = r'''
#include <stddef.h>
#include <stdint.h>
#ifdef _WIN32
#include <windows.h>
#endif
void *hos_guest_range(uint64_t address, uint64_t size);
int hos_mem_mapped(uint64_t address, uint64_t size);
int rx_option(int id, int otherwise);
void hos_guest_copy(uint64_t address, const void *value, uint64_t size);
void mark_written(const void *p, size_t size);
#define HOS_WRITTEN(p, n) mark_written(p, n)
'''

SOURCE = r'''
#include "game.h"
#include "game_host.h"
#include "oot_fluid_simulation.h"
#include <assert.h>
#include <string.h>

enum { ROOT = 0x1000, EFFECTS = 0x2000, MANAGER = 0x3000, REPLACEMENT = 0x4000, ENABLED = 0x30 };
static unsigned char guest[0x5000];
static uint64_t effect_root = ROOT;
static int stop, map_checks, writes, fail_next_write, checked_enabled;
static GamePhaseFn update;

int game_phase_add(GamePhase phase, int order, GamePhaseFn fn, void *user) {
    assert(phase == GAME_PHASE_ACQUIRE && order >= 0 && user == NULL && !update);
    update = fn;
    return 1;
}

void *hos_guest_range(uint64_t address, uint64_t size) {
    if (address == 0x84e5e258 && size == sizeof effect_root) return &effect_root;
    return address < sizeof guest && size <= sizeof guest - address ? guest + address : NULL;
}

int hos_mem_mapped(uint64_t address, uint64_t size) {
    ++map_checks;
    if (fail_next_write && size == 1 && checked_enabled++) {
        fail_next_write = 0;
        return 0;
    }
    return hos_guest_range(address, size) != NULL;
}

int rx_option(int id, int otherwise) {
    assert(id == HOS_OPT_FLUID_SIMULATION_OFF && otherwise == 0);
    return stop;
}

void mark_written(const void *p, size_t size) {
    assert(size == 1 && (p == guest + MANAGER + ENABLED || p == guest + REPLACEMENT + ENABLED));
    ++writes;
}

void hos_guest_copy(uint64_t address, const void *value, uint64_t size) {
    void *p = hos_guest_range(address, size);
    memcpy(p, value, (size_t)size);
    mark_written(p, (size_t)size);
}

static void put_pointer(unsigned offset, uint64_t pointer) {
    memcpy(guest + offset, &pointer, sizeof pointer);
}

int main(void) {
    put_pointer(ROOT + 0x1e8, EFFECTS);
    put_pointer(EFFECTS + 0xb68, MANAGER);
    put_pointer(MANAGER, 0x84baa238);
    guest[MANAGER + ENABLED] = 1;
    oot_fluid_simulation_init();
    assert(update);

    update(NULL, 0);
    assert(map_checks == 0 && writes == 0);
    stop = 1;
    update(NULL, 1);
    assert(guest[MANAGER + ENABLED] == 0 && writes == 1);
    stop = 0;
    update(NULL, 2);
    assert(guest[MANAGER + ENABLED] == 1 && writes == 2);

    /* An initially disabled manager still records the stop. A load can replace it before the resume. */
    guest[MANAGER + ENABLED] = 0;
    stop = 1;
    update(NULL, 3);
    assert(writes == 2);
    put_pointer(EFFECTS + 0xb68, REPLACEMENT);
    stop = 0;
    update(NULL, 4);
    assert(writes == 2);  /* wrong vtable */
    put_pointer(REPLACEMENT, 0x84baa238);
    fail_next_write = 1;
    update(NULL, 5);
    assert(!fail_next_write && guest[REPLACEMENT + ENABLED] == 0 && writes == 2);
    update(NULL, 6);
    assert(guest[REPLACEMENT + ENABLED] == 1 && writes == 3);
    guest[REPLACEMENT + ENABLED] = 0;
    update(NULL, 7);
    assert(guest[REPLACEMENT + ENABLED] == 0 && writes == 3);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc", default="gcc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="fluid-effects-") as tmp:
        root = Path(tmp)
        (root / "game_host.h").write_text(HOST, encoding="utf-8")
        source = root / "test.c"
        source.write_text(SOURCE, encoding="utf-8")
        binary = root / "test.exe"
        game = ROOT / "game"
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I" + str(root), "-I" + str(game),
                        str(source), str(game / "oot_fluid_simulation.c"), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)
    print("PASS: fluid manager stops and resumes across acquire callbacks, including replacements and failed writes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
