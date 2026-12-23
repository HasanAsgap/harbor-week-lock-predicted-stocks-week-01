"""Sandbox entrypoint: copy PREDICTED.json to /output (nothing else scored)."""
import shutil
from pathlib import Path
src = Path("/bot/PREDICTED.json")
if not src.exists():
    src = Path(__file__).parent / "PREDICTED.json"
out = Path("/output"); out.mkdir(parents=True, exist_ok=True)
shutil.copyfile(src, out / "PREDICTED.json")
