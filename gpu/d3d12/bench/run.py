"""Runs a dxbench phase to its end: a crash or a hang at job N is written down and the run goes on from N+1.

    python -I run.py translate|pso <dxbench.exe> <spvdir> <outdir> [--start N] [--hang S] -- [dxbench options...]
"""
import os
import queue
import subprocess
import sys
import threading
import time

HEAD = {
    "translate": "n\tprog\tkind\twhy\tstage\tspv_words\troute\tstep\tattempt\tok\tms\tbytes\terror\n",
    "pso": "n\tprog\tkind\twhy\tstage\troute\tattempt\tok\tms\tpartner_ms\terror\n",
}


def main():
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        extra = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    phase, exe, spvdir, outdir = argv[:4]
    start = int(argv[argv.index("--start") + 1]) if "--start" in argv else 0
    hang = float(argv[argv.index("--hang") + 1]) if "--hang" in argv else 300.0
    os.makedirs(outdir, exist_ok=True)
    tsv = os.path.join(outdir, phase + ".tsv")
    if start == 0:
        with open(tsv, "w", encoding="utf-8", newline="\n") as f:
            f.write(HEAD[phase])
    stops = open(os.path.join(outdir, phase + "_stops.tsv"), "a", encoding="utf-8", newline="\n")
    t_all = time.monotonic()
    while True:
        cmd = [exe, phase, spvdir, outdir, "--start", str(start)] + extra
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        lines = queue.Queue()

        def pump():
            for line in p.stdout:
                lines.put(line)
            lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        last, done, why = None, False, None
        while True:
            try:
                line = lines.get(timeout=hang)
            except queue.Empty:
                p.kill()
                why = "hang (no output for %.0f s)" % hang
                break
            if line is None:
                break
            line = line.rstrip("\n")
            if line.startswith("@done"):
                done = True
            elif line.startswith("@"):
                head, _, rest = line[1:].partition(" ")
                last = (int(head), rest)
                print(line, flush=True)
            else:
                print("  " + line[:300], flush=True)
        rc = p.wait()
        if done and rc == 0:
            break
        if why is None:
            why = "exit 0x%08x" % (rc & 0xFFFFFFFF)
        if last is None:
            print("stopped before its first job: %s" % why, flush=True)
            sys.exit(1)
        stops.write("%d\t%s\t%s\n" % (last[0], last[1], why))
        stops.flush()
        print("  stopped at %d (%s): %s; going on from %d" % (last[0], last[1], why, last[0] + 1), flush=True)
        start = last[0] + 1
    print("done in %.1f s" % (time.monotonic() - t_all), flush=True)


if __name__ == "__main__":
    main()
