"""A texture upload that fails part-way writes nothing of its image (gpu/vk/vk_texture.cpp upload_inner; no game or GPU).

The CPU upload stages its levels and layers into staging arenas. Crossing into another arena recorded the copies the last
one held into the image right away, before the next source was read: a source then not readable as submitted (guest_bytes'
nullptr, a capture page whose repair is not shown done) or an arena that could not be made returned false with those copies
in the upload command buffer. texture_touch keeps the texture's upload_gen on a failed upload, and the image was sampled with
part of the new contents over the old until the retry (PR #759, review 67030). Now each arena's copies are recorded only
once every source of the upload is read and staged; a failed upload records nothing of them.

Cuts staging(), upload_cmd(), overlaps(), LevelGeo, upload_never() and upload_inner() into
tests/upload_all_or_nothing_test.cpp and runs, linear and block-linear, sparse and not:
  - ordinary-one, -two, -three: an upload that cannot fail, into one, two and three arenas, records the commands
    b5a9c737 records (the first use's barrier, then each arena's checkpoint and copy, in the order staged, the same
    regions) and makes the same sparse bind batches;
  - read-fails, read-fails-third: the source read after one or two crossings fails; staging-fails, -third: the second
    arena, or the third (after a crossing), cannot be made. Nothing is recorded into the upload command buffer, the sparse
    binds queued before are made (not left for another texture's flush), and the retry, frames on, records every layer
    once from the arenas there, each copy reading staging that holds its layer's texels.
--trace DIR writes each case's commands and binds to DIR (the same cases against another source: --source).

python -I -B tests/test_upload_all_or_nothing.py --headers <Vulkan headers> [--cxx g++] [--source <checkout>] [--trace DIR]
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{vulkan_headers}"]

ROOT = Path(__file__).resolve().parents[1]
CASES = ["ordinary-one", "ordinary-two", "ordinary-three", "read-fails", "read-fails-third", "staging-fails",
         "staging-fails-third"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=ROOT)
    p.add_argument("--headers", type=Path, required=True)
    p.add_argument("--cxx", default="g++")
    p.add_argument("--trace", type=Path)
    a = p.parse_args()
    tex = (a.source / "gpu/vk/vk_texture.cpp").read_text(encoding="utf-8")
    staging = "\n".join([
        block(tex, "struct Arena {") + ";\nstd::vector<Arena> arenas;\nconstexpr uint64_t kArena = kModelArena;",
        block(tex, "struct Staging {") + ";",
        block(tex, "Staging staging("),
        block(tex, "VkCommandBuffer upload_cmd() {"),
        block(tex, "bool overlaps("),
        block(tex, "struct LevelGeo {") + ";",
    ])
    upload = block(tex, "bool upload_never(const Texture& tex) {") + "\n" + block(tex, "bool upload_inner(Texture& tex, const Ranges* dirty) {")
    fixture = (ROOT / "tests/upload_all_or_nothing_test.cpp").read_text(encoding="utf-8")
    if fixture.count("/* STAGING */") != 1 or fixture.count("/* UPLOAD */") != 1:
        raise SystemExit("FAIL: the fixture lost a mark")
    fixture = fixture.replace("/* STAGING */", staging).replace("/* UPLOAD */", upload)
    failed = []
    with tempfile.TemporaryDirectory(prefix="upload-all-or-nothing-") as temp:
        cpp, exe = Path(temp) / "fixture.cpp", Path(temp) / "fixture.exe"
        cpp.write_text(fixture, encoding="utf-8")
        subprocess.run([a.cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Wno-unused-parameter",
                        "-Wno-missing-field-initializers", "-I" + str(a.headers), str(cpp), "-o", str(exe)], check=True)
        if a.trace:
            a.trace.mkdir(parents=True, exist_ok=True)
        for case in CASES:
            for layout in ("linear", "block"):
                for sparse in ("plain", "sparse"):
                    name = "%s %s %s" % (case, layout, sparse)
                    r = subprocess.run([str(exe), case, layout, sparse], capture_output=True, text=True, timeout=60)
                    if r.returncode:
                        failed.append(name)
                        print("FAIL %s\n%s" % (name, r.stderr.strip()))
                        continue
                    print("ok   %s" % name)
                    if a.trace:
                        (a.trace / ("%s-%s-%s.txt" % (case, layout, sparse))).write_text(r.stdout, encoding="utf-8")
    if failed:
        raise SystemExit("FAIL: %d of %d cases: %s" % (len(failed), len(CASES) * 4, ", ".join(failed)))
    print("PASS: a failed upload records nothing of its image; one that cannot fail records what it did")


if __name__ == "__main__":
    main()
