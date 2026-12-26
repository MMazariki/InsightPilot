import base64
import html
import os
import uuid
from pathlib import Path

import requests
import streamlit as st

from powerbi_embed_component import powerbi_embed_component
from src import voice
from src import action_card, admin_page, agent_factory, report_pages
from src.security import login as auth
from src.security import users as auth_users
from src.actions import detect as action_detect
import powerbi_embed_component as report_component
from src import settings as app_settings
from src import theme
from src.visual_builder import chart_choices, with_chart_type


APP_NAME = "InsightPilot"
ASSETS = Path(__file__).resolve().parents[1] / "assets"
ICON_FILE = ASSETS / "insightpilot.png"

# Agent selection. "foundry" (default) keeps the original Azure AI Foundry
# agent; "structured" uses the local structured-planning pipeline
# (src/structured_agent.py: local Ollama + validated plans + read-only DAX).
AGENT_MODE = os.environ.get("INSIGHTPILOT_AGENT", "foundry").strip().lower()

# Admin settings (src/settings.py). Read on every run, so a saved change
# applies to the next question without restarting the server.
SETTINGS = app_settings.load()
if SETTINGS["agent"]["mode"] != "launcher":
    AGENT_MODE = SETTINGS["agent"]["mode"]

# Voice input (src/voice.py, when installed) reads these.
VOICE_INSTALLED = Path(__file__).with_name("voice.py").exists()
os.environ["INSIGHTPILOT_VOICE_AUTOSEND"] = (
    "1" if SETTINGS["voice"]["autosend"] else "0")
os.environ["INSIGHTPILOT_VOICE_MODEL"] = SETTINGS["voice"]["model"]
# .get: a server that reloaded this file but not src/settings.py has
# settings without the key until it restarts.
os.environ["INSIGHTPILOT_VOICE_LANGUAGE"] = SETTINGS["voice"].get("language", "auto")

DETAILS_MARKER = "**Query plan and DAX**"
FOOTER_MARKER = "_Structured pipeline"

STARTER_QUESTIONS = SETTINGS["interface"]["starter_questions"]


def create_agent():
    if AGENT_MODE == "structured":
        from src.structured_agent import StructuredPlanningAgent

        return StructuredPlanningAgent(
            **agent_factory.structured_agent_kwargs(SETTINGS))

    from src.powerbi_agent import PowerBIAgent

    agent_factory.apply_foundry_overrides(SETTINGS)
    return PowerBIAgent()


st.set_page_config(
    page_title=APP_NAME,
    page_icon=str(ICON_FILE) if ICON_FILE.exists() else "🧭",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# =====================================================
# STYLE
# =====================================================

st.html(
    "<style>" + theme.css_variables() + """

/* Page chrome */
[data-testid="stHeader"], [data-testid="stToolbar"], #MainMenu, footer {
    display: none !important;
}
[data-testid="stAppViewContainer"], .stApp { background: var(--ip-canvas); }
.block-container {
    padding: 1.1rem 1.6rem 1.2rem 1.6rem;
    max-width: 1720px;
}
html, body, .stApp, .stMarkdown, button, input, textarea {
    font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system,
        "Helvetica Neue", Arial, sans-serif;
}

/* Brand bar */
.ip-brand {
    display: flex; align-items: center; justify-content: space-between;
    gap: 16px; flex-wrap: wrap;
    padding: 16px 22px;
    border-radius: 16px;
    background: linear-gradient(110deg, #0B1F4B 0%, #16337E 55%, #2251D1 100%);
    color: #fff;
    box-shadow: 0 10px 30px -14px rgba(11, 31, 75, .55);
}
.ip-brand-left { display: flex; align-items: center; gap: 14px; min-width: 0; }
.ip-logo {
    flex: none; border-radius: 22%;
    box-shadow: 0 0 0 1px rgba(255, 255, 255, .28), 0 6px 16px -6px rgba(0, 0, 0, .5);
}
.ip-welcome-logo { display: inline-block; box-shadow: 0 10px 24px -10px rgba(11, 31, 75, .6); border-radius: 22%; }
.ip-name {
    font-size: 1.45rem; font-weight: 700; letter-spacing: -.01em; line-height: 1.1;
}
.ip-name span { color: #5EEAD4; }
.ip-tag { font-size: .86rem; color: rgba(255, 255, 255, .74); margin-top: 3px; }
.ip-pills { display: flex; gap: 8px; flex-wrap: wrap; }
.ip-pill {
    display: inline-flex; align-items: center; gap: 7px;
    padding: 6px 12px; border-radius: 999px;
    font-size: .8rem; font-weight: 500; white-space: nowrap;
    background: rgba(255, 255, 255, .1);
    border: 1px solid rgba(255, 255, 255, .16);
    color: rgba(255, 255, 255, .92);
}
.ip-pill.ip-user {
    background: rgba(94, 234, 212, .16);
    border-color: rgba(94, 234, 212, .45);
    color: #fff; font-weight: 600;
}
.ip-pill.ip-user svg { color: #5EEAD4; flex: none; }
.ip-user-id { font-weight: 400; color: rgba(255, 255, 255, .72); }
.ip-dot { width: 8px; height: 8px; border-radius: 50%; background: #98A2B3; }
.ip-dot.ok { background: #34D399; box-shadow: 0 0 0 3px rgba(52, 211, 153, .22); }
.ip-dot.bad { background: #F97066; box-shadow: 0 0 0 3px rgba(249, 112, 102, .22); }

/* Cards */
.st-key-chat_card, .st-key-report_card, .st-key-admin_card {
    background: var(--ip-surface);
    border: 1px solid var(--ip-line) !important;
    border-radius: 16px !important;
    padding: 18px 20px 16px 20px;
    box-shadow: 0 1px 2px rgba(16, 24, 40, .04), 0 8px 24px -18px rgba(16, 24, 40, .25);
}
.ip-card-title {
    font-size: 1.05rem; font-weight: 650; color: var(--ip-ink); line-height: 1.2;
}
.ip-card-sub { font-size: .84rem; color: var(--ip-muted); margin-top: 2px; }

/* Conversation area */
.st-key-chat_scroll {
    border: none !important; background: transparent; padding: 0 !important;
}
[data-testid="stChatMessage"] {
    background: transparent; padding: .55rem .2rem; gap: .7rem;
}
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    background: var(--ip-bubble); border-radius: 14px; padding: .65rem .9rem;
}
[data-testid="stChatMessage"] table {
    font-size: .88rem; border-collapse: separate; border-spacing: 0;
    border: 1px solid var(--ip-line); border-radius: 10px; overflow: hidden;
    font-variant-numeric: tabular-nums;
}
[data-testid="stChatMessage"] th {
    background: var(--ip-th); color: var(--ip-text-1); font-weight: 600; text-align: left;
    border: none !important; border-bottom: 1px solid var(--ip-line) !important;
}
[data-testid="stChatMessage"] td {
    border: none !important; border-bottom: 1px solid var(--ip-row-line) !important;
}
[data-testid="stChatMessage"] tr:last-child td { border-bottom: none !important; }
[data-testid="stChatMessage"] td:not(:first-child),
[data-testid="stChatMessage"] th:not(:first-child) { text-align: right; }

/* Welcome */
.ip-welcome { text-align: center; padding: 34px 12px 6px 12px; }
.ip-welcome h3 {
    font-size: 1.3rem; font-weight: 650; color: var(--ip-ink);
    margin: 12px 0 4px 0; padding: 0;
}
.ip-welcome p { color: var(--ip-muted); font-size: .93rem; margin: 0; }
.ip-try {
    font-size: .74rem; font-weight: 600; letter-spacing: .08em;
    text-transform: uppercase; color: var(--ip-faint); margin: 22px 0 2px 2px;
}
.st-key-starters button {
    width: 100%; min-height: 58px; text-align: left; justify-content: flex-start;
    border-radius: 12px; border: 1px solid var(--ip-line);
    background: var(--ip-soft); color: var(--ip-ink); font-weight: 500;
    transition: border-color .15s, background .15s, transform .15s;
}
.st-key-starters button:hover {
    border-color: var(--ip-blue); background: var(--ip-hover); color: var(--ip-blue);
    transform: translateY(-1px);
}
.st-key-starters button p { font-size: .9rem; }

/* Discussion Room: a small @ inside the right end of each agent's button */
[class*="st-key-room_row_"] { position: relative; gap: 0 !important; }
[class*="st-key-room_row_"] [class*="st-key-room_agent_"] button { padding-right: 2.4rem; }
[class*="st-key-room_row_"] [class*="st-key-room_at_"] {
    position: absolute; right: 4px; top: 50%; transform: translateY(-50%);
    width: auto !important; z-index: 2;
}
[class*="st-key-room_at_"] button {
    border: none; background: transparent; box-shadow: none; color: var(--ip-faint);
    min-height: 0; padding: 2px 5px; border-radius: 6px;
}
[class*="st-key-room_at_"] button:hover { color: var(--ip-blue); background: var(--ip-hover); }
[class*="st-key-room_at_"] button [data-testid="stIconMaterial"] { font-size: .95rem; }
.st-key-room_row_conclusion .st-key-room_at_conclusion button { color: rgba(255,255,255,.7); }
.st-key-room_row_conclusion .st-key-room_at_conclusion button:hover {
    color: #fff; background: rgba(255,255,255,.18);
}

/* Navigation bar: the main pages as tabs, the admin pages as icons */
.st-key-ip_nav {
    background: var(--ip-surface); border: 1px solid var(--ip-line); border-radius: 14px;
    padding: 6px 10px; margin: -4px 0 4px 0;
}
.st-key-nav_chat button, .st-key-nav_documents button, .st-key-nav_dbchat button,
.st-key-nav_images button {
    border-radius: 10px; font-weight: 600; min-height: 40px;
}
.st-key-nav_chat button[kind="secondary"], .st-key-nav_documents button[kind="secondary"],
.st-key-nav_dbchat button[kind="secondary"], .st-key-nav_images button[kind="secondary"] {
    border: 1px solid transparent; background: transparent; color: var(--ip-text-2);
}
.st-key-nav_chat button[kind="secondary"]:hover,
.st-key-nav_documents button[kind="secondary"]:hover,
.st-key-nav_dbchat button[kind="secondary"]:hover,
.st-key-nav_images button[kind="secondary"]:hover {
    background: var(--ip-hover); color: var(--ip-blue);
}
.st-key-open_admin button, .st-key-open_evaluation button,
.st-key-open_alerts button, .st-key-open_access button, .st-key-theme_toggle button {
    border-radius: 10px; border: 1px solid var(--ip-line);
    color: var(--ip-text-2); background: var(--ip-surface); padding-left: 0; padding-right: 0;
}
.st-key-open_admin button[kind="primary"], .st-key-open_evaluation button[kind="primary"],
.st-key-open_alerts button[kind="primary"], .st-key-open_access button[kind="primary"] {
    background: var(--ip-blue); border-color: var(--ip-blue); color: #fff;
}
.st-key-open_admin button:hover, .st-key-open_evaluation button:hover,
.st-key-open_alerts button:hover, .st-key-open_access button:hover,
.st-key-theme_toggle button:hover {
    border-color: var(--ip-blue); }

/* Buttons and input */
.st-key-new_chat button {
    border-radius: 10px; border: 1px solid var(--ip-line);
    color: var(--ip-text-1); font-weight: 500; background: var(--ip-surface);
}
.st-key-new_chat button:hover { border-color: var(--ip-blue); color: var(--ip-blue); }
[data-testid="stChatInput"] {
    border-radius: 14px; border: 1px solid var(--ip-input-line); background: var(--ip-surface);
}
[data-testid="stChatInput"] > div,
[data-testid="stChatInput"] textarea { background: var(--ip-surface) !important; }
[data-testid="stChatInput"] > div { border: none !important; border-radius: 14px; }
[data-testid="stChatInput"]:focus-within {
    border-color: var(--ip-blue); box-shadow: 0 0 0 3px rgba(34, 81, 209, .14);
}
/* Arabic (and any right-to-left) text runs right to left, per paragraph:
   the question box and chat messages take the direction of their first
   letter, so English stays left-aligned. */
[data-testid="stChatInput"] textarea,
[data-testid="stChatMessage"] p, [data-testid="stChatMessage"] li,
[data-testid="stAlert"] p {
    unicode-bidi: plaintext; text-align: start;
}
[data-testid="stExpander"] details {
    border-radius: 10px; border-color: var(--ip-line); background: var(--ip-soft);
}
[data-testid="stExpander"] summary p { font-size: .85rem; color: var(--ip-text-2); }
.st-key-admin_card h3 { font-size: 1.08rem; font-weight: 650; padding-top: .9rem; }
.ip-foot { text-align: center; color: var(--ip-faint); font-size: .76rem; margin-top: 10px; }
.ip-voice-hint { color: var(--ip-muted); font-size: .78rem; margin: -6px 2px 0 2px; }
.ip-voice-hint b { color: var(--ip-text-1); }
</style>
"""
)

# The light/dark button (navigation bar) stores the choice in the browser
# and reloads the page: src/theme.py.
theme.apply_pending()


def _logo_html(size):
    if not ICON_FILE.exists():
        return ""
    encoded = base64.b64encode(ICON_FILE.read_bytes()).decode("ascii")
    return (
        f'<img src="data:image/png;base64,{encoded}" width="{size}" '
        f'height="{size}" alt="" style="display:block;border-radius:22%;">'
    )


LOGO_SMALL = _logo_html(46)
LOGO_LARGE = _logo_html(60)


# =====================================================
# SESSION STATE
# =====================================================

if "messages" not in st.session_state:
    st.session_state.messages = []

if "agent" not in st.session_state:
    st.session_state.agent = None
if "visual_request" not in st.session_state:
    st.session_state.visual_request = None
if "visual_built" not in st.session_state:
    st.session_state.visual_built = None
if "queued_prompt" not in st.session_state:
    st.session_state.queued_prompt = None
if "voice_draft" not in st.session_state:
    st.session_state.voice_draft = None
if "voice_notice" not in st.session_state:
    st.session_state.voice_notice = None

# The microphone button is shown only when speech-to-text is installed.
VOICE_ENABLED = voice.is_available()


@st.cache_resource(show_spinner=False, max_entries=1)
def get_transcriber(model, language):
    # Keyed by the saved model and language, so a change in Admin → Voice
    # loads the new model on the next spoken question without a restart
    # (max_entries=1 frees the previous one).
    return voice.Transcriber(name=model, language=language)


action_card.init_state()

if "view" not in st.session_state:
    requested_view = st.query_params.get("view")
    st.session_state.view = (requested_view if requested_view in
                             ("admin", "documents", "dbchat", "discussion", "images", "evaluation",
                              "access", "alerts")
                             else "chat")

# Rebuild the agent when the saved settings or API keys change.
SETTINGS_STAMP = app_settings.stamp()
if st.session_state.get("settings_stamp") != SETTINGS_STAMP:
    if st.session_state.agent is not None:
        try:
            st.session_state.agent.close()
        except Exception:
            pass
        st.session_state.agent = None
    st.session_state.settings_stamp = SETTINGS_STAMP


def queue_prompt(question):
    st.session_state.queued_prompt = question


def reset_conversation():
    action_card.supersede()
    st.session_state.messages = []
    st.session_state.visual_request = None
    st.session_state.visual_built = None
    st.session_state.action_context = None
    st.session_state.action_drafts = {}


def change_chart_type():
    built = st.session_state.visual_built
    if not built:
        return
    label = st.session_state.get("chart_type") or "Auto"
    st.session_state.visual_request = {
        **with_chart_type(built, label), "requestId": str(uuid.uuid4())}


def go(view):
    """Open a page; the address bar keeps it (``?view=...``) so a reload or
    a bookmark comes back to the same page."""

    st.session_state.view = view
    st.query_params.clear()
    if view != "chat":
        st.query_params["view"] = view


@st.cache_data(ttl=20, show_spinner=False)
def local_model_online(base_url):
    try:
        return requests.get(
            base_url.rstrip("/") + "/api/tags", timeout=1.5
        ).ok
    except requests.RequestException:
        return False


@st.cache_data(ttl=600, show_spinner=False)
def current_report_page(report_id, workspace_id):
    return report_pages.resolve_page_id(report_id, workspace_id)


@st.cache_data(ttl=600, show_spinner=False)
def current_query_account(configured):
    return report_pages.query_account(configured or None)


def arabic_preview(question):
    """For a spoken Arabic question: a notice giving the English it will be
    answered as, or saying it could not be translated. ``None`` when the
    question is not Arabic or Arabic input is off. The translation is
    cached (src/arabic.py), so sending the question does not repeat it."""

    from src import arabic

    if (AGENT_MODE != "structured" or not arabic.has_arabic(question)
            or not SETTINGS["pipeline"].get("arabic_input", True)):
        return None
    if st.session_state.agent is None:
        st.session_state.agent = create_agent()
    agent = st.session_state.agent
    with st.spinner("Reading the Arabic question..."):
        try:
            english, notes = arabic.to_english(
                question, agent.chat,
                agent.options.get("understand_model") or agent.model)
        except Exception as exc:  # ArabicError, or the model is unreachable
            print(f"[VOICE] Arabic preview failed: {type(exc).__name__}",
                  flush=True)
            return {"kind": "error",
                    "text": "The Arabic question could not be translated "
                            "reliably. Rephrase it in the box, or ask in "
                            "English."}
    note = ("  \n" + "; ".join(notes) + ".") if notes else ""
    return {"kind": "info",
            "text": f"Will be answered as: **{english}**{note}  \n"
                    "Check the question in the box, then press Enter to "
                    "send it."}


def answer_question(question):
    """Ask the agent, add its answer to the chat. True for a data answer."""

    with st.spinner("Planning the query and reading Power BI..."):
        try:
            if st.session_state.agent is None:
                st.session_state.agent = create_agent()

            answer = st.session_state.agent.ask(question)
            action_card.remember_answer(question, st.session_state.agent)
            if st.session_state.agent.pending_visual_request:
                st.session_state.visual_request = {
                    **st.session_state.agent.pending_visual_request,
                    "requestId": str(uuid.uuid4()),
                }
                # The chart as built; the type selector redraws it.
                st.session_state.visual_built = dict(st.session_state.visual_request)
                st.session_state.chart_type = "Auto"
                print("[STREAMLIT] Visual request received:",
                      st.session_state.visual_request)

            st.session_state.messages.append({
                "role": "assistant",
                "content": answer,
                # A data answer: the action buttons go under the latest one.
                "actionable": st.session_state.action_context is not None,
                "suggestions": list(getattr(
                    st.session_state.agent, "suggestions", []) or []),
            })
        except Exception as exc:
            st.session_state.action_context = None
            st.session_state.messages.append({
                "role": "assistant",
                "content": f"**Error:** {exc}",
            })
    return bool(st.session_state.action_context)


def render_answer(content):
    """Show an assistant message; the query plan and DAX go in an expander."""

    if DETAILS_MARKER not in content:
        st.markdown(content)
        return

    body, rest = content.split(DETAILS_MARKER, 1)
    details, separator, footer = rest.rpartition(FOOTER_MARKER)
    if not separator:
        details, footer = rest, ""

    st.markdown(body.strip())
    if not SETTINGS["interface"]["show_query_details"]:
        return
    with st.expander("How this was answered: query plan and DAX"):
        st.markdown(details.strip())
        if footer:
            st.caption(("Structured pipeline" + footer).strip().rstrip("_"))


# =====================================================
# APPLICATION HEADER
# =====================================================

if AGENT_MODE == "structured":
    from src.structured_agent import PIPELINE_VERSION

    planner_settings = SETTINGS["planner"]
    model_name = planner_settings["model"]
    if planner_settings["provider"] == "ollama":
        online = local_model_online(planner_settings["base_url"])
        model_pill = (
            f'<span class="ip-pill"><span class="ip-dot {"ok" if online else "bad"}">'
            f'</span>Local model {"online" if online else "offline"} · {model_name}</span>'
        )
    else:
        online = True
        model_pill = (
            '<span class="ip-pill"><span class="ip-dot ok"></span>'
            f'Cloud model · {model_name}</span>'
        )
    pills = (
        model_pill
        + f'<span class="ip-pill">Pipeline {PIPELINE_VERSION}'
        + ("" if SETTINGS["pipeline"] == app_settings.DEFAULTS["pipeline"]
           else " · custom checks")
        + '</span>'
        '<span class="ip-pill">Read-only Power BI</span>'
    )
    tagline = "Ask your sales data in plain language. Answers come from validated, read-only queries."
else:
    online = True
    pills = (
        '<span class="ip-pill">Azure AI Foundry agent</span>'
        '<span class="ip-pill">Power BI</span>'
    )
    tagline = "AI-powered business intelligence on your Power BI model."

if st.session_state.view == "documents":
    documents_settings = SETTINGS["documents"]
    pills = (
        f'<span class="ip-pill">Answers · {documents_settings["answer_model"]}</span>'
        f'<span class="ip-pill">Search · {documents_settings["embedding_model"]}</span>'
        '<span class="ip-pill">PDFs stay on this computer</span>'
    )
    tagline = ("Ask your PDF documents in plain language. Answers come only from "
               "the documents, with file and page.")

if st.session_state.view == "images":
    pills = (
        '<span class="ip-pill">Local image model · '
        + html.escape(SETTINGS["images"]["describe_model"].split("/")[-1]) + '</span>'
        '<span class="ip-pill">Pictures stay on this computer</span>'
    )
    tagline = ("Change part of a picture: paint a mask, then describe the change "
               "or give a picture to put there.")

if st.session_state.view in ("dbchat", "discussion"):
    dbchat_settings = SETTINGS["dbchat"]
    pills = (
        f'<span class="ip-pill">Model · {html.escape(dbchat_settings["model"])}</span>'
        + (f'<span class="ip-pill">Database · {html.escape(dbchat_settings["database_label"])}'
           '</span>' if dbchat_settings["database_label"] else "")
        + '<span class="ip-pill">Read-only SQL</span>'
    )
    tagline = ("Ask your SQL database in plain language. Every query is shown "
               "and runs read-only.")
    if st.session_state.view == "discussion":
        pills = (f'<span class="ip-pill">Analyst · '
                 f'{html.escape(dbchat_settings["analyst"]["model"] or "rules only")}</span>'
                 + pills)
        tagline = ("The analyst team as a group chat: watch the agents work, and ask "
                   "any of them for an opinion.")

def brand_bar(user=None):
    """The blue ribbon; with ``user``, a box with the signed-in user."""

    user_pill = ""
    if user:
        name = html.escape(user["display_name"] or user["username"])
        login = html.escape(user["username"])
        user_pill = (
            f'<span class="ip-pill ip-user" title="Signed in as {login}">'
            '<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">'
            '<path fill="currentColor" d="M12 12a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9Zm0 '
            '2.2c-4.2 0-8 2.1-8 5v1.3c0 .8.6 1.5 1.5 1.5h13c.8 0 1.5-.7 1.5-1.5v-1.3c0'
            '-2.9-3.8-5-8-5Z"/></svg>'
            f'{name}' + (f' <span class="ip-user-id">· {login}</span>'
                         if name != login else "") + '</span>')
    return f"""
<div class="ip-brand">
  <div class="ip-brand-left">
    <div class="ip-logo">{LOGO_SMALL}</div>
    <div>
      <div class="ip-name">Insight<span>Pilot</span></div>
      <div class="ip-tag">{tagline}</div>
    </div>
  </div>
  <div class="ip-pills">{pills}{user_pill}</div>
</div>
"""


# Drawn before the sign-in check so the sign-in screen has the ribbon too;
# filled in again with the user's name once someone is signed in.
brand_slot = st.empty()
brand_slot.html(brand_bar())


# =====================================================
# SIGN-IN AND PERMISSIONS (src/security)
# =====================================================

# Draws the first-admin, sign-in or new-password screen and stops the run
# until someone is signed in.
CURRENT_USER = auth.require()
brand_slot.html(brand_bar(CURRENT_USER))


def allowed(permission):
    return auth_users.can(CURRENT_USER, permission)


# Each page needs one of the permissions an administrator assigns.
VIEW_PERMISSION = {"chat": "power_bi", "documents": "documents",
                   "dbchat": "dbchat", "discussion": "dbchat", "images": "images",
                   "evaluation": "evaluation", "admin": "admin_settings",
                   "access": "manage_users", "alerts": "admin_settings"}
if not allowed(VIEW_PERMISSION[st.session_state.view]):
    usable = [v for v in ("chat", "documents", "dbchat", "discussion", "images", "access", "admin",
                          "evaluation", "alerts")
              if allowed(VIEW_PERMISSION[v])]
    if not usable:
        left, middle, right = st.columns([1, 1.25, 1])
        with middle, st.container(border=True):
            st.warning("Your account has no pages assigned yet. Ask an "
                       "administrator to give you a permission.",
                       icon=":material/lock:")
            auth.account_menu(CURRENT_USER, "acct_none")
        st.stop()
    st.session_state.view = usable[0]


# =====================================================
# NAVIGATION (every page)
# =====================================================
# The two main pages, Power BI questions and Documents, are equal tabs; the
# admin pages are icons on the right, on every page. Each shows only with
# its permission.

MAIN_PAGES = [("chat", "Sales data (Power BI)", ":material/bar_chart:",
               "Ask questions answered from the Power BI sales model"),
              ("documents", "Documents", ":material/description:",
               "Ask questions answered from your PDF documents"),
              ("dbchat", "DBChat", ":material/database:",
               "Ask questions answered from the SQL database (read-only)"),
              ("discussion", "Discussion Room", ":material/forum:",
               "The analyst team as a group chat: ask any agent for its opinion"),
              ("images", "Images", ":material/image:",
               "Change part of a picture with a local image model")]
ADMIN_PAGES = [("evaluation", "open_evaluation", ":material/monitoring:",
                "Evaluation dashboard: measured accuracy, insights and reruns"),
               ("alerts", "open_alerts", ":material/notifications:",
                "Alerts: daily checks that email when a condition is met"),
               ("admin", "open_admin", ":material/settings:",
                "Admin settings: models, checks, Power BI, documents, voice, actions"),
               ("access", "open_access", ":material/manage_accounts:",
                "Users and folder access: accounts, permissions, document folders")]


def navigation_bar():
    current = st.session_state.view
    tabs = [page for page in MAIN_PAGES if allowed(VIEW_PERMISSION[page[0]])]
    icons = [page for page in ADMIN_PAGES if allowed(VIEW_PERMISSION[page[0]])]
    with st.container(key="ip_nav"):
        tab = 1.7 if len(tabs) < 4 else 1.45 if len(tabs) == 4 else 1.25
        widths = [tab] * len(tabs) + [max(6.78 - tab * len(tabs), 0.5)] \
            + [0.42] * len(icons) + [0.42, 1.3]
        columns = st.columns(widths, vertical_alignment="center")
        with columns[-2]:
            theme.toggle_button()
        for column, (view, label, icon, tip) in zip(columns, tabs):
            with column:
                st.button(label, key=f"nav_{view}", icon=icon, help=tip,
                          type="primary" if current == view else "secondary",
                          on_click=go, args=(view,), width="stretch")
        for column, (view, key, icon, tip) in zip(columns[len(tabs) + 1:], icons):
            with column:
                st.button("", key=key, icon=icon, help=tip,
                          type="primary" if current == view else "secondary",
                          on_click=go, args=(view,), width="stretch")
        with columns[-1]:
            auth.account_menu(CURRENT_USER, "acct_nav")


navigation_bar()

if not online and st.session_state.view == "chat":
    st.warning(
        "The local model service (Ollama) is not responding, so questions "
        "cannot be answered yet. Start Ollama, or use the Restart "
        "InsightPilot shortcut, then ask again.",
        icon=":material/cloud_off:",
    )


# =====================================================
# ADMIN PAGE
# =====================================================

if st.session_state.view == "admin":
    with st.container(border=True, key="admin_card"):
        settings_saved = admin_page.render(AGENT_MODE, VOICE_INSTALLED)
    if settings_saved:
        st.rerun()
    st.stop()


# =====================================================
# USERS AND FOLDER ACCESS
# =====================================================

if st.session_state.view == "access":
    from src import access_page

    with st.container(border=True, key="access_card"):
        access_page.render(SETTINGS, CURRENT_USER["username"])
    st.stop()


# =====================================================
# ALERTS
# =====================================================

if st.session_state.view == "alerts":
    from src import alerts_page

    with st.container(border=True, key="alerts_card"):
        alerts_page.render(CURRENT_USER["username"])
    st.stop()


# =====================================================
# DOCUMENTS PAGE (answers from PDFs)
# =====================================================

if st.session_state.view == "documents":
    from src import documents_page

    documents_page.render(SETTINGS, CURRENT_USER)
    st.stop()


# =====================================================
# DBCHAT PAGE (answers from the SQL database)
# =====================================================

if st.session_state.view == "dbchat":
    from src import dbchat_page

    dbchat_page.render(SETTINGS, CURRENT_USER)
    st.stop()


# =====================================================
# DISCUSSION ROOM (the DBChat analyst team as a group chat)
# =====================================================

if st.session_state.view == "discussion":
    from src import discussion_page

    discussion_page.render(SETTINGS, CURRENT_USER)
    st.stop()


# =====================================================
# IMAGES PAGE (edit part of a picture, local image model)
# =====================================================

if st.session_state.view == "images":
    from src import images_page

    images_page.render(SETTINGS, CURRENT_USER)
    st.stop()


# =====================================================
# EVALUATION DASHBOARD
# =====================================================

if st.session_state.view == "evaluation":
    from src import evaluation_page

    with st.container(border=True, key="eval_page"):
        evaluation_page.render()
    st.stop()


# =====================================================
# MAIN LAYOUT
# =====================================================

chat_column, report_column = st.columns(
    [5, 6],
    gap="medium",
)


# =====================================================
# LEFT PANEL - BI AGENT
# =====================================================

with chat_column, st.container(border=True, key="chat_card"):

    # Page switching, admin pages and the account are in the navigation bar.
    title_column, action_column = st.columns([4, 1.2], vertical_alignment="center")
    with title_column:
        st.html(
            '<div class="ip-card-title">Ask InsightPilot</div>'
            '<div class="ip-card-sub">Questions about sales, profit, units, '
            "discounts and targets.</div>"
        )
    with action_column:
        st.button(
            "New chat",
            key="new_chat",
            icon=":material/add_comment:",
            on_click=reset_conversation,
            disabled=not st.session_state.messages,
            width="stretch",
        )

    chat_container = st.container(
        height=SETTINGS["interface"]["chat_height"], border=False,
        key="chat_scroll")

    notice_slot = st.empty()
    if st.session_state.voice_notice:
        notice = st.session_state.voice_notice
        st.session_state.voice_notice = None
        if notice["kind"] == "error":
            notice_slot.warning(notice["text"], icon=":material/mic_off:")
        else:
            notice_slot.info(notice["text"], icon=":material/mic:")

    # A heard question waiting for review goes into the input box. This
    # must be set before the widget is created in this run.
    if st.session_state.voice_draft:
        st.session_state["agent_chat_input"] = st.session_state.voice_draft
        st.session_state.voice_draft = None

    if VOICE_ENABLED:
        submission = st.chat_input(
            "Ask a business question, or use the microphone...",
            key="agent_chat_input",
            accept_audio=True,
            audio_sample_rate=voice.SAMPLE_RATE,
        )
    else:
        submission = st.chat_input(
            "Ask a business question...",
            key="agent_chat_input",
        )

    # With the microphone on, even typed questions arrive as an object
    # with .text and .audio, not as a plain string.
    typed_text, audio_bytes = voice.split_submission(submission)
    prompt = typed_text or None

    if VOICE_ENABLED:
        st.html(
            '<div class="ip-voice-hint">To ask by voice: click the microphone, '
            "speak, then click the <b>tick (&#10003;)</b> to finish. Your words "
            "appear in the box; press Enter to send.</div>"
        )
        if submission is not None:
            # Levels only, never content (see src/voice.py).
            print(f"[VOICE] submission received: audio="
                  f"{len(audio_bytes) if audio_bytes else 0} bytes, "
                  f"typed={len(typed_text)} characters", flush=True)

    if audio_bytes:
        heard = ""
        with chat_container, st.spinner("Transcribing your voice..."):
            try:
                heard = voice.transcribe_wav(audio_bytes, get_transcriber(
                    voice.model_name(), voice.language_setting()))
            except voice.VoiceError as exc:
                st.session_state.voice_notice = {
                    "kind": "error", "text": str(exc)}
        combined = " ".join(part for part in (typed_text, heard) if part)
        if heard and voice.autosend_enabled():
            prompt = combined
        else:
            if heard:
                st.session_state.voice_notice = {
                    "kind": "info",
                    "text": "Check the question in the box, then press "
                            "Enter to send it.",
                }
                reading = arabic_preview(combined)
                if reading:
                    st.session_state.voice_notice = reading
            st.session_state.voice_draft = combined or None
            st.rerun()

    if st.session_state.queued_prompt:
        prompt = st.session_state.queued_prompt
        st.session_state.queued_prompt = None

    # "Email this to me" goes to the signed-in user's own address (Users
    # page), else to the sending or Microsoft account.
    ACTION_SELF = action_card.self_address_for(
        SETTINGS, current_query_account(SETTINGS["powerbi"]["username"]),
        username=CURRENT_USER["username"])

    with chat_container:

        if not st.session_state.messages and not prompt:

            st.html(
                f"""
<div class="ip-welcome">
  <div class="ip-welcome-logo">{LOGO_LARGE}</div>
  <h3>What would you like to know?</h3>
  <p>Ask in your own words. InsightPilot plans a query, checks it,
     and reads the answer from Power BI.</p>
</div>
{'<div class="ip-try">Try one of these</div>' if STARTER_QUESTIONS else ''}
"""
            )
            with st.container(key="starters"):
                left, right = st.columns(2)
                for index, question in enumerate(STARTER_QUESTIONS):
                    (left if index % 2 == 0 else right).button(
                        question,
                        key=f"starter_{index}",
                        on_click=queue_prompt,
                        args=(question,),
                        width="stretch",
                    )

        last_index = len(st.session_state.messages) - 1
        # The action buttons sit under the latest data answer only: that is
        # the answer an action works on.
        latest_answer = max((i for i, m in enumerate(st.session_state.messages)
                             if m.get("actionable")), default=None)
        for index, message in enumerate(st.session_state.messages):

            if message["role"] == "user":
                with st.chat_message("user", avatar=":material/person:"):
                    st.markdown(message["content"])
            else:
                with st.chat_message("assistant", avatar=":material/explore:"):
                    render_answer(message["content"])
                    draft = st.session_state.action_drafts.get(message.get("action_id"))
                    # A permission removed meanwhile hides the card, so
                    # nothing can be approved without it.
                    if draft and allowed("actions"):
                        action_card.render(draft, SETTINGS, ACTION_SELF)
                    if index == latest_answer and allowed("actions"):
                        action_card.quick_buttons(SETTINGS, ACTION_SELF,
                                                  f"quick_{index}")
                    # Suggested rephrasings of a declined question, as
                    # buttons on the latest answer only.
                    if index == last_index and message.get("suggestions"):
                        for number, suggestion in enumerate(message["suggestions"]):
                            st.button(
                                suggestion,
                                key=f"suggestion_{index}_{number}",
                                icon=":material/subdirectory_arrow_right:",
                                on_click=queue_prompt,
                                args=(suggestion,),
                            )

    if prompt:

        st.session_state.messages.append({
            "role": "user",
            "content": prompt,
        })

        # "Email this to ...", "export net sales by region": an action
        # request, possibly with a data question inside (answered first).
        action_request = action_detect.parse(prompt)
        question = prompt if action_request is None else action_request["question"]
        answered = False

        with chat_container:
            with st.chat_message("user", avatar=":material/person:"):
                st.markdown(prompt)

            with st.chat_message("assistant", avatar=":material/explore:"):
                if question:
                    answered = answer_question(question)
                if action_request is not None:
                    if not allowed("actions"):
                        st.session_state.messages.append({
                            "role": "assistant",
                            "content": "That looks like a request to "
                                       + action_card.service.KIND_LABELS[
                                           action_request["kind"]].lower()
                                       + ". Your account is not allowed to run "
                                       "actions (email, reminders, exports), so "
                                       "nothing was drafted. Ask an administrator."})
                    elif question and not answered:
                        st.session_state.messages.append({
                            "role": "assistant",
                            "content": "There is no data answer above to "
                                       + action_card.service.KIND_LABELS[
                                           action_request["kind"]].lower()
                                       + ", so nothing was drafted."})
                    else:
                        st.session_state.messages.append(action_card.start(
                            action_request, prompt, SETTINGS, ACTION_SELF))

        st.rerun()


# =====================================================
# RIGHT PANEL - POWER BI REPORT
# =====================================================

with report_column, st.container(border=True, key="report_card"):

    st.html(
        '<div class="ip-card-title">Power BI report</div>'
        '<div class="ip-card-sub">Live interactive report on the same '
        "semantic model.</div>"
    )

    # Republishing the report changes its page IDs, so unless one is fixed in
    # Admin settings the current "AI Canvas" page is looked up (cached).
    report_id = SETTINGS["powerbi"]["report_id"] or report_component.DEFAULT_REPORT_ID
    page_id = SETTINGS["powerbi"]["page_id"] or current_report_page(
        report_id, SETTINGS["powerbi"]["workspace_id"] or None)

    # Chart type of the latest answer's visual: redraws it, no new query.
    choices = chart_choices(st.session_state.visual_built)
    if choices:
        st.segmented_control(
            "Chart type",
            ["Auto"] + choices,
            key="chart_type",
            on_change=change_chart_type,
            help="Auto is the chart chosen for the answer. Pie and donut are "
                 "offered when the answer has one breakdown and one measure.",
        )

    powerbi_embed_component(
        key="main-powerbi-report",
        visual_request=st.session_state.visual_request,
        report_id=report_id,
        page_id=page_id or None,
        login_hint=current_query_account(SETTINGS["powerbi"]["username"]),
    )

st.html(
    f'<div class="ip-foot">{APP_NAME} · '
    + ("questions are sent to a cloud model · "
       if AGENT_MODE != "structured" or app_settings.uses_cloud(SETTINGS)
       else "runs on this computer · ")
    + "queries are read-only</div>"
)
