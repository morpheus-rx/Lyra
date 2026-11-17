"""Summarizes dxbench's translate.tsv / pso.tsv (+ *_stops.tsv): success per route and stage, why it failed, and times.

    python -I summarize.py translate|pso <outdir>
"""
import collections
import csv
import re
import statistics
import sys


def pct(v, p):
    if not v:
        return float("nan")
    v = sorted(v)
    return v[min(len(v) - 1, int(round(p / 100.0 * (len(v) - 1))))]


def reason(err):
    e = re.sub(r"0x[0-9a-fA-F]+", "0x?", err)
    e = re.sub(r"%[0-9]+", "%n", e)
    e = re.sub(r"#[0-9]+", "#n", e)
    e = re.sub(r"\b[0-9]+\b", "n", e)
    e = re.sub(r"[A-Za-z]:[/\\][^ :]*", "<path>", e)
    return e[:160]


def rows(path):
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def stops(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                n, what, why = line.rstrip("\n").split("\t")
                out[int(n)] = (what, why)
    except FileNotFoundError:
        pass
    return out


def translate(outdir):
    r = rows(outdir + "/translate.tsv")
    st = stops(outdir + "/translate_stops.tsv")
    jobs = collections.OrderedDict()   # n -> {stage, route, steps: {step: [(ok, ms, bytes, err)]}}
    for x in r:
        j = jobs.setdefault(int(x["n"]), {"stage": x["stage"], "route": x["route"], "kind": x["kind"], "words": int(x["spv_words"]), "steps": {}})
        j["steps"].setdefault(x["step"], []).append((x["ok"] == "1", float(x["ms"]), int(x["bytes"]), x["error"]))
    final = {"m": ("convert", "sign"), "x": ("spirv-cross", "dxc")}
    table = collections.defaultdict(lambda: collections.Counter())
    reasons = collections.defaultdict(collections.Counter)
    times = collections.defaultdict(list)   # (route, stage, step) -> min ms per job
    total = collections.defaultdict(list)   # (route, stage) -> sum of min ms over steps, for jobs that got through
    sizes = collections.defaultdict(list)
    for n, j in jobs.items():
        key = (j["route"], j["stage"])
        ok_all = True
        tsum = 0.0
        for step in final[j["route"]]:
            a = j["steps"].get(step)
            if not a:
                ok_all = False
                break
            if not all(ok for ok, _, _, _ in a):
                ok_all = False
                reasons[(j["route"], step)][reason(next(e for ok, _, _, e in a if not ok))] += 1
                table[key]["fail:" + step] += 1
                break
            m = min(ms for _, ms, _, _ in a)
            times[(j["route"], j["stage"], step)].append(m)
            tsum += m
        if ok_all:
            table[key]["ok"] += 1
            total[key].append(tsum)
            sizes[key].append(j["steps"][final[j["route"]][-1]][-1][2])
    for n, (what, why) in st.items():
        prog, stage, route = what.split(" ")
        table[(route, stage)]["stop:" + why.split(" (")[0]] += 1
    print("== per route and stage: jobs that reached DXIL (signed), and the others")
    for key in sorted(table):
        c = table[key]
        n = sum(c.values())
        print("  %s %-5s %3d/%3d ok   %s" % (key[0], key[1], c["ok"], n, ", ".join("%s %d" % (k, v) for k, v in sorted(c.items()) if k != "ok")))
    print("\n== time per job that got through (min of the attempts, ms): median / p90 / max; DXIL KB median")
    for key in sorted(total):
        v = total[key]
        print("  %s %-5s n=%3d  %8.1f %8.1f %8.1f   %6.1f KB" % (key[0], key[1], len(v), statistics.median(v), pct(v, 90), max(v),
                                                         statistics.median(sizes[key]) / 1024.0))
    print("\n== per step (ms): median / p90 / max")
    for key in sorted(times):
        v = times[key]
        print("  %s %-5s %-11s n=%3d  %8.1f %8.1f %8.1f" % (key[0], key[1], key[2], len(v), statistics.median(v), pct(v, 90), max(v)))
    print("\n== failure reasons")
    for k in sorted(reasons):
        print("  %s %s" % k)
        for why, c in reasons[k].most_common(12):
            print("    %3d  %s" % (c, why))


def pso(outdir):
    r = rows(outdir + "/pso.tsv")
    st = stops(outdir + "/pso_stops.tsv")
    first = {}
    second = {}
    for x in r:
        n = int(x["n"])
        (first if x["attempt"] == "0" else second)[n] = x
    table = collections.defaultdict(collections.Counter)
    t0 = collections.defaultdict(list)
    t1 = collections.defaultdict(list)
    reasons = collections.Counter()
    for n, x in first.items():
        key = (x["route"], x["stage"])
        if x["ok"] == "1":
            table[key]["ok"] += 1
            t0[key].append(float(x["ms"]))
            if n in second and second[n]["ok"] == "1":
                t1[key].append(float(second[n]["ms"]))
        else:
            table[key]["fail"] += 1
            reasons[(x["route"], x["stage"], reason(x["error"]))] += 1
    for n, (what, why) in st.items():
        prog, stage, route = what.split(" ")
        table[(route, stage)]["stop:" + why.split(" (")[0]] += 1
    print("== PSOs created (first attempt), per route and stage")
    for key in sorted(table):
        c = table[key]
        print("  %s %-5s %3d/%3d ok   %s" % (key[0], key[1], c["ok"], sum(c.values()), ", ".join("%s %d" % (k, v) for k, v in sorted(c.items()) if k != "ok")))
    print("\n== PSO create time, first attempt (ms): median / p90 / max / sum;  second attempt median")
    for key in sorted(t0):
        v = t0[key]
        s = t1.get(key) or [float("nan")]
        print("  %s %-5s n=%3d  %8.1f %8.1f %8.1f %9.1f   %8.1f" % (key[0], key[1], len(v), statistics.median(v), pct(v, 90), max(v), sum(v),
                                                             statistics.median(s)))
    print("\n== failure reasons")
    for (route, stage, why), c in reasons.most_common(20):
        print("  %3d  %s %s  %s" % (c, route, stage, why))


if __name__ == "__main__":
    {"translate": translate, "pso": pso}[sys.argv[1]](sys.argv[2])
