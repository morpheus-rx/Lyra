"""What a RenderDoc capture keeps of the Direct3D 12 back end's frame, and what RenderDoc can do with it (docs/d3d12-tools.md,
section 6). It runs in RenderDoc's UI process, before its window opens:

    RDC_CAPTURE=<file.rdc> RDC_OUT=<folder> [RDC_DUMP=<folder>] [RDC_PROBES=0] qrenderdoc.exe --python rdc_check.py

- RDC_DUMP: the RX_D3D12_DUMP_TARGETS folder of the same frame. Each target in it is saved as the replay leaves it at the
  frame's end (rdc_<address>_<width>x<height>_<resource>.dds), for rdc_compare.py.
- RDC_PROBES=0 leaves out the probes: a draw's and a dispatch's descriptors, pixel history, a shader stepped, the counters.

Writes <RDC_OUT>/report.json and report.txt, then ends the process. qrenderdoc's first-run question about analytics holds the
script until answered: answer it once in its window, or set "Analytics_TotalOptOut": true in %APPDATA%\\qrenderdoc\\UI.config.
Everything it writes is made from the game (names carry guest addresses): it stays on this PC.
"""
import json
import os
import re
import time
import traceback

import renderdoc as rd

OUT = os.environ.get("RDC_OUT", ".")
os.makedirs(OUT, exist_ok=True)
report = {}


def say(*a):
    with open(os.path.join(OUT, "report.txt"), "a", encoding="utf-8") as f:
        f.write(" ".join(str(x) for x in a) + "\n")


def done(code):
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, default=str)
    os._exit(code)


def rid(x):
    try:
        return str(int(x))
    except Exception:
        return "".join(ch for ch in str(x) if ch.isdigit()) or "x"


def stepped(ctl, trace):
    """the steps of a shader trace, run to its end (at most 200 batches)"""
    if trace is None or trace.debugger is None:
        return "no trace"
    steps = 0
    for _ in range(200):
        states = ctl.ContinueDebug(trace.debugger)
        if not states:
            break
        steps += len(states)
    ctl.FreeTrace(trace)
    return "%d steps" % steps


def descriptors(ctl):
    acc = ctl.GetDescriptorAccess()
    kinds = {}
    for x in acc:
        kinds[str(x.type).split(".")[-1]] = kinds.get(str(x.type).split(".")[-1], 0) + 1
    return {"count": len(acc), "types": kinds, "stores": len({str(x.descriptorStore) for x in acc})}


def main():
    t0 = time.time()
    open(os.path.join(OUT, "report.txt"), "w").close()
    path = os.environ["RDC_CAPTURE"]
    cap = rd.OpenCaptureFile()
    r = cap.OpenFile(path, "", None)
    if getattr(r, "code", r) != rd.ResultCode.Succeeded:
        report["error"] = "open: %s" % r
        return 1
    r, ctl = cap.OpenCapture(rd.ReplayOptions(), None)
    if getattr(r, "code", r) != rd.ResultCode.Succeeded:
        report["error"] = "replay: %s" % r
        return 1
    props = ctl.GetAPIProperties()
    report.update(capture_mb=os.path.getsize(path) >> 20, open_s=round(time.time() - t0, 1), api=str(props.pipelineType),
                  degraded=props.degraded, shader_debugging=props.shaderDebugging, pixel_history=props.pixelHistory)
    say("capture: %d MB, replay opened in %.1f s; %s, degraded %s, shader debugging %s, pixel history %s" % (
        report["capture_mb"], report["open_s"], props.pipelineType, props.degraded, props.shaderDebugging, props.pixelHistory))

    acts = []

    def walk(xs):
        for a in xs:
            acts.append(a)
            walk(a.children)

    walk(ctl.GetRootActions())
    kinds = {}
    for a in acts:
        for k, f in (("draws", rd.ActionFlags.Drawcall), ("dispatches", rd.ActionFlags.Dispatch),
                     ("indirect", rd.ActionFlags.Indirect), ("copies", rd.ActionFlags.Copy), ("clears", rd.ActionFlags.Clear)):
            if a.flags & f:
                kinds[k] = kinds.get(k, 0) + 1
    report["actions"] = kinds
    say("actions:", len(acts), kinds)

    # the calls kept, and what the CPU writes RenderDoc took at each submit were written to: the pools' too only when they are
    # mapped (open_pool in d3d_memory.cpp maps them while RenderDoc is in the process)
    sf = ctl.GetStructuredFile()
    calls, names, writes = {}, {}, {}
    for c in sf.chunks:
        calls[c.name] = calls.get(c.name, 0) + 1
        if c.name == "ID3D12Resource::SetName" and c.NumChildren() >= 2:
            names[str(c.GetChild(0).AsResourceId())] = c.GetChild(1).AsString()
    for c in sf.chunks:
        if "Coherent Mapped Memory Write" in c.name and c.NumChildren():
            res = str(c.GetChild(0).AsResourceId())
            kind = "a pool" if names.get(res, "").startswith("guest pool") else names.get(res, "?")
            writes[kind] = writes.get(kind, 0) + 1
    report["calls"] = dict(sorted(calls.items(), key=lambda kv: -kv[1]))
    report["pools_opened"] = calls.get("ID3D12Device13::OpenExistingHeapFromAddress1", 0)
    report["cpu_writes_taken"] = writes
    say("pools opened in place:", report["pools_opened"], "; CPU writes taken at submits, by what they wrote:", writes)

    res = ctl.GetResources()
    by_id = {x.resourceId: x for x in res}
    texs, bufs = ctl.GetTextures(), ctl.GetBuffers()
    report["textures"], report["buffers"] = len(texs), len(bufs)
    report["buffer_mb"] = round(sum(b.length for b in bufs) / 1048576.0, 1)
    say("textures %d, buffers %d (%.1f MB)" % (len(texs), len(bufs), report["buffer_mb"]))

    last = max(a.eventId for a in acts) if acts else 0
    dump = os.environ.get("RDC_DUMP", "")
    saved = []
    if dump and os.path.isdir(dump):
        ctl.SetFrameEvent(last, True)
        want = {}
        for f in os.listdir(dump):
            m = re.match(r"(\d+)_([0-9a-f]+)_(\d+)x(\d+)x(\d+)_(\d+)\.dds$", f)
            if m:
                want[int(m.group(2), 16)] = (f, int(m.group(3)), int(m.group(4)))
        for t in texs:
            m = re.match(r"(?:target|texture) 0x([0-9a-f]+) ", by_id[t.resourceId].name if t.resourceId in by_id else "")
            if not m or int(m.group(1), 16) not in want:
                continue
            addr = int(m.group(1), 16)
            f, w, h = want[addr]
            if (t.width, t.height) != (w, h):   # (one the back end made again at this address at another size)
                continue
            s = rd.TextureSave()
            s.resourceId = t.resourceId
            s.mip = 0
            s.slice.sliceIndex = -1   # (every layer of mip 0, as the dump has them)
            s.destType = rd.FileType.DDS
            out = "rdc_%x_%dx%d_%s.dds" % (addr, t.width, t.height, rid(t.resourceId))
            ctl.SaveTexture(s, os.path.join(OUT, out))
            saved.append({"dump": f, "rdc": out})
        say("targets saved: %d, of %d in the dump" % (len(saved), len(want)))
    report["saved"] = saved

    if os.environ.get("RDC_PROBES", "1") != "0":
        probes = {}
        draws = [a for a in acts if a.flags & rd.ActionFlags.Drawcall]
        sizes = {t.resourceId: t.width * t.height for t in texs}
        big = max((sizes.get(a.outputs[0], 0) for a in draws), default=0)
        main_draw = next((a for a in reversed(draws) if big and sizes.get(a.outputs[0], 0) == big), None)
        if main_draw:   # (the frame's last draw into its largest colour target)
            ctl.SetFrameEvent(main_draw.eventId, True)
            p = {"event": main_draw.eventId, "descriptors": descriptors(ctl)}
            t = next(x for x in texs if x.resourceId == main_draw.outputs[0])
            x, y = t.width // 2, t.height // 2
            p["pixel_history"] = len(ctl.PixelHistory(main_draw.outputs[0], x, y, rd.Subresource(0, 0, 0), rd.CompType.Typeless))
            p["pixel_stepped"] = stepped(ctl, ctl.DebugPixel(x, y, rd.DebugPixelInputs()))
            probes["draw"] = p
        for a in [a for a in acts if a.flags & rd.ActionFlags.Dispatch][:40]:   # (the first that reads or writes storage)
            ctl.SetFrameEvent(a.eventId, True)
            d = descriptors(ctl)
            if d["types"].get("ReadWriteBuffer"):
                probes["dispatch"] = {"event": a.eventId, "descriptors": d,
                                      "thread_stepped": stepped(ctl, ctl.DebugThread((0, 0, 0), (0, 0, 0)))}
                break
        report["probes"] = probes
        say("probes:", json.dumps(probes))
        counters = ctl.EnumerateCounters()
        report["counters"] = [ctl.DescribeCounter(c).name for c in counters]
        say("counters:", report["counters"])
        dur = {v.eventId: v.value.d for v in ctl.FetchCounters([rd.GPUCounter.EventGPUDuration])}
        report["gpu_duration_ms"] = round(sum(dur.values()) * 1000, 2)
        report["slowest_ms"] = [[e, round(d * 1000, 3)] for e, d in sorted(dur.items(), key=lambda kv: -kv[1])[:10]]
        say("GPU duration of the frame's events, summed: %.2f ms; slowest: %s" % (report["gpu_duration_ms"], report["slowest_ms"]))
    report["seconds"] = round(time.time() - t0, 1)
    ctl.Shutdown()
    cap.Shutdown()
    return 0


try:
    code = main()
except Exception:
    report["error"] = traceback.format_exc()
    say(report["error"])
    code = 2
done(code)
