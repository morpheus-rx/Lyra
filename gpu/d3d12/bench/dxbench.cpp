// dxbench: the game's SPIR-V (from the Vulkan back end's program cache) to DXIL by two routes, then D3D12 pipeline compile
// times on this PC's GPU. The measurement behind docs/d3d12.md's shader route; README.md here says how to build and run it.
// Everything it reads and writes is made from the game and stays on this PC.
//
// Jobs: each line of <spvdir>/list.tsv (a stage of a program) times each route (m, x), in that order; --start/--end pick a
// range of them, and "@<n> ..." on stdout before each says which one runs (run.py restarts after a crash or a hang there).
//
//   dxbench translate <spvdir> <outdir> --mesa <dir> --dxc <dir> [--routes mx] [--repeat 3]
//       m: Mesa spirv_to_dxil (in process) + dxil.dll signing; x: SPIRV-Cross HLSL + DXC (dxcompiler.dll)
//       writes <outdir>/<prog>_<stage>.<route>.dxil (and .x.hlsl), appends rows to <outdir>/translate.tsv
//   dxbench pso <spvdir> <outdir> --dxc <dir> [--adapter Arc] [--keep-cache] [--repeat 2] [--debug] [--skip-ok <pso.tsv>]
//       each stage's DXIL in a pipeline of its own with a generated partner stage (its signature mirrored), timed;
//       appends rows to <outdir>/pso.tsv. The driver keeps a cache of its own (ShaderCacheControl does not reach Intel's):
//       only a pipeline's first creation is cold, so --skip-ok leaves out the jobs an earlier run already made
//   dxbench caps [--adapter Arc]: what the device supports
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <d3d12.h>
#include <d3d12sdklayers.h>
#include <d3d12shader.h>
#include <dxcapi.h>
#include <dxgi1_6.h>

#include <algorithm>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <sstream>
#include <string>
#include <tuple>
#include <vector>

#include "spirv_hlsl.hpp"
#include "spirv_to_dxil.h"

// ---------------------------------------------------------------- small things
static double now_ms() {
    static LARGE_INTEGER f = [] { LARGE_INTEGER x; QueryPerformanceFrequency(&x); return x; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart * 1000.0 / (double)f.QuadPart;
}
// (paths are UTF-8 strings, opened through the wide API)
static std::wstring widen(const std::string& s) {
    std::wstring w(s.size() + 1, 0);
    const int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, w.data(), (int)w.size());
    w.resize(n > 0 ? n - 1 : 0);
    return w;
}
static std::string narrow(const wchar_t* w) {
    const int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, nullptr, 0, nullptr, nullptr);
    std::string s(n > 0 ? n : 1, 0);
    WideCharToMultiByte(CP_UTF8, 0, w, -1, s.data(), (int)s.size(), nullptr, nullptr);
    s.resize(n > 0 ? n - 1 : 0);
    return s;
}
static FILE* open_utf8(const std::string& p, const wchar_t* mode) { return _wfopen(widen(p).c_str(), mode); }
static bool read_file(const std::string& p, std::vector<uint8_t>& out) {
    FILE* f = open_utf8(p, L"rb");
    if (!f) return false;
    out.clear();
    uint8_t buf[1 << 16];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) out.insert(out.end(), buf, buf + n);
    fclose(f);
    return true;
}
static bool write_file(const std::string& p, const void* d, size_t n) {
    FILE* f = open_utf8(p, L"wb");
    if (!f) return false;
    const bool ok = fwrite(d, 1, n, f) == n;
    return fclose(f) == 0 && ok;
}
static std::string one_line(std::string s, size_t max = 400) {
    for (char& c : s)
        if (c == '\n' || c == '\r' || c == '\t') c = ' ';
    if (s.size() > max) s.resize(max);
    return s;
}
static std::string hr_text(const char* what, HRESULT hr) {
    char b[96];
    snprintf(b, sizeof b, "%s 0x%08lx", what, (unsigned long)hr);
    return b;
}
template <class T> struct Com {
    T* p = nullptr;
    Com() = default;
    Com(const Com&) = delete;
    Com& operator=(const Com&) = delete;
    ~Com() { if (p) p->Release(); }
    T** put() { if (p) p->Release(); p = nullptr; return &p; }
    T* operator->() const { return p; }
    explicit operator bool() const { return p != nullptr; }
};

struct Item { std::string prog, kind, why, stage, file; };
struct Job { Item it; char route; };
static std::string arg_of(int argc, char** argv, const char* name, const char* def = "") {
    for (int i = 1; i + 1 < argc; i++)
        if (!strcmp(argv[i], name)) return argv[i + 1];
    return def;
}
static bool flag_of(int argc, char** argv, const char* name) {
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], name)) return true;
    return false;
}
static std::vector<Job> read_jobs(const std::string& spvdir, int argc, char** argv) {
    const std::string only = arg_of(argc, argv, "--only"), routes = arg_of(argc, argv, "--routes", "mx");
    std::vector<Job> out;
    std::vector<uint8_t> text;
    read_file(spvdir + "/list.tsv", text);
    std::istringstream f(std::string(text.begin(), text.end()));
    std::string line;
    while (std::getline(f, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        std::istringstream s(line);
        Item it;
        std::getline(s, it.prog, '\t'), std::getline(s, it.kind, '\t'), std::getline(s, it.why, '\t');
        std::getline(s, it.stage, '\t'), std::getline(s, it.file, '\t');
        if (it.file.empty() || (!only.empty() && it.prog != only)) continue;
        for (char r : routes) out.push_back({it, r});
    }
    return out;
}
static void range_of(int argc, char** argv, size_t total, size_t& start, size_t& end) {
    start = (size_t)atoll(arg_of(argc, argv, "--start", "0").c_str());
    end = std::min(total, (size_t)atoll(arg_of(argc, argv, "--end", "1000000000").c_str()));
}
static void begin_job(size_t n, const Job& j) {
    printf("@%zu %s %s %c\n", n, j.it.prog.c_str(), j.it.stage.c_str(), j.route);
    fflush(stdout);
}

// ---------------------------------------------------------------- DXC (dxcompiler.dll, dxil.dll)
struct Dxc {
    HMODULE dxil = nullptr, comp = nullptr;
    DxcCreateInstanceProc create = nullptr, create_val = nullptr;
    Com<IDxcUtils> utils;
    Com<IDxcCompiler3> compiler;
    Com<IDxcValidator> validator;
    bool load(const std::string& dir) {
        // (dxil.dll first, by its full path: dxcompiler.dll's own LoadLibrary("dxil.dll") then finds this one, not Mesa's)
        dxil = LoadLibraryW(widen(dir + "\\dxil.dll").c_str());
        comp = LoadLibraryW(widen(dir + "\\dxcompiler.dll").c_str());
        if (!dxil || !comp) return false;
        create = (DxcCreateInstanceProc)(void*)GetProcAddress(comp, "DxcCreateInstance");
        create_val = (DxcCreateInstanceProc)(void*)GetProcAddress(dxil, "DxcCreateInstance");
        if (!create || !create_val) return false;
        if (FAILED(create(CLSID_DxcUtils, __uuidof(IDxcUtils), (void**)utils.put()))) return false;
        if (FAILED(create(CLSID_DxcCompiler, __uuidof(IDxcCompiler3), (void**)compiler.put()))) return false;
        if (FAILED(create_val(CLSID_DxcValidator, __uuidof(IDxcValidator), (void**)validator.put()))) return false;
        return true;
    }
    // HLSL to signed DXIL; true and the DXIL, or false and the errors (warnings land in err either way)
    bool compile(const std::string& src, const std::wstring& profile, std::vector<uint8_t>& out, std::string& err) {
        DxcBuffer b{src.data(), src.size(), DXC_CP_UTF8};
        std::vector<LPCWSTR> args = {L"-T", profile.c_str(), L"-E", L"main", L"-HV", L"2021", L"-O3", L"-enable-16bit-types"};
        Com<IDxcResult> r;
        if (FAILED(compiler->Compile(&b, args.data(), (UINT32)args.size(), nullptr, __uuidof(IDxcResult), (void**)r.put()))) {
            err = "Compile() failed";
            return false;
        }
        HRESULT st = E_FAIL;
        r->GetStatus(&st);
        Com<IDxcBlobUtf8> e;
        if (r->HasOutput(DXC_OUT_ERRORS) && SUCCEEDED(r->GetOutput(DXC_OUT_ERRORS, __uuidof(IDxcBlobUtf8), (void**)e.put(), nullptr)) &&
            e && e->GetStringLength())
            err = e->GetStringPointer();
        if (FAILED(st)) return false;
        Com<IDxcBlob> o;
        if (FAILED(r->GetOutput(DXC_OUT_OBJECT, __uuidof(IDxcBlob), (void**)o.put(), nullptr)) || !o) return false;
        out.assign((const uint8_t*)o->GetBufferPointer(), (const uint8_t*)o->GetBufferPointer() + o->GetBufferSize());
        return true;
    }
    // validate and sign a DXIL container in place
    bool sign(std::vector<uint8_t>& bytes, std::string& err) {
        Com<IDxcBlobEncoding> blob;
        if (FAILED(utils->CreateBlob(bytes.data(), (UINT32)bytes.size(), 0 /* (bytes, not text) */, blob.put()))) {
            err = "CreateBlob failed";
            return false;
        }
        Com<IDxcOperationResult> r;
        if (FAILED(validator->Validate(blob.p, DxcValidatorFlags_InPlaceEdit, r.put()))) {
            err = "Validate() failed";
            return false;
        }
        HRESULT st = E_FAIL;
        r->GetStatus(&st);
        if (FAILED(st)) {
            Com<IDxcBlobEncoding> e;
            if (SUCCEEDED(r->GetErrorBuffer(e.put())) && e && e->GetBufferSize())
                err.assign((const char*)e->GetBufferPointer(), e->GetBufferSize());
            else
                err = hr_text("validation", st);
            return false;
        }
        bytes.assign((const uint8_t*)blob->GetBufferPointer(), (const uint8_t*)blob->GetBufferPointer() + blob->GetBufferSize());
        return true;
    }
};

// ---------------------------------------------------------------- Mesa spirv_to_dxil
typedef bool (*spirv_to_dxil_fn)(const uint32_t*, size_t, struct dxil_spirv_specialization*, unsigned, dxil_spirv_shader_stage,
                                 const char*, enum dxil_validator_version, const struct dxil_spirv_debug_options*,
                                 const struct dxil_spirv_runtime_conf*, const struct dxil_spirv_logger*, struct dxil_spirv_object*);
typedef void (*spirv_to_dxil_free_fn)(struct dxil_spirv_object*);
struct Mesa {
    spirv_to_dxil_fn conv = nullptr;
    spirv_to_dxil_free_fn free_ = nullptr;
    bool load(const std::string& dir) {
        HMODULE m = LoadLibraryExW(widen(dir + "\\spirv_to_dxil.dll").c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
        if (!m) return false;
        conv = (spirv_to_dxil_fn)(void*)GetProcAddress(m, "spirv_to_dxil");
        free_ = (spirv_to_dxil_free_fn)(void*)GetProcAddress(m, "spirv_to_dxil_free");
        return conv && free_;
    }
};
static void mesa_log(void* priv, const char* msg) { ((std::string*)priv)->append(msg).append(" | "); }

static dxil_spirv_shader_stage mesa_stage(const std::string& s) {
    if (s == "vert") return DXIL_SPIRV_SHADER_VERTEX;
    if (s == "frag") return DXIL_SPIRV_SHADER_FRAGMENT;
    if (s == "comp") return DXIL_SPIRV_SHADER_COMPUTE;
    if (s == "task") return (dxil_spirv_shader_stage)6;   // (MESA_SHADER_TASK, MESA_SHADER_MESH: not in the API's enum)
    if (s == "mesh") return (dxil_spirv_shader_stage)7;
    return DXIL_SPIRV_SHADER_NONE;
}
static std::wstring profile_of(const std::string& s) {
    const wchar_t* p = s == "vert" ? L"vs_6_6" : s == "frag" ? L"ps_6_6" : s == "comp" ? L"cs_6_6" : s == "task" ? L"as_6_6" : s == "mesh" ? L"ms_6_6" : L"??";
    return p;
}
static std::string entry_name(const std::vector<uint32_t>& w) {
    for (size_t i = 5; i < w.size();) {
        const uint32_t wc = w[i] >> 16, op = w[i] & 0xffff;
        if (!wc) break;
        if (op == 15 && wc > 3) return std::string((const char*)&w[i + 3]);
        i += wc;
    }
    return "main";
}

// ---------------------------------------------------------------- translate
static int cmd_translate(int argc, char** argv) {
    const std::string spvdir = argv[2], outdir = argv[3];
    const int repeat = std::max(1, atoi(arg_of(argc, argv, "--repeat", "3").c_str()));
    Dxc dxc;
    Mesa mesa;
    if (!dxc.load(arg_of(argc, argv, "--dxc"))) { fprintf(stderr, "dxc did not load\n"); return 2; }
    if (!mesa.load(arg_of(argc, argv, "--mesa"))) { fprintf(stderr, "spirv_to_dxil did not load\n"); return 2; }
    CreateDirectoryW(widen(outdir).c_str(), nullptr);
    FILE* tsv = open_utf8(outdir + "/translate.tsv", L"ab");
    if (!tsv) { fprintf(stderr, "cannot write %s/translate.tsv\n", outdir.c_str()); return 2; }
    const std::vector<Job> jobs = read_jobs(spvdir, argc, argv);
    size_t start, end;
    range_of(argc, argv, jobs.size(), start, end);
    for (size_t n = start; n < end; n++) {
        const Job& j = jobs[n];
        const Item& it = j.it;
        begin_job(n, j);
        std::vector<uint8_t> raw;
        if (!read_file(spvdir + "/" + it.file, raw)) continue;
        std::vector<uint32_t> words(raw.size() / 4);
        memcpy(words.data(), raw.data(), words.size() * 4);
        const std::string base = outdir + "/" + it.prog + "_" + it.stage;
        const std::string ep = entry_name(words);
        auto row = [&](const char* step, int attempt, bool ok, double ms, size_t bytes, const std::string& err) {
            fprintf(tsv, "%zu\t%s\t%s\t%s\t%s\t%zu\t%c\t%s\t%d\t%d\t%.3f\t%zu\t%s\n", n, it.prog.c_str(), it.kind.c_str(), it.why.c_str(),
                    it.stage.c_str(), words.size(), j.route, step, attempt, ok ? 1 : 0, ms, bytes, one_line(err).c_str());
            fflush(tsv);
        };
        for (int attempt = 0; attempt < repeat; attempt++) {
            const bool last = attempt == repeat - 1;
            if (j.route == 'm') {
                dxil_spirv_runtime_conf conf{};
                conf.runtime_data_cbv = {31, 0};
                conf.push_constant_cbv = {30, 0};
                conf.first_vertex_and_base_instance_mode = DXIL_SPIRV_SYSVAL_TYPE_RUNTIME_DATA;
                conf.workgroup_id_mode = DXIL_SPIRV_SYSVAL_TYPE_NATIVE;
                conf.declared_read_only_images_as_srvs = true;
                conf.inferred_read_only_images_as_srvs = true;
                conf.shader_model_max = SHADER_MODEL_6_8;
                std::string log;
                dxil_spirv_logger logger{&log, mesa_log};
                dxil_spirv_debug_options dbg{};
                dxil_spirv_object obj{};
                const double t0 = now_ms();
                const bool ok = mesa.conv(words.data(), words.size(), nullptr, 0, mesa_stage(it.stage), ep.c_str(), DXIL_VALIDATOR_1_8,
                                          &dbg, &conf, &logger, &obj);
                const double t1 = now_ms();
                row("convert", attempt, ok, t1 - t0, ok ? obj.binary.size : 0, log);
                if (!ok) break;   // (a failure fails again)
                std::vector<uint8_t> d((const uint8_t*)obj.binary.buffer, (const uint8_t*)obj.binary.buffer + obj.binary.size);
                mesa.free_(&obj);
                std::string err;
                const double t2 = now_ms();
                const bool signed_ok = dxc.sign(d, err);
                row("sign", attempt, signed_ok, now_ms() - t2, d.size(), err);
                if (!signed_ok) {
                    write_file(base + ".m.unsigned.dxil", d.data(), d.size());
                    break;
                }
                if (last) write_file(base + ".m.dxil", d.data(), d.size());
            } else {
                std::string hlsl, err;
                bool ok = false;
                const double t0 = now_ms();
                try {
                    spirv_cross::CompilerHLSL c(words.data(), words.size());
                    auto common = c.get_common_options();
                    common.vertex.flip_vert_y = false;
                    common.vertex.fixup_clipspace = false;
                    c.set_common_options(common);
                    spirv_cross::CompilerHLSL::Options h;
                    h.shader_model = 66;
                    h.point_size_compat = true;
                    h.point_coord_compat = true;
                    h.support_nonzero_base_vertex_base_instance = true;
                    h.force_storage_buffer_as_uav = true;
                    h.nonwritable_uav_texture_as_srv = true;
                    h.enable_16bit_types = true;
                    h.flatten_matrix_vertex_input_semantics = true;
                    c.set_hlsl_options(h);
                    c.set_root_constant_layouts({{0, 4096, 0, 30}});
                    c.set_hlsl_aux_buffer_binding(spirv_cross::HLSL_AUX_BINDING_BASE_VERTEX_INSTANCE, 0, 29);
                    hlsl = c.compile();
                    ok = true;
                } catch (const std::exception& e) {
                    err = e.what();
                }
                const double t1 = now_ms();
                row("spirv-cross", attempt, ok, t1 - t0, hlsl.size(), err);
                if (!ok) break;
                if (last) write_file(base + ".x.hlsl", hlsl.data(), hlsl.size());
                std::vector<uint8_t> d;
                std::string derr;
                const double t2 = now_ms();
                const bool cok = dxc.compile(hlsl, profile_of(it.stage), d, derr);
                row("dxc", attempt, cok, now_ms() - t2, d.size(), cok ? "" : derr);
                if (!cok) break;
                if (last) write_file(base + ".x.dxil", d.data(), d.size());
            }
        }
    }
    fclose(tsv);
    printf("@done\n");
    return 0;
}

// ---------------------------------------------------------------- reflection and partner stages
struct Elem {
    std::string name;
    UINT index = 0, reg = 0;
    D3D_NAME sv = D3D_NAME_UNDEFINED;
    D3D_REGISTER_COMPONENT_TYPE ct = D3D_REGISTER_COMPONENT_FLOAT32;
    BYTE mask = 0;
};
struct Binding { D3D_SHADER_INPUT_TYPE type; UINT reg, count, space; D3D_SRV_DIMENSION dim = D3D_SRV_DIMENSION_UNKNOWN; };
struct Reflected {
    bool ok = false;
    std::vector<Elem> in, out;
    std::vector<Binding> binds;
    UINT payload = 0;   // (amplification: its payload's bytes, from PSV0)
    bool writes_depth = false;
};

static int popcount4(BYTE m) { return (m & 1) + ((m >> 1) & 1) + ((m >> 2) & 1) + ((m >> 3) & 1); }
static int first_comp(BYTE m) {
    for (int i = 0; i < 4; i++)
        if (m & (1 << i)) return i;
    return 0;
}

static UINT psv_payload(const std::vector<uint8_t>& c) {
    // container: 'DXBC', hash[16], version u32, size u32, count u32, offsets[count]; a part: fourcc, size, data. PSV0's data:
    // u32 sizeof(PSVRuntimeInfo), then the info, whose first member is a union of the stages' infos (AS: PayloadSizeInBytes)
    if (c.size() < 32 || memcmp(c.data(), "DXBC", 4)) return 0;
    uint32_t count;
    memcpy(&count, c.data() + 28, 4);
    for (uint32_t i = 0; i < count && 32 + 4 * i + 4 <= c.size(); i++) {
        uint32_t off;
        memcpy(&off, c.data() + 32 + 4 * i, 4);
        if ((size_t)off + 16 > c.size()) continue;
        if (!memcmp(c.data() + off, "PSV0", 4)) {
            uint32_t v = 0;
            memcpy(&v, c.data() + off + 12, 4);
            return v;
        }
    }
    return 0;
}

static Reflected reflect(Dxc& dxc, const std::vector<uint8_t>& d) {
    Reflected r;
    DxcBuffer b{d.data(), d.size(), 0};
    Com<ID3D12ShaderReflection> refl;
    if (FAILED(dxc.utils->CreateReflection(&b, __uuidof(ID3D12ShaderReflection), (void**)refl.put()))) return r;
    D3D12_SHADER_DESC sd{};
    refl->GetDesc(&sd);
    auto take = [](const D3D12_SIGNATURE_PARAMETER_DESC& p) {
        Elem e;
        e.name = p.SemanticName ? p.SemanticName : "";
        e.index = p.SemanticIndex, e.reg = p.Register, e.sv = p.SystemValueType, e.ct = p.ComponentType, e.mask = p.Mask;
        return e;
    };
    for (UINT i = 0; i < sd.InputParameters; i++) {
        D3D12_SIGNATURE_PARAMETER_DESC p{};
        if (SUCCEEDED(refl->GetInputParameterDesc(i, &p))) r.in.push_back(take(p));
    }
    for (UINT i = 0; i < sd.OutputParameters; i++) {
        D3D12_SIGNATURE_PARAMETER_DESC p{};
        if (SUCCEEDED(refl->GetOutputParameterDesc(i, &p))) {
            r.out.push_back(take(p));
            if (p.SystemValueType == D3D_NAME_DEPTH || p.SystemValueType == D3D_NAME_DEPTH_GREATER_EQUAL ||
                p.SystemValueType == D3D_NAME_DEPTH_LESS_EQUAL)
                r.writes_depth = true;
        }
    }
    for (UINT i = 0; i < sd.BoundResources; i++) {
        D3D12_SHADER_INPUT_BIND_DESC bd{};
        if (SUCCEEDED(refl->GetResourceBindingDesc(i, &bd)))
            r.binds.push_back({bd.Type, bd.BindPoint, bd.BindCount, bd.Space, bd.Dimension});
    }
    r.payload = psv_payload(d);
    r.ok = true;
    return r;
}

static const char* base_type(D3D_REGISTER_COMPONENT_TYPE ct) {
    switch ((int)ct) {
    case 1: return "uint";
    case 2: return "int";
    case 4: return "uint16_t";
    case 5: return "int16_t";
    case 6: return "float16_t";
    case 7: return "uint64_t";
    case 8: return "int64_t";
    case 9: return "double";
    default: return "float";
    }
}
static std::string type_of(const Elem& e) {
    const int n = std::max(1, popcount4(e.mask));
    std::string t = base_type(e.ct);
    return n == 1 ? t : t + std::to_string(n);
}
static bool is_int(const Elem& e) {
    const std::string t = base_type(e.ct);
    return t != "float" && t != "float16_t" && t != "double";
}
static bool system_generated(const Elem& e) {   // (pixel inputs the rasterizer makes, not the stage before it)
    switch (e.sv) {
    case D3D_NAME_IS_FRONT_FACE: case D3D_NAME_SAMPLE_INDEX: case D3D_NAME_PRIMITIVE_ID: case D3D_NAME_COVERAGE:
    case D3D_NAME_INNER_COVERAGE: case D3D_NAME_BARYCENTRICS: case D3D_NAME_SHADINGRATE: case D3D_NAME_CULLPRIMITIVE:
    case D3D_NAME_VERTEX_ID: case D3D_NAME_INSTANCE_ID:
        return true;
    default: return e.reg == 0xffffffffu;
    }
}
static std::string semantic_of(const Elem& e) { return e.sv == D3D_NAME_POSITION ? "SV_Position" : e.name + std::to_string(e.index); }
static void by_register(std::vector<Elem>& v) {
    std::sort(v.begin(), v.end(), [](const Elem& a, const Elem& b) {
        return a.reg != b.reg ? a.reg < b.reg : first_comp(a.mask) < first_comp(b.mask);
    });
}
static std::string pad_decl(int comps, int& pad) {
    std::string s = "  float" + (comps == 1 ? std::string() : std::to_string(comps)) + " pad" + std::to_string(pad) + " : PAD" +
                    std::to_string(pad) + ";\n";
    pad++;
    return s;
}

// A vertex shader writing every element of a pixel shader's inputs where they are (gaps filled with padding outputs)
static std::string partner_vs(std::vector<Elem> in) {
    in.erase(std::remove_if(in.begin(), in.end(), system_generated), in.end());
    by_register(in);
    std::ostringstream s, body;
    s << "struct O {\n";
    UINT row = 0;
    int col = 0, pad = 0;
    bool has_pos = false;
    for (size_t i = 0; i < in.size(); i++) {
        const Elem& e = in[i];
        const int fc = first_comp(e.mask);
        if (e.reg > row) {   // (the rest of this row, then whole rows, as padding)
            if (col > 0) s << pad_decl(4 - col, pad);
            for (UINT r = col > 0 ? row + 1 : row; r < e.reg; r++) s << pad_decl(4, pad);
            row = e.reg, col = 0;
        }
        if (fc > col) s << pad_decl(fc - col, pad);
        if (e.sv == D3D_NAME_POSITION) has_pos = true;
        s << "  " << (is_int(e) ? "nointerpolation " : "") << type_of(e) << " e" << i << " : " << semantic_of(e) << ";\n";
        body << "  o.e" << i << " = (" << type_of(e) << ")(v + " << (i * 7 + 1) << "u);\n";
        col = fc + popcount4(e.mask);
        if (col >= 4) row++, col = 0;
    }
    if (!has_pos) s << "  float4 pos : SV_Position;\n", body << "  o.pos = float4(asfloat(v), asfloat(v * 3u), 0.5, 1);\n";
    s << "};\nO main(uint vid : SV_VertexID) {\n  O o = (O)0;\n  uint v = vid * 2654435761u;\n" << body.str() << "  return o;\n}\n";
    return s.str();
}

// A pixel shader reading every element of a vertex or mesh stage's (per-vertex) outputs, declared in their order
static std::string partner_ps(std::vector<Elem> out) {
    out.erase(std::remove_if(out.begin(), out.end(), [](const Elem& e) { return e.reg == 0xffffffffu; }), out.end());
    by_register(out);
    std::ostringstream s, body;
    s << "struct I {\n";
    for (size_t n = 0; n < out.size(); n++) {
        const Elem& e = out[n];
        s << "  " << (is_int(e) ? "nointerpolation " : "") << type_of(e) << " e" << n << " : " << semantic_of(e) << ";\n";
        const int w = popcount4(e.mask);
        for (int c = 0; c < std::max(1, w); c++) {
            if (w <= 1) body << "  acc += (float)i.e" << n << ";\n";
            else body << "  acc += (float)i.e" << n << "." << "xyzw"[c] << ";\n";
        }
    }
    s << "};\nfloat4 main(I i) : SV_Target0 {\n  float acc = 0;\n" << body.str() << "  return float4(acc, acc, acc, 1);\n}\n";
    return s.str();
}

// A mesh shader for an amplification shader: takes its payload, draws nothing that matters
static std::string partner_ms(UINT payload) {
    const UINT words = std::max(1u, (payload + 3) / 4);
    std::ostringstream s;
    s << "struct P { uint w[" << words << "]; };\nstruct V { float4 pos : SV_Position; };\n"
      << "[outputtopology(\"triangle\")] [numthreads(32,1,1)]\n"
      << "void main(uint t : SV_GroupThreadID, in payload P p, out vertices V v[3], out indices uint3 tri[1]) {\n"
      << "  const bool on = (p.w[0] & 1) != 0;\n"
      << "  SetMeshOutputCounts(on ? 3 : 0, on ? 1 : 0);\n"
      << "  if (on && t < 3) v[t].pos = float4(asfloat(p.w[" << (words - 1) << "]), 0, 0, 1);\n"
      << "  if (on && t == 0) tri[0] = uint3(0, 1, 2);\n}\n";
    return s.str();
}
static std::string trivial_ps() { return "float4 main(float4 p : SV_Position) : SV_Target0 { return p; }\n"; }

// ---------------------------------------------------------------- root signature from the stages' bindings
static bool make_root(ID3D12Device* dev, const std::vector<const Reflected*>& stages, bool ia, Com<ID3D12RootSignature>& out,
                      std::string& err, std::vector<std::vector<D3D12_DESCRIPTOR_RANGE1>>* tables = nullptr) {
    std::map<std::tuple<int, UINT, UINT>, UINT> ranges;   // (range type, space, base register) -> count (0: unbounded)
    for (const Reflected* r : stages) {
        for (const Binding& b : r->binds) {
            int t;
            switch (b.type) {
            case D3D_SIT_CBUFFER: t = D3D12_DESCRIPTOR_RANGE_TYPE_CBV; break;
            case D3D_SIT_SAMPLER: t = D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER; break;
            case D3D_SIT_TBUFFER: case D3D_SIT_TEXTURE: case D3D_SIT_STRUCTURED: case D3D_SIT_BYTEADDRESS:
            case D3D_SIT_RTACCELERATIONSTRUCTURE:
                t = D3D12_DESCRIPTOR_RANGE_TYPE_SRV; break;
            default: t = D3D12_DESCRIPTOR_RANGE_TYPE_UAV; break;
            }
            const UINT count = b.count == UINT_MAX ? 0 : b.count;
            auto key = std::make_tuple(t, b.space, b.reg);
            auto it = ranges.find(key);
            if (it == ranges.end()) ranges[key] = count;
            else if (count == 0 || it->second == 0) it->second = 0;
            else it->second = std::max(it->second, count);
        }
    }
    std::vector<D3D12_DESCRIPTOR_RANGE1> res, smp;
    std::vector<std::vector<D3D12_DESCRIPTOR_RANGE1>> own;   // (unbounded ranges: a table each)
    UINT res_off = 0, smp_off = 0;
    for (auto& [k, count] : ranges) {
        D3D12_DESCRIPTOR_RANGE1 r{};
        r.RangeType = (D3D12_DESCRIPTOR_RANGE_TYPE)std::get<0>(k);
        r.RegisterSpace = std::get<1>(k);
        r.BaseShaderRegister = std::get<2>(k);
        r.Flags = r.RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER
                      ? D3D12_DESCRIPTOR_RANGE_FLAG_DESCRIPTORS_VOLATILE
                      : (D3D12_DESCRIPTOR_RANGE_FLAGS)(D3D12_DESCRIPTOR_RANGE_FLAG_DESCRIPTORS_VOLATILE | D3D12_DESCRIPTOR_RANGE_FLAG_DATA_VOLATILE);
        if (count == 0) {
            r.NumDescriptors = UINT_MAX;
            r.OffsetInDescriptorsFromTableStart = 0;
            own.push_back({r});
            continue;
        }
        r.NumDescriptors = count;
        if (r.RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER) r.OffsetInDescriptorsFromTableStart = smp_off, smp_off += count, smp.push_back(r);
        else r.OffsetInDescriptorsFromTableStart = res_off, res_off += count, res.push_back(r);
    }
    std::vector<D3D12_ROOT_PARAMETER1> params;
    auto table = [&](const std::vector<D3D12_DESCRIPTOR_RANGE1>& v) {
        D3D12_ROOT_PARAMETER1 p{};
        p.ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        p.DescriptorTable.NumDescriptorRanges = (UINT)v.size();
        p.DescriptorTable.pDescriptorRanges = v.data();
        p.ShaderVisibility = D3D12_SHADER_VISIBILITY_ALL;
        params.push_back(p);
    };
    if (!res.empty()) table(res);
    if (!smp.empty()) table(smp);
    for (auto& v : own) table(v);
    if (tables) {
        tables->clear();
        if (!res.empty()) tables->push_back(res);
        if (!smp.empty()) tables->push_back(smp);
        for (auto& v : own) tables->push_back(v);
    }
    D3D12_VERSIONED_ROOT_SIGNATURE_DESC desc{};
    desc.Version = D3D_ROOT_SIGNATURE_VERSION_1_1;
    desc.Desc_1_1.NumParameters = (UINT)params.size();
    desc.Desc_1_1.pParameters = params.data();
    // (heap indexing: Mesa reaches buffer device addresses through ResourceDescriptorHeap)
    desc.Desc_1_1.Flags = (D3D12_ROOT_SIGNATURE_FLAGS)(D3D12_ROOT_SIGNATURE_FLAG_CBV_SRV_UAV_HEAP_DIRECTLY_INDEXED |
                                                       D3D12_ROOT_SIGNATURE_FLAG_SAMPLER_HEAP_DIRECTLY_INDEXED |
                                                       (ia ? D3D12_ROOT_SIGNATURE_FLAG_ALLOW_INPUT_ASSEMBLER_INPUT_LAYOUT : 0));
    ID3DBlob *blob = nullptr, *eblob = nullptr;
    const HRESULT shr = D3D12SerializeVersionedRootSignature(&desc, &blob, &eblob);
    if (FAILED(shr)) {
        err = eblob ? std::string((const char*)eblob->GetBufferPointer(), eblob->GetBufferSize()) : hr_text("serialize", shr);
        if (eblob) eblob->Release();
        return false;
    }
    const HRESULT hr = dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(), __uuidof(ID3D12RootSignature), (void**)out.put());
    blob->Release();
    if (FAILED(hr)) {
        err = hr_text("CreateRootSignature", hr);
        return false;
    }
    return true;
}

static DXGI_FORMAT rt_format(const Elem& e) {
    const std::string t = base_type(e.ct);
    if (t == "uint" || t == "uint16_t") return DXGI_FORMAT_R32G32B32A32_UINT;
    if (t == "int" || t == "int16_t") return DXGI_FORMAT_R32G32B32A32_SINT;
    return DXGI_FORMAT_R16G16B16A16_FLOAT;
}
static D3D12_BLEND_DESC blend_default() {
    D3D12_BLEND_DESC b{};
    for (auto& rt : b.RenderTarget) {
        rt.SrcBlend = D3D12_BLEND_ONE, rt.DestBlend = D3D12_BLEND_ZERO, rt.BlendOp = D3D12_BLEND_OP_ADD;
        rt.SrcBlendAlpha = D3D12_BLEND_ONE, rt.DestBlendAlpha = D3D12_BLEND_ZERO, rt.BlendOpAlpha = D3D12_BLEND_OP_ADD;
        rt.LogicOp = D3D12_LOGIC_OP_NOOP, rt.RenderTargetWriteMask = 0xf;
    }
    return b;
}
static D3D12_DEPTH_STENCIL_DESC ds_default(bool depth) {
    D3D12_DEPTH_STENCIL_DESC d{};
    d.DepthEnable = depth;
    d.DepthWriteMask = depth ? D3D12_DEPTH_WRITE_MASK_ALL : D3D12_DEPTH_WRITE_MASK_ZERO;
    d.DepthFunc = D3D12_COMPARISON_FUNC_ALWAYS;
    d.StencilReadMask = 0xff, d.StencilWriteMask = 0xff;
    d.FrontFace = {D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_STENCIL_OP_KEEP, D3D12_COMPARISON_FUNC_ALWAYS};
    d.BackFace = d.FrontFace;
    return d;
}
static D3D12_RASTERIZER_DESC raster_default() {
    D3D12_RASTERIZER_DESC r{};
    r.FillMode = D3D12_FILL_MODE_SOLID, r.CullMode = D3D12_CULL_MODE_NONE, r.DepthClipEnable = TRUE;
    return r;
}

template <D3D12_PIPELINE_STATE_SUBOBJECT_TYPE T, class V> struct alignas(void*) Sub {
    D3D12_PIPELINE_STATE_SUBOBJECT_TYPE type = T;
    V v{};
};

// ---------------------------------------------------------------- the device
struct Gpu {
    Com<IDXGIFactory6> factory;
    Com<IDXGIAdapter1> adapter;
    Com<ID3D12Device2> dev;
    Com<ID3D12InfoQueue> info;
    std::string name;
};
static bool open_gpu(Gpu& g, const std::string& want, bool debug) {
    if (debug) {
        Com<ID3D12Debug> dbg;
        if (SUCCEEDED(D3D12GetDebugInterface(__uuidof(ID3D12Debug), (void**)dbg.put()))) dbg->EnableDebugLayer();
        else printf("no debug layer\n");
    }
    if (FAILED(CreateDXGIFactory2(0, __uuidof(IDXGIFactory6), (void**)g.factory.put()))) return false;
    for (UINT i = 0;; i++) {
        Com<IDXGIAdapter1> a;
        if (g.factory->EnumAdapterByGpuPreference(i, DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE, __uuidof(IDXGIAdapter1), (void**)a.put()) ==
            DXGI_ERROR_NOT_FOUND)
            break;
        DXGI_ADAPTER_DESC1 d{};
        a->GetDesc1(&d);
        char n[256];
        WideCharToMultiByte(CP_UTF8, 0, d.Description, -1, n, sizeof n, nullptr, nullptr);
        if (strstr(n, want.c_str()) && !(d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) {
            g.adapter.p = a.p, a.p = nullptr, g.name = n;
            break;
        }
    }
    if (!g.adapter) { printf("no adapter matching %s\n", want.c_str()); return false; }
    LARGE_INTEGER umd{};
    g.adapter->CheckInterfaceSupport(__uuidof(IDXGIDevice), &umd);
    printf("adapter: %s, driver %u.%u.%u.%u\n", g.name.c_str(), (unsigned)HIWORD(umd.HighPart), (unsigned)LOWORD(umd.HighPart),
           (unsigned)HIWORD(umd.LowPart), (unsigned)LOWORD(umd.LowPart));
    const HRESULT hr = D3D12CreateDevice(g.adapter.p, D3D_FEATURE_LEVEL_12_1, __uuidof(ID3D12Device2), (void**)g.dev.put());
    if (FAILED(hr)) { printf("%s\n", hr_text("D3D12CreateDevice", hr).c_str()); return false; }
    if (debug && SUCCEEDED(g.dev->QueryInterface(__uuidof(ID3D12InfoQueue), (void**)g.info.put()))) g.info->ClearStoredMessages();
    return true;
}
static std::string debug_messages(Gpu& g) {
    std::string s;
    if (!g.info) return s;
    const UINT64 n = g.info->GetNumStoredMessages();
    for (UINT64 i = 0; i < n; i++) {
        SIZE_T len = 0;
        g.info->GetMessage(i, nullptr, &len);
        std::vector<uint8_t> buf(len);
        auto* m = (D3D12_MESSAGE*)buf.data();
        if (SUCCEEDED(g.info->GetMessage(i, m, &len)) && m->pDescription) s += std::string(m->pDescription) + " | ";
    }
    g.info->ClearStoredMessages();
    return s;
}

static int cmd_caps(int argc, char** argv) {
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"), false)) return 3;
    D3D12_FEATURE_DATA_SHADER_MODEL sm{(D3D_SHADER_MODEL)0x69};
    while (FAILED(g.dev->CheckFeatureSupport(D3D12_FEATURE_SHADER_MODEL, &sm, sizeof sm)) && sm.HighestShaderModel > 0x60)
        sm.HighestShaderModel = (D3D_SHADER_MODEL)(sm.HighestShaderModel - 1);
    D3D12_FEATURE_DATA_D3D12_OPTIONS o0{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS1 o1{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS4 o4{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS7 o7{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS9 o9{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS11 o11{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS12 o12{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS16 o16{};
    D3D12_FEATURE_DATA_D3D12_OPTIONS21 o21{};
    auto q = [&](D3D12_FEATURE f, void* p, UINT n) { return SUCCEEDED(g.dev->CheckFeatureSupport(f, p, n)); };
    const bool h0 = q(D3D12_FEATURE_D3D12_OPTIONS, &o0, sizeof o0), h1 = q(D3D12_FEATURE_D3D12_OPTIONS1, &o1, sizeof o1);
    const bool h4 = q(D3D12_FEATURE_D3D12_OPTIONS4, &o4, sizeof o4), h7 = q(D3D12_FEATURE_D3D12_OPTIONS7, &o7, sizeof o7);
    const bool h9 = q(D3D12_FEATURE_D3D12_OPTIONS9, &o9, sizeof o9), h11 = q(D3D12_FEATURE_D3D12_OPTIONS11, &o11, sizeof o11);
    const bool h12 = q(D3D12_FEATURE_D3D12_OPTIONS12, &o12, sizeof o12), h16 = q(D3D12_FEATURE_D3D12_OPTIONS16, &o16, sizeof o16);
    const bool h21 = q(D3D12_FEATURE_D3D12_OPTIONS21, &o21, sizeof o21);
    printf("highest shader model 0x%x\n", (unsigned)sm.HighestShaderModel);
    printf("options: %d binding tier %d, typed UAV load additional formats %d, ROVs %d, standard swizzle 64KB %d\n", h0,
           (int)o0.ResourceBindingTier, o0.TypedUAVLoadAdditionalFormats, o0.ROVsSupported, o0.StandardSwizzle64KBSupported);
    printf("options1: %d wave ops %d, lanes %u-%u, int64 %d\n", h1, o1.WaveOps, o1.WaveLaneCountMin, o1.WaveLaneCountMax, o1.Int64ShaderOps);
    printf("options4: %d native 16-bit %d\n", h4, o4.Native16BitShaderOpsSupported);
    printf("options7: %d mesh tier %d, sampler feedback tier %d\n", h7, (int)o7.MeshShaderTier, (int)o7.SamplerFeedbackTier);
    printf("options9: %d int64 atomics typed %d, wave MMA tier %d, mesh pipeline stats %d\n", h9, o9.AtomicInt64OnTypedResourceSupported,
           (int)o9.WaveMMATier, o9.MeshShaderPipelineStatsSupported);
    printf("options11: %d int64 atomics on descriptor heap resources %d\n", h11, o11.AtomicInt64OnDescriptorHeapResourceSupported);
    printf("options12: %d enhanced barriers %d, relaxed format casting %d\n", h12, o12.EnhancedBarriersSupported, o12.RelaxedFormatCastingSupported);
    printf("options16: %d GPU upload heap %d, dynamic depth bias %d\n", h16, o16.GPUUploadHeapSupported, o16.DynamicDepthBiasSupported);
    printf("options21: %d extended command info (SM 6.8 start vertex/instance) %d, work graphs tier %d, execute indirect tier %d\n", h21,
           o21.ExtendedCommandInfoSupported, (int)o21.WorkGraphsTier, (int)o21.ExecuteIndirectTier);
    return 0;
}

static void caches_off(Gpu& g) {
    Com<ID3D12Device9> d9;
    if (FAILED(g.dev->QueryInterface(__uuidof(ID3D12Device9), (void**)d9.put()))) {
        printf("shader caches: no ID3D12Device9\n");
        return;
    }
    for (UINT k : {1u, 2u, 4u}) {   // (implicit D3D cache for the driver, D3D's conversions, the driver's own)
        const HRESULT hr = d9->ShaderCacheControl((D3D12_SHADER_CACHE_KIND_FLAGS)k, D3D12_SHADER_CACHE_CONTROL_FLAG_DISABLE);
        printf("shader cache kind %u off for this process: 0x%08lx\n", k, (unsigned long)hr);
    }
}

// ---------------------------------------------------------------- pso
static int cmd_pso(int argc, char** argv) {
    const std::string spvdir = argv[2], outdir = argv[3];
    const int repeat = std::max(1, atoi(arg_of(argc, argv, "--repeat", "2").c_str()));
    Dxc dxc;
    if (!dxc.load(arg_of(argc, argv, "--dxc"))) { fprintf(stderr, "dxc did not load\n"); return 2; }
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"), flag_of(argc, argv, "--debug"))) return 3;
    if (!flag_of(argc, argv, "--keep-cache")) caches_off(g);
    fflush(stdout);
    FILE* tsv = open_utf8(outdir + "/pso.tsv", L"ab");
    if (!tsv) { fprintf(stderr, "cannot write %s/pso.tsv\n", outdir.c_str()); return 2; }
    std::map<std::string, std::vector<uint8_t>> partner_cache;   // (profile + hlsl -> dxil)
    auto partner = [&](const std::string& src, const std::wstring& prof, std::vector<uint8_t>& out, std::string& err) {
        const std::string key = std::string(prof.begin(), prof.end()) + "\n" + src;
        auto it = partner_cache.find(key);
        if (it != partner_cache.end()) {
            out = it->second;
            return true;
        }
        if (!dxc.compile(src, prof, out, err)) return false;
        partner_cache[key] = out;
        return true;
    };
    std::vector<uint8_t> tps;
    {
        std::string err;
        if (!partner(trivial_ps(), L"ps_6_6", tps, err)) { fprintf(stderr, "trivial ps: %s\n", err.c_str()); return 2; }
    }
    const std::vector<Job> jobs = read_jobs(spvdir, argc, argv);
    size_t start, end;
    range_of(argc, argv, jobs.size(), start, end);
    // --skip-ok <pso.tsv>: leave out the jobs that made a pipeline there (the driver may have cached those: no longer cold)
    std::vector<bool> skip(jobs.size(), false);
    if (const std::string prev = arg_of(argc, argv, "--skip-ok"); !prev.empty()) {
        std::vector<uint8_t> text;
        read_file(prev, text);
        std::istringstream f(std::string(text.begin(), text.end()));
        std::string line;
        while (std::getline(f, line)) {
            std::vector<std::string> col;
            std::istringstream s(line);
            for (std::string c; std::getline(s, c, '\t');) col.push_back(c);
            if (col.size() > 7 && col[6] == "0" && col[7] == "1") {   // (attempt 0, ok)
                const size_t n = (size_t)atoll(col[0].c_str());
                if (n < skip.size()) skip[n] = true;
            }
        }
    }
    for (size_t n = start; n < end; n++) {
        const Job& j = jobs[n];
        const Item& it = j.it;
        if (skip[n]) continue;
        std::vector<uint8_t> d;
        const std::string base = outdir + "/" + it.prog + "_" + it.stage + "." + j.route;
        if (!read_file(base + ".dxil", d)) continue;   // (it did not translate)
        begin_job(n, j);
        auto row = [&](int attempt, bool ok, double ms, double pms, const std::string& err) {
            fprintf(tsv, "%zu\t%s\t%s\t%s\t%s\t%c\t%d\t%d\t%.3f\t%.3f\t%s\n", n, it.prog.c_str(), it.kind.c_str(), it.why.c_str(),
                    it.stage.c_str(), j.route, attempt, ok ? 1 : 0, ms, pms, one_line(err, 1500).c_str());
            fflush(tsv);
        };
        const Reflected r = reflect(dxc, d);
        if (!r.ok) { row(0, false, 0, 0, "reflection failed"); continue; }
        // the partner stage
        std::string psrc, err;
        std::wstring pprof;
        if (it.stage == "frag") psrc = partner_vs(r.in), pprof = L"vs_6_6";
        else if (it.stage == "vert" || it.stage == "mesh") psrc = partner_ps(r.out), pprof = L"ps_6_6";
        else if (it.stage == "task") psrc = partner_ms(r.payload), pprof = L"ms_6_6";
        std::vector<uint8_t> pd;
        const double tp0 = now_ms();
        if (!psrc.empty() && !partner(psrc, pprof, pd, err)) {
            write_file(base + ".partner.hlsl", psrc.data(), psrc.size());
            row(0, false, 0, now_ms() - tp0, "partner: " + err);
            continue;
        }
        const double pms = now_ms() - tp0;
        Reflected pr;
        if (!pd.empty()) pr = reflect(dxc, pd);
        std::vector<const Reflected*> stages = {&r};
        if (!pd.empty()) stages.push_back(&pr);
        std::vector<D3D12_INPUT_ELEMENT_DESC> layout;
        if (it.stage == "vert")
            for (const Elem& e : r.in)
                if (e.sv == D3D_NAME_UNDEFINED) {
                    const std::string t = base_type(e.ct);
                    const DXGI_FORMAT f = t == "uint" ? DXGI_FORMAT_R32G32B32A32_UINT : t == "int" ? DXGI_FORMAT_R32G32B32A32_SINT
                                                                                          : DXGI_FORMAT_R32G32B32A32_FLOAT;
                    layout.push_back({e.name.c_str(), e.index, f, 0, D3D12_APPEND_ALIGNED_ELEMENT, D3D12_INPUT_CLASSIFICATION_PER_VERTEX_DATA, 0});
                }
        Com<ID3D12RootSignature> rs;
        if (!make_root(g.dev.p, stages, !layout.empty(), rs, err)) { row(0, false, 0, pms, "root: " + err); continue; }
        // the pixel stage's outputs: the render targets
        const Reflected& ps_r = it.stage == "frag" ? r : pr;
        D3D12_RT_FORMAT_ARRAY rts{};
        if (it.stage == "task") rts.NumRenderTargets = 1, rts.RTFormats[0] = DXGI_FORMAT_R16G16B16A16_FLOAT;
        else
            for (const Elem& e : ps_r.out)
                if (e.sv == D3D_NAME_TARGET && e.index < 8)
                    rts.RTFormats[e.index] = rt_format(e), rts.NumRenderTargets = std::max(rts.NumRenderTargets, e.index + 1);
        const bool depth = it.stage != "task" && ps_r.writes_depth;
        for (int attempt = 0; attempt < repeat; attempt++) {
            Com<ID3D12PipelineState> pso;
            HRESULT hr = E_FAIL;
            double t0 = 0, t1 = 0;
            if (it.stage == "comp") {
                D3D12_COMPUTE_PIPELINE_STATE_DESC cd{};
                cd.pRootSignature = rs.p;
                cd.CS = {d.data(), d.size()};
                t0 = now_ms();
                hr = g.dev->CreateComputePipelineState(&cd, __uuidof(ID3D12PipelineState), (void**)pso.put());
                t1 = now_ms();
            } else if (it.stage == "vert" || it.stage == "frag") {
                D3D12_GRAPHICS_PIPELINE_STATE_DESC gd{};
                gd.pRootSignature = rs.p;
                gd.VS = it.stage == "vert" ? D3D12_SHADER_BYTECODE{d.data(), d.size()} : D3D12_SHADER_BYTECODE{pd.data(), pd.size()};
                gd.PS = it.stage == "frag" ? D3D12_SHADER_BYTECODE{d.data(), d.size()} : D3D12_SHADER_BYTECODE{pd.data(), pd.size()};
                gd.BlendState = blend_default();
                gd.SampleMask = 0xffffffffu;
                gd.RasterizerState = raster_default();
                gd.DepthStencilState = ds_default(depth);
                gd.InputLayout = {layout.data(), (UINT)layout.size()};
                gd.PrimitiveTopologyType = D3D12_PRIMITIVE_TOPOLOGY_TYPE_TRIANGLE;
                gd.NumRenderTargets = rts.NumRenderTargets;
                for (int i = 0; i < 8; i++) gd.RTVFormats[i] = rts.RTFormats[i];
                gd.DSVFormat = depth ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_UNKNOWN;
                gd.SampleDesc = {1, 0};
                t0 = now_ms();
                hr = g.dev->CreateGraphicsPipelineState(&gd, __uuidof(ID3D12PipelineState), (void**)pso.put());
                t1 = now_ms();
            } else {   // mesh (+ its pixel partner), or task (+ its mesh partner and a trivial pixel stage)
                struct Stream {
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_ROOT_SIGNATURE, ID3D12RootSignature*> rs;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_AS, D3D12_SHADER_BYTECODE> as;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_MS, D3D12_SHADER_BYTECODE> ms;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_PS, D3D12_SHADER_BYTECODE> ps;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_BLEND, D3D12_BLEND_DESC> blend;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_SAMPLE_MASK, UINT> mask;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RASTERIZER, D3D12_RASTERIZER_DESC> raster;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_DEPTH_STENCIL, D3D12_DEPTH_STENCIL_DESC> ds;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RENDER_TARGET_FORMATS, D3D12_RT_FORMAT_ARRAY> rts;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_DEPTH_STENCIL_FORMAT, DXGI_FORMAT> dsf;
                    Sub<D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_SAMPLE_DESC, DXGI_SAMPLE_DESC> sd;
                } st;
                st.rs.v = rs.p;
                if (it.stage == "task") st.as.v = {d.data(), d.size()}, st.ms.v = {pd.data(), pd.size()}, st.ps.v = {tps.data(), tps.size()};
                else st.ms.v = {d.data(), d.size()}, st.ps.v = {pd.data(), pd.size()};
                st.blend.v = blend_default();
                st.mask.v = 0xffffffffu;
                st.raster.v = raster_default();
                st.ds.v = ds_default(depth);
                st.rts.v = rts;
                st.dsf.v = depth ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_UNKNOWN;
                st.sd.v = {1, 0};
                D3D12_PIPELINE_STATE_STREAM_DESC sdesc{sizeof st, &st};
                t0 = now_ms();
                hr = g.dev->CreatePipelineState(&sdesc, __uuidof(ID3D12PipelineState), (void**)pso.put());
                t1 = now_ms();
            }
            std::string e = FAILED(hr) ? hr_text("CreatePipelineState", hr) + " " + debug_messages(g) : "";
            row(attempt, SUCCEEDED(hr), t1 - t0, pms, e);
            if (FAILED(hr)) {   // (the partner beside it, to see why)
                if (!psrc.empty()) write_file(base + ".partner.hlsl", psrc.data(), psrc.size());
                break;
            }
        }
    }
    fclose(tsv);
    printf("@done\n");
    return 0;
}

// ---------------------------------------------------------------- meshrun
// How many lanes the GPU runs a mesh shader (and its amplification shader) with: the HLSL given, a probe put at the top of
// each main (each wave's first lane keeps the most lanes it saw at byte 0 and counts the waves at byte 4; the amplification
// shader's at 8 and 12), every descriptor they bind a zeroed buffer or a null view, one workgroup run, three times.
//   dxbench meshrun <ms.hlsl> --dxc <dir> [--as <as.hlsl>] [--adapter Arc]
static std::string with_probe(std::string src, uint32_t at) {
    const size_t m = src.find("void main(");
    const size_t brace = m == std::string::npos ? m : src.find('{', m);
    if (brace == std::string::npos) return "";
    char probe[320];
    snprintf(probe, sizeof probe,
             "\n    if (WaveIsFirstLane()) { uint lp_; lanes_probe_.InterlockedMax(%u, WaveGetLaneCount(), lp_); "
             "lanes_probe_.InterlockedAdd(%u, 1u, lp_); }\n",
             at, at + 4);
    src.insert(brace + 1, probe);
    return "RWByteAddressBuffer lanes_probe_ : register(u0, space9);\n" + src;
}
static bool read_text(const std::string& p, std::string& out) {
    std::vector<uint8_t> b;
    if (!read_file(p, b)) return false;
    out.assign(b.begin(), b.end());
    return true;
}
static int cmd_meshrun(int argc, char** argv) {
    Dxc dxc;
    if (!dxc.load(arg_of(argc, argv, "--dxc"))) { fprintf(stderr, "dxc did not load\n"); return 2; }
    Gpu g;
    if (!open_gpu(g, arg_of(argc, argv, "--adapter", "Arc"), flag_of(argc, argv, "--debug"))) return 3;
    std::string ms_src, as_src;
    const std::string as_path = arg_of(argc, argv, "--as");
    if (!read_text(argv[2], ms_src) || (!as_path.empty() && !read_text(as_path, as_src))) { printf("cannot read the HLSL\n"); return 2; }
    std::vector<uint8_t> ms, as;
    std::string err;
    if (!dxc.compile(with_probe(ms_src, 0), L"ms_6_5", ms, err)) { printf("mesh: %s\n", one_line(err).c_str()); return 4; }
    if (!as_src.empty() && !dxc.compile(with_probe(as_src, 8), L"as_6_5", as, err)) { printf("task: %s\n", one_line(err).c_str()); return 4; }
    const Reflected rm = reflect(dxc, ms), ra = as.empty() ? Reflected{} : reflect(dxc, as);
    std::vector<const Reflected*> stages{&rm};
    if (!as.empty()) stages.push_back(&ra);
    Com<ID3D12RootSignature> root;
    std::vector<std::vector<D3D12_DESCRIPTOR_RANGE1>> tables;
    if (!make_root(g.dev.p, stages, false, root, err, &tables)) { printf("root: %s\n", one_line(err).c_str()); return 4; }
    // the pipeline: no targets, nothing drawn that matters (a subobject: its type, then its struct at that struct's alignment,
    // the whole aligned to a pointer)
    std::vector<uint8_t> stream;
    const auto add = [&](D3D12_PIPELINE_STATE_SUBOBJECT_TYPE type, const void* data, size_t size, size_t align) {
        const size_t at = (stream.size() + sizeof(void*) - 1) & ~(sizeof(void*) - 1);
        const size_t body = (at + sizeof type + align - 1) & ~(align - 1);
        stream.resize((body + size + sizeof(void*) - 1) & ~(sizeof(void*) - 1));
        memcpy(stream.data() + at, &type, sizeof type);
        memcpy(stream.data() + body, data, size);
    };
    ID3D12RootSignature* rp = root.p;
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_ROOT_SIGNATURE, &rp, sizeof rp, alignof(ID3D12RootSignature*));
    const D3D12_SHADER_BYTECODE a{as.data(), as.size()}, m{ms.data(), ms.size()};
    if (!as.empty()) add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_AS, &a, sizeof a, alignof(D3D12_SHADER_BYTECODE));
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_MS, &m, sizeof m, alignof(D3D12_SHADER_BYTECODE));
    const D3D12_RT_FORMAT_ARRAY rts{};
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RENDER_TARGET_FORMATS, &rts, sizeof rts, alignof(D3D12_RT_FORMAT_ARRAY));
    const D3D12_DEPTH_STENCIL_DESC dsd{};
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_DEPTH_STENCIL, &dsd, sizeof dsd, alignof(D3D12_DEPTH_STENCIL_DESC));
    const D3D12_RASTERIZER_DESC rsd = raster_default();
    add(D3D12_PIPELINE_STATE_SUBOBJECT_TYPE_RASTERIZER, &rsd, sizeof rsd, alignof(D3D12_RASTERIZER_DESC));
    D3D12_PIPELINE_STATE_STREAM_DESC sd{stream.size(), stream.data()};
    Com<ID3D12PipelineState> pso;
    const HRESULT hr = g.dev->CreatePipelineState(&sd, __uuidof(ID3D12PipelineState), (void**)pso.put());
    if (FAILED(hr)) { printf("%s %s\n", hr_text("CreatePipelineState", hr).c_str(), debug_messages(g).c_str()); return 5; }
    // the buffers: a zeroed one every view reads, the probe's
    const auto make = [&](D3D12_HEAP_TYPE type, UINT64 size, D3D12_RESOURCE_STATES st, D3D12_RESOURCE_FLAGS f, Com<ID3D12Resource>& out) {
        D3D12_HEAP_PROPERTIES hp{type};
        D3D12_RESOURCE_DESC rd{D3D12_RESOURCE_DIMENSION_BUFFER, 0, size, 1, 1, 1, DXGI_FORMAT_UNKNOWN, {1, 0},
                               D3D12_TEXTURE_LAYOUT_ROW_MAJOR, f};
        return SUCCEEDED(g.dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &rd, st, nullptr, __uuidof(ID3D12Resource),
                                                        (void**)out.put()));
    };
    Com<ID3D12Resource> zero, probe, readback;
    const UINT64 kZero = 1 << 20;
    if (!make(D3D12_HEAP_TYPE_DEFAULT, kZero, D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS, zero) ||
        !make(D3D12_HEAP_TYPE_DEFAULT, 256, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS, probe) ||
        !make(D3D12_HEAP_TYPE_READBACK, 256, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_FLAG_NONE, readback))
        return 2;
    // the heaps: each table's views, an unbounded range 64 long
    UINT n_res = 0, n_smp = 0;
    for (auto& t : tables)
        for (auto& r : t)
            (r.RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER ? n_smp : n_res) += r.NumDescriptors == UINT_MAX ? 64 : r.NumDescriptors;
    Com<ID3D12DescriptorHeap> rh, sh;
    D3D12_DESCRIPTOR_HEAP_DESC hd{D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV, std::max(1u, n_res), D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE};
    if (FAILED(g.dev->CreateDescriptorHeap(&hd, __uuidof(ID3D12DescriptorHeap), (void**)rh.put()))) return 2;
    hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER, hd.NumDescriptors = std::max(1u, n_smp);
    if (FAILED(g.dev->CreateDescriptorHeap(&hd, __uuidof(ID3D12DescriptorHeap), (void**)sh.put()))) return 2;
    const UINT rs_inc = g.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
    const UINT ss_inc = g.dev->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
#if defined(_MSC_VER)
    const D3D12_CPU_DESCRIPTOR_HANDLE rc0 = rh->GetCPUDescriptorHandleForHeapStart(), sc0 = sh->GetCPUDescriptorHandleForHeapStart();
    const D3D12_GPU_DESCRIPTOR_HANDLE rg0 = rh->GetGPUDescriptorHandleForHeapStart(), sg0 = sh->GetGPUDescriptorHandleForHeapStart();
#else
    D3D12_CPU_DESCRIPTOR_HANDLE rc0, sc0;
    D3D12_GPU_DESCRIPTOR_HANDLE rg0, sg0;
    rh->GetCPUDescriptorHandleForHeapStart(&rc0), sh->GetCPUDescriptorHandleForHeapStart(&sc0);
    rh->GetGPUDescriptorHandleForHeapStart(&rg0), sh->GetGPUDescriptorHandleForHeapStart(&sg0);
#endif
    const auto kind_at = [&](UINT space, UINT reg, Binding* out) {
        for (const Reflected* r : stages)
            for (const Binding& bd : r->binds)
                if (bd.space == space && reg >= bd.reg && (bd.count == UINT_MAX || bd.count == 0 || reg < bd.reg + bd.count)) {
                    *out = bd;
                    return true;
                }
        return false;
    };
    std::vector<D3D12_GPU_DESCRIPTOR_HANDLE> table_at;
    UINT ri = 0, si = 0;
    for (auto& t : tables) {
        const bool samplers = t[0].RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_SAMPLER;
        table_at.push_back({samplers ? sg0.ptr + (UINT64)si * ss_inc : rg0.ptr + (UINT64)ri * rs_inc});
        for (auto& r : t) {
            const UINT n = r.NumDescriptors == UINT_MAX ? 64 : r.NumDescriptors;
            for (UINT k = 0; k < n; k++) {
                if (samplers) {
                    D3D12_SAMPLER_DESC smp{D3D12_FILTER_MIN_MAG_MIP_POINT, D3D12_TEXTURE_ADDRESS_MODE_WRAP, D3D12_TEXTURE_ADDRESS_MODE_WRAP,
                                           D3D12_TEXTURE_ADDRESS_MODE_WRAP};
                    smp.MaxLOD = D3D12_FLOAT32_MAX;
                    g.dev->CreateSampler(&smp, {sc0.ptr + (SIZE_T)si++ * ss_inc});
                    continue;
                }
                const D3D12_CPU_DESCRIPTOR_HANDLE h{rc0.ptr + (SIZE_T)ri++ * rs_inc};
                Binding bd{};
                const bool known = kind_at(r.RegisterSpace, r.BaseShaderRegister + k, &bd);
                if (r.RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_CBV) {
                    D3D12_CONSTANT_BUFFER_VIEW_DESC c{zero->GetGPUVirtualAddress(), 65536};
                    g.dev->CreateConstantBufferView(&c, h);
                } else if (r.RangeType == D3D12_DESCRIPTOR_RANGE_TYPE_UAV) {
                    D3D12_UNORDERED_ACCESS_VIEW_DESC u{};
                    if (known && (bd.type == D3D_SIT_UAV_RWBYTEADDRESS || bd.type == D3D_SIT_UAV_RWSTRUCTURED)) {
                        const bool is_probe = r.RegisterSpace == 9;
                        u.Format = DXGI_FORMAT_R32_TYPELESS, u.ViewDimension = D3D12_UAV_DIMENSION_BUFFER;
                        u.Buffer.NumElements = is_probe ? 64 : (UINT)(kZero / 4), u.Buffer.Flags = D3D12_BUFFER_UAV_FLAG_RAW;
                        g.dev->CreateUnorderedAccessView(is_probe ? probe.p : zero.p, nullptr, &u, h);
                    } else {
                        u.Format = DXGI_FORMAT_R32_UINT, u.ViewDimension = D3D12_UAV_DIMENSION_TEXTURE2D;
                        g.dev->CreateUnorderedAccessView(nullptr, nullptr, &u, h);
                    }
                } else {
                    D3D12_SHADER_RESOURCE_VIEW_DESC v{};
                    v.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
                    if (known && bd.type == D3D_SIT_BYTEADDRESS) {
                        v.Format = DXGI_FORMAT_R32_TYPELESS, v.ViewDimension = D3D12_SRV_DIMENSION_BUFFER;
                        v.Buffer.NumElements = (UINT)(kZero / 4), v.Buffer.Flags = D3D12_BUFFER_SRV_FLAG_RAW;
                        g.dev->CreateShaderResourceView(zero.p, &v, h);
                    } else {
                        v.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
                        v.ViewDimension = known && bd.dim == D3D_SRV_DIMENSION_TEXTURE2DARRAY ? D3D12_SRV_DIMENSION_TEXTURE2DARRAY
                                          : known && bd.dim == D3D_SRV_DIMENSION_TEXTURECUBE   ? D3D12_SRV_DIMENSION_TEXTURECUBE
                                          : known && bd.dim == D3D_SRV_DIMENSION_TEXTURE3D     ? D3D12_SRV_DIMENSION_TEXTURE3D
                                          : known && bd.dim == D3D_SRV_DIMENSION_BUFFER        ? D3D12_SRV_DIMENSION_BUFFER
                                                                                               : D3D12_SRV_DIMENSION_TEXTURE2D;
                        if (v.ViewDimension == D3D12_SRV_DIMENSION_BUFFER) v.Format = DXGI_FORMAT_R32_UINT;
                        g.dev->CreateShaderResourceView(nullptr, &v, h);
                    }
                }
            }
        }
    }
    // the runs
    Com<ID3D12CommandQueue> q;
    D3D12_COMMAND_QUEUE_DESC qd{D3D12_COMMAND_LIST_TYPE_DIRECT};
    Com<ID3D12CommandAllocator> alloc;
    Com<ID3D12GraphicsCommandList6> l;
    Com<ID3D12Fence> fence;
    if (FAILED(g.dev->CreateCommandQueue(&qd, __uuidof(ID3D12CommandQueue), (void**)q.put())) ||
        FAILED(g.dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, __uuidof(ID3D12CommandAllocator), (void**)alloc.put())) ||
        FAILED(g.dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc.p, nullptr, __uuidof(ID3D12GraphicsCommandList6),
                                        (void**)l.put())) ||
        FAILED(g.dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, __uuidof(ID3D12Fence), (void**)fence.put())))
        return 2;
    l->Close();
    HANDLE ev = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    for (int round = 0; round < 3; round++) {
        alloc->Reset();
        l->Reset(alloc.p, nullptr);
        ID3D12DescriptorHeap* heaps[2] = {rh.p, sh.p};
        l->SetDescriptorHeaps(2, heaps);
        l->SetGraphicsRootSignature(root.p);
        for (UINT i = 0; i < (UINT)table_at.size(); i++) l->SetGraphicsRootDescriptorTable(i, table_at[i]);
        l->SetPipelineState(pso.p);
        l->DispatchMesh(1, 1, 1);
        D3D12_RESOURCE_BARRIER t{D3D12_RESOURCE_BARRIER_TYPE_TRANSITION};
        t.Transition = {probe.p, 0, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE};
        l->ResourceBarrier(1, &t);
        l->CopyBufferRegion(readback.p, 0, probe.p, 0, 256);
        t.Transition = {probe.p, 0, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS};
        l->ResourceBarrier(1, &t);
        l->Close();
        ID3D12CommandList* cl = l.p;
        q->ExecuteCommandLists(1, &cl);
        q->Signal(fence.p, round + 1);
        fence->SetEventOnCompletion(round + 1, ev);
        if (WaitForSingleObject(ev, 10000) != WAIT_OBJECT_0) { printf("timed out\n"); return 6; }
        if (FAILED(g.dev->GetDeviceRemovedReason())) { printf("device removed\n"); return 6; }
        uint32_t* r = nullptr;
        D3D12_RANGE all{0, 256};
        readback->Map(0, &all, (void**)&r);
        printf("round %d: mesh %u lanes (%u waves so far)", round, r[0], r[1]);
        if (!as.empty()) printf(", task %u lanes (%u waves so far)", r[2], r[3]);
        printf("\n");
        readback->Unmap(0, nullptr);
    }
    return 0;
}

int main() {
    // (the arguments as UTF-8, from the wide command line)
    int argc = 0;
    wchar_t** wargv = CommandLineToArgvW(GetCommandLineW(), &argc);
    std::vector<std::string> args;
    for (int i = 0; i < argc; i++) args.push_back(narrow(wargv[i]));
    LocalFree(wargv);
    std::vector<char*> ptrs;
    for (std::string& a : args) ptrs.push_back(a.data());
    ptrs.push_back(nullptr);
    char** argv = ptrs.data();
    if (argc >= 4 && !strcmp(argv[1], "translate")) return cmd_translate(argc, argv);
    if (argc >= 4 && !strcmp(argv[1], "pso")) return cmd_pso(argc, argv);
    if (argc >= 2 && !strcmp(argv[1], "caps")) return cmd_caps(argc, argv);
    if (argc >= 3 && !strcmp(argv[1], "meshrun")) return cmd_meshrun(argc, argv);
    fprintf(stderr, "usage: dxbench translate|pso <spvdir> <outdir> ... | caps\n");
    return 1;
}
