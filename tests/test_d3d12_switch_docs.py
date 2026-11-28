"""Every live RX_D3D12_ switch (an SW row in gpu/vk/switches.def, not a GONE one) is named in the Direct3D 12 docs.

The switches are the game's environment variables (docs/d3d12-tools.md's opening): a row the docs never name is a
switch no reader can find. A name counts where docs/d3d12.md or docs/d3d12-tools.md holds it whole: RX_D3D12_LOG_DRAWS_MAX
does not name RX_D3D12_LOG_DRAWS. switches.def is read with tests/test_switch_table.py's two row shapes. The names the docs
hold that have no row, or only a GONE one, are printed as notes and fail nothing.

Before the docs, the check runs its own reading on made-up text, so a match that has gone too loose fails here too.

    python -I -B tests/test_d3d12_switch_docs.py [--docs FILE ...]
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SWITCHES = ROOT / "gpu" / "vk" / "switches.def"
DOCS = (ROOT / "docs" / "d3d12.md", ROOT / "docs" / "d3d12-tools.md")
PREFIX = "RX_D3D12_"

# (the shapes of tests/test_switch_table.py's ROW and GONE)
ROW = re.compile(r'^SW\(((?:RX|HOS|LONGSHOT)_[A-Z0-9_]+), (\w+), (\w+), "((?:[^"\\]|\\.)*)", "((?:[^"\\]|\\.)*)"\)$')
GONE = re.compile(r'^GONE\(((?:RX|HOS|LONGSHOT)_[A-Z0-9_]+), "(\d{4}-\d{2}-\d{2})", "((?:[^"\\]|\\.)*)"\)$')
NAME = re.compile(r"(?<![A-Za-z0-9_])RX_D3D12_[A-Z0-9_]*")


def table(text):
    """(live names, gone names, lines of neither shape) of switches.def's text, RX_D3D12_ rows only"""
    live, gone, bad = set(), set(), []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        m = ROW.match(line) or GONE.match(line)
        if not m:
            bad.append("switches.def:%d is neither SW(...) nor GONE(...)" % n)
        elif m.group(1).startswith(PREFIX):
            (live if m.re is ROW else gone).add(m.group(1))
    return live, gone, bad


def named(texts):
    """The whole RX_D3D12_ names the texts hold"""
    return {m.group(0) for text in texts for m in NAME.finditer(text)}


def self_test():
    live, gone, bad = table('// SW(RX_D3D12_IN_A_COMMENT, diag, bool, "off", "x")\n'
                            'SW(RX_D3D12_A, diag, bool, "off", "x")\n'
                            'SW(RX_D3D12_A_B, kill, int, "1", "say \\"x\\"")\n'
                            'SW(RX_VK_A, diag, bool, "off", "x")\n'
                            'SW(HOS_A, player, int, "off", "x")\n'
                            'GONE(LONGSHOT_A, "2026-11-11", "it does nothing")\n'
                            'GONE(RX_D3D12_OLD, "2026-11-11", "it does nothing")\n'
                            'SW(RX_D3D12_BROKEN, diag)\n')
    need = []
    if live != {"RX_D3D12_A", "RX_D3D12_A_B"}:
        need.append("live rows read as %s" % sorted(live))
    if gone != {"RX_D3D12_OLD"}:
        need.append("GONE rows read as %s" % sorted(gone))
    if len(bad) != 1 or not bad[0].startswith("switches.def:8 "):
        need.append("bad lines read as %s" % bad)
    found = named(["`RX_D3D12_A_B=1`, xRX_D3D12_X and RX_D3D12_C.", "RX_D3D12_LOG_*"])
    if found != {"RX_D3D12_A_B", "RX_D3D12_C", "RX_D3D12_LOG_"}:
        need.append("names read as %s (RX_D3D12_A_B must not name RX_D3D12_A)" % sorted(found))
    return ["self-test: " + s for s in need]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--docs", nargs="+", type=Path, default=list(DOCS),
                        help="the docs to read (default: docs/d3d12.md and docs/d3d12-tools.md)")
    args = parser.parse_args()

    fails = self_test()
    live, gone, bad = table(SWITCHES.read_text(encoding="utf-8"))
    fails += bad
    docs = named(p.read_text(encoding="utf-8") for p in args.docs)
    missing = sorted(live - docs)
    if missing:
        fails.append("%d RX_D3D12_ switch(es) with a row in gpu/vk/switches.def named in neither %s: %s\n"
                     "  Describe it, by its whole name, with what it does and its default (its row's summary, unset):"
                     " a diagnosis in docs/d3d12-tools.md\n  (its section 2, In the renderer, and 2.4 for the switches"
                     " of A/B runs, or the section of the tool it loads), or in docs/d3d12.md beside the part of the"
                     " back end it changes."
                     % (len(missing), " or ".join(p.name for p in args.docs), ", ".join(missing)))
    for name in sorted(docs - live - gone):
        print("note: %s is named in the docs and has no row in gpu/vk/switches.def" % name)
    for name in sorted(docs & gone):
        print("note: %s is named in the docs and its row is GONE(...)" % name)
    if fails:
        for f in fails:
            print("FAIL: " + f)
        return 1
    print("%d live RX_D3D12_ rows, each named in the docs" % len(live))
    return 0


if __name__ == "__main__":
    sys.exit(main())
