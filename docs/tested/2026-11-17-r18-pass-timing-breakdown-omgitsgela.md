# run18 (BC-5 dataset) — where a Field frame's GPU time goes, from the profiled log (omgitsgela, Deck LCD)

- Date: 2026-11-17 (this row written 2026-11-18; the run itself is `mesh2245-drive-r18`, `PT=2` + `RX_VK_PROF_FINE=1`, overlay `rt-rc6-bc0`, Hyrule Field save, 640x400 internal).
- Profiler distortion for these numbers: ~0.3 fps, measured by the run20/run21 pair (`2026-11-17-profiler-distortion-pair-omgitsgela-run20.md`).
- Second steady span block (the first reports `4380 spans not timed`; the second reports none): 27.7 fps profiled steady; 24.67 ms a frame in spans, 0.76 ms glue.
  - `m pass` 9.202 ms (36.2%, 168.6 spans, 1781 draws) — the game's recorded render passes.
  - `m dispatch` 6.898 ms (27.1%, 147.4 spans) — the game's own compute.
  - `m fb` 6.821 ms (26.8%, 69.8 spans) — this emulator's mesh fallback (see #1477 BC-0: ~1.5 ms of it is our record export, the rest the game's decode programs).
  - `m barrier` 1.435 ms (5.6%, 468.4 spans); ubupd/xfer/event/clear 0.310 ms.
- Inside the pass pool, the costliest program runs: `e5352329f424a12b` 0.82 ms/frame (4 draws at 205 us), `433071845262aae6` 0.55 (2 at 274 us), `ccee684e4fd30717` 0.40 (2 at 202 us), `701ae221d88b2908` 0.34 (5 at 68 us), `695ed228eb27e703` 0.30 (22 at 14 us). Costliest dispatches: `ee7764a6b1ef459c` 1.36 ms, `27ee9883e2a20323` 1.04 ms. Churn: `ffb53ed102dd9908` 670 draws/frame at 0.61 us; `755a777ada52677d` 53 dispatches/frame, 0.23 ms total.
- Conclusion: no single hidden block; the frame is three ~equal pools, and no one pool's removal reaches 30 fps while turning (the whole mesh pool is ~2 fps, per the ceiling pair row). The named keys are where follow-up work starts (skip pilot: dukenheimer, #1477; cold SPV probes: omgitsgela).
- Raw: `~/longshot-investigation/mesh-2245/runs/mesh2245-drive-r18/` on the Deck; the full BC-5 reading is #1477's `issuecomment-48043`.
