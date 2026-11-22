/* (longshot) Custom gyro aiming (the Motion page's Motion style row on Custom; host/gyro_aim.h has the maths).

   The pad thread (host/pad_sdl.c motion_poll, every 4 ms) feeds each reading: the gyroscope's rates with the filter's
   learned bias taken off, the filter's orientation, and whether a finger rests on the touchpad. The turn they make in the
   chosen space is gathered here in degrees. The camera input update (f_8039c300, nx2/oot_patches.py patch_gyro_aim) calls
   hos_gyro_aim_camera at its first store of the processed stick (s1 x, s0 y, to +0x538 and +0x53c of the camera input
   object in x20): the gathered turn goes into the stick there, so it passes through the game's own inversion, idle test,
   camera speed and the aiming that turns Link with the stick, as the right stick's own part does. A processed stick of 1
   turns the camera 1 degree up, or 1.78 degrees sideways, each 60 Hz frame, times the frames the engine steps (its global
   step, 60 / its rate, or the frame's own time above a 60 cap) and times the Camera speed row (hos_camera_scale): the turn is
   divided by both, so a degree of the controller turns the same angle at every frame rate and camera speed.

   Gyro active "Always" (the default): the gyro turns the camera all the time, and the game never gets the motion. "When the
   game allows": only while the game aims with an item (host/gyro_aim.h gyro_aim_aiming: the hookshot's camera bit, Link's
   bow, slingshot, hookshot or boomerang, the fishing rod's cast aim). Then the game's six-axis sensor reads the pad at rest
   (host/nn_hid.c, hos_gyro_aim_owns_sensor), so its own motion aiming does not add a second turn; outside an aim it reads
   the real motion, so an aim this gate does not know still has the game's own. The turn is degrees of controller times the
   Horizontal and Vertical sensitivity rows (2.0 by default).

   The second hook, hos_gyro_aim_activity, is at the update's last store of its flags (+0x530): bit 4 says the processed
   stick stayed under the game's 10% idle threshold, which a slow turn of the controller does; an update the gyro moved in
   is not idle. */
#include "hos.h"
#include "gyro_aim.h"
#include "../gpu/vk/vk_api.h"
#include <math.h>
#include <stdint.h>
#include <string.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

int rx_option(int id, int otherwise);
int hos_mem_region(uint64_t addr, uint64_t size);   /* host/hos_mem.c: 0 outside the game's mapped memory */
extern volatile float hos_camera_scale;             /* host/nn_vi.c: the Camera speed row */

/* the game's addresses (build e0f3ccfa; main is at 0x80020000) */
#define OOT_ACTOR_MGR 0x84c9e0d0ull      /* main+0x4c7e0d0: the actor manager's slot; +0x470 names the controlled Link */
#define OOT_LINK_CLASS 0x84b6dfc0ull     /* main+0x4b4dfc0: Link's actor class */
#define OOT_GLOBAL_STEP 0x84d61fc8ull    /* f_83b6ea90's store: the frames the engine steps, a float */
#define OOT_LINK_ITEM 0xf84
#define OOT_LINK_FISHING 0xe58
#define OOT_CAM_SETTINGS 0x218
#define OOT_CAM_RESET_TIMER 0x5e0        /* 60 Hz frames left of the pause after a camera reset (the right stick's click) */
#define OOT_CAM_IDLE 0x10u               /* +0x530 flags: the processed stick under the game's idle threshold */
#define DEG_PER_STICK_X 1.78             /* a processed stick of 1, degrees sideways a frame (1 up) */
#define STALE_NS 100000000LL             /* no camera update this long (a menu, a load): what was gathered is dropped */

static SRWLOCK lock = SRWLOCK_INIT;
static double pending[2];      /* degrees: right, up (before the sensitivity) */
static GyroAimLaser laser;
static int64_t last_take_ns, aiming_ns;
static volatile LONG aiming_now, moved;   /* (moved: this update's stick has the gyro's turn, for hos_gyro_aim_activity) */

int hos_gyro_aim_on(void) { return rx_option(HOS_OPT_GYRO, 1) && rx_option(HOS_OPT_GYRO_AIM, 0) == 1; }
static int scope_always(void) { return rx_option(HOS_OPT_GYRO_AIM_SCOPE, 0) != 1; }   /* (Gyro active: 0 always, 1 when the game allows) */

/* one reading (host/pad_sdl.c): rates in turns a second with the bias off, the world's up seen from the pad (the third
   column of the real filter's orientation, hos_motion_direction), the touchpad, seconds since the last reading (0 for the
   first) */
void hos_gyro_aim_feed(const float rate_tps[3], const float up_f[3], int touched, double dt) {
    if (!hos_gyro_aim_on()) return;
    double w[3], up[3], add[2];
    for (int i = 0; i < 3; i++) w[i] = rate_tps[i] * 6.283185307179586, up[i] = up_f[i];
    if (!(dt > 0) || dt > 0.05) dt = 0;   /* (the first reading, or a gap: nothing turns across it) */
    int space = rx_option(HOS_OPT_GYRO_AIM_SPACE, 0);
    if (space < 0 || space >= GYRO_AIM_SPACES) space = GYRO_AIM_PLAYER;
    const double deadzone = rx_option(HOS_OPT_GYRO_AIM_DEADZONE, 0) / 10.0, tighten = rx_option(HOS_OPT_GYRO_AIM_TIGHTEN, 15) / 10.0;
    const int hold = touched && rx_option(HOS_OPT_GYRO_AIM_TOUCH, 1);
    AcquireSRWLockExclusive(&lock);
    gyro_aim_step(space, w, up, dt, deadzone, tighten, hold, &laser, add);
    if (last_take_ns && hos_now_ns() - last_take_ns > STALE_NS) pending[0] = pending[1] = 0;
    else pending[0] += add[0], pending[1] += add[1];
    ReleaseSRWLockExclusive(&lock);
}

/* 1 while the custom gyro has the motion: the game's six-axis sensor reads the pad at rest (host/nn_hid.c) */
int hos_gyro_aim_owns_sensor(void) {
    if (!hos_gyro_aim_on()) return 0;
    if (scope_always()) return 1;
    return __atomic_load_n(&aiming_now, __ATOMIC_RELAXED) && hos_now_ns() - __atomic_load_n(&aiming_ns, __ATOMIC_RELAXED) <= STALE_NS;
}

static uint64_t guest_u64(uint64_t a) { return a && hos_mem_region(a, 8) ? G64(a) : 0; }
static uint32_t guest_u32(uint64_t a) { return a && hos_mem_region(a, 4) ? G32(a) : 0; }

/* the controlled Link: [[[[[main+0x4c7e0d0]] +0x470] +0x18] +0x270] +0x358, his class checked; 0 when a step is missing */
static uint64_t controlled_link(void) {
    uint64_t p = guest_u64(g_module_base + OOT_ACTOR_MGR);
    static const uint64_t steps[] = {0, 0x470, 0x18, 0x270, 0x358};
    for (size_t i = 0; i < sizeof steps / sizeof *steps && p; i++) p = guest_u64(p + steps[i]);
    return p && guest_u64(p) == g_module_base + OOT_LINK_CLASS ? p : 0;
}

static int game_aiming(uint64_t object) {
    const uint64_t link = controlled_link();
    const int item = (int)guest_u32(link ? link + OOT_LINK_ITEM : 0);
    const int aiming = gyro_aim_aiming(guest_u64(object + OOT_CAM_SETTINGS), item, guest_u32(link ? link + OOT_LINK_FISHING : 0));
    static int last = -1;
    if (aiming != last) {
        last = aiming;
        hos_log("gyro: %s (Link's item in use %d)", aiming ? "the game aims: the custom gyro turns the camera" : "no aim", item);
    }
    return aiming;
}

static float vget(const Ctx *c, int r) { float f; memcpy(&f, &c->vreg[r][0], 4); return f; }
static void vput(Ctx *c, int r, float f) { uint32_t b; memcpy(&b, &f, 4); c->vreg[r][0] = b, c->vreg[r][1] = 0; }

void hos_gyro_aim_camera(Ctx *c) {
    __atomic_store_n(&moved, 0, __ATOMIC_RELAXED);
    if (!hos_gyro_aim_on()) return;
    const uint64_t object = c->x[20];
    const int64_t now = hos_now_ns();
    const int allowed = scope_always() || game_aiming(object);
    __atomic_store_n(&aiming_now, allowed, __ATOMIC_RELAXED);
    __atomic_store_n(&aiming_ns, now, __ATOMIC_RELAXED);
    double deg[2];
    AcquireSRWLockExclusive(&lock);
    const int fresh = last_take_ns && now - last_take_ns <= STALE_NS;
    last_take_ns = now;
    deg[0] = fresh ? pending[0] : 0, deg[1] = fresh ? pending[1] : 0;
    pending[0] = pending[1] = 0;
    ReleaseSRWLockExclusive(&lock);
    if (!allowed || (deg[0] == 0 && deg[1] == 0)) return;
    float timer = 0;
    if (hos_mem_region(object + OOT_CAM_RESET_TIMER, 4)) memcpy(&timer, GP(object + OOT_CAM_RESET_TIMER), 4);
    if ((c->x[21] & 1) || timer > 0) return;   /* (the camera takes no input now) */
    float step = 1;
    if (hos_mem_region(g_module_base + OOT_GLOBAL_STEP, 4)) memcpy(&step, GP(g_module_base + OOT_GLOBAL_STEP), 4);
    const double per = (isfinite(step) && step > 0 && step < 16 ? step : 1) * (hos_camera_scale > 0 ? hos_camera_scale : 1);
    const double sens[2] = {rx_option(HOS_OPT_GYRO_AIM_SENS_X, 20) / 10.0, rx_option(HOS_OPT_GYRO_AIM_SENS_Y, 20) / 10.0};
    vput(c, 1, vget(c, 1) + (float)(deg[0] * sens[0] / DEG_PER_STICK_X / per));
    vput(c, 0, vget(c, 0) + (float)(deg[1] * sens[1] / per));
    __atomic_store_n(&moved, 1, __ATOMIC_RELAXED);
}

/* the update's flags in x8, before their last store: an update the gyro moved in is not idle */
void hos_gyro_aim_activity(Ctx *c) {
    if (__atomic_exchange_n(&moved, 0, __ATOMIC_RELAXED)) c->x[8] &= ~(uint64_t)OOT_CAM_IDLE;
}
