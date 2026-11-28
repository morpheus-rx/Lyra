# Graphics guide image: #2183 rebased onto main 20bedc6d

Retain `settings-graphics.png` after rebasing #2183 (the Debug tab's Game queue priority row) onto `main` 20bedc6d. The
PNG, its dimensions and SHA-256, its caption, capture date, version, `captured_source` and capture conditions are
unchanged; no new capture was made.

`main` brought #2705 (depth/stencil layouts: `vk_temporal.h` and `vk_texture.h`, recorded by `main` itself), #1999 (FSR 4's
compact builds: a `fsr4_compact_builds` flag in `gpu/vk/device_policy.h`, AMD's older Windows shader compiler only, with no
row) and #2708 (the organized game folder: the bug report's folder in `gpu/vk/vk_menu.cpp`'s `bug_report_save`). None of
them changes a row, value, help text, the tab strip or the footer of the pictured Graphics tab. #2183's own changes to
these files are reviewed in [source-review-3a0339ab.md](source-review-3a0339ab.md),
[source-review-36693701.md](source-review-36693701.md), [source-review-2183-fd68f82c.md](source-review-2183-fd68f82c.md)
and [source-review-2183-9b7aaea4.md](source-review-2183-9b7aaea4.md); the rebase adds no change of its own to them.

The inputs recorded at the rebase:

| Source | Why |
|---|---|
| `gpu/vk/device_policy.h` | both sides: #2183's queue priority switches; `main`: #1999's `fsr4_compact_builds` flag |
| `gpu/vk/vk_menu.cpp` | both sides: #2183's Game queue priority row and Frame generation's restart; `main`: #2708's bug report folder |
| `gpu/vk/vk_menu.h` | #2183's fingerprint was that of its file over `main` 68ab0bc7, stale since `main` fc917e0b (#1349) added the Controls tab's `stick_range` option; it is now that of the file as rebased (#1349's field has no row on the Graphics tab) |

The files only one side changed keep that side's recorded fingerprint. The review revision in `manifest.json`
(`sha256:614900cc...`) is, as in #2183's reviews, the SHA-256 of the sorted `<path> <sha256>` lines (UTF-8, final
newline), for all 146 entries in `reviewed_source.files`.

`scripts/check_guide_screenshots.py --review-sources` still reports five `REVIEW REQUIRED` inputs for this image
(`gpu/vk/menu/controller.cpp`, `gpu/vk/menu_i18n.h`, `gpu/vk/vk_api.h`, `gpu/vk/vk_menu_i18n.cpp`, `gpu/vk/vk_paths.h`):
`main` 20bedc6d reports the same five, among its seven, for changes `main` made without a review of this image. They
are left to `main`'s owners.
