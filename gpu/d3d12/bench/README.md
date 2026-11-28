# D3D12 shader-route bench

The measurement behind the shader route in [docs/d3d12.md](../../../docs/d3d12.md) (§3). It takes a sample of the game's programs
from the Vulkan back end's program cache, turns their SPIR-V into DXIL by two routes and times D3D12 pipeline creation on this
PC's GPU:

- **m:** Mesa's `spirv_to_dxil`, then validation and signing with DXC's `dxil.dll`;
- **x:** SPIRV-Cross to HLSL, then DXC.

**Everything it reads and writes is made from the game.** The sample, the DXIL, the HLSL and the tables stay on this PC: never
in the repository, a pull request, a comment or the chat. The tables name programs by sample number (`p000`…), not by key.

## Needs

- llvm-mingw (the game's toolchain).
- SPIRV-Cross sources (tag `vulkan-sdk-1.4.363.0`).
- A DXC release (`dxcompiler.dll`, `dxil.dll`).
- `spirv_to_dxil.dll` with `spirv_to_dxil.h` and `dxil_versions.h` (mesa-dist-win, MSVC package).

## Run

Builds and runs go through the job queue ([Share a PC](../../../docs/dev/developing.md#share-a-pc-the-job-queue)).

1. Sample the cache: `python -I progcache.py census <longshot_programs.bin> census.json`, then
   `python -I progcache.py extract <longshot_programs.bin> census.json spv`.
2. Build, mode `light`: `python -I build.py <llvm-mingw> <SPIRV-Cross> <mesa headers> out`.
3. Translate, mode `timing-cpu`: `python -I run.py translate out/dxbench.exe spv dx -- --mesa <dir> --dxc <dir>`.
4. Pipelines, mode `timing`: `python -I run.py pso out/dxbench.exe spv dx -- --dxc <dir>`.
5. Read the results: `python -I summarize.py translate dx`, then `python -I summarize.py pso dx`.

`run.py` writes down a crash or a hang at a job (`*_stops.tsv`) and goes on from the next one. `out/dxbench.exe caps` prints
what the device supports.

## The runtime probe

`dxprobe.cpp` answers the plan's runtime questions on this PC's GPU and OS runtime, and reads nothing from the game:
guest memory opened in place (`dxprobe heap [--mb 256]`), DXIL with the BYPASS hash (`dxprobe bypass <compute.dxil>`, a
compute shader with a `RWByteAddressBuffer` at `u0` storing `i ^ 0xA5A5A5A5` at word `i` of 64), the runtime's version
(`dxprobe runtime`), and what a view costs the CPU to make against copying one made before (`dxprobe views [--n 200000]`,
in ns a view; run it in mode `timing`: docs/d3d12.md §4 has the B580's). Build it in mode `light`, against Microsoft's headers before llvm-mingw's (`<dx>`: DirectX-Headers' `include`,
where `gpu/d3d12/build.py` finds it, docs/d3d12.md §10.1):

    <llvm-mingw>/bin/clang++ --target=x86_64-w64-mingw32 -std=c++20 -O2 -isystem <dx>/directx
        -isystem <dx> gpu/d3d12/bench/dxprobe.cpp -o dxprobe.exe -static -ld3d12 -ldxgi -lversion

and run it in mode `gpu`.

## RenderDoc's replay against the game

`rdc_check.py` opens a RenderDoc capture of the back end's frame in RenderDoc's UI process (`qrenderdoc.exe --python`) and
writes what the capture kept and what RenderDoc can do with it; `rdc_compare.py` compares the targets it saves from the
replay with the game's own dump of the same frame. The procedure, and what they showed:
[docs/d3d12-tools.md](../../../docs/d3d12-tools.md) §6. What they read and write is made from the game: it stays on this PC.

## PIX timing captures of the game

`pix_timing.ps1` takes timing captures of the running game with PIX's `pixtool`, elevated (a timing capture needs the
kernel's trace; the person's UAC prompt), while the game runs unelevated through the queue: it waits for a file the walk
driver touches, then attaches to the newest run's process for a few seconds. `pix_read.py <capture> <folder>` reads one
through PIX's `PixTimingCapturesMcp.exe` and prints how busy the GPU is, its idle time a frame, the gaps and what the
submitting threads did during them, and the GPU's time by D3D12 call. The procedure, and what they showed:
[docs/d3d12-tools.md](../../../docs/d3d12-tools.md) §5.1. The captures and the folders made from them are made from the
game: they stay on this PC, and go once read.
