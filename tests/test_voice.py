import io
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from src import voice


def make_wav(seconds=1.0, rate=16000, channels=1, width=2, amplitude=0.2):
    count = int(seconds * rate)
    tone = np.sin(2 * np.pi * 220 * np.arange(count) / rate) * amplitude
    if width == 2:
        pcm = (tone * 32767).astype(np.int16)
    elif width == 4:
        pcm = (tone * 2147483647).astype(np.int32)
    else:
        pcm = (tone * 127 + 128).astype(np.uint8)
    pcm = np.repeat(pcm[:, None], channels, axis=1)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(pcm.tobytes())
    return buffer.getvalue()


class FakeEngine:
    def __init__(self, texts):
        self.texts = texts
        self.calls = []

    def transcribe(self, samples, **params):
        self.calls.append((samples, params))
        return [SimpleNamespace(text=t) for t in self.texts]


class FakeUpload:
    def __init__(self, data):
        self._data = data

    def getvalue(self):
        return self._data


# ---- split_submission ------------------------------------------------

def test_split_submission_none_and_plain_string():
    assert voice.split_submission(None) == ("", None)
    assert voice.split_submission("  Net sales by region  ") == (
        "Net sales by region", None)


def test_split_submission_chat_input_value_shapes():
    typed = SimpleNamespace(text=" Units by brand ", audio=None)
    assert voice.split_submission(typed) == ("Units by brand", None)
    spoken = SimpleNamespace(text="", audio=FakeUpload(b"RIFF"))
    assert voice.split_submission(spoken) == ("", b"RIFF")
    empty_audio = SimpleNamespace(text="hi", audio=FakeUpload(b""))
    assert voice.split_submission(empty_audio) == ("hi", None)


# ---- decode_wav ------------------------------------------------------

def test_decode_wav_16k_mono():
    samples = voice.decode_wav(make_wav(1.0))
    assert samples.dtype == np.float32 and len(samples) == 16000
    assert 0.15 < float(np.abs(samples).max()) <= 0.21


@pytest.mark.parametrize("rate,channels,width", [
    (48000, 1, 2), (44100, 2, 2), (16000, 2, 4), (8000, 1, 1),
])
def test_decode_wav_converts_other_formats(rate, channels, width):
    samples = voice.decode_wav(
        make_wav(1.0, rate=rate, channels=channels, width=width))
    assert samples.dtype == np.float32
    assert abs(len(samples) - 16000) <= 2
    assert float(np.abs(samples).max()) <= 1.0


def test_decode_wav_rejects_bad_input():
    with pytest.raises(voice.VoiceError, match="could not be read"):
        voice.decode_wav(b"not a wav file")
    with pytest.raises(voice.VoiceError, match="too short"):
        voice.decode_wav(make_wav(0.1))
    with pytest.raises(voice.VoiceError, match="longer than 30"):
        voice.decode_wav(make_wav(31.0))


# ---- clean_transcript ------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (" Show  Net Sales by region. ", "Show Net Sales by region."),
    ("[BLANK_AUDIO]", ""),
    ("[sound of a machine running]", ""),
    ("(music) Units sold by brand [noise]", "Units sold by brand"),
    ("", ""),
    (None, ""),
])
def test_clean_transcript(raw, expected):
    assert voice.clean_transcript(raw) == expected


# ---- vocabulary_prompt -----------------------------------------------

def test_vocabulary_prompt_uses_model_terms_and_is_bounded():
    prompt = voice.vocabulary_prompt()
    assert prompt.startswith("Retail sales questions.")
    assert "Net Sales" in prompt and "Gross Profit" in prompt
    assert "Riyadh" in prompt
    assert len(prompt) <= voice.PROMPT_MAX_CHARS


def test_vocabulary_prompt_survives_missing_files(tmp_path):
    prompt = voice.vocabulary_prompt(
        tmp_path / "none.json", tmp_path / "none2.json")
    assert prompt == "Retail sales questions."


# ---- Transcriber / transcribe_wav ------------------------------------

def test_transcriber_passes_prompt_and_cleans_output():
    engine = FakeEngine([" Show Net Sales", " by region. ", "[BLANK_AUDIO]"])
    transcriber = voice.Transcriber(name="base.en", prompt="hint", engine=engine)
    assert voice.transcribe_wav(make_wav(1.0), transcriber) == (
        "Show Net Sales by region.")
    samples, params = engine.calls[0]
    assert samples.dtype == np.float32
    assert params == {"language": "en", "initial_prompt": "hint", "audio_ctx": 114,
                      "single_segment": True, "no_context": True}


def test_transcribe_wav_reports_silence():
    transcriber = voice.Transcriber(
        prompt="", engine=FakeEngine(["[BLANK_AUDIO]"]))
    with pytest.raises(voice.VoiceError, match="couldn't hear"):
        voice.transcribe_wav(make_wav(1.0), transcriber)


def test_transcriber_wraps_engine_failure():
    class Broken:
        def transcribe(self, samples, **params):
            raise RuntimeError("boom")

    transcriber = voice.Transcriber(prompt="", engine=Broken())
    with pytest.raises(voice.VoiceError, match="could not be transcribed"):
        voice.transcribe_wav(make_wav(1.0), transcriber)


# ---- settings --------------------------------------------------------

def test_settings_from_environment(monkeypatch):
    monkeypatch.delenv("INSIGHTPILOT_VOICE_MODEL", raising=False)
    monkeypatch.delenv("INSIGHTPILOT_VOICE_AUTOSEND", raising=False)
    monkeypatch.delenv("INSIGHTPILOT_VOICE_LANGUAGE", raising=False)
    assert voice.model_name() == "medium-q5_0"
    assert voice.language_setting() == "auto"
    assert voice.autosend_enabled() is False
    monkeypatch.setenv("INSIGHTPILOT_VOICE_MODEL", "small.en")
    monkeypatch.setenv("INSIGHTPILOT_VOICE_AUTOSEND", "1")
    assert voice.model_name() == "small.en"
    assert voice.autosend_enabled() is True


# ---- quiet and silent recordings -------------------------------------

@pytest.mark.parametrize("raw", [". . .", "...", " . ", "?!", "-"])
def test_punctuation_only_output_counts_as_nothing_heard(raw):
    assert voice.clean_transcript(raw) == ""


def test_silent_recording_points_at_the_microphone_choice():
    transcriber = voice.Transcriber(prompt="", engine=FakeEngine(["hello"]))
    with pytest.raises(voice.VoiceError, match="wrong microphone"):
        voice.transcribe_wav(make_wav(1.0, amplitude=0.001), transcriber)
    assert transcriber._engine.calls == []  # the model is not even run


def test_quiet_recording_is_amplified_before_transcription():
    engine = FakeEngine(["Net sales by region"])
    transcriber = voice.Transcriber(prompt="", engine=engine)
    voice.transcribe_wav(make_wav(1.0, amplitude=0.03), transcriber)
    samples, _ = engine.calls[0]
    assert 0.85 < float(np.abs(samples).max()) <= 0.91


def test_loud_recording_is_left_alone():
    samples = voice.decode_wav(make_wav(1.0, amplitude=0.95))
    prepared, peak = voice.prepare_audio(samples)
    assert prepared is samples and peak > 0.9


def test_dots_from_the_model_are_reported_as_not_heard():
    transcriber = voice.Transcriber(prompt="", engine=FakeEngine([". . ."]))
    with pytest.raises(voice.VoiceError, match="couldn't hear"):
        voice.transcribe_wav(make_wav(1.0), transcriber)


# ---- English and Arabic ----------------------------------------------

class DetectingEngine(FakeEngine):
    def __init__(self, texts, en, ar, fail=False):
        super().__init__(texts)
        self.probabilities = {"en": en, "ar": ar, "fa": 0.9}
        self.fail = fail

    def auto_detect_language(self, samples):
        if self.fail:
            raise RuntimeError("no detection")
        return ("fa", 0.9), self.probabilities


def test_auto_picks_arabic_with_the_arabic_hint():
    engine = DetectingEngine([" كم صافي المبيعات"], en=0.02, ar=0.05)
    transcriber = voice.Transcriber(name="large-v3-turbo-q5_0", prompt="hint",
                                    arabic_prompt="تلميح", engine=engine,
                                    language="auto")
    assert voice.transcribe_wav(make_wav(1.0), transcriber) == "كم صافي المبيعات"
    # Persian scored higher but only English and Arabic are compared.
    assert engine.calls[0][1]["language"] == "ar"
    assert engine.calls[0][1]["initial_prompt"] == "تلميح"
    assert transcriber.last_language == "ar"


def test_auto_picks_english_and_falls_back_to_it():
    engine = DetectingEngine([" Net Sales"], en=0.6, ar=0.1)
    transcriber = voice.Transcriber(name="large-v3-turbo-q5_0", prompt="hint",
                                    engine=engine, language="auto")
    voice.transcribe_wav(make_wav(1.0), transcriber)
    assert engine.calls[0][1]["language"] == "en"
    assert engine.calls[0][1]["initial_prompt"] == "hint"
    engine = DetectingEngine([" Net Sales"], en=0, ar=1, fail=True)
    transcriber = voice.Transcriber(name="large-v3-turbo-q5_0", prompt="hint",
                                    engine=engine, language="auto")
    voice.transcribe_wav(make_wav(1.0), transcriber)
    assert engine.calls[0][1]["language"] == "en"


def test_fixed_language_skips_detection():
    engine = DetectingEngine([" نص"], en=1, ar=0, fail=True)
    transcriber = voice.Transcriber(name="large-v3-turbo-q5_0", prompt="hint",
                                    arabic_prompt="تلميح", engine=engine,
                                    language="ar")
    voice.transcribe_wav(make_wav(1.0), transcriber)
    assert engine.calls[0][1]["language"] == "ar"
    assert engine.calls[0][1]["initial_prompt"] == "تلميح"


def test_english_only_models_always_transcribe_english():
    assert voice.is_english_only("base.en") and voice.is_english_only("small.en-q5_1")
    assert not voice.is_english_only("large-v3-turbo-q5_0")
    engine = DetectingEngine([" Net Sales"], en=0, ar=1)
    transcriber = voice.Transcriber(name="base.en", prompt="hint", engine=engine,
                                    language="auto")
    voice.transcribe_wav(make_wav(1.0), transcriber)
    assert engine.calls[0][1]["language"] == "en"
    assert engine.calls[0][1]["initial_prompt"] == "hint"


def test_unknown_language_setting_means_auto(monkeypatch):
    monkeypatch.setenv("INSIGHTPILOT_VOICE_LANGUAGE", "fr")
    assert voice.language_setting() == "auto"
    monkeypatch.setenv("INSIGHTPILOT_VOICE_LANGUAGE", "AR")
    assert voice.language_setting() == "ar"


def test_hints_are_short_for_larger_models():
    assert voice.prompt_limit("base.en") == voice.PROMPT_MAX_CHARS
    assert voice.prompt_limit("medium-q5_0") == voice.LARGE_MODEL_PROMPT_CHARS
    transcriber = voice.Transcriber(name="medium-q5_0", engine=FakeEngine([]))
    assert len(transcriber.prompt) <= voice.LARGE_MODEL_PROMPT_CHARS
    assert len(transcriber.arabic_prompt) <= voice.LARGE_MODEL_PROMPT_CHARS
    assert "صافي المبيعات" in transcriber.arabic_prompt
    assert transcriber.arabic_prompt.endswith(".")
    assert voice.shorten("a, b, c, d", 6) == "a, b."
    assert voice.shorten("short", 50) == "short"


def test_encoder_window_fits_the_clip_except_for_turbo_models():
    assert voice.encoder_window("medium-q5_0", 5.5) == 5.5 * 50 + 64
    assert voice.encoder_window("small-q5_1", 60) == voice.FULL_WINDOW
    assert voice.encoder_window("large-v3-turbo-q5_0", 5.5) == 0
    engine = FakeEngine([" Net Sales"])
    transcriber = voice.Transcriber(name="medium-q5_0", prompt="hint",
                                    engine=engine, language="en")
    voice.transcribe_wav(make_wav(2.0), transcriber)
    assert engine.calls[0][1] == {"language": "en", "initial_prompt": "hint",
                                  "audio_ctx": 164, "single_segment": True,
                                  "no_context": True}
