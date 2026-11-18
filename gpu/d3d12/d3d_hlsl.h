// (longshot) The Direct3D 12 back end's native mesh shaders (docs/d3d12.md section 7): a task or mesh stage's SPIR-V (Eden's, with
// Shader::Profile::hlsl_mesh) as HLSL by SPIRV-Cross (third_party/spirv-cross), then DXIL by DXC (dxcompiler.dll, loaded at run
// time: third_party/dxc-api). Mesa's spirv_to_dxil has no task or mesh stages.
#pragma once
#include <cstdint>
#include <string>
#include <vector>

namespace d3d {

/// SPIR-V to HLSL for shader model 6.5: every descriptor at the register and space its DescriptorSet and Binding name (rebind's,
/// d3d_shader.cpp), its class the one Mesa gives it (storage buffers UAVs); the push block at b0 in kPushSpace. False, and why,
/// when SPIRV-Cross cannot express the shader
bool hlsl_of(const std::vector<uint32_t>& spirv, uint32_t push_space, std::string& hlsl, std::string& why);

/// HLSL to a DXIL container by DXC: profile "as_6_5" or "ms_6_5", entry point main. Signed when DXC validated it (dxil.dll beside
/// dxcompiler.dll), else its hash the BYPASS value, as Mesa's are (docs/d3d12.md section 3.5)
bool dxil_of_hlsl(const std::string& hlsl, const wchar_t* profile, std::vector<uint8_t>& dxil, std::string& why);

/// DXC as the program cache's stamp takes it: its version and its DLL's size and time; 0 when there is no dxcompiler.dll (no
/// native mesh shaders: translator_stamp)
uint64_t dxc_stamp();

}  // namespace d3d
