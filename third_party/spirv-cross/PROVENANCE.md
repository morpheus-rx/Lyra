# SPIRV-Cross (vendored subset)

Khronos's SPIR-V cross-compiler, the parts its HLSL back end needs, from <https://github.com/KhronosGroup/SPIRV-Cross>,
tag `vulkan-sdk-1.4.363.0`. Licence: Apache-2.0 (`LICENSE`); `spirv.hpp`, `GLSL.std.450.h` and
`NonSemanticShaderDebugInfo100.h` are the Khronos Group's under the MIT licence they carry; `spirv_hlsl.*` say
`Apache-2.0 OR MIT`. The licence texts upstream ships are in `LICENSES/`.

Kept, at upstream's paths: `LICENSE`, `LICENSES/`, `GLSL.std.450.h`, `NonSemanticShaderDebugInfo100.h`, `spirv.hpp`,
`spirv_cfg.*`, `spirv_common.hpp`, `spirv_cross.*`, `spirv_cross_containers.hpp`, `spirv_cross_error_handling.hpp`,
`spirv_cross_parsed_ir.*`, `spirv_glsl.*`, `spirv_hlsl.*` and `spirv_parser.*`. Left out: the MSL, C++, reflection and C API
back ends, the command line tool, the tests and the build files.

upstream: https://github.com/KhronosGroup/SPIRV-Cross/archive/refs/tags/vulkan-sdk-1.4.363.0.tar.gz
upstream-sha256: f708982e88b763ef5b0394ed468fc2c3628f68cdab89f2e7a946cd628c04e721
upstream-root: SPIRV-Cross-vulkan-sdk-1.4.363.0

The files are the archive's byte for byte (`python -I scripts/check_third_party.py --upstream spirv-cross`).

Used by the Direct3D 12 back end (`gpu/d3d12/d3d_hlsl.cpp`, docs/d3d12.md §7): its native mesh shaders. Eden's SPIR-V of a
task or mesh stage becomes HLSL here, and DXC (`third_party/dxc-api`) compiles that to DXIL, because Mesa's SPIR-V to DXIL
compiler has no task or mesh stages. Built into `longshot_d3d12.dll` with exceptions on (`gpu/d3d12/build.py`); nothing
of it is in the Vulkan back end or the game's own code.

Nothing in this folder is edited. A change belongs in a new folder with its own note, per `CONTRIBUTING.md`.

tree-sha256: d34ecf12472c170df1809551f27e0d5d42d2212d96fbb3fd9477ed96c39dcbb9
