# DirectX-Headers

Microsoft's Direct3D 12 headers, MIT-licensed (`LICENSE`, Copyright (c) Microsoft Corporation), from
<https://github.com/microsoft/DirectX-Headers>, tag `v1.620.2`.

Kept, at upstream's paths: `include/directx/d3d12.h`, `d3d12sdklayers.h`, `d3dcommon.h`, `dxgicommon.h`, `dxgiformat.h`,
and `include/dxguids/dxguids.h` (the interface IDs for MinGW's `__uuidof`). Left out: the IDL sources, `d3dx12*.h`, the
video, compatibility, compiler and DirectML headers, the WSL shims, the tests and the build files.

The files are upstream's, unmodified but for their line endings. The tag's archive
(`https://github.com/microsoft/DirectX-Headers/archive/refs/tags/v1.620.2.tar.gz`, SHA-256
`2b916ef1be5db35313f56d60499274fed39db37b54a1f0befa8aa49041c14855`, folder `DirectX-Headers-1.620.2`) has them with CRLF,
and this repository keeps text files with LF (`.gitattributes`). With CRLF put back they are the archive's files byte for
byte (git blob ids then: `LICENSE` 44378268be1b87777827ab64b1ea2d98e808850e, `include/directx/d3d12.h`
7488381df55e64bf11854263228d1d97fc2e7dc9, `d3d12sdklayers.h` c760bf1d69765313edf6e099ca06155000fd9dc1, `d3dcommon.h`
ac512539c1353db156c40b4d8f983d09be737d6d, `dxgicommon.h` 51ad4915cccef9c67f04c2f9fc62a4331ee68d88, `dxgiformat.h`
28f087f6594d204f66d1d3174b033933e7877eda, `include/dxguids/dxguids.h` dfe7def1074e3d87578ff3aeb488d4bb184b6f4c). No
`upstream:` line, so `check_third_party.py --upstream` skips this part: it compares bytes, line endings included.

Used by the Direct3D 12 back end (`gpu/d3d12/`, `gpu/d3d12/build.py`) and its bench (`gpu/d3d12/bench`) in place of
llvm-mingw's `d3d12.h`, which stops at `ID3D12Device9`: the back end needs `ID3D12Device13`'s
`OpenExistingHeapFromAddress1` (guest memory opened in place), enhanced barriers and the GPU upload heap (docs/d3d12.md).
DXGI still comes from llvm-mingw.

Nothing in this folder is edited. A change belongs in a new folder with its own note, per `CONTRIBUTING.md`.

tree-sha256: 0fcda26c56ea57b8c755fceb931b1fa868ae4da4826c47424390e9670eb07c0f
