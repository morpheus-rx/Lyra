# Direct3D 12 back end: tools

What finds what the Direct3D 12 back end ([d3d12.md](d3d12.md)) draws wrong, and where its time goes: the diagnostics
built into it, Windows' debug layer, DRED, PIX, RenderDoc and the shader tools. For each: what it needs, how to turn it on,
what it showed on the B580 (driver 32.0.101.9175, Windows build 29704) and where it falls short.

- **Every tool is optional.** `longshot_d3d12.dll` loads one only when its switch asks for it, logs a missing one and goes
  on. None ships with the game.
- **What they make stays on the PC.** Captures, dumps, logs and screenshots are made from the game:
  [CONTRIBUTING.md](../CONTRIBUTING.md)'s rule. Logs carry guest addresses and program keys: mask them in a line you quote.
- **Game runs go through the job queue** ([Sharing a PC](development.md#sharing-a-pc-the-job-queue)), `--mode timing` for
  numbers. The switches are the game's environment variables (`scripts/longshot_ctl.py launch --env NAME=VALUE`); each
  has its row in `gpu/vk/switches.def`.

## 1. Which tool answers what

| Question | Start with |
|---|---|
| Is a call to D3D12 wrong? | The debug layer, `RX_D3D12_DEBUG=1` (§3). |
| Why was the device removed? | DRED's lines in the log (on by default), `RX_D3D12_MARKERS=1` for the pass (§4). |
| Where does the GPU's time go? | `RX_D3D12_GPU_TIMES` (§2.1). |
| Where does the CPU's time go? | The replay's line, every 5 s (§2.1). |
| Which draw or pass draws wrong? | The draw log and `RX_D3D12_DUMP_TARGETS`, against the Vulkan back end (§2.2, §8). |
| What does a shader do, by thread or by pixel? | `RX_D3D12_BLOCKS`, `RX_D3D12_BLOCKS_NAN`, `RX_D3D12_PROBE` (§2.3). |
| What does a whole frame do, call by call? | A PIX capture, within its limit (§5). |

## 2. In the renderer

Nothing to install. All in `gpu/d3d12/d3d_diag.cpp` and the files it hooks.

### 2.1 Time

- **`RX_D3D12_GPU_TIMES=<presents>`:** timestamps at each pass's edges (19.2 MHz on the B580). Every that many presents
  the log gives the GPU time a frame took in its command lists and in its passes, and the longest passes by their
  targets. At the save: 46 ms a frame in about 240 passes. The bounce's copies ([d3d12.md](d3d12.md) §5) are passes of
  their own, `the bounce: copies into VRAM` and `the bounce: copies back to the pools`.
- **The replay's line:** every 5 s in which the replay ran 1 s or more, or translated programs or made pipelines: the
  time it ran on the game's submitting threads, its longest run, where it went (programs translated, pipelines made,
  waits for ring space, storage snapshots, storage buffers bound in place, texture uploads and the ASTC decodes in them,
  programs read from the program cache) and the ops replayed. Translations and pipelines are the workers' time, their
  parts beside them (Eden's front end, SPIR-V, DXIL); what the replay waited for them, and the draws, dispatches and
  mesh draws left out meanwhile, are its own ([d3d12.md](d3d12.md) §3.6). 3 s of replay in 5 is a frame the CPU holds up. At the
  start the log says what the program cache holds (`the program cache: ... programs kept`), or why it is off.
- **The rings** (at the end of that line): what the upload, view, storage and bounce rings handed out in those 5 s, what
  the bounce copied into VRAM and back to the pools (`copied in`, `back`), the homes it keeps (`homes`: how many, and
  their MB), the waits for the GPU to free room in one and the sends of the open list it forced, and the sampler heap's
  resets. A ring that waits makes the replay and the GPU run in turn.
- **CPU samples:** the host's sampler, `HOS_SAMPLE_ALL=<file>` ([cpu-profile.md](cpu-profile.md#regenerating-it)),
  writes each thread's stack every 2 ms while `<file>.go` exists, as `module+offset` frames. `longshot_d3d12.dll` keeps
  its symbol table, so `llvm-nm -C` (llvm-mingw's) names its frames, static functions too. The replay runs on the game's
  submitting threads (`sead::MainThread` at the save). A locked instruction draws more samples than its time: the lock
  `ub_read` took had a tenth of the replay thread's samples, and taking it out saved 3 % of its time.

### 2.2 What a frame draws

- **The draw log:** `RX_D3D12_LOG_DRAWS=<present>` logs each draw and dispatch recorded after that present
  (`RX_D3D12_LOG_DRAWS_MAX`, 400): program, targets, state, what it binds, and why one is left out.
  `RX_D3D12_LOG_DRAWS_BUSY=N[:after]` takes the frame `after` presents (5) past the first that drew N: `1000:150` is a
  gameplay frame at the save. `RX_D3D12_LOG_DISPATCH`, `RX_D3D12_LOG_SIGS` (each stage's inputs and outputs as the DXIL
  has them) and `RX_D3D12_LOG_TEXTURES` log more.
- **Dumps of the logged frame:** `RX_D3D12_DUMP_TARGETS=<folder>` writes its render targets and storage images as DDS
  files, each as the frame left it (1 GB in all; at the save 106 targets, 386 MB). `RX_D3D12_DUMP_AFTER` adds colour
  targets after chosen draws, or after every draw of chosen programs.
- **Memory:** `RX_D3D12_WATCH=<guest address>` logs 12 bytes there before and after each of the frame's draws and
  dispatches; `RX_D3D12_WATCH_WRITES` logs which bytes the dispatches of chosen programs change in their storage buffers.

### 2.3 Inside a shader

- **Dumps:** `RX_D3D12_IR` (Eden's IR), `RX_D3D12_DUMP_SPV` (the SPIR-V Mesa takes) and `RX_D3D12_DUMP_DXIL` (the DXIL
  container the device takes), each to a folder, named by program key and stage.
- **`RX_D3D12_BLOCKS=<program key>`:** the program counts the threads that start each block of its entry point; the log
  gives the counts for the draw log's frame. With `RX_D3D12_BLOCKS_NAN=1` its fragment stage counts, by pixel, the first
  value that is NaN or infinite: how lit surfaces drawn black were traced to normals read as zeros.
- **`RX_D3D12_PROBE=<index id>:<id>,...`:** that program also stores those values (SPIR-V ids from the dump) by thread;
  the log gives each one's range and commonest values, `RX_D3D12_PROBE_OUT` writes them all.

### 2.4 Switches for A/B runs

`RX_D3D12_NO_INPLACE`, `RX_D3D12_NO_FOLLOW`, `RX_D3D12_NO_ATOMIC_BOUNCE`, `RX_D3D12_NO_MESH`, `RX_D3D12_NO_CASTING` and
`RX_D3D12_NO_UPSCALE_STUB` each put back what came before a change, to measure the change against it;
`RX_D3D12_LIVE_BOUNCE=0` and `RX_D3D12_BOUNCE_HOMES=0` too (`RX_D3D12_LIVE_BOUNCE=2` measures what a finer test for
global memory would save, and is not safe). `RX_D3D12_NO_PROGRAM_CACHE=1` translates every program at its first draw of
each run, as before the program cache ([d3d12.md](d3d12.md) §3.5). `RX_D3D12_WORKERS=0` makes each translation and
pipeline where a draw first needs it, as before the workers, and `RX_D3D12_PIPE_SKIP=0` keeps the workers but has every
draw wait for its own (§3.6 there). `RX_D3D12_COMPUTE_WAIT=1` has every dispatch wait for its pipeline, and
`RX_D3D12_FALLBACK_DEPTH_HOLD=0` lets a list's depth-only mesh draw run while its colour draw is left out.
`RX_D3D12_HOLD_MS` and `RX_D3D12_HOLD_GPU_MS` tune the waits for the game's signals ([d3d12.md](d3d12.md) §6),
`RX_D3D12_BOUNCE_CAP_MB` the largest buffer the bounce copies (§5 there).

## 3. The debug layer and GPU-based validation

- **Install:** Windows' optional feature *Graphics Tools* (Settings, System, Optional features), or from an elevated
  PowerShell: `Add-WindowsCapability -Online -Name Tools.Graphics.DirectX~~~~0.0.1.0`. About 2 minutes, one UAC prompt, no
  restart. It adds `d3d12SDKLayers.dll` to System32, matching the OS's D3D12 runtime, which this back end uses (no
  Agility SDK).
- **Turn on:** `RX_D3D12_DEBUG=1`; `2` adds GPU-based validation. Messages go to the log as they are made, as
  `d3d12: debug layer: <severity> <id>: <text>` (the first 1000), beside the draw log's line of the draw that made them.
- **Left out:** INFO and MESSAGE; 989 (`CheckFeatureSupport1` takes an Agility SDK version, and this back end runs on
  the OS's runtime); 820 and 821 (a clear to another value than the target's optimized one: a hint about speed, over 1000
  in two minutes).
- **Harmless at the save:** 1361 (a comparison function on a sampler that does not compare, ignored), 679 (a pixel stage
  writes a slot the pipeline binds no target to, discarded), 1477 (a depth target bound to a pipeline that uses no depth).
- **What it found** (each fixed): 688, a root signature without `CBV_SRV_UAV_HEAP_DIRECTLY_INDEXED`; 660 and 666, a pixel
  stage reading an input its vertex stage does not write (`RX_D3D12_LOG_SIGS` shows both sides); 38, 646 and 232, a view
  format missing from a castable target's list, then the device removed; 1350, legacy and enhanced barriers meeting
  outside COMMON.
- **After a device removal** the layer raises exception 0x87D, which the game's crash handler logs as a crash: the
  layer's errors before it say why.
- **GPU-based validation** has not run in the game yet. Its cost, and the layer's, are not measured.

## 4. DRED

- **On by default;** `RX_D3D12_DRED=0` turns it off. Auto-breadcrumbs, page faults and breadcrumb contexts are forced on;
  with `RX_D3D12_MARKERS` the passes are breadcrumb contexts.
- **A removed device** logs what DRED kept: each unfinished command list's operations around the one that failed, its
  pass, and the allocations at a page fault's address.
- **Seen once:** a removal by an invalid call at the first present, where DRED had nothing (the GPU had not failed) and
  the debug layer named the cause. A hang or a page fault has not come up, and its cost is not measured.

## 5. PIX

- **Install:** `winget install --id Microsoft.PIX --exact` (about 2 minutes). Version 2610.28 goes to
  `%ProgramFiles%\Microsoft PIX\2610.28\`, with `pixtool.exe` and the GPU and timing capturers.
- **Capture:** `RX_D3D12_PIX=<file.wpix>`, with the draw log's frame (`RX_D3D12_LOG_DRAWS` or `_BUSY`). The back end loads
  the newest PIX's GPU capturer before it makes its device and captures that frame, so its events and the log's lines are
  the same draws. `RX_D3D12_MARKERS` is on under a capturer: the events are named by pass.
- **Read it:** in PIX, or from the command line:
  - `pixtool --log-file=<log> open-capture <file.wpix> save-event-list events.csv` lists the events (queue, parent,
    name, global ID; UTF-8 with a BOM).
  - `pixtool open-capture <file.wpix> save-resource out.dds --global-id=<N> --rtv=<R>` writes a target after an event.
- **Fails in 2610.28:** `save-screenshot` (PIXTOOL99999); `save-resource` to PNG (a 5 KB file of junk); `--depth`, PNG
  only, the same file for different events; a missing RTV index (PIXTOOL9). A failed step stops the rest of a chained
  command. Nothing exports 3D textures: `RX_D3D12_DUMP_TARGETS` writes them.
- **The limit:** under the capturer `OpenExistingHeapFromAddress1` fails (E_NOTIMPL), so the game's pools are copies, not
  opened in place. At the save, 45 of 52 mesh draws and 14 indirect dispatches were left out, and what shaders wrote to
  the copies was lost. A capture is not the frame the game draws without it.
- **Cost:** one frame at the save: a 2.1 GB capture of about 7000 events, about 3 minutes a run.
- **Not tried yet:** timing captures (`WinPixTimingCapturer.dll`, no pools copied), counters
  (`save-event-list --counters=*`) and Intel's counters in PIX.

## 6. RenderDoc

- **Install:** the portable zip of 1.47 from renderdoc.org, unpacked to `%LOCALAPPDATA%\Programs\RenderDoc\` (its folder
  `RenderDoc_1.47_64`; the newest such folder is used). It needs no administrator and registers no Vulkan layer, so the
  Vulkan back end is untouched. Its Authenticode signature checks.
- **Capture:** `RX_D3D12_RENDERDOC=<path template>`, with the draw log's frame. `renderdoc.dll` comes from
  `RX_D3D12_RENDERDOC_DLL`, else the installer's in Program Files, else the portable one; a game RenderDoc launched uses
  the one in it. The overlay is off; RenderDoc's API validation is on with `RX_D3D12_DEBUG`. With `RX_D3D12_PIX` set too,
  PIX captures and RenderDoc is not loaded.
- **Not run in the game yet.** Open: whether it opens the pools in place (`OpenExistingHeapFromAddress1`) and takes the
  heap-indexed descriptors of shader model 6.6 the back end binds with.

## 7. Shader and system tools

- **DXC** (the GitHub release, v1.9.2609): `dxc -dumpbin <file.dxil>` disassembles `RX_D3D12_DUMP_DXIL`'s files, `dxv`
  validates them. The game does not need it: the back end signs its shaders with the BYPASS hash.
- **Mesa's `spirv2dxil.exe`** (mesa-dist-win 26.2.6, the build of the back end's `spirv_to_dxil.dll`) failed offline on a
  stage the DLL translates: read the back end's own dumps instead.
- **SPIRV-Cross** (`vulkan-sdk-1.4.363.0`): `spirv-cross <file.spv> --vulkan-semantics` gives GLSL to read; it fails on
  stages with variable pointers.
- **SPIRV-Tools** (`spirv-dis`, `spirv-val`): `tests/test_d3d12_snorm_attributes.py` validates with `spirv-val` when it is
  on PATH.
- **PresentMon 2.6.0** comes with Intel's graphics software (`%ProgramFiles%\Intel\PresentMon\`), for frame times and
  present modes. **WPR** is built into Windows. **WPA and GPUView** (Windows ADK) are not needed next to PIX's timing
  captures, unless the GPU's queues need kernel-level detail. None of these has been run on this back end yet.

## 8. Against the Vulkan back end

The Vulkan back end draws the game right: the same spot under both shows where this one differs.

1. **A Vulkan run:** `RX_VK_DUMP_FILE=<trigger file>` dumps the frame after the file appears; `RX_VK_DUMP_NOPNG=1` keeps
   its statistics only, `RX_VK_DUMP_DIR` names the folder. The log gets a line a step: its target, NaNs, mean. In a game
   folder without Vulkan's pipeline cache, `RX_VK_PRECOMPILE=0` skips the shader preparation, which takes long.
2. **A Direct3D 12 run:** `RX_D3D12_LOG_DRAWS_BUSY=1000:150 RX_D3D12_LOG_DRAWS_MAX=3000 RX_D3D12_DUMP_TARGETS=<folder>`.
3. **Pair them by guest address:** each DDS file's name has its target's, and each Vulkan step's line the address it
   wrote. Compare a target with the Vulkan step that last wrote the same address: mean, minimum and maximum. The two
   back ends can draw at different sizes, so compare statistics, not pixels.
4. **A screenshot's mean luma** at the same spot is the first check: at the save, about 100 under Vulkan and 102 here.
