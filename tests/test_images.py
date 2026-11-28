"""The Images page: mask geometry, the image service's edit step (with a
fake model), the service client, the settings and the page. No GPU and no
model download needed."""

import base64
import io
import json

import pytest
from PIL import Image, ImageChops, ImageDraw

from imagegen import regions
from src import imagegen_client as client
from src import settings as app_settings
from src.mask_canvas import decode_mask

from conftest import sign_in

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def picture(size=(400, 300), color=(30, 120, 200)):
    image = Image.new("RGB", size, color)
    ImageDraw.Draw(image).rectangle((20, 20, 60, 60), fill=(250, 250, 0))
    return image


def mask_with(box, size=(400, 300)):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rectangle(box, fill=255)
    return mask


# ---------------------------------------------------------------- regions

def test_clean_mask_is_black_and_white_at_the_picture_size():
    soft = Image.new("RGBA", (100, 75), (0, 0, 0, 0))
    ImageDraw.Draw(soft).rectangle((10, 10, 40, 40), fill=(255, 0, 0, 200))
    mask = regions.clean_mask(soft, (400, 300))
    assert mask.size == (400, 300) and mask.mode == "L"
    assert set(mask.histogram()[1:255]) == {0}


def test_mask_box_pads_and_stays_inside():
    mask = mask_with((100, 100, 110, 110))
    left, top, right, bottom = regions.mask_box(mask, padding=32)
    assert left == 68 and top == 68 and right == 143 and bottom == 143
    assert regions.mask_box(mask_with((0, 0, 399, 299)), padding=50) == (0, 0, 400, 300)
    assert regions.mask_box(Image.new("L", (10, 10), 0)) is None


def test_work_size_keeps_the_shape_in_multiples_of_8():
    assert regions.work_size((400, 300), 640) == (640, 480)
    width, height = regions.work_size((1000, 333), 512)
    assert width == 512 and height % 8 == 0 and abs(height - 170) <= 8


def test_coverage():
    assert regions.coverage(mask_with((0, 0, 399, 299))) == 1.0
    assert 0.24 < regions.coverage(mask_with((0, 0, 199, 149))) < 0.26


def test_blend_back_leaves_the_rest_untouched():
    original = picture()
    mask = mask_with((200, 100, 300, 200))
    box = regions.mask_box(mask)
    generated = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), (255, 0, 0))
    result = regions.blend_back(original, generated, mask, box, feather=8)
    assert result.getpixel((250, 150)) == (255, 0, 0)          # inside: new
    assert result.getpixel((30, 30)) == original.getpixel((30, 30))   # far away: same
    far = ImageChops.difference(result.crop((0, 0, 150, 300)), original.crop((0, 0, 150, 300)))
    assert far.getbbox() is None


def test_paste_reference_fills_only_the_mask():
    original = picture()
    reference = Image.new("RGB", (50, 100), (0, 255, 0))
    mask = mask_with((100, 50, 199, 149))
    result = regions.paste_reference(original, reference, mask, fit="cover", feather=0)
    assert result.getpixel((150, 100)) == (0, 255, 0)
    assert result.getpixel((10, 10)) == original.getpixel((10, 10))
    # "contain": the whole reference, the rest of the box shows the original.
    contained = regions.paste_reference(original, reference, mask, fit="contain", feather=0)
    assert contained.getpixel((150, 100)) == (0, 255, 0)
    assert contained.getpixel((102, 100)) == original.getpixel((102, 100))


def test_browser_mask_is_decoded_at_full_size():
    small = mask_with((10, 10, 40, 40), size=(100, 75)).convert("RGB")
    buffer = io.BytesIO()
    small.save(buffer, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    mask = decode_mask(url, (400, 300))
    assert mask.size == (400, 300) and mask.getpixel((100, 100)) == 255
    assert mask.getpixel((300, 250)) == 0
    assert decode_mask(None, (400, 300)) is None


# --------------------------------------------------- the service's edit step

class FakePipe:
    def __init__(self):
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        out = Image.new("RGB", kwargs["image"].size, (255, 0, 255))

        class Output:
            images = [out]
            nsfw_content_detected = [False]
        return Output()


@pytest.fixture
def fake_model(monkeypatch):
    from imagegen import server

    pipe = FakePipe()
    monkeypatch.setattr(server, "_load", lambda kind, model_id: pipe)
    monkeypatch.setattr(server, "_generator", lambda seed: (seed or 7, None))
    monkeypatch.setattr(server, "device", lambda: "cpu")
    return server, pipe


def test_describe_edits_only_the_masked_crop(fake_model):
    server, pipe = fake_model
    original = picture()
    mask = mask_with((300, 200, 340, 240))
    result, info = server.edit("describe", original, mask, prompt="a cat", seed=5,
                               max_side=512, padding=16, feather=0)
    call = pipe.calls[0]
    assert call["prompt"] == "a cat" and call["width"] % 8 == 0
    assert max(call["width"], call["height"]) == 512           # crop scaled up
    assert info["seed"] == 5 and info["box"] == [284, 184, 357, 257]
    assert result.getpixel((320, 220)) == (255, 0, 255)
    assert result.getpixel((30, 30)) == original.getpixel((30, 30))


def test_whole_image_mask_uses_the_whole_picture(fake_model):
    server, pipe = fake_model
    result, info = server.edit("reference", picture(), mask_with((0, 0, 399, 299)),
                               reference=picture(color=(0, 0, 0)), max_side=512)
    assert info["box"] == [0, 0, 400, 300] and "example_image" in pipe.calls[0]
    assert result.getpixel((5, 5)) == (255, 0, 255)


def test_empty_mask_is_refused(fake_model):
    server, _ = fake_model
    with pytest.raises(ValueError, match="mask is empty"):
        server.edit("describe", picture(), Image.new("L", (400, 300), 0), prompt="x")


# ----------------------------------------------------------------- client

class FakeResponse:
    def __init__(self, status=200, content=b"", headers=None, payload=None):
        self.status_code, self.content = status, content
        self.headers = headers or {}
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self):
        if self._payload is None:
            raise ValueError
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise client.requests.HTTPError(str(self.status_code))


def test_describe_sends_the_request_and_reads_the_result(monkeypatch):
    sent = {}
    out = io.BytesIO()
    picture().save(out, format="PNG")

    def post(url, files=None, data=None, timeout=None):
        sent.update(url=url, files=files, data=data)
        return FakeResponse(content=out.getvalue(),
                            headers={"X-Imagegen-Seed": "42", "X-Imagegen-Load-Seconds": "3.1"})

    monkeypatch.setattr(client.requests, "post", post)
    config = app_settings.defaults()["images"]
    image, info = client.describe(config, picture(), mask_with((1, 1, 9, 9)), "a boat", seed=42)
    assert sent["url"].endswith("/describe") and sent["data"]["prompt"] == "a boat"
    assert sent["data"]["seed"] == "42" and set(sent["files"]) == {"image", "mask"}
    assert image.size == (400, 300) and info == {"seed": "42", "load_seconds": "3.1"}


def test_service_errors_are_readable(monkeypatch):
    monkeypatch.setattr(client.requests, "post", lambda *a, **k: FakeResponse(
        500, payload={"detail": "The GPU ran out of memory."}))
    config = app_settings.defaults()["images"]
    with pytest.raises(client.ImageServiceError, match="ran out of memory"):
        client.reference(config, picture(), mask_with((1, 1, 9, 9)), picture())

    def refused(*a, **k):
        raise client.requests.ConnectionError()

    monkeypatch.setattr(client.requests, "post", refused)
    with pytest.raises(client.ImageServiceError, match="not running"):
        client.describe(config, picture(), mask_with((1, 1, 9, 9)), "x")


def test_free_ollama_unloads_every_loaded_model(monkeypatch):
    posted = []
    monkeypatch.setattr(client.requests, "get", lambda url, timeout: FakeResponse(
        payload={"models": [{"name": "qwen2.5:7b-instruct"}, {"name": "qwen2.5-coder:7b"}]}))
    monkeypatch.setattr(client.requests, "post",
                        lambda url, json, timeout: posted.append(json) or FakeResponse())
    assert client.free_ollama("http://localhost:11434") == ["qwen2.5:7b-instruct",
                                                            "qwen2.5-coder:7b"]
    assert all(p["keep_alive"] == 0 for p in posted)


# ---------------------------------------------------------------- checker

def _judge_with(monkeypatch, *answers):
    from src import image_judge

    sent = []
    replies = list(answers)

    def post(url, json=None, timeout=None):
        sent.append({"url": url, "payload": json})
        return FakeResponse(payload={"message": {"content": replies.pop(0)}})

    monkeypatch.setattr(image_judge.requests, "post", post)
    return sent


CLEAN = ('{"problems": [], "done": true, "extra_objects": false, "halo": false, '
         '"distorted": false, "score": 9}')


def test_judge_asks_about_defects_and_frees_the_gpu(monkeypatch):
    from src import image_judge

    sent = _judge_with(monkeypatch, (
        '{"problems": ["a rope on the floor", "soft shadow"], "done": "true", '
        '"extra_objects": "true", "halo": false, "distorted": false, "score": 9.4}'))
    config = app_settings.defaults()["images"]
    verdict = image_judge.judge(config, picture(), mask_with((100, 100, 150, 150)),
                                "“a plant”", reference=picture(), original=picture())
    assert verdict["done"] and verdict["extra_objects"] and verdict["score"] == 9
    assert verdict["problems"] == "a rope on the floor; soft shadow"
    # A defect in the close-up: no second look, and it does not pass.
    assert len(sent) == 1 and verdict["views"] == 1
    assert not image_judge.passed(verdict, 8)
    payload = sent[0]["payload"]
    assert sent[0]["url"].endswith("/api/chat") and payload["model"] == "qwen3.5:4b"
    assert payload["keep_alive"] == 0 and payload["format"] == "json"
    message = payload["messages"][0]
    # Original, edited and reference pictures.
    assert len(message["images"]) == 3 and "“a plant”" in message["content"]
    assert "reference" in message["content"] and "extra_objects" in message["content"]


def test_a_clean_close_up_gets_a_second_look_at_the_whole_picture(monkeypatch):
    from src import image_judge

    config = app_settings.defaults()["images"]
    sent = _judge_with(monkeypatch, CLEAN, CLEAN.replace('"halo": false', '"halo": true'))
    verdict = image_judge.judge(config, picture(), mask_with((100, 100, 150, 150)), "x")
    assert len(sent) == 2 and verdict["views"] == 2 and verdict["halo"]
    assert not image_judge.passed(verdict, 8)
    sent = _judge_with(monkeypatch, CLEAN, CLEAN.replace('"score": 9', '"score": 6'))
    verdict = image_judge.judge(config, picture(), mask_with((100, 100, 150, 150)), "x")
    assert not image_judge.passed(verdict, 8) and image_judge.passed(verdict, 6)
    # A mask over most of the picture: the close-up already is the whole picture.
    sent = _judge_with(monkeypatch, CLEAN)
    verdict = image_judge.judge(config, picture(), mask_with((0, 0, 399, 299)), "x")
    assert len(sent) == 1 and image_judge.passed(verdict, 8)


def test_judge_failure_is_reported(monkeypatch):
    from src import image_judge

    monkeypatch.setattr(image_judge.requests, "post", lambda *a, **k: FakeResponse(
        payload={"message": {"content": "not json"}}))
    with pytest.raises(image_judge.JudgeError, match="no verdict"):
        image_judge.judge(app_settings.defaults()["images"], picture(),
                          mask_with((1, 1, 50, 50)), "x")


def test_pass_rule_ranking_and_feedback():
    from src import image_judge

    good = {"done": True, "score": 9, "problems": ""}
    halo = {"done": True, "score": 9, "halo": True, "problems": ""}
    stray = {"done": True, "score": 9, "extra_objects": True, "halo": True,
             "problems": "a disc"}
    missing = {"done": False, "score": 9, "problems": ""}
    assert image_judge.passed(good, 8) and not image_judge.passed(halo, 8)
    assert not image_judge.passed(missing, 8)          # a high score alone is not enough
    assert max([missing, halo, good], key=image_judge.rank) is good
    assert max([stray, halo], key=image_judge.rank) is halo   # fewer defects first
    assert max([missing, stray], key=image_judge.rank) is stray
    assert "halo" in image_judge.next_negative("blurry", halo).lower()
    negative = image_judge.next_negative("blurry", stray)
    assert "rope" in negative and "halo" in negative
    assert image_judge.next_negative("blurry", good) == "blurry"
    # Older verdicts with only a free-text complaint still feed back a halo.
    assert "halo" in image_judge.next_negative("", {"problems": "a glowing ring"}).lower()


def test_checker_sees_the_area_around_the_mask():
    from src import image_judge

    view = image_judge.view(picture(), mask_with((100, 100, 150, 150)))
    assert view.size[0] < 400 and view.size[1] < 300
    assert image_judge.view(picture(), mask_with((0, 0, 399, 299))).size == (400, 300)


def test_sdxl_on_a_small_gpu_is_offloaded(monkeypatch):
    from imagegen import server

    class StableDiffusionXLInpaintPipeline:
        pass

    class StableDiffusionInpaintPipeline:
        pass

    class Props:
        total_memory = 6 * 2**30

    class Cuda:
        @staticmethod
        def get_device_properties(index):
            return Props

    monkeypatch.setattr(server, "device", lambda: "cuda")
    monkeypatch.setattr(server, "_torch", lambda: type("T", (), {"cuda": Cuda}))
    assert server.needs_offload(StableDiffusionXLInpaintPipeline())
    assert not server.needs_offload(StableDiffusionInpaintPipeline())
    Props.total_memory = 24 * 2**30
    assert not server.needs_offload(StableDiffusionXLInpaintPipeline())


# --------------------------------------------------------------- settings

def test_settings_defaults_and_limits():
    clean, errors = app_settings.validate({})
    assert not errors and clean["images"] == app_settings.DEFAULTS["images"]
    clean, errors = app_settings.validate({"images": {"steps": 0, "feather": 99,
                                                      "describe_model": " "}})
    assert any("Images: Steps" in e for e in errors)
    assert any("Images: Soft edge" in e for e in errors)
    assert clean["images"]["describe_model"] == "Lykon/dreamshaper-8-inpainting"
    changed = app_settings.defaults()
    changed["images"]["steps"] = 50
    assert app_settings.is_default(changed)      # not part of the measured assistant


# ------------------------------------------------------------------- page

@pytest.fixture
def images_app(tmp_path, monkeypatch):
    import importlib.util

    if importlib.util.find_spec("powerbi_embed_component") is None:
        pytest.skip("powerbi_embed_component is not installed")
    from streamlit.testing.v1 import AppTest

    from src import images_page, llm

    monkeypatch.setattr(app_settings, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(app_settings, "SECRETS_FILE", tmp_path / "secrets.bin")
    monkeypatch.setenv("INSIGHTPILOT_AGENT", "structured")
    monkeypatch.setattr(llm, "list_ollama_models", lambda *a, **k: ["qwen2.5-coder:7b"])
    monkeypatch.setattr(client, "status", lambda *a, **k: {
        "device": "cuda", "gpu": "Test GPU", "gpu_free_mb": 5000, "gpu_total_mb": 6144,
        "downloaded": {"a": True, "b": True}})
    monkeypatch.setattr(client, "free_ollama", lambda url: [])
    images_page._status.clear()
    from src import image_judge

    # verdicts: what the checker says about each attempt, in order (None =
    # the checker is not consulted in that test).
    state = {"mask": None, "calls": [], "verdicts": [], "judged": []}
    monkeypatch.setattr(images_page, "mask_canvas", lambda image, key, image_id: state["mask"])

    def describe(config, image, mask, prompt, seed=None, quality=None, negative=None):
        state["calls"].append((prompt, seed, mask.size))
        state.setdefault("qualities", []).append(quality)
        state.setdefault("negatives", []).append(negative)
        state.setdefault("sent", []).append((image, mask))
        shade = 9 + len(state["calls"])
        return Image.new("RGB", image.size, (shade, shade, shade)), {
            "seed": str(10 + len(state["calls"])), "seconds": "2.0"}

    def judge(config, result, mask, request, reference=None, original=None):
        state["judged"].append(request)
        return state["verdicts"].pop(0)

    monkeypatch.setattr(client, "describe", describe)
    monkeypatch.setattr(image_judge, "judge", judge)

    def make():
        app = AppTest.from_file(str(ROOT / "src" / "main.py"), default_timeout=60)
        app.query_params["view"] = "images"
        return sign_in(app)
    return make, state


def _load_picture(app):
    """Stand in for an upload (AppTest cannot upload files)."""

    buffer = io.BytesIO()
    picture().save(buffer, format="PNG")
    app.session_state["img_source"] = {"png": buffer.getvalue(), "id": "abc",
                                       "origin": "upload"}


def test_page_describes_a_change_and_keeps_the_result(images_app):
    make, state = images_app
    app = make()
    app.run()
    assert not app.exception and app.session_state.view == "images"
    assert app.button(key="nav_images").proto.type == "primary"
    assert app.button(key="img_generate").disabled          # no picture yet
    _load_picture(app)
    app.run()
    assert app.button(key="img_generate").disabled          # nothing painted
    state["mask"] = mask_with((100, 100, 200, 200))
    app.text_area(key="img_prompt").set_value("a red boat").run()
    assert not app.button(key="img_generate").disabled
    # The first attempt passes the check: no more attempts are made.
    state["verdicts"] = [VERDICT_GOOD]
    app.button(key="img_generate").click().run()
    assert not app.exception
    assert state["calls"] == [("a red boat", None, (400, 300))]
    assert state["judged"] == ["“a red boat”"]
    result = app.session_state.img_results[0]
    assert result["label"] == "“a red boat”" and result["info"]["seed"] == "11"
    assert result["passed"] and len(result["attempts"]) == 1
    # The result becomes the picture to edit next.
    app.button(key="img_keep_0").click().run()
    assert app.session_state.img_source["origin"] == "result"


VERDICT_GOOD = {"done": True, "score": 9, "problems": "", "seconds": 1.0}
VERDICT_HALO = {"done": True, "halo": True, "score": 7, "problems": "halo around the edges",
                "seconds": 1.0}
VERDICT_MISSING = {"done": False, "score": 2, "problems": "not present",
                   "seconds": 1.0}


def _ready_page(images_app, prompt="a plant"):
    make, state = images_app
    app = make()
    _load_picture(app)
    state["mask"] = mask_with((100, 100, 200, 200))
    app.run()
    app.text_area(key="img_prompt").set_value(prompt).run()
    return app, state


VERDICT_LOW = {"done": True, "score": 6, "problems": "looks fake", "seconds": 1.0}


def test_checker_redoes_until_an_attempt_passes(images_app):
    app, state = _ready_page(images_app)
    state["verdicts"] = [VERDICT_MISSING, VERDICT_HALO, VERDICT_GOOD]
    app.text_input(key="img_seed").set_value("100")
    app.button(key="img_generate").click().run()
    assert not app.exception
    # Three tries on consecutive seeds. The first missed the request: thrown
    # away, not an attempt. The halo one (7/10) is kept; the third passed.
    assert [c[1] for c in state["calls"]] == [100, 101, 102]
    result = app.session_state.img_results[0]
    assert len(result["attempts"]) == 2 and result["chosen"] == 1 and result["passed"]
    assert result["discarded"] == 1 and result["tries"] == 3
    assert [a["try"] for a in result["attempts"]] == [2, 3]
    # The halo complaint added artefact words to the next try's negative prompt.
    assert "halo" not in state["negatives"][1] and "halo" in state["negatives"][2]
    # The kept attempt can be chosen instead; the thrown-away one is not offered.
    assert "img_choose_0_2" not in {b.key for b in app.button}
    app.button(key="img_choose_0_0").click().run()
    result = app.session_state.img_results[0]
    assert result["chosen"] == 0 and result["png"] == result["attempts"][0]["png"]


def test_tries_below_the_lowest_score_never_count(images_app):
    app, state = _ready_page(images_app)
    # Two attempts wanted, none passes: low and missing tries do not use up
    # the attempts, so it goes on until two tries scored 7 or more.
    state["verdicts"] = [VERDICT_LOW, VERDICT_HALO, VERDICT_MISSING, VERDICT_LOW,
                         {**VERDICT_HALO, "score": 8}]
    app.number_input(key="img_attempts").set_value(2)
    app.button(key="img_generate").click().run()
    assert not app.exception
    result = app.session_state.img_results[0]
    assert len(state["calls"]) == 5 and len(result["attempts"]) == 2
    assert all(a["verdict"]["score"] >= 7 for a in result["attempts"])
    assert result["discarded"] == 3 and not result["passed"]
    assert any("No attempt passed" in w.value for w in app.warning)
    assert any("3 of 5 tries" in c.value for c in app.caption)


class _Live:
    def update(self, **_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _generate_directly(monkeypatch, verdicts, **overrides):
    from src import image_judge, images_page

    calls = []
    monkeypatch.setattr(images_page, "_status", lambda url: {"device": "cuda"})
    monkeypatch.setattr(images_page.service, "free_ollama", lambda url: None)
    monkeypatch.setattr(images_page.service, "describe", lambda config, image, mask, prompt,
                        seed=None, quality=None, negative=None: (
                            calls.append(seed) or picture(), {"seconds": "1"}))
    replies = list(verdicts)

    def judge(*a, **k):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(image_judge, "judge", judge)
    config = {**app_settings.defaults()["images"], **overrides}
    run = lambda: images_page._generate(  # noqa: E731
        config, picture(), mask_with((100, 100, 200, 200)), images_page.MODES[0], "a plant",
        None, None, "cover", 1, "fast", int(config["attempts"]), True, _Live())
    return run, calls


def test_when_no_try_is_good_enough_there_is_no_result(monkeypatch):
    from src import images_page

    run, calls = _generate_directly(monkeypatch, [VERDICT_LOW, VERDICT_MISSING, VERDICT_LOW],
                                    max_tries=3, attempts=2)
    with pytest.raises(images_page.NotGoodEnough, match="None of the 3 tries"):
        run()
    assert calls == [1, 2, 3]                       # stopped at the cap


def test_the_lowest_score_kept_is_a_setting(monkeypatch):
    run, calls = _generate_directly(monkeypatch, [VERDICT_LOW], min_score=6, attempts=1)
    result = run()
    assert len(result["attempts"]) == 1 and result["discarded"] == 0


def test_without_the_checker_every_attempt_is_made(images_app):
    app, state = _ready_page(images_app)
    app.number_input(key="img_attempts").set_value(2)
    app.toggle(key="img_check").set_value(False)
    app.radio(key="img_quality").set_value("Best (slower)")
    app.button(key="img_generate").click().run()
    result = app.session_state.img_results[0]
    assert len(state["calls"]) == 2 and state["judged"] == [] and result["chosen"] == 0
    assert state["qualities"] == ["best", "best"] and "best quality" in result["label"]


def test_page_pastes_a_picture_without_the_service(images_app, monkeypatch):
    make, state = images_app
    from src import images_page

    monkeypatch.setattr(images_page, "_open", lambda upload, limit: (
        (Image.new("RGB", (50, 50), (0, 255, 0)), "") if upload is not None else (None, "")))
    app = make()
    _load_picture(app)
    state["mask"] = mask_with((100, 100, 199, 199))
    app.run()
    app.radio(key="img_mode").set_value("Replace with another picture").run()
    # AppTest cannot upload a file: the reference comes from the patched _open,
    # so stand in an "upload" for the reference box.
    monkeypatch.setattr(images_page.st, "file_uploader",
                        lambda label, **k: object() if "masked area" in label else None)
    app.run()
    app.radio(key="img_method").set_value("Paste it exactly").run()
    app.button(key="img_generate").click().run()
    assert not app.exception
    result = Image.open(io.BytesIO(app.session_state.img_results[0]["png"]))
    assert result.getpixel((150, 150)) == (0, 255, 0)
    assert result.getpixel((300, 250)) == picture().getpixel((300, 250))
    assert state["calls"] == []                                # no model used


def test_page_needs_its_permission(images_app):
    from conftest import user_record
    from src.security import users

    make, _ = images_app
    data = users.load()
    data["users"]["ana"] = users._normal_user(user_record(permissions=["power_bi"]))
    users.save(data)
    app = make()
    app.session_state["auth_user"] = "ana"
    app.run()
    assert app.session_state.view == "chat" and not app.exception
    assert "nav_images" not in {b.key for b in app.button}


def test_several_results_are_offered_to_pick_from(images_app):
    app, state = _ready_page(images_app)
    # Two results wanted: the loop goes on after the first pass until a second
    # one passes, then offers the two best side by side.
    state["verdicts"] = [VERDICT_GOOD, VERDICT_MISSING, VERDICT_HALO,
                         {**VERDICT_GOOD, "score": 10}]
    app.number_input(key="img_attempts").set_value(5)
    app.number_input(key="img_choices").set_value(2)
    app.button(key="img_generate").click().run()
    assert not app.exception
    result = app.session_state.img_results[0]
    # The missing one was thrown away: kept are tries 1, 3 and 4.
    assert len(state["calls"]) == 4 and len(result["attempts"]) == 3
    assert result["options"] == [2, 0] and result["chosen"] == 2
    # Pick the other one from the grid shown above the result.
    app.button(key="img_pick_0_0").click().run()
    result = app.session_state.img_results[0]
    assert result["chosen"] == 0 and result["png"] == result["attempts"][0]["png"]


def test_choices_without_the_checker_make_at_least_that_many(images_app):
    app, state = _ready_page(images_app)
    app.number_input(key="img_attempts").set_value(1)
    app.number_input(key="img_choices").set_value(3)
    app.toggle(key="img_check").set_value(False)
    app.button(key="img_generate").click().run()
    result = app.session_state.img_results[0]
    assert len(state["calls"]) == 3 and result["options"] == [0, 1, 2]
    assert app.button(key="img_pick_0_2") is not None


def test_fill_hole_uses_only_the_surroundings():
    from imagegen import regions

    image = Image.new("RGB", (200, 100), (0, 0, 255))
    image.paste((255, 0, 0), (0, 0, 100, 100))          # red left half, blue right
    image.paste((0, 255, 0), (80, 30, 120, 70))         # the old object: green
    hole = mask_with((70, 20, 130, 80), size=(200, 100))
    filled = regions.fill_hole(image, hole)
    # Nothing green is left; outside the hole nothing changed; the hole takes
    # the colour of the side it is on.
    assert all(filled.getpixel((x, y))[1] < 40 for x in range(70, 131, 5)
               for y in range(20, 81, 5))
    assert filled.getpixel((10, 10)) == (255, 0, 0) and filled.getpixel((190, 90)) == (0, 0, 255)
    assert filled.getpixel((72, 50))[0] > filled.getpixel((72, 50))[2]
    assert filled.getpixel((128, 50))[2] > filled.getpixel((128, 50))[0]


def test_clear_first_wipes_the_area_and_widens_it(images_app):
    app, state = _ready_page(images_app)
    app.number_input(key="img_attempts").set_value(1)
    app.toggle(key="img_check").set_value(False)
    app.toggle(key="img_clear").set_value(True)
    app.button(key="img_generate").click().run()
    assert not app.exception
    # No extra model pass: one edit, on a mask grown by the margin (16 px)
    # and a picture whose masked area was refilled from its surroundings.
    assert len(state["calls"]) == 1
    sent_image, sent_mask = state["sent"][0]
    left, top, right, bottom = sent_mask.getbbox()
    assert left <= 100 - 14 and right >= 200 + 14
    result = app.session_state.img_results[0]
    assert result["cleared"]
    assert any("after clearing" in e.label for e in app.expander)


def test_clear_is_not_offered_for_an_exact_paste(images_app):
    app, state = _ready_page(images_app)
    app.radio(key="img_mode").set_value("Replace with another picture").run()
    app.radio(key="img_method").set_value("Paste it exactly").run()
    assert not [t for t in app.toggle if t.key == "img_clear"]


def _texture(size, seed=3):
    import random

    rng = random.Random(seed)
    image = Image.new("L", size)
    image.putdata([rng.randrange(256) for _ in range(size[0] * size[1])])
    return image.convert("RGB")


def test_match_detail_softens_a_sharper_picture_to_the_base():
    from imagegen import regions

    base = regions.soften(_texture((300, 200)), 0.3)          # a soft, upscaled-looking base
    sharp = _texture((600, 600), seed=5)                       # a crisp, larger picture
    mask = mask_with((100, 50, 200, 150), size=(300, 200))
    info = {}
    result = regions.paste_reference(base, sharp, mask, feather=0, match=True, info=info)
    assert info["detail"] < 0.6
    inside = result.crop((110, 60, 190, 140))
    around = base.crop((0, 0, 90, 200))
    assert regions._detail(inside) <= regions._detail(around) * 1.15
    # Without matching it stays far sharper than the base.
    plain = regions.paste_reference(base, sharp, mask, feather=0)
    assert regions._detail(plain.crop((110, 60, 190, 140))) > regions._detail(around) * 1.5


def test_match_detail_leaves_an_already_soft_or_unmeasurable_picture_alone():
    from imagegen import regions

    sharp_base = _texture((300, 200))
    soft = regions.soften(_texture((100, 100), seed=5), 0.3)
    mask = mask_with((100, 50, 200, 150), size=(300, 200))
    info = {}
    regions.paste_reference(sharp_base, soft, mask, match=True, info=info)
    assert info["detail"] == 1.0                        # never sharpened
    plain_wall = Image.new("RGB", (300, 200), (200, 200, 200))
    info = {}
    regions.paste_reference(plain_wall, _texture((100, 100)), mask, match=True, info=info)
    assert info["detail"] == 1.0                        # nothing to measure around it


def test_page_paste_reports_the_softening(images_app, monkeypatch):
    make, state = images_app
    from imagegen import regions
    from src import images_page

    sharp = _texture((400, 400), seed=9)
    monkeypatch.setattr(images_page, "_open", lambda upload, limit: (
        (sharp, "") if upload is not None else (None, "")))
    app = make()
    soft = regions.soften(_texture((400, 300)), 0.3)
    buffer = io.BytesIO()
    soft.save(buffer, format="PNG")
    app.session_state["img_source"] = {"png": buffer.getvalue(), "id": "soft",
                                       "origin": "upload"}
    state["mask"] = mask_with((100, 100, 199, 199))
    app.run()
    app.radio(key="img_mode").set_value("Replace with another picture").run()
    monkeypatch.setattr(images_page.st, "file_uploader",
                        lambda *a, **k: object() if "Picture to put" in a[0] else None)
    app.run()
    app.radio(key="img_method").set_value("Paste it exactly").run()
    assert app.toggle(key="img_match").value is True
    app.button(key="img_generate").click().run()
    assert not app.exception
    assert "softened to" in app.session_state.img_results[0]["label"]


def test_a_cut_off_checker_answer_is_salvaged(monkeypatch):
    from src import image_judge

    config = app_settings.defaults()["images"]
    # Problems repeated until the token cap, but the verdict fields came first.
    cut = ('{"done": true, "extra_objects": false, "halo": true, "distorted": false, '
           '"score": 5, "problems": ["the plant is not ' + "very " * 200)
    sent = _judge_with(monkeypatch, cut)
    verdict = image_judge.judge(config, picture(), mask_with((100, 100, 150, 150)), "x")
    assert verdict["halo"] and verdict["score"] == 5 and not image_judge.passed(verdict, 1)
    assert sent[0]["payload"]["options"]["num_predict"] == image_judge.MAX_TOKENS
    # Cut off before the verdict fields: no verdict.
    _judge_with(monkeypatch, '{"problems": ["the plant ' + "is " * 300)
    with pytest.raises(image_judge.JudgeError, match="no verdict"):
        image_judge.judge(config, picture(), mask_with((100, 100, 150, 150)), "x")


def test_one_failed_check_does_not_stop_checking(images_app, monkeypatch):
    from src import image_judge

    app, state = _ready_page(images_app)
    outcomes = [image_judge.JudgeError("The checker gave no verdict."), VERDICT_GOOD]

    def judge(config, result, mask, request, reference=None, original=None):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(image_judge, "judge", judge)
    app.button(key="img_generate").click().run()
    result = app.session_state.img_results[0]
    # The unchecked first try was thrown away; the second passed.
    assert len(state["calls"]) == 2 and result["passed"] and len(result["attempts"]) == 1
    assert result["discarded"] == 1


def test_a_checker_that_keeps_failing_stops_the_run(monkeypatch):
    from src import image_judge, images_page

    error = image_judge.JudgeError("The checker gave no verdict.")
    run, calls = _generate_directly(monkeypatch, [error, error])
    with pytest.raises(images_page.service.ImageServiceError, match="failed twice"):
        run()
    assert len(calls) == 2
