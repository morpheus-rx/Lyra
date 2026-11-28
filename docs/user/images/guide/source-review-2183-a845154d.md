# Graphics guide image: #2183 rebased onto main a845154d

Retain `settings-graphics.png` after rebasing #2183 (the Debug tab's Game queue priority row) onto `main` a845154d. The
PNG, its dimensions and SHA-256, its caption, capture date, version, `captured_source` and capture conditions are
unchanged; no new capture was made.

`main` brought #2439 (the upscaler network's f16 pair dot products on RADV: an `mma_stage_b_try` flag in
`gpu/vk/device_policy.h` and a `mixed_dot_f16` device field in `gpu/vk/vk_internal.h`, with no row), #2704 (AMD Anti-Lag 2:
the Anti-Lag row's value shared atomically with the presentation threads, `menu_antilag_changed` and `menu_antilag` in
`gpu/vk/menu/framegen.cpp`, `gpu/vk/vk_menu.cpp` and `gpu/vk/vk_menu.h`; the row's label, values and help are unchanged)
and #2184 (a fixed frame generation multiplier follows the game's presents: `framegen_record`'s `game_at` and `game_wait`
in `gpu/vk/vk_framegen.h`). None of them changes a row, value, help text, the tab strip or the footer of the pictured
Graphics tab. #2183's own changes to these files are reviewed in [source-review-3a0339ab.md](source-review-3a0339ab.md),
[source-review-36693701.md](source-review-36693701.md), [source-review-2183-fd68f82c.md](source-review-2183-fd68f82c.md),
[source-review-2183-9b7aaea4.md](source-review-2183-9b7aaea4.md) and
[source-review-2183-20bedc6d.md](source-review-2183-20bedc6d.md); the rebase adds no change of its own to them (their
added and removed lines over `main` are the same before and after it).

The inputs recorded at the rebase:

| Source | Why |
|---|---|
| `gpu/vk/device_policy.h` | both sides: #2183's queue priority switches; `main`: #2439's `mma_stage_b_try` flag |
| `gpu/vk/menu/framegen.cpp` | both sides: #2183's Frame generation restart; `main`: #2704's Anti-Lag row `on_change` hook |
| `gpu/vk/vk_framegen.h` | both sides: #2183's Frame generation restart (`framegen_hold`, `framegen_running`, `framegen_restart_value`); `main`: #2184's `game_at` and `game_wait` |
| `gpu/vk/vk_internal.h` | both sides: #2183's `RX_VK_PRESENT_PROBE` fields and `present_probe_close`; `main`: #2439's `mixed_dot_f16` field |
| `gpu/vk/vk_menu.cpp` | both sides: #2183's Game queue priority row and Frame generation's restart; `main`: #2704's Anti-Lag sync |
| `gpu/vk/vk_menu.h` | both sides: #2183's `game_queue_priority` option and `menu_row_takes_restart`; `main`: #2704's `menu_antilag_changed` and `menu_antilag` |

The files only one side changed keep that side's recorded fingerprint. The review revision in `manifest.json`
(`sha256:416b3651...`) is, as in #2183's reviews, the SHA-256 of the sorted `<path> <sha256>` lines (UTF-8, final
newline), for all 146 entries in `reviewed_source.files`.

`scripts/check_guide_screenshots.py --review-sources` still reports seven `REVIEW REQUIRED` inputs for this image
(`gpu/render/rx_nvn.h`, `gpu/vk/menu/controller.cpp`, `gpu/vk/menu_i18n.h`, `gpu/vk/vk_api.h`, `gpu/vk/vk_menu_i18n.cpp`,
`gpu/vk/vk_paths.h`, `gpu/vk/vk_texture.h`): `main` a845154d reports the same seven, among its twelve, for changes `main`
made without a review of this image, and #2183 does not change them. They are left to `main`'s owners.
