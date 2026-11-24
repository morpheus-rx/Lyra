# Direct3D 12 back end: tools

What finds what the Direct3D 12 back end ([d3d12.md](d3d12.md)) draws wrong, and where its time goes: the diagnostics
built into it, Windows' debug layer, DRED, PIX, RenderDoc and the shader tools. For each: what it needs, how to turn it on,
what it showed on the B580 (driver 32.0.101.9175, Windows build 29704) and where it falls short. §9 lists what none of them
shows yet, and whether it would matter.

- **Every tool is optional.** `longshot_d3d12.dll` loads one only when its switch asks for it, logs a missing one and goes
  on. None ships with the game.
- **What they make stays on the PC.** Captures, dumps, logs and screenshots are made from the game:
  [CONTRIBUTING.md](../CONTRIBUTING.md)'s rule. Logs carry guest addresses and program keys: mask them in a line you quote.
- **Game runs go through the job queue** ([Share a PC](dev/developing.md#share-a-pc-the-job-queue)), `--mode timing`
  for numbers. The switches are the game's environment variables
  (`scripts/longshot_ctl.py launch --env NAME=VALUE`); each has its row in `gpu/vk/switches.def`.
- **Checked on 2026-11-18** at the save of the walk route (Kokiri Forest to Zora's River), unless a line says otherwise.

## 1. Which tool answers what

| Question | Start with |
|---|---|
| Is a call to D3D12 wrong? | The debug layer, `RX_D3D12_DEBUG=1` (§3). |
| Does a shader reach a view it should not, or read a resource in the wrong state? | GPU-based validation (§3.1): the menu and the save's loading, not yet a frame of play. |
| Why was the device removed, and by which draw? | DRED's lines in the log (page faults by default; the breadcrumbs at the start after a lost device, or `RX_D3D12_DRED=1`), `RX_D3D12_MARKERS=2` for the draw (§4). |
| Where does the GPU's time go? | `RX_D3D12_GPU_TIMES`, by pass (§2.1); by D3D12 call, a PIX timing capture (§5.1). |
| When does the GPU run, and what does it wait for? | A PIX timing capture, elevated (§5.1). |
| Where does the CPU's time go? | The replay's line, every 5 s, and CPU samples (§2.1). |
| Are the frames even, or does one stutter? | The frame trace, `RX_VK_FRAME_TRACE=1`, a line a present with what the replay did in the frame; `HOS_PRESENT_TRACE` (§2.1). |
| Which draw or pass draws wrong? | The draw log and `RX_D3D12_DUMP_TARGETS`, against the Vulkan back end (§2.2, §8). |
| What does a shader do, by thread or by pixel? | RenderDoc's shader stepping and pixel history (§6); in the game, `RX_D3D12_BLOCKS`, `RX_D3D12_PROBE` (§2.3). |
| What does a whole frame do, call by call? | A RenderDoc capture (§6). A PIX capture leaves out what the pools hold (§5). |

## 2. In the renderer

Nothing to install. All in `gpu/d3d12/d3d_diag.cpp` and the files it hooks.

### 2.1 Time

- **`RX_D3D12_GPU_TIMES=<presents>`:** timestamps at each pass's edges (19.2 MHz on the B580). Every that many presents
  the log gives the GPU time a frame took in its command lists and in its passes, and the 14 longest passes by their
  targets: a pass that falls below them is not in that report, so a comparison of two reports' lists reads it as gone
  (the 1600x1600 depth passes in the market at 0.13 ms a frame, for one). On the walk route: 19.0 ms a frame in about
  550 passes at 42.7 fps after the save, 26.9 ms in about 1050 passes at 31.5 fps further on, 18.8 ms at 46.3 fps after
  that. The GPU is busy 81 to 87 % of each frame. The timers
  cost about 2 % (43, 32.5 and 46 fps without them). The bounce's copies ([d3d12.md](d3d12.md) §5) are passes of their
  own, `the bounce: copies into VRAM` and `the bounce: copies back to the pools`. In Castle Town's market, 23.4 ms a
  frame in about 588 passes at 21 fps: the GPU is busy half of each frame, and the replay's CPU holds the rest
  ([d3d12.md](d3d12.md) §10.1).
- **`RX_D3D12_GPU_TIMES=<presents>,draws`:** each draw timed too, from its pass's timestamp before it (the pass's first,
  or the draw before's) to one after it (`diag_draw_done`). The report goes on with the draws' time a frame by where
  they read (their geometry copied into the upload ring; in place, each pool through its VRAM mirror; or some geometry
  or storage buffer in a pool in system memory, across PCIe) and by program, the 24 longest, each with its draws a frame
  and its time a draw. A timestamp waits for what came before it, so each draw is timed with the pipeline drained:
  the draws' times rank them, and their sum is more than the passes'. A clear between two draws counts in the second.
- **`RX_D3D12_GPU_TIMES=<presents>,places`:** each command list by its place in its frame (`GPU times by place`, after the
  idle line; the first list after a present is place 0, the 40th and later are summed in one). For each place most frames
  have: how long the replay took to record it since the list before was sent, the GPU's idle before it, how often the GPU
  began it as it was sent (it waited for the replay) and otherwise how long after (it was behind, busy with the lists
  before), its time on the GPU, and the pass it began with most often. Where the GPU waits, a faster replay shortens the
  frame; where it is behind, only less GPU work does.
- **The GPU's idle between lists** (`GPU idle between lists`, after each report of `RX_D3D12_GPU_TIMES`): the gaps from
  one command list's last timestamp to the next's first, each list's submit put on the GPU's clock with
  `GetClockCalibration`. A list the GPU began within 0.25 ms of its submit found it idle: the GPU waited for the replay to
  record it. The line gives:
  - the idle a frame, and the part of it before a frame's first list;
  - the part the GPU waited for the replay, and how long those lists took to record. Of it: the time a queue was stopped
    at a wait for the game's signal; the gaps a stopped queue went on in, split where it went on (before: the game had
    not signaled; after: the replay recorded what follows the wait); and the time the replay ran a queue's work (the
    rest, it had none: it waited for the game's submits);
  - the passes the waited-for lists began with.

  It counts no gap inside a list, and none around a list whose timestamps were dropped (the query ring full).
- **The replay's line:** every 5 s in which the replay ran 1 s or more, or translated programs or made pipelines: the
  time it ran on the game's submitting threads, its longest run, where it went (programs translated, pipelines made,
  waits for ring space, storage snapshots, storage buffers bound in place, texture uploads and the ASTC decodes in them,
  programs read from the program cache) and the ops replayed. Translations and pipelines are the workers' time, their
  parts beside them (Eden's front end, SPIR-V, DXIL); what the replay waited for them, and the draws, dispatches and
  mesh draws left out meanwhile, are its own ([d3d12.md](d3d12.md) §3.6). 3 s of replay in 5 is a frame the CPU holds up. At the
  start the log says what the program cache holds (`the program cache: ... programs kept`), or why it is off.
- **The rings** (at the end of that line): what the upload, view, storage and bounce rings handed out in those 5 s, what
  the bounce copied into VRAM and back to the pools (`copied in`, `back`), the homes it keeps (`homes`: how many, and
  their MB), the waits for the GPU to free room in one and the sends of the open list it forced, and the sampler heaps
  taken in turn, with the waits for the GPU to be past one (`sampler heaps taken`). A ring that waits makes the replay
  and the GPU run in turn. Then the samplers made since the start, the tables they were made in and how many of them
  were distinct (`samplers made`), and their border colours. The host cuts a log line at 1 KB: the line goes on in
  pieces, each `d3d12:   ...`.
- **Every present:** the host's `HOS_PRESENT_TRACE=<csv>` (any back end,
  [profiling.md](dev/reference/profiling.md#switches)) writes a line a present of the game's: its frame, the interval
  since the one before (`interval_ns`, the frame's time) and when the renderer began and ended it, on the host's clock.
  The fps every 5 s hides a slow frame; this does not. On the route, from 120 to 175 s: 2064 frames, median 27.6 ms,
  99th percentile 43.0 ms, 3 over 50 ms.
- **The frame trace:** `RX_VK_FRAME_TRACE=1`, the Vulkan back end's switch, writes a line a present to
  `logs/longshot_frames.csv` (`frames.csv` in the run's profile folder with `HOS_PROFILE=1`): the frame's time present to
  present (`ms`), the replay's waits for translations and pipelines (`pipe_waits`, `pipe_wait_ms`), the draws,
  dispatches and mesh draws left out meanwhile (`left_out`), the translations' and the pipelines' time, the workers' too
  (`translate_ms`, `pipelines_ms`), the texture uploads and their time (`uploads`, `upload_mb`, `uploads_ms`), the replay's
  own time, the draws it saw and the dispatches it recorded, its waits for ring space (`replay_ms`, `draws`, `dispatches`,
  `ring_wait_ms`), the command lists sent, their sending and the waits for a list's slot (`lists`,
  `send_ms`, `slot_wait_ms`), the present's wait for the replay's lock and its time under it (`present_lock_ms`,
  `present_ms`), the menu's frame (`menu_ms`), the last present's end after its line (`frame_end_ms`), the CPU's writes
  collected at the submits (`collect_ms`); then where the game's frame went, as the FPS counter's Breakdown splits it
  (`game_ms`, `render_ms`, `gpu_wait_ms` the swapchain's latency wait, `pace_ms` its Present and XeLL's sleep,
  `wait_render_ms` and `wait_gpu_ms` the game's fence waits, `wait_main_ms`), and the game's main thread over the frame:
  on the CPU, blocked in waits and sleeps, waiting for a virtual core (`main_cpu_ms`, `main_blocked_ms`,
  `main_vcore_ms`); the present on the host's clock (`at_ns`) and its side in an A/B within the run (`ab_side`, §2.4);
  then the replay's runs (`replay_runs`), the time the replaying thread was on a CPU in them (`replay_cpu_ms`: its cycles,
  `QueryThreadCycleTime`, over the time stamp counter's, times each run's time), their time begun on a core of a kind
  slower than the fastest (`replay_slow_ms`: a hybrid CPU's efficiency cores) and their time on the watcher
  (`replay_watcher_ms`); the game's memory pools opened in place and their time (`pools_opened`, `pool_open_ms`,
  [d3d12.md](d3d12.md) §5). A slow frame whose `replay_ms` is a normal one's shows where its time went there; one whose
  `replay_ms` is not says whether the replay worked longer (`replay_cpu_ms`), waited in a wait the trace names, or was
  off the CPU otherwise (preempted, or blocked in a call). The columns the Vulkan trace has too
  keep its names, so `dev.py ab` and `perf.py ab` read both ([profiling.md](dev/reference/profiling.md)). It is left
  out of the program cache's stamp ([d3d12.md](d3d12.md) §3.5): no translation reads it.
- **CPU samples:** the host's sampler, `HOS_SAMPLE_ALL=<file>` ([profiling.md](dev/reference/profiling.md#switches)),
  writes each thread's stack every 2 ms while `<file>.go` exists, as `module+offset` frames. `longshot_d3d12.dll` keeps
  its symbol table, so `llvm-nm -C` (llvm-mingw's) names its frames, static functions too. The replay runs on the game's
  submitting threads and on the back end's watcher (the work a CPU signal lets go on: a frame's main pass at the save);
  the back end's threads are named `mkw_vk d3d12 <what>` (the watcher, retire, worker, prepare), so the sampler takes
  them as it takes the Vulkan back end's, and `perf.py renderer` reads them. A locked instruction draws more samples
  than its time: the lock `ub_read` took had a tenth of the replay thread's samples, and taking it out saved 3 % of its
  time.

### 2.2 What a frame draws

- **The draw log:** `RX_D3D12_LOG_DRAWS=<present>` logs each draw and dispatch recorded after that present
  (`RX_D3D12_LOG_DRAWS_MAX`, 400): program, targets, state, what it binds, and why one is left out.
  `RX_D3D12_LOG_DRAWS_BUSY=N[:after]` takes the frame `after` presents (5) past the first that drew N: `1000:150` is a
  gameplay frame at the save. `RX_D3D12_LOG_DISPATCH`, `RX_D3D12_LOG_SIGS` (each stage's inputs and outputs as the DXIL
  has them) and `RX_D3D12_LOG_TEXTURES` log more.
- **Marks while playing:** with `RX_D3D12_MARK_KEY=1`, F9 in the game's window marks a spot to look at later: the next
  frame's picture goes to `logs/marks/mark<n>_present<p>.png` and its draws to the log (the draw log, 4000 of them unless
  `RX_D3D12_LOG_DRAWS_MAX` says), after the line `mark <n>`. `RX_D3D12_MARK_FILE=<path>`: that file appearing marks too,
  for a test that steers the game (the walk's `touch`). A mark takes the draw log's frame from `RX_D3D12_LOG_DRAWS`.
- **The menu in the shots:** `RX_D3D12_SHOT_MENU=1` makes the shots (a test's, the bug report's, the marks) copy the
  window's buffer, the Insert menu, the start-up screen and the FPS counter drawn over the picture; without it a shot
  is the game's picture alone. `RX_VK_MENU_SCRIPT` presses the menu's keys at set times, so a test opens it without
  typing in the window.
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

`RX_D3D12_NO_INPLACE`, `RX_D3D12_NO_FOLLOW`, `RX_D3D12_NO_ATOMIC_BOUNCE`, `RX_D3D12_NO_DRAW_BOUNCE`, `RX_D3D12_NO_MESH`,
`RX_D3D12_NO_CASTING` and `RX_D3D12_NO_UPSCALE_STUB` each put back what came before a change, to measure the change
against it; `RX_D3D12_LIVE_BOUNCE=0` and `RX_D3D12_BOUNCE_HOMES=0` too (`RX_D3D12_LIVE_BOUNCE=2` measures what a finer
test for global memory would save, and is not safe). `RX_D3D12_NO_PROGRAM_CACHE=1` translates every program at its first
draw of each run, as before the program cache ([d3d12.md](d3d12.md) §3.5). `RX_D3D12_WORKERS=0` makes each translation
and pipeline where a draw first needs it, as before the workers, and `RX_D3D12_PIPE_SKIP=0` keeps the workers but has
every draw wait for its own (§3.6 there). `RX_D3D12_COMPUTE_WAIT=1` has every dispatch wait for its pipeline, and
`RX_D3D12_FALLBACK_DEPTH_HOLD=0` lets a list's depth-only mesh draw run while its colour draw is left out.
`RX_D3D12_HOLD_MS` and `RX_D3D12_HOLD_GPU_MS` tune the waits for the game's signals ([d3d12.md](d3d12.md) §6),
`RX_D3D12_BOUNCE_CAP_MB` the largest buffer the bounce copies (§5 there). `RX_D3D12_BORDER_COLORS=unused` makes a
sampler that samples no border (no address mode of `BORDER`) with a zero border colour; `static` does that, and gives
one that does the nearest of transparent black, opaque black and opaque white. Off by default, the game's colours; the
log names the mode, or says a value is not one. `RX_D3D12_NO_WAVE_FADD=1` gives each invocation's float add to a storage
buffer its own compare-exchange loop ([d3d12.md](d3d12.md) §3.4), and `RX_D3D12_NO_GROUP_FADD=1` each subgroup's sum its
own (no workgroup's sum first); the program cache is made again when either changes.

Within one run, `HOS_AB` flips a switch every 3 s and the frame trace (§2.1) gives each frame's side, so both sides share
the scene, its warm-up and the GPU's clocks ([developing](dev/developing.md#an-ab-within-one-run)). Of this back end's
switches `RX_D3D12_WHOLE_CBUFS`, `RX_D3D12_SEND_EVERY`, `RX_D3D12_UPLOAD_VRAM`, `RX_D3D12_MIRRORS`, the marks'
`RX_D3D12_POINTER_MARKS`, `RX_D3D12_STORE_MARKS` and `RX_D3D12_BACK_MARKS`, `RX_D3D12_KEEP_LIVE`, `RX_D3D12_SEND_IDLE` and
`RX_D3D12_NO_FADD_DISPATCH` (a diagnosis that draws wrong: the dispatches with float adds to storage buffers left out, what
they cost the frame) take part: each is
read once a command list (`list_switches`), so what a list keeps for its later draws is made under one value.
`RX_D3D12_MIRROR_PAGES` too, read once a command list (`mirror_pages_on`), and `RX_D3D12_RECORDER` (`recorder_list_opens`:
a list that turns it off settles it first).
`RX_D3D12_NO_SEND_AT_STOP` takes part too, read at each stop of a queue at a wait (`send_at_stop`), and
`RX_D3D12_SIGNAL_THREAD`, read at each CPU signal that lets a stopped queue go on (`event_signal`). So do
`RX_D3D12_MESH_BATCH` and `RX_D3D12_MESH_NATIVE`, read once a command list (`mesh_batch_most`, `mesh_native_on`; the
native halves are translated either way, their pipelines made at their first native draw), and `RX_D3D12_TEX_HEAPS`,
read at each sampled texture made (`tex_heaps_on`; one placed stays placed). With
`RX_D3D12_GPU_TIMES` (§2.1), periods of 20 s put most of its reports inside one side.

`scripts/dev.py ab` cannot drive this back end yet: it skips the title screen with the options file's Skip title screen
row, which reaches the game through a back end's option hook, and this one has none (`rx_option`, `host/rx_backend.c`), so
its run waits at the title. Start the run yourself with `HOS_AB=<switch>=<value>,3,<warm-up s>` and `RX_VK_FRAME_TRACE=1`,
press through the title, and give the trace to `python -I scripts/perf.py ab logs/longshot_frames.csv`. In the market
(2026-11-20) `RX_D3D12_WHOLE_CBUFS=1` came out +1.16 % in frame time (95 % interval +0.65 to +1.64 %), the replay thread
15.46 ms a frame against 14.78 without it. `RX_D3D12_SEND_EVERY=32` (2026-11-21) came out +6.4 % (+5.7 to +7.3 %): 107
command lists a frame against 37, the GPU 24.4 ms a frame against 23.3, so 128 stayed. With the lists sent at a stop
([d3d12.md](d3d12.md) §6), `RX_D3D12_SEND_EVERY=256` came out −1.3 % (−2.0 to −0.7 %): 27.8 lists a frame against 38.7,
the GPU's idle between lists 2.53 ms a frame against 2.85; `=512` against 256 showed no difference (+0.2 %, −0.5
to +0.9 %; 24.4 lists a frame), so 256 is the default. `RX_D3D12_MIRRORS=1` came out −4.8 % (−5.3 to −4.4 %;
[d3d12.md](d3d12.md) §5.2), so the mirrors are on by default; `RX_D3D12_MIRRORS=0` against it came out +3.5 % (+2.0
to +5.0 %).

## 3. The debug layer and GPU-based validation

- **Install:** Windows' optional feature *Graphics Tools* (Settings, System, Optional features), or from an elevated
  PowerShell: `Add-WindowsCapability -Online -Name Tools.Graphics.DirectX~~~~0.0.1.0`. About 2 minutes, one UAC prompt, no
  restart. It adds `d3d12SDKLayers.dll` to System32, matching the OS's D3D12 runtime, which this back end uses (no
  Agility SDK).
- **Turn on:** `RX_D3D12_DEBUG=1` the layer; `2` adds GPU-based validation of every command list; `3` validates the draw
  log's frame alone (`RX_D3D12_LOG_DRAWS` or `_BUSY`), the other lists' shaders patched to track resource states only
  (`3:none`: not patched). Neither validates a frame of play on this PC yet (§3.1). Messages go to the log as they are
  made, as `d3d12: debug layer: <severity> <id>: <text>` (the first 1000), beside the draw log's line of the draw that
  made them.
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

### 3.1 GPU-based validation

- **What only it sees.** Most views reach the shaders through the view heap by index: shader model 6.6's
  `ResourceDescriptorHeap`, through which Mesa's DXIL follows the page table into the pools. The layer on the CPU cannot
  see which views such a shader reaches. GPU-based validation patches the shaders: an index past the heap, a view never
  written, and a resource read in a state or layout it is not in, each a message.
- **Where its time goes.** The layer patches a pipeline's shaders for the mode a list validates in when a list in that
  mode first binds the pipeline: inside `SetPipelineState`, on the replay's thread (the crash's stack below). The
  device's `PipelineStateCreateFlags` have them made with each pipeline instead, on the worker that makes it. From the
  save's loading on the game binds hundreds of new pipelines, and either way they wait for their patches.
- **What each setting did** on the walk route, 2026-11-18:

  | `RX_D3D12_DEBUG` | Shaders patched | The route |
  |---|---|---|
  | `2` | When bound (the layer's default). | The title menu at 110 to 153 fps, then 0.1 fps from the save's loading on (396 s; one replay run took 228 s). |
  | `2` | With each pipeline (a test build). | 66 compute pipelines took 192 s to make, one 167 s: 0 fps at the loading for 150 s. |
  | `3` | When bound. | The menu at 75 fps, then one frame in 44 s from the loading on. |
  | `3` | The other lists' with each pipeline, the frame's when bound (the default now). | Play from about 115 s at 4 to 10 fps (43 without); at the validated frame's first `SetPipelineState` the layer crashed. The frame's made with each pipeline too: the same crash. |

- **The crash:** an access violation in `D3D12SDKLayers.dll` 10.0.29704.1000, at the same place in both runs:
  `SetPipelineState` → `GBVPatchPipelineState` → `CreatePatchedPipelineState` → `CreatePatchedShaderBytecode<CShader>`,
  which reads through a null pointer it took from the shader, at the first pipeline the validated list binds. Under `2`
  the menu's and the loading's pipelines were patched when bound without it. Whether something in our shaders sets it
  off is not known.
- **What it found:** error 1358 in the save's loading, in both `2` runs: pixel stages reading through SRVs textures in the
  RENDER_TARGET layout, subresources 1, 6 and 7 of a 128x128x6 cube target and a 1920x1080 target. Fixed 2026-11-20
  but where a draw samples the level it writes ([d3d12.md](d3d12.md) §8.5): the loading validated again reports
  none.
- **So:** on this PC it validates the title menu and the save's loading, not a frame of play. A newer layer, the Agility
  SDK's (which this back end would load through `ID3D12SDKConfiguration1::CreateDeviceFactory`), is not tried.
- **Naming a crash in the layer** (or in another Windows DLL): Microsoft's public symbols name its functions.
  1. `llvm-readobj --coff-debug-directory C:\Windows\System32\D3D12SDKLayers.dll` gives the PDB's GUID and age,
     `llvm-objdump -p` its `ImageBase` (0x180000000).
  2. Fetch `https://msdl.microsoft.com/download/symbols/d3d12SDKLayers.pdb/<GUID without dashes><age>/d3d12SDKLayers.pdb`.
     The request names the DLL's build alone.
  3. `llvm-symbolizer --obj=<the DLL> --pdb=<the PDB> -C <ImageBase + offset - 1>` for each `D3D12SDKLayers.dll+<offset>`
     of the log's host backtrace (llvm-mingw's tools).

## 4. DRED

- **The page faults by default;** the breadcrumbs the start after a lost device. A run forces DRED's page faults on and
  its auto-breadcrumbs and their contexts off. A removed device leaves a mark in `cache/` (`d3d12_device_lost.mark`); the
  next start takes it away and forces all three on, once, so a removal that comes again names its operation.
  `RX_D3D12_DRED=1` turns all three on in every run, `=0` turns DRED off. With `RX_D3D12_MARKERS` the passes are
  breadcrumb contexts.
- **What it costs** (2026-11-24, the B580, driver 32.0.101.9175, standing in the market, `RX_D3D12_GPU_TIMES=300`, two
  runs each): the GPU's time a frame with all three on 10.71 and 10.63 ms; the breadcrumbs alone 10.68; the breadcrumbs
  and the page faults 10.61 and 10.79; the page faults alone 9.79 and 9.87; DRED off 9.91 and 9.89. The breadcrumbs
  are the cost (0.8 ms, the scene pass 3.1 against 2.7 ms); the page faults and the contexts cost nothing to be seen.
  The frame there stayed at 10.8 to 11.1 ms either way: the replay bounds it.
- **A removed device** logs what DRED kept: the allocations at a page fault's address and, in a run with the
  breadcrumbs, each unfinished command list's operations around the one that failed and its pass.
- **A hang** (2026-11-18, a native mesh shader, [d3d12.md](d3d12.md) §11): DRED said the device hung, with no page fault.
  With `RX_D3D12_MARKERS=2` (a marker before each draw and dispatch) its report named the draw: list 0, 670 of 933
  operations done, after mark 25 of 29, `native mesh: program <n>, key <key>, indirect`. Without the markers it names
  the operation and the pass only. What in the draw hung (which loop, which branch) no tool shows (§9).
- **`RX_D3D12_SERIAL=1`:** a UAV barrier on everything after each draw and dispatch, so that each waits for the
  one before it, and a removed device's breadcrumbs stop at the operation that faulted rather than at the oldest of
  those the GPU ran together. The log says when it is on. Off by default.
- **Seen too:** a removal by an invalid call at the first present, where DRED had nothing (the GPU had not failed) and
  the debug layer named the cause. The B580 gave no page-fault address for the hang.

## 5. PIX

- **Install:** `winget install --id Microsoft.PIX --exact` (about 2 minutes). Version 2610.28 goes to
  `%ProgramFiles%\Microsoft PIX\2610.28\`, with `pixtool.exe`, the GPU and timing capturers, and
  `PixTimingCapturesMcp.exe` (an MCP server that reads timing captures, with its skill in `skills\`).

### 5.1 Timing captures

- **They need an elevated pixtool on this PC.** A timing capture records the kernel's trace (processes, threads,
  context switches), and Windows refuses that session to this account although it is in *Performance Log Users*:
  `logman start "NT Kernel Logger" -p "Windows Kernel Trace" (process,thread,cswitch) -ets -o k.etl` is denied, while a
  session of the `Microsoft-Windows-DxgKrnl` provider starts. pixtool does not say why: unelevated,
  `pixtool attach <pid> take-new-timing-capture <file.wpix> --duration=1000` stops at "Starting New Timing Capture" until
  killed, `--no-cpu-samples --no-callstacks` too (three tries, on a process that draws nothing).
- **Procedure** (run on 2026-11-18: one UAC prompt, three captures). The game runs unelevated, through the queue as
  always; only the capturer is elevated, and it waits for the game rather than the game for it:
  1. Start `gpu/d3d12/bench/pix_timing.ps1` elevated (the person's UAC prompt): `Start-Process powershell -Verb RunAs
     -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','<it>','-Dir','<out>','-Runs','<the runs' root>'`.
     For each `<out>\cap<N>.go` that appears, it takes the game's pid from the newest run's `manifest.json`, checks that
     it is `longshot.exe`, and runs `pixtool attach <pid> take-new-timing-capture <out>\cap<N>.wpix --duration=3000`.
  2. Run the route with the walk driver's `touch:<out>/cap<N>.go` at the spots, and `RX_D3D12_MARKERS=1`.
  3. Read each with `gpu/d3d12/bench/pix_read.py <capture> <folder>`: it runs PIX's `PixTimingCapturesMcp.exe` (an MCP
     server on stdin and stdout), exports the GPU's work items of the game's busiest queue, the D3D12 calls of each
     thread that made some and those threads' CPU samples, and prints what follows (`--report-only` prints it again
     from the folder).

  A capture of 3 s is 55 to 59 MB, written 4 to 5 s after its trigger. PIX's `skills\pix-timing-capture-analysis`
  describes the server's tools.
- **What it records:** each D3D12 call of the process, with its thread and time on the CPU (459,380 in 3 s at the save),
  and the GPU's work for each call, with its start and end on the same clock (455,188 items): draws, dispatches,
  ExecuteIndirect, copies, barriers and the markers' BeginEvent and EndEvent. Every thread's context switches and CPU
  samples (1 kHz, with stacks). No events were lost. It copies no pools: they stay opened in place.
- **What it showed**, on the walk route at the save, further on and after the walk:

  | | At the save | Further on | After the walk |
  |---|---|---|---|
  | fps during the capture (around it) | 37.5 (41) | 25.5 (29.5) | 36.9 (43) |
  | GPU busy, of the time its work spans | 72.6 % | 70.8 % | 72.1 % |
  | GPU idle a frame, median | 7.0 of 26.6 ms | 11.5 of 39.4 ms | 6.4 of 26.6 ms |
  | GPU idle in gaps of 0.1 ms or more | 825 ms, 719 gaps | 864 ms, 341 gaps | 837 ms, 431 gaps |

  - **Every gap of 0.1 ms or more is between two submits**, none inside a command list. In all but 11 of the 1491, the
    GPU went idle while the next submit was still being recorded, and started it 0.04 to 0.09 ms (median) after its last
    call. The GPU waits for the replay to record the next list, not for a fence, and no recorded list is held back.
  - **In those gaps** the submitting thread ran our replay, or the D3D12 runtime and Intel's driver under it: 45 to 74 %
    of the game's main thread's samples, 88 to 94 % of the presentation thread's. The rest of the main thread's (22 to
    49 %) were the game's own code, before it submits.
  - **A frame's shape** (at the save): its first lists were recorded 5 to 9 ms before the GPU ran them; at its end come
    small lists, 0.3 to 1.3 ms of recording each, and the GPU idles 0.3 to 1.2 ms before each.
  - **By call** (time where items overlap split between them): ExecuteIndirect (the game's indirect draws and the mesh
    fallback's dispatches) 28 to 36 % of the GPU's busy time, Dispatch 29 to 31 %, ResourceBarrier 13 to 14 % (1250 to
    2580 barriers a frame), DrawIndexedInstanced 12 to 16 %, CopyBufferRegion 3 to 4 % (450 to 920 a frame).
- **Its limits:**
  - **It costs** 10 to 15 % of the frame rate, and it slows the recording itself (each call is an ETW event): the idle it
    shows is 6.4 to 11.5 ms a frame where `RX_D3D12_GPU_TIMES` gives 2.6 to 4.8 (§2.1). Where the GPU idles is right;
    how long is not.
  - **No passes.** Our markers are BeginEvent with metadata 0 (§5.2): a timing capture keeps them as calls without their
    text (its manifest: "0 GPU event definitions"), so its times are by call, not by pass. It names events written in
    WinPixEventRuntime's format.
  - **Modules, not functions:** `longshot_d3d12.dll` has no PDB, so its stacks stop at the module. The host's sampler names
    our functions (§2.1).

### 5.2 GPU captures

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
  the copies was lost. A capture is not the frame the game draws without it: RenderDoc's is (§6).
- **Cost:** one frame at the save: a 2.1 GB capture of about 7000 events, about 3 minutes a run.
- **Not tried:** counters (`save-event-list --counters=*`) and Intel's counters in PIX.

## 6. RenderDoc

- **Install:** the portable zip of 1.47 from renderdoc.org, unpacked to `%LOCALAPPDATA%\Programs\RenderDoc\` (its folder
  `RenderDoc_1.47_64`; the newest such folder is used). It needs no administrator and registers no Vulkan layer, so the
  Vulkan back end is untouched. Its Authenticode signature checks.
- **Its UI, once:** the first start of `qrenderdoc.exe` asks about analytics in a window, and that window holds any
  `--python` script until it is answered. Answer it, or set `"Analytics_TotalOptOut": true` and
  `"CheckUpdate_AllowChecks": false` in `%APPDATA%\qrenderdoc\UI.config`, so that nothing leaves the PC. It starts an adb
  server (`plugins\android\adb.exe`) that outlives it: stop that one.
- **Capture:** `RX_D3D12_RENDERDOC=<path template>`, with the draw log's frame. `renderdoc.dll` comes from
  `RX_D3D12_RENDERDOC_DLL`, else the installer's in Program Files, else the portable one; a game RenderDoc launched uses
  the one in it. The overlay is off; RenderDoc's API validation is on with `RX_D3D12_DEBUG`. With `RX_D3D12_PIX` set too,
  PIX captures and RenderDoc is not loaded.

### 6.1 What it keeps of a frame

- **The pools stay opened in place.** RenderDoc 1.47 wraps `ID3D12Device13::OpenExistingHeapFromAddress1`: the capture
  holds each pool's heap (4465 of them at the save) with its contents. One frame at the save: 3119 actions (749 draws,
  259 dispatches, 140 indirect, 618 copies), a 6912 MB file (7374 MB with the pools mapped), 7.7 s for that frame.
- **What the game writes into its pools during the frame.** RenderDoc takes what the CPU wrote into *mapped* memory at
  each submit (`Coherent Mapped Memory Write` in the capture), and a heap opened in place is not mapped: the first
  capture took the upload and storage rings' writes alone. While RenderDoc is in the process the back end now keeps each
  pool's buffer mapped (`open_pool` in `d3d_memory.cpp`), and the capture takes the pools' writes too (79 at the save).
- **Shader model 6.6's heap indexing:** a dispatch's storage buffers, reached by index into the view heap, are its
  descriptors in RenderDoc (`GetDescriptorAccess`: 3 read-write buffers and 2 constant buffers for one). For the tables
  over the whole heap its log says `Skipping large, most likely 'bindless', descriptor range`, and lists the views the
  shaders reached instead.
- **Works:** replay on the B580 (not degraded, 12 to 37 s to open, 6.6 GB of memory), pixel history (a pixel of the
  frame's largest target: 2 changes, 4.3 s), stepping a pixel shader (140 steps) and a compute thread (64 steps) in the
  DXIL Mesa makes, without debug information. Mesh and amplification shaders are not tried (native mesh shaders are off,
  [d3d12.md](d3d12.md) §7.1).

### 6.2 Whether the replay draws what the game drew

- **The check:** the game's own dump of the captured frame (`RX_D3D12_DUMP_TARGETS`, as the frame left each target)
  against each target as the replay leaves it, matched by guest address and size (§6.3).
- **Two replays of one capture agree:** 73 and 77 of the 83 and 88 targets alike to the byte, the rest in a few texels
  (0.004 % at most): the atomics' order.
- **The replay and the game do not:** of 83 targets, 64 alike in the first capture and 48 in the second (pools mapped).
  The rest are the lit and post-processed images (1920x1080, 960x540, 2560x1440: nearly every texel, by about 0.006 to
  0.02 on a 0 to 1 scale, and the HDR image's infinities in other places), the fog's volumes (36 % of texels), one face of
  a cube target, and in the second capture depth targets in 6 % of texels by under 0.02. Mapping the pools did not
  change the lit images: why they differ is not known. What the game does that the replay need not repeat: textures read
  while still in the RENDER_TARGET layout (§3.1's error 1358, undefined), and the game's CPU rewriting a pool after a
  submit and before the GPU reads it (the replay has each pool as it was at the submit). §9 says how to tell them apart.
- **So:** a replay is right about the calls, the state, the resources, the views a shader reaches, what a shader does
  with its inputs, and the geometry. The values in the lit and post passes are the replay's: check them against
  `RX_D3D12_DUMP_TARGETS` before taking them for the game's.
- **Not for numbers.** Its GPU durations add up to 256 ms for the frame, where the game's GPU takes about 19 ms one there
  (`RX_D3D12_GPU_TIMES`): the replay times each event alone. Its counters on the B580 are the 15 of D3D12's pipeline
  statistics and the GPU duration; no hardware counters.
- **It costs frames while it waits.** From 120 to 175 s of the route, after its capture: 31.8 fps and 81 frames over 50 ms
  with RenderDoc in the process, 37.5 fps and 3 without (one run each). Measure without it.

### 6.3 Procedure

1. **Capture** (mode `shared`): the route with `RX_D3D12_RENDERDOC=<folder>/cap RX_D3D12_LOG_DRAWS_BUSY=1000:150
   RX_D3D12_LOG_DRAWS_MAX=3000 RX_D3D12_DUMP_TARGETS=<folder>/dump`. The log says when the capture begins and where it
   was written (`<folder>/cap_capture.rdc`).
2. **Check** (mode `gpu`, 2 to 4 minutes): `RDC_CAPTURE=<folder>/cap_capture.rdc RDC_OUT=<folder>/check
   RDC_DUMP=<folder>/dump qrenderdoc.exe --python gpu/d3d12/bench/rdc_check.py`. `report.txt` gives the actions, the
   pools opened, the CPU writes taken (by what they wrote), and with probes on (`RDC_PROBES=0` turns them off) a draw's and
   a dispatch's views, pixel history, a shader stepped and the counters; it saves the dump's targets from the replay.
3. **Compare:** `python -I gpu/d3d12/bench/rdc_compare.py <folder>/check <folder>/dump`: each target alike, alike within
   1e-3, or the share of texels and the values that differ. `--pair <check A> <check B>` compares two replays.
4. **Delete** the capture, the dump and the check folder: they are made from the game.

## 7. Shader and system tools

- **DXC** (the GitHub release, v1.9.2609): `dxc -dumpbin <file.dxil>` disassembles `RX_D3D12_DUMP_DXIL`'s files, `dxv`
  validates them. The game does not need it: the back end signs its shaders with the BYPASS hash.
- **Mesa's `spirv2dxil.exe`** (mesa-dist-win 26.2.6, the build of the back end's `spirv_to_dxil.dll`) failed offline on a
  stage the DLL translates: read the back end's own dumps instead.
- **SPIRV-Cross** (`vulkan-sdk-1.4.363.0`): `spirv-cross <file.spv> --vulkan-semantics` gives GLSL to read; it fails on
  stages with variable pointers.
- **SPIRV-Tools** (`spirv-dis`, `spirv-val`): `tests/test_d3d12_snorm_attributes.py` validates with `spirv-val` when it is
  on PATH.
- **PresentMon 2.6.0** comes with Intel's graphics software
  (`%ProgramFiles%\Intel\PresentMon\PresentMonConsoleApplication\PresentMon-2.6.0-x64.exe`), for each frame's time on
  the display, the GPU's busy time in it and the present mode. Unelevated it starts and stops its trace and writes no CSV:
  it saw no present, not the game's (`--process_id`, 20 s of the route) nor any other process's (6 s over all of them).
  Elevated: not tried. Intel's PresentMon app, installed with it, reads through its own Windows service: not tried.
- **WPR** is built into Windows; **WPA and GPUView** (Windows ADK) are not installed. Both record the same kernel trace as
  a PIX timing capture, and need the same elevation (§5.1).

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

## 9. What no tool shows yet

What cannot be seen today, whether it would change what gets done, and the cheapest way to see it, the ones that matter
most first. On the walk route the GPU is busy 81 to 87 % of each frame (§2.1): those frames are lost on the GPU's side.
In Castle Town's market it is busy half of each frame, and the replay's CPU holds the frame (§2.1).

The GPU's timeline, first in this list until 2026-11-18, is seen now: a PIX timing capture (§5.1) shows the GPU idle
between two submits, the next one still being recorded.

| Not seen | Would it matter? | The cheapest way to see it |
|---|---|---|
| The time of each program's draws and dispatches in the game. Passes are timed; a PIX timing capture times each call but names none (§5.1); RenderDoc's times are the replay's, over 13 times the game's. | Yes, where the GPU holds the frame: the GPU's 19 to 27 ms a frame on the route are in 550 to 1050 passes, and which programs cost them is not known. | Each draw timed, summed by program and by where it reads: `RX_D3D12_GPU_TIMES=<presents>,draws` (§2.1), built 2026-11-22. Or the markers in WinPixEventRuntime's format, which a timing capture names: not built. |
| Whether a frame of play reads views or resources wrongly: heap-indexed views, layouts. GPU-based validation does not get there on this PC (§3.1). | Yes: it found textures read in the RENDER_TARGET layout at the loading, and play has more passes of the same kinds. | The loading's 1358s are fixed, and it validates without error ([d3d12.md](d3d12.md) §8.5, 2026-11-20). A newer debug layer (the Agility SDK's) might reach play: not tried. |
| Why the replay's lit images differ from the game's (§6.2). | Yes: until then a replay's values in those passes are not the game's. | Capture and compare again (§6.3): the loading's 1358s are fixed ([d3d12.md](d3d12.md) §8.5), and the draws that sample the target they write are counted in the replay's line (at the loading, three programs in the 1920x1080, 960x540 and 480x270 images). Then a switch that has the replay wait for the GPU at each submit, so that the game cannot rewrite a pool the GPU has yet to read: if the game's frame then matches its replay, that race is real. |
| Why a program is slow on the B580: occupancy, stalls, caches, bandwidth. | Not until the costly draws are known. | Intel's counters (PIX's Intel plugin, or Intel GPA, not installed). RenderDoc has none on Intel. |
| What in a draw hangs the GPU. DRED with markers names the draw, nothing inside it. | For native mesh shaders, off until their hang is understood ([d3d12.md](d3d12.md) §11). | The program writing how far each thread got into memory the CPU reads after the removal. Not built. |
| The frame on the display: present mode, when it was shown, the GPU's busy time in each frame. | Some: the stutters are the replay's (`HOS_PRESENT_TRACE`) until the frame rate is steady. | PresentMon, elevated (§7). |
