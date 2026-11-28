"""The recorder's command list proxy (gpu/d3d12/d3d_recorder.cpp ListProxy, RX_D3D12_RECORDER): its methods below
QueryInterface, AddRef and Release, made from the D3D12 headers' interfaces (Microsoft's d3d12.h, where the build finds it: build.py
directx_headers; the C++ part): every method of ID3D12GraphicsCommandList6 and its bases, in their order.

- VALUE: all arguments values (numbers, handles, COM pointers): one packet, the arguments captured;
- HAND: arrays or structs behind pointers: each copied into the packet, the call given the copies;
- every other: the recorder settled first (everything handed to it made), then made on the real list at once (counted in the
  rings line).

The proxy's memo of what its list holds (d3d_recorder.cpp ListMemo, RX_D3D12_MEMOS & 32) starts the methods in MEMO: a call
that sets what the list holds returns at once; the calls after which the list may hold something else make it forget. Every
method made at once forgets it all first: the real list is used past the proxy.

    python -I gpu/d3d12/recorder_proxy.py           the made part, printed
    python -I gpu/d3d12/recorder_proxy.py --write   d3d_recorder.cpp's made part replaced with it
    python -I gpu/d3d12/recorder_proxy.py --check   exit 1 when d3d_recorder.cpp's made part is not what it makes now

Exit 3 when the headers are not on this PC: they come with the build tools, not with the repository.
"""
import importlib.util
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def header():
    """d3d12.h where the build finds it (build.py directx_headers, loaded by its path: python -I leaves this folder off the
    path), or None"""
    spec = importlib.util.spec_from_file_location("d3d12_build", HERE / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    include = build.directx_headers()
    return Path(include) / "directx" / "d3d12.h" if include else None


HEADER = header()
SOURCE = HERE / "d3d_recorder.cpp"
BEGIN = "    // ---- made from the headers (gpu/d3d12/recorder_proxy.py) ----\n"
END = "    // ---- end of the made part ----\n"

CHAIN = ["ID3D12Object", "ID3D12DeviceChild", "ID3D12CommandList", "ID3D12GraphicsCommandList",
         "ID3D12GraphicsCommandList1", "ID3D12GraphicsCommandList2", "ID3D12GraphicsCommandList3",
         "ID3D12GraphicsCommandList4", "ID3D12GraphicsCommandList5", "ID3D12GraphicsCommandList6"]
SAL = re.compile(r"\b_(?:In|Out|Inout|COM_Outptr|Outptr|Ret|Reserved|Field|Pre|Post|Deref|When)[A-Za-z_]*_?"
                 r"(?:\s*\((?:[^()]|\([^()]*\))*\))?")

VALUE = {
    "ClearState", "DrawInstanced", "DrawIndexedInstanced", "Dispatch", "CopyBufferRegion", "CopyResource",
    "ResolveSubresource", "IASetPrimitiveTopology", "OMSetStencilRef", "SetPipelineState", "ExecuteBundle",
    "SetComputeRootSignature", "SetGraphicsRootSignature", "SetComputeRootDescriptorTable",
    "SetGraphicsRootDescriptorTable", "SetComputeRoot32BitConstant", "SetGraphicsRoot32BitConstant",
    "SetComputeRootConstantBufferView", "SetGraphicsRootConstantBufferView", "SetComputeRootShaderResourceView",
    "SetGraphicsRootShaderResourceView", "SetComputeRootUnorderedAccessView", "SetGraphicsRootUnorderedAccessView",
    "BeginQuery", "EndQuery", "ResolveQueryData", "SetPredication", "EndEvent", "ExecuteIndirect", "OMSetDepthBounds",
    "SetViewInstanceMask", "EndRenderPass", "SetPipelineState1", "RSSetShadingRateImage", "DispatchMesh",
}

CONSTANTS = "const uint32_t* c = k.put(static_cast<const uint32_t*>(pSrcData), Num32BitValuesToSet);"
# name -> (the bytes of its arrays, for Pack; the copies; the call's arguments with the copies in place)
HAND = {
    "CopyTextureRegion": ("2 * sizeof(D3D12_TEXTURE_COPY_LOCATION) + sizeof(D3D12_BOX)",
                          ["const auto* d = k.put(pDst, 1);", "const auto* s = k.put(pSrc, 1);",
                           "const auto* b = k.put(pSrcBox, 1);"],
                          "d, DstX, DstY, DstZ, s, b"),
    "RSSetViewports": ("NumViewports * sizeof(D3D12_VIEWPORT)", ["const auto* v = k.put(pViewports, NumViewports);"],
                       "NumViewports, v"),
    "RSSetScissorRects": ("NumRects * sizeof(D3D12_RECT)", ["const auto* r = k.put(pRects, NumRects);"], "NumRects, r"),
    "OMSetBlendFactor": ("4 * sizeof(FLOAT)", ["const FLOAT* f = k.put(BlendFactor, 4);"], "f"),
    "ResourceBarrier": ("NumBarriers * sizeof(D3D12_RESOURCE_BARRIER)", ["const auto* b = k.put(pBarriers, NumBarriers);"],
                        "NumBarriers, b"),
    "SetDescriptorHeaps": ("NumDescriptorHeaps * sizeof(ID3D12DescriptorHeap*)",
                           ["ID3D12DescriptorHeap* const* h = k.put(ppDescriptorHeaps, NumDescriptorHeaps);"],
                           "NumDescriptorHeaps, h"),
    "SetComputeRoot32BitConstants": ("Num32BitValuesToSet * 4u", [CONSTANTS],
                                     "RootParameterIndex, Num32BitValuesToSet, c, DestOffsetIn32BitValues"),
    "SetGraphicsRoot32BitConstants": ("Num32BitValuesToSet * 4u", [CONSTANTS],
                                      "RootParameterIndex, Num32BitValuesToSet, c, DestOffsetIn32BitValues"),
    "IASetIndexBuffer": ("sizeof(D3D12_INDEX_BUFFER_VIEW)", ["const auto* v = k.put(pView, 1);"], "v"),
    "IASetVertexBuffers": ("NumViews * sizeof(D3D12_VERTEX_BUFFER_VIEW)", ["const auto* v = k.put(pViews, NumViews);"],
                           "StartSlot, NumViews, v"),
    "OMSetRenderTargets": ("(NumRenderTargetDescriptors + 1) * sizeof(D3D12_CPU_DESCRIPTOR_HANDLE)",
                           ["const auto* r = k.put(pRenderTargetDescriptors, RTsSingleHandleToDescriptorRange ? "
                            "(NumRenderTargetDescriptors ? 1u : 0u) : NumRenderTargetDescriptors);",
                            "const auto* d = k.put(pDepthStencilDescriptor, 1);"],
                           "NumRenderTargetDescriptors, r, RTsSingleHandleToDescriptorRange, d"),
    "ClearDepthStencilView": ("NumRects * sizeof(D3D12_RECT)", ["const auto* r = k.put(pRects, NumRects);"],
                              "DepthStencilView, ClearFlags, Depth, Stencil, NumRects, r"),
    "ClearRenderTargetView": ("4 * sizeof(FLOAT) + NumRects * sizeof(D3D12_RECT)",
                              ["const FLOAT* c = k.put(ColorRGBA, 4);", "const auto* r = k.put(pRects, NumRects);"],
                              "RenderTargetView, c, NumRects, r"),
    "ClearUnorderedAccessViewUint": ("4 * sizeof(UINT) + NumRects * sizeof(D3D12_RECT)",
                                     ["const UINT* v = k.put(Values, 4);", "const auto* r = k.put(pRects, NumRects);"],
                                     "ViewGPUHandleInCurrentHeap, ViewCPUHandle, pResource, v, NumRects, r"),
    "ClearUnorderedAccessViewFloat": ("4 * sizeof(FLOAT) + NumRects * sizeof(D3D12_RECT)",
                                      ["const FLOAT* v = k.put(Values, 4);", "const auto* r = k.put(pRects, NumRects);"],
                                      "ViewGPUHandleInCurrentHeap, ViewCPUHandle, pResource, v, NumRects, r"),
    "SetMarker": ("Size", ["const uint8_t* d = k.put(static_cast<const uint8_t*>(pData), Size);"], "Metadata, d, Size"),
    "BeginEvent": ("Size", ["const uint8_t* d = k.put(static_cast<const uint8_t*>(pData), Size);"], "Metadata, d, Size"),
    "WriteBufferImmediate": ("Count * (sizeof(D3D12_WRITEBUFFERIMMEDIATE_PARAMETER) + sizeof(D3D12_WRITEBUFFERIMMEDIATE_MODE))",
                             ["const auto* p = k.put(pParams, Count);", "const auto* m = k.put(pModes, Count);"],
                             "Count, p, m"),
    "RSSetShadingRate": ("2 * sizeof(D3D12_SHADING_RATE_COMBINER)", ["const auto* c = k.put(combiners, 2);"],
                         "baseShadingRate, c"),
}


# name -> the memo's line the method starts with (ListMemo)
MEMO = {
    "SetGraphicsRoot32BitConstant": "if (memo.constants(RootParameterIndex, 1, &SrcData, DestOffsetIn32BitValues)) return;",
    "SetGraphicsRoot32BitConstants":
        "if (memo.constants(RootParameterIndex, Num32BitValuesToSet, pSrcData, DestOffsetIn32BitValues)) return;",
    "SetGraphicsRootDescriptorTable": "if (memo.table(RootParameterIndex, BaseDescriptor.ptr)) return;",
    "IASetVertexBuffers": "if (memo.vertex_buffers(StartSlot, NumViews, pViews)) return;",
    "IASetIndexBuffer": "if (memo.index_buffer(pView)) return;",
    "SetGraphicsRootSignature": "memo.forget_roots();",
    "SetDescriptorHeaps": "memo.forget_tables();",
    "ClearState": "memo.forget();",
    "ExecuteBundle": "memo.forget();",
    "ExecuteIndirect": "memo.forget();",
}


def methods(src):
    """[(interface, return type, name, [parameters], [parameter names])] in vtable order"""
    out = []
    for iface in CHAIN:
        m = re.search(r"\n\s*" + re.escape(iface) + r" : public \w+\s*\{\s*public:(.*?)\n\s*\};", src, re.S)
        if not m:
            raise SystemExit("recorder_proxy.py: no C++ interface %s in %s" % (iface, HEADER))
        for f in re.finditer(r"virtual\s+(.*?)\s+STDMETHODCALLTYPE\s+(\w+)\s*\((.*?)\)\s*=\s*0\s*;", m.group(1), re.S):
            clean = [re.sub(r"\s+", " ", SAL.sub(" ", t)).strip() for t in (f.group(1), f.group(3))]
            params = [] if clean[1] in ("void", "") else [p.strip() for p in clean[1].split(",")]
            names = [re.findall(r"\w+", re.sub(r"\[.*?\]", "", p))[-1] for p in params]
            out.append((iface, clean[0], f.group(2), params, names))
    return out


def made():
    out = []
    found = set()
    for _iface, ret, name, params, names in methods(HEADER.read_text(encoding="utf-8", errors="replace")):
        found.add(name)
        sig = "    %s STDMETHODCALLTYPE %s(%s) override {" % (ret, name, ", ".join(params))
        args = ", ".join(names)
        if name in VALUE:
            assert ret == "void", name
            body = ["        ID3D12GraphicsCommandList6* l = real;",
                    "        Pack(0).call([%s] { l->%s(%s); });" % (", ".join(["l"] + names), name, args)]
        elif name in HAND:
            assert ret == "void", name
            size, copies, call_args = HAND[name]
            body = ["        ID3D12GraphicsCommandList6* l = real;", "        Pack k(%s);" % size]
            body += ["        " + c for c in copies]
            captured = sorted({w.strip() for w in call_args.split(",")})
            body.append("        k.call([l, %s] { l->%s(%s); });" % (", ".join(captured), name, call_args))
        else:
            assert name not in MEMO, name
            body = ["        memo.forget();", '        at_once("%s");' % name, "        return real->%s(%s);" % (name, args)]
        if name in MEMO:
            body.insert(0, "        " + MEMO[name])
        out.append("\n".join([sig] + body + ["    }"]) + "\n")
    missing = (VALUE | set(HAND) | set(MEMO)) - found
    if missing:
        raise SystemExit("recorder_proxy.py: not in the interfaces: %s" % sorted(missing))
    return "".join(out)


def main():
    if HEADER is None:
        print("recorder_proxy.py: no D3D12 headers here (Microsoft's DirectX-Headers: LONGSHOT_DIRECTX_HEADERS, or the CPM "
              "packages' directx-headers, RX_CPM or tools/cpm)")
        return 3
    text = made()
    if len(sys.argv) < 2:
        sys.stdout.write(text)
        return 0
    src = SOURCE.read_text(encoding="utf-8")
    if src.count(BEGIN) != 1 or src.count(END) != 1:
        print("recorder_proxy.py: %s has no made part between its markers" % SOURCE)
        return 1
    a = src.index(BEGIN) + len(BEGIN)
    b = src.index(END)
    if sys.argv[1] == "--check":
        if src[a:b] != text:
            print("recorder_proxy.py: d3d_recorder.cpp's made part is not what the headers make now: run with --write")
            return 1
        return 0
    if sys.argv[1] == "--write":
        SOURCE.write_text(src[:a] + text + src[b:], encoding="utf-8", newline="\n")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
