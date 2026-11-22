/* (longshot) Custom gyro aiming: the controller's turn becomes a camera turn the host adds to the camera's processed stick
   (host/gyro_aim.c, nx2/oot_patches.py patch_gyro_aim), in place of the game's own motion aiming while an item aims.
   Header-only, no SDL or Windows, so tests/test_gyro_aim.py runs it as it is.

   The rates are the Switch's frame (host/hos_motion.h: x to the right, y toward the top edge, z out of the face) in
   radians a second, with the filter's learned bias already taken off, and up is the world's up in that frame. A space
   picks how the controller's rotation becomes a turn to the right (out[0]) and up (out[1]):
   - player (the default): the turn about the real vertical, measured on the controller's two axes other than its pitch
     axis and let out up to twice its size but never past the combined rate of those two axes, so a turn made by rolling
     the controller sideways counts as one made by twisting it flat; up is the turn about the controller's own x axis.
     Held flat, upright or anywhere between, the same movement of the hands turns the camera the same way.
   - world: the whole turn about the real vertical, and the tilt about the controller's left-right axis made level.
   - yaw, roll, yaw + roll (local): the turn about the axis out of the face (a dial), about the top edge (a wheel), or both.
   - laser: left and right as in world; up and down the change of the angle the top edge points above the horizon, read
     from gravity, so pointing back at a spot brings the aim back to it with no drift. No dead zone or tightening.
   Then (not for laser) the dead zone: a turn slower than it is dropped and a faster one loses that much speed, so the turn
   grows from nothing past the edge; and the tightening: a turn slower than it is scaled down in proportion to its speed,
   one at or above it untouched, so a held controller's tremor fades without an edge while a deliberate turn keeps its
   speed. A finger on the touchpad (touch hold) turns nothing, so the controller can be brought back to the centre. */
#pragma once
#include <math.h>

enum { GYRO_AIM_PLAYER, GYRO_AIM_WORLD, GYRO_AIM_YAW, GYRO_AIM_ROLL, GYRO_AIM_YAW_ROLL, GYRO_AIM_LASER, GYRO_AIM_SPACES };

#define GYRO_AIM_YAW_RELAX 2.0
#define GYRO_AIM_RAD_DEG 57.29577951308232

static inline void gyro_aim_unit(const double up[3], double u[3]) {
    const double n = sqrt(up[0] * up[0] + up[1] * up[1] + up[2] * up[2]);
    if (n > 0) u[0] = up[0] / n, u[1] = up[1] / n, u[2] = up[2] / n;
    else u[0] = 0, u[1] = 0, u[2] = 1;
}

/* w: rad/s; out: rad/s to the right and up */
static inline void gyro_aim_space(int space, const double w[3], const double up[3], double out[2]) {
    double u[3];
    gyro_aim_unit(up, u);
    switch (space) {
    case GYRO_AIM_WORLD:
    case GYRO_AIM_LASER: {
        out[0] = -(w[0] * u[0] + w[1] * u[1] + w[2] * u[2]);
        const double side[3] = {1 - u[0] * u[0], -u[0] * u[1], -u[0] * u[2]};   /* (the left-right axis, level) */
        const double s = sqrt(side[0] * side[0] + side[1] * side[1] + side[2] * side[2]);
        out[1] = s > 1e-6 ? (w[0] * side[0] + w[1] * side[1] + w[2] * side[2]) / s : w[0];
        return;
    }
    case GYRO_AIM_YAW: out[0] = -w[2], out[1] = w[0]; return;            /* (counter-clockwise from above: left) */
    case GYRO_AIM_ROLL: out[0] = w[1], out[1] = w[0]; return;            /* (the right side going down: right) */
    case GYRO_AIM_YAW_ROLL: out[0] = w[1] - w[2], out[1] = w[0]; return;
    default: {
        const double world = w[1] * u[1] + w[2] * u[2], limit = hypot(w[1], w[2]);
        const double yaw = fmin(fabs(world) * GYRO_AIM_YAW_RELAX, limit);
        out[0] = -copysign(yaw, world);
        out[1] = w[0];   /* (the top edge tilting up looks up) */
        return;
    }
    }
}

/* the angle the top edge points above the horizon, degrees (laser) */
static inline double gyro_aim_elevation(const double up[3]) {
    double u[3];
    gyro_aim_unit(up, u);
    return asin(u[1] < -1 ? -1 : u[1] > 1 ? 1 : u[1]) * GYRO_AIM_RAD_DEG;
}

/* the share of a turn of `speed` degrees a second that is kept after the dead zone and the tightening (degrees a second,
   0 = none) */
static inline double gyro_aim_keep(double speed, double deadzone, double tighten) {
    double keep = deadzone <= 0 ? 1 : speed > deadzone ? (speed - deadzone) / speed : 0;
    const double left = speed * keep;
    if (tighten > 0 && left < tighten) keep *= left / tighten;
    return keep;
}

typedef struct {
    double laser_elev;
    int laser_have;
} GyroAimLaser;

/* One reading: the turn it adds, in degrees right and up. dt in seconds (0: nothing turns, the first reading or a gap) */
static inline void gyro_aim_step(int space, const double w[3], const double up[3], double dt, double deadzone,
                                 double tighten, int touched, GyroAimLaser *laser, double add[2]) {
    double ps[2];
    gyro_aim_space(space, w, up, ps);
    const int is_laser = space == GYRO_AIM_LASER;
    double keep = is_laser ? 1 : gyro_aim_keep(hypot(ps[0], ps[1]) * GYRO_AIM_RAD_DEG, deadzone, tighten);
    if (touched) keep = 0;
    add[0] = ps[0] * keep * GYRO_AIM_RAD_DEG * dt;
    add[1] = ps[1] * keep * GYRO_AIM_RAD_DEG * dt;
    if (is_laser) {
        const double e = gyro_aim_elevation(up);
        add[1] = laser->laser_have && dt > 0 ? (e - laser->laser_elev) * keep : 0;
        laser->laser_elev = e, laser->laser_have = 1;
    } else laser->laser_have = 0;
}

/* The aim gate, from the game's own state (host/gyro_aim.c reads it):
   - the camera input object's settings word (+0x218) bit 32: ZR holds the hookshot's aim (and its chain flies);
   - Link's item in use (+0xf84 of the controlled Link): 3 the bow or the slingshot drawn, 4 the hookshot, 5 the boomerang
     (1 and 2 are a sword swing, which is not aiming);
   - Link's fishing word (+0xe58): 0x400 the rod in his hands, 0x01000000 ZR holds its cast's aim; both together. */
#define GYRO_AIM_CAM_AIMING (1ull << 32)
#define GYRO_AIM_FISHING_AIM 0x01000400u
static inline int gyro_aim_aiming(unsigned long long settings, int item, unsigned fishing) {
    return (settings & GYRO_AIM_CAM_AIMING) != 0 || item == 3 || item == 4 || item == 5 ||
           (fishing & GYRO_AIM_FISHING_AIM) == GYRO_AIM_FISHING_AIM;
}
