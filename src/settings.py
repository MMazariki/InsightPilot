"""Admin settings for the InsightPilot app.

Everything that can be tuned from the Admin page lives here: the schema with
defaults, validation, and load/save.

* Settings are stored in ``config/settings.json`` (not committed).
* API keys are stored separately in ``config/secrets.bin``, encrypted for the
  current Windows user (the same mechanism as the Power BI sign-in cache).
  They are never written to ``settings.json`` or to the logs.

The defaults reproduce the app exactly as it was measured in
``docs/EVALUATION.md`` (pipeline v11, local ``qwen2.5-coder:7b``). Changing a
model or a check means those measured results no longer describe the app.

This module has no Streamlit import so it can be unit-tested on its own.
"""

import copy
import json
import os
import re
from pathlib import Path

from src.rag.answer import NOT_FOUND as DOC_NOT_FOUND
from src.rag.answer import SYSTEM_TEMPLATE as DOC_SYSTEM_PROMPT

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
SECRETS_FILE = CONFIG_DIR / "secrets.bin"

PROVIDERS = ("ollama", "openai_compatible", "anthropic")
PROVIDER_LABELS = {
    "ollama": "Ollama (local, free)",
    "openai_compatible": "OpenAI-compatible API (OpenAI, OpenRouter, Groq, Gemini, LM Studio ...)",
    "anthropic": "Anthropic Claude API",
}
AGENT_MODES = ("launcher", "structured", "foundry")
EFFORT_LEVELS = ("", "low", "medium", "high", "xhigh", "max")
TOKEN_PARAMETERS = ("max_tokens", "max_completion_tokens")

DEFAULT_BASE_URLS = {
    "ollama": "http://localhost:11434",
    "openai_compatible": "https://api.openai.com/v1",
    "anthropic": "",
}
DEFAULT_MODELS = {
    "ollama": "qwen2.5-coder:7b",
    "openai_compatible": "",
    "anthropic": "claude-opus-5-5",
}

# One block of model settings; used for the planner and for the verifier.
MODEL_DEFAULTS = {
    "provider": "ollama",
    "model": "qwen2.5-coder:7b",
    "base_url": "http://localhost:11434",
    "timeout_seconds": 240,
    # Sampling. None means "do not send; use the provider's default".
    "temperature": 0.0,
    "top_p": None,
    "seed": None,
    "max_output_tokens": None,
    # Ollama only.
    "num_ctx": 8192,
    "keep_alive": "",
    # OpenAI-compatible only.
    "json_mode": True,
    "token_parameter": "max_tokens",
    "reasoning_effort": "",
    # Anthropic only.
    "effort": "",
    "refusal_fallback": True,
}

DEFAULTS = {
    "agent": {
        "mode": "launcher",
    },
    "planner": dict(MODEL_DEFAULTS),
    "verifier": dict(MODEL_DEFAULTS, same_as_planner=True),
    "pipeline": {
        "request_guard": True,
        "repair_turn": True,
        "answerability_check": True,
        "no_metric_trigger": True,
        "strict_metric_words": False,
        "verifier_fail_closed": False,
        "measure_name_check": True,
        "interpret_wording": True,
        "understand": True,
        "understand_model": "qwen2.5:7b-instruct",
        "arabic_input": True,
        "arabic_answers": True,
        "max_table_rows": 50,
    },
    "powerbi": {
        "dataset_id": "",
        "workspace_id": "",
        "username": "",
        "timeout_seconds": 60,
        "report_id": "",
        "page_id": "",
    },
    "foundry": {
        "endpoint": "",
        "model": "",
    },
    "interface": {
        "starter_questions": [
            "Show gross profit by sales channel.",
            "Compare net sales across store types.",
            "Which channel sold the most units?",
            "Margin % by customer segment.",
        ],
        "chat_height": 735,
        "show_query_details": True,
        "create_charts": True,
    },
    "voice": {
        "autosend": False,
        # Multilingual: English and Arabic (src/voice.py).
        "model": "medium-q5_0",
        "language": "auto",
    },
    # Documents page (answers from PDFs): docs/RAG_PLAN.md.
    "documents": {
        "folder": "documents",          # relative to the project, or absolute
        "recursive": True,
        "ollama_url": "http://localhost:11434",
        "embedding_model": "nomic-embed-text",
        "answer_model": "qwen2.5:7b-instruct",
        "answer_timeout": 240,
        "chunk_chars": 1000,
        "overlap_chars": 150,
        "top_k": 6,
        "min_score": 0.3,
        "show_excerpts": True,
        "read_aloud": True,
        # Answer model
        "answer_temperature": 0.0,
        "answer_num_ctx": 8192,
        "answer_keep_alive": "5m",
        "system_prompt": DOC_SYSTEM_PROMPT,
        "not_found_text": DOC_NOT_FOUND,
        # Search
        "candidates": 20,
        "keyword_search": True,
        "fusion_k": 60,
        # Follow-up questions
        "history_exchanges": 2,
        "followup_words": 8,
        # Indexing (changing these needs a rebuild)
        "embed_batch": 32,
        "embed_timeout": 120,
        "auto_index": True,
        "min_page_chars": 20,
        "header_share": 0.6,
        # Page
        "example_questions": [
            "What does the policy say about refunds?",
            "Summarise the main findings.",
        ],
        "show_downloads": True,
        "read_aloud_rate": 1.0,
    },
    # DBChat page: questions about a SQL database, answered by a local model
    # through the read-only MCP server in src/dbchat/mcp_server.
    "dbchat": {
        # SQLAlchemy address. Without a password in it, the saved password
        # (Admin -> DBChat) is used, else PostgreSQL's pgpass.conf.
        "database_url": "postgresql+psycopg://mcp_reader@localhost:5432/shop",
        "database_label": "shop (PostgreSQL)",
        "ollama_url": "http://localhost:11434",
        "model": "qwen2.5:7b-instruct",
        "temperature": 0.0,
        "num_ctx": 8192,
        "keep_alive": "5m",
        "answer_timeout": 240,
        "max_tool_rounds": 12,
        "rows_for_model": 50,
        # Read-only server limits
        "max_rows": 200,
        "query_timeout": 10,
        # Page
        "show_steps": True,
        "sql_editor": True,
        "database_notes": "",
        "example_questions": [
            "Which 5 customers spent the most?",
            "Revenue by product category",
            "Why was there a sudden drop in transactions recently?",
            "Why did revenue fall in Q2 2026?",
        ],
        # Analyst team (src/dbchat/analyst): "why" and business-analysis
        # questions. auto = the router decides, always = every question,
        # off = only the SQL agent.
        "analyst_mode": "auto",
        # max_output_tokens: a small model can loop inside a JSON reply.
        "analyst": dict(MODEL_DEFAULTS, model="qwen2.5:7b-instruct", keep_alive="5m",
                        max_output_tokens=1500),
        "analyst_drilldowns": 2,
        "analyst_sql_check": True,
        # JSON; empty = the built-in model of the demo shop database.
        "semantic_model": "",
        # Discussion Room: {agent: instructions} replacing an agent's built-in
        # prompt (src/dbchat/analyst/room.py AGENTS); missing = built-in.
        "agent_prompts": {},
    },
    # Images page: edit the masked part of a picture with local diffusion
    # models (imagegen/server.py, its own Python 3.12 environment).
    "images": {
        "service_url": "http://127.0.0.1:8610",
        "ollama_url": "http://localhost:11434",
        # Unload Ollama's models first: both do not fit a 6 GB GPU at once.
        "free_ollama": True,
        "timeout": 1800,         # a best-quality (SDXL) attempt takes 5-10 min here
        "max_upload_mb": 20,
        # Describe the change (inpainting)
        "describe_model": "Lykon/dreamshaper-8-inpainting",
        "steps": 30,
        "guidance": 7.5,
        "strength": 1.0,
        "negative_prompt": "blurry, low quality, distorted, deformed, watermark, text",
        "max_side": 640,
        # Quality: "fast" uses describe_model; "best" uses best_model (SDXL,
        # partly in main memory on a 6 GB GPU, so several times slower).
        "quality": "fast",
        "best_model": "diffusers/stable-diffusion-xl-1.0-inpainting-0.1",
        "best_steps": 40,
        "best_max_side": 1024,
        # Maker-checker: up to `attempts` tries; with the checker on, a local
        # vision model checks each for defects (extra objects, halo,
        # distortion) in a close-up and in the whole picture, and the page
        # stops at the first that has none and scores pass_score or more
        # (src/image_judge.py).
        "attempts": 10,
        # How many of the best attempts the page shows side by side to pick
        # from (1 = just the best). The page makes at least this many.
        "choices": 1,
        "checker": "vision",
        "checker_model": "qwen3.5:4b",
        "pass_score": 8,
        # Quality first: with the checker on, a try scoring below min_score
        # (or missing the request) is thrown away and redone; it never
        # counts as an attempt. max_tries caps the tries per edit.
        "min_score": 7,
        "max_tries": 40,
        "checker_timeout": 300,
        # Replace with another picture (Paint by Example)
        "reference_model": "Fantasy-Studio/Paint-by-Example",
        "reference_steps": 40,
        "reference_guidance": 5.0,
        "reference_max_side": 512,
        # Blending into the original
        "padding": 48,
        "feather": 8,
        # Clear the area first: the edit area grows by clear_margin px and is
        # filled smoothly from its surroundings before the model runs, so
        # nothing of the old content shows (src/images_page._clear).
        "clear_first": False,
        "clear_margin": 16,
        # Paste exactly: tone a sharper / higher-resolution picture down to
        # the detail of the base picture around the mask (regions.match_detail).
        "match_detail": True,
    },
    # Actions on an answer (email, Teams, To Do, export), each one only after
    # the user approves the exact draft: docs/AGENT_ACTIONS_PLAN.md.
    "actions": {
        "enabled": False,
        "kinds": {"email": True, "teams_post": True, "task": True, "export": True},
        # [{"name", "email", "role", "aliases": [..]}]
        "address_book": [],
        "allowed_domains": [],
        "max_recipients": 10,
        "daily_caps": {"email": 20, "teams_post": 20, "task": 50},
        "todo_list_name": "InsightPilot",
        "export_folder": "exports",
        "draft_expiry_minutes": 15,
        "attach_xlsx": True,
        "teams_channel_label": "",
        # How email is sent: "graph" (Microsoft 365 mailbox) or "smtp" (any
        # email account, e.g. Gmail with an app password; password is a secret).
        "email_via": "graph",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "smtp_username": "",
        "smtp_from_name": "InsightPilot",
        # How tasks are created: "todo" (Microsoft To Do) or "ics" (a calendar
        # reminder file saved with the exports).
        "task_via": "todo",
    },
}

EMAIL_VIA = ("graph", "smtp")
TASK_VIA = ("todo", "ics")

ACTION_KINDS = ("email", "teams_post", "task", "export")

# Settings that change how the index is built: the Documents page asks for a
# rebuild when they differ from the ones the index was built with.
DOC_INDEX_SETTINGS = ("embedding_model", "chunk_chars", "overlap_chars",
                      "min_page_chars", "header_share")

# (minimum, maximum) for numeric settings; None in the data means "not set".
LIMITS = {
    "timeout_seconds": (5, 3600),
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
    "seed": (0, 2**31 - 1),
    "max_output_tokens": (16, 128000),
    "num_ctx": (1024, 1048576),
    "max_table_rows": (1, 5000),
    "chat_height": (300, 2000),
    "answer_timeout": (10, 3600),
    "chunk_chars": (300, 5000),
    "overlap_chars": (0, 1000),
    "top_k": (1, 20),
    "min_score": (0.0, 1.0),
    "answer_temperature": (0.0, 2.0),
    "answer_num_ctx": (1024, 131072),
    "candidates": (1, 200),
    "fusion_k": (1, 1000),
    "history_exchanges": (0, 10),
    "followup_words": (0, 50),
    "embed_batch": (1, 512),
    "embed_timeout": (5, 3600),
    "min_page_chars": (0, 1000),
    "header_share": (0.1, 1.0),
    "read_aloud_rate": (0.5, 2.0),
    "max_recipients": (1, 50),
    "daily_cap": (0, 1000),
    "draft_expiry_minutes": (1, 240),
    "smtp_port": (1, 65535),
    "dbchat_num_ctx": (1024, 131072),
    "max_tool_rounds": (1, 50),
    "analyst_drilldowns": (0, 5),
    "rows_for_model": (1, 500),
    "max_rows": (1, 10000),
    "query_timeout": (1, 600),
    "image_timeout": (30, 7200),
    "max_upload_mb": (1, 200),
    "image_steps": (1, 150),
    "image_guidance": (0.0, 30.0),
    "image_strength": (0.05, 1.0),
    "image_side": (256, 1536),
    "image_padding": (0, 512),
    "image_feather": (0, 64),
    "image_attempts": (1, 30),
    "image_choices": (1, 6),
    "image_clear_margin": (0, 128),
    "pass_score": (1, 10),
    "image_max_tries": (1, 200),
    "checker_timeout": (10, 1800),
}

SECRET_NAMES = ("planner_api_key", "verifier_api_key", "teams_webhook_url",
                "smtp_password", "dbchat_db_password")

_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def defaults():
    return copy.deepcopy(DEFAULTS)


# ---------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------

def _number(value, name, kind, optional, errors, label):
    if value is None or value == "":
        if optional:
            return None
        errors.append(f"{label}: a value is required.")
        return None
    if isinstance(value, bool):
        errors.append(f"{label}: must be a number.")
        return None
    try:
        number = kind(value)
    except (TypeError, ValueError):
        errors.append(f"{label}: must be a number.")
        return None
    low, high = LIMITS[name]
    if not low <= number <= high:
        errors.append(f"{label}: must be between {low} and {high}.")
        return None
    return number


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _clean_model(raw, base, label, errors):
    raw = raw if isinstance(raw, dict) else {}
    clean = dict(base)

    provider = raw.get("provider", base["provider"])
    if provider not in PROVIDERS:
        errors.append(f"{label}: unknown provider {provider!r}.")
        provider = base["provider"]
    clean["provider"] = provider

    clean["model"] = _text(raw.get("model", base["model"]))
    if not clean["model"]:
        errors.append(f"{label}: a model name is required.")
        clean["model"] = DEFAULT_MODELS[provider] or base["model"]

    clean["base_url"] = _text(raw.get("base_url", base["base_url"])).rstrip("/")
    if provider != "anthropic" and not clean["base_url"]:
        clean["base_url"] = DEFAULT_BASE_URLS[provider]
    if clean["base_url"] and not clean["base_url"].startswith(("http://", "https://")):
        errors.append(f"{label}: the address must start with http:// or https://.")
        clean["base_url"] = DEFAULT_BASE_URLS[provider]

    for name, kind, optional in (
        ("timeout_seconds", int, False),
        ("temperature", float, True),
        ("top_p", float, True),
        ("seed", int, True),
        ("max_output_tokens", int, True),
        ("num_ctx", int, False),
    ):
        value = _number(raw.get(name, base[name]), name, kind, optional,
                        errors, f"{label} / {name}")
        clean[name] = base[name] if (value is None and not optional) else value

    clean["keep_alive"] = _text(raw.get("keep_alive", base["keep_alive"]))
    clean["json_mode"] = bool(raw.get("json_mode", base["json_mode"]))
    clean["refusal_fallback"] = bool(
        raw.get("refusal_fallback", base["refusal_fallback"]))
    clean["reasoning_effort"] = _text(
        raw.get("reasoning_effort", base["reasoning_effort"]))

    token_parameter = raw.get("token_parameter", base["token_parameter"])
    clean["token_parameter"] = (
        token_parameter if token_parameter in TOKEN_PARAMETERS
        else base["token_parameter"])

    effort = raw.get("effort", base["effort"])
    if effort not in EFFORT_LEVELS:
        errors.append(f"{label}: unknown effort level {effort!r}.")
        effort = base["effort"]
    clean["effort"] = effort
    return clean


def validate(raw):
    """Return ``(clean_settings, errors)``.

    ``clean_settings`` always has the full schema: missing or invalid values
    fall back to the defaults, unknown keys are dropped. ``errors`` lists what
    was wrong, in words a person can act on.
    """

    raw = raw if isinstance(raw, dict) else {}
    errors = []
    clean = defaults()

    agent = raw.get("agent") if isinstance(raw.get("agent"), dict) else {}
    mode = agent.get("mode", "launcher")
    if mode not in AGENT_MODES:
        errors.append(f"Agent: unknown mode {mode!r}.")
        mode = "launcher"
    clean["agent"]["mode"] = mode

    clean["planner"] = _clean_model(
        raw.get("planner"), MODEL_DEFAULTS, "Planner model", errors)
    verifier_raw = raw.get("verifier") if isinstance(raw.get("verifier"), dict) else {}
    same = bool(verifier_raw.get("same_as_planner", True))
    # Problems in an unused verifier block are not reported.
    verifier_errors = [] if same else errors
    clean["verifier"] = _clean_model(
        verifier_raw, MODEL_DEFAULTS, "Verifier model", verifier_errors)
    clean["verifier"]["same_as_planner"] = same

    pipeline = raw.get("pipeline") if isinstance(raw.get("pipeline"), dict) else {}
    for name in ("request_guard", "repair_turn", "answerability_check",
                 "no_metric_trigger", "strict_metric_words",
                 "verifier_fail_closed", "measure_name_check",
                 "interpret_wording", "understand", "arabic_input",
                 "arabic_answers"):
        clean["pipeline"][name] = bool(
            pipeline.get(name, DEFAULTS["pipeline"][name]))
    clean["pipeline"]["understand_model"] = _text(pipeline.get(
        "understand_model", DEFAULTS["pipeline"]["understand_model"]))
    rows = _number(pipeline.get("max_table_rows", 50), "max_table_rows", int,
                   False, errors, "Rows shown per answer")
    clean["pipeline"]["max_table_rows"] = 50 if rows is None else rows

    powerbi = raw.get("powerbi") if isinstance(raw.get("powerbi"), dict) else {}
    for name in ("dataset_id", "workspace_id", "username", "report_id", "page_id"):
        clean["powerbi"][name] = _text(powerbi.get(name, ""))
    timeout = _number(powerbi.get("timeout_seconds", 60), "timeout_seconds",
                      int, False, errors, "Power BI timeout")
    clean["powerbi"]["timeout_seconds"] = 60 if timeout is None else timeout

    foundry = raw.get("foundry") if isinstance(raw.get("foundry"), dict) else {}
    clean["foundry"]["endpoint"] = _text(foundry.get("endpoint", ""))
    clean["foundry"]["model"] = _text(foundry.get("model", ""))

    interface = raw.get("interface") if isinstance(raw.get("interface"), dict) else {}
    questions = interface.get("starter_questions")
    if isinstance(questions, list):
        questions = [q.strip() for q in questions if isinstance(q, str) and q.strip()]
        clean["interface"]["starter_questions"] = questions[:8]
    height = _number(interface.get("chat_height", 735), "chat_height", int,
                     False, errors, "Chat panel height")
    clean["interface"]["chat_height"] = 735 if height is None else height
    clean["interface"]["show_query_details"] = bool(
        interface.get("show_query_details", True))
    clean["interface"]["create_charts"] = bool(
        interface.get("create_charts", True))

    voice = raw.get("voice") if isinstance(raw.get("voice"), dict) else {}
    clean["voice"]["autosend"] = bool(voice.get("autosend", False))
    default_voice = DEFAULTS["voice"]
    clean["voice"]["model"] = (_text(voice.get("model", default_voice["model"]))
                               or default_voice["model"])
    language = _text(voice.get("language", default_voice["language"])).lower()
    clean["voice"]["language"] = (language if language in ("auto", "en", "ar")
                                  else default_voice["language"])

    docs = raw.get("documents") if isinstance(raw.get("documents"), dict) else {}
    base = DEFAULTS["documents"]
    for name in ("folder", "ollama_url", "embedding_model", "answer_model"):
        clean["documents"][name] = _text(docs.get(name, base[name])) or base[name]
    for name in ("recursive", "show_excerpts", "read_aloud", "keyword_search",
                 "auto_index", "show_downloads"):
        clean["documents"][name] = bool(docs.get(name, base[name]))
    clean["documents"]["answer_keep_alive"] = _text(
        docs.get("answer_keep_alive", base["answer_keep_alive"]))
    prompt = docs.get("system_prompt", base["system_prompt"])
    prompt = prompt.strip() if isinstance(prompt, str) else ""
    if not prompt:
        prompt = base["system_prompt"]
    elif "{not_found}" not in prompt:
        errors.append("Documents: the answer instructions must contain "
                      "{not_found}, where the not-found reply goes.")
        prompt = base["system_prompt"]
    clean["documents"]["system_prompt"] = prompt
    clean["documents"]["not_found_text"] = (
        _text(docs.get("not_found_text", base["not_found_text"]))
        or base["not_found_text"])
    examples = docs.get("example_questions", base["example_questions"])
    if isinstance(examples, list):
        clean["documents"]["example_questions"] = [
            q.strip() for q in examples if isinstance(q, str) and q.strip()][:6]
    labels = {"answer_timeout": ("Answer timeout", int),
              "chunk_chars": ("Passage size", int),
              "overlap_chars": ("Passage overlap", int),
              "top_k": ("Passages per answer", int),
              "min_score": ("Minimum relevance", float),
              "answer_temperature": ("Answer temperature", float),
              "answer_num_ctx": ("Answer context window", int),
              "candidates": ("Search candidates", int),
              "fusion_k": ("Fusion constant", int),
              "history_exchanges": ("Follow-up memory", int),
              "followup_words": ("Short follow-up length", int),
              "embed_batch": ("Embedding batch size", int),
              "embed_timeout": ("Embedding timeout", int),
              "min_page_chars": ("Minimum text per page", int),
              "header_share": ("Header/footer share", float),
              "read_aloud_rate": ("Read aloud speed", float)}
    for name, (label, kind) in labels.items():
        value = _number(docs.get(name, base[name]), name, kind, False, errors,
                        f"Documents: {label}")
        clean["documents"][name] = base[name] if value is None else value
    if clean["documents"]["overlap_chars"] >= clean["documents"]["chunk_chars"]:
        errors.append("Documents: the overlap must be smaller than the passage size.")
        clean["documents"]["overlap_chars"] = base["overlap_chars"]

    clean["dbchat"] = _clean_dbchat(raw.get("dbchat"), errors)
    clean["images"] = _clean_images(raw.get("images"), errors)
    clean["actions"] = _clean_actions(raw.get("actions"), errors)
    return clean, errors


def clean_domain(value):
    """``@Company.com`` / ``company.com`` -> ``company.com``; "" if invalid."""

    value = _text(value).lower().lstrip("@")
    return value if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", value) else ""


def _clean_actions(raw, errors):
    raw = raw if isinstance(raw, dict) else {}
    base = DEFAULTS["actions"]
    clean = copy.deepcopy(base)
    clean["enabled"] = bool(raw.get("enabled", base["enabled"]))
    kinds = raw.get("kinds") if isinstance(raw.get("kinds"), dict) else {}
    clean["kinds"] = {k: bool(kinds.get(k, base["kinds"][k])) for k in ACTION_KINDS}
    clean["attach_xlsx"] = bool(raw.get("attach_xlsx", base["attach_xlsx"]))
    for name in ("todo_list_name", "export_folder"):
        clean[name] = _text(raw.get(name, base[name])) or base[name]
    clean["teams_channel_label"] = _text(raw.get("teams_channel_label", ""))
    for name, choices in (("email_via", EMAIL_VIA), ("task_via", TASK_VIA)):
        value = raw.get(name, base[name])
        clean[name] = value if value in choices else base[name]
    clean["smtp_host"] = _text(raw.get("smtp_host", base["smtp_host"])) or base["smtp_host"]
    clean["smtp_from_name"] = _text(raw.get("smtp_from_name", base["smtp_from_name"]))
    username = _text(raw.get("smtp_username", "")).lower()
    if username and not _EMAIL.match(username):
        errors.append("Actions: the sending email account must be an email address.")
        username = ""
    clean["smtp_username"] = username
    port = _number(raw.get("smtp_port", base["smtp_port"]), "smtp_port", int, False,
                   errors, "Actions: SMTP port")
    clean["smtp_port"] = base["smtp_port"] if port is None else port

    domains = raw.get("allowed_domains", [])
    domains = domains if isinstance(domains, list) else []
    clean["allowed_domains"] = []
    for domain in domains:
        if not _text(domain):
            continue
        cleaned = clean_domain(domain)
        if cleaned:
            if cleaned not in clean["allowed_domains"]:
                clean["allowed_domains"].append(cleaned)
        else:
            errors.append(f"Actions: {domain!r} is not an email domain "
                          "(example: company.com).")

    book = raw.get("address_book", [])
    book = book if isinstance(book, list) else []
    clean["address_book"] = []
    seen = set()
    for entry in book:
        if not isinstance(entry, dict):
            continue
        name = _text(entry.get("name"))
        email = _text(entry.get("email")).lower()
        role = _text(entry.get("role"))
        aliases = entry.get("aliases", [])
        if isinstance(aliases, str):
            aliases = aliases.split(",")
        aliases = [a.strip() for a in aliases if isinstance(a, str) and a.strip()]
        if not (name or email):
            continue
        if not name or not _EMAIL.match(email):
            errors.append(f"Actions: address book entry {name or email!r} needs "
                          "a name and a valid email address.")
            continue
        if email in seen:
            errors.append(f"Actions: {email} is in the address book twice.")
            continue
        seen.add(email)
        clean["address_book"].append(
            {"name": name, "email": email, "role": role, "aliases": aliases})

    limits = (("max_recipients", "max_recipients", "Recipients per email"),
              ("draft_expiry_minutes", "draft_expiry_minutes", "Draft expiry"))
    for name, limit, label in limits:
        value = _number(raw.get(name, base[name]), limit, int, False, errors,
                        f"Actions: {label}")
        clean[name] = base[name] if value is None else value
    caps = raw.get("daily_caps") if isinstance(raw.get("daily_caps"), dict) else {}
    for kind, default in base["daily_caps"].items():
        value = _number(caps.get(kind, default), "daily_cap", int, False, errors,
                        f"Actions: daily limit for {kind}")
        clean["daily_caps"][kind] = default if value is None else value
    return clean


def _clean_dbchat(raw, errors):
    raw = raw if isinstance(raw, dict) else {}
    base = DEFAULTS["dbchat"]
    clean = copy.deepcopy(base)
    for name in ("ollama_url", "model"):
        clean[name] = _text(raw.get(name, base[name])) or base[name]
    clean["database_label"] = _text(raw.get("database_label", base["database_label"]))
    clean["keep_alive"] = _text(raw.get("keep_alive", base["keep_alive"]))
    clean["database_notes"] = (raw.get("database_notes", "").strip()
                               if isinstance(raw.get("database_notes"), str) else "")
    url = _text(raw.get("database_url", base["database_url"])) or base["database_url"]
    from src.dbchat.service import url_problem

    problem = url_problem(url)
    if problem:
        errors.append("DBChat: " + problem)
        url = base["database_url"]
    clean["database_url"] = url
    for name in ("show_steps", "sql_editor"):
        clean[name] = bool(raw.get(name, base[name]))
    examples = raw.get("example_questions", base["example_questions"])
    if isinstance(examples, list):
        clean["example_questions"] = [
            q.strip() for q in examples if isinstance(q, str) and q.strip()][:6]
    labels = {"temperature": ("Temperature", float, "answer_temperature"),
              "num_ctx": ("Context window", int, "dbchat_num_ctx"),
              "answer_timeout": ("Answer timeout", int, "answer_timeout"),
              "max_tool_rounds": ("Tool rounds per question", int, "max_tool_rounds"),
              "rows_for_model": ("Rows the model reads", int, "rows_for_model"),
              "max_rows": ("Maximum rows per query", int, "max_rows"),
              "query_timeout": ("Query timeout", int, "query_timeout")}
    for name, (label, kind, limit) in labels.items():
        value = _number(raw.get(name, base[name]), limit, kind, False, errors,
                        f"DBChat: {label}")
        clean[name] = base[name] if value is None else value
    mode = raw.get("analyst_mode", base["analyst_mode"])
    if mode not in ANALYST_MODES:
        errors.append(f"DBChat: analyst mode must be one of {', '.join(ANALYST_MODES)}.")
        mode = base["analyst_mode"]
    clean["analyst_mode"] = mode
    clean["analyst"] = _clean_model(raw.get("analyst"), base["analyst"], "DBChat analyst model",
                                    errors)
    clean["analyst_sql_check"] = bool(raw.get("analyst_sql_check", base["analyst_sql_check"]))
    drills = _number(raw.get("analyst_drilldowns", base["analyst_drilldowns"]),
                     "analyst_drilldowns", int, False, errors, "DBChat: drill-downs")
    clean["analyst_drilldowns"] = base["analyst_drilldowns"] if drills is None else drills
    text = raw.get("semantic_model", "")
    text = text.strip() if isinstance(text, str) else ""
    if text:
        from src.dbchat.analyst.semantic import ModelError, parse

        try:
            parse(text)
        except ModelError as exc:
            errors.append(f"DBChat: {exc}")
            text = ""
    clean["semantic_model"] = text
    clean["agent_prompts"] = _clean_agent_prompts(raw.get("agent_prompts"), errors)
    return clean


AGENT_PROMPT_MAX = 2000


def _clean_agent_prompts(raw, errors):
    from src.dbchat.analyst.room import AGENTS

    if not isinstance(raw, dict):
        return {}
    clean = {}
    for agent, text in raw.items():
        if agent not in AGENTS:
            errors.append(f"DBChat: unknown agent '{agent}' in the agent prompts.")
            continue
        text = text.strip() if isinstance(text, str) else ""
        if len(text) > AGENT_PROMPT_MAX:
            errors.append(f"DBChat: the {agent} prompt is longer than {AGENT_PROMPT_MAX} "
                          "characters; it was shortened.")
            text = text[:AGENT_PROMPT_MAX]
        if text and text != AGENTS[agent]["focus"]:
            clean[agent] = text
    return clean


ANALYST_MODES = ("auto", "always", "off")
IMAGE_QUALITIES = ("fast", "best")
IMAGE_CHECKERS = ("vision", "off")


def _clean_images(raw, errors):
    raw = raw if isinstance(raw, dict) else {}
    base = DEFAULTS["images"]
    clean = copy.deepcopy(base)
    for name in ("service_url", "ollama_url", "describe_model", "reference_model",
                 "best_model", "checker_model"):
        clean[name] = _text(raw.get(name, base[name])) or base[name]
    clean["negative_prompt"] = _text(raw.get("negative_prompt", base["negative_prompt"]))
    clean["free_ollama"] = bool(raw.get("free_ollama", base["free_ollama"]))
    clean["clear_first"] = bool(raw.get("clear_first", base["clear_first"]))
    clean["match_detail"] = bool(raw.get("match_detail", base["match_detail"]))
    for name, choices in (("quality", IMAGE_QUALITIES), ("checker", IMAGE_CHECKERS)):
        value = _text(raw.get(name, base[name])).lower()
        if value not in choices:
            errors.append(f"Images: {name} must be one of {', '.join(choices)}.")
            value = base[name]
        clean[name] = value
    labels = {"timeout": ("Timeout", int, "image_timeout"),
              "max_upload_mb": ("Largest upload", int, "max_upload_mb"),
              "steps": ("Steps", int, "image_steps"),
              "guidance": ("Prompt strength", float, "image_guidance"),
              "strength": ("Change strength", float, "image_strength"),
              "max_side": ("Working size", int, "image_side"),
              "reference_steps": ("Steps (replace)", int, "image_steps"),
              "reference_guidance": ("Guidance (replace)", float, "image_guidance"),
              "reference_max_side": ("Working size (replace)", int, "image_side"),
              "padding": ("Context around the mask", int, "image_padding"),
              "feather": ("Soft edge", int, "image_feather"),
              "best_steps": ("Steps (best quality)", int, "image_steps"),
              "best_max_side": ("Working size (best quality)", int, "image_side"),
              "attempts": ("Attempts per edit", int, "image_attempts"),
              "choices": ("Results to choose from", int, "image_choices"),
              "clear_margin": ("Clear margin", int, "image_clear_margin"),
              "pass_score": ("Passing score", int, "pass_score"),
              "min_score": ("Lowest score kept", int, "pass_score"),
              "max_tries": ("Most tries", int, "image_max_tries"),
              "checker_timeout": ("Checker timeout", int, "checker_timeout")}
    for name, (label, kind, limit) in labels.items():
        value = _number(raw.get(name, base[name]), limit, kind, False, errors,
                        f"Images: {label}")
        clean[name] = base[name] if value is None else value
    return clean


# Settings that are not part of the measured Power BI assistant.
UNMEASURED_BLOCKS = ("documents", "actions", "dbchat", "images")


def is_default(settings):
    """True when the Power BI assistant runs as measured. The Documents
    page and action settings are not part of that measurement."""

    clean = validate(settings)[0]
    return ({k: v for k, v in clean.items() if k not in UNMEASURED_BLOCKS}
            == {k: v for k, v in DEFAULTS.items() if k not in UNMEASURED_BLOCKS})


def effective_verifier(settings):
    """The model block the answerability verifier actually uses."""

    if settings["verifier"].get("same_as_planner", True):
        return dict(settings["planner"])
    return {k: v for k, v in settings["verifier"].items() if k != "same_as_planner"}


def uses_cloud(settings):
    """True if any question text would leave this computer."""

    blocks = [settings["planner"], effective_verifier(settings)]
    return any(_is_remote(block) for block in blocks)


def _is_remote(block):
    if block["provider"] == "anthropic":
        return True
    url = block.get("base_url", "")
    return not any(host in url for host in ("//localhost", "//127.0.0.1", "//[::1]"))


# ---------------------------------------------------------------------
# Load / save
# ---------------------------------------------------------------------

def load(path=None):
    """Read settings; a missing or unreadable file gives the defaults."""

    path = Path(path) if path else SETTINGS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raw = {}
    return validate(raw)[0]


def save(settings, path=None):
    """Validate and write settings. Raises ``ValueError`` listing problems."""

    clean, errors = validate(settings)
    if errors:
        raise ValueError("\n".join(errors))
    path = Path(path) if path else SETTINGS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return clean


def reset(path=None):
    path = Path(path) if path else SETTINGS_FILE
    if path.exists():
        path.unlink()
    return defaults()


def stamp(path=None):
    """Changes whenever the saved settings or keys change (for cache keys)."""

    marks = []
    for file in (Path(path) if path else SETTINGS_FILE, SECRETS_FILE):
        try:
            marks.append(file.stat().st_mtime_ns)
        except OSError:
            marks.append(0)
    return tuple(marks)


# ---------------------------------------------------------------------
# API keys (encrypted for the current Windows user)
# ---------------------------------------------------------------------

def _persistence(path=None):
    from msal_extensions import build_encrypted_persistence

    path = Path(path) if path else SECRETS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    return build_encrypted_persistence(str(path))


def load_secrets(path=None):
    target = Path(path) if path else SECRETS_FILE
    if not target.exists():
        return {}
    try:
        data = json.loads(_persistence(target).load())
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items()
            if k in SECRET_NAMES and isinstance(v, str) and v}


def save_secret(name, value, path=None):
    """Store one API key; an empty value removes it."""

    if name not in SECRET_NAMES:
        raise ValueError(f"Unknown secret {name!r}")
    target = Path(path) if path else SECRETS_FILE
    secrets = load_secrets(target)
    value = (value or "").strip()
    if value:
        secrets[name] = value
    else:
        secrets.pop(name, None)
    _persistence(target).save(json.dumps(secrets))


def mask(value):
    """``sk-ab...wxyz`` style preview; never shows the middle of a key."""

    if not value:
        return ""
    if len(value) <= 10:
        return "*" * len(value)
    return f"{value[:5]}...{value[-4:]}"


def api_key_for(role, settings, secrets=None):
    """The key for ``role`` ("planner" or "verifier"), or "" if none saved."""

    secrets = load_secrets() if secrets is None else secrets
    if role == "verifier" and settings["verifier"].get("same_as_planner", True):
        role = "planner"
    return secrets.get(f"{role}_api_key", "")
