"""Hearing on an NVIDIA graphics card, where it takes well under a second instead of several.

    uv run python -m core.voice.gpu      downloads the one library that is missing (500 MB)

Whisper needs two of NVIDIA's libraries. cuBLAS comes with Ollama, which is here already;
cuDNN is fetched by the command above into Mikey's home folder, not the project's
environment, which `uv sync` empties. Without either, the processor does the hearing.
"""

from __future__ import annotations

import hashlib
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

from core.config import CONFIG

HERE = CONFIG.home / "cudnn"
WHEEL = (
    "https://files.pythonhosted.org/packages/07/1d/3c7055e1d189f55ed25183f50e1d82f477024289f925df22ac89c0f4d387/"
    "nvidia_cudnn_cu12-9.6.0.74-py3-none-win_amd64.whl"
)
SHA256 = "6a6466301b5ab1f0d8e62b14cdd02a714158f32f70ee99892218bec661e76595"


def ready() -> bool:
    """Whether the graphics card can be used, with the libraries put where they are found."""
    if sys.platform != "win32":
        return False
    cublas = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/lib/ollama/cuda_v12"
    if not (HERE / "cudnn_ops64_9.dll").exists() or not (cublas / "cublas64_12.dll").exists():
        return False
    for folder in (HERE, cublas):
        os.add_dll_directory(str(folder))
        if str(folder) not in os.environ["PATH"]:
            os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ['PATH']}"
    try:
        import ctranslate2

        return bool(ctranslate2.get_cuda_device_count())
    except (ImportError, OSError):
        return False


def fetch() -> None:
    HERE.mkdir(parents=True, exist_ok=True)
    part = HERE / "cudnn.part"
    print("downloading NVIDIA cuDNN (500 MB) ...", flush=True)
    said = hashlib.sha256()
    with urllib.request.urlopen(WHEEL, timeout=60) as there, open(part, "wb") as here:
        while some := there.read(2**20):
            said.update(some)
            here.write(some)
    if said.hexdigest() != SHA256:
        part.unlink()
        raise SystemExit("that is not the file it should be; nothing was installed")
    with zipfile.ZipFile(part) as z:
        for name in z.namelist():
            if name.endswith(".dll"):
                (HERE / Path(name).name).write_bytes(z.read(name))
    part.unlink()


if __name__ == "__main__":
    fetch()
    print("the graphics card will do the hearing" if ready() else "installed, but the graphics card cannot be used")
