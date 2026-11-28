"""The Images page: change part of a picture with a local image model.

Opened with the Images tab or ``?view=images``. Upload a picture, paint a
mask over the part to change (it may cover the whole picture), then either
describe the change in words or upload a second picture to put there. The
work is done on this PC by the image service (``imagegen/server.py``,
Stable Diffusion inpainting and Paint by Example) on the GPU; the pictures
never leave the computer. Settings: Admin -> Images.
"""

import hashlib
import io
import time

import streamlit as st
from PIL import Image, ImageOps, UnidentifiedImageError

from imagegen import regions
from src import imagegen_client as service
from src.mask_canvas import mask_canvas

TYPES = ["png", "jpg", "jpeg", "webp", "bmp"]
MAX_SIDE = 4096          # larger uploads are scaled down first
MODES = ["Describe the change", "Replace with another picture"]
METHODS = ["Blend it in (AI)", "Paste it exactly"]
EXAMPLES = ["a red vintage car", "a calm blue sky with soft clouds",
            "a wooden bookshelf full of books", "remove the object, plain background"]


# ------------------------------------------------------------------ helpers

def _open(upload, limit_mb):
    """The uploaded picture, upright and at most MAX_SIDE, or an error text."""

    if upload is None:
        return None, ""
    if upload.size > limit_mb * 2**20:
        return None, f"{upload.name} is larger than {limit_mb} MB (Admin → Images)."
    try:
        image = Image.open(upload)
        image = ImageOps.exif_transpose(image)
        image.load()
    except (UnidentifiedImageError, OSError):
        return None, f"{upload.name} is not a picture this page can read."
    if image.mode not in ("RGB", "RGBA", "L"):
        image = image.convert("RGBA")
    if image.mode == "RGBA":          # transparent parts become white
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    image = image.convert("RGB")
    if max(image.size) > MAX_SIDE:
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    return image, ""


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _source():
    """The picture being edited: an upload, or a result kept for editing."""

    data = st.session_state.get("img_source")
    if not data:
        return None, None
    return Image.open(io.BytesIO(data["png"])).convert("RGB"), data["id"]


def _set_source(image, origin):
    png = _png(image)
    st.session_state.img_source = {"png": png, "id": hashlib.sha1(png).hexdigest()[:16],
                                   "origin": origin}


def _start_over():
    for key in ("img_source", "img_results", "img_upload_id"):
        st.session_state.pop(key, None)
    st.session_state.img_upload_key = st.session_state.get("img_upload_key", 0) + 1


def _keep_editing(index):
    result = st.session_state.img_results[index]
    _set_source(Image.open(io.BytesIO(result["png"])), "result")


@st.cache_data(ttl=5, show_spinner=False)
def _status(url):
    return service.status(url)


def _wait_for_service(url, seconds=90):
    for _ in range(seconds):
        found = service.status(url)
        if found:
            return found
        time.sleep(1)
    return None


# --------------------------------------------------------------------- page

def _service_panel(config):
    """Shows the service state; returns its status dict (None if down)."""

    found = _status(config["service_url"])
    if found:
        models = found.get("downloaded") or {}
        missing = [m for m, ok in models.items() if not ok]
        gpu = (f"{found['gpu']} · {found.get('gpu_free_mb', 0) / 1024:.1f} of "
               f"{found.get('gpu_total_mb', 0) / 1024:.1f} GB free" if found.get("gpu")
               else "no GPU found: running on the processor (very slow)")
        st.caption(f":material/memory: Image service running · {gpu}"
                   + (f" · first use downloads {', '.join(missing)}" if missing else ""))
        return found
    if not service.installed():
        st.warning("The local image service is not installed yet. In PowerShell, "
                   "in the project folder, run `.\\scripts\\setup_imagegen.ps1 -Models` "
                   "(about 10 GB of downloads), then restart InsightPilot.",
                   icon=":material/download:")
        return None
    one, two = st.columns([4, 1], vertical_alignment="center")
    one.warning("The local image service is not running.", icon=":material/power_off:")
    if two.button("Start it", key="img_start", icon=":material/play_arrow:", width="stretch"):
        service.start(config["service_url"])
        with st.spinner("Starting the image service..."):
            found = _wait_for_service(config["service_url"])
        _status.clear()
        if not found:
            st.error("The image service did not start. See logs\\imagegen.log.")
        st.rerun()
    return None


def _result_panel(index, result, show_before=True):
    options = result.get("options") or []
    if show_before and len(options) > 1:
        st.markdown(f"**Pick one of the {len(options)} best results**")
        _attempt_grid(index, result, options, "img_pick")
        st.divider()
    before = Image.open(io.BytesIO(result["before"]))
    after = Image.open(io.BytesIO(result["png"]))
    if show_before:
        left, right = st.columns(2)
        left.image(before, caption="Before", width="stretch")
        right.image(after, caption="After", width="stretch")
    else:
        st.image(after, width="stretch")
    info = result.get("info") or {}
    details = [result["label"]]
    if info.get("seconds"):
        details.append(f"{float(info['seconds']):.0f} s"
                       + (f" (model loading {float(info['load_seconds']):.0f} s)"
                          if float(info.get("load_seconds") or 0) > 1 else ""))
    if info.get("seed"):
        details.append(f"seed {info['seed']}")
    st.caption(" · ".join(details))
    if result.get("verdict"):
        tries = len(result.get("attempts") or [])
        if result.get("passed"):
            st.success(f"Checker approved (attempt {result['chosen'] + 1} of {tries} kept): "
                       + _verdict_text(result["verdict"]), icon=":material/verified:")
        else:
            st.warning(f"No attempt passed the check; showing the best of {tries} that "
                       f"scored {result.get('floor', 0)}/10 or more: "
                       + _verdict_text(result["verdict"]), icon=":material/rule:")
    if result.get("discarded"):
        st.caption(f":material/delete: {result['discarded']} of {result['tries']} tries "
                   f"scored below {result['floor']}/10 (or missed the request) and were "
                   "thrown away.")
    if result.get("note"):
        st.caption(":material/info: " + result["note"])
    if result.get("cleared") and show_before:
        with st.expander("The picture after clearing (what the model started from)",
                         icon=":material/ink_eraser:"):
            st.image(result["cleared"], width="stretch")
    if info.get("flagged") in (True, "True"):
        st.warning("The model's safety filter blanked this result. Try another "
                   "description or seed.", icon=":material/block:")
    one, two, three = st.columns(3)
    one.download_button("Download PNG", result["png"], file_name=f"insightpilot-edit-{index + 1}.png",
                        mime="image/png", key=f"img_dl_{index}", icon=":material/download:",
                        width="stretch")
    two.button("Keep editing this", key=f"img_keep_{index}", icon=":material/edit:",
               on_click=_keep_editing, args=(index,), width="stretch",
               help="Use this result as the picture to edit next (the mask starts empty).")
    attempts = result.get("attempts") or []
    options = result.get("options") or [result.get("chosen", 0)]
    if len(attempts) > len(options) and show_before:
        with st.expander(f"All {len(attempts)} attempts", icon=":material/grid_view:"):
            _attempt_grid(index, result, range(len(attempts)), "img_choose")
    return three


def _attempt_grid(index, result, numbers, prefix):
    """Attempts side by side, each with its verdict and "Use this one"."""

    numbers = list(numbers)
    attempts = result["attempts"]
    columns = st.columns(min(len(numbers), 4))
    for place, number in enumerate(numbers):
        attempt = attempts[number]
        with columns[place % len(columns)]:
            st.image(attempt["png"], width="stretch")
            st.caption(f"Attempt {number + 1}"
                       + (f" (try {attempt['try']})" if attempt.get("try", number + 1)
                          != number + 1 else "")
                       + (f" · {_verdict_text(attempt['verdict'])}"
                          if attempt["verdict"] else ""))
            st.button("Chosen" if number == result["chosen"] else "Use this one",
                      key=f"{prefix}_{index}_{number}",
                      type="primary" if number == result["chosen"] else "secondary",
                      disabled=number == result["chosen"], width="stretch",
                      on_click=_choose, args=(index, number))


def _verdict_text(verdict):
    if not verdict:
        return ""
    from src import image_judge

    found = image_judge.defects(verdict)
    text = (("✓ done" if verdict["done"] else "✗ not done")
            + (" · ✗ " + ", ".join(found) if found else " · no defects found")
            + f" · score {verdict['score']}/10")
    return text + (f" · {verdict['problems']}" if verdict.get("problems") else "")


def _choose(index, attempt):
    """"Use this one" under an attempt: it becomes the result."""

    result = st.session_state.img_results[index]
    chosen = result["attempts"][attempt]
    result.update(chosen=attempt, png=chosen["png"], info=chosen["info"],
                  verdict=chosen["verdict"])


def _options(tries, choices):
    """Indexes of the attempts offered to pick from: the ``choices`` best by
    the checker's verdict (ties keep their order), or the first ones if
    nothing was checked."""

    from src import image_judge

    order = list(range(len(tries)))
    if any(t["verdict"] for t in tries):
        order.sort(key=lambda i: image_judge.rank(tries[i]["verdict"]), reverse=True)
    return order[:max(1, choices)]


class NotGoodEnough(Exception):
    """No try reached the minimum score: there is no result to show."""


def _clear(image, mask, margin):
    """Wipe the old content before the edit: the area to edit grows by
    ``margin`` px (so edges and shadows the mask missed are redrawn too) and
    is filled smoothly from the colours around it, so nothing of what was
    there can show through the soft edge or guide the model when "How much
    may change" is below 1. Returns ``(image, mask)``."""

    wide = regions.grow(mask, margin) if margin else mask
    return regions.fill_hole(image, wide), wide


def _generate(config, image, mask, mode, prompt, example, method, fit, seed,
              quality, attempts, check, live, choices=1, clear=False, match=True):
    """Make the edit: at least ``choices`` and up to ``max(attempts, choices)``
    tries; with ``check``, the checker judges each and the loop stops once
    ``choices`` attempts have passed. The best ``choices`` are offered to
    pick from. With ``clear``, the old content is wiped first
    (``_clear``). Returns the result dict (all attempts kept) or raises
    ImageServiceError."""

    from src import image_judge

    if mode == MODES[1] and method == METHODS[1]:
        started = time.time()
        info = {}
        result = regions.paste_reference(image, example, mask, fit=fit,
                                         feather=config["feather"], match=match, info=info)
        png = _png(result)
        factor = info.pop("detail", 1.0)
        info["seconds"] = round(time.time() - started, 1)
        label = "Pasted exactly" + (
            f" · softened to {factor:.0%} detail to match the picture" if factor < 1 else
            " · already as soft as the picture" if match else "")
        return {"png": png, "info": info, "label": label, "verdict": None,
                "attempts": [{"png": png, "info": info, "verdict": None}], "chosen": 0}
    cleared, original = None, image
    if clear:
        image, mask = _clear(image, mask, int(config["clear_margin"]))
        cleared = _png(image)
    if not _status(config["service_url"]):
        if not service.start(config["service_url"]) or \
                not _wait_for_service(config["service_url"]):
            raise service.ImageServiceError("The image service is not running.")
        _status.clear()
    if config["free_ollama"]:
        service.free_ollama(config["ollama_url"])

    describe = mode == MODES[0]
    request = f"“{prompt}”" if describe else "something like the reference picture"
    negative = config["negative_prompt"]
    tries, note, passes, failures, number = [], "", 0, 0, 0
    attempts = max(attempts, choices)
    # With the checker on, a try that is not carried out or scores below
    # min_score is thrown away: it is not an attempt, never a result. Tries
    # go on until enough attempts count, one passes, or max_tries is reached.
    floor = int(config["min_score"]) if check else 0
    max_tries = max(int(config["max_tries"]), attempts) if check else attempts
    while len(tries) < attempts and number < max_tries:
        number += 1
        where = (f"Try {number} (kept {len(tries)} of {attempts}, at most {max_tries} tries)"
                 if check else f"Attempt {number} of {attempts}")
        live.update(label=f"{where}: painting...")
        attempt_seed = None if seed is None else seed + number - 1
        if describe:
            picture, info = service.describe(config, image, mask, prompt, attempt_seed,
                                             quality=quality, negative=negative)
        else:
            picture, info = service.reference(config, image, mask, example, attempt_seed)
        verdict = None
        if check:
            live.update(label=f"{where}: checking...")
            try:
                verdict = image_judge.judge(config, picture, mask, request,
                                            None if describe else example, original=original)
            except image_judge.JudgeError as exc:
                # An unchecked try is thrown away; a checker that keeps failing
                # stops the run rather than letting unchecked results through.
                failures += 1
                if failures >= 2:
                    raise service.ImageServiceError(
                        f"{exc} It failed twice in a row, so the run was stopped. Check "
                        "that Ollama is running, or turn off \"Check each attempt\".")
            else:
                failures = 0
        kept = not check or (verdict is not None and verdict["done"]
                             and verdict["score"] >= floor)
        with live:
            thumb, text = st.columns([1, 3], vertical_alignment="center")
            thumb.image(image_judge.view(picture, mask), width=120)
            text.markdown(
                f"**Try {number}** · {float(info.get('seconds') or 0):.0f} s"
                + (f"  \n{_verdict_text(verdict)}" if verdict else "")
                + ("" if kept else "  \n:red[**Thrown away:** "
                   + ("the check failed" if verdict is None else
                      "the request was not carried out" if not verdict["done"] else
                      f"score {verdict['score']}/10 is below {floor}") + "]"))
        if kept:
            tries.append({"png": _png(picture), "info": info, "verdict": verdict,
                          "try": number})
        if kept and verdict and image_judge.passed(verdict, config["pass_score"]):
            passes += 1
            if passes >= choices:
                break
            continue          # a good attempt: keep the negative prompt as it is
        negative = image_judge.next_negative(negative, verdict)
    discarded = number - len(tries)
    if not tries:
        raise NotGoodEnough(
            f"None of the {number} tries was good enough: each one either did not carry "
            f"out the request or scored below {floor}/10, so nothing was kept. Try a "
            "clearer description, a different mask, Best quality, or more tries "
            "(Admin → Images → Most tries).")
    judged = [i for i, t in enumerate(tries) if t["verdict"]]
    options = _options(tries, choices)
    chosen = options[0]
    best = tries[chosen]
    passed = bool(best["verdict"]) and image_judge.passed(best["verdict"], config["pass_score"])
    label = (request if describe else "Replaced with your picture (AI blend)") + \
        (" · best quality" if describe and quality == "best" else "")
    return {"png": best["png"], "info": best["info"], "verdict": best["verdict"],
            "label": label, "attempts": tries, "chosen": chosen, "options": options,
            "note": note, "cleared": cleared, "discarded": discarded, "tries": number,
            "floor": floor, "checked": bool(judged), "passed": passed}


def render(settings, user):
    from src import settings as app_settings

    config = {**app_settings.DEFAULTS["images"], **settings["images"]}
    st.session_state.setdefault("img_results", [])
    upload_key = st.session_state.setdefault("img_upload_key", 0)

    title, restart = st.columns([5.8, 1], vertical_alignment="bottom")
    with title:
        st.html('<div class="ip-card-title" style="font-size:1.25rem">Edit a picture</div>'
                '<div class="ip-card-sub">Paint over the part to change, then describe the '
                'change or give a picture to put there. Runs on this PC: pictures are not '
                'sent anywhere.</div>')
    with restart:
        st.button("Start over", key="img_start_over", icon=":material/restart_alt:",
                  on_click=_start_over, width="stretch",
                  disabled=not st.session_state.get("img_source"))
    status = _service_panel(config)

    picture_column, change_column = st.columns([3, 2], gap="medium")

    # ----------------------------------------------------------- picture
    with picture_column, st.container(border=True, key="img_picture_card"):
        st.html('<div class="ip-card-title">1 · Picture and mask</div>')
        upload = st.file_uploader("Picture to edit", type=TYPES, key=f"img_upload_{upload_key}",
                                  help=f"PNG, JPG, WebP or BMP, up to {config['max_upload_mb']} MB.")
        if upload is not None and st.session_state.get("img_upload_id") != upload.file_id:
            image, problem = _open(upload, config["max_upload_mb"])
            if problem:
                st.error(problem, icon=":material/error:")
            else:
                st.session_state.img_upload_id = upload.file_id
                _set_source(image, "upload")
        image, image_id = _source()
        mask = None
        if image is None:
            st.info("Upload a picture to start.", icon=":material/add_photo_alternate:")
        else:
            if st.session_state.img_source.get("origin") == "result":
                st.caption(":material/edit: Editing your last result. Upload another "
                           "picture or use Start over to begin again.")
            mask = mask_canvas(image, key="img_mask", image_id=image_id)
            share = regions.coverage(mask) if mask is not None else 0
            st.caption(f"{image.size[0]} × {image.size[1]} px · "
                       + (f"mask covers {share:.0%} of the picture" if mask is not None
                          else "nothing painted yet"))

    # ------------------------------------------------------------ change
    with change_column, st.container(border=True, key="img_change_card"):
        st.html('<div class="ip-card-title">2 · What goes in the masked area</div>')
        mode = st.radio("Change", MODES, key="img_mode", horizontal=True,
                        label_visibility="collapsed")
        prompt, example, method, fit, match = "", None, METHODS[0], "cover", False
        if mode == MODES[0]:
            prompt = st.text_area(
                "Describe what should be there", key="img_prompt", height=110,
                placeholder="e.g. " + EXAMPLES[0],
                help="Describe the result, not the instruction: 'a red vintage car' works "
                     "better than 'change it to a car'. English works best.").strip()
            st.caption("Ideas: " + " · ".join(f"*{e}*" for e in EXAMPLES[1:]))
        else:
            reference_upload = st.file_uploader("Picture to put in the masked area", type=TYPES,
                                                key=f"img_reference_{upload_key}")
            example, problem = _open(reference_upload, config["max_upload_mb"])
            if problem:
                st.error(problem, icon=":material/error:")
            if example is not None:
                st.image(example, width=160)
            method = st.radio("How", METHODS, key="img_method", horizontal=True,
                              help="Blend it in: the model redraws the area to look like "
                                   "your picture, matching light and perspective. Paste it "
                                   "exactly: your picture as it is, cut to the mask.")
            if method == METHODS[1]:
                fit = {"Fill the area (crop)": "cover", "Show the whole picture": "contain"}[
                    st.radio("Fit", ["Fill the area (crop)", "Show the whole picture"],
                             key="img_fit", horizontal=True)]
                match = st.toggle(
                    "Match the picture's sharpness", value=bool(config["match_detail"]),
                    key="img_match",
                    help="When your picture is sharper or higher-resolution than the "
                         "one being edited, its detail is toned down to the level just "
                         "around the mask, so it blends in instead of standing out. "
                         "Never sharpens.")
        quality = config["quality"]
        if mode == MODES[0]:
            quality = {"Fast": "fast", "Best (slower)": "best"}[st.radio(
                "Quality", ["Fast", "Best (slower)"], key="img_quality", horizontal=True,
                index=1 if config["quality"] == "best" else 0,
                help="Fast: Stable Diffusion 1.5 inpainting, about 15 s. Best: SDXL "
                     "inpainting, sharper and follows the description better; on this "
                     "GPU it runs partly from main memory, so each attempt takes "
                     "minutes.")]
        auto = not (mode == MODES[1] and method == METHODS[1])
        if auto:
            one, two, three = st.columns(3)
            attempts = one.number_input(
                "Attempts", 1, 30, int(config["attempts"]), key="img_attempts",
                help="How many attempts to make. With the checker on, a try that "
                     f"scores below {config['min_score']}/10 or misses the request is "
                     "thrown away and does not count: the page keeps painting (up to "
                     f"{config['max_tries']} tries) and stops at the first attempt that "
                     "passes (no extra objects, no halo, nothing distorted, score "
                     f"{config['pass_score']}+). Kept attempts can be chosen from.")
            choices = two.number_input(
                "Results to choose from", 1, 6, int(config["choices"]), key="img_choices",
                help="How many of the best attempts to show side by side so you can pick "
                     "one. At least this many attempts are made; with the checker on, "
                     "it keeps going until this many pass or the attempts run out.")
            check = three.toggle(
                "Check each attempt", value=config["checker"] == "vision", key="img_check",
                help=f"A local vision model ({config['checker_model']}) looks at each "
                     "attempt and scores it; the page redoes the edit until one scores "
                     f"{config['pass_score']}/10 or more.")
        else:
            attempts, choices, check = 1, 1, False
        clear = auto and st.toggle(
            "Clear the area first", value=bool(config["clear_first"]), key="img_clear",
            help="Wipe what is in the masked area before the new content goes in: the "
                 f"area grows by {config['clear_margin']} px (to catch edges and shadows "
                 "the mask missed) and is filled with the plain colours around it. "
                 "Nothing of the old content then shows through the soft edge or "
                 "guides the model. Costs no extra time.")
        with st.expander("More options", icon=":material/tune:"):
            seed_text = st.text_input("Seed (empty = random)", key="img_seed",
                                      help="The same seed, picture, mask and description "
                                           "give the same result. Later attempts use the "
                                           "next seeds.")
            if mode == MODES[0]:
                config["strength"] = st.slider(
                    "How much may change", 0.3, 1.0, float(config["strength"]), 0.05,
                    key="img_strength",
                    help="1.0 (default) draws new content in the area. Lower keeps more "
                         "of the original shapes and colours, but new objects often do "
                         "not appear below about 0.9.")
        seed = int(seed_text) if seed_text.strip().isdigit() else None

        needs_service = not (mode == MODES[1] and method == METHODS[1])
        ready = image is not None and mask is not None and (
            bool(prompt) if mode == MODES[0] else example is not None)
        if image is not None and mask is None:
            st.caption(":material/brush: Paint the area to change on the picture.")
        go = st.button("Generate" if needs_service else "Paste", key="img_generate",
                       type="primary", icon=":material/auto_awesome:", width="stretch",
                       disabled=not ready or (needs_service and status is None
                                              and not service.installed()))
        # "Try again" under the result: the same request with a new seed (its
        # click clears the seed box before this run).
        go = go or bool(st.session_state.get("img_again"))
        if needs_service:
            st.caption("The first edit loads the model (and downloads it once). "
                       + ("Best quality takes minutes per attempt on this GPU."
                          if quality == "best" and mode == MODES[0]
                          else "Each attempt then takes about 15-40 s.")
                       + (" Checking adds about 5-20 s per try; tries scoring below "
                          f"{config['min_score']}/10 are thrown away and redone, so this "
                          "can take many tries." if check else ""))
        if go and ready:
            live = st.status("Starting...", expanded=True)
            try:
                result = _generate(config, image, mask, mode, prompt, example, method, fit,
                                   seed, quality, int(attempts), check, live,
                                   choices=int(choices), clear=clear, match=match)
                result.update(before=_png(image), mode=mode)
                st.session_state.img_results.insert(0, result)
                live.update(label=f"Done: {len(result['attempts'])} attempt(s) kept"
                            + (f", {result['discarded']} thrown away"
                               if result.get("discarded") else ""),
                            state="complete", expanded=False)
            except NotGoodEnough as exc:
                live.update(label="Nothing good enough was made", state="error")
                st.error(str(exc), icon=":material/thumb_down:")
            except service.ImageServiceError as exc:
                live.update(label="Stopped", state="error")
                st.error(str(exc), icon=":material/error:")

    # ----------------------------------------------------------- results
    results = st.session_state.img_results
    if results:
        with st.container(border=True, key="img_result_card"):
            st.html('<div class="ip-card-title">Result</div>')
            third = _result_panel(0, results[0])
            third.button("Try again", key="img_again", icon=":material/refresh:",
                         width="stretch", disabled=not ready,
                         help="Same picture, mask and request with a new random seed.",
                         on_click=lambda: st.session_state.update(img_seed=""))
            if len(results) > 1:
                with st.expander(f"Earlier results ({len(results) - 1})",
                                 icon=":material/history:"):
                    for index, earlier in enumerate(results[1:6], start=1):
                        _result_panel(index, earlier, show_before=False)
