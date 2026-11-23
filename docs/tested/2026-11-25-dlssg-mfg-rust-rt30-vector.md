| Date | Build | OS / desktop | GPU / driver | CPU / RAM | Settings | Where | Result |
|---|---|---|---|---|---|---|---|
| 2026-11-25 | Longshot `linux/dlssg-mfg` at `9acb32de`, Rust builder `v3.1.1-63-g9acb32de` | Arch Linux, Wayland; windowed 3440x1440 output | NVIDIA GeForce RTX 3090, 620.70.06 | AMD Ryzen 7 7800X3D, 32 GB RAM | NVIDIA DLSS and experimental MFG enabled; `RX_VK_DLSS=1`, `RX_VK_DLSS_FG=1`; isolated options and repository scrubbed `castle-gate` save; 2x, Off then 3x, Off then 6x | Builder and update through the build queue; gameplay through shared queue job `mfg-rust-live-final`, 180 game frames of movement at each multiplier | Rust builder built and staged `.longshot_linux_dlssg_mfg` and `liblongshot_dlssg_unlocker.so`, with `dlss_mfg: true` in `longshot_build.json`. An MFG-off update removed both staged files and recorded `dlss_mfg: false`; an MFG-on update restored them and recorded `true`. The game autoloaded the companion, reported up to five made frames, retargeted the local module with Vulkan result 0, and created DLSS-G features with 1, 2 and 5 made frames per set at 2x, 3x and 6x. Representative last-600-present windows had 600, 599 and 599 made by DLSS-G, with 0 refused. The game exited 0. The screenshot and raw logs remain on this PC. |

### Final verification for PR #2532

The Rust builder pack, MFG updates and 12 gameplay sessions below used `982b6e1d` on base `4687ad58`. The PR on base `201f8868` also moves companion autoload ahead of Tracy and layout initialization. A targeted game-free test verified that Tracy starts after the companion exec. The 12 repeated runs predate this fix. The full pinned equivalent of `mise run test` passed on the corrected PR source with eight workers: 852 passed, zero failed, nine skipped. On base `201f8868`, the new pack and MFG-on update completed. A current-source queued off/on 3x smoke pair reached Hyrule Field with the Dev FPS counter and zero cold frames; the on run ended with 600/600 DLSS-G presents in its last window. One pair is too few for a performance verdict. The Rust builder pack and both MFG update directions also passed on the earlier gameplay build.

On Arch Linux with an RTX 3090 and driver 620.70.06, each multiplier had two interleaved off/on pairs in Hyrule Field with the camera stationary. All 12 sessions used the same marked build and the built-in Dev FPS counter for 45 measured seconds each. `RX_VK_FRAMEGEN` was `0` for off and `1` for on. Each cell gives the median across the two sessions for that setting.

| Multiplier | Game FPS, off | Game FPS, on | Game-frame ms, off | Game-frame ms, on |
|---|---:|---:|---:|---:|
| 2x | 105.4 | 74.4 | 9.45 | 13.41 |
| 3x | 104.5 | 64.8 | 9.53 | 15.40 |
| 6x | 102.7 | 47.1 | 9.70 | 21.19 |

All sessions recorded zero cold or noisy samples. Every MFG-on session reported 600/600 DLSS-G-generated presents in its final 600-present window. `dev.py ab` exited 3 because it captured transient `sim_turf_*` option-label differences before warmup (`Load an area` versus numeric values). The table reports manually aggregated, descriptive game-rendering measurements. A formal A/B verdict, display FPS, frame pacing, latency and moving-scene visual quality remain unverified.
