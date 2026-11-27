"""Light and dark mode for the whole interface.

Streamlit draws its own widgets (inputs, tables, menus, charts) from its
active theme, which each browser keeps in local storage
(``stActiveTheme-<path>-v2``: "Light", "Dark" or "System") and reads when
the page loads. The toggle button writes that choice and reloads the page,
so everything switches together; sign-in survives the reload (cookie) but
open chats start over. InsightPilot's own styles use the CSS variables
below, with a dark set added when Streamlit reports a dark theme.
"""

import json

import streamlit as st

LIGHT = {
    "--ip-ink": "#101828",
    "--ip-muted": "#667085",
    "--ip-line": "#E4E7EC",
    "--ip-surface": "#FFFFFF",
    "--ip-canvas": "#F4F6FB",
    "--ip-blue": "#2251D1",
    "--ip-text-1": "#344054",
    "--ip-text-2": "#475467",
    "--ip-faint": "#98A2B3",
    "--ip-soft": "#FAFBFD",
    "--ip-hover": "#F1F5FF",
    "--ip-bubble": "#EEF3FF",
    "--ip-th": "#F2F4F8",
    "--ip-row-line": "#F0F2F5",
    "--ip-input-line": "#D0D5DD",
}

DARK = {
    "--ip-ink": "#E6E9F0",
    "--ip-muted": "#98A2B3",
    "--ip-line": "#2A3242",
    "--ip-surface": "#161B26",
    "--ip-canvas": "#0E1117",
    "--ip-blue": "#6D94F2",
    "--ip-text-1": "#D0D5DD",
    "--ip-text-2": "#B4BCC9",
    "--ip-faint": "#7A8496",
    "--ip-soft": "#1A202C",
    "--ip-hover": "#1E2A47",
    "--ip-bubble": "#1C2A4A",
    "--ip-th": "#1F2633",
    "--ip-row-line": "#232A36",
    "--ip-input-line": "#3A4356",
}


def current():
    """"dark" or "light": the theme the browser is showing now."""

    try:
        kind = st.context.theme.type
    except Exception:
        kind = None
    return "dark" if kind == "dark" else "light"


def is_dark():
    return current() == "dark"


def colors():
    return DARK if is_dark() else LIGHT


def css_variables():
    """``:root { --ip-...: ...; }`` for the theme in use."""

    body = "\n".join(f"    {name}: {value};" for name, value in colors().items())
    return ":root {\n" + body + "\n    --ip-navy: #0B1F4B;\n    --ip-teal: #14B8A6;\n}"


def _request(target):
    st.session_state.theme_switch = target


def toggle_button(key="theme_toggle"):
    """An icon button that switches to the other mode."""

    dark = is_dark()
    st.button("", key=key, icon=":material/light_mode:" if dark else ":material/dark_mode:",
              help=("Switch to light mode" if dark else "Switch to dark mode")
              + " (reloads the page; open chats start over)",
              on_click=_request, args=("Light" if dark else "Dark",), width="stretch")


def apply_pending():
    """Send a requested switch to the browser: store it and reload."""

    target = st.session_state.pop("theme_switch", None)
    if target not in ("Light", "Dark"):
        return
    script = ("<script>(function(){try{window.localStorage.setItem("
              "'stActiveTheme-' + window.location.pathname + '-v2', "
              f"{json.dumps(json.dumps(target))});}}catch(e){{}}"
              "window.location.reload();})();</script>")
    st.html(script, unsafe_allow_javascript=True)
