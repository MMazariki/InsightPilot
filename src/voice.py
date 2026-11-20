"""Local speech-to-text for the chat box.

The browser records a question with the microphone button in the chat input
(``st.chat_input(accept_audio=True)``) and Streamlit hands it over as a WAV
file. This module turns that WAV into text on this computer with whisper.cpp
(``pywhispercpp``). Nothing is sent to a cloud service.

Languages: English and Arabic. With a multilingual model (``medium-q5_0``)
and language "auto", the clip's language is detected first (only English
or Arabic can win) and transcribed with that language's vocabulary hint.

Speed (i5-9400F, CPU only, 5.5 s question, measured 2026-11-20): whisper's
encoder always works on a 30 s window, so the window is cut to the clip's
length (``audio_ctx``): medium-q5_0 ~3 s per pass instead of ~11 s, so ~6 s
with detection. Turbo models garble text with a cut window, so they keep
the full one (large-v3-turbo-q5_0: ~18 s per pass). Arabic text then goes through ``src/arabic.py`` like a typed Arabic
question. An English-only model (``*.en``) always transcribes English.

It has no Streamlit import so it can be unit-tested on its own.
"""

import io
import json
import os
import re
import threading
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models"
MODEL_SCHEMA_FILE = ROOT / "evaluation" / "semantic_model_schema.json"
VALUE_CATALOG_FILE = ROOT / "evaluation" / "semantic_value_catalog.json"

DEFAULT_MODEL = "medium-q5_0"
FULL_WINDOW = 1500          # encoder frames in whisper's 30 s window (20 ms each)
WINDOW_MARGIN = 64
DEFAULT_LANGUAGE = "auto"
LANGUAGES = ("auto", "en", "ar")
SAMPLE_RATE = 16000
MIN_SECONDS = 0.4
MAX_SECONDS = 30.0
PROMPT_MAX_CHARS = 600
# The decoder reads the hint before every clip: with medium-q5_0 a 515
# character hint took 17.5 s against 3.6 s for 200 characters (2026-11-20).
# Small English-only models read the long one in well under a second.
LARGE_MODEL_PROMPT_CHARS = 200
SILENCE_PEAK = 0.01      # loudest sample below 1% of full scale = no speech
TARGET_PEAK = 0.9
MAX_GAIN = 30.0

# Catalog columns whose values are worth teaching the recogniser.
PROMPT_VALUE_COLUMNS = (
    "FactSales[Channel]",
    "DimStore[StoreType]",
    "DimStore[Region]",
    "DimStore[City]",
    "DimProduct[Category]",
    "DimCustomer[CustomerSegment]",
    "FactSales[PaymentMethod]",
)

_NON_SPEECH = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_SPACES = re.compile(r"\s+")


class VoiceError(Exception):
    """A problem the user should be told about, in plain language."""


def is_available():
    """True if the speech-to-text package is installed."""

    try:
        import pywhispercpp.model  # noqa: F401
    except Exception:
        return False
    return True


def model_name():
    return os.environ.get("INSIGHTPILOT_VOICE_MODEL", "").strip() or DEFAULT_MODEL


def language_setting():
    """INSIGHTPILOT_VOICE_LANGUAGE: auto (English or Arabic), en or ar."""

    value = os.environ.get("INSIGHTPILOT_VOICE_LANGUAGE", "").strip().lower()
    return value if value in LANGUAGES else DEFAULT_LANGUAGE


def is_english_only(name):
    """True for whisper models trained on English only ("base.en", "small.en-q5_1")."""

    return ".en" in str(name).split("/")[-1]


def encoder_window(name, seconds):
    """``audio_ctx`` for a clip: its length plus a margin, or 0 (the full
    30 s window) for turbo models, which garble text with a shorter one."""

    if "turbo" in str(name):
        return 0
    return min(FULL_WINDOW, int(seconds * 50) + WINDOW_MARGIN)


def autosend_enabled():
    """INSIGHTPILOT_VOICE_AUTOSEND=1 runs the heard question immediately."""

    value = os.environ.get("INSIGHTPILOT_VOICE_AUTOSEND", "").strip().lower()
    return value in ("1", "true", "yes", "on")


def split_submission(value):
    """Return ``(text, audio_bytes)`` from an ``st.chat_input`` result.

    With ``accept_audio=True`` the widget returns a ``ChatInputValue`` (with
    ``.text`` and ``.audio``) even for typed questions; without it, a plain
    string. ``None`` means nothing was submitted.
    """

    if value is None:
        return "", None
    if isinstance(value, str):
        return value.strip(), None
    text = (getattr(value, "text", "") or "").strip()
    audio = getattr(value, "audio", None)
    data = audio.getvalue() if audio is not None else None
    return text, (data or None)


def decode_wav(data):
    """WAV bytes -> mono float32 samples at 16 kHz in [-1, 1]."""

    try:
        with wave.open(io.BytesIO(data)) as reader:
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            rate = reader.getframerate()
            frames = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError) as exc:
        raise VoiceError("The recording could not be read. Please try again.") from exc

    if width == 2:
        samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        samples = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif width == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise VoiceError("The recording format is not supported. Please try again.")

    if channels > 1:
        samples = samples[: len(samples) // channels * channels]
        samples = samples.reshape(-1, channels).mean(axis=1)

    if rate != SAMPLE_RATE and len(samples):
        target = int(round(len(samples) * SAMPLE_RATE / rate))
        positions = np.linspace(0, len(samples) - 1, num=max(target, 1))
        samples = np.interp(positions, np.arange(len(samples)), samples)

    samples = np.ascontiguousarray(samples, dtype=np.float32)
    seconds = len(samples) / SAMPLE_RATE
    if seconds < MIN_SECONDS:
        raise VoiceError(
            "That recording was too short. Speak a little longer and try again."
        )
    if seconds > MAX_SECONDS:
        raise VoiceError(
            f"That recording was longer than {int(MAX_SECONDS)} seconds. "
            "Please ask one short question."
        )
    return samples


def prompt_limit(name):
    """Hint length for a model: long for tiny/base, short for the rest."""

    base = str(name).split("/")[-1]
    return PROMPT_MAX_CHARS if base.startswith(("tiny", "base")) else LARGE_MODEL_PROMPT_CHARS


def shorten(prompt, limit):
    """Cut a comma-separated hint at the last whole term within ``limit``."""

    if len(prompt) <= limit:
        return prompt
    cut = max(prompt.rfind(",", 0, limit), prompt.rfind("،", 0, limit))
    return (prompt[:cut] if cut > 0 else prompt[:limit]).rstrip() + "."


def vocabulary_prompt(schema_file=MODEL_SCHEMA_FILE, catalog_file=VALUE_CATALOG_FILE,
                      max_chars=PROMPT_MAX_CHARS):
    """A short hint listing measure names and common values.

    whisper.cpp uses it to spell domain words correctly ("Riyadh", "Click &
    Collect", "Net Sales"). Missing files just give a shorter prompt.
    """

    terms = []
    try:
        model = json.loads(Path(schema_file).read_text(encoding="utf-8-sig"))
        for table in model.get("Tables", []):
            terms.extend(m["Name"] for m in table.get("Measures", []))
    except (OSError, ValueError, KeyError):
        pass
    try:
        catalog = json.loads(Path(catalog_file).read_text(encoding="utf-8-sig"))
        columns = catalog.get("columns", {})
        for column in PROMPT_VALUE_COLUMNS:
            terms.extend(str(v) for v in columns.get(column, []))
    except (OSError, ValueError):
        pass

    prompt = "Retail sales questions."
    seen = set()
    for term in terms:
        if term in seen:
            continue
        candidate = f"{prompt} {term},"
        if len(candidate) > max_chars:
            break
        seen.add(term)
        prompt = candidate
    return prompt.rstrip(",") + ("." if seen else "")


# Arabic spelling of the words a question is likely to contain, plus the
# English measure names Saudi speakers often say as they are.
ARABIC_PROMPT = (
    "أسئلة عن المبيعات: صافي المبيعات، إجمالي الربح، الهدف، الطلبات، الفروع، "
    "الرياض، جدة، الدمام، الخبر، مكة، المدينة المنورة، أبها، بريدة، حائل، "
    "تبوك، التوصيل، رمضان، Net Sales، هامش الربح، الوحدات المباعة، "
    "متوسط قيمة الطلب، المنطقة، الفئة، العلامة التجارية، طريقة الدفع، "
    "العملاء، عيد الفطر، الربع الأول، الشهر الماضي، السنة الماضية."
)


def clean_transcript(text):
    """Drop non-speech markers such as ``[BLANK_AUDIO]`` and tidy spaces.

    Output with no letter or digit at all (whisper writes ". . ." for a
    near-silent clip) counts as nothing heard.
    """

    text = _NON_SPEECH.sub(" ", text or "")
    text = _SPACES.sub(" ", text).strip()
    return text if any(character.isalnum() for character in text) else ""


def prepare_audio(samples):
    """Reject near-silent clips and bring quiet ones up to a normal level.

    Returns ``(samples, peak)``. A webcam or laptop microphone often records
    at a few percent of full scale, which whisper transcribes poorly; scaling
    the clip so its loudest point is near full scale fixes that. A clip whose
    loudest point is below ``SILENCE_PEAK`` holds no usable speech: usually
    the browser is recording from the wrong device.
    """

    peak = float(np.abs(samples).max()) if len(samples) else 0.0
    if peak < SILENCE_PEAK:
        raise VoiceError(
            "The recording was silent. The browser is probably listening to "
            "the wrong microphone: click the icon at the left of the address "
            "bar, open the microphone setting, choose your real microphone, "
            "and try again."
        )
    gain = min(TARGET_PEAK / peak, MAX_GAIN)
    if gain > 1.0:
        samples = np.ascontiguousarray(samples * gain, dtype=np.float32)
    return samples, peak


class Transcriber:
    """Loads the whisper.cpp model once and transcribes one clip at a time."""

    def __init__(self, name=None, models_dir=MODELS_DIR, prompt=None, engine=None,
                 language=None, arabic_prompt=None):
        self.name = name or model_name()
        self.models_dir = Path(models_dir)
        limit = prompt_limit(self.name)
        self.prompt = vocabulary_prompt(max_chars=limit) if prompt is None else prompt
        self.arabic_prompt = (shorten(ARABIC_PROMPT, limit) if arabic_prompt is None
                              else arabic_prompt)
        language = language or language_setting()
        # An English-only model cannot hear Arabic: it always writes English.
        self.language = "en" if is_english_only(self.name) else language
        self.last_language = None
        self._engine = engine          # injectable for tests
        self._lock = threading.Lock()

    def _load(self):
        if self._engine is None:
            try:
                from pywhispercpp.model import Model
            except Exception as exc:
                raise VoiceError(
                    "Voice input is not installed on this computer."
                ) from exc
            self.models_dir.mkdir(parents=True, exist_ok=True)
            try:
                # Downloads ggml-<name>.bin into models/ on first use (~550 MB
                # for large-v3-turbo-q5_0, 141 MB for base.en), then works
                # offline.
                self._engine = Model(
                    self.name,
                    models_dir=str(self.models_dir),
                    n_threads=max(1, min(6, os.cpu_count() or 4)),
                    print_realtime=False,
                    print_progress=False,
                    redirect_whispercpp_logs_to=None,
                )
            except Exception as exc:
                raise VoiceError(
                    "The voice model could not be loaded. Check the internet "
                    "connection for the first download, then try again."
                ) from exc
            # Language detection reuses the encoder window of the last
            # transcription (whisper.cpp keeps it in its state), so only the
            # session's first detection is a full 30 s pass (~11 s with
            # medium-q5_0). A warm-up clip to shorten it made every later
            # question come out twice (2026-11-20), so there is none.
        return self._engine

    def detect_language(self, engine, samples):
        """"en" or "ar", whichever whisper finds more likely for the clip.

        Only these two are compared: a short Arabic clip is sometimes
        detected as Persian or Urdu, and an accented English one as another
        language, which would then be transcribed in that language."""

        try:
            _, probabilities = engine.auto_detect_language(samples)
        except Exception:           # detection is a hint; English if it fails
            return "en"
        english = float(probabilities.get("en", 0.0))
        arabic = float(probabilities.get("ar", 0.0))
        return "ar" if arabic > english else "en"

    def transcribe(self, samples, hints=()):
        """``hints``: names to add to the vocabulary hint for this clip (the
        Documents page passes the folder's names), within the hint length
        for the model."""

        with self._lock:
            engine = self._load()
            language = self.language
            if language == "auto":
                language = self.detect_language(engine, samples)
            self.last_language = language
            prompt = self.arabic_prompt if language == "ar" else self.prompt
            if hints:
                separator = "، " if language == "ar" else ", "
                prompt = shorten(prompt.rstrip(".") + ": " + separator.join(hints),
                                 prompt_limit(self.name))
            # One short question: one segment, and no text carried over
            # from the previous clip.
            params = {"language": language, "initial_prompt": prompt,
                      "single_segment": True, "no_context": True}
            window = encoder_window(self.name, len(samples) / SAMPLE_RATE)
            if window:
                params["audio_ctx"] = window
            try:
                segments = engine.transcribe(samples, **params)
            except Exception as exc:
                raise VoiceError("The recording could not be transcribed.") from exc
        return clean_transcript(" ".join(s.text for s in segments))


def transcribe_wav(data, transcriber, hints=()):
    """WAV bytes -> question text. Raises ``VoiceError`` with a user message.
    ``hints``: extra names for the vocabulary hint (see ``Transcriber``)."""

    try:
        samples = decode_wav(data)
    except VoiceError as exc:
        print(f"[VOICE] clip rejected ({len(data)} bytes): {exc}", flush=True)
        raise
    seconds = len(samples) / SAMPLE_RATE
    try:
        samples, peak = prepare_audio(samples)
    except VoiceError:
        print(f"[VOICE] clip {seconds:.1f}s was silent", flush=True)
        raise
    text = transcriber.transcribe(samples, hints) if hints else transcriber.transcribe(samples)
    # Levels and length only; what was said is never logged.
    print(f"[VOICE] clip {seconds:.1f}s peak={peak:.3f} -> "
          f"{len(text)} characters, language "
          f"{getattr(transcriber, 'last_language', None)}", flush=True)
    if not text:
        raise VoiceError(
            "I couldn't hear a question in that recording. Check the "
            "microphone and try again."
        )
    return text
