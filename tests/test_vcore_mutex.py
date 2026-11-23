"""A guest mutex held defers a virtual-core move to the outermost unlock (host/hos_thread.c, host/nn_os_sync.c).

The real scheduler block of host/hos_thread.c (from vc_lock to hos_cv_sleep, which includes the new
hos_thread_lock_enter/leave/retry) and the real mutex and condition-variable hooks of host/nn_os_sync.c (mutex_take,
mutex_take_owed, mutex_give, mutex_lock, mutex_lock_owed, mutex_unlock, mutex_release_all, the cv helpers, and the
Signal/Broadcast/Wait/TimedWait/TryLock HLE entries) are compiled together with real SRW locks and std::thread threads.
The checks:

H1  a remask from a second thread while a mutex is held: every checkpoint (and a guest yield) keeps the held core and
    the guest's TLS core cell; the outermost unlock moves to the newly allowed core and updates the cell;
H2  a better waiter queued in vc_acquire asks for the holder's core (vc_kick), but the holder does not release it at a
    checkpoint; at the outermost unlock it yields, the waiter gets the core and the holder takes another;
H3  hos_vcore_yield and hos_vcore_checkpoint while locked do not move (the request stays pending);
H4  two mutexes and a recursive relock: the depth counts distinct objects, and no move happens until the last object is
    released (and not at the recursive unlock either);
H5  a condition-variable wait: the wait gives the object back (the depth falls) without a retry under cv->lk, the
    deferred retry runs only after cv->lk is dropped (a checkpoint that takes vc_lock under cv->lk is detected), the
    relock enters the depth again, and the direct and the sleeping owe paths both count; a timed wait too;
H6  the TLS cell invariant: a single-bit remask keeps the old cell through the deferral and writes the new core + 1 at
    the take; a multi-bit mask's cell is 0, both when synced by a same-core change and at a take;
H8  a block still gives the core up while a mutex is held (hos_vcore_away is not deferred), and the cell follows the
    take after the block, including a move the pending mask change asked for;
H11 (tests/test_vcore_mask0.py) a mask-0 preferred-core move that is deferred while locked;
H12 TryLock: a new object enters, a recursive trylock does not, a failed one does not;
H13 an owed (hand-off) relock enters the depth, both when the mutex is free at the wake and when the waiter must sleep
    on it first.
H7  no regression for unlocked threads (the existing test_vcore_mask0.py and test_vcore_escape.py retain that);
H9  H2 is the waiter-at-unlock case; a locked holder that never unlocks is left to the existing 2 s escape breaker;
H10 the block/escape route is deliberately outside this fix (H8 shows a block still gives the core up).

The fixture also checks the contended `mutex_lock` wait path, the `mutex_release_all` non-owner guard (a wait on a
mutex another thread owns must not underflow this thread's depth), and a wait on a mutex the waiter does not own.

No checkpoint may take vc_lock while cv->lk, a mutex's lk or any other guest lock is held: the fixture's SRW locks
count the guest locks a thread holds and flag a vc_lock acquisition under one.

python -I -B tests/test_vcore_mutex.py [--cxx clang++]
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (python -I leaves the check's own folder off the path)
from srccut import block  # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
ENV_ON_H = ROOT / "gpu/vk/compat/longshot_env.h"

# (the real host/nn_os_sync.c code the fixture compiles, in an order where every definition precedes its uses)
FUNCS = ["static int handoff_on(void) {", "static int cv_signal_always(void) {", "static void cv_count_in(Obj *cv) {",
         "static void cv_enter(Obj *cv, Obj *m) {", "static int cv_same_life(Obj *cv, unsigned life) {",
         "static int cv_leave(Obj *cv, Obj *m, uint64_t gen, unsigned life) {", "static void cv_reserve(Obj *cv) {",
         "static int wait_until(Obj *o, int64_t deadline) {",
         "static int mutex_take(Obj *m, HosThread *self) {", "static int mutex_take_owed(Obj *m, HosThread *self) {",
         "static void mutex_give(Obj *m) {", "static void mutex_lock(Obj *m, uint64_t guest, Ctx *c) {",
         "static void mutex_lock_owed(Obj *m, uint64_t guest, int owed) {", "static int mutex_unlock(Obj *m) {",
         "static int mutex_release_all(Obj *m) {"]
HLE = {"@SIGNAL@": "HLE(_ZN2nn2os23SignalConditionVariableEPNS0_21ConditionVariableTypeE) {",
       "@BROADCAST@": "HLE(_ZN2nn2os26BroadcastConditionVariableEPNS0_21ConditionVariableTypeE) {",
       "@WAIT@": "HLE(_ZN2nn2os21WaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeE) {",
       "@TIMED@": "HLE(_ZN2nn2os26TimedWaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeENS_8TimeSpanE) {",
       "@TRYLOCK@": "HLE(_ZN2nn2os12TryLockMutexEPNS0_9MutexTypeE) {"}


HARNESS = r"""
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
#include <vector>

typedef void *HANDLE;
typedef int BOOL;
typedef unsigned long DWORD;
typedef long LONG;
#define INFINITE 0xFFFFFFFFu
#define HOS_TLS_SLOTS 32
typedef struct { uint64_t x[32]; volatile int poll; } Ctx;
typedef struct HosThread HosThread;

/* (real SRW locks: a recursive mutex with the guest-lock bookkeeping; the Win32 condition variable over them. A vc_lock
   acquisition while a guest lock (a condition variable's cv->lk, a mutex's m->lk) is held is a checkpoint under it:
   the test flags it) */
struct GLock {
    std::recursive_mutex m;
    void lock();
    void unlock();
    bool try_lock();
};
typedef struct { GLock *p; } SRWLOCK, *PSRWLOCK;
typedef struct { std::condition_variable_any *p; } CONDITION_VARIABLE, *PCONDITION_VARIABLE;
#define SRWLOCK_INIT {nullptr}
#define CONDITION_VARIABLE_INIT {nullptr}
static GLock *g_vc_lock, *g_cv_lk, *g_locks[8];
static int g_nlocks;
static thread_local int guest_lk_depth;
static thread_local int in_checkpoint;   /* (a checkpoint's vc_lock acquisition: the retry's, not a block's release) */
static std::atomic<int> violations{0};
static std::mutex alloc_lock;
static GLock *lock_of(SRWLOCK *l) {
    if (!l->p) {
        std::lock_guard<std::mutex> g(alloc_lock);
        if (!l->p) l->p = new GLock();
    }
    return l->p;
}
static std::condition_variable_any *cv_of(CONDITION_VARIABLE *c) {
    if (!c->p) {
        std::lock_guard<std::mutex> g(alloc_lock);
        if (!c->p) c->p = new std::condition_variable_any();
    }
    return c->p;
}
static int guest_lock(GLock *l) { for (int i = 0; i < g_nlocks; i++) if (g_locks[i] == l) return 1; return 0; }
void GLock::lock() {
    m.lock();
    if (guest_lock(this)) guest_lk_depth++;
    if (this == g_vc_lock && in_checkpoint && guest_lk_depth > 0) violations.fetch_add(1, std::memory_order_relaxed);
}
void GLock::unlock() {
    if (guest_lock(this)) guest_lk_depth--;
    m.unlock();
}
bool GLock::try_lock() {
    if (!m.try_lock()) return false;
    if (guest_lock(this)) guest_lk_depth++;
    if (this == g_vc_lock && in_checkpoint && guest_lk_depth > 0) violations.fetch_add(1, std::memory_order_relaxed);
    return true;
}
static void cv_relock_hook(void *g);
static void *g_cv_addr;
static int *g_cv_sleeper;
static void AcquireSRWLockExclusive(PSRWLOCK l) { GLock *g = lock_of(l); g->lock(); cv_relock_hook(g); }
static void ReleaseSRWLockExclusive(PSRWLOCK l) { lock_of(l)->unlock(); }
static BOOL SleepConditionVariableSRW(PCONDITION_VARIABLE cv, PSRWLOCK lk, DWORD ms, unsigned long f) {
    (void)f;
    if (g_cv_addr && (void *)cv == g_cv_addr && g_cv_sleeper) __atomic_store_n(g_cv_sleeper, 1, __ATOMIC_SEQ_CST);
    std::condition_variable_any *c = cv_of(cv);
    std::unique_lock<GLock> lock(*lock_of(lk), std::adopt_lock);
    BOOL signaled = 1;
    if (ms == INFINITE) c->wait(lock);
    else signaled = c->wait_for(lock, std::chrono::milliseconds(ms)) == std::cv_status::no_timeout;
    lock.release();
    return signaled;
}
static std::atomic<int> kick_wake_armed{0}, kick_arm{0};
static HosThread *kick_thread;
static uint64_t kick_mask;
static void WakeConditionVariable(PCONDITION_VARIABLE cv) {
    if (kick_wake_armed.load(std::memory_order_relaxed) && g_cv_addr && (void *)cv == g_cv_addr) {
        kick_wake_armed.store(0, std::memory_order_relaxed);
        kick_arm.store(1, std::memory_order_release);   /* (the wake is made under cv->lk: the waiter cannot come out yet) */
    }
    cv_of(cv)->notify_one();
}
static void WakeAllConditionVariable(PCONDITION_VARIABLE cv) { cv_of(cv)->notify_all(); }

@STRUCT@
static thread_local HosThread *cur;
static HosThread *hos_self(void) { return cur; }
/* (the waiter's explicit cv->lk reacquisition after its sleep's hos_vcore_back is where the test asks for a move: a
   second thread's remask, made while the waiter was asleep, is pending from there on) */
static void cv_relock_hook(void *gp) {
    if (!kick_arm.load(std::memory_order_acquire) || gp != (void *)g_cv_lk || !kick_thread || cur != kick_thread) return;
    kick_arm.store(0, std::memory_order_relaxed);
    kick_thread->core_mask = kick_mask;
    kick_thread->mask_set = 1;
    __atomic_store_n(&kick_thread->vc_kick, 2, __ATOMIC_RELAXED);
}

static int64_t hos_now_ns(void) {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
static int hos_cores(void) { return 2; }
static volatile int hos_fps_timing;
static const char *hos_profiling_dir(void) { return 0; }
static void hos_profiling_event(const char *fmt, ...) { (void)fmt; }
static void hos_log(const char *fmt, ...) { (void)fmt; }
enum { HOS_CHAIN_WAIT = 1, HOS_CHAIN_WOKE, HOS_CHAIN_SIGNAL, HOS_CHAIN_SLEEP, HOS_CHAIN_AWAKE, HOS_CHAIN_PRESENT };
#define HOS_CHAIN(kind, key) ((void)(kind), (void)(key))
static int hos_chain_on;
static void hos_chain_note(int kind, uint64_t key, uint64_t lr) { (void)kind, (void)key, (void)lr; }
enum { K_MUTEX = 1, K_COND };
@CORE@
static int wrapper_valid, alias_now;
static volatile int core_tls_slot;
static SRWLOCK tls_slot_lock = SRWLOCK_INIT;
static int core_tls_alias_now(void) { return alias_now; }
static int hos_thread_wrapper_mask(HosThread *t, uint32_t *out) { (void)t; (void)out; return wrapper_valid; }
static void pin_by_core(HosThread *t) { (void)t; }
void hos_vcore_checkpoint(void);
@VCORES@
/* (the real checkpoint's definition is renamed real_vcore_checkpoint, so this wrapper can mark a checkpoint in
   progress: a vc_lock acquired inside one while a guest lock is held is a retry under that lock) */
void hos_vcore_checkpoint(void) {
    in_checkpoint = 1;
    real_vcore_checkpoint();
    in_checkpoint = 0;
}

/* ---- host/nn_os_sync.c's objects and cut code ------------------------------------------------------------- */
typedef struct Obj {
    uint64_t key;
    int kind;
    SRWLOCK lk;
    CONDITION_VARIABLE cv;
    unsigned life;
    HosThread *owner;
    int count, readers;
    int mwait;
    int signaled, autoclear;
    int64_t due_ns, period_ns;
    int sem, sem_max;
    uint64_t *q;
    int qcap, qhead, qlen;
    uint64_t gen;
    int reserved;
    int cv_waiting, cv_in, cv_owed, cv_mixed;
    struct Obj *cv_mutex, *cv_owed_mutex[8];
    uint64_t cv_owed_gen[8];
    uint64_t event;
    struct Obj **links;
    int nlinks, caplinks;
    struct Obj *mw;
    int spin_misses, spin_waits;
    int64_t sig_ns;
    struct Obj *spare;
} Obj;

#define ARG(i) (c->x[i])
#define RET(v) (c->x[0] = (uint64_t)(v))
#define HLE(name) static void name(Ctx *c)

static Obj cvo, mo, mo2;
static Obj *obj(uint64_t key, int kind) {
    hos_vcore_checkpoint();   /* (as the production obj: every nn::os call is a checkpoint) */
    Obj *o = key == 0x1000 ? &cvo : key == 0x2000 ? &mo : key == 0x2100 ? &mo2 : NULL;
    if (!o || o->kind != kind) { printf("FAIL: object %#llx of kind %d\n", (unsigned long long)key, kind); std::_Exit(1); }
    return o;
}
static void spin_until_free(Obj *o) { (void)o; }
static void poke_multiwait(Obj *o) { (void)o; }
static volatile uint64_t watch_cvs[8];
static int watched(uint64_t m) { (void)m; return 0; }
static int watched_cv(uint64_t cv) { (void)cv; return 0; }
static uint64_t watch_mutex(void) { return 0; }
static void watch_log(const char *w, uint64_t m, uint64_t cv, Ctx *c, Obj *o) {
    (void)w, (void)m, (void)cv, (void)c, (void)o;
}
static const char *hos_thread_name(HosThread *t) { return t ? t->name : "none"; }
static LONG InterlockedIncrement(volatile LONG *v) { return __atomic_add_fetch(v, 1, __ATOMIC_SEQ_CST); }

@FUNCS@
@SIGNAL@
@BROADCAST@
@WAIT@
@TIMED@
@TRYLOCK@

/* ---- the fixture's checks --------------------------------------------------------------------------------- */
static int bad;
static void check(int ok, const char *what) {
    if (!ok) { printf("FAIL: %s\n", what); bad = 1; }
}
static int depth(HosThread *t) { return __atomic_load_n(&t->vc_lock_depth, __ATOMIC_RELAXED); }
static void init_thread(HosThread *t, const char *name, int prio, uint64_t mask) {
    memset(t, 0, sizeof *t);
    snprintf(t->name, sizeof t->name, "%s", name);
    t->priority = prio, t->core_mask = mask, t->mask_set = 1, t->ideal_core = -2;
}
static void reset_world(void) {
    cur = NULL;
    g_vc_lock = lock_of(&vc_lock);
    AcquireSRWLockExclusive(&vc_lock);
    memset(vc_owner, 0, sizeof vc_owner), vc_nq = 0, memset(&vc_st, 0, sizeof vc_st);
    ReleaseSRWLockExclusive(&vc_lock);
    memset(&cvo, 0, sizeof cvo), cvo.key = 0x1000, cvo.kind = K_COND;
    memset(&mo, 0, sizeof mo), mo.key = 0x2000, mo.kind = K_MUTEX;
    memset(&mo2, 0, sizeof mo2), mo2.key = 0x2100, mo2.kind = K_MUTEX;
    g_cv_addr = &cvo.cv, g_cv_sleeper = NULL;
    g_cv_lk = lock_of(&cvo.lk);
    g_nlocks = 0;
    g_locks[g_nlocks++] = lock_of(&cvo.lk);
    g_locks[g_nlocks++] = lock_of(&mo.lk);
    g_locks[g_nlocks++] = lock_of(&mo2.lk);
    wrapper_valid = 1, alias_now = 0, core_tls_slot = 0;
    violations.store(0);
    kick_wake_armed.store(0), kick_arm.store(0), kick_thread = NULL, kick_mask = 0;
}
static void take(HosThread *t, int c) {
    AcquireSRWLockExclusive(&vc_lock);
    vc_take(t, c);
    ReleaseSRWLockExclusive(&vc_lock);
}
static void lock_(Obj *m) { mutex_lock(m, m->key, NULL); }
static void unlock_(Obj *m) { mutex_unlock(m); }
static int trylock_k(uint64_t key) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = key;
    _ZN2nn2os12TryLockMutexEPNS0_9MutexTypeE(&c);
    return (int)c.x[0];
}
static void signal_cv(void) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = 0x1000;
    _ZN2nn2os23SignalConditionVariableEPNS0_21ConditionVariableTypeE(&c);
}
static void wait_cv(void) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = 0x1000, c.x[1] = 0x2000;
    _ZN2nn2os21WaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeE(&c);
}
static int timed_cv(int64_t ns) {
    Ctx c;
    memset(&c, 0, sizeof c);
    c.x[0] = 0x1000, c.x[1] = 0x2000, c.x[2] = (uint64_t)ns;
    _ZN2nn2os26TimedWaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeENS_8TimeSpanE(&c);
    return (int)c.x[0];
}

/* H1: a remask from another thread while the mutex is held; every checkpoint keeps core and cell; unlock moves */
static void h1(void) {
    HosThread t;
    reset_world();
    init_thread(&t, "h1", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    check(t.vc_held == 1 && t.tls_slots[0] == 1, "H1: the holder runs on core 0, its cell is core + 1");
    lock_(&mo);
    check(depth(&t) == 1, "H1: a new mutex enters the depth once");
    std::thread changer([&t] { vc_set_affinity(&t, -1, 2); });
    changer.join();
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H1: the excluding mask change queues a move");
    for (int i = 0; i < 8; i++) {
        hos_vcore_checkpoint();
        hos_vcore_yield();
        std::this_thread::yield();
    }
    check(t.vc_held == 1, "H1: every checkpoint keeps the held core while the mutex is held");
    check(t.tls_slots[0] == 1, "H1: and keeps the TLS cell at the held core + 1");
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H1: the request stays pending while the mutex is held");
    unlock_(&mo);
    check(t.vc_held == 2, "H1: the outermost unlock moves to the core the new mask allows");
    check(t.tls_slots[0] == 2, "H1: and the TLS cell follows at the take");
    check(depth(&t) == 0, "H1: the outermost unlock leaves the depth at 0");
}

/* H2: a better waiter on the held core; the holder defers at checkpoints and yields at the outermost unlock */
static void h2(void) {
    HosThread t, u;
    reset_world();
    init_thread(&t, "h2-holder", 16, 3);   /* (both cores: after yielding core 0 it takes core 1) */
    init_thread(&u, "h2-waiter", 10, 1);
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    std::atomic<int> started{0}, done{0};
    std::thread w([&] {
        cur = &u;
        started.store(1);
        vc_acquire(&u);
        done.store(1);
    });
    while (!started.load()) std::this_thread::yield();
    for (int i = 0; i < 20000 && __atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 0; i++)
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) != 0, "H2: a better waiter on the held core asks for it");
    for (int i = 0; i < 8; i++) {
        hos_vcore_checkpoint();
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    check(t.vc_held == 1, "H2: the holder does not release the core at a checkpoint while it holds the mutex");
    check(u.vc_held == 0, "H2: the waiter still has no core");
    unlock_(&mo);
    for (int i = 0; i < 20000 && !done.load(); i++) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    if (!done.load()) { printf("FAIL: H2: the waiter was not granted the core at the unlock\n"); std::_Exit(1); }
    w.join();
    check(u.vc_held == 1, "H2: at the outermost unlock the core is granted to the better waiter");
    check(t.vc_held == 2, "H2: and the holder yields it, taking the other core");
    check(depth(&t) == 0, "H2: the depth is 0 after the unlock");
}

/* H3: an explicit guest yield and a checkpoint while locked do not move; the request is still pending at the unlock */
static void h3(void) {
    HosThread t;
    reset_world();
    init_thread(&t, "h3", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    vc_set_affinity(&t, -1, 2);   /* (a self-remask: the game's SetThreadCoreMask on the running thread) */
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H3: the self-remask queues a move");
    hos_vcore_yield();
    hos_vcore_checkpoint();
    check(t.vc_held == 1 && t.tls_slots[0] == 1, "H3: an explicit yield and a checkpoint do not move while locked");
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H3: the request stays pending");
    unlock_(&mo);
    check(t.vc_held == 2 && t.tls_slots[0] == 2, "H3: the outermost unlock moves and updates the cell");
}

/* H4: two mutexes and a recursive relock: only distinct objects count, and only the last release moves */
static void h4(void) {
    HosThread t;
    reset_world();
    init_thread(&t, "h4", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    lock_(&mo2);
    lock_(&mo);   /* (recursive: same object, no depth) */
    check(mo.count == 2 && depth(&t) == 2, "H4: two mutexes are two objects; the recursive relock adds none");
    vc_set_affinity(&t, -1, 2);
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H4: the remask queues a move");
    hos_vcore_checkpoint();
    check(t.vc_held == 1 && depth(&t) == 2, "H4: no move with two objects held");
    unlock_(&mo);   /* (the recursive count falls, the object is still held) */
    check(mo.count == 1 && depth(&t) == 2, "H4: the recursive unlock leaves the depth at 2");
    check(t.vc_held == 1, "H4: and does not move");
    unlock_(&mo2);
    check(depth(&t) == 1, "H4: releasing one object leaves the other in the depth");
    check(t.vc_held == 1, "H4: no move while the other object is still held");
    unlock_(&mo);
    check(depth(&t) == 0, "H4: the last object leaves the depth at 0");
    check(t.vc_held == 2, "H4: the last object's unlock moves the thread");
}

/* one condition-variable wait round: hold: the signaller keeps the mutex until the waiter sleeps on it (the owe wait
   path); timed: TimedWaitConditionVariable instead of WaitConditionVariable */
static void cv_round(int hold, int timed, const char *tag) {
    HosThread t, sig;
    char what[160];
    reset_world();
    init_thread(&t, "cv-waiter", 16, 1);
    init_thread(&sig, "cv-signal", 16, 1);
    t.tls_slots[0] = 0;
    std::atomic<int> depth_zero{0};
    int sleeper = 0;
    g_cv_addr = &cvo.cv, g_cv_sleeper = &sleeper;
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    check(depth(&t) == 1, "H5: the waiter holds the mutex (depth 1)");
    kick_thread = &t, kick_mask = 2;
    std::thread s([&] {
        cur = &sig;
        while (!__atomic_load_n(&sleeper, __ATOMIC_SEQ_CST)) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        depth_zero.store(depth(&t) == 0);
        lock_(&mo);
        kick_wake_armed.store(1);
        signal_cv();
        if (hold) {
            for (int i = 0; i < 10000 && __atomic_load_n(&mo.mwait, __ATOMIC_SEQ_CST) == 0; i++)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        unlock_(&mo);
    });
    const int r = timed ? timed_cv(5000000000LL) : (wait_cv(), 1);
    s.join();
    snprintf(what, sizeof what, "H5%s: the release decremented the depth while the waiter slept", tag);
    check(depth_zero.load() == 1, what);
    snprintf(what, sizeof what, "H5%s: the relock enters the depth again", tag);
    check(depth(&t) == 1, what);
    snprintf(what, sizeof what, "H13%s: the owed (hand-off) relock entered the depth", tag);
    check(depth(&t) == 1, what);
    snprintf(what, sizeof what, "H5%s: the deferred move ran after cv->lk was dropped, and the cell followed", tag);
    check(t.vc_held == 2 && t.tls_slots[0] == 2, what);
    snprintf(what, sizeof what, "H5%s: no checkpoint ran under cv->lk or a mutex's lk", tag);
    check(violations.load() == 0, what);
    snprintf(what, sizeof what, "H13%s: the owed relock left the waiter the owner, nothing owed", tag);
    check(mo.owner == &t && mo.count == 1 && mo.reserved == 0, what);
    if (timed) check(r == 1, "H5: the timed wait was signalled, not timed out");
    unlock_(&mo);
    check(depth(&t) == 0, "H5: unlocking after the wait leaves the depth at 0");
}

/* H5 (guest misuse): a wait without the mutex (count 0) leaves the depth paired: nothing is left on the release, the
   relock enters once, and the later unlock leaves the depth at 0, never negative */
static void cv_zero_round(void) {
    HosThread t, sig;
    reset_world();
    init_thread(&t, "cv-no-mutex", 16, 1);
    init_thread(&sig, "cv-no-mutex-signal", 16, 1);
    int sleeper = 0;
    g_cv_addr = &cvo.cv, g_cv_sleeper = &sleeper;
    cur = &t;
    check(depth(&t) == 0, "H5-misuse: the waiter does not hold the mutex");
    std::thread s([&] {
        cur = &sig;
        while (!__atomic_load_n(&sleeper, __ATOMIC_SEQ_CST)) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        signal_cv();
    });
    wait_cv();
    s.join();
    check(depth(&t) == 1, "H5-misuse: the relock after a wait without the mutex enters the depth once");
    check(mo.owner == &t && mo.count == 1, "H5-misuse: and the object is owned once, not left at count 0");
    check(violations.load() == 0, "H5-misuse: no checkpoint under cv->lk");
    unlock_(&mo);
    check(depth(&t) == 0, "H5-misuse: the unlock leaves the depth at 0 (nothing leaked)");
}

/* H6: the TLS cell through a single-bit deferral and at a take under a multi-bit mask */
static void h6(void) {
    HosThread t;
    reset_world();
    init_thread(&t, "h6-single", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    check(t.tls_slots[0] == 1, "H6: the single-bit take writes core + 1");
    lock_(&mo);
    vc_set_affinity(&t, -1, 2);
    hos_vcore_checkpoint();
    check(t.tls_slots[0] == 1 && t.vc_held == 1, "H6: the deferred single-bit move keeps the old cell");
    unlock_(&mo);
    check(t.tls_slots[0] == 2 && t.vc_held == 2, "H6: the take at the unlock writes the new core + 1");

    reset_world();
    init_thread(&t, "h6-multi", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    vc_set_affinity(&t, -1, 3);   /* (a multi-bit mask that keeps the held core: synced now, no move) */
    check(t.tls_slots[0] == 0 && t.vc_held == 1, "H6: a same-core multi-bit change clears the cell and keeps the core");
    unlock_(&mo);
    check(depth(&t) == 0 && t.tls_slots[0] == 0 && t.vc_held == 1, "H6: the multi-bit cell stays 0 after the unlock");
}

/* H8: a block still gives the core up while the mutex is held; the take after it follows the mask and the cell */
static void h8(void) {
    HosThread t;
    reset_world();
    init_thread(&t, "h8", 16, 1);
    t.tls_slots[0] = 0;
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    check(hos_vcore_away() == 1 && !t.vc_held, "H8: a block releases the core while the mutex is held");
    vc_set_affinity(&t, -1, 3);   /* (away: no held core, so nothing is queued) */
    hos_vcore_back();
    check(t.vc_held == 1 && t.tls_slots[0] == 0, "H8: the take after the block follows the multi-bit mask (cell 0)");
    vc_set_affinity(&t, -1, 2);   /* (a move away from core 0, queued while the mutex is held) */
    check(__atomic_load_n(&t.vc_kick, __ATOMIC_RELAXED) == 2, "H8: the remask queues a move");
    check(hos_vcore_away() == 1, "H8: the next block still releases the core");
    hos_vcore_back();
    check(t.vc_held == 2 && t.tls_slots[0] == 2, "H8: the take after the block follows the new mask and the cell");
    unlock_(&mo);
    check(depth(&t) == 0 && t.vc_held == 2, "H8: the unlock leaves the depth at 0 and the core as taken");
}

/* H12: TryLock accounting: a new object enters, a recursive one does not, a failed one does not */
static void h12(void) {
    HosThread t, h;
    reset_world();
    init_thread(&t, "h12-main", 16, 3);
    init_thread(&h, "h12-holder", 16, 3);
    cur = &t;
    take(&t, 0);
    check(trylock_k(0x2000) == 1, "H12: a free mutex's trylock succeeds");
    check(mo.count == 1 && depth(&t) == 1, "H12: a successful trylock of a new object enters the depth");
    check(trylock_k(0x2000) == 1, "H12: a recursive trylock succeeds");
    check(mo.count == 2 && depth(&t) == 1, "H12: a recursive trylock adds no depth");
    std::atomic<int> held{0}, done{0};
    std::thread helper([&] {
        cur = &h;
        lock_(&mo2);
        held.store(1);
        while (!done.load()) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        unlock_(&mo2);
    });
    while (!held.load()) std::this_thread::yield();
    check(trylock_k(0x2100) == 0, "H12: a trylock of a mutex another thread holds fails");
    check(depth(&t) == 1 && mo2.count == 1, "H12: a failed trylock adds no depth and leaves the mutex alone");
    unlock_(&mo);
    check(depth(&t) == 1, "H12: the recursive unlock leaves the depth at 1");
    unlock_(&mo);
    check(depth(&t) == 0, "H12: the last unlock leaves the depth at 0");
    done.store(1);
    helper.join();
    check(depth(&h) == 0, "H12: the helper's unlock leaves its own depth at 0");
}

/* H1/H12 helper: a second thread blocks on LockMutex; the post-wait take enters the waiter's depth */
static void contended_lock(void) {
    HosThread t, h;
    reset_world();
    init_thread(&t, "contended-holder", 16, 3);
    init_thread(&h, "contended-waiter", 16, 3);
    cur = &t;
    take(&t, 0);
    lock_(&mo);
    std::atomic<int> started{0}, done{0};
    std::thread w([&] {
        cur = &h;
        started.store(1);
        lock_(&mo);
        done.store(1);
    });
    while (!started.load()) std::this_thread::yield();
    for (int i = 0; i < 20000 && !done.load(); i++) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    check(depth(&h) == 0, "contended: the waiter has no depth while it waits for the mutex");
    unlock_(&mo);
    for (int i = 0; i < 20000 && !done.load(); i++) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    if (!done.load()) { printf("FAIL: contended: the waiter did not acquire the mutex\n"); std::_Exit(1); }
    w.join();
    check(depth(&h) == 1, "contended: the waiter enters the depth after the sleeping take");
    cur = &h;
    unlock_(&mo);
    check(depth(&h) == 0, "contended: its unlock leaves the depth at 0");
}

/* the non-owner half of mutex_release_all's guard: a count>0 object owned by another thread leaves this thread's depth
   alone (the cross-thread wait itself is guest misuse; the point is no underflow) */
static void foreign_release_all(void) {
    HosThread t, o;
    reset_world();
    init_thread(&t, "foreign-waiter", 16, 1);
    init_thread(&o, "foreign-owner", 16, 1);
    cur = &t;
    check(depth(&t) == 0, "foreign: the caller starts with no depth");
    mo.owner = &o;
    mo.count = 1;
    check(mutex_release_all(&mo) == 1, "foreign: the release returns the count");
    check(depth(&t) == 0, "foreign: a count>0 object owned by another thread does not underflow the caller");
}

int main(void) {
    reset_world();
    h1();
    h2();
    h3();
    h4();
    cv_round(0, 0, "-direct");
    cv_round(1, 0, "-owe-wait");
    cv_round(0, 1, "-timed");
    cv_zero_round();
    h6();
    h8();
    h12();
    contended_lock();
    foreign_release_all();
    if (bad) return 1;
    puts("ok");
    return 0;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="clang++")
    parser.add_argument("--threads-source", type=Path, default=ROOT / "host/hos_thread.c")
    parser.add_argument("--sync-source", type=Path, default=ROOT / "host/nn_os_sync.c")
    args = parser.parse_args()
    threads_src = args.threads_source.read_text(encoding="utf-8")
    sync_src = args.sync_source.read_text(encoding="utf-8")
    # (the retry sits after cv->lk is dropped and before the relock: the placement the H5 violation detector also watches)
    for marker in ("HLE(_ZN2nn2os21WaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeE) {",
                   "HLE(_ZN2nn2os26TimedWaitConditionVariableEPNS0_21ConditionVariableTypeEPNS0_9MutexTypeENS_8TimeSpanE) {"):
        body = block(sync_src, marker)
        released = body.find("ReleaseSRWLockExclusive(&cv->lk);")
        retried = body.find("hos_thread_lock_retry();")
        relocked = body.find("mutex_lock_owed(")
        if not (0 <= released < retried < relocked):
            raise SystemExit("the condition-variable wait must retry after cv->lk is dropped and before the relock")
    start = threads_src.index("static SRWLOCK vc_lock = SRWLOCK_INIT;")
    end = threads_src.index("\n#else", threads_src.index("int hos_cv_sleep(void *cv, void *lk, unsigned ms) {", start))
    vcores = threads_src[start:end].replace("void hos_vcore_checkpoint(void) {", "void real_vcore_checkpoint(void) {")
    fixture = (HARNESS.replace("@STRUCT@", block(threads_src, "struct HosThread {") + ";\ntypedef struct HosThread HosThread;")
               .replace("@CORE@", block(threads_src, "int hos_thread_core(HosThread *t) {"))
               .replace("@VCORES@", vcores)
               .replace("@FUNCS@", "\n".join(block(sync_src, name) for name in FUNCS)))
    for marker, entry in HLE.items():
        fixture = fixture.replace(marker, block(sync_src, entry))
    compiler = shutil.which(args.cxx)
    if not compiler:
        raise SystemExit("C++ compiler not found: " + args.cxx)
    with tempfile.TemporaryDirectory(prefix="vcore-mutex-") as temporary:
        folder = Path(temporary)
        (folder / "fixture.cpp").write_text(fixture, encoding="utf-8")
        exe = folder / ("fixture.exe" if os.name == "nt" else "fixture")
        flags = ["-std=c++17", "-O1", "-w"]
        if os.name != "nt":
            flags.append("-pthread")
        subprocess.run([compiler, *flags, "-include", str(ENV_ON_H), str(folder / "fixture.cpp"), "-o", str(exe)],
                       check=True, timeout=120)
        env = {k: v for k, v in os.environ.items() if k != "HOS_VCORES"}   # (the virtual cores on)
        env["HOS_VCORE_ESCAPE_US"] = "60000000"   # (no escape: the fixture decides when a wait ends)
        env["HOS_VCORE_ESCAPE_EQ_US"] = "60000000"
        result = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120, env=env)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        if result.returncode or "ok" not in result.stdout:
            raise SystemExit("the virtual-core mutex deferral checks failed")


if __name__ == "__main__":
    main()
