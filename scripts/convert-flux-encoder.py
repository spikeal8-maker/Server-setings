#!/usr/bin/env python3
"""Wait for verified source weight publication, then run the reviewed CPU-only FP8 conversion."""
import json
from pathlib import Path
import runpy
import time

root = Path("/models")
config = Path("/config")
profile = json.loads((config / "flux-model-profile.json").read_text())
deadline = time.monotonic() + 1200
while True:
    ready = True
    for m in profile["models"]:
        p = root / m["dir"] / m["file"]
        if not p.is_file() or p.is_symlink() or p.stat().st_size != m["size"]:
            ready = False
            break
    if ready:
        break
    if time.monotonic() >= deadline:
        raise RuntimeError("FLUX source download not completed within gate")
    print("WAITING_FOR_VERIFIED_SOURCE_WEIGHTS", flush=True)
    time.sleep(15)
print("SOURCE_FILES_PRESENT; verify hashes before FP8 conversion", flush=True)
runpy.run_path(str(config / "prepare-flux-models.py"), run_name="__main__")
