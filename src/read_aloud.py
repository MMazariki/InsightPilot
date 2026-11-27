"""A "Read aloud" button that speaks a text with the browser's own voices.

Uses the Web Speech API (``speechSynthesis``): nothing to install, works
offline. Local voices (the Windows voices) are preferred, so the text stays
on this computer; a network voice is used only if the browser has no local
voice in the answer's language. An answer that is mostly Arabic is spoken
with an Arabic voice (or the button says none is installed). Long texts are
spoken sentence by sentence (one long utterance stops after about 15
seconds in Chromium browsers).
"""

import json
import re

import streamlit.components.v1 as components


def speakable(text):
    """Text without citation marks and Markdown, for speaking."""

    text = re.sub(r"\[\d+\]", "", str(text or ""))
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[*_#>]+", "", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = re.sub(r"\s*\n\s*", ". ", text)
    text = re.sub(r"\.\s*\.", ".", text)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def sentences(text):
    # Arabic question mark, semicolon and comma end sentences too.
    parts = re.split(r"(?<=[.!?;:؟؛])\s+", speakable(text))
    return [p for p in parts if p.strip()]


_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")


def language(text):
    """"ar" when the text is mostly Arabic letters, else "en"."""

    text = str(text or "")
    return "ar" if len(_ARABIC.findall(text)) > len(_LATIN.findall(text)) else "en"


_TEMPLATE = """
<style>
  body { margin: 0; font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif; }
  button {
    display: inline-flex; align-items: center; gap: 6px;
    background: __BG__; color: __BLUE__; border: 1px solid __LINE__; border-radius: 8px;
    padding: 5px 12px; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  button:hover { border-color: __BLUE__; }
  button.on { background: __ON__; border-color: __BLUE__; }
  button:disabled { color: __FAINT__; cursor: not-allowed; }
  .note { font-size: 12px; color: __MUTED__; margin-left: 8px; }
</style>
<button id="b" type="button"><span id="i">&#128266;</span><span id="t">Read aloud</span></button>
<span class="note" id="n"></span>
<script>
(function () {
  const parts = __PARTS__;
  const id = __ID__;
  let synth = null;
  try { synth = window.parent.speechSynthesis; } catch (e) {}
  synth = synth || window.speechSynthesis;
  const button = document.getElementById("b");
  const label = document.getElementById("t");
  const icon = document.getElementById("i");
  const note = document.getElementById("n");
  if (!synth || !window.SpeechSynthesisUtterance) {
    button.disabled = true; note.textContent = "This browser cannot read aloud.";
    return;
  }
  // One answer speaks at a time across the page: remember who is speaking.
  const owner = () => { try { return window.parent.__ipSpeaking; } catch (e) { return null; } };
  const setOwner = (v) => { try { window.parent.__ipSpeaking = v; } catch (e) {} };

  const lang = __LANG__;
  function pickVoice() {
    const wanted = new RegExp("^" + lang + "(-|_|$)", "i");
    const voices = synth.getVoices().filter(v => wanted.test(v.lang));
    return voices.find(v => v.localService && /natural|aria|jenny|guy/i.test(v.name))
        || voices.find(v => v.localService && v.default)
        || voices.find(v => v.localService)
        || voices[0] || null;
  }
  function show(on) {
    button.classList.toggle("on", on);
    label.textContent = on ? "Stop" : "Read aloud";
    icon.innerHTML = on ? "&#9632;" : "&#128266;";
  }
  function stop() { synth.cancel(); setOwner(null); show(false); }
  function speak() {
    synth.cancel();
    setOwner(id);
    show(true);
    const voice = pickVoice();
    if (!voice && lang === "ar") {
      // An English voice reading Arabic says nothing useful.
      show(false); setOwner(null);
      note.textContent = "No Arabic voice in this browser (Windows: Settings > " +
                         "Time & language > Speech > Add voices > Arabic).";
      return;
    }
    parts.forEach((text, index) => {
      const u = new SpeechSynthesisUtterance(text);
      if (voice) { u.voice = voice; u.lang = voice.lang; }
      else { u.lang = lang === "ar" ? "ar-SA" : "en-US"; }
      u.rate = __RATE__;
      if (index === parts.length - 1) {
        u.onend = () => { if (owner() === id) { setOwner(null); } show(false); };
      }
      u.onerror = () => show(false);
      synth.speak(u);
    });
  }
  button.addEventListener("click", () => {
    if (owner() === id && synth.speaking) { stop(); } else { speak(); }
  });
  // Another answer started speaking: reset this button.
  setInterval(() => {
    if (button.classList.contains("on") && (owner() !== id || !synth.speaking)) show(false);
  }, 500);
  if (synth.onvoiceschanged !== undefined) synth.onvoiceschanged = () => {};
})();
</script>
"""


def read_aloud_button(text, key, rate=1.0):
    """Draw the button for ``text``. ``key`` identifies the answer; ``rate``
    is the speaking speed (1.0 = normal)."""

    parts = sentences(text)
    if not parts:
        return
    html = (_TEMPLATE.replace("__PARTS__", json.dumps(parts))
            .replace("__LANG__", json.dumps(language(text)))
            .replace("__ID__", json.dumps(str(key)))
            .replace("__RATE__", json.dumps(min(max(float(rate), 0.5), 2.0))))
    # The button sits in its own frame: give it the page's colours.
    from src import theme

    colors = theme.colors()
    for mark, name in (("__BG__", "--ip-surface"), ("__BLUE__", "--ip-blue"),
                       ("__LINE__", "--ip-input-line"), ("__ON__", "--ip-hover"),
                       ("__FAINT__", "--ip-faint"), ("__MUTED__", "--ip-muted")):
        html = html.replace(mark, colors[name])
    components.html(html, height=40)
