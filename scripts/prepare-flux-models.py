#!/usr/bin/env python3
"""1Panel one-shot FLUX preparation, using the existing verified downloader and ASA conversion.
No GPU access, no existing model overwrite, no ComfyUI restart or queue mutation.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import stat

ROOT=Path("/models")
CONFIG=Path("/config")
def sha256(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(8*1024*1024),b""):h.update(b)
    return h.hexdigest()
def need(ok,message):
    if not ok: raise RuntimeError(message)
def main():
    profile=json.loads((CONFIG/"flux-model-profile.json").read_text())
    spec=importlib.util.spec_from_file_location("downloader",CONFIG/"download-ai-models.py")
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    for m in profile["models"]:
        directory=ROOT/m["dir"]
        need(directory.resolve().is_relative_to(ROOT.resolve()),"directory outside model root")
        mod.download(m,directory)
    source=ROOT/"flux-source/qwen_3_4b.safetensors"
    dest=ROOT/profile["encoder_expected"]["path"]
    derived=ROOT/"flux-source/derived/qwen_3_4b.safetensors"
    for path in (dest.parent,derived.parent):
        path.mkdir(parents=True,exist_ok=True)
        need(not path.is_symlink(),"unexpected directory symlink")
    if dest.exists() or dest.is_symlink():
        need(dest.is_file() and not dest.is_symlink(),"unexpected encoder target")
        digest=sha256(dest)
        need(digest==profile["encoder_expected"]["sha256"],"existing encoder differs; refusing overwrite")
        print("EXISTING_EXACT_FP8_ENCODER_VERIFIED",digest,flush=True)
        return
    if not derived.exists():
        p=subprocess.run([sys.executable,str(CONFIG/"prepare-fp8-encoder.py"),"--source",str(source),"--output",str(derived)],check=True,text=True,capture_output=True)
        result=json.loads(p.stdout.strip().splitlines()[-1])
        need(result["tensors"]==profile["encoder_expected"]["tensors"] and not result["clippedTensors"] and result["sourceUnchanged"],"conversion receipt mismatch")
        (derived.parent/"conversion-receipt.json").write_text(json.dumps(result,indent=2)+"\n")
    else:
        result=json.loads((derived.parent/"conversion-receipt.json").read_text())
    digest=sha256(derived)
    need(derived.is_file() and not derived.is_symlink() and digest==result["sha256"] and derived.stat().st_size==result["bytes"],"derived file receipt mismatch")
    from safetensors import safe_open
    with safe_open(str(derived),framework="pt",device="cpu") as f:
        need(len(f.keys())==profile["encoder_expected"]["tensors"],"tensor count mismatch")
        from collections import Counter
        types=Counter(str(f.get_slice(k).get_dtype()) for k in f.keys())
    os.link(derived,dest)
    print("FP8_ENCODER_READY",json.dumps({"bytes":dest.stat().st_size,"sha256":digest,"exact_historical_hash":digest==profile["encoder_expected"]["sha256"],"tensor_dtypes":dict(types),"conversion":result}),flush=True)
    print("FLUX_WEIGHTS_READY_FOR_NEW_LINUX_ACCEPTANCE",flush=True)
if __name__=="__main__":main()
