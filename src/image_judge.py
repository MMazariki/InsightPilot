"""The checker in the Images page's maker-checker loop.

A local vision model in Ollama (default ``qwen3.5:4b``) looks at the edited
area and answers whether the request was carried out and whether it looks
like part of the same photo. The page redoes the edit until an attempt
passes (``passed``) or the attempts run out, and keeps the best one.

Measured on 8 attempts with a known outcome (2026-11-27): the judge said
"not done" for both attempts without the requested object, "done" for all
six with it, and scored the two with a visible halo lower (7 vs 9). About
3.5 s per check once the model is loaded.
"""

import base64
import io
import json
import time

import requests
from PIL import Image

from imagegen import regions

PROMPT = """You check an edited photo. In the shown area the user asked for: {request}
{reference_note}Look at the picture and answer in JSON only:
{{"done": true/false (is the requested thing clearly there?), "realistic": 1-10 (does it look like part of the same photo: light, edges, scale, no halo or frame?), "score": 1-10 (overall), "problems": "short list, or empty"}}"""

REFERENCE_NOTE = ("The second picture is the reference: the area should now show "
                  "something like it.\n")

# Words in the checker's complaints that a negative prompt can act on.
ARTEFACT_WORDS = ("halo", "frame", "border", "edge", "circle", "outline", "seam", "vignette")
ARTEFACT_NEGATIVE = "halo, frame, border, outline, circle, vignette, visible seam"


class JudgeError(RuntimeError):
    """The checker could not give a verdict (the edit itself is still kept)."""


def _b64(image, max_side=640):
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def view(result, mask):
    """The part of the result the checker sees: the edited area with some
    surroundings (the whole picture when the mask covers most of it)."""

    if regions.coverage(mask) > 0.5:
        return result
    left, top, right, bottom = mask.getbbox()
    margin = max(48, (right - left) // 3, (bottom - top) // 3)
    return result.crop(regions.mask_box(mask, padding=margin) or (0, 0, *result.size))


def _number(value, default=0):
    try:
        return max(0, min(10, int(round(float(value)))))
    except (TypeError, ValueError):
        return default


def judge(config, result, mask, request, reference=None):
    """The verdict on one attempt: ``{"done", "realistic", "score",
    "problems", "seconds"}``. Raises ``JudgeError``."""

    images = [_b64(view(result, mask))]
    if reference is not None:
        images.append(_b64(reference, 384))
    payload = {
        "model": config["checker_model"], "stream": False, "think": False,
        "format": "json", "options": {"temperature": 0},
        # Unload straight after: the image model needs the GPU next.
        "keep_alive": 0,
        "messages": [{"role": "user", "images": images, "content": PROMPT.format(
            request=request, reference_note=REFERENCE_NOTE if reference is not None else "")}]}
    started = time.time()
    try:
        response = requests.post(f"{config['ollama_url'].rstrip('/')}/api/chat", json=payload,
                                 timeout=config["checker_timeout"])
        response.raise_for_status()
        answer = json.loads(response.json()["message"]["content"])
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        raise JudgeError(f"The checker ({config['checker_model']}) did not answer: "
                         f"{type(exc).__name__}") from None
    problems = answer.get("problems") or ""
    if isinstance(problems, list):
        problems = "; ".join(str(p) for p in problems)
    return {"done": answer.get("done") is True or str(answer.get("done")).lower() == "true",
            "realistic": _number(answer.get("realistic")),
            "score": _number(answer.get("score")),
            "problems": str(problems).strip(),
            "seconds": round(time.time() - started, 1)}


def passed(verdict, pass_score):
    return bool(verdict and verdict["done"] and verdict["score"] >= pass_score)


def rank(verdict):
    """Sort key: carried out first, then overall score, then realism."""

    if not verdict:
        return (0, 0, 0)
    return (1 if verdict["done"] else 0, verdict["score"], verdict["realistic"])


def next_negative(negative, verdict):
    """The negative prompt for the next attempt: adds artefact words when the
    checker complained about halos, frames or edges."""

    problems = (verdict or {}).get("problems", "").lower()
    if any(word in problems for word in ARTEFACT_WORDS) and ARTEFACT_NEGATIVE not in negative:
        return ", ".join(part for part in (negative, ARTEFACT_NEGATIVE) if part)
    return negative
