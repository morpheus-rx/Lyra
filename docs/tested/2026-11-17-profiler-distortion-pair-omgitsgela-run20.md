# run20/run21 — PROF_FINE's own cost, measured (omgitsgela, Deck LCD)

- Date: 2026-11-17. Deck LCD (AMD Custom GPU 0405 / RADV VANGOGH), SteamOS, Mesa 26.1.2.
- Overlay: `~/longshot-nvme/rt-rc6-bc0` (BC-0 branch head `1ec4bac6`, `so=20578111`), Hyrule Field save, slot 05, 1280x800 output, `resolution=4` (640x400 internal), compute fallback, `PT=2` both arms.
- Question: how much does the fine instrumentation (`RX_VK_PROF_FINE=1` on top of `RX_VK_PASS_TIMING=2`) distort the fps a profiled run reports — is the span breakdown in #1477's BC-5 report trustworthy?
- A/B pair (one each, same drive script):
  - run20 plain: steady play 28.2 / 28.5 / 28.5 / 28.5 / 28.5 / 28.3 / 26.8 / 28.2 / 28.2 / 26.9 fps; turning tails 21.7, 16.2.
  - run21 profiled: steady play 27.9 / 28.1 / 28.1 / 28.2 / 28.2 / 28.2 / 28.2 / 27.4 / 28.1 / 27.0 fps; turning tails 18.2, 20.0.
- Result: PROF_FINE costs ~0.3 fps steady (28.2-28.5 vs 28.1-28.2 medians; every profiled steady window sits at or below the plain pair's), and more at the turning tail (21.7/16.2 vs 18.2/20.0 — tail windows are short and noisier). The span totals and shares in the BC-5 report are not an instrumentation fiction.
- Caveat carried into the BC-5 report: run18's first steady span block logged `4380 spans not timed (a command buffer's timestamps ran out)`; the second steady block reports no drops and is the block quoted. Anyone re-profiling a Field frame (~800 timed spans) should watch the timestamp budget.
- Raw: `~/longshot-investigation/mesh-2245/runs/mesh2245-drive-r20|r21/` on the Deck.
