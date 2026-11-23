# mesa-spirv-to-dxil

The interface of Mesa's SPIR-V to DXIL compiler, `spirv_to_dxil`: two headers, MIT-licensed (their own notices,
Copyright © Microsoft Corporation), from <https://gitlab.freedesktop.org/mesa/mesa>, tag `mesa-26.2.6`.

- `include/spirv_to_dxil.h`: upstream's `src/microsoft/spirv_to_dxil/spirv_to_dxil.h`
  (<https://gitlab.freedesktop.org/mesa/mesa/-/raw/mesa-26.2.6/src/microsoft/spirv_to_dxil/spirv_to_dxil.h>, SHA-256
  `4dacf223f3a4345c9823ed7e3f0f91aa8b5ed48f253358c138832310a1ff3659`)
- `include/dxil_versions.h`: upstream's `src/microsoft/compiler/dxil_versions.h`
  (<https://gitlab.freedesktop.org/mesa/mesa/-/raw/mesa-26.2.6/src/microsoft/compiler/dxil_versions.h>, SHA-256
  `501b1ae18005185e00d1007dc624e9a72f0f5d6ca8c43bf60f82e5cf38d64e14`)

Unmodified, in one folder (`spirv_to_dxil.h` includes `"dxil_versions.h"` by name). No `upstream:` line, so
`check_third_party.py --upstream` skips this part: the two files are checked by their SHA-256 above.

Used by the Direct3D 12 back end (`gpu/d3d12/d3d_shader.cpp`, docs/d3d12.md §3): it loads `spirv_to_dxil.dll` at run
time (LoadLibrary, GetProcAddress) and calls it through these declarations. Nothing of Mesa's is linked into the game;
the DLL is mesa-dist-win's build of the same tag, placed beside the game for development: `x64/spirv_to_dxil.dll`
(10,407,936 bytes, SHA-256 `8c6e6f8e1810c8aa530a9266ee8125af7b1d394608bbfbdbace0463c40fcff6a`) of
<https://github.com/pal1000/mesa-dist-win/releases/download/26.2.6/mesa3d-26.2.6-release-msvc.7z> (55,964,101 bytes,
SHA-256 `b2e00615feaba45942343c265cc8c5f576142ca682c1ac6661922d4b72492877`, the digest the release gives it). The bench
(`gpu/d3d12/bench`) measured that route against the others. It is here as `bin/spirv_to_dxil.dll`, these bytes
(`.gitignore` lets this one DLL in; the tree hash below holds them), and `LICENSE` here beside it, to go beside the DLL
as `spirv_to_dxil-LICENSE.txt`. `LICENSE`: the licenses of the Mesa sources the DLL is built from
(`src/microsoft/spirv_to_dxil`, `src/microsoft/compiler`, `src/compiler`, `src/util`, `src/c11` at the tag: MIT;
Berkeley SoftFloat's BSD-3-Clause; xxHash's BSD-2-Clause; BSL-1.0 in `src/c11`; two files in the public domain), with
Mesa's `licenses/MIT` and `licenses/BSL-1.0` texts and the two BSD notices as those files carry them. The DLL imports
only `KERNEL32.dll`.

Nothing in this folder is edited. A change belongs in a new folder with its own note, per `CONTRIBUTING.md`.

tree-sha256: d2f482c63adaea5dd0fd425172604fae99d626254948ee602b71613625a2405b
