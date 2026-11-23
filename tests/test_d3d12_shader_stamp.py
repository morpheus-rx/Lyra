"""The Direct3D 12 back end's shader stamp (gpu/d3d12/build.py shader_stamp, LONGSHOT_D3D12_SHADER_STAMP) reads its C and C++
sources by their tokens, as the Vulkan back end's does (nx2/translator_files.py normal): a comment, a blank line, trailing
white space or indentation in a stamped file leaves it as it is, as it leaves the compiled translator; a changed token, a
file added, or another byte of a file that is not C or C++ (SPIRV-Cross's PROVENANCE.md) moves it. Run over a tree of
stand-in files in a temporary folder (eden, sirit, compat, the STAMPED files, the note), with build.py's folders pointed at
it.

    python -I -B tests/test_d3d12_shader_stamp.py
"""
import importlib.util
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("d3d12_build", os.path.join(ROOT, "gpu", "d3d12", "build.py"))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

EDEN = b"// the recompiler\nint emit(int x) {\n    return x + 1;   // one more\n}\n"
SHADER = b"/* what drives it */\nstatic const int kWords = 4;\n"


class Stamp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="d3d12-stamp-")
        t = self.tmp.name
        self.gpu, self.vk, self.here = (os.path.join(t, "gpu"), os.path.join(t, "gpu", "vk"), os.path.join(t, "gpu", "d3d12"))
        self.cross = os.path.join(t, "third_party", "spirv-cross")
        self.files = {os.path.join(self.vk, "eden", "emit.cpp"): EDEN,
                      os.path.join(self.vk, "sirit", "sirit.h"): b"#pragma once\nint op(int);\n",
                      os.path.join(self.vk, "compat", "compat.h"): b"#define COMPAT 1\n",
                      os.path.join(self.cross, "PROVENANCE.md"): b"tree-sha256: 00\n"}
        for n in build.STAMPED:
            self.files[os.path.join(self.here, n)] = SHADER
        for path, data in self.files.items():
            self.write(path, data)
        self.saved = {k: getattr(build, k) for k in ("GPU", "VK", "HERE", "SPIRV_CROSS")}
        build.GPU, build.VK, build.HERE, build.SPIRV_CROSS = self.gpu, self.vk, self.here, self.cross
        self.before = build.shader_stamp()

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(build, k, v)
        self.tmp.cleanup()

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_layout_alone_leaves_it(self):
        self.write(os.path.join(self.vk, "eden", "emit.cpp"),
                   b"// the recompiler, said again\n\nint emit(int x) {   /* the same */\n\treturn x + 1;\n}   \n")
        self.write(os.path.join(self.here, build.STAMPED[0]), b"static const int kWords = 4;   /* a new note */\n\n")
        self.assertEqual(build.shader_stamp(), self.before)

    def test_windows_line_ends_leave_it(self):
        self.write(os.path.join(self.vk, "eden", "emit.cpp"), EDEN.replace(b"\n", b"\r\n"))
        self.assertEqual(build.shader_stamp(), self.before)

    def test_a_token_moves_it(self):
        self.write(os.path.join(self.vk, "eden", "emit.cpp"), EDEN.replace(b"x + 1", b"x + 2"))
        self.assertNotEqual(build.shader_stamp(), self.before)
        self.write(os.path.join(self.vk, "eden", "emit.cpp"), EDEN)
        self.write(os.path.join(self.here, build.STAMPED[-1]), SHADER.replace(b"4", b"5"))
        self.assertNotEqual(build.shader_stamp(), self.before)

    def test_a_file_added_moves_it(self):
        self.write(os.path.join(self.vk, "compat", "more.h"), b"#define MORE 1\n")
        self.assertNotEqual(build.shader_stamp(), self.before)

    def test_the_note_byte_for_byte(self):
        self.write(os.path.join(self.cross, "PROVENANCE.md"), b"tree-sha256: 00 \n")
        self.assertNotEqual(build.shader_stamp(), self.before)

    def test_sixteen_hex_digits(self):
        self.assertRegex(self.before, r"^[0-9a-f]{16}$")


if __name__ == "__main__":
    unittest.main()
