"""A temporal upscaler's passes have checkpoints of their own (gpu/vk/vk_temporal.cpp draw_engine), named in the device-lost
report (gpu/vk/vk_draw.cpp checkpoint_kind): its input passes ('p'), the engine's evaluate ('e': DLSS, FSR 3.1, XeSS) and its
output pass ('o'), each keyed by the network's program. Without them everything the chain records reads as the last draw
before it: four NVIDIA device-lost reports with DLSS on (issue 2205 and the ones it links) all stopped at one output-size
draw's marker, with the DLSS evaluate somewhere after it. No game/GPU.

python -I -B tests/test_upscaler_checkpoints.py
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def block(text, head):
    """The braces-balanced body that starts at head."""
    at = text.find(head)
    if at < 0:
        raise SystemExit("not found: " + head)
    depth, i = 0, text.index("{", at)
    while True:
        c = text[i]
        depth += c == "{"
        depth -= c == "}"
        i += 1
        if depth == 0:
            return text[at:i]


def main():
    errors = []
    temporal = (ROOT / "gpu/vk/vk_temporal.cpp").read_text(encoding="utf-8")
    body = block(temporal, "bool draw_engine(VkCommandBuffer cmd, State& s, int mode, const Camera& cam, uint64_t key, bool pre,")
    prep_lambda = body.find("const auto prep = [&] {")
    first_prep = body.find("    prep();", prep_lambda)
    evaluate = body.find("if (!engine.e->evaluate(cmd, f)) {")
    out_dispatch = body.find("vkCmdDispatch(cmd, (ow + 7) / 8, (oh + 7) / 8, 1);", evaluate)
    if min(prep_lambda, first_prep, evaluate, out_dispatch) < 0:
        raise SystemExit("vk_temporal.cpp: draw_engine's prep, evaluate or output dispatch is not found")
    fail_return = body.find("return false;", evaluate)

    def mark(kind, start, end, what):
        at = body.find("checkpoint_mark(cmd, key, '%s');" % kind, start, end)
        if at < 0:
            errors.append("vk_temporal.cpp: draw_engine has no checkpoint '%s' (%s)" % (kind, what))
        return at

    p = mark("p", prep_lambda, first_prep, "before the first input pass, after the prep lambda")
    e = mark("e", first_prep, evaluate, "just before the engine's evaluate")
    o = mark("o", fail_return, out_dispatch, "after the evaluate succeeded, before the output pass")
    if p >= 0 and e >= 0 and body.find("vkCmdDispatch", p, e) < 0 and "prep();" not in body[p:e]:
        errors.append("vk_temporal.cpp: no input pass between the 'p' and 'e' markers")
    if e >= 0 and o >= 0 and "engine.e->evaluate(cmd, f)" not in body[e:o]:
        errors.append("vk_temporal.cpp: the evaluate is not between the 'e' and 'o' markers")
    if "void checkpoint_mark(VkCommandBuffer cmd, uint64_t key, char kind);" not in temporal:
        errors.append("vk_temporal.cpp: checkpoint_mark is not declared")

    draw = (ROOT / "gpu/vk/vk_draw.cpp").read_text(encoding="utf-8")
    kinds = block(draw, "const char* checkpoint_kind(char c) {")
    for kind, name in (("p", "upscaler's input passes"), ("e", "upscaler's evaluate"), ("o", "upscaler's output pass")):
        if "c == '%s' ? \"%s" % (kind, name) not in kinds:
            errors.append("vk_draw.cpp: checkpoint_kind does not name '%s' (%s): the report would print '?'" % (kind, name))
    for kind in "peo":   # (a letter taken twice would name one of the two wrongly)
        if kinds.count("c == '%s' ?" % kind) != 1:
            errors.append("vk_draw.cpp: checkpoint_kind has kind '%s' %d times" % (kind, kinds.count("c == '%s' ?" % kind)))

    if errors:
        print("\n".join(errors))
        sys.exit(1)
    print("ok")


if __name__ == "__main__":
    main()
