/* host/gyro_aim.h with synthetic readings: no SDL, controller or game. tests/test_gyro_aim.py builds and runs it.
   Rates are the Switch's frame (x right, y toward the top edge, z out of the face) in rad/s; up is the world's up in it. */
#include <math.h>
#include <stdio.h>
#include "gyro_aim.h"

static int failures;
#define NEAR(a, b, tol) do { const double _a = (a), _b = (b); if (fabs(_a - _b) > (tol)) { \
    fprintf(stderr, "FAIL %s:%d: %s = %.5f, want %.5f\n", __FILE__, __LINE__, #a, _a, _b); failures++; } } while (0)
#define TRUE(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #x); failures++; } } while (0)

static const double FLAT[3] = {0, 0, 1};      /* face up */
static const double UPRIGHT[3] = {0, 1, 0};   /* top edge up, face to the player */

int main(void) {
    double out[2];
    /* player space: a turn to the left about the real vertical turns the camera left, flat or upright, at the same speed */
    const double twist_flat[3] = {0, 0, 1}, twist_upright[3] = {0, 1, 0};
    gyro_aim_space(GYRO_AIM_PLAYER, twist_flat, FLAT, out);
    NEAR(out[0], -1, 1e-9);
    NEAR(out[1], 0, 1e-9);
    gyro_aim_space(GYRO_AIM_PLAYER, twist_upright, UPRIGHT, out);
    NEAR(out[0], -1, 1e-9);
    /* ... and held halfway: the turn about the vertical is let out (twice its size, up to the two axes' rate) */
    const double half[3] = {0, sqrt(0.5), sqrt(0.5)}, about_up[3] = {0, sqrt(0.5), sqrt(0.5)};
    gyro_aim_space(GYRO_AIM_PLAYER, about_up, half, out);
    NEAR(out[0], -1, 1e-9);
    /* the top edge tilting up looks up, in player space and the local ones */
    const double tilt[3] = {1, 0, 0};
    gyro_aim_space(GYRO_AIM_PLAYER, tilt, FLAT, out);
    NEAR(out[1], 1, 1e-9);
    gyro_aim_space(GYRO_AIM_YAW, tilt, FLAT, out);
    NEAR(out[1], 1, 1e-9);
    /* world space: rolled 90 degrees (right side down: up along -x), the tilt about the level left-right axis still looks
       up, and the turn about the vertical (now the pad's -x) turns left */
    const double rolled[3] = {-1, 0, 0}, about_vertical[3] = {-1, 0, 0};
    gyro_aim_space(GYRO_AIM_WORLD, about_vertical, rolled, out);
    NEAR(out[0], -1, 1e-9);
    /* local spaces */
    const double roll[3] = {0, 1, 0};
    gyro_aim_space(GYRO_AIM_YAW, twist_flat, FLAT, out);
    NEAR(out[0], -1, 1e-9);
    gyro_aim_space(GYRO_AIM_ROLL, roll, FLAT, out);
    NEAR(out[0], 1, 1e-9);
    const double both[3] = {0, 1, 1};
    gyro_aim_space(GYRO_AIM_YAW_ROLL, both, FLAT, out);
    NEAR(out[0], 0, 1e-9);

    /* dead zone and tightening (degrees a second) */
    NEAR(gyro_aim_keep(10, 0, 0), 1, 1e-12);
    NEAR(gyro_aim_keep(1, 0, 1.5), 1 / 1.5, 1e-12);        /* under the tightening: in proportion */
    NEAR(gyro_aim_keep(3, 0, 1.5), 1, 1e-12);              /* above it: untouched */
    NEAR(gyro_aim_keep(1, 2, 0), 0, 1e-12);                /* under the dead zone: none */
    NEAR(gyro_aim_keep(6, 2, 0), 4.0 / 6, 1e-12);          /* past it: it loses that much speed */
    NEAR(gyro_aim_keep(3, 2, 1.5) * 3, 1 / 1.5, 1e-12);    /* both: 1 deg/s past the zone, then tightened */

    /* a step: 0.1 s of 1 rad/s to the left, flat: 5.73 degrees left; a finger on the touchpad turns nothing */
    GyroAimLaser laser = {0};
    double add[2];
    gyro_aim_step(GYRO_AIM_PLAYER, twist_flat, FLAT, 0.1, 0, 1.5, 0, &laser, add);
    NEAR(add[0], -5.729578, 1e-5);
    gyro_aim_step(GYRO_AIM_PLAYER, twist_flat, FLAT, 0.1, 0, 1.5, 1, &laser, add);
    NEAR(add[0], 0, 1e-12);
    gyro_aim_step(GYRO_AIM_PLAYER, twist_flat, FLAT, 0, 0, 1.5, 0, &laser, add);   /* (a gap: nothing) */
    NEAR(add[0], 0, 1e-12);

    /* laser: up and down from the top edge's elevation, so pointing back returns to the same aim */
    const double still[3] = {0, 0, 0}, up30[3] = {0, sin(30 / GYRO_AIM_RAD_DEG), cos(30 / GYRO_AIM_RAD_DEG)};
    GyroAimLaser l = {0};
    gyro_aim_step(GYRO_AIM_LASER, still, FLAT, 0.01, 0, 0, 0, &l, add);
    NEAR(add[1], 0, 1e-9);   /* (the first reading sets the reference) */
    gyro_aim_step(GYRO_AIM_LASER, still, up30, 0.01, 5, 5, 0, &l, add);
    NEAR(add[1], 30, 1e-6);  /* (no dead zone or tightening on a pointer) */
    gyro_aim_step(GYRO_AIM_LASER, still, FLAT, 0.01, 0, 0, 0, &l, add);
    NEAR(add[1], -30, 1e-6);

    /* the aim gate */
    TRUE(gyro_aim_aiming(1ull << 32, 0, 0));          /* the hookshot's camera */
    TRUE(gyro_aim_aiming(0, 3, 0));                   /* bow or slingshot */
    TRUE(gyro_aim_aiming(0, 4, 0));                   /* hookshot */
    TRUE(gyro_aim_aiming(0, 5, 0));                   /* boomerang */
    TRUE(!gyro_aim_aiming(0, 1, 0) && !gyro_aim_aiming(0, 2, 0));   /* a sword swing is not aiming */
    TRUE(!gyro_aim_aiming(1ull << 30 | 1ull << 47, 0, 0));          /* a shot's moment, a lock-on */
    TRUE(!gyro_aim_aiming(0, 0, 0x400));              /* the rod held, not aimed */
    TRUE(gyro_aim_aiming(0, 0, 0x01000400));          /* the rod's cast aimed */
    TRUE(!gyro_aim_aiming(0, 0, 0x01000000));         /* (the aim bit without the rod) */

    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("gyro aim: spaces, dead zone, tightening, touch hold, laser and the aim gate as expected\n");
    return 0;
}
