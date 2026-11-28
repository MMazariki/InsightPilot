"""The checker in the Images page's maker-checker loop.

A local vision model in Ollama (default ``qwen3.5:4b``) compares the
original picture with the edited one and answers yes/no questions about
concrete defects: is the requested thing there, did anything else appear
that nobody asked for, is there a halo/ring/outline, is anything distorted;
plus an overall score. An attempt passes only when it is defect-free in a
close-up of the edited area *and* in the whole picture, and the whole-picture
score reaches ``pass_score`` (``passed``). The page redoes the edit until an
attempt passes or the attempts run out, and keeps the best one.

Why yes/no questions: asked for 1-10 scores, the 4B model is lenient (it
passed 4 of 8 attempts with stray objects or halos, 2026-11-28), and told to
be harsh it scores everything 3-4. Its yes/no answers about specific defects
are much more reliable. Measured on 12 graded attempts (4 good, 8 with a
stray disc, ball, rope, second pot or halo): with both looks required and a
whole-picture score of 8, no bad attempt passed (the score-only checker
passed 4 of them) and 1 of the 4 good ones did: strict on purpose, the
loop just tries more. Wording matters for this small model: asking for "at
most 3 short" problems made it reject everything. About 8 s per look.
"""

import base64
import io
import json
import time

import requests
from PIL import Image

from imagegen import regions

PROMPT = """The first image is the ORIGINAL photo, the second is the EDITED photo. {where} the user asked for: {request}
{reference_note}
Compare them and answer each question with true or false, looking carefully:
- done: the requested thing is clearly there.
- extra_objects: something else new appeared that nobody asked for (a disc, ball, sphere, rope, cable, cloth, basket, a second pot or vase, any odd shape).
- halo: there is a white or light glow, ring, circle, frame or visible outline around the new thing or the edited area.
- distorted: the new thing is blurred, smeared, melted or badly formed.
Then give score 1-10 overall (how natural the edit looks).
Answer in JSON only: {{"problems": ["specific defects, or empty"], "done": ..., "extra_objects": ..., "halo": ..., "distorted": ..., "score": ...}}"""

REFERENCE_NOTE = ("The third image is the reference: the edited area should now show "
                  "something like it.")
WHERE = {"close": "In the middle of the edited photo",
         "full": "In one area of the edited photo"}

# The defects asked about; any one fails an attempt.
DEFECTS = ("extra_objects", "halo", "distorted")
DEFECT_LABELS = {"extra_objects": "extra objects", "halo": "halo or outline",
                 "distorted": "distorted"}
# What the next attempt's negative prompt gets after each defect.
NEGATIVES = {"halo": "halo, frame, border, outline, circle, vignette, visible seam",
             "extra_objects": "extra objects, clutter, disc, ball, rope, cable, cloth, "
                              "second pot",
             "distorted": "deformed, melted, smeared, blurry"}
# Words in free-text complaints that also mean a halo.
ARTEFACT_WORDS = ("halo", "frame", "border", "edge", "circle", "ring", "glow", "outline", "seam",
                  "vignette")
ARTEFACT_NEGATIVE = NEGATIVES["halo"]


class JudgeError(RuntimeError):
    """The checker could not give a verdict (the edit itself is still kept)."""


def _b64(image, max_side=640):
    image = image.convert("RGB")
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def view(result, mask):
    """The part of the result the checker sees close up: the edited area with
    some surroundings (the whole picture when the mask covers most of it)."""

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


def _flag(value):
    return value is True or str(value).strip().lower() == "true"


MAX_TOKENS = 400
MAX_PROBLEMS = 400


def _parse(content):
    """The checker's JSON answer as a dict; from a cut-off or broken answer,
    whatever true/false/number fields it did give (None when the verdict
    fields are missing)."""

    try:
        answer = json.loads(content)
        if isinstance(answer, dict):
            return answer
    except (TypeError, ValueError):
        pass
    import re

    found = {}
    for name in ("done",) + DEFECTS:
        match = re.search(rf'"{name}"\s*:\s*"?(true|false)', str(content), re.IGNORECASE)
        if match:
            found[name] = match.group(1).lower() == "true"
    match = re.search(r'"score"\s*:\s*"?(\d+(?:\.\d+)?)', str(content))
    if match:
        found["score"] = match.group(1)
    if "done" not in found or any(name not in found for name in DEFECTS):
        return None
    match = re.search(r'"problems"\s*:\s*\[?\s*"([^"]*)', str(content))
    found["problems"] = match.group(1) if match else ""
    return found


def _ask(config, images, where, request, reference):
    payload = {
        "model": config["checker_model"], "stream": False, "think": False,
        # The small model sometimes repeats itself in "problems" until it
        # runs out of room: cap the answer (a cut-off one is salvaged below).
        "format": "json", "options": {"temperature": 0, "num_predict": MAX_TOKENS},
        # Unload straight after: the image model needs the GPU next.
        "keep_alive": 0,
        "messages": [{"role": "user", "images": images, "content": PROMPT.format(
            where=WHERE[where], request=request,
            reference_note=REFERENCE_NOTE if reference is not None else "")}]}
    try:
        response = requests.post(f"{config['ollama_url'].rstrip('/')}/api/chat", json=payload,
                                 timeout=config["checker_timeout"])
        response.raise_for_status()
        content = response.json()["message"]["content"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        raise JudgeError(f"The checker ({config['checker_model']}) did not answer: "
                         f"{type(exc).__name__}") from None
    answer = _parse(content)
    if answer is None:
        raise JudgeError(f"The checker ({config['checker_model']}) gave no verdict.")
    problems = answer.get("problems") or ""
    if isinstance(problems, list):
        problems = "; ".join(str(p) for p in problems if str(p).strip())
    problems = str(problems).strip()
    if len(problems) > MAX_PROBLEMS:
        problems = problems[:MAX_PROBLEMS].rsplit(" ", 1)[0] + " ..."
    verdict = {"done": _flag(answer.get("done")), "score": _number(answer.get("score")),
               "problems": problems}
    verdict.update({name: _flag(answer.get(name)) for name in DEFECTS})
    return verdict


def judge(config, result, mask, request, reference=None, original=None):
    """The verdict on one attempt: ``{"done", "extra_objects", "halo",
    "distorted", "score", "problems", "views", "seconds"}``. Looks at a
    close-up first; only a defect-free close-up gets the second look at the
    whole picture (its score then counts). ``original`` is the picture
    before the edit (compared against). Raises ``JudgeError``."""

    started = time.time()
    original = result if original is None else original
    extra = [] if reference is None else [_b64(reference, 384)]
    close_up = view(result, mask)
    whole = close_up.size == result.size
    verdict = _ask(config, [_b64(view(original, mask)), _b64(close_up)] + extra,
                   "full" if whole else "close", request, reference)
    views = 1
    if not whole and verdict["done"] and not defects(verdict):
        second = _ask(config, [_b64(original, 768), _b64(result, 768)] + extra, "full",
                      request, reference)
        views = 2
        problems = "; ".join(p for p in (verdict["problems"], second["problems"]) if p)
        verdict = {"done": second["done"], "score": second["score"], "problems": problems,
                   **{name: second[name] for name in DEFECTS}}
    verdict.update(views=views, seconds=round(time.time() - started, 1))
    return verdict


def defects(verdict):
    """The defects the checker found (labels), in a fixed order."""

    return [DEFECT_LABELS[name] for name in DEFECTS if (verdict or {}).get(name)]


def passed(verdict, pass_score):
    return bool(verdict and verdict["done"] and not defects(verdict)
                and verdict["score"] >= pass_score)


def rank(verdict):
    """Sort key: carried out first, then fewest defects, then the score."""

    if not verdict:
        return (0, -len(DEFECTS) - 1, 0)
    return (1 if verdict["done"] else 0, -len(defects(verdict)), verdict["score"])


def next_negative(negative, verdict):
    """The negative prompt for the next attempt: adds words against each
    defect the checker found (a halo also when only its complaints say so)."""

    verdict = verdict or {}
    found = [name for name in DEFECTS if verdict.get(name)]
    problems = str(verdict.get("problems", "")).lower()
    if "halo" not in found and any(word in problems for word in ARTEFACT_WORDS):
        found.append("halo")
    for name in found:
        if NEGATIVES[name] not in negative:
            negative = ", ".join(part for part in (negative, NEGATIVES[name]) if part)
    return negative
