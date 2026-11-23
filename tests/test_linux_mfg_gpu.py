"""Check Linux MFG selection and concurrent loader diagnostics without a GPU. Run with python tests/test_linux_mfg_gpu.py."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{vulkan_headers}"]
RUN_ALL_SKIP = {"windows": "the preload companion is Linux-only"}
ROOT = Path(__file__).resolve().parents[1]

HARNESS = r'''
#include "host/dlssg_unlocker.cpp"
#include <thread>
int main(int argc, char **argv) {
    if (argc != 2 || enabled()) return 1;
    struct Device { unsigned id; const char* name; bool eligible; };
    const Device devices[] = {{0x2684, "NVIDIA GeForce RTX 4090", false}, {0x2b85, "NVIDIA GeForce RTX 5090", false},
                              {0x2230, "NVIDIA RTX A6000", false}, {0x2204, "NVIDIA GeForce RTX 3090", true},
                              {0x2684, "NVIDIA GeForce RTX 4090", false}};
    for (auto d : devices) {
        if (!!longshot_dlssg_select_gpu(0x10de, d.id, d.name) != d.eligible || enabled() != d.eligible) return 2;
        std::vector<std::thread> callers;
        for (unsigned i = 0; i < 8; ++i) callers.emplace_back([&] {
            if (!dlopen(argv[1], RTLD_LAZY)) std::abort();
        });
        for (auto& caller : callers) caller.join();
    }
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default=os.environ.get("CXX", "c++"))
    parser.add_argument("--headers", default="/usr/include")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as td:
        folder = Path(td)
        provider = folder / "libnvidia-ngx-dlss-fixture.so"
        subprocess.run([args.cxx, "-shared", "-fPIC", "-x", "c++", "-", "-o", str(provider)],
                       input="", text=True, check=True)
        exe = folder / "gpu"
        subprocess.run([args.cxx, "-std=c++20", "-I", args.headers, "-I", str(ROOT), "-x", "c++", "-",
                        "-pthread", "-ldl", "-o", str(exe)], input=HARNESS, text=True, check=True)
        run = subprocess.run([str(exe), str(provider)], env={**os.environ, "LONGSHOT_DLSSG_UNLOCK": "1"},
                             capture_output=True, text=True, check=True, timeout=10)
        assert run.stderr.count("unknown provider") == 1, run.stderr
    print("linux MFG GPU selection and one-time loader diagnostic: ok")


if __name__ == "__main__":
    main()
