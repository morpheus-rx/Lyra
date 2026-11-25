# Graphics guide image: #2183 rebased onto main fd68f82c

Retain `settings-graphics.png` after rebasing #2183 (the Debug tab's Game queue priority row) onto `main` fd68f82c. The
PNG, its dimensions and SHA-256, its caption, capture date, version, `captured_source` and capture conditions are
unchanged; no new capture was made.

Both sides had reviewed their own changes to the recorded inputs: `main` up to
[source-review-68ab0bc7.md](source-review-68ab0bc7.md) (#2411's game rows, #2503 and #2513's DLSS 5 rows), #2183 in
[source-review-3a0339ab.md](source-review-3a0339ab.md) and [source-review-36693701.md](source-review-36693701.md) (the
queue priority switches, the present probe, the Game queue priority row on the Debug tab and Frame generation's
restart). The rebase adds no change of its own to these files, so the pictured rows, values, help, tab strip and footer
stay as both reviews found them.

The inputs that both sides changed, recorded at the rebase (`scripts/check_guide_screenshots.py --review-sources`
passes):

| Source | Why both sides changed it |
|---|---|
| `gpu/vk/vk_internal.h` | #2183: `present_probe_close`; `main`: 3072dda4 (the Rust builder) |
| `gpu/vk/vk_menu.cpp`, `gpu/vk/vk_menu.h` | #2183: the Game queue priority row and Frame generation's restart; `main`: #2411's game rows, #2503 and #2513's DLSS 5 rows |
| `scripts/screenshots/menu.cpp` (fixture) | #2183: the `framegen_running()` stand-in; `main`: #2411's game rows and the DLSS 5 stand-ins |

The files only one side changed keep that side's recorded fingerprint. The review revision in `manifest.json`
(`sha256:9dbb299c...`) is, as in #2183's reviews, the SHA-256 of the sorted `<path> <sha256>` lines (UTF-8, final
newline), now for all 146 entries in `reviewed_source.files` (`main` added `game/` and the DLSS 5 sources).
