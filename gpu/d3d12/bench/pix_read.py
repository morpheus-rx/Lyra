"""Reads a PIX timing capture of the game: where the GPU idles, and what the threads that submit did meanwhile
(docs/d3d12-tools.md section 5.1).

    python -I pix_read.py <capture.wpix> <folder> [--pix <PIX's folder>] [--report-only]

It runs PIX's PixTimingCapturesMcp.exe (an MCP server on stdin and stdout) on the capture and exports into <folder> every GPU
work item of the game's busiest queue, and the D3D12 calls, CPU samples and stacks of each thread of the game that made D3D12
calls. The folder is made from the game: it stays on the PC. Then it prints:
  - the GPU's busy time, by call (time where items overlap split between them);
  - frames from one Present call to the next, the GPU's idle in each, and the gaps between its busy spans, by size;
  - each gap of 0.1 ms or more: inside one submit or between two, and whether the next submit's last call came after the
    GPU went idle (its recording late) or before (a recorded list held back);
  - each thread's CPU samples in those gaps and outside them, by what is on the stack: our back end (longshot_d3d12) or what
    it calls (the D3D12 runtime and the driver, the C runtime, a wait), or the game's code (longshot.exe), or other.
"""
import argparse
import bisect
import collections
import csv
import glob
import json
import os
import queue
import statistics
import subprocess
import threading

WINDOW_MS = 500   # (a query's time window: few enough rows in each for one answer)


class Mcp:
    """One session with a stdio MCP server"""

    def __init__(self, exe, err_path):
        self.err = open(err_path, "ab")
        self.proc = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.last = 0
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "pix_read", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _send(self, msg):
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _request(self, method, params):
        self.last += 1
        want = self.last
        self._send({"jsonrpc": "2.0", "id": want, "method": method, "params": params})
        while True:
            line = self.lines.get(timeout=900)
            if line is None:
                raise SystemExit("PixTimingCapturesMcp.exe ended")
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == want and ("result" in m or "error" in m):
                return m

    def call(self, name, **args):
        """A tool's answer, parsed; a list written to a file (its 'path') is read back"""
        m = self._request("tools/call", {"name": name, "arguments": args})
        if "error" in m:
            raise SystemExit("%s: %s" % (name, m["error"]))
        text = "".join(c.get("text", "") for c in m["result"].get("content", []))
        if m["result"].get("isError"):
            raise SystemExit("%s: %s" % (name, text))
        if not text.strip():   # (a query that found nothing answers nothing)
            return {"totalCount": 0, "items": []}
        r = json.loads(text)
        if isinstance(r, dict) and "path" in r and "items" not in r and r.get("format") == "json":
            with open(r["path"], encoding="utf-8-sig") as f:
                full = json.load(f)
            r["items"] = full["items"] if isinstance(full, dict) else full
        return r

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def newest_pix():
    root = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Microsoft PIX")
    versions = sorted(os.listdir(root), key=lambda v: [int(x) if x.isdigit() else x for x in v.split(".")])
    return os.path.join(root, versions[-1])


def export(capture, out, pix):
    os.makedirs(os.path.join(out, "work"), exist_ok=True)
    os.makedirs(os.path.join(out, "calls"), exist_ok=True)
    s = Mcp(os.path.join(pix, "PixTimingCapturesMcp.exe"), os.path.join(out, "server.err"))
    s.call("tc_open_capture", filePath=os.path.abspath(capture))
    s.call("tc_set_response_options", outputDirectory=os.path.abspath(out))
    man = s.call("tc_get_capture_manifest")
    for c in ("gpu", "cpu.sampling", "cpu.timeline"):
        s.call("tc_set_category_enabled", category=c, enabled=True)
    pid, dur = man["titleProcessId"], man["durationMs"]
    queues = [q for q in s.call("tc_query_api_queues")["items"] if q["processId"] == pid]
    q = max(queues, key=lambda q: q["gpuWorkItemCount"])
    threads = [t for t in s.call("tc_query_threads", processId=pid, maxItems=100000)["items"] if t["apiMarkerCount"]]
    windows = [(k * WINDOW_MS, (k + 1) * WINDOW_MS) for k in range(int(dur // WINDOW_MS) + 1)]
    cut = 0
    for level in range(q["maxGpuWorkLevel"] + 1):
        for k, (a, b) in enumerate(windows):
            r = s.call("tc_query_gpu_work_in_api_queue", apiQueueId=q["apiQueueId"], parallelLevel=level, startMs=a, endMs=b,
                       maxItems=100000, outputPath="work/L%02d-w%02d.csv" % (level, k))
            cut += bool(r.get("truncated"))
    samples = []
    for t in threads:
        for k, (a, b) in enumerate(windows):
            r = s.call("tc_query_api_markers_in_range", procThreadId=t["procThreadId"], startMs=a, endMs=b, maxItems=100000,
                       outputPath="calls/t%d-w%02d.csv" % (t["threadId"], k))
            cut += bool(r.get("truncated"))
        offset = 0
        while True:
            r = s.call("tc_query_cpu_samples_in_thread", procThreadId=t["procThreadId"], startMs=0, endMs=dur + 1,
                       offset=offset, limit=10000, includeStackId=True)
            samples += r["items"]
            offset += r["returnedCount"]
            if not r.get("hasMore"):
                break
    first = {}
    for x in samples:
        if x.get("stackId") and x["stackId"] not in first:
            first[x["stackId"]] = {"stackId": x["stackId"], "processId": x["processId"], "timeNs": x["timeNs"]}
    todo, stacks = list(first.values()), {}
    for i in range(0, len(todo), 500):
        for it in s.call("tc_query_stacks", stacks=todo[i:i + 500])["items"]:
            stacks[it["stackId"]] = [fr.get("module") or "?" for fr in it.get("userFrames", [])]
    s.close()
    info = {"manifest": man, "queue": q, "threads": [{k: t[k] for k in ("threadId", "name", "apiMarkerCount", "sampleCount")}
                                                     for t in threads], "truncated_queries": cut}
    with open(os.path.join(out, "export.json"), "w", encoding="utf-8") as f:
        json.dump({"info": info, "samples": samples, "stacks": stacks}, f)


def rows(pattern):
    for f in sorted(glob.glob(pattern)):
        with open(f, encoding="utf-8-sig", newline="") as fh:
            yield from csv.DictReader(fh)


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0


def kind(mods):
    """what a sample's stack (innermost first) was doing"""
    if not mods:
        return "no stack"
    if "longshot_d3d12" in mods:
        top = mods[0]
        if top == "longshot_d3d12":
            return "ours: the back end"
        if top in ("D3D12Core", "d3d12", "dxgi") or top.startswith("igd"):
            return "ours: D3D12 and the driver"
        if top in ("ntdll", "KernelBase", "kernel32", "win32u"):
            return "ours: a wait or the system"
        if top in ("ucrtbase", "msvcrt"):
            return "ours: the C runtime"
        if top == "longshot":
            return "ours: calls into the host"
        return "ours: " + top
    if "longshot" in mods:
        return "the game's code (longshot.exe)"
    return "other: " + mods[0]


def report(out):
    with open(os.path.join(out, "export.json"), encoding="utf-8") as f:
        ex = json.load(f)
    info, samples, stacks = ex["info"], ex["samples"], {int(k): v for k, v in ex["stacks"].items()}
    man = info["manifest"]
    print("capture: %.0f ms, lost ETW events %d, buffers %d; queries cut short: %d" % (
        man["durationMs"], man["lostEtwEvents"], man["lostEtwBuffers"], info["truncated_queries"]))
    work = {int(r["gpuWorkId"]): r for r in rows(os.path.join(out, "work", "*.csv"))}
    calls = {int(r["apiMarkerId"]): r for r in rows(os.path.join(out, "calls", "*.csv"))}
    items = sorted(((int(r["startTimeNs"]), int(r["endTimeNs"]), r) for r in work.values()), key=lambda x: x[0])
    print("GPU work items %d, D3D12 calls %d" % (len(items), len(calls)))
    # (by call: each slice of time shared by the items running in it)
    by_name = collections.defaultdict(lambda: [0, 0.0])
    events = collections.defaultdict(lambda: ([], []))
    for i, (s, e, r) in enumerate(items):
        by_name[r["name"]][0] += 1
        events[s][0].append(i)
        events[e][1].append(i)
    running, prev = set(), None
    for t in sorted(events):
        if prev is not None and running:
            share = (t - prev) / len(running)
            for i in running:
                by_name[items[i][2]["name"]][1] += share
        for i in events[t][1]:
            running.discard(i)
        for i in events[t][0]:
            if items[i][1] > t:
                running.add(i)
        prev = t
    busy = []
    for s, e, _ in items:
        if busy and s <= busy[-1][1]:
            busy[-1][1] = max(busy[-1][1], e)
        else:
            busy.append([s, e])
    total = sum(e - s for s, e in busy)
    span = busy[-1][1] - busy[0][0]
    print("GPU busy %.1f ms of the %.1f its work spans (%.1f %%)" % (total / 1e6, span / 1e6, 100 * total / span))
    for n, (c, t) in sorted(by_name.items(), key=lambda x: -x[1][1])[:10]:
        print("  %-24s %7d calls  %7.1f ms  %4.1f %%" % (n, c, t / 1e6, 100 * t / total))
    # (frames: from one Present call to the next)
    presents = sorted(int(r["timeNs"]) for r in calls.values() if r["name"] == "Present")
    frames = list(zip(presents, presents[1:]))
    idle = []
    starts = [s for s, _ in busy]
    for f0, f1 in frames:
        i, b = max(0, bisect.bisect_right(starts, f0) - 1), 0
        while i < len(busy) and busy[i][0] < f1:
            b += max(0, min(busy[i][1], f1) - max(busy[i][0], f0))
            i += 1
        idle.append(f1 - f0 - b)
    if frames:
        lengths = [b - a for a, b in frames]
        print("frames %d: %.2f ms median (%.1f fps); GPU idle a frame %.2f ms median, %.2f p90" % (
            len(frames), statistics.median(lengths) / 1e6, 1e9 * len(frames) / (presents[-1] - presents[0]),
            statistics.median(idle) / 1e6, pct(idle, 0.9) / 1e6))
    gaps = [(b[0] - a[1], a[1], b[0]) for a, b in zip(busy, busy[1:])]
    for lo, hi in ((0, 1e5), (1e5, 5e5), (5e5, 2e6), (2e6, 1e15)):
        sel = [g for g, _, _ in gaps if lo <= g < hi]
        print("  gaps of %.1f to %s ms: %5d, %7.1f ms" % (lo / 1e6, "%.1f" % (hi / 1e6) if hi < 1e15 else "more", len(sel),
                                                          sum(sel) / 1e6))
    # (the submits: their GPU span, and their calls' last time on the CPU)
    subs = collections.defaultdict(lambda: [1 << 62, 0, 0])
    for s, e, r in items:
        x = subs[int(r["executionId"])]
        x[0], x[1] = min(x[0], s), max(x[1], e)
        c = calls.get(int(r["apiMarkerId"]))
        if c:
            x[2] = max(x[2], int(c["timeNs"]))
    first_of = {}
    for eid, (s, _, _) in subs.items():
        first_of.setdefault(s, eid)
    end_of = {}
    for s, e, r in items:
        end_of[e] = int(r["executionId"])
    late = held = inside = 0
    late_ms = held_ms = inside_ms = 0.0
    after = []
    for g, e0, s1 in gaps:
        if g < 1e5:
            continue
        nxt = first_of.get(s1)
        if nxt is None or end_of.get(e0) == nxt:
            inside += 1
            inside_ms += g
        elif subs[nxt][2] > e0:
            late += 1
            late_ms += g
            after.append(s1 - subs[nxt][2])
        else:
            held += 1
            held_ms += g
    print("gaps of 0.1 ms or more: %d inside a submit (%.1f ms); between submits, the next still being recorded when the GPU "
          "went idle %d (%.1f ms), recorded before %d (%.1f ms)" % (inside, inside_ms / 1e6, late, late_ms / 1e6, held,
                                                                    held_ms / 1e6))
    if after:
        print("  a late submit's first work began %.3f ms (median) after its last call" % (statistics.median(after) / 1e6))
    # (the threads' samples, in the gaps of 0.1 ms or more and outside them)
    big = [(e0, s1) for g, e0, s1 in gaps if g >= 1e5]
    big_starts = [a for a, _ in big]
    names = {t["threadId"]: "thread %d (%s)" % (t["threadId"], t["name"] or "no name") for t in info["threads"]}
    tab = collections.defaultdict(collections.Counter)
    for x in samples:
        t = x["timeNs"]
        if not busy[0][0] <= t < busy[-1][1]:
            continue
        i = bisect.bisect_right(big_starts, t) - 1
        where = "GPU idle" if i >= 0 and big[i][0] <= t < big[i][1] else "GPU busy"
        tab[(names.get(x["threadId"], x["threadId"]), where)][kind(stacks.get(x.get("stackId"), []))] += 1
    for key in sorted(tab):
        c = tab[key]
        n = sum(c.values())
        print("%s, %s: %d samples (1 kHz)" % (key[0], key[1], n))
        for k, v in c.most_common(7):
            print("   %-36s %5d  %4.1f %%" % (k, v, 100 * v / n))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("capture")
    p.add_argument("folder")
    p.add_argument("--pix", default=None, help="PIX's folder (default: the newest in Program Files)")
    p.add_argument("--report-only", action="store_true", help="the folder's export again, without PIX")
    a = p.parse_args()
    if not a.report_only:
        export(a.capture, a.folder, a.pix or newest_pix())
    report(a.folder)


if __name__ == "__main__":
    main()
