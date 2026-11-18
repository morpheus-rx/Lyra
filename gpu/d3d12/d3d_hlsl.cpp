// (longshot) The native mesh shaders' compilers (d3d_hlsl.h): SPIRV-Cross, built in, and DXC, loaded at run time. docs/d3d12.md
// section 7.
// (SPIRV-Cross's headers before windows.h, whose macros name some of their identifiers)
#include "spirv_hlsl.hpp"

#include "d3d_hlsl.h"
#include "d3d_internal.h"

#include <unknwn.h>
#include "dxcapi.h"

namespace d3d {
namespace {

// (the interfaces' IDs as dxcapi.h declares them: MinGW's __uuidof does not read its __declspec(uuid))
constexpr GUID kIidCompiler3 = {0x228B4687, 0x5A6A, 0x4730, {0x90, 0x0C, 0x97, 0x02, 0xB2, 0x20, 0x3F, 0x54}};
constexpr GUID kIidResult = {0x58346CDA, 0xDDE7, 0x4497, {0x94, 0x61, 0x6F, 0x87, 0xAF, 0x5E, 0x06, 0x59}};
constexpr GUID kIidBlob = {0x8BA5FB08, 0x5195, 0x40e2, {0xAC, 0x58, 0x0D, 0x98, 0x9C, 0x3A, 0x01, 0x02}};
constexpr GUID kIidBlobUtf8 = {0x3DA636C9, 0xBA71, 0x4024, {0xA3, 0x01, 0x30, 0xCB, 0xF1, 0x25, 0x30, 0x5B}};
constexpr GUID kIidVersionInfo = {0xb04f5b50, 0x2059, 0x4f12, {0xa8, 0xff, 0xa1, 0xe0, 0xcd, 0xe1, 0xcc, 0x7e}};

struct Dxc {
    DxcCreateInstanceProc create = nullptr;
    std::string where;
    uint32_t major = 0, minor = 0;
    bool validator = false;   // (dxil.dll loaded beside it: DXC validates and signs what it makes)
    uint64_t stamp = 0;
};

std::wstring folder_of_this_dll() {
    HMODULE self = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&folder_of_this_dll), &self);
    wchar_t path[MAX_PATH];
    const DWORD n = GetModuleFileNameW(self, path, MAX_PATH);
    std::wstring p(path, n);
    const size_t slash = p.find_last_of(L"\\/");
    return slash == std::wstring::npos ? L"." : p.substr(0, slash);
}

uint64_t file_stamp(HMODULE h) {
    wchar_t loaded[MAX_PATH];
    WIN32_FILE_ATTRIBUTE_DATA fa{};
    const DWORD n = GetModuleFileNameW(h, loaded, MAX_PATH);
    if (!n || n >= MAX_PATH || !GetFileAttributesExW(loaded, GetFileExInfoStandard, &fa)) return 1;
    return ((uint64_t)fa.nFileSizeHigh << 32 | fa.nFileSizeLow) * 1099511628211ull ^
           ((uint64_t)fa.ftLastWriteTime.dwHighDateTime << 32 | fa.ftLastWriteTime.dwLowDateTime);
}

/// dxcompiler.dll: RX_D3D12_DXC (a folder or the DLL), else beside this DLL, else the game's folder; with dxil.dll from its folder
const Dxc& dxc() {
    static const Dxc d = [] {
        Dxc r;
        std::vector<std::wstring> tries;
        if (const char* e = getenv("RX_D3D12_DXC"); e && *e) {
            std::wstring w = widen(e);
            if (w.size() < 4 || _wcsicmp(w.c_str() + w.size() - 4, L".dll")) w += L"\\dxcompiler.dll";
            tries.push_back(w);
        }
        tries.push_back(folder_of_this_dll() + L"\\dxcompiler.dll");
        tries.push_back(L"dxcompiler.dll");
        for (const std::wstring& t : tries) {
            const bool full = t.find(L'\\') != std::wstring::npos;
            // (its validator first, from the same folder: DXC loads dxil.dll by name, and finds the one loaded)
            bool validator = false;
            if (full) {
                const std::wstring v = t.substr(0, t.find_last_of(L'\\')) + L"\\dxil.dll";
                validator = LoadLibraryExW(v.c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH) != nullptr;
            }
            HMODULE h = LoadLibraryExW(t.c_str(), nullptr, full ? LOAD_WITH_ALTERED_SEARCH_PATH : 0);
            if (!h) continue;
            r.create = (DxcCreateInstanceProc)(void*)GetProcAddress(h, "DxcCreateInstance");
            if (!r.create) {
                FreeLibrary(h);
                r = Dxc{};
                continue;
            }
            r.where = narrow(t.c_str());
            r.validator = validator || GetModuleHandleW(L"dxil.dll") != nullptr;
            IDxcCompiler3* c = nullptr;
            if (SUCCEEDED(r.create(CLSID_DxcCompiler, kIidCompiler3, (void**)&c)) && c) {
                IDxcVersionInfo* v = nullptr;
                if (SUCCEEDED(c->QueryInterface(kIidVersionInfo, (void**)&v)) && v) {
                    v->GetVersion(&r.major, &r.minor);
                    v->Release();
                }
                c->Release();
            } else {
                FreeLibrary(h);
                r = Dxc{};
                continue;
            }
            r.stamp = (file_stamp(h) * 1099511628211ull ^ ((uint64_t)r.major << 32 | r.minor)) | 1;
            logf("d3d12: shaders: DXC %u.%u from %s%s", r.major, r.minor, r.where.c_str(),
                 r.validator ? ", its validator with it" : " (no dxil.dll: the DXIL it makes is not validated)");
            break;
        }
        if (!r.create)
            logf("d3d12: shaders: no dxcompiler.dll (beside longshot_d3d12.dll, or RX_D3D12_DXC): no native mesh shaders, the "
                 "fallback draws them");
        return r;
    }();
    return d;
}

}  // namespace

bool hlsl_of(const std::vector<uint32_t>& spirv, uint32_t push_space, std::string& hlsl, std::string& why) {
    try {
        spirv_cross::CompilerHLSL c(spirv);
        spirv_cross::CompilerHLSL::Options o;
        o.shader_model = 65;
        o.force_storage_buffer_as_uav = true;   // (Mesa's class for every storage buffer: the root signature's tables)
        o.enable_16bit_types = true;
        c.set_hlsl_options(o);
        spirv_cross::HLSLResourceBinding push{};
        push.stage = c.get_execution_model();
        push.desc_set = spirv_cross::ResourceBindingPushConstantDescriptorSet;
        push.binding = spirv_cross::ResourceBindingPushConstantBinding;
        push.cbv.register_space = push_space;
        push.cbv.register_binding = 0;
        c.add_hlsl_resource_binding(push);
        hlsl = c.compile();
        return true;
    } catch (const std::exception& e) {
        why = std::string("SPIRV-Cross: ") + e.what();
        return false;
    }
}

bool dxil_of_hlsl(const std::string& hlsl, const wchar_t* profile, std::vector<uint8_t>& dxil, std::string& why) {
    const Dxc& d = dxc();
    if (!d.create) return why = "no dxcompiler.dll", false;
    Ref<IDxcCompiler3> c;
    if (FAILED(d.create(CLSID_DxcCompiler, kIidCompiler3, (void**)c.put())) || !c) return why = "DXC: no compiler", false;
    DxcBuffer src{hlsl.data(), hlsl.size(), DXC_CP_UTF8};
    const wchar_t* args[] = {L"-T", profile, L"-E", L"main", L"-enable-16bit-types", L"-O3", L"-Wno-ambig-lit-shift",
                             L"-Wno-conversion", L"-Wno-unused-value"};
    Ref<IDxcResult> res;
    if (FAILED(c->Compile(&src, args, (UINT32)(sizeof args / sizeof *args), nullptr, kIidResult, (void**)res.put())) || !res)
        return why = "DXC: Compile failed", false;
    HRESULT status = E_FAIL;
    res->GetStatus(&status);
    if (FAILED(status)) {
        Ref<IDxcBlobUtf8> errors;
        std::string text;
        if (SUCCEEDED(res->GetOutput(DXC_OUT_ERRORS, kIidBlobUtf8, (void**)errors.put(), nullptr)) && errors &&
            errors->GetStringLength())
            text.assign(errors->GetStringPointer(), errors->GetStringLength());
        // (its first error: a line with "error" in it)
        const size_t at = text.find("error");
        const size_t line = at == std::string::npos ? 0 : text.rfind('\n', at);
        text = text.substr(line == std::string::npos ? 0 : line + 1, 300);
        why = "DXC: " + (text.empty() ? std::string("failed") : text);
        return false;
    }
    Ref<IDxcBlob> obj;
    if (FAILED(res->GetOutput(DXC_OUT_OBJECT, kIidBlob, (void**)obj.put(), nullptr)) || !obj || obj->GetBufferSize() < 32)
        return why = "DXC made no DXIL", false;
    const uint8_t* b = static_cast<const uint8_t*>(obj->GetBufferPointer());
    dxil.assign(b, b + obj->GetBufferSize());
    if (memcmp(dxil.data(), "DXBC", 4)) return why = "DXC made no DXIL container", false;
    static const uint8_t unsigned_hash[16]{};
    if (!memcmp(dxil.data() + 4, unsigned_hash, 16)) std::memset(dxil.data() + 4, 1, 16);   // (the BYPASS hash)
    return true;
}

uint64_t dxc_stamp() { return dxc().stamp; }

}  // namespace d3d
