"""The profilers name the Direct3D 12 back end's frames as they name the Vulkan back end's (scripts/profiling/symbols.py),
without the game: gpu/d3d12/build.py writes longshot_d3d12.map beside the DLL, and a folder that has it names a sample's
longshot_d3d12.dll+<offset> frame "longshot_d3d12:<function>", counts a sample whose leaf is in the DLL as running (its
replay's own work, not a wait), and takes the DLL's frame as the innermost of Longshot's. The build writes the map
(gpu/d3d12/build.py links with lld's /map) and dev.py d3d12 --copy-to copies it beside the DLL.

python -I -B tests/test_profile_d3d12_names.py
"""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from profiling import symbols  # noqa: E402

MAP = """ longshot_d3d12.dll

 Preferred load address is 0000000180000000

  Address         Publics by Value              Rva+Base               Lib:Object

 0001:00000000       replay_submit              0000000180001000     d3d_replay.o
 0001:00000100       stage_tables               0000000180001100     d3d_draw.o
"""


def need(ok, what):
    if not ok:
        raise SystemExit("profile D3D12 names: " + what)


def names():
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "longshot_d3d12.map").write_text(MAP, encoding="utf-8")
        maps = symbols.load_symbols(t)
        need("longshot_d3d12.dll" in maps, "longshot_d3d12.map is not read: %r" % sorted(maps))
        n = symbols.Names(maps=maps)
        need(n.frame("longshot_d3d12.dll+1120") == "longshot_d3d12:stage_tables",
             "a D3D12 frame is not named from its map: %r" % n.frame("longshot_d3d12.dll+1120"))
        running, leaf, owner, _ = n.stack("longshot_d3d12.dll+1120;longshot_d3d12.dll+1010;longshot.exe+2000")
        need(running, "a sample whose leaf is in the D3D12 back end counts as waiting")
        need(owner == "longshot_d3d12:stage_tables", "the innermost frame of Longshot's is %r" % owner)
        need(leaf == "longshot_d3d12:stage_tables", "the leaf is %r" % leaf)
    with tempfile.TemporaryDirectory() as t:   # (no map: the frame stays module+offset, still ours)
        n = symbols.Names(maps=symbols.load_symbols(t))
        need(n.frame("longshot_d3d12.dll+1120") == "longshot_d3d12.dll+1120", "a D3D12 frame without a map: %r" %
             n.frame("longshot_d3d12.dll+1120"))
        need(n.stack("longshot_d3d12.dll+1120")[0], "a D3D12 leaf without a map counts as waiting")


def build_links_the_map():
    src = (ROOT / "gpu" / "d3d12" / "build.py").read_text(encoding="utf-8")
    need('"-Xlink=/map:" + os.path.join(a.out, DLL[:-4] + ".map")' in src, "gpu/d3d12/build.py no longer writes the map")
    dev = (ROOT / "scripts" / "devtools" / "build.py").read_text(encoding="utf-8")
    need('shutil.copyfile(dll[:-4] + ".map", dst[:-4] + ".map")' in dev, "dev.py d3d12 --copy-to no longer copies the map")


if __name__ == "__main__":
    names()
    build_links_the_map()
    print("profile D3D12 names: ok")
