# Graphics guide image: source review against 36693701

Retain `settings-graphics.png` after reviewing the seven recorded sources that the Debug tab's Game queue priority row and
the Frame generation row's restart changed since the review at `3a0339ab`. The PNG, its dimensions and SHA-256, its
caption, capture date, version, `captured_source` and capture conditions are unchanged.

`python -I -B scripts/check_guide_screenshots.py --review-sources` flagged these inputs:

| Source | Change and retention decision |
|---|---|
| `gpu/vk/device_policy.h` | Decides the replay's queue's global priority (`replay_queue_priority`, `framegen_at_start`) and what takes a restart. Device policy; no pictured row. |
| `gpu/vk/menu/framegen.cpp` | Frame generation's Mode row takes a restart only where the queue's priority follows it (`framegen_restart_value`), and its text and help read the frame generation that runs (`framegen_running`). The pictured row's label, values and help are unchanged. |
| `gpu/vk/menu/threads.cpp` | Adds the Game queue priority row (Off, Low) to the Debug tab, under Developer, below the pictured view. |
| `gpu/vk/menu_restart.h` | More restart slots (16 to 20). Internal. |
| `gpu/vk/vk_framegen.h` | `framegen_hold` and `framegen_running` declarations. Internal. |
| `gpu/vk/vk_menu.cpp`, `gpu/vk/vk_menu.h` | The new row's option and its place in the restart check; `framegen_running` where the menu names who makes the frames. No pictured Graphics row, label, default or help changes. |

The pictured Graphics rows, their values, defaults, help and order, the top tab strip and the keyboard footer remain what
the image and the guide show. No fresh rendering, pixel comparison, game run, live GPU check or new capture is claimed.

The fixture changed with them: `scripts/screenshots/menu.cpp` stands in for `framegen_running`, which the menu and its
Frame generation module now call where they read the setting before. The stand-in gives the row's value (no device, so
the row waits for no restart): the fixture draws what it drew, and `fixture_files` records the file's new hash. The
fixture was not linked on the Windows PC this was written on: the capture needs Linux with SDL2 and libpng
(`scripts/screenshots/check_menu_capture.py` is its check).

The review revision in `manifest.json` (`sha256:36693701...`) is the SHA-256 of the sorted `<path> <sha256>` lines
(UTF-8, final newline) for all 137 entries in `reviewed_source.files`.
