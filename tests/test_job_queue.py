"""The job queue's rules (`dev.py queue`, scripts/devtools/jobqueue.py): what may run beside what, the order, and the
environment a job gets.

- A timed run and a build never run at the same time, whichever came first; a job never starts ahead of a waiting one it
  would hold up (a build behind a queued timed run waits; a shared game run behind a queued exclusive one waits).
- A timed run that uses no GPU lets shared game runs go beside it; timed runs of one group go one at a time.
- Priorities and aging (another version's tickets may carry one): a low ticket that waited an hour is at normal's level,
  never above high.
- A job's environment never gains an OOT_, RX_ or A64_ variable (make_game.py lift_key hashes them all: a variable naming
  the job would give every build its own lift key, so no build took another's translation).
- The RAM file system check takes the longest mount holding a path.
- The queue's tickets are where every version of it looks (scripts/job_queue.py before dev.py): in
  $XDG_RUNTIME_DIR/longshot-queue as <pid>.json under .lock (Windows: %LOCALAPPDATA%\\Longshot\\queue\\tickets, which
  `dev.py migrate` leaves in place); the history in the development folder's queue/, job_queue.json read from its old
  place, ~/.config/longshot, until it is moved.
- Two exclusive jobs run one after the other, two shared ones together (a real queue in a temporary folder).
- Windows: a cancelled job's command and its children end, so do those of a runner killed outright (the job object), and a
  command that ends by itself leaves what it started running.
- Windows protects a player as Linux does: a longshot.exe with no LONGSHOT_JOB is someone playing (a timed job waits,
  status names it), one under a job or preparing shaders is not, one whose memory can't be read counts as nobody's;
  a build outside the queue is a python running nx2/build.py or make_game.py, backslashes or not. Checked on a made-up
  process table on any OS (the Windows code, its process reads stood in for), and on Windows with real processes.
- A timed run on the GPU notes how hot the cards got and how many of its samples had one slowed for heat, read by a
  worker process run() starts beside the command (NVIDIA's management library; nothing without it). The sampling loop
  inside that worker starts no process; the worker is optional to the run (a worker that cannot start, a stop that
  fails, one that will not end: the command runs to its end or is ended, the ticket is removed, the history says so).

python -I -B tests/test_job_queue.py
"""
import contextlib
import ctypes
import json
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "dev.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from devtools import common, procs  # noqa: E402
from devtools import jobqueue as q  # noqa: E402

SLOTS = {"shared": 3, "build": 2, "light": 4}


def T(pid, name, mode, state="waiting", t=0, prio="normal", **k):
    gpu, cpu = q.MODES[mode]
    return dict(pid=pid, name=name, mode=mode, gpu=gpu, cpu=cpu, state=state, t=t, prio=prio, **k)


class Rules(unittest.TestCase):
    def test_timing_and_builds_never_together(self):
        ts = [T(1, "b0", "build", "active"), T(2, "fps", "timing", t=1)]
        self.assertIn("builds", q.blocker(ts[1], ts, 10, SLOTS))
        ts = [T(1, "fps", "timing", "active"), T(2, "b1", "build", t=1)]
        self.assertIn("timed run", q.blocker(ts[1], ts, 10, SLOTS))
        self.assertIsNone(q.blocker(ts[1], ts, 10, SLOTS, quiet=False))   # (LONGSHOT_QUEUE_QUIET=0)

    def test_no_jumping_ahead(self):
        ts = [T(1, "fps", "timing", t=1), T(2, "b1", "build", t=2)]
        self.assertIn("queued ahead", q.blocker(ts[1], ts, 10, SLOTS))
        ts = [T(1, "sh0", "shared", "active"), T(2, "excl", "gpu", t=1), T(3, "sh1", "shared", t=2)]
        self.assertIn("GPU", q.blocker(ts[1], ts, 10, SLOTS))
        self.assertIn("queued ahead", q.blocker(ts[2], ts, 10, SLOTS))
        ts[1]["ready"] = False   # (a ticket waiting while you play: it keeps its place but holds nobody up)
        self.assertIsNone(q.blocker(ts[2], ts, 10, SLOTS))

    def test_slots(self):
        ts = [T(i, "b%d" % i, "build", "active") for i in (1, 2)] + [T(3, "b3", "build", t=1)]
        self.assertIn("build slots", q.blocker(ts[2], ts, 10, SLOTS))
        self.assertIsNone(q.blocker(ts[2], ts, 10, dict(SLOTS, build=3)))
        ts = [T(i, "s%d" % i, "shared", "active") for i in (1, 2, 3)] + [T(4, "s4", "shared", t=1)]
        self.assertIn("shared GPU slots", q.blocker(ts[3], ts, 10, SLOTS))
        ts = [T(1, "g", "gpu", "active"), T(2, "checks", "light", t=1), T(3, "b", "build", t=2)]
        self.assertIsNone(q.blocker(ts[1], ts, 10, SLOTS))
        self.assertIsNone(q.blocker(ts[2], ts, 10, SLOTS))

    def test_timing_without_gpu_and_groups(self):
        ts = [T(1, "build-time", "timing-cpu", "active"), T(2, "shots", "shared", t=1), T(3, "fps", "timing", t=2)]
        self.assertIsNone(q.blocker(ts[1], ts, 10, SLOTS))
        self.assertIsNotNone(q.blocker(ts[2], ts, 10, SLOTS))   # (the GPU the shot run claimed, and the measuring one)
        ts = [T(1, "area-x-1", "timing", "active"), T(2, "area-x-2", "timing", t=1), T(3, "other-1", "timing", t=2)]
        self.assertIn("one timed run per group", q.blocker(ts[1], ts, 10, SLOTS))
        self.assertNotIn("per group", q.blocker(ts[2], ts, 10, SLOTS))   # (another group's: waits for the GPU only)
        self.assertEqual(q.group(T(9, "area-x-3", "timing")), "area-x")
        self.assertEqual(q.group(T(9, "fps-kokiri", "timing", group="mine")), "mine")

    def test_priorities_and_aging(self):
        low_hour = q.rank(T(1, "x", "build", t=0, prio="low"), 3700)
        self.assertEqual(low_hour[0], 0)
        self.assertLess(q.rank(T(2, "y", "build", t=3000, prio="high"), 3700), low_hour)
        self.assertEqual(q.rank(T(3, "z", "build", t=0, prio="normal"), 99999)[0], 0)


class Environment(unittest.TestCase):
    def test_no_lift_key_variables(self):
        with tempfile.TemporaryDirectory() as d:
            s = dict(q.DEFAULTS, LONGSHOT_QUEUE_STATE=d)
            base = {"PATH": "/usr/bin", "TMPDIR": d}
            for mode in q.MODES:
                env = q.job_env(base, "a-job", mode, s, 42)
                added = {k for k in env if k not in base and k.startswith(q.LIFT_KEY_PREFIXES)}
                self.assertEqual(added, set(), mode)
                self.assertEqual(env["LONGSHOT_JOB_NAME"], "a-job")
            self.assertIn("__GL_SHADER_DISK_CACHE_PATH", q.job_env(base, "g", "shared", s, 42))
            self.assertNotIn("__GL_SHADER_DISK_CACHE_PATH", q.job_env(base, "b", "build", s, 42))

    def test_run_named_on_screen(self):
        # (a game run says what it tests under the version: desc, else what the run set, else the job's name; a build never)
        with tempfile.TemporaryDirectory() as d:
            s = dict(q.DEFAULTS, LONGSHOT_QUEUE_STATE=d)
            base = {"PATH": "/usr/bin", "TMPDIR": d}
            self.assertEqual(q.job_env(base, "ab-main", "timing", s, 42)["LONGSHOT_BUILD_NAME"], "ab-main")
            self.assertEqual(q.job_env(base, "ab-main", "timing", s, 42, "main, Kokiri Forest")["LONGSHOT_BUILD_NAME"],
                             "main, Kokiri Forest")
            own = dict(base, LONGSHOT_BUILD_NAME="mine")
            self.assertEqual(q.job_env(own, "g", "shared", s, 42)["LONGSHOT_BUILD_NAME"], "mine")
            self.assertNotIn("LONGSHOT_BUILD_NAME", q.job_env(base, "b", "build", s, 42))

    def test_ram_file_system(self):
        table = [("/", "btrfs"), ("/tmp", "tmpfs"), ("/tmp/disk", "ext4")]
        self.assertTrue(common.on_ram("/tmp/x", table))
        self.assertFalse(common.on_ram("/tmp/disk/x", table))
        self.assertFalse(common.on_ram("/tmpx", table))

    def test_places_every_version_shares(self):
        with tempfile.TemporaryDirectory() as d:
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("LONGSHOT_QUEUE_", "XDG_")) and k != "LONGSHOT_DEV_HOME"}
            env.update(XDG_RUNTIME_DIR=os.path.join(d, "run"), XDG_CACHE_HOME=os.path.join(d, "cache"),
                       XDG_CONFIG_HOME=os.path.join(d, "config"), XDG_DATA_HOME=os.path.join(d, "data"),
                       LOCALAPPDATA=os.path.join(d, "local"), APPDATA=os.path.join(d, "roaming"))
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(common, "WINDOWS", False):
                os.makedirs(os.path.join(d, "config", "longshot"))
                with open(os.path.join(d, "config", "longshot", "job_queue.json"), "w") as f:
                    json.dump({"LONGSHOT_QUEUE_BUILD_SLOTS": 3, "other": 1}, f)
                s = q.settings()
                self.assertEqual(s["LONGSHOT_QUEUE_BUILD_SLOTS"], "3")
                self.assertEqual(q.queue_dir(s), os.path.join(d, "run", "longshot-queue"))
                self.assertEqual(q.state_dir(s), os.path.join(d, "data", "longshot-dev", "queue"))
                os.makedirs(os.path.join(d, "cache", "longshot-queue"))   # (not migrated yet: read where it is)
                self.assertEqual(q.state_dir(s), os.path.join(d, "cache", "longshot-queue"))
                t = T(os.getpid(), "old-client", "build", "active", start=procs.proc_start(os.getpid()), ns=procs.pidns())
                q.write_ticket(q.queue_dir(s), t)
                self.assertTrue(os.path.isfile(os.path.join(q.queue_dir(s), "%d.json" % os.getpid())))
                self.assertEqual([x["name"] for x in q.read_tickets(q.queue_dir(s))], ["old-client"])
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(common, "WINDOWS", True):
                s = q.settings()
                self.assertEqual(q.state_dir(s), os.path.join(d, "local", "longshot-dev", "queue"))
                self.assertEqual(q.queue_dir(s), os.path.join(d, "local", "Longshot", "queue", "tickets"))
                os.makedirs(os.path.join(d, "local", "longshot-dev", "queue"))   # (migrated: the tickets stay)
                self.assertEqual(q.queue_dir(s), os.path.join(d, "local", "Longshot", "queue", "tickets"))

    def test_cpu_sets(self):
        s = dict(q.DEFAULTS)
        self.assertEqual(q.cpu_list("0-2,5"), {0, 1, 2, 5})
        self.assertEqual(q.cpu_text({0, 1, 2, 5}), "0-2,5")
        self.assertEqual(q.cpu_sets(s, domains=[frozenset({0})]), (None, None))   # (one L3 domain: no pinning)


@unittest.skipIf(os.name == "nt", "the shell commands below")
class RealQueue(unittest.TestCase):
    def run_two(self, mode):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, LONGSHOT_QUEUE_DIR=os.path.join(d, "q"), LONGSHOT_QUEUE_STATE=os.path.join(d, "s"),
                       LONGSHOT_QUEUE_SCOPE="0", LONGSHOT_QUEUE_MIN_FREE_GB="0", LONGSHOT_QUEUE_MAX_PRESSURE="100",
                       LONGSHOT_QUEUE_MAX_SWAP_GB="100000")
            for k in ("LONGSHOT_JOB",):
                env.pop(k, None)
            marks = os.path.join(d, "marks")
            cmd = lambda n: [sys.executable, "-I", SCRIPT, "queue", "run", n, "--mode", mode, "--",
                             sys.executable, "-c", "import time; f=open(%r, 'a'); f.write('%s+ %%f\\n' %% time.time()); "
                             "f.flush(); time.sleep(1.5); f.write('%s- %%f\\n' %% time.time())" % (marks, n, n)]
            a = subprocess.Popen(cmd("a"), env=env, stderr=subprocess.DEVNULL)
            time.sleep(0.4)
            b = subprocess.Popen(cmd("b"), env=env, stderr=subprocess.DEVNULL)
            self.assertEqual((a.wait(30), b.wait(30)), (0, 0))
            with open(marks) as f:
                t = {line.split()[0]: float(line.split()[1]) for line in f}
            return t["b+"] < t["a-"]   # (b started while a still ran)

    def test_exclusive_one_at_a_time_shared_together(self):
        self.assertFalse(self.run_two("gpu"))
        self.assertTrue(self.run_two("shared"))


class WindowsPlayers(unittest.TestCase):
    """The Windows code over a made-up process table: Toolhelp's (pid: parent, program) and each process's command line and
    environment as its PEB holds them. Main returned "nobody" on Windows whatever ran"""
    PROCS = {   # (pid: (parent, program, command line, environment block; None: its memory can't be read))
        4: (0, "System", None, None),
        40: (4, "longshot.exe", '"C:\\Games\\Longshot\\longshot.exe"', "=C:=C:\\Games\0PATH=C:\\x\0"),
        41: (4, "Longshot.exe", "longshot.exe --x", "LONGSHOT_JOB=fps\0PATH=C:\\x\0"),
        42: (4, "longshot.exe", "longshot.exe --prepare-shaders", "PATH=C:\\x\0"),
        43: (4, "longshot.exe", None, None),
        50: (4, "python.exe", 'python.exe -I C:\\src\\nx2\\build.py --jobs 4', "PATH=C:\\x\0"),
        51: (4, "python.exe", "python.exe -I nx2/make_game.py", "LONGSHOT_JOB=b1\0"),
        52: (4, "python.exe", "python.exe -c pass", "PATH=C:\\x\0"),
        53: (60, "python.exe", "python.exe nx2/build.py", "PATH=C:\\x\0"),
        60: (4, "cmd.exe", "cmd /c x", "PATH=C:\\x\0"),
        61: (60, "notepad.exe", "notepad", "PATH=C:\\x\0"),
        62: (61, "conhost.exe", "conhost", "PATH=C:\\x\0"),   # (61 is a pid used again: started before its "parent")
    }
    BORN = {60: 10, 61: 15, 53: 20, 62: 1}

    def setUp(self):
        self.read = []
        self.PROCS = dict(self.PROCS)

        def params(pid):
            self.read.append(pid)
            p = self.PROCS.get(pid)
            return None if p is None or p[2] is None else (p[2], p[3] + "\0")
        split = lambda cmd: [a.strip('"') for a in cmd.split()]   # (CommandLineToArgvW enough for these)
        self.patches = [mock.patch.object(common, "WINDOWS", True),
                        mock.patch.object(procs, "_win_snapshot", lambda: {k: v[:2] for k, v in self.PROCS.items()}),
                        mock.patch.object(procs, "_win_params", params),
                        mock.patch.object(procs, "_win_split", split),
                        mock.patch.object(procs, "_win_start", lambda pid: self.BORN.get(pid, 0) if pid in self.PROCS else None),
                        mock.patch.dict(os.environ, {"LONGSHOT_QUEUE_PLAYING_FILE": ""})]
        for m in self.patches:
            m.start()
        self.s = dict(q.DEFAULTS)

    def tearDown(self):
        for m in reversed(self.patches):
            m.stop()

    def test_games(self):
        games = {g["pid"]: g["job"] for g in q.game_procs(self.s)}
        self.assertEqual(games, {40: "", 41: "fps", 42: "prepare", 43: None})
        self.assertFalse({4, 50, 60, 61} & set(self.read), "only the games' and pythons' memory is read")
        self.assertEqual(procs.env_of(40), {"PATH": "C:\\x"}, "the block's =C: entries are no variables")

    def test_playing(self):
        with mock.patch.object(q.time, "sleep"):
            self.assertTrue(q.user_playing(self.s), "a longshot.exe of nobody's job: someone is playing")
            del self.PROCS[40]
            self.assertFalse(q.user_playing(self.s), "a job's game, shader preparation, an unreadable one: nobody")

    def test_status(self):
        out = io.StringIO()
        with mock.patch.object(q, "read_tickets", lambda *a, **k: []), \
                contextlib.redirect_stdout(out):
            q.status(self.s)
        self.assertIn("playing: longshot.exe (pid 40)", out.getvalue())
        self.assertIn("game: Longshot.exe pid 41 under job fps", out.getvalue())
        self.assertIn("a build outside the queue: pid 50", out.getvalue())

    def test_builds_outside(self):
        self.assertEqual(q.heavy_procs(self.s), [50, 53])
        self.assertEqual(q.heavy_procs(self.s, procs.tree(60)), [50], "a job's tree is its own")

    def test_tree(self):
        self.assertEqual(sorted(procs.tree(60)), [53, 60, 61], "61's 62 is older than 61: a pid used again")


@unittest.skipUnless(os.name == "nt", "Windows' processes")
class WindowsPlayersReal(unittest.TestCase):
    """Real processes: a copy of ping.exe named longshot.exe, with and without LONGSHOT_JOB, read through Toolhelp and PEB"""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.exe = os.path.join(self.d, "longshot.exe")
        shutil.copy(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "PING.EXE"), self.exe)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        shutil.rmtree(self.d, ignore_errors=True)

    def start(self, job=None, args=("-n", "60", "127.0.0.1")):
        env = {k: v for k, v in os.environ.items() if k != "LONGSHOT_JOB"}
        if job:
            env["LONGSHOT_JOB"] = job
        p = subprocess.Popen([self.exe, *args], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p.pid

    def test_a_game_and_a_jobs_game(self):
        mine, jobs = self.start(), self.start(job="probe")
        time.sleep(0.5)
        s = dict(q.DEFAULTS)
        games = {g["pid"]: g for g in q.game_procs(s)}
        self.assertEqual((games[mine]["job"], games[jobs]["job"]), ("", "probe"))
        self.assertEqual(procs.argv_of(jobs)[1:], ["-n", "60", "127.0.0.1"])
        with mock.patch.dict(os.environ, {"LONGSHOT_QUEUE_PLAYING_FILE": ""}):
            self.assertTrue(q.user_playing(s))
        self.assertIn(jobs, procs.tree(os.getpid()), "the test's own children are in its tree")

    def test_a_build_outside_the_queue(self):
        script = os.path.join(self.d, "nx2", "build.py")
        os.makedirs(os.path.dirname(script))
        with open(script, "w") as f:
            f.write("import time\ntime.sleep(60)\n")
        p = subprocess.Popen([sys.executable, "-I", script])
        self.procs.append(p)
        time.sleep(0.5)
        self.assertIn(p.pid, q.heavy_procs(dict(q.DEFAULTS)))
        self.assertNotIn(p.pid, q.heavy_procs(dict(q.DEFAULTS), procs.tree(os.getpid())))


@unittest.skipUnless(os.name == "nt", "Windows' job object")
class WindowsTree(unittest.TestCase):
    """On Windows a job's command and what it starts end with the job (a real queue in a temporary folder): cancel ends the
    command's own children too, so does a runner killed outright (its job object), and a command that ends by itself leaves
    what it started running. Before the job object a cancelled job's children ran on: builds and games beside the next job"""
    GRAND = ("import os, sys, time; open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid())); "
             "os.replace(sys.argv[1] + '.tmp', sys.argv[1]); time.sleep(120)")

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = dict(os.environ, LONGSHOT_QUEUE_DIR=os.path.join(self.d, "q"), LONGSHOT_QUEUE_STATE=os.path.join(self.d, "s"),
                        LONGSHOT_QUEUE_SCOPE="0", LONGSHOT_QUEUE_MIN_FREE_GB="0", LONGSHOT_QUEUE_MAX_PRESSURE="100",
                        LONGSHOT_QUEUE_MAX_SWAP_GB="100000")
        for k in ("LONGSHOT_JOB",):
            self.env.pop(k, None)
        self.pidfile = os.path.join(self.d, "grandchild")
        self.grand = None

    def tearDown(self):
        if self.grand and procs._win_start(self.grand) is not None:
            subprocess.run(["taskkill", "/F", "/PID", str(self.grand)], capture_output=True)
        subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", self.d], capture_output=True)

    def start(self, waits):
        """A runner whose command starts a grandchild, then waits for it (waits) or ends at once; the grandchild's pid"""
        inner = "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', %r, %r])%s" % (
            self.GRAND, self.pidfile, "; p.wait()" if waits else "")
        runner = subprocess.Popen([sys.executable, "-I", SCRIPT, "queue", "run", "tree", "--mode", "light", "--",
                                   sys.executable, "-c", inner], env=self.env, stderr=subprocess.DEVNULL)
        for _ in range(200):
            if os.path.exists(self.pidfile):
                break
            time.sleep(0.1)
        with open(self.pidfile) as f:
            self.grand = int(f.read())
        return runner

    def gone(self, pid):
        for _ in range(50):
            if procs._win_start(pid) is None:
                return True
            time.sleep(0.1)
        return False

    def test_cancel_ends_the_commands_children(self):
        runner = self.start(waits=True)
        subprocess.run([sys.executable, "-I", SCRIPT, "queue", "cancel", "tree"], env=self.env, capture_output=True, check=True)
        runner.wait(20)
        self.assertTrue(self.gone(self.grand), "the cancelled job's grandchild still runs")

    def test_a_runner_killed_outright_ends_them(self):
        runner = self.start(waits=True)
        runner.kill()   # (TerminateProcess: no finally runs, as cancel's os.kill did; only the job object is left to act)
        runner.wait(20)
        self.assertTrue(self.gone(self.grand), "a killed runner's grandchild still runs")

    def test_a_command_that_ends_leaves_what_it_started(self):
        runner = self.start(waits=False)
        self.assertEqual(runner.wait(30), 0)
        time.sleep(1)
        self.assertIsNotNone(procs._win_start(self.grand), "the job's end took what its command left running")


class GpuHeat(unittest.TestCase):
    """A timed run's noise says how hot the GPU got and in how many of its samples a card was slowed for heat"""

    # (at each sample, each card's temperature and its clocks' reasons, NVML's bits: 0x20 the software's thermal slowdown,
    # 0x40 the hardware's, 0x1 idle, 0x4 the power cap)
    SAMPLES = [[(81, 0x0)], [(88, 0x20)], [(89, 0x40 | 0x4)], [(76, 0x1)], [(84, 0x4)], [(70, 0x8)]]

    @staticmethod
    def library():
        lib = mock.Mock()
        lib.nvmlInit_v2.return_value = 0
        lib.nvmlDeviceGetCount_v2.side_effect = lambda n: setattr(n._obj, "value", 2) or 0
        lib.nvmlDeviceGetHandleByIndex_v2.side_effect = lambda i, h: setattr(h._obj, "value", i + 1) or 0
        lib.nvmlDeviceGetTemperature.side_effect = lambda h, sensor, t: setattr(t._obj, "value", 90) or 0
        lib.nvmlDeviceGetCurrentClocksThrottleReasons.side_effect = lambda h, why: setattr(why._obj, "value", 0x20) or 0
        return lib

    def test_samples(self):
        self.assertEqual(q.gpu_heat(self.SAMPLES), {"gpu_temp_max": 89, "gpu_samples": 6, "gpu_slowed_for_heat": 2})
        self.assertIsNone(q.gpu_heat([]))   # (no card read: nothing to say, which is not a cool GPU)
        self.assertIsNone(q.gpu_heat([[], []]))
        # (two cards: a sample counts once when either is slowed; a sample with no reading is not counted)
        two = [[(60, 0x0), (85, 0x20)], [(62, 0x0), (80, 0x0)], []]
        self.assertEqual(q.gpu_heat(two), {"gpu_temp_max": 85, "gpu_samples": 2, "gpu_slowed_for_heat": 1})

    def test_one_slowed_sample_is_said(self):
        # (one sample slowed for heat among 201, a run of about 17 minutes: the history and the run's end must say so)
        heat = q.gpu_heat([[(70, 0x0)]] * 200 + [[(88, 0x20)]])
        self.assertTrue(heat["gpu_slowed_for_heat"], "a run with a sample slowed for heat reads as never slowed: %s" % heat)
        self.assertEqual(heat, {"gpu_temp_max": 88, "gpu_samples": 201, "gpu_slowed_for_heat": 1})

    def test_record(self):
        n = q.Noise()
        self.assertEqual(set(n.record()), {"cpu_pressure_max", "load_max", "builds_outside"})
        n.heat += self.SAMPLES[:2]
        self.assertEqual(n.record(), dict(q.Noise().record(), gpu_temp_max=88, gpu_samples=2, gpu_slowed_for_heat=1))

    def test_watch_starts_no_process(self):
        # (the sampling loop, as the worker process runs it, reads the cards until it is stopped and starts no process
        # of its own; without the library nothing is read, and nothing waits)
        n, stop = q.Noise(), threading.Event()
        started = AssertionError("the sampling loop started a process")
        lib = self.library()
        with mock.patch.object(ctypes, "CDLL", return_value=lib), \
                mock.patch.object(q, "GPU_HEAT_EVERY", 0.05), \
                mock.patch.object(q.subprocess, "run", side_effect=started), \
                mock.patch.object(q.subprocess, "Popen", side_effect=started):
            t = threading.Thread(target=q._watch_heat, args=(n, stop))
            t.start()
            deadline = time.time() + 30
            while not n.heat and time.time() < deadline:
                time.sleep(0.05)
            stop.set()
            t.join(30)
        self.assertFalse(t.is_alive())
        self.assertTrue(n.heat)
        self.assertTrue(all(cards == [(90, 0x20), (90, 0x20)] for cards in n.heat))
        lib.nvmlShutdown.assert_called_once_with()
        self.assertEqual(n.record(), dict(q.Noise().record(), gpu_temp_max=90, gpu_samples=len(n.heat),
                                          gpu_slowed_for_heat=len(n.heat)))
        n = q.Noise()
        with mock.patch.object(q, "nvml_reader", return_value=None):
            q._watch_heat(n, threading.Event())
        self.assertEqual(n.heat, [])

    def test_partial_card_readings(self):
        lib = self.library()
        lib.nvmlDeviceGetCurrentClocksThrottleReasons.side_effect = lambda h, why: 3 if h.value == 1 else 0
        lib.nvmlDeviceGetTemperature.side_effect = lambda h, sensor, t: (setattr(t._obj, "value", 90) or 0) if h.value == 1 else 3
        with mock.patch.object(ctypes, "CDLL", return_value=lib):
            read, shutdown = q.nvml_reader()
            try:
                self.assertEqual(read(), [(90, None), (None, 0)])
                self.assertEqual(q.gpu_heat([read()]), {"gpu_temp_max": 90, "gpu_samples": 1,
                                                       "gpu_slowed_for_heat": 0, "gpu_incomplete_samples": 1})
            finally:
                shutdown()
        lib.nvmlShutdown.assert_called_once_with()

    def test_setup_shuts_down(self):
        for failure in ("count", "empty", "handles"):
            with self.subTest(failure=failure):
                lib = self.library()
                if failure == "count":
                    lib.nvmlDeviceGetCount_v2.side_effect = lambda n: 1
                elif failure == "empty":
                    lib.nvmlDeviceGetCount_v2.side_effect = lambda n: 0
                else:
                    lib.nvmlDeviceGetHandleByIndex_v2.side_effect = lambda i, h: 1
                with mock.patch.object(ctypes, "CDLL", return_value=lib):
                    self.assertIsNone(q.nvml_reader())
                lib.nvmlShutdown.assert_called_once_with()

    @staticmethod
    def watcher(alive, exitcode=0):
        """A _HeatWatcher over a stand-in process (is_alive answers alive in turn) and one published sample"""
        ctx = mock.Mock()
        shared = [0] * 9
        receiver, sender = mock.Mock(), mock.Mock()
        process = ctx.Process.return_value
        ctx.Array.return_value = shared
        ctx.Pipe.return_value = (receiver, sender)
        process.is_alive.side_effect = alive
        process.exitcode = exitcode
        with mock.patch.object(q.multiprocessing, "get_context", return_value=ctx):
            watcher = q._HeatWatcher()
        q._HeatSamples(shared).append([(90, 0x20), (None, 0)])
        return watcher, process, sender

    def test_worker_stops_before_publishing(self):
        # (killed after terminate failed: the sample it published is kept, and the record says it was killed)
        watcher, process, sender = self.watcher([True, True, False], exitcode=-9)
        noise = q.Noise()
        watcher.stop(noise)
        self.assertEqual(noise.record(), dict(q.Noise().record(), gpu_temp_max=90, gpu_samples=1,
                                              gpu_slowed_for_heat=1, gpu_incomplete_samples=1, gpu_monitor="killed"))
        self.assertEqual(process.join.call_args_list, [mock.call(1), mock.call(1), mock.call(1)])
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        process.close.assert_called_once_with()
        watcher.stop(noise)
        sender.close.assert_called_once_with()

    def test_worker_that_survives_the_kill(self):
        # (a driver call it cannot leave: stop escalates once and does not raise, the record says the worker was not
        # stopped, and a second stop does nothing)
        watcher, process, sender = self.watcher(lambda: True, exitcode=None)
        noise = q.Noise()
        watcher.stop(noise)
        self.assertEqual(noise.record(), dict(q.Noise().record(), gpu_temp_max=90, gpu_samples=1,
                                              gpu_slowed_for_heat=1, gpu_incomplete_samples=1, gpu_monitor="not stopped"))
        watcher.stop(noise)
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        self.assertEqual(process.join.call_count, 3)
        process.close.assert_not_called()   # (close() refuses a live process)
        sender.close.assert_called_once_with()

    def test_worker_that_failed(self):
        # (it ended by itself, not with status 0, after one sample: kept, and marked so it does not read as a whole run)
        watcher, process, _ = self.watcher(lambda: False, exitcode=1)
        noise = q.Noise()
        watcher.stop(noise)
        self.assertEqual(noise.record(), dict(q.Noise().record(), gpu_temp_max=90, gpu_samples=1, gpu_slowed_for_heat=1,
                                              gpu_incomplete_samples=1, gpu_monitor="failed (exit code 1)"))
        process.terminate.assert_not_called()
        # (status 0: a normal end, nothing added)
        watcher, process, _ = self.watcher(lambda: False, exitcode=0)
        noise = q.Noise()
        watcher.stop(noise)
        self.assertNotIn("gpu_monitor", noise.record())


class GpuHeatRun(unittest.TestCase):
    """run() around the heat worker, with a real command and ticket: the worker is optional to the timed command, and
    the command and its ticket are dealt with whatever the worker does"""

    def run_timed(self, watcher, seconds=0.0, popen=None):
        with tempfile.TemporaryDirectory() as d:
            env = q.without_queue_vars(os.environ)
            env.update(LONGSHOT_QUEUE_DIR=os.path.join(d, "q"), LONGSHOT_QUEUE_STATE=os.path.join(d, "s"),
                       LONGSHOT_QUEUE_SCOPE="0", LONGSHOT_QUEUE_MIN_FREE_GB="0", LONGSHOT_QUEUE_MAX_PRESSURE="100",
                       LONGSHOT_QUEUE_MAX_SWAP_GB="100000")
            out = {"said": [], "children": []}
            real_popen = subprocess.Popen

            def started(*a, **k):   # (each command kept, to see it ended)
                out["children"].append((popen or real_popen)(*a, **k))
                return out["children"][-1]
            cmd = [sys.executable, "-I", "-c", "import time; time.sleep(%r)" % seconds]
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(q, "_HeatWatcher", watcher), \
                    mock.patch.object(q, "user_playing", return_value=False), \
                    mock.patch.object(q, "heavy_procs", return_value=[]), \
                    mock.patch.object(q, "memory_short", return_value=None), \
                    mock.patch.object(q, "say", side_effect=out["said"].append), \
                    mock.patch.object(q.subprocess, "Popen", side_effect=started):
                try:
                    out["rc"] = q.run("heat", "timing", cmd, environ=env, s=q.settings(env), cwd=d)
                except BaseException as e:   # (KeyboardInterrupt too: a cancel)
                    out["error"] = e
            try:
                out["ended"] = [c.poll() is not None for c in out["children"]]
            finally:
                for c in out["children"]:   # (a command a broken run left running)
                    if c.poll() is None:
                        c.kill()
                        c.wait(30)
            out["tickets"] = [f for f in os.listdir(os.path.join(d, "q")) if f.endswith(".json")]
            history = os.path.join(d, "s", "history.jsonl")
            with open(history, encoding="utf-8") if os.path.exists(history) else io.StringIO() as f:
                out["history"] = [json.loads(line) for line in f]
            return out

    def test_worker_that_cannot_start(self):
        # (at a process limit, say: the command runs to its end without GPU readings, and the history says why)
        out = self.run_timed(mock.Mock(side_effect=OSError("no more processes")), seconds=0.5)
        self.assertEqual(out.get("rc"), 0, out)
        self.assertTrue(out["ended"] and all(out["ended"]), out)
        self.assertEqual(out["tickets"], [])
        self.assertEqual(out["history"][0]["noise"].get("gpu_monitor"), "not started", out)
        self.assertTrue(any("did not start" in m for m in out["said"]), out["said"])

    def test_cancel_with_a_worker_whose_stop_fails(self):
        # (a cancel while the command runs, and a worker stop that raises: the command is still ended and the ticket
        # removed, the error passed on)
        class Broken:
            def stop(self, noise):
                raise RuntimeError("GPU heat worker did not stop")

        class Interrupted(subprocess.Popen):
            def wait(self, timeout=None):
                if timeout is None:
                    raise KeyboardInterrupt
                return super().wait(timeout)
        out = self.run_timed(Broken, seconds=60, popen=Interrupted)
        self.assertIsInstance(out.get("error"), RuntimeError, out)
        self.assertTrue(out["ended"] and all(out["ended"]), "the cancelled command was left running")
        self.assertEqual(out["tickets"], [], "the cancelled run's ticket was left")

    def test_success_with_a_worker_whose_stop_fails(self):
        # (the command ends with status 0, then terminating its worker raises an OS error: the run returns the
        # command's status, writes its history line with the worker's last complete reading and a gpu_monitor mark,
        # and removes the ticket)
        watcher, process, _ = GpuHeat.watcher(lambda: True)   # (made here: run_timed stands it in for _HeatWatcher)
        process.terminate.side_effect = OSError(5, "Access is denied")
        out = self.run_timed(lambda: watcher, seconds=0.5)
        self.assertEqual(out.get("rc"), 0, out)
        self.assertTrue(out["ended"] and all(out["ended"]), out)
        self.assertEqual(out["tickets"], [], "the run's ticket was left")
        self.assertEqual(len(out["history"]), 1, out)
        noise = out["history"][0]["noise"]
        self.assertEqual(out["history"][0]["status"], 0)
        self.assertEqual({k: v for k, v in noise.items() if k.startswith("gpu_")},
                         {"gpu_temp_max": 90, "gpu_samples": 1, "gpu_slowed_for_heat": 1, "gpu_incomplete_samples": 1,
                          "gpu_monitor": "stop failed (OSError: [Errno 5] Access is denied)"})
        self.assertTrue(any("stop failed" in m for m in out["said"]), out["said"])
        process.close.assert_not_called()   # (its state unknown: close() refuses a live process)

    def test_real_worker(self):
        # (the worker process itself, spawned and stopped around a 10 s command, past its first reading about 5 s after
        # it has started: the command's status, its ticket removed, a normal end, so no gpu_monitor, and readings when
        # this PC has an NVIDIA adapter NVML can read, none when it has not)
        reader = q.nvml_reader()
        if reader:
            reader[1]()
        out = self.run_timed(q._HeatWatcher, seconds=10)
        self.assertEqual(out.get("rc"), 0, out)
        self.assertEqual(out["tickets"], [])
        noise = out["history"][0]["noise"]
        self.assertNotIn("gpu_monitor", noise, out)
        if reader:
            self.assertGreaterEqual(noise.get("gpu_samples", 0), 1, out)
            self.assertIn("gpu_slowed_for_heat", noise, out)
        else:
            self.assertNotIn("gpu_samples", noise, out)


if __name__ == "__main__":
    unittest.main()
