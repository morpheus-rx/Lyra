# Direct3D 12 back end: continuing the work

For whoever picks this up next: where the back end stands, what is open, how it was worked on and with which tools.
The design is in [d3d12.md](d3d12.md), the diagnostics in [d3d12-tools.md](d3d12-tools.md); this page only points into
them. Written 2026-11-28. Everything measured here comes from **one PC** (Intel Arc B580, Windows 11, 2560x1440). An
Arc A750 (an outside tester), an RTX 3070 and an RX 9070 XT (the Test Farm, 2026-11-23) ran earlier heads only (§3).

## 1. Where it stands

- **Opt-in.** `RX_D3D12=1` starts `longshot_d3d12.dll` in place of the Vulkan back end; Vulkan starts when the DLL or
  Mesa's `spirv_to_dxil.dll` is missing or does not start. Nothing changes for a player who does not set it.
- **It plays.** OoT boots, loads a save and plays through Castle Town, Hyrule Field, the Deku Tree and Kokiri Forest
  with the picture the Vulkan back end draws, on the B580.
- **Expect wrong pictures.** Only a few places have been compared with Vulkan's picture, side by side: the save at
  Castle Town's gate, the market, Hyrule Field, the Deku Tree's inside and Kokiri Forest, each from one camera position
  and at one time of day. Every picture fault found so far was found by looking, in a place someone happened to visit
  (the market's windows, a fog edge in Kokiri Forest that is not explained yet). The rest of the game, its dungeons,
  cutscenes, effects, weather and menus, is not checked: more faults are certain to be there. A wrong picture is
  expected at this stage, not a surprise; report it with the place and what Vulkan draws there.
- **It is slower than Vulkan here.** Median frame time on a route of six teleports (uncapped, the same save and
  settings, the two back ends in turns):

  | Place | Direct3D 12 | Vulkan |
  |---|---|---|
  | The save (Castle Town's gate) | 14.6 ms | 10.7 ms |
  | Castle Town's market | 14.4 ms | 10.2 ms |
  | Hyrule Field | 14.7 ms | 9.2 ms |
  | Inside the Deku Tree | 15.4 ms | 8.6 ms |
  | Kokiri Forest | 14.6 ms | 8.4 ms |

  Direct3D 12's column is one run of 2026-11-28 with today's default, before the last rebase; Vulkan's is the mean of
  two runs of an earlier session that week.
  Where the difference comes from is §3.
- **Built alone.** `python -I scripts/dev.py d3d12` builds the DLL; a full game build does not make it yet, and no CI
  job builds it ([d3d12.md §10.1](d3d12.md#101-building-and-running-it)).

## 2. Before you build

- **Microsoft's D3D12 headers are not in the repository.** The build takes them from the build tools' CPM packages.
  The pin is in `builder/tools/pins.sh`, but the packages' archive carries them only after a maintainer runs *Make
  tools* for `linux-x64/cpm` and `windows-x64/cpm` on main. Until then: fetch the pinned commit and set
  `LONGSHOT_DIRECTX_HEADERS` (the two commands are in d3d12.md §10.1).
- **Mesa's `spirv_to_dxil.dll` is still committed** (`third_party/mesa-spirv-to-dxil`, pinned by URL and SHA-256 in its
  `PROVENANCE.md`). Its public archive is a `.7z`, which the tools' container cannot unpack. To fetch it instead: a
  `windows-x64` tool recipe with p7zip in the tools' image, as SDL has one.
- **The shader stamp.** `gpu/d3d12/d3d_shader.*`, `d3d_bank.cpp`, `d3d_progcache.cpp` and the shared recompiler under
  `gpu/vk/eden` are in the program cache's stamp: a change there translates every program again at the next start (a
  session of stutter). The recompiler's files are in the Vulkan back end's stamp too. Say so in the pull request.

## 3. What is open, most useful first

1. **The mesh fallback's GPU time.** The game's mesh-shader draws run as compute dispatches and a draw
   ([d3d12.md §7](d3d12.md#7-mesh-path)). That is 1.6 ms of GPU time a frame at the save and 5 to 7 ms in the field and
   the forest; the Vulkan back end draws the same programs with native mesh shaders. It is the largest part of the
   difference in §1.
   - A native path (SPIRV-Cross to HLSL, then DXC) was written and taken out of the pull request before review: two more
     vendored libraries for about 0.3 ms a frame in one run. What it taught: native and fallback positions are not
     bit-equal, so every draw of one culled list must take one route, or the depth test fails between them (grass that
     glows). 16 mesh programs did not translate (a warp built in divergent control flow).
2. **`RX_D3D12_GP_TABLE=4` draws the market's windows white.** It is the faster form (about 1 ms a frame), and it was
   the default until 2026-11-28. Its table-alone program for one of the game's programs gives a wrong picture, though
   `=3`'s table branch, the same SPIR-V without the outer branch, gives the right one from the same memory
   ([d3d12.md §3.8](d3d12.md#38-the-storage-buffer-tables-in-a-loop), `tests/test_d3d12_gp_table_default.py`). Ruled
   out: the memory either form reads (compared on the CPU), a stale program cache, the rule that sends a draw to the
   search. Not yet looked at: the DXIL Mesa makes of the two forms, and which stage (vertex or fragment) differs. Start
   there: translate that one program both ways and compare the DXIL (`dxc -dumpbin` disassembles it).
3. **A crash after a teleport, Direct3D 12 only.** 8 in about 1,400 teleports on this PC up to 2026-11-26, none in
   about 1,350 under Vulkan. The game's own code faults reading a bad pointer from its own memory right after a load.
   Ruled out as the only cause: memory the game frees while a heap is open over it (fixed in the host, the refused
   decommit), the order pools close in, late clears and late uniform updates. Not explained. A crash dump series with
   `RX_D3D12_DRED=1` is the next step; say which commit and how many teleports with every result.
4. **The replay's CPU time.** In the market the frame waits for the replay, not for the GPU
   ([d3d12-tools.md §2.1](d3d12-tools.md#21-time)): GPU time saved there moves the frame by about half of itself.
5. **Other GPUs.** On the Test Farm an earlier head hung loading the market on an RTX 3070 (1 of 3 starts) and an
   RX 9070 XT (2 of 3); an Arc A750 drew the title's text on solid boxes and lost its device after about 15 minutes.
   None of the three has run a head since, and none of it was seen on the B580. Ask the Test Farm on the pull request
   ([AGENTS.md](../AGENTS.md), *Testing on hardware you don't have*); it needs the builder to place the DLL first (7). `RX_D3D12_FRAGZ_NUDGE` and the 16-lane wave
   handling ([d3d12.md §3.4](d3d12.md#34-16-lane-waves)) are Intel-specific and are the first places to look.
6. **`gpu/d3d12/d3d_draw.cpp` is 6,700 lines.** Splitting it changes no behaviour but moves the text many checks cut
   their functions from (`tests/srccut.py` anchors): do it as its own pull request, with nothing else in it.
7. **What a full game build, the launcher and CI need** to offer the back end as an option: a CI job that builds the
   DLL, the builder placing it and Mesa's DLL in the game folder, and Intel's XeSS licence text beside its DLLs.

## 4. How the work was done

- **One measuring procedure.** The same save, the same route of teleports, the same settings, the two back ends in
  turns in one game folder, through the job queue in `timing` mode ([measure a change](dev/developing.md#measure-a-change)).
  Three things cost whole sessions when they were skipped:
  - **Look at the screenshots before the numbers.** A run that drew the wrong picture was faster more than once.
  - **Anchor the windows at the arrival** (`control: state loading -> play at frame N` in the log), not at the trace's
    first frame: the two back ends' traces start seconds apart.
  - **Measure only while nothing else compiles on the PC.** Checks compiling beside a timing run moved its medians.
- **One run that answers the question, not many that guess.** For a wrong picture: a switch that changes one thing for
  one program, stepped while the game runs, with a screenshot a step. Then the program's draws in the draw log
  (`RX_D3D12_LOG_DRAWS`), then its SPIR-V. Compare memory on the CPU where a mirror is mapped rather than by reading it
  back from the GPU.
- **A fix is two commits:** a game-free check under `tests/` that fails for the bug's reason, then the fix
  ([fix-with-test](../.claude/skills/fix-with-test/SKILL.md)). Most checks cut a function out of the source and run
  it against stand-ins, so they also break when a function is only moved: run the checks that read a file you change
  (`git grep -l <file name> tests`).
- **Write the dead ends down.** d3d12.md keeps what was tried and gained nothing beside the part it belongs to, with the
  number. Read the section before optimising its part; add yours when a change gains nothing.

## 5. Tools

| For | Tool | Where |
|---|---|---|
| Building the DLL alone | `scripts/dev.py d3d12` (llvm-mingw, `gpu/d3d12/build.py`) | d3d12.md §10.1 |
| Runs on a shared PC | the job queue, `scripts/dev.py queue run` | [developing](dev/developing.md#share-a-pc-the-job-queue) |
| Driving the game | the control bridge, `scripts/longshot_ctl.py` (launch, press, teleport, shot, wait) | its `--help` |
| A/B of a switch or a change | `scripts/dev.py ab`, and `HOS_AB` for a switch flipped within one run | [measure](../.claude/skills/measure/SKILL.md), d3d12-tools.md §2.4 |
| Where a frame's GPU time goes | `RX_D3D12_GPU_TIMES` | d3d12-tools.md §2.1 |
| What a frame draws | `RX_D3D12_LOG_DRAWS`, `RX_D3D12_DUMP_TARGETS` | d3d12-tools.md §2.2 |
| Inside a shader | `RX_D3D12_BLOCKS`, `RX_D3D12_PROBE`, `spirv-dis`, `spirv-val` | d3d12-tools.md §2.3, §7 |
| Wrong use of the API | the debug layer and GPU-based validation, `RX_D3D12_DEBUG` | d3d12-tools.md §3 |
| A removed device | DRED, `RX_D3D12_DRED` | d3d12-tools.md §4 |
| The GPU's timeline, a frame's calls | PIX (`gpu/d3d12/tools/pix_timing.ps1`, `pix_read.py`) | d3d12-tools.md §5 |
| Whether the replay draws what the game drew | RenderDoc (`gpu/d3d12/tools/rdc_check.py`, `rdc_compare.py`) | d3d12-tools.md §6 |
| The frame on the display | PresentMon | d3d12-tools.md §7 |

- **Every switch** is a row in `gpu/vk/switches.def` with its default and what the other values do;
  `tests/test_d3d12_switch_docs.py` holds each to a mention in the two documents.
- **What the tools make stays on the PC**: captures, dumps, logs and screenshots are made from the game
  ([CONTRIBUTING.md](../CONTRIBUTING.md#the-rule-with-no-exceptions)). Logs carry guest addresses and program keys: mask
  them in a line you quote.
- **Written with an AI coding agent** (Claude Code) under the direction of the pull request's author: the commits say
  so in their trailers. Sub-agents read, wrote checks and made mechanical changes; the DLL builds, every game run and
  what went into a commit stayed with one session, and every claim in the documents has a run or a check behind it.

## 6. Reading order for a reviewer

1. [d3d12.md](d3d12.md) §1 and §2: the short answer and the modules.
2. `gpu/d3d12/d3d_api.cpp` and `d3d_device.cpp`: the entry points and the device.
3. `d3d_replay.cpp`, then `d3d_draw.cpp`: how a submit becomes command lists (d3d12.md §4 to §6).
4. `d3d_shader.cpp` and `d3d_progcache.cpp`: translation and its cache (§3).
5. `d3d_memory.cpp` and the mirrors in `d3d_draw.cpp`: guest memory on the GPU (§5).
6. `d3d_texture.cpp`, `d3d_present.cpp`, `d3d_temporal.cpp`: textures, the present and the upscalers (§8, §9).
7. The shared code it touches: `gpu/vk/eden` (profile flags the Vulkan back end does not set), `host/hos_mem.c` and
   `host/hos_svc.c` (a refused decommit), the Insert menu's rows.
