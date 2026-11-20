"""RX_VK_BIND_CHANGED (gpu/vk/vk_draw.cpp, vk_replay.cpp): a draw keeps the pipeline and the dynamic state of the draw before it
while the NVN state they are made from stands. Source checks of what moves the state's generation and of what is kept.
No game or GPU required.

The generation (vk_draw.h draw_state_gen) stands for "no record changed a field the pipeline's key or the dynamic state
reads". A record that writes such a field without moving it would leave a draw with the state of the draw before: a wrong
picture, with no error anywhere. So every case of replay() that writes one of those fields (the fields are read from
dyn_pack and pipeline_key themselves, so a field added there is checked here) must move it, the records listed as leaving
the state alone must write none of them, and what is kept must be compared with everything it was made from.

python -I -B tests/test_draw_state_gen.py
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block

ROOT = Path(__file__).resolve().parents[1]

# (a write of a field of the replay's state: an assignment, or a memcpy / memset into it; comparisons and reads are not)
WRITE = re.compile(r"\bs\.(\w+)(?:\[[^\]]*\])*\s*=(?!=)|mem(?:cpy|set)\(&?s\.(\w+)")


def written(text):
    return {a or b for a, b in WRITE.findall(text)}


def replay_cases(replay):
    """replay()'s records: {record: its case's text}, a case of several records under each of their names"""
    start = replay.index("void replay(VkCommandBuffer& cmd, NvnState& s,")
    body = replay[start:replay.index("\n}\n", start)]
    cases = {}
    for part in re.split(r"\n        (?=case NOP_)", body)[1:]:
        for name in re.findall(r"case (NOP_\w+):", part.split("\n", 1)[0]):
            cases[name] = part
    return body, cases


def ops(replay, name):
    """The records of one of vk_replay.cpp's constexpr masks"""
    m = re.search(r"constexpr uint64_t %s =(.*?);" % name, replay, re.S)
    if not m:
        raise SystemExit("vk_replay.cpp: no %s" % name)
    return set(re.findall(r"op_bit\((NOP_\w+)\)", m.group(1)))


def main():
    draw = (ROOT / "gpu" / "vk" / "vk_draw.cpp").read_text(encoding="utf-8")
    replay = (ROOT / "gpu" / "vk" / "vk_replay.cpp").read_text(encoding="utf-8")
    header = (ROOT / "gpu" / "vk" / "vk_draw.h").read_text(encoding="utf-8")

    if "inline thread_local uint64_t draw_state_gen" not in header or \
            "inline void draw_state_moved() { draw_state_gen++; }" not in header:
        raise SystemExit("vk_draw.h: the state's generation is not each thread's own count")

    # the fields of the state the dynamic state and the pipeline's key are made from, read from the functions that make them
    # (the channel mask reaches the pipeline's key through target_write_mask; the render targets through targets())
    reads = lambda text: set(re.findall(r"\bs\.(\w+)", text))
    pack = block(draw, "int dyn_pack(")
    # (what the pipeline's key is made from: key_inputs reads it out of the state, draw_key.h's pipeline_key mixes it)
    key = block(draw, "KeyInputs key_inputs(")
    fields = reads(pack) | reads(key) | {"chmask", "rt"}
    for must in ("viewport", "scissor", "ds", "blend", "poly", "vattr", "vstream", "stencil_ref", "depth_clamp"):
        if must not in fields:
            raise SystemExit("this check no longer finds the state's fields (%s): update it" % must)
    # (what the dynamic state is worked out from is what its key packs: a field read there alone would not be compared)
    full = reads(block(draw, "void dynamic_state(")) - reads(pack)
    if full:
        raise SystemExit("dynamic_state reads %s of the state, which dyn_pack does not pack" % sorted(full))

    body, cases = replay_cases(replay)
    for field in sorted(fields):
        writers = sorted(name for name, text in cases.items() if field in written(text))
        if not writers:
            raise SystemExit("no record of replay() writes s.%s: this check no longer reads the cases" % field)
        for name in writers:
            if "draw_state_moved()" not in cases[name]:
                raise SystemExit("%s writes s.%s, which a draw's pipeline or dynamic state is made from, without moving "
                                 "the state's generation: the next draw would keep the state of the draw before" % (name, field))
    if cases["NOP_BIND_STATE"].count("draw_state_moved()") < 6:
        raise SystemExit("NOP_BIND_STATE: not each of its six states moves the generation when it changes")
    # the records said to leave the state alone write none of those fields; the state records are the ones that do
    keep, state = ops(replay, "kOpsKeepDrawState"), ops(replay, "kOpsDrawState")
    for name in sorted(keep):
        touched = written(cases.get(name, "")) & fields
        if touched:
            raise SystemExit("%s is listed as leaving a draw's state alone and writes s.%s" % (name, sorted(touched)))
    writers = {name for name, text in cases.items() if written(text) & fields}
    if writers != state:
        raise SystemExit("the records that write a draw's state %s are not kOpsDrawState %s" % (sorted(writers), sorted(state)))
    # any other record, and each replay's start (another state object, or this one written between two replays)
    if "if (op_moves_draw_state(h.op)) draw_state_moved();" not in body:
        raise SystemExit("replay(): a record not known to leave a draw's state alone does not move the generation")
    if "draw_state_moved();" not in body[:body.index("for (;;)")]:
        raise SystemExit("replay(): the generation is not moved when a replay starts")

    # what is kept is compared with everything it was made from, and goes when the targets are resolved anew
    if "targets_gen++;" not in block(draw, "Targets targets(NvnState& s)"):
        raise SystemExit("targets(): what was kept for the targets before is kept for the new ones")
    kept = block(draw, "PipeEntry* pipe_kept(")
    for needle in ("!k.pe", "k.p != &p", "k.s != &s", "k.key != p.key", "k.variant != p.variant", "k.gen != draw_state_gen",
                   "k.tgen != targets_gen", "k.topo != topo", "!bind_changed_on()"):
        if needle not in kept:
            raise SystemExit("the pipeline of the draw before is kept without comparing %s" % needle)
    memo = block(draw, "const TargetsMemo& targets_memo_of(")
    if "tm.gen != targets_gen" not in memo or "color_types_of(at, tm.types);" not in memo:
        raise SystemExit("the targets' colour types are kept across a resolve")
    fn = block(draw, "void draw(VkCommandBuffer cmd, NvnState& s, const DrawArgs& d) {")
    if fn.index("pipe_kept(p, s, topo)") > fn.index("graphics_pipeline(") or "pipe_keep(pe, p, s, topo)" not in fn:
        raise SystemExit("draw(): the pipeline is looked up before the one kept is asked, or is not kept after")
    dyn = block(draw, "void dynamic_state(")
    kept_at, asks = dyn.index("dyn_kept("), dyn.index("dyn_same(")
    guard = dyn[dyn.rindex("if (", 0, kept_at):kept_at]
    if kept_at > asks or any(n not in guard for n in ("masks_of_word", "!dump_on()", "cb.dyn_valid", "cb.dyn_fast.on")):
        raise SystemExit("dynamic_state: the state kept by the generation is taken after packing, or without its guards")
    if dyn.count("dyn_keep(s, wm_sig, topo, mesh)") != 2:
        raise SystemExit("dynamic_state: the state is not kept both where it was found the same and where it was set")
    key = block(draw, "bool dyn_kept(")
    for needle in ("k.on", "k.gen == draw_state_gen", "k.tgen == targets_gen", "k.s == &s", "k.prog == prog", "k.topo == topo",
                   "k.mesh == mesh"):
        if needle not in key:
            raise SystemExit("the dynamic state is kept without comparing " + needle)
    forget = block(draw, "void binds_begin_recording() {")
    if "dyn_kept_state.on = false" not in forget or "pipe_kept_state.pe = nullptr" not in forget:
        raise SystemExit("a new recording keeps the dynamic state or pipeline kept for the last one")

    print("PASS: a draw keeps the pipeline and dynamic state of the draw before only while the state they are made from stands")


if __name__ == "__main__":
    main()
