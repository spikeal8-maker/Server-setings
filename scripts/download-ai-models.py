#!/usr/bin/env python3
"""Download only the three pinned public AI weights; preserve verified files.
Run as the asa-ai-models one-shot Compose job managed by 1Panel.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import urllib.request

PROFILE = Path("/config/ai-server-1panel.json")
ROOT = Path("/models")

class HTTPSOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise RuntimeError("non-HTTPS model redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()

def verified(path, spec):
    return path.is_file() and not path.is_symlink() and (not spec.get("size") or path.stat().st_size == spec["size"]) and sha256(path) == spec["sha256"]

def download(spec, directory):
    assert re.fullmatch(r"[a-f0-9]{64}", spec["sha256"])
    assert re.fullmatch(r"[A-Za-z0-9_.-]+", spec["file"])
    assert spec["source"].startswith("https://")
    target = directory / spec["file"]
    part = directory / (spec["file"] + ".part")
    directory.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or part.is_symlink():
        raise RuntimeError("unexpected symlink")
    if target.exists():
        if not verified(target, spec):
            raise RuntimeError("existing file fails hash; refusing overwrite: " + target.name)
        print("EXISTING_VERIFIED", target.name, flush=True)
        return
    offset = part.stat().st_size if part.exists() else 0
    if spec.get("size") and offset > spec["size"]:
        raise RuntimeError("partial file too large")
    if spec.get("size") and offset == spec["size"]:
        if verified(part, spec):
            os.link(part, target)
            part.unlink()
            print("VERIFIED", target.name, flush=True)
            return
        raise RuntimeError("complete partial hash mismatch")
    headers = {"User-Agent": "ASA-AI-models/1", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    opener = urllib.request.build_opener(HTTPSOnly())
    req = urllib.request.Request(spec["source"], headers=headers)
    print("DOWNLOAD", target.name, "resume_bytes", offset, flush=True)
    with opener.open(req, timeout=120) as response:
        if offset and response.status != 206:
            raise RuntimeError("server does not support requested resume; partial retained")
        if offset and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
            raise RuntimeError("bad resume range")
        length = response.headers.get("Content-Length")
        if length and shutil.disk_usage(directory).free < int(length) + 2 * 1024**3:
            raise RuntimeError("not enough disk space")
        fd = os.open(part, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "ab") as out:
            next_report = offset + 512 * 1024**2
            while chunk := response.read(8 * 1024**2):
                out.write(chunk)
                offset += len(chunk)
                if offset >= next_report:
                    print("BYTES", target.name, offset, flush=True)
                    next_report = offset + 512 * 1024**2
            out.flush()
            os.fsync(out.fileno())
    if not verified(part, spec):
        raise RuntimeError("download failed expected SHA256; partial retained: " + target.name)
    if target.suffix == ".gguf":
        with part.open("rb") as file:
            if file.read(4) != b"GGUF":
                raise RuntimeError("GGUF signature invalid")
    os.link(part, target)
    part.unlink()
    print("VERIFIED", target.name, flush=True)

if __name__ == "__main__":
    profile = json.loads(PROFILE.read_text())
    for spec, directory in [
        (profile["llama"]["model"], ROOT / "llm"),
        (profile["llama"]["projector"], ROOT / "llm"),
        (profile["comfyui"]["model"], ROOT / "comfyui" / "checkpoints"),
    ]:
        download(spec, directory)
    print("ALL_MODEL_FILES_VERIFIED", flush=True)
