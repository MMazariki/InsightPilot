"""The Images page's link to the local image service (imagegen/server.py).

The service runs in its own Python 3.12 environment, ``.venv-imagegen``
(PyTorch has no build for the app's Python yet), on 127.0.0.1:8610. The
InsightPilot server starts it; ``start()`` starts it from the page too.
"""

import io
import os
import subprocess
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = ROOT / ".venv-imagegen" / "Scripts" / "python.exe"
LOG = ROOT / "logs" / "imagegen.log"


class ImageServiceError(RuntimeError):
    """The service is not running, refused the request or failed; the
    message is shown on the page."""


def installed():
    return VENV_PYTHON.exists()


def status(base_url, timeout=3):
    """The service's status dict, or None when it does not answer."""

    try:
        response = requests.get(f"{base_url.rstrip('/')}/status", timeout=timeout)
        return response.json() if response.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def start(base_url):
    """Start the service in the background (no window). Returns False when
    it is not installed."""

    if not installed():
        return False
    port = base_url.rstrip("/").rsplit(":", 1)[-1]
    env = {**os.environ, "HF_HOME": str(ROOT / "models" / "huggingface"),
           "IMAGEGEN_PORT": port if port.isdigit() else "8610",
           "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONPATH", None)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(LOG, "a", encoding="utf-8")
    subprocess.Popen([str(VENV_PYTHON), "-m", "imagegen.server"], cwd=str(ROOT), env=env,
                     stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return True


def free_ollama(ollama_url, timeout=5):
    """Ask Ollama to unload the models it holds, so the image model fits on
    the GPU. Returns the names unloaded (best effort, never raises)."""

    base = ollama_url.rstrip("/")
    try:
        loaded = requests.get(f"{base}/api/ps", timeout=timeout).json().get("models") or []
    except (requests.RequestException, ValueError):
        return []
    freed = []
    for model in loaded:
        name = model.get("name") or model.get("model")
        try:
            requests.post(f"{base}/api/generate", json={"model": name, "keep_alive": 0},
                          timeout=timeout)
            freed.append(name)
        except requests.RequestException:
            pass
    return freed


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _post(base_url, path, files, form, timeout):
    try:
        response = requests.post(f"{base_url.rstrip('/')}{path}", files=files, data=form,
                                 timeout=(5, timeout))
    except requests.ConnectionError:
        raise ImageServiceError("The image service is not running.") from None
    except requests.Timeout:
        raise ImageServiceError(f"No result after {timeout} s. The first run downloads "
                                "the model (several GB); try again when it is done.") from None
    if response.status_code != 200:
        try:
            detail = response.json().get("detail") or response.text
        except ValueError:
            detail = response.text
        raise ImageServiceError(str(detail)[:500])
    info = {k.lower()[len("x-imagegen-"):].replace("-", "_"): v
            for k, v in response.headers.items() if k.lower().startswith("x-imagegen-")}
    return Image.open(io.BytesIO(response.content)).convert("RGB"), info


def describe(config, image, mask, prompt, seed=None, quality=None, negative=None):
    """Change the masked area as described. Returns ``(image, info)``.
    ``quality`` "best" uses the larger model (``best_*`` settings)."""

    best = (quality or config["quality"]) == "best"
    form = {"prompt": prompt,
            "negative_prompt": config["negative_prompt"] if negative is None else negative,
            "model": config["best_model"] if best else config["describe_model"],
            "steps": config["best_steps"] if best else config["steps"],
            "guidance": config["guidance"], "strength": config["strength"],
            "seed": "" if seed is None else str(seed),
            "max_side": config["best_max_side"] if best else config["max_side"],
            "padding": config["padding"], "feather": config["feather"]}
    files = {"image": ("image.png", _png(image), "image/png"),
             "mask": ("mask.png", _png(mask), "image/png")}
    return _post(config["service_url"], "/describe", files, form, config["timeout"])


def reference(config, image, mask, example, seed=None):
    """Fill the masked area with something like ``example``."""

    form = {"model": config["reference_model"], "steps": config["reference_steps"],
            "guidance": config["reference_guidance"],
            "seed": "" if seed is None else str(seed),
            "max_side": config["reference_max_side"], "padding": config["padding"],
            "feather": config["feather"]}
    files = {"image": ("image.png", _png(image), "image/png"),
             "mask": ("mask.png", _png(mask), "image/png"),
             "reference": ("reference.png", _png(example), "image/png")}
    return _post(config["service_url"], "/reference", files, form, config["timeout"])
