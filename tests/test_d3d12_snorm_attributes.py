"""The Direct3D 12 back end reads NVN's RGB10A2SN vertex attributes (signed normalized 10:10:10:2, which games often store
normals in) as the numbers they hold.

D3D12 has no input format for them. The input layout used to read such an attribute as the constant (0, 0, 0, 1): a normal
of zeros, which normalize() turned into NaNs, and the colour targets' NaN guard then drew lit surfaces black. Now the input
layout reads the four fields as unsigned integers (DXGI_FORMAT_R10G10B10A2_UINT, gpu/d3d12/d3d_pipeline.cpp vertex_format)
and the vertex stage's loads decode them (gpu/d3d12/d3d_shader.cpp unpack_patch, a patch of Eden's SPIR-V).

tests/d3d12_unpack_patch_test.cpp runs the patch, cut out of its source, on vertex stages made as Eden makes them: each
decode it writes, for every value a field holds, against Vulkan's A2B10G10R10_SNORM_PACK32 rule (the Vulkan back end's
format for them), by constant and by dynamic index; a stage that reads the attribute some other way is refused and left as
it was. A literal operand that equals the attribute's id or an access chain's (an extended instruction's number, a
switch's case) is no read of it: such a stage is patched as any other. Refused, a stage read the attribute as zeros, and
lit surfaces drew black (branches in Kokiri Forest, where GLSL.std.450's Sqrt, instruction 31, met an attribute of id 31).
spirv-val checks the patched modules when it is on PATH or given. The wiring is read from the sources: the format, the
constant row for an attribute without a buffer, the program key and the call.

    python -I -B tests/test_d3d12_snorm_attributes.py [--cxx clang++] [--spirv-val spirv-val]
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))   # (tests/srccut.py: python -I leaves this folder off the path)
from srccut import block   # noqa: E402

RUN_ALL_ARGS = ["--cxx", "{cxx}"]

ROOT = Path(__file__).resolve().parents[1]
D3D12 = ROOT / "gpu" / "d3d12"


def wiring(fails):
    pipeline = (D3D12 / "d3d_pipeline.cpp").read_text(encoding="utf-8")
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    fmt = block(pipeline, "DXGI_FORMAT vertex_format(int f, bool* wide) {")
    if not re.search(r"case NVN_FORMAT_RGB10A2SN:[^\n]*return DXGI_FORMAT_R10G10B10A2_UINT;", fmt):
        fails.append("vertex_format: RGB10A2SN is read as DXGI_FORMAT_R10G10B10A2_UINT")
    kind = block(pipeline, "int attribute_kind(uint32_t vattr) {")
    at = kind.find("NVN_FORMAT_RGB10A2SN")
    if at < 0 or not kind[at:].split("return", 1)[1].lstrip().startswith("1;"):
        fails.append("attribute_kind: RGB10A2SN reads as unsigned (its constant row, without a buffer, is unsigned (0, 0, 0, 1))")
    packed = block(shader, "uint32_t snorm_packed_locations(const uint32_t vattr[16]) {")
    if "a.fmt == NVN_FORMAT_RGB10A2SN" not in packed:
        fails.append("snorm_packed_locations: the locations stored as RGB10A2SN")
    key = block(shader, "uint64_t graphics_key(const Code& vs, const Code* fs, const uint32_t vattr[16], const uint8_t color_types[8]) {")
    if "snorm_packed_locations(vattr)" not in key or "0x100u" not in key:
        fails.append("graphics_key: a vertex stage that decodes a location has a key of its own")
    # (the front end, translate_into, takes the locations from the draw's attributes for the vertex stage alone; the back half,
    # translate_back on a worker, patches each stage's SPIR-V by what it was given, after Eden makes it and before finish_stage)
    translate = block(shader, "void translate_into(Program& p, const State& s,")
    given = re.findall(r"back->stages\.push_back\(\{std::move\((\w+)\), \w+, (DXIL_SPIRV_SHADER_\w+), ([^,]+), ", translate)
    if ("vs", "DXIL_SPIRV_SHADER_VERTEX", "snorm_packed_locations(s.vattr)") not in given:
        fails.append("translate_into: the vertex stage's back half is given the locations from the draw's attributes")
    if any(stage != "DXIL_SPIRV_SHADER_VERTEX" and packed != "0" for _, stage, packed in given):
        fails.append("translate_into: only the vertex stage's back half decodes locations")
    back = block(shader, "void translate_back(Program& p, Back& b) {")
    emitted = back.find("std::vector<uint32_t> spirv = emit_spirv(o.rt, o.t->program, bindings);")
    call = back.find("unpack_patch(spirv, o.packed, not_why)")
    finished = back.find("finish_stage(std::move(spirv), o.stage")
    if not (0 <= emitted < call < finished) or "if (o.packed) {" not in back:
        fails.append("translate_back: a stage's SPIR-V is patched after Eden makes it and before finish_stage")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cxx", default="c++")
    parser.add_argument("--spirv-val", default=shutil.which("spirv-val") or "")
    args = parser.parse_args()
    fails = []
    wiring(fails)
    shader = (D3D12 / "d3d_shader.cpp").read_text(encoding="utf-8")
    patch = block(shader, "bool unpack_patch(std::vector<uint32_t>& w, uint32_t locations, std::string& why) {")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    with tempfile.TemporaryDirectory(prefix="d3d12-unpack-patch-") as temporary:
        folder = Path(temporary)
        (folder / "d3d12_unpack_patch.inc").write_text(patch + "\n", encoding="utf-8")
        exe = folder / "d3d12_unpack_patch_test.exe"
        spv = folder / "patched.spv"
        spv_literals = folder / "patched_literals.spv"
        steps = [[args.cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + str(folder),
                  str(ROOT / "tests" / "d3d12_unpack_patch_test.cpp"), "-o", str(exe)] + (["-static"] if os.name == "nt" else []),
                 [str(exe), str(spv), str(spv_literals)]]   # (-static: llvm-mingw's C++ runtime is a DLL off PATH)
        if args.spirv_val:
            steps.append([args.spirv_val, "--target-env", "spv1.6", str(spv)])
            steps.append([args.spirv_val, "--target-env", "spv1.6", str(spv_literals)])
        for command in steps:
            result = subprocess.run(command, creationflags=flags, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=120)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                fails.append("%s exits %d" % (Path(command[0]).name, result.returncode))
                break
        if not args.spirv_val:
            print("spirv-val: not here, the patched module is not validated")
    for f in fails:
        print("FAIL: " + f)
    if fails:
        raise SystemExit(1)
    print("ok: RGB10A2SN attributes are read unsigned and decoded in the vertex stage")


if __name__ == "__main__":
    main()
