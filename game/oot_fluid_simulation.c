/* The Graphics toggle stops the game's native fluid manager at a frame boundary. Hiding the mist is separate. */
#include "game_host.h"
#include "game.h"
#include "oot_fluid_simulation.h"
#include <stdbool.h>
#include <string.h>

static const uint64_t effect_root_address = 0x84e5e258;
static const uint64_t effects_offset = 0x1e8;
static const uint64_t manager_offset = 0xb68;
static const uint64_t manager_vtable = 0x84baa238;
static const uint64_t enabled_offset = 0x30;
static bool resume_requested;

static bool read_guest(uint64_t address, void *value, size_t size) {
    const void *p = hos_guest_range(address, size);
    if (!p || !hos_mem_mapped(address, size)) return false;
#ifdef _WIN32
    SIZE_T got = 0;
    return ReadProcessMemory(GetCurrentProcess(), p, value, size, &got) && got == size;
#else
    memcpy(value, p, size);
    return true;
#endif
}

static bool read_pointer(uint64_t address, uint64_t *value) {
    return read_guest(address, value, sizeof *value) && *value && hos_guest_range(*value, sizeof *value);
}

static bool write_enabled(uint64_t address, uint8_t value) {
    void *p = hos_guest_range(address, sizeof value);
    if (!p || !hos_mem_mapped(address, sizeof value)) return false;
#ifdef _WIN32
    SIZE_T wrote = 0;
    if (!WriteProcessMemory(GetCurrentProcess(), p, &value, sizeof value, &wrote) || wrote != sizeof value) return false;
    HOS_WRITTEN(p, sizeof value);
#else
    hos_guest_copy(address, &value, sizeof value);
#endif
    return true;
}

static void update_fluid_simulation(void *user, uint64_t frame) {
    (void)user;
    (void)frame;
    const bool stop = rx_option(HOS_OPT_FLUID_SIMULATION_OFF, 0) != 0;
    if (!stop && !resume_requested) return;

    uint64_t root, effects, manager, type;
    if (!read_pointer(effect_root_address, &root) || !read_pointer(root + effects_offset, &effects) ||
        !read_pointer(effects + manager_offset, &manager) || !read_guest(manager, &type, sizeof type) ||
        type != manager_vtable) return;

    const uint64_t address = manager + enabled_offset;
    uint8_t enabled;
    if (!read_guest(address, &enabled, sizeof enabled)) return;
    if (stop) {
        /* An already-stopped manager still needs a matching resume when the player clears the toggle. */
        resume_requested = true;
        if (enabled) write_enabled(address, 0);
    } else if (enabled || write_enabled(address, 1)) {
        resume_requested = false;
    }
}

void oot_fluid_simulation_init(void) {
    game_phase_add(GAME_PHASE_ACQUIRE, 30, update_fluid_simulation, NULL);
}
