"""Reads longshot_programs.bin (+ .idx), the Vulkan back end's program cache (gpu/vk/vk_progcache.cpp), offline.

    python -I progcache.py census <programs.bin> <out.json>        every record's stages: SPIR-V stats (no SPIR-V written)
    python -I progcache.py extract <programs.bin> <census.json> <outdir> [N]   a sample of programs' SPIR-V + manifest.json

Everything this writes is made from the game: it stays on this PC, out of the repository.
Record format (vk_progcache.cpp program_cache_save, plain cache, not RX_VK_PROGRAM_CACHE_ZSTD):
  file: u32 magic 'HSP1', u32 0, u64 stamp; then records: u64 key, u64 size, payload[size]
  payload: u32 flags (1 compute, 2 mesh, 4 fallback, 8 fallback_task), u64 n + n*6 answers, u64 n + n questions,
           u32 workgroup[3], u32 shared_memory, u32 fallback x5, u64 stages,
           per stage: i32 nvn_stage, u32 vk_stage, u64 n + n*u32 spirv, u64 n + n c1, Shader::Info (raw + lists)
  idx:  u32 'HPIX', u32 1, u64 stamp; then 20-byte entries: u64 key, u64 size, u32 kind
"""
import json
import os
import random
import struct
import sys
import time

SPV_MAGIC = 0x07230203
VK_STAGES = {1: "vert", 2: "tesc", 4: "tese", 8: "geom", 0x10: "frag", 0x20: "comp", 0x40: "task", 0x80: "mesh"}

# SPIR-V opcodes of interest
OP = {
    "OpCapability": 17, "OpExtension": 10, "OpEntryPoint": 15, "OpExecutionMode": 16, "OpDecorate": 71,
    "OpVariable": 59, "OpTypeInt": 21, "OpTypeFloat": 22, "OpKill": 252, "OpTerminateInvocation": 4416,
    "OpDemoteToHelperInvocation": 5380, "OpIsHelperInvocationEXT": 5381,
    "OpCooperativeMatrixMulAddKHR": 4459, "OpCooperativeMatrixLoadKHR": 4457,
    "OpImageSparseSampleImplicitLod": 305, "OpImageSparseTexelsResident": 316, "OpImageSparseRead": 320,
    "OpControlBarrier": 224, "OpMemoryBarrier": 225, "OpPhi": 245, "OpLoopMerge": 246,
    "OpConvertUToPtr": 120, "OpBeginInvocationInterlockEXT": 5364,
}
SUBGROUP_OPS = {
    333: "Elect", 334: "All", 335: "Any", 336: "AllEqual", 337: "Broadcast", 338: "BroadcastFirst", 339: "Ballot",
    340: "InverseBallot", 341: "BallotBitExtract", 342: "BallotBitCount", 343: "BallotFindLSB", 344: "BallotFindMSB",
    345: "Shuffle", 346: "ShuffleXor", 347: "ShuffleUp", 348: "ShuffleDown", 349: "IAdd", 350: "FAdd", 351: "IMul",
    352: "FMul", 353: "SMin", 354: "UMin", 355: "FMin", 356: "SMax", 357: "UMax", 358: "FMax", 359: "BitwiseAnd",
    360: "BitwiseOr", 361: "BitwiseXor", 362: "LogicalAnd", 363: "LogicalOr", 364: "LogicalXor",
    365: "QuadBroadcast", 366: "QuadSwap",
    4421: "BallotKHR", 4422: "FirstInvocationKHR", 4428: "AllKHR", 4429: "AnyKHR", 4430: "AllEqualKHR",
    4432: "ReadInvocationKHR",
}
ATOMIC_OPS = set(range(227, 243)) | {6035, 5614, 5615}
BUILTIN = 11   # Decoration BuiltIn
SUBGROUP_BUILTINS = {36: "SubgroupSize", 38: "NumSubgroups", 40: "SubgroupId", 41: "SubgroupLocalInvocationId",
                     4416: "SubgroupEqMask", 4417: "SubgroupGeMask", 4418: "SubgroupGtMask", 4419: "SubgroupLeMask",
                     4420: "SubgroupLtMask"}
CAPS = {1: "Shader", 2: "Geometry", 3: "Tessellation", 9: "Float16", 10: "Float64", 11: "Int64", 12: "Int64Atomics",
        22: "Int16", 25: "ImageGatherExtended", 27: "StorageImageMultisample", 32: "ClipDistance", 33: "CullDistance",
        34: "ImageCubeArray", 35: "SampleRateShading", 39: "Int8", 41: "SparseResidency", 42: "MinLod", 46: "SampledBuffer",
        47: "ImageBuffer", 50: "ImageQuery", 51: "DerivativeControl", 52: "InterpolationFunction", 53: "TransformFeedback",
        55: "StorageImageReadWithoutFormat", 56: "StorageImageWriteWithoutFormat", 57: "MultiViewport",
        61: "GroupNonUniform", 62: "GroupNonUniformVote", 63: "GroupNonUniformArithmetic", 64: "GroupNonUniformBallot",
        65: "GroupNonUniformShuffle", 66: "GroupNonUniformShuffleRelative", 67: "GroupNonUniformClustered",
        68: "GroupNonUniformQuad", 69: "ShaderLayer", 70: "ShaderViewportIndex", 4423: "SubgroupBallotKHR",
        4427: "DrawParameters", 4431: "SubgroupVoteKHR", 4433: "StorageBuffer16BitAccess", 4434: "UniformAndStorageBuffer16BitAccess",
        4436: "StorageInputOutput16", 4441: "VariablePointersStorageBuffer", 4442: "VariablePointers",
        4447: "SampleMaskPostDepthCoverage", 4448: "StorageBuffer8BitAccess", 4449: "UniformAndStorageBuffer8BitAccess",
        4464: "DenormPreserve", 4465: "DenormFlushToZero", 4466: "SignedZeroInfNanPreserve", 4467: "RoundingModeRTE",
        4468: "RoundingModeRTZ", 5013: "ImageReadWriteLodAMD", 5016: "Int64ImageEXT", 5055: "ShaderClockKHR",
        5266: "MeshShadingNV", 5282: "ImageFootprintNV", 5283: "MeshShadingEXT", 5284: "FragmentBarycentricKHR",
        5297: "GroupNonUniformPartitionedNV", 5301: "ShaderNonUniform", 5302: "RuntimeDescriptorArray",
        5306: "UniformTexelBufferArrayDynamicIndexing", 5307: "SampledImageArrayNonUniformIndexing",
        5308: "StorageBufferArrayNonUniformIndexing", 5309: "StorageImageArrayNonUniformIndexing",
        5345: "VulkanMemoryModel", 5346: "VulkanMemoryModelDeviceScope", 5347: "PhysicalStorageBufferAddresses",
        5363: "FragmentShaderSampleInterlockEXT", 5378: "FragmentShaderPixelInterlockEXT", 5379: "DemoteToHelperInvocation",
        6022: "CooperativeMatrixKHR", 6033: "AtomicFloat32AddEXT", 6034: "AtomicFloat64AddEXT", 5612: "AtomicFloat32MinMaxEXT",
        5013: "ImageReadWriteLodAMD", 4437: "DeviceGroup", 4439: "MultiView"}
EXEC_MODEL = {0: "vert", 1: "tesc", 2: "tese", 3: "geom", 4: "frag", 5: "comp", 5364: "task", 5365: "mesh",
              5267: "taskNV", 5268: "meshNV"}


def read_idx(path):
    with open(path, "rb") as f:
        d = f.read()
    magic, ver, stamp = struct.unpack_from("<IIQ", d, 0)
    assert magic == 0x58495048 and ver == 1, "not an HPIX index"
    out, at = [], 16
    for i in range((len(d) - 16) // 20):
        key, size, kind = struct.unpack_from("<QQI", d, 16 + 20 * i)
        out.append({"i": i, "key": key, "size": size, "kind": kind, "at": at + 16})
        at += 16 + size
    return stamp, out


def parse_record(payload):
    """The record's head and its stages' SPIR-V (the Info is skipped by finding the next stage's SPIR-V)"""
    p = 0
    flags = struct.unpack_from("<I", payload, p)[0]; p += 4
    n = struct.unpack_from("<Q", payload, p)[0]; p += 8 + 6 * n
    n = struct.unpack_from("<Q", payload, p)[0]; p += 8 + n
    wg = struct.unpack_from("<III", payload, p); p += 12
    shared = struct.unpack_from("<I", payload, p)[0]; p += 4
    p += 20
    nst = struct.unpack_from("<Q", payload, p)[0]; p += 8
    stages = []
    for k in range(nst):
        if k > 0:   # find the next stage: i32 nvn_stage, u32 vk_stage, u64 nwords, SPIR-V magic
            q = p
            found = False
            while q + 20 <= len(payload):
                q = payload.find(b"\x03\x02\x23\x07", q)
                if q < 0:
                    break
                if q >= 16:
                    nvn, vk, nw = struct.unpack_from("<iIQ", payload, q - 16)
                    if 0 <= nvn <= 15 and vk in VK_STAGES and 5 < nw and q + 4 * nw <= len(payload):
                        p = q - 16
                        found = True
                        break
                q += 4
            if not found:
                break
        nvn, vk, nw = struct.unpack_from("<iIQ", payload, p); p += 16
        spirv = payload[p:p + 4 * nw]; p += 4 * nw
        nc1 = struct.unpack_from("<Q", payload, p)[0]; p += 8 + nc1
        stages.append({"nvn": nvn, "vk": VK_STAGES.get(vk, hex(vk)), "spirv": spirv})
    return {"flags": flags, "workgroup": wg, "shared": shared, "stages": stages}


def spirv_stats(spirv):
    w = struct.unpack_from("<%dI" % (len(spirv) // 4), spirv)
    if not w or w[0] != SPV_MAGIC:
        return {"bad": True}
    st = {"words": len(w), "version": "%d.%d" % ((w[1] >> 16) & 0xff, (w[1] >> 8) & 0xff), "insts": 0, "caps": [], "exts": [],
          "model": None, "subgroup": {}, "sg_builtins": [], "atomics": 0, "int64": False, "f16": False, "phis": 0,
          "loops": 0, "barriers": 0, "demote": 0, "kill": 0, "terminate": 0, "coopmat": 0, "sparse": 0, "convutoptr": 0,
          "interlock": 0, "max_location_out": -1, "max_location_in": -1, "outputs": 0, "inputs": 0}
    i = 5
    locs = {}
    storage = {}
    while i < len(w):
        wc, op = w[i] >> 16, w[i] & 0xffff
        if wc == 0:
            st["bad"] = True
            break
        st["insts"] += 1
        if op == 17:
            st["caps"].append(CAPS.get(w[i + 1], str(w[i + 1])))
        elif op == 10:
            b = struct.pack("<%dI" % (wc - 1), *w[i + 1:i + wc])
            st["exts"].append(b.split(b"\0")[0].decode("ascii", "replace"))
        elif op == 15:
            st["model"] = EXEC_MODEL.get(w[i + 1], str(w[i + 1]))
        elif op in SUBGROUP_OPS:
            n = SUBGROUP_OPS[op]
            st["subgroup"][n] = st["subgroup"].get(n, 0) + 1
        elif op in ATOMIC_OPS:
            st["atomics"] += 1
        elif op == 21 and w[i + 2] == 64:
            st["int64"] = True
        elif op == 22 and w[i + 2] == 16:
            st["f16"] = True
        elif op == 245:
            st["phis"] += 1
        elif op == 246:
            st["loops"] += 1
        elif op in (224, 225):
            st["barriers"] += 1
        elif op == 5380:
            st["demote"] += 1
        elif op == 252:
            st["kill"] += 1
        elif op == 4416:
            st["terminate"] += 1
        elif op in (4457, 4458, 4459):
            st["coopmat"] += 1
        elif 305 <= op <= 320:
            st["sparse"] += 1
        elif op == 120:
            st["convutoptr"] += 1
        elif op in (5364, 5365):
            st["interlock"] += 1
        elif op == 71:
            target, deco = w[i + 1], w[i + 2]
            if deco == BUILTIN and w[i + 3] in SUBGROUP_BUILTINS:
                st["sg_builtins"].append(SUBGROUP_BUILTINS[w[i + 3]])
            elif deco == 30:   # Location
                locs[target] = w[i + 3]
        elif op == 59:
            storage[w[i + 2]] = w[i + 3]   # result id -> storage class (1 Input, 3 Output)
        i += wc
    for vid, loc in locs.items():
        sc = storage.get(vid)
        if sc == 1:
            st["inputs"] += 1
            st["max_location_in"] = max(st["max_location_in"], loc)
        elif sc == 3:
            st["outputs"] += 1
            st["max_location_out"] = max(st["max_location_out"], loc)
    return st


def census(binpath, outpath):
    stamp, recs = read_idx(binpath[:-4] + ".idx")
    # (the later record of a key is the one kept: keep each key's last)
    last = {}
    for r in recs:
        last[r["key"]] = r
    keep = sorted(last.values(), key=lambda r: r["at"])
    t0 = time.time()
    out = []
    with open(binpath, "rb") as f:
        for n, r in enumerate(keep):
            f.seek(r["at"])
            payload = f.read(r["size"])
            try:
                rec = parse_record(payload)
            except Exception as e:   # (a record this reader does not follow)
                out.append({"i": r["i"], "kind": r["kind"], "size": r["size"], "error": str(e)})
                continue
            out.append({"i": r["i"], "kind": r["kind"], "size": r["size"], "flags": rec["flags"],
                        "workgroup": rec["workgroup"], "shared": rec["shared"],
                        "stages": [dict(spirv_stats(s["spirv"]), vk=s["vk"], nvn=s["nvn"]) for s in rec["stages"]]})
            if n % 2000 == 0:
                print("census %d/%d %.0fs" % (n, len(keep), time.time() - t0), flush=True)
    with open(outpath, "w") as f:
        json.dump({"records": len(recs), "keys": len(keep), "programs": out}, f)
    print("census done: %d records, %d keys, %.0fs" % (len(recs), len(keep), time.time() - t0))


def extract(binpath, censuspath, outdir, n_total=100, seed=17):
    with open(censuspath) as f:
        c = json.load(f)
    progs = [p for p in c["programs"] if "error" not in p and p["stages"] and all(not s.get("bad") for s in p["stages"])]
    def kind(p):
        f = p["flags"]
        if f & 1: return "compute"
        if f & 4: return "fallback"
        if f & 2: return "mesh"
        return "graphics"
    groups = {}
    for p in progs:
        groups.setdefault(kind(p), []).append(p)
    rnd = random.Random(seed)
    # a stratified sample: each kind in proportion (at least 10 of each that exists), plus the heaviest of each kind
    want = {"graphics": 50, "compute": 25, "mesh": 15, "fallback": 0}
    chosen = []
    for k, lst in groups.items():
        m = want.get(k, 0)
        if not m:
            continue
        lst_sorted = sorted(lst, key=lambda p: -sum(s["words"] for s in p["stages"]))
        heavy = lst_sorted[:max(2, m // 5)]
        rest = [p for p in lst if p not in heavy]
        chosen += [(k, p, "heavy") for p in heavy]
        chosen += [(k, p, "random") for p in rnd.sample(rest, min(len(rest), m - len(heavy)))]
    os.makedirs(outdir, exist_ok=True)
    stamp, recs = read_idx(binpath[:-4] + ".idx")
    by_i = {r["i"]: r for r in recs}
    manifest = []
    with open(binpath, "rb") as f:
        for j, (k, p, why) in enumerate(chosen):
            r = by_i[p["i"]]
            f.seek(r["at"])
            rec = parse_record(f.read(r["size"]))
            stages = []
            for s in rec["stages"]:
                name = "p%03d_%s.spv" % (j, s["vk"])
                with open(os.path.join(outdir, name), "wb") as o:
                    o.write(s["spirv"])
                stages.append({"stage": s["vk"], "file": name, "words": len(s["spirv"]) // 4})
            manifest.append({"id": "p%03d" % j, "kind": k, "why": why, "workgroup": rec["workgroup"], "stages": stages})
    with open(os.path.join(outdir, "manifest.json"), "w") as o:
        json.dump(manifest, o, indent=1)
    with open(os.path.join(outdir, "list.tsv"), "w") as o:   # (for the C++ harness: program, kind, why, stage, file)
        for m in manifest:
            for s in m["stages"]:
                o.write("%s\t%s\t%s\t%s\t%s\n" % (m["id"], m["kind"], m["why"], s["stage"], s["file"]))
    print("extracted %d programs to %s" % (len(manifest), outdir))


if __name__ == "__main__":
    if sys.argv[1] == "census":
        census(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "extract":
        extract(sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]) if len(sys.argv) > 5 else 100)
