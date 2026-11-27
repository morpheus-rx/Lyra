# Graphics guide image: #2183 rebased onto main 9b7aaea4

Retain `settings-graphics.png` after rebasing #2183 (the Debug tab's Game queue priority row) onto `main` 9b7aaea4. The
PNG, its dimensions and SHA-256, its caption, capture date, version, `captured_source` and capture conditions are
unchanged; no new capture was made.

Both sides had reviewed their own changes to the recorded inputs: `main` in
[source-review-dlss5-preset.md](source-review-dlss5-preset.md) (#2582: the DLSS 5 preset and model rows move to the
DLSS 5 page) and [source-review-3b699a6c.md](source-review-3b699a6c.md) (#2698: #2158's `mesh_shared_warp` policy flag),
#2183 in [source-review-3a0339ab.md](source-review-3a0339ab.md), [source-review-36693701.md](source-review-36693701.md)
and [source-review-2183-fd68f82c.md](source-review-2183-fd68f82c.md). The rebase adds no change of its own to these
files, so the pictured rows, values, help, tab strip and footer stay as both reviews found them.

The inputs that both sides changed, recorded at the rebase (`scripts/check_guide_screenshots.py --review-sources`
passes):

| Source | Why both sides changed it |
|---|---|
| `gpu/vk/device_policy.h` | #2183: the queue priority switches; `main`: #2698 records #2158's `mesh_shared_warp` flag |
| `gpu/vk/vk_menu.cpp` | #2183: the Game queue priority row and Frame generation's restart; `main`: #2582's DLSS 5 preset and model rows |

The files only one side changed keep that side's recorded fingerprint. The review revision in `manifest.json`
(`sha256:93dcbc63...`) is, as in #2183's reviews, the SHA-256 of the sorted `<path> <sha256>` lines (UTF-8, final
newline), for all 146 entries in `reviewed_source.files`.
