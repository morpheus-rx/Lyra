"""build_descriptors asks for its stages' descriptor lists before anything else (gpu/vk/vk_draw.cpp).

The first load of each list a build walks (the uniform buffers', the storage buffers', the textures', ...) was a cache
miss of its own, one after another. The build now prefetches, for each stage, Shader::Info from the uniform buffers'
used sizes to the end of the image descriptors, which hold every list it reads. A hint only: nothing else changes.
Checked by reading the source (nothing to run):

  - the prefetch loop is the build's first work, before the writer is reset and the counts are read;
  - in shader_info.h's struct Info the lists lie in that range, in that order (constant_buffer_used_sizes first,
    image_descriptors last), and every *_descriptors list build_descriptors reads is one of them.

python -I -B tests/test_desc_info_prefetch.py
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from srccut import block

ROOT = Path(__file__).resolve().parents[1]


def need(ok, why):
    if not ok:
        raise SystemExit("FAIL: " + why)


def main():
    draw = (ROOT / "gpu" / "vk" / "vk_draw.cpp").read_text(encoding="utf-8")
    info_h = (ROOT / "gpu" / "vk" / "eden" / "shader_recompiler" / "shader_info.h").read_text(encoding="utf-8")
    build = block(draw, "void build_descriptors(")
    loop = ("for (const char *a = (const char*)&st.info.constant_buffer_used_sizes, *e = (const char*)(&st.info.image_descriptors + 1);")
    need(loop in build and "__builtin_prefetch(a);" in build, "build_descriptors does not ask for its stages' lists")
    first = build.index("__builtin_prefetch(a);")
    need(first < build.index("out.reset();") and first < build.index("p.desc_counts.load("),
         "build_descriptors does not ask for its stages' lists first")
    info = block(info_h, "struct Info {")
    marks = ("constant_buffer_used_sizes", "constant_buffer_descriptors;", "storage_buffers_descriptors;",
             "texture_buffer_descriptors;", "image_buffer_descriptors;", "texture_descriptors;", "ImageDescriptors image_descriptors;")
    order = [info.index(m) for m in marks]
    need(order == sorted(order), "Shader::Info's lists are no longer between the used sizes and the image descriptors")
    end = order[-1] + len(marks[-1])
    for name in sorted(set(re.findall(r"info\.(\w+_descriptors)\b", build))):
        at = re.search(r"\b%s;" % name, info)
        need(at and order[0] < at.start() < end, "the list %s is outside the range asked for" % name)
    print("PASS: build_descriptors asks for every list it reads before its first")


if __name__ == "__main__":
    main()
