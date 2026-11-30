import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("download", "/config/download-ai-models.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
profile = json.loads(Path("/config/flux-model-profile.json").read_text())
root = Path("/models")
for model in profile["models"]:
    directory = root / model["dir"]
    if not directory.resolve().is_relative_to(root.resolve()):
        raise RuntimeError("model path outside storage")
    module.download(model, directory)
print("FLUX_PUBLIC_SOURCE_WEIGHTS_VERIFIED", flush=True)
