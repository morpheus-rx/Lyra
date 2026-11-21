# Intel XeSS Super Resolution and Xe Low Latency API headers

Intel's MIT-licensed XeSS-SR API headers, the Vulkan and Direct3D 12 paths: `inc/xess/xess.h`, `inc/xess/xess_vk.h`,
`inc/xess/xess_d3d12.h`, Intel Xe Low Latency's `inc/xell/xell.h` and `inc/xell/xell_d3d12.h`, and their licence
`inc/MIT.txt`, at the same paths as in <https://github.com/intel/xess>,
commit `de0fb9c1c510661c571164e1418ceca8101dab69` (main, after the 3.0.2 release). Licence: MIT (`inc/MIT.txt`, Copyright
(c) 2026 Intel Corporation; each header says `SPDX-License-Identifier: MIT`).

Not the `v3.0.2` tag: its headers carry Intel's proprietary notice, not the MIT one; the commit above is the first whose
`inc/` is MIT. Only these headers are taken. Nothing else of the SDK is here: not the D3D11 header, not XeSS Frame
Generation's (`inc/xess_fg/`, which carry Intel's proprietary notice at this commit: `scripts/fetch.py xefg` fetches
them beside the build, never into the repository), not the import libraries, and never `libxess.dll`, which is Intel's
under the Intel Simplified Software License: the player puts it beside the game, or a build with `--fetch-xess-runtime`
downloads it on the player's PC from this same commit, checked against its SHA-256 (`scripts/xess_sdk.py`; README, Intel
XeSS). `gpu/vk/vk_xess.cpp` and `gpu/d3d12/d3d_xess.cpp` compile against these headers for their types and load the
player's `libxess.dll` at run time through `GetProcAddress`.

`inc/xess/xess_d3d12.h` was added later (for the Direct3D 12 back end), from the same commit as the others: a deliberate
refresh, the tree hash below written again with it. So were Intel Xe Low Latency's (XeLL) MIT headers after it,
`inc/xell/xell.h` and `inc/xell/xell_d3d12.h`, for `gpu/d3d12/d3d_xell.cpp`, which loads the player's `libxell.dll` the
same way (`scripts/fetch.py xefg` fetches it, with XeSS Frame Generation's library, from this commit).

The files are upstream's, unmodified but for their line endings: upstream stores them with CRLF, and this repository keeps
text files with LF (`.gitattributes`). With CRLF put back they are upstream's blobs byte for byte (git blob ids:
`inc/xess/xess.h` 5d16b101994190f22cdf43e695ca1fccc9a79a1d, `inc/xess/xess_vk.h` 1349d81d4474975e8dccd5783ceae5d8dc2d9de8,
`inc/xess/xess_d3d12.h` 5359b2292dfa6c182b21dbf413cfaed435ab396a, `inc/xell/xell.h` 1c86828aa6ca820fae4e1508c5a1db0c637fb370,
`inc/xell/xell_d3d12.h` d6f5cfbc005a29ba113bec691a614f91ffea410e, `inc/MIT.txt` 478eb06298afb556e6248b434b7aec2c93ea4bdb).

Nothing in this folder is edited. A change belongs in a new folder with its own note, per `CONTRIBUTING.md`.

tree-sha256: 5c0bb5499660e2d262c86374bd2a38606ebb3c949d71525e15632859e5024b98
