# DirectX Shader Compiler API header

The interface of Microsoft's DirectX Shader Compiler (DXC), `inc/dxcapi.h`, with the release's licence files
(`LICENSE-LLVM.txt`, the University of Illinois/NCSA licence `dxcapi.h` names; `LICENCE-MIT.txt`; `LICENSE-MS.txt`, the
terms of the release's binaries), at the same paths as in the release archive of DXC v1.9.2609,
<https://github.com/microsoft/DirectXShaderCompiler/releases/download/v1.9.2609/dxc_2026_09_29.zip> (SHA-256
`ad31b1fc8443175d204f77a611fdb3ef2ec42759bdc2f1167368de24a4a7e7f1`).

The files are the archive's, unmodified but for their line endings: the archive has them with CRLF, and this repository
keeps text files with LF (`.gitattributes`). With CRLF put back they are the archive's files byte for byte (SHA-256:
`inc/dxcapi.h` ff3ca20c5ff948d7b1050c4b96d1ee42a9ecc054724dc4dafbef50cc04fd1cde, `LICENCE-MIT.txt`
903df5512f7d02609fed0c780a9b704f5a3eeb6e4d84ebe42a29845c81899a3c, `LICENSE-LLVM.txt`
729615317e28dd03907e46f0fc3b5e88f7853cee61d1a1471d2749335516b46f, `LICENSE-MS.txt`
734f72f239fe7b07b4c7203f294c1a7ce27095687278bab7e56d630d7c672963). No `upstream:` line, so
`check_third_party.py --upstream` skips this part: it compares bytes, line endings included.

Used by the Direct3D 12 back end (`gpu/d3d12/d3d_hlsl.cpp`, docs/d3d12.md §7): it loads `dxcompiler.dll` at run time
(LoadLibrary, GetProcAddress) and calls it through these declarations, to compile the HLSL of its native mesh shaders
(`third_party/spirv-cross`). Nothing of DXC is linked into the game or shipped with it: `dxcompiler.dll` and `dxil.dll`
(the same release's `bin/x64/`) are placed beside the game for development.

Nothing in this folder is edited. A change belongs in a new folder with its own note, per `CONTRIBUTING.md`.

tree-sha256: c3454237134abe69d196f974ff55965c815382c1a32d75a3c13360cd0523ff0b
