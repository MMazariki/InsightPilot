"""The local image service: edits the masked part of a picture with a local
diffusion model on this PC's GPU. Used by the Images page (src/images_page.py).

Runs in its own Python 3.12 environment (.venv-imagegen, made by
scripts\\setup_imagegen.ps1) and is started by scripts\\InsightPilot-Server.ps1:

    .venv-imagegen\\Scripts\\python.exe -m imagegen.server [--port 8610]
    .venv-imagegen\\Scripts\\python.exe -m imagegen.server --download   (fetch the models)

Two kinds of edit, both only inside the mask (white = change):

* ``POST /describe``  the change is described in words (an inpainting model);
* ``POST /reference`` the masked area becomes something like a second
  picture (Paint by Example).

Models come from Hugging Face on first use and stay in models\\huggingface.
One model is in memory at a time; it is released after some idle minutes so
Ollama can have the GPU back. Listens on 127.0.0.1 only.
"""

import argparse
import io
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("HF_HOME", str(ROOT / "models" / "huggingface"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

from PIL import Image  # noqa: E402

from imagegen import regions  # noqa: E402

DESCRIBE_MODEL = "Lykon/dreamshaper-8-inpainting"
REFERENCE_MODEL = "Fantasy-Studio/Paint-by-Example"
IDLE_MINUTES = float(os.environ.get("IMAGEGEN_IDLE_MINUTES", "10"))

_lock = threading.Lock()
_state = {"name": None, "pipe": None, "used": 0.0, "busy": False, "last_error": ""}


# --------------------------------------------------------------- models

def _torch():
    import torch

    return torch


def device():
    torch = _torch()
    return "cuda" if torch.cuda.is_available() else "cpu"


def _load(kind, model_id):
    """The pipeline for ``kind`` ("describe"/"reference"), loading it (and
    releasing any other) when needed. Call with ``_lock`` held."""

    name = f"{kind}:{model_id}"
    if _state["name"] == name:
        return _state["pipe"]
    _unload()
    pipe = _from_pretrained(kind, model_id)
    if needs_offload(pipe):
        # SDXL (about 7 GB in half precision) does not fit a 6 GB GPU: each
        # part moves to the GPU only while it runs. Slower, same result.
        pipe.enable_model_cpu_offload()
        pipe.vae.enable_tiling()
    else:
        pipe = pipe.to(device())
        if device() == "cuda":
            pipe.enable_attention_slicing()
    pipe.set_progress_bar_config(disable=True)
    _state.update(name=name, pipe=pipe)
    return pipe


def needs_offload(pipe):
    """True for an SDXL-class pipeline on a GPU with less than 10 GB."""

    if device() != "cuda" or "XL" not in type(pipe).__name__:
        return False
    return _torch().cuda.get_device_properties(0).total_memory < 10 * 2**30


def _from_pretrained(kind, model_id):
    """The pipeline in memory (downloaded on first use: only the files it
    needs, the half-precision copy where the model has one)."""

    torch = _torch()
    half = device() == "cuda"
    dtype = torch.float16 if half else torch.float32
    if kind == "describe":
        from diffusers import AutoPipelineForInpainting

        try:
            return AutoPipelineForInpainting.from_pretrained(
                model_id, torch_dtype=dtype, variant="fp16" if half else None)
        except (OSError, ValueError):
            return AutoPipelineForInpainting.from_pretrained(model_id, torch_dtype=dtype)
    return _paint_by_example(model_id, dtype)


# The parts of a Paint by Example model the pipeline uses (the repository
# also holds a 5 GB original checkpoint, model.ckpt, which is not needed).
PBE_FILES = ["model_index.json", "scheduler/*", "feature_extractor/*", "image_encoder/*",
             "unet/*", "vae/*"]


def _paint_by_example(model_id, dtype):
    """Paint by Example, assembled from its parts. Recent diffusers moved the
    pipeline to pipelines/deprecated, and the model's model_index.json still
    names the old module, so ``from_pretrained`` on the whole repository
    refuses it."""

    import json

    import diffusers
    from diffusers import AutoencoderKL, PaintByExamplePipeline, UNet2DConditionModel
    from huggingface_hub import snapshot_download
    from transformers import CLIPImageProcessor

    try:
        from diffusers.pipelines.deprecated.paint_by_example import PaintByExampleImageEncoder
    except ImportError:
        from diffusers.pipelines.paint_by_example import PaintByExampleImageEncoder

    folder = Path(snapshot_download(model_id, allow_patterns=PBE_FILES))
    scheduler_name = json.loads((folder / "scheduler" / "scheduler_config.json")
                                .read_text(encoding="utf-8"))["_class_name"]
    scheduler = getattr(diffusers, scheduler_name).from_pretrained(folder, subfolder="scheduler")
    return PaintByExamplePipeline(
        vae=AutoencoderKL.from_pretrained(folder, subfolder="vae", torch_dtype=dtype),
        image_encoder=PaintByExampleImageEncoder.from_pretrained(
            folder, subfolder="image_encoder", torch_dtype=dtype),
        unet=UNet2DConditionModel.from_pretrained(folder, subfolder="unet", torch_dtype=dtype),
        scheduler=scheduler,
        safety_checker=None,     # the model ships none
        feature_extractor=CLIPImageProcessor.from_pretrained(folder, subfolder="feature_extractor"),
        requires_safety_checker=False)


def _unload():
    if _state["pipe"] is None:
        return
    _state.update(name=None, pipe=None)
    import gc

    gc.collect()
    torch = _torch()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _idle_watch():
    while True:
        time.sleep(30)
        with _lock:
            if (_state["pipe"] is not None and not _state["busy"]
                    and time.time() - _state["used"] > IDLE_MINUTES * 60):
                _unload()


def downloaded(model_id):
    """True when the model's files are already in the local cache."""

    folder = Path(os.environ["HF_HOME"]) / "hub" / ("models--" + model_id.replace("/", "--"))
    return (folder / "snapshots").is_dir() and any((folder / "snapshots").iterdir())


# ---------------------------------------------------------------- edits

def _prepare(image, mask, max_side, padding, feather):
    """Crop around the mask (the whole picture when the mask covers most of
    it) and scale the crop to the model's working size. The model gets a
    slightly wider mask than the blend uses (``regions.model_mask``)."""

    wide = regions.model_mask(mask, feather)
    full = regions.coverage(wide) > 0.6
    box = (0, 0, *image.size) if full else regions.mask_box(wide, padding=padding)
    size = regions.work_size((box[2] - box[0], box[3] - box[1]), max_side)
    crop = image.crop(box).resize(size, Image.Resampling.LANCZOS)
    crop_mask = wide.crop(box).resize(size, Image.Resampling.NEAREST)
    return box, size, crop, crop_mask


def _generator(seed):
    torch = _torch()
    seed = int(seed) if seed not in (None, "", -1, "-1") else int(time.time() * 1000) % 2**31
    return seed, torch.Generator(device=device()).manual_seed(seed)


def edit(kind, image, mask, *, prompt="", negative_prompt="", reference=None,
         model_id=None, steps=30, guidance=7.5, strength=1.0, seed=None,
         max_side=640, padding=48, feather=8):
    """Run one edit; returns ``(result_image, info)``."""

    image = image.convert("RGB")
    mask = regions.clean_mask(mask, image.size)
    if mask.getbbox() is None:
        raise ValueError("The mask is empty: paint the area to change first.")
    model_id = model_id or (DESCRIBE_MODEL if kind == "describe" else REFERENCE_MODEL)
    box, size, crop, crop_mask = _prepare(image, mask, max_side, padding, feather)
    started = time.time()
    with _lock:
        _state["busy"] = True
        try:
            load_started = time.time()
            pipe = _load(kind, model_id)
            load_seconds = time.time() - load_started
            seed, generator = _generator(seed)
            common = dict(image=crop, mask_image=crop_mask, width=size[0], height=size[1],
                          num_inference_steps=int(steps), guidance_scale=float(guidance),
                          generator=generator)
            if kind == "describe":
                output = pipe(prompt=prompt, negative_prompt=negative_prompt or None,
                              strength=float(strength), **common)
            else:
                output = pipe(example_image=reference.convert("RGB"), **common)
        finally:
            _state["busy"] = False
            _state["used"] = time.time()
    generated = output.images[0]
    flagged = bool(getattr(output, "nsfw_content_detected", None)
                   and any(output.nsfw_content_detected))
    result = regions.blend_back(image, generated, mask, box, feather)
    info = {"seed": seed, "seconds": round(time.time() - started, 1),
            "load_seconds": round(load_seconds, 1), "model": model_id,
            "work_size": list(size), "box": list(box), "flagged": flagged,
            "device": device()}
    return result, info


# ------------------------------------------------------------------ web

def create_app():
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.responses import JSONResponse, Response

    app = FastAPI(title="InsightPilot image service")

    def _image(upload):
        try:
            return Image.open(io.BytesIO(upload.file.read()))
        except Exception:
            raise HTTPException(400, f"{upload.filename or 'The file'} is not an image.")

    def _reply(result, info):
        buffer = io.BytesIO()
        result.save(buffer, format="PNG")
        headers = {f"X-Imagegen-{k.replace('_', '-')}": str(v) for k, v in info.items()}
        return Response(buffer.getvalue(), media_type="image/png", headers=headers)

    def _run(kind, **kwargs):
        try:
            return _reply(*edit(kind, **kwargs))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            _state["last_error"] = f"{type(exc).__name__}: {exc}"
            message = str(exc)
            if "out of memory" in message.lower():
                with _lock:
                    _unload()
                message = ("The GPU ran out of memory. Free it (close other GPU "
                           "programs, or let Ollama unload its models) or lower the "
                           "working size in Admin -> Images, then try again.")
            raise HTTPException(500, message)

    @app.get("/status")
    def status():
        torch = _torch()
        gpu = torch.cuda.get_device_name(0) if torch.cuda.is_available() else ""
        free = total = 0
        if gpu:
            free, total = torch.cuda.mem_get_info()
        return {"device": device(), "gpu": gpu,
                "gpu_free_mb": free // 2**20, "gpu_total_mb": total // 2**20,
                "loaded": _state["name"], "busy": _state["busy"],
                "last_error": _state["last_error"],
                "downloaded": {DESCRIBE_MODEL: downloaded(DESCRIBE_MODEL),
                               REFERENCE_MODEL: downloaded(REFERENCE_MODEL)}}

    @app.post("/describe")
    def describe(image: UploadFile = File(...), mask: UploadFile = File(...),
                 prompt: str = Form(...), negative_prompt: str = Form(""),
                 model: str = Form(""), steps: int = Form(30), guidance: float = Form(7.5),
                 strength: float = Form(1.0), seed: str = Form(""),
                 max_side: int = Form(640), padding: int = Form(48), feather: int = Form(8)):
        if not prompt.strip():
            raise HTTPException(400, "Describe the change first.")
        return _run("describe", image=_image(image), mask=_image(mask), prompt=prompt,
                    negative_prompt=negative_prompt, model_id=model or None, steps=steps,
                    guidance=guidance, strength=strength, seed=seed or None,
                    max_side=max_side, padding=padding, feather=feather)

    @app.post("/reference")
    def reference(image: UploadFile = File(...), mask: UploadFile = File(...),
                  reference: UploadFile = File(...), model: str = Form(""),
                  steps: int = Form(40), guidance: float = Form(5.0), seed: str = Form(""),
                  max_side: int = Form(512), padding: int = Form(48), feather: int = Form(8)):
        return _run("reference", image=_image(image), mask=_image(mask),
                    reference=_image(reference), model_id=model or None, steps=steps,
                    guidance=guidance, seed=seed or None, max_side=max_side,
                    padding=padding, feather=feather)

    @app.post("/unload")
    def unload():
        with _lock:
            _unload()
        return JSONResponse({"loaded": None})

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=int(os.environ.get("IMAGEGEN_PORT", 8610)))
    parser.add_argument("--download", action="store_true",
                        help="download both default models, then exit")
    args = parser.parse_args()
    if args.download:
        # Loading fetches only the files the pipeline uses (the fp16 copy
        # where one exists), not every file in the repository.
        for kind, model_id in (("describe", DESCRIBE_MODEL), ("reference", REFERENCE_MODEL)):
            print("Downloading", model_id, flush=True)
            _from_pretrained(kind, model_id)   # into memory only, not the GPU
            import gc

            gc.collect()
        print("Done.")
        return
    import uvicorn

    threading.Thread(target=_idle_watch, daemon=True).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
