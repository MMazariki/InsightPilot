"""The Admin page: every tunable setting of the app in one place.

Rendered by ``src/main.py`` when the gear button is used (or the address ends
in ``?view=admin``). Values are read from and written to ``src/settings.py``.
"""

import json
import os

import streamlit as st

from src import llm
from src import settings as app_settings

PREFIX = "adm_"

PROVIDER_HINTS = {
    "ollama": (
        "Runs on this computer. Free; questions never leave the PC. Install "
        "more models with `ollama pull <name>`."
    ),
    "openai_compatible": (
        "Any service with an OpenAI-style `/chat/completions` endpoint. "
        "Examples of the address: OpenAI `https://api.openai.com/v1`, "
        "OpenRouter `https://openrouter.ai/api/v1`, Groq "
        "`https://api.groq.com/openai/v1`, Google Gemini "
        "`https://generativelanguage.googleapis.com/v1beta/openai`, LM Studio "
        "on this PC `http://localhost:1234/v1`. Billed by the provider per use."
    ),
    "anthropic": (
        "Claude models through Anthropic's API, for example `claude-opus-5-5` "
        "(most capable Opus), `claude-sonnet-5-5` or `claude-haiku-5-5` "
        "(cheapest). Billed by Anthropic per use."
    ),
}


def _key(name):
    return PREFIX + name


def _provider_changed(prefix):
    """Fill in sensible address/model defaults when the provider changes."""

    provider = st.session_state[_key(f"{prefix}_provider")]
    st.session_state[_key(f"{prefix}_base_url")] = app_settings.DEFAULT_BASE_URLS[provider]
    st.session_state[_key(f"{prefix}_model")] = app_settings.DEFAULT_MODELS[provider]


def _clear_widget_state():
    for name in [k for k in st.session_state if k.startswith(PREFIX)]:
        del st.session_state[name]


def _model_editor(prefix, block, secrets, saved_key_name):
    """Widgets for one model block. Returns ``(block, new_key, remove_key)``."""

    provider = st.selectbox(
        "Provider",
        app_settings.PROVIDERS,
        index=app_settings.PROVIDERS.index(block["provider"]),
        format_func=app_settings.PROVIDER_LABELS.get,
        key=_key(f"{prefix}_provider"),
        on_change=_provider_changed,
        args=(prefix,),
    )
    st.caption(PROVIDER_HINTS[provider])

    left, right = st.columns(2)
    with left:
        model = st.text_input(
            "Model name", value=block["model"], key=_key(f"{prefix}_model"),
            help="Exactly as the provider names it.")
    with right:
        base_url = st.text_input(
            "Service address",
            value=block["base_url"],
            key=_key(f"{prefix}_base_url"),
            placeholder="Leave empty for Anthropic's own API"
            if provider == "anthropic" else "",
            help="Where requests are sent. Change it only for a proxy or a "
                 "different server.",
        )

    if provider == "ollama":
        installed = llm.list_ollama_models(
            base_url or app_settings.DEFAULT_BASE_URLS["ollama"])
        if installed:
            st.caption("Installed in Ollama: " + ", ".join(f"`{m}`" for m in installed))
            if model and model not in installed:
                st.warning(
                    f"`{model}` is not installed in Ollama. Run "
                    f"`ollama pull {model}` first.", icon=":material/warning:")
        else:
            st.caption("Ollama is not reachable at this address right now.")

    new_key, remove_key = "", False
    if provider != "ollama":
        saved = secrets.get(saved_key_name, "")
        key_left, key_right = st.columns([3, 1], vertical_alignment="bottom")
        with key_left:
            new_key = st.text_input(
                "API key",
                type="password",
                key=_key(f"{prefix}_api_key"),
                placeholder=(f"Saved: {app_settings.mask(saved)} (leave empty to keep)"
                             if saved else "Paste the key from the provider"),
                help="Stored encrypted for your Windows account in "
                     "config\\secrets.bin. Never written to settings.json or "
                     "the logs.",
            )
        with key_right:
            remove_key = st.checkbox(
                "Remove saved key", key=_key(f"{prefix}_remove_key"),
                disabled=not saved)
        if provider == "anthropic" and not saved:
            st.caption(
                "Without a saved key, the `ANTHROPIC_API_KEY` environment "
                "variable or an `ant auth login` profile is used if present.")

    with st.expander("Tuning", expanded=False):
        a, b, c = st.columns(3)
        with a:
            timeout = st.number_input(
                "Wait for an answer (seconds)", min_value=5, max_value=3600,
                value=int(block["timeout_seconds"]), step=5,
                key=_key(f"{prefix}_timeout"),
                help="How long one model call may take before it is abandoned.")
        with b:
            max_output = st.number_input(
                "Maximum output tokens", min_value=16, max_value=128000,
                value=block["max_output_tokens"], step=256,
                key=_key(f"{prefix}_max_output"), placeholder="Provider default",
                help="Empty = the provider's default. A query plan needs "
                     "roughly 300 tokens; models that think first need far more.")
        temperature, top_p, seed = block["temperature"], block["top_p"], block["seed"]
        num_ctx, keep_alive = block["num_ctx"], block["keep_alive"]
        json_mode, token_parameter = block["json_mode"], block["token_parameter"]
        reasoning_effort, effort = block["reasoning_effort"], block["effort"]
        refusal_fallback = block["refusal_fallback"]

        if provider in ("ollama", "openai_compatible"):
            with c:
                temperature = st.number_input(
                    "Temperature", min_value=0.0, max_value=2.0,
                    value=block["temperature"], step=0.1,
                    key=_key(f"{prefix}_temperature"), placeholder="Provider default",
                    help="0 = the same answer every time (recommended for "
                         "queries). Empty = do not send; needed for some "
                         "reasoning models that reject this setting.")
            d, e, f = st.columns(3)
            with d:
                top_p = st.number_input(
                    "Top-p", min_value=0.0, max_value=1.0, value=block["top_p"],
                    step=0.05, key=_key(f"{prefix}_top_p"),
                    placeholder="Provider default",
                    help="Alternative to temperature. Leave empty normally.")
            with e:
                seed = st.number_input(
                    "Seed", min_value=0, max_value=2**31 - 1, value=block["seed"],
                    step=1, key=_key(f"{prefix}_seed"), placeholder="Not set",
                    help="Fixes randomness when temperature is above 0.")

        if provider == "ollama":
            g, h, _ = st.columns(3)
            with g:
                num_ctx = st.number_input(
                    "Context window (tokens)", min_value=1024, max_value=1048576,
                    value=int(block["num_ctx"]), step=1024,
                    key=_key(f"{prefix}_num_ctx"),
                    help="Must hold the instructions (about 5,000 tokens) plus "
                         "the question. Larger uses more memory.")
            with h:
                keep_alive = st.text_input(
                    "Keep model loaded", value=block["keep_alive"],
                    key=_key(f"{prefix}_keep_alive"), placeholder="Ollama default (5m)",
                    help="For example 30m, 2h, or -1 to keep it loaded always. "
                         "Longer avoids a slow first answer after a pause.")

        if provider == "openai_compatible":
            i, j, k = st.columns(3)
            with i:
                json_mode = st.checkbox(
                    "Ask for JSON output", value=block["json_mode"],
                    key=_key(f"{prefix}_json_mode"),
                    help="Sends response_format = json_object. Turn off only "
                         "if the service rejects it.")
            with j:
                token_parameter = st.selectbox(
                    "Name of the token-limit setting",
                    app_settings.TOKEN_PARAMETERS,
                    index=app_settings.TOKEN_PARAMETERS.index(block["token_parameter"]),
                    key=_key(f"{prefix}_token_parameter"),
                    help="Newer OpenAI models require max_completion_tokens; "
                         "most other services use max_tokens.")
            with k:
                reasoning_effort = st.text_input(
                    "Reasoning effort", value=block["reasoning_effort"],
                    key=_key(f"{prefix}_reasoning_effort"), placeholder="Not sent",
                    help="For reasoning models only, e.g. low, medium, high.")

        if provider == "anthropic":
            l, m, _ = st.columns(3)
            with l:
                effort = st.selectbox(
                    "Effort",
                    app_settings.EFFORT_LEVELS,
                    index=app_settings.EFFORT_LEVELS.index(block["effort"]),
                    format_func=lambda v: v or "Model default",
                    key=_key(f"{prefix}_effort"),
                    help="How much Claude thinks before answering. Lower is "
                         "faster and cheaper; `low` suits short query plans. "
                         "Claude models do not accept temperature.")
            with m:
                refusal_fallback = st.checkbox(
                    "Retry on a fallback model if declined",
                    value=block["refusal_fallback"],
                    key=_key(f"{prefix}_refusal_fallback"),
                    help="If a safety filter declines a request, Anthropic "
                         "re-runs it on another Claude model in the same call.")

    edited = dict(
        block, provider=provider, model=model, base_url=base_url,
        timeout_seconds=timeout, max_output_tokens=max_output,
        temperature=temperature, top_p=top_p, seed=seed, num_ctx=num_ctx,
        keep_alive=keep_alive, json_mode=json_mode,
        token_parameter=token_parameter, reasoning_effort=reasoning_effort,
        effort=effort, refusal_fallback=refusal_fallback,
    )
    return edited, new_key, remove_key


def _test_button(label, block, api_key, key):
    if st.button(label, key=_key(key), icon=":material/network_check:"):
        clean, errors = app_settings.validate({"planner": block})
        if errors:
            st.error("\n\n".join(errors))
            return
        with st.spinner("Asking the model..."):
            ok, message = llm.test_connection(clean["planner"], api_key)
        (st.success if ok else st.error)(message)


def _actions_tab(a, secrets):
    """Admin -> Actions. Returns ``(actions_block, new_webhook, remove_webhook)``."""

    st.caption(
        "Let the assistant email an answer, post it to Teams, create To Do tasks "
        "or export it. Every action is drafted on a card and runs only after you "
        "click Approve. Details: docs/AGENT_ACTIONS_PLAN.md.")
    enabled = st.checkbox("Enable actions", value=a["enabled"], key=_key("act_enabled"),
                          help="Off by default. When off, action requests in the chat "
                               "are answered with a short explanation.")
    labels = {"email": "Email", "teams_post": "Teams channel post (Workflows webhook)",
              "task": "Tasks / reminders", "export": "Export to Excel / CSV"}
    columns = st.columns(2)
    kinds = {}
    for index, kind in enumerate(app_settings.ACTION_KINDS):
        kinds[kind] = columns[index % 2].checkbox(
            labels[kind], value=a["kinds"][kind], key=_key(f"act_kind_{kind}"))

    st.subheader("Email", divider="gray")
    email_via = st.radio(
        "Send email with", app_settings.EMAIL_VIA,
        index=app_settings.EMAIL_VIA.index(a["email_via"]), horizontal=True,
        key=_key("act_email_via"),
        format_func={"graph": "Microsoft 365 mailbox (Graph)",
                     "smtp": "My own email account (SMTP)"}.get,
        help="Microsoft 365 needs an Exchange mailbox on the signed-in account. "
             "SMTP works with any email account, e.g. Gmail.")
    smtp_host, smtp_port = a["smtp_host"], a["smtp_port"]
    smtp_user, smtp_name, smtp_password, smtp_remove = (
        a["smtp_username"], a["smtp_from_name"], "", False)
    if email_via == "smtp":
        st.caption("For Gmail: turn on 2-Step Verification, then Google Account → "
                   "Security → App passwords → create one and paste its 16 letters "
                   "below (not your normal password). Stored encrypted for your "
                   "Windows account.")
        left, right = st.columns([3, 1])
        smtp_host = left.text_input("Server", value=a["smtp_host"], key=_key("act_smtp_host"))
        smtp_port = right.number_input("Port", 1, 65535, a["smtp_port"],
                                       key=_key("act_smtp_port"),
                                       help="587 (STARTTLS) or 465 (SSL)")
        left, right = st.columns(2)
        smtp_user = left.text_input("Sending account", value=a["smtp_username"],
                                    key=_key("act_smtp_user"),
                                    placeholder="you@gmail.com")
        smtp_name = right.text_input("Sender name", value=a["smtp_from_name"],
                                     key=_key("act_smtp_name"))
        saved_password = bool(secrets.get("smtp_password"))
        smtp_password = st.text_input(
            "App password", type="password", key=_key("act_smtp_password"),
            placeholder="Saved — type to replace" if saved_password else "")
        if saved_password:
            smtp_remove = st.checkbox("Remove the saved password",
                                      key=_key("act_smtp_password_rm"))
        ready = (a["email_via"] == "smtp" and a["smtp_username"] and saved_password)
        if st.button("Send a test email to myself", key=_key("act_smtp_test"),
                     icon=":material/outgoing_mail:", disabled=not ready,
                     help="Uses the saved settings: save first. Sends one short "
                          "email to the sending account only."):
            _smtp_test(a, secrets)

    st.subheader("Tasks", divider="gray")
    task_via = st.radio(
        "Create tasks in", app_settings.TASK_VIA,
        index=app_settings.TASK_VIA.index(a["task_via"]), horizontal=True,
        key=_key("act_task_via"),
        format_func={"todo": "Microsoft To Do (needs an Exchange mailbox)",
                     "ics": "Calendar reminders (.ics file)"}.get,
        help="Calendar reminders are saved with the exports; open the file to add "
             "them to Outlook, Google or Apple Calendar.")

    st.subheader("Address book", divider="gray")
    st.caption("Email goes only to these people, to addresses on the allowed "
               "domains, or to you. Aliases are other ways you refer to someone "
               "(comma-separated), e.g. *western manager, west*.")
    rows = [{"name": e["name"], "email": e["email"], "role": e["role"],
             "aliases": ", ".join(e["aliases"])} for e in a["address_book"]]
    edited = st.data_editor(
        rows or [{"name": "", "email": "", "role": "", "aliases": ""}],
        num_rows="dynamic", width="stretch", key=_key("act_book"),
        column_config={
            "name": st.column_config.TextColumn("Name"),
            "email": st.column_config.TextColumn("Email"),
            "role": st.column_config.TextColumn("Role"),
            "aliases": st.column_config.TextColumn("Aliases")})
    book = [dict(row) for row in edited if any(str(v or "").strip() for v in row.values())]
    domains = st.text_area(
        "Allowed email domains (one per line)", value="\n".join(a["allowed_domains"]),
        height=68, key=_key("act_domains"), placeholder="company.com")

    st.subheader("Teams", divider="gray")
    st.caption("In the Teams channel: ⋯ → Workflows → *Post to a channel when a "
               "webhook request is received* → copy the address here. It is stored "
               "encrypted, like the API keys.")
    channel = st.text_input("Channel name (shown on the card)",
                            value=a["teams_channel_label"], key=_key("act_channel"))
    saved_url = secrets.get("teams_webhook_url", "")
    webhook = st.text_input(
        "Webhook address", type="password", key=_key("act_webhook"),
        placeholder=(f"Saved ({saved_url[:30]}…) — type to replace" if saved_url
                     else "https://….logic.azure.com/workflows/…"))
    remove = False
    if saved_url:
        remove = st.checkbox("Remove the saved webhook address", key=_key("act_webhook_rm"))

    st.subheader("Limits and options", divider="gray")
    left, middle, right = st.columns(3)
    caps = {
        "email": left.number_input("Emails per day", 0, 1000, a["daily_caps"]["email"],
                                   key=_key("act_cap_email")),
        "teams_post": middle.number_input("Teams posts per day", 0, 1000,
                                          a["daily_caps"]["teams_post"],
                                          key=_key("act_cap_teams")),
        "task": right.number_input("Tasks per day", 0, 1000, a["daily_caps"]["task"],
                                   key=_key("act_cap_task")),
    }
    max_recipients = left.number_input("Recipients per email", 1, 50, a["max_recipients"],
                                       key=_key("act_max_to"))
    expiry = middle.number_input("Draft expires after (minutes)", 1, 240,
                                 a["draft_expiry_minutes"], key=_key("act_expiry"))
    todo = right.text_input("To Do list name", value=a["todo_list_name"],
                            key=_key("act_todo"))
    export = left.text_input("Export folder", value=a["export_folder"],
                             key=_key("act_export"), help="Relative to the project, "
                             "or a full path.")
    attach = middle.checkbox("Attach the table to emails", value=a["attach_xlsx"],
                             key=_key("act_attach"))

    st.subheader("Setup for email and To Do", divider="gray")
    st.markdown(
        "Azure portal → App registrations → the InsightPilot app → API permissions → "
        "Add a permission → Microsoft Graph → Delegated → `Mail.Send` and "
        "`Tasks.ReadWrite` → **Grant admin consent**. The first email or task then "
        "opens one Microsoft sign-in window to accept the new permission.")

    st.subheader("History", divider="gray")
    from src.actions import audit

    history = audit.entries(limit=200)
    if history:
        st.dataframe(
            [{"Time": e["time"].replace("T", " "), "User": e.get("user", ""),
              "Event": e["event"], "Kind": e["kind"],
              "Recipients": ", ".join(e.get("recipients", [])),
              "Subject": e.get("subject", ""), "Detail": e.get("detail", "")
              or "; ".join(e.get("problems", []))} for e in reversed(history)],
            hide_index=True, width="stretch", height=260)
        st.caption(f"From `{audit.LOG}` (newest first).")
    else:
        st.caption("No actions yet.")

    block = {
        "enabled": enabled, "kinds": kinds, "address_book": book,
        "allowed_domains": [d for d in domains.splitlines() if d.strip()],
        "max_recipients": max_recipients, "daily_caps": caps, "todo_list_name": todo,
        "export_folder": export, "draft_expiry_minutes": expiry, "attach_xlsx": attach,
        "teams_channel_label": channel,
        "email_via": email_via, "smtp_host": smtp_host, "smtp_port": smtp_port,
        "smtp_username": smtp_user, "smtp_from_name": smtp_name, "task_via": task_via,
    }
    secret_changes = {}
    if remove:
        secret_changes["teams_webhook_url"] = ""
    elif (webhook or "").strip():
        secret_changes["teams_webhook_url"] = webhook.strip()
    if smtp_remove:
        secret_changes["smtp_password"] = ""
    elif (smtp_password or "").strip():
        # Google shows app passwords in groups of four letters.
        secret_changes["smtp_password"] = "".join(smtp_password.split())
    return block, secret_changes


def _dbchat_tab(c, secrets):
    """The DBChat page's settings. Returns ``(block, secret_changes)``."""

    st.caption("The DBChat page answers questions about a SQL database with a "
               "local Ollama model. The model reaches the database only through "
               "the read-only MCP server: one SELECT per query, read-only "
               "transaction, a row limit and a time limit. Nothing leaves this "
               "computer. Who may open the page: Users and folder access → the "
               "DBChat permission.")

    st.markdown("**Database**")
    one, two = st.columns([2, 1])
    with one:
        db_url = st.text_input(
            "Database address (SQLAlchemy URL)", value=c["database_url"],
            key=_key("dbc_url"),
            help="For example postgresql+psycopg://mcp_reader@localhost:5432/shop, "
                 "sqlite:///C:/data/app.db or mysql+pymysql://user@host/db. Leave "
                 "the password out: use the password box, or PostgreSQL's "
                 "pgpass.conf. Use an account that may only read.")
    with two:
        db_label = st.text_input(
            "Name shown on the page", value=c["database_label"], key=_key("dbc_label"),
            help="Empty shows the address without its password.")
    saved_password = bool(secrets.get("dbchat_db_password"))
    one, two = st.columns([2, 1], vertical_alignment="bottom")
    with one:
        db_password = st.text_input(
            "Database password (optional)", type="password", key=_key("dbc_password"),
            placeholder="Saved — type to replace" if saved_password
            else "Not needed when pgpass.conf has it",
            help="Stored encrypted for your Windows account, like the API keys; "
                 "used only when the address has no password.")
    with two:
        db_password_rm = (st.checkbox("Remove the saved password", key=_key("dbc_password_rm"))
                          if saved_password else False)
    try:
        from sqlalchemy.engine import make_url

        if make_url(db_url).password:
            st.warning("This address contains a password, which is then stored in "
                       "plain text in config\\settings.json. Put it in the password "
                       "box instead.", icon=":material/key:")
    except Exception:
        pass
    if st.button("Test the connection", key=_key("dbc_test"), icon=":material/cable:",
                 help="Starts the read-only server with the address and password "
                      "above (saved or not) and lists the tables."):
        _dbchat_test(c, db_url, (db_password or "").strip() or secrets.get(
            "dbchat_db_password", ""))
    one, two = st.columns(2)
    with one:
        max_rows = st.number_input(
            "Maximum rows per query", 1, 10000, int(c["max_rows"]), key=_key("dbc_rows"),
            help="The server never returns more rows than this.")
    with two:
        query_timeout = st.number_input(
            "Query timeout (seconds)", 1, 600, int(c["query_timeout"]),
            key=_key("dbc_timeout"),
            help="The database cancels a query that runs longer.")
    notes = st.text_area(
        "Notes about this database for the model (optional)", value=c["database_notes"],
        height=90, key=_key("dbc_notes"),
        help="Added to the model's instructions, e.g. 'Amounts are in SAR. "
             "Cancelled orders have status cancelled; leave them out of revenue.'")

    st.markdown("**Model**")
    one, two, three = st.columns(3)
    with one:
        ollama_url = st.text_input("Ollama address", value=c["ollama_url"],
                                   key=_key("dbc_ollama"))
        model = st.text_input(
            "Model", value=c["model"], key=_key("dbc_model"),
            help="Must support tool calling, e.g. qwen2.5:7b-instruct, llama3.1:8b, "
                 "qwen3:8b.")
        installed = _ollama_models(ollama_url)
        if installed is not None and model not in installed \
                and f"{model}:latest" not in installed:
            st.warning(f"{model} is not installed: `ollama pull {model}`.",
                       icon=":material/download:")
    with two:
        temperature = st.number_input(
            "Temperature", 0.0, 2.0, float(c["temperature"]), step=0.1,
            key=_key("dbc_temperature"),
            help="0 gives the same SQL for the same question.")
        num_ctx = st.number_input(
            "Context window (tokens)", 1024, 131072, int(c["num_ctx"]), step=1024,
            key=_key("dbc_ctx"),
            help="Holds the instructions, the schema looked up and recent "
                 "questions. 8192 fits a 7B model on a 6 GB GPU.")
        keep_alive = st.text_input(
            "Keep the model loaded for", value=c["keep_alive"], key=_key("dbc_keep"),
            help="Ollama duration such as 5m or 1h; empty uses Ollama's default.")
    with three:
        answer_timeout = st.number_input(
            "Answer timeout per step (seconds)", 10, 3600, int(c["answer_timeout"]),
            key=_key("dbc_answer_timeout"))
        rounds = st.number_input(
            "Tool rounds per question", 1, 50, int(c["max_tool_rounds"]),
            key=_key("dbc_rounds"),
            help="The model gives up after this many rounds of tool calls.")
        rows_for_model = st.number_input(
            "Rows the model reads per query", 1, 500, int(c["rows_for_model"]),
            key=_key("dbc_model_rows"),
            help="The page shows every row; the model reads at most this many, "
                 "to keep small models accurate.")

    st.markdown("**Page**")
    one, two = st.columns(2)
    with one:
        examples = st.text_area(
            "Example questions (one per line)", value="\n".join(c["example_questions"]),
            height=100, key=_key("dbc_examples"), help="Shown on an empty chat. Up to 6.")
    with two:
        show_steps = st.checkbox("Show each step (tables looked up, SQL, rows)",
                                 value=c["show_steps"], key=_key("dbc_steps"))
        sql_editor = st.checkbox("SQL editor next to the chat", value=c["sql_editor"],
                                 key=_key("dbc_editor"),
                                 help="Lets users run their own read-only queries.")

    st.markdown("**Analyst team**")
    st.caption("\"Why\" and business-analysis questions (a drop in revenue, a sudden fall in "
               "transactions, how the business is doing) go to a team of agents: a planner, "
               "investigators that compute every number with fixed queries, a lead analyst "
               "that picks where to dig deeper, a writer and a critic that checks every "
               "number. Plain lookups stay with the SQL agent above.")
    one, two, three = st.columns(3)
    with one:
        modes = list(app_settings.ANALYST_MODES)
        analyst_mode = st.selectbox(
            "Use the analyst team", modes, index=modes.index(c["analyst_mode"]),
            key=_key("dbc_analyst_mode"),
            format_func={"auto": "Automatically for analysis questions",
                         "always": "For every question",
                         "off": "Never (SQL agent only)"}.get)
    with two:
        drilldowns = st.number_input(
            "Drill-downs per question", 0, 5, int(c["analyst_drilldowns"]),
            key=_key("dbc_drills"),
            help="Segments the lead analyst may split further (e.g. Germany by category).")
    with three:
        sql_check = st.checkbox(
            "Let the lead analyst ask the SQL agent one extra question",
            value=c["analyst_sql_check"], key=_key("dbc_sql_check"),
            help="For data the fixed analyses do not cover, such as marketing spend.")
    with st.expander("Analyst model", icon=":material/psychology:"):
        st.caption("Used by the planner, the lead analyst and the writer. The numbers never "
                   "come from this model. With a cloud provider, the question and the "
                   "computed findings (totals and segment figures) are sent to it; the rows "
                   "of the database are not.")
        analyst, analyst_key, analyst_remove = _model_editor(
            "dbc_analyst", c["analyst"], secrets, "dbchat_analyst_api_key")
    with st.expander("Semantic model (measures and dimensions)", icon=":material/schema:"):
        from src.dbchat.analyst import semantic

        st.caption("What the analysts may measure and slice by, as JSON: the FROM clause "
                   "with joins, the date column, measures (SQL aggregates), ratios and "
                   "dimensions. The built-in model fits the demo shop database; change it "
                   "for another database.")
        semantic_text = st.text_area(
            "Semantic model", value=c["semantic_model"] or json.dumps(
                semantic.DEFAULT_MODEL, indent=2), height=320, key=_key("dbc_semantic"),
            label_visibility="collapsed")
        try:
            parsed = semantic.parse(semantic_text)
            if parsed == semantic.DEFAULT_MODEL:
                semantic_text = ""
            st.caption(f"{len(parsed['measures'])} measures, {len(parsed.get('ratios') or {})}"
                       f" ratios, {len(parsed['dimensions'])} dimensions.")
        except semantic.ModelError as exc:
            st.error(str(exc), icon=":material/error:")

    with st.expander("Discussion Room: what each agent is told", icon=":material/forum:"):
        from src.dbchat.analyst import room

        st.caption("The instructions each agent follows when it is called on in the Agent "
                   "room. Write anything: a personality, a stance (for example more "
                   "conservative, or more willing to take risks), what to focus on, your "
                   "company's rules. Empty = the built-in instructions. The fixed rules "
                   "stay: only numbers from the findings, a short reply, at most one action.")
        agent_prompts = {}
        for tab, agent in zip(st.tabs(list(room.AGENTS)), room.AGENTS):
            with tab:
                st.caption(f"The {agent.lower()} {room.AGENTS[agent]['role']}.")
                text = st.text_area(
                    f"{agent} instructions", value=room.instructions(agent,
                                                                     c["agent_prompts"]),
                    height=140, key=_key(f"dbc_prompt_{agent}"),
                    label_visibility="collapsed")
                if text.strip() and text.strip() != room.AGENTS[agent]["focus"]:
                    agent_prompts[agent] = text.strip()
                    st.caption(":material/edit: Custom instructions. Clear the box to go "
                               "back to the built-in ones.")

    block = {"database_url": db_url, "database_label": db_label, "ollama_url": ollama_url,
             "model": model, "temperature": temperature, "num_ctx": num_ctx,
             "keep_alive": keep_alive, "answer_timeout": answer_timeout,
             "max_tool_rounds": rounds, "rows_for_model": rows_for_model,
             "max_rows": max_rows, "query_timeout": query_timeout,
             "show_steps": show_steps, "sql_editor": sql_editor,
             "database_notes": notes, "example_questions": examples.splitlines(),
             "analyst_mode": analyst_mode, "analyst": analyst,
             "analyst_drilldowns": drilldowns, "analyst_sql_check": sql_check,
             "semantic_model": semantic_text, "agent_prompts": agent_prompts}
    changes = {}
    if analyst_remove:
        changes["dbchat_analyst_api_key"] = ""
    elif analyst_key:
        changes["dbchat_analyst_api_key"] = analyst_key
    if db_password_rm:
        changes["dbchat_db_password"] = ""
    elif (db_password or "").strip():
        changes["dbchat_db_password"] = db_password.strip()
    return block, changes


def _images_tab(c):
    """The Images page's settings. Returns the block."""

    from src import imagegen_client

    st.caption("The Images page changes the masked part of a picture with local image "
               "models on this PC's GPU (Stable Diffusion inpainting for described "
               "changes, Paint by Example for a replacement picture). Pictures never "
               "leave this computer. Who may open the page: Users and folder access → "
               "the Images permission.")
    found = imagegen_client.status(c["service_url"])
    if found:
        st.success(f"Image service running on {found.get('gpu') or 'the processor'}; "
                   f"model in memory: {found.get('loaded') or 'none'}.",
                   icon=":material/check_circle:")
    elif imagegen_client.installed():
        st.info("The image service is installed but not running; the Images page "
                "starts it when needed.", icon=":material/power_off:")
    else:
        st.warning("The image service is not installed: run "
                   "`.\\scripts\\setup_imagegen.ps1 -Models` in the project folder.",
                   icon=":material/download:")

    st.markdown("**Service and GPU**")
    one, two, three = st.columns(3)
    with one:
        service_url = st.text_input("Image service address", value=c["service_url"],
                                    key=_key("img_url"))
        timeout = st.number_input("Timeout (seconds)", 30, 7200, int(c["timeout"]),
                                  key=_key("img_timeout"),
                                  help="The first edit also downloads and loads the model.")
    with two:
        ollama_url = st.text_input("Ollama address", value=c["ollama_url"],
                                   key=_key("img_ollama"))
        free_ollama = st.checkbox(
            "Unload Ollama's models before each edit", value=c["free_ollama"],
            key=_key("img_free"),
            help="A 6 GB GPU cannot hold a chat model and an image model at once. "
                 "Ollama loads its model again on the next question (a few seconds).")
    with three:
        max_upload = st.number_input("Largest upload (MB)", 1, 200, int(c["max_upload_mb"]),
                                     key=_key("img_upload"))

    st.markdown("**Describe the change**")
    one, two, three = st.columns(3)
    with one:
        describe_model = st.text_input(
            "Inpainting model (Hugging Face)", value=c["describe_model"],
            key=_key("img_describe_model"),
            help="Any diffusers inpainting model, e.g. Lykon/dreamshaper-8-inpainting or "
                 "stable-diffusion-v1-5/stable-diffusion-inpainting. A new one is "
                 "downloaded on first use.")
        max_side = st.number_input(
            "Working size (pixels, longer side)", 256, 1536, int(c["max_side"]), step=64,
            key=_key("img_side"),
            help="The masked area is worked on at this size, then fitted back. 512-768 "
                 "suits these models; larger needs more GPU memory.")
    with two:
        steps = st.number_input("Steps", 1, 150, int(c["steps"]), key=_key("img_steps"),
                                help="More steps: finer detail, slower.")
        guidance = st.number_input("Prompt strength (guidance)", 0.0, 30.0,
                                   float(c["guidance"]), step=0.5, key=_key("img_guidance"),
                                   help="How closely the result follows the description.")
    with three:
        strength = st.number_input(
            "Default change strength", 0.05, 1.0, float(c["strength"]), step=0.05,
            key=_key("img_strength"),
            help="1.0 replaces the masked area completely; lower keeps more of the "
                 "original. Users can change it per edit.")
    negative = st.text_input("Avoid (negative prompt)", value=c["negative_prompt"],
                             key=_key("img_negative"))

    st.markdown("**Best quality (described changes)**")
    one, two, three = st.columns(3)
    with one:
        quality = st.radio("Default quality", app_settings.IMAGE_QUALITIES,
                           index=app_settings.IMAGE_QUALITIES.index(c["quality"]),
                           format_func={"fast": "Fast", "best": "Best (slower)"}.get,
                           key=_key("img_quality"), horizontal=True,
                           help="Users can switch per edit on the page.")
        best_model = st.text_input(
            "Best-quality model (Hugging Face)", value=c["best_model"],
            key=_key("img_best_model"),
            help="An SDXL inpainting model. On a GPU under 10 GB it runs partly from "
                 "main memory (slower, same result).")
    with two:
        best_steps = st.number_input("Steps (best)", 1, 150, int(c["best_steps"]),
                                     key=_key("img_best_steps"))
    with three:
        best_side = st.number_input("Working size (best)", 256, 1536, int(c["best_max_side"]),
                                    step=64, key=_key("img_best_side"),
                                    help="SDXL was trained at 1024.")

    st.markdown("**Attempts and checking (maker-checker)**")
    one, two, three = st.columns(3)
    with one:
        attempts = st.number_input(
            "Attempts per edit", 1, 30, int(c["attempts"]), key=_key("img_attempts"),
            help="Default on the page. Each attempt uses the next seed.")
        choices = st.number_input(
            "Results to choose from", 1, 6, int(c["choices"]), key=_key("img_choices"),
            help="Default on the page: how many of the best attempts are shown side by "
                 "side to pick from. With the checker on, the page keeps going until "
                 "this many pass (or the attempts run out).")
        checker = st.radio("Check each attempt", app_settings.IMAGE_CHECKERS,
                           index=app_settings.IMAGE_CHECKERS.index(c["checker"]),
                           format_func={"vision": "With a vision model", "off": "Off"}.get,
                           key=_key("img_checker"), horizontal=True,
                           help="Default on the page. Off: all attempts are made and "
                                "shown to choose from.")
    with two:
        checker_model = st.text_input(
            "Checker model (Ollama, with vision)", value=c["checker_model"],
            key=_key("img_checker_model"),
            help="Looks at each attempt and scores it. Must support images, e.g. "
                 "qwen3.5:4b.")
        installed = _ollama_models(ollama_url)
        if installed is not None and checker_model not in installed \
                and f"{checker_model}:latest" not in installed:
            st.warning(f"{checker_model} is not installed: `ollama pull {checker_model}`.",
                       icon=":material/download:")
    with three:
        pass_score = st.number_input(
            "Passing score (1-10)", 1, 10, int(c["pass_score"]), key=_key("img_pass"),
            help="An attempt passes only when the checker finds the request carried out "
                 "and no defect (no extra objects, no halo or outline, nothing "
                 "distorted) in a close-up and in the whole picture, and its "
                 "whole-picture score is at least this. In a test of 12 graded "
                 "attempts, good ones scored 8-9.")
        min_score = st.number_input(
            "Lowest score kept (1-10)", 1, 10, int(c["min_score"]), key=_key("img_min_score"),
            help="A try scoring below this, or missing the request, is thrown away: it "
                 "does not count as an attempt and is never shown as a result. The page "
                 "paints again instead.")
        max_tries = st.number_input(
            "Most tries per edit", 1, 200, int(c["max_tries"]), key=_key("img_max_tries"),
            help="Safety cap on tries, thrown-away ones included. If none scores high "
                 "enough by then, there is no result (and a message says so). Fast: "
                 "about 20-35 s per try; Best quality: about 9 minutes per try.")
        checker_timeout = st.number_input("Checker timeout (seconds)", 10, 1800,
                                          int(c["checker_timeout"]), key=_key("img_ctimeout"))

    st.markdown("**Replace with another picture**")
    one, two, three = st.columns(3)
    with one:
        reference_model = st.text_input("Model (Hugging Face)", value=c["reference_model"],
                                        key=_key("img_reference_model"))
    with two:
        reference_steps = st.number_input("Steps ", 1, 150, int(c["reference_steps"]),
                                          key=_key("img_reference_steps"))
        reference_guidance = st.number_input("Guidance", 0.0, 30.0,
                                             float(c["reference_guidance"]), step=0.5,
                                             key=_key("img_reference_guidance"))
    with three:
        reference_side = st.number_input("Working size (pixels) ", 256, 1536,
                                         int(c["reference_max_side"]), step=64,
                                         key=_key("img_reference_side"),
                                         help="Paint by Example was trained at 512.")

    st.markdown("**Clear the area first**")
    one, two = st.columns(2)
    with one:
        clear_first = st.checkbox(
            "On by default", value=c["clear_first"], key=_key("img_clear_first"),
            help="Default on the page. The old content is wiped (filled with the plain "
                 "colours around it) before the model draws the new content.")
    with two:
        clear_margin = st.number_input(
            "Clear margin (pixels)", 0, 128, int(c["clear_margin"]),
            key=_key("img_clear_margin"),
            help="How far beyond the mask to clear and redraw, to catch edges and "
                 "shadows of the old content that the mask missed.")

    st.markdown("**Blending into the picture**")
    match_detail = st.checkbox(
        "Pasting: match the picture's sharpness (default on the page)",
        value=c["match_detail"], key=_key("img_match_detail"),
        help="Paste it exactly: a sharper or higher-resolution picture is toned down to "
             "the level of detail around the mask, so it does not stand out.")
    one, two = st.columns(2)
    with one:
        padding = st.number_input(
            "Context around the mask (pixels)", 0, 512, int(c["padding"]),
            key=_key("img_padding"),
            help="How much of the surroundings the model sees around a small mask.")
    with two:
        feather = st.number_input("Soft edge (pixels)", 0, 64, int(c["feather"]),
                                  key=_key("img_feather"),
                                  help="Blends the edited area into the rest. 0 = hard edge.")
    return {"service_url": service_url, "ollama_url": ollama_url, "free_ollama": free_ollama,
            "timeout": timeout, "max_upload_mb": max_upload,
            "describe_model": describe_model, "steps": steps, "guidance": guidance,
            "strength": strength, "negative_prompt": negative, "max_side": max_side,
            "reference_model": reference_model, "reference_steps": reference_steps,
            "reference_guidance": reference_guidance, "reference_max_side": reference_side,
            "padding": padding, "feather": feather, "quality": quality,
            "best_model": best_model, "best_steps": best_steps, "best_max_side": best_side,
            "attempts": attempts, "choices": choices, "checker": checker,
            "checker_model": checker_model,
            "pass_score": pass_score, "checker_timeout": checker_timeout,
            "min_score": min_score, "max_tries": max_tries,
            "clear_first": clear_first, "clear_margin": clear_margin,
            "match_detail": match_detail}


def _ollama_models(base_url):
    try:
        return set(llm.list_ollama_models(base_url))
    except Exception:
        return None


def _dbchat_test(c, db_url, password):
    from src.dbchat import service
    from src.dbchat.mcp_client import McpClient

    problem = service.url_problem(db_url)
    if problem:
        st.error(problem)
        return
    client = McpClient(service.full_url(db_url, password), service.SERVER_LOG,
                       max_rows=c["max_rows"], timeout_seconds=c["query_timeout"])
    try:
        with st.spinner("Connecting..."):
            names = client.call("list_tables")
        tables, views = names.get("tables") or [], names.get("views") or []
        st.success(f"Connected to {service.display_url(db_url)}: {len(tables)} table(s), "
                   f"{len(views)} view(s)" + (": " + ", ".join((tables + views)[:12])
                                              if tables or views else "."),
                   icon=":material/check_circle:")
    except Exception as exc:
        st.error(f"Could not connect: {exc}", icon=":material/error:")
    finally:
        client.close()


def _smtp_test(a, secrets):
    from src.actions.executors import run_email_smtp

    settings = app_settings.load()
    draft = {"subject": "InsightPilot test email", "note": "This is a test of the "
             "email action. No reply is needed.", "attach": False,
             "recipients": [{"name": "Me", "email": a["smtp_username"]}],
             "context": {"question": "Test email", "columns": [], "rows": [],
                         "notes": [], "answered_at": ""}}
    with st.spinner("Sending..."):
        result = run_email_smtp(draft, settings, secrets=secrets)
    (st.success if result["ok"] else st.error)(result["detail"])


def render(agent_mode_in_use, voice_installed):
    """Draw the Admin page. Returns True if settings were saved this run."""

    saved = app_settings.load()
    secrets = app_settings.load_secrets()

    # Leaving the page is done from the navigation bar above it.
    st.html(
        '<div class="ip-card-title" style="font-size:1.25rem">Admin settings</div>'
        '<div class="ip-card-sub">Models, answer checks, Power BI and the '
        "interface. Changes apply to the next question after you save.</div>"
    )

    notice = st.session_state.pop("admin_notice", None)
    if notice:
        st.success(notice, icon=":material/check_circle:")

    tabs = st.tabs(["Models", "Answer checks", "Power BI", "Interface",
                    "Voice", "Documents", "DBChat", "Images", "Actions", "About"])

    # ---------------------------------------------------------- Models
    with tabs[0]:
        mode_labels = {
            "launcher": f"Decided by the launcher (now: {agent_mode_in_use})",
            "structured": "Structured pipeline: plans a query, checks it, runs it read-only",
            "foundry": "Azure AI Foundry agent (cloud, billed by Azure; not covered by the measured results)",
        }
        agent_mode = st.selectbox(
            "Assistant",
            app_settings.AGENT_MODES,
            index=app_settings.AGENT_MODES.index(saved["agent"]["mode"]),
            format_func=mode_labels.get,
            key=_key("agent_mode"),
            help="The background server starts the structured pipeline. The "
                 "settings below apply to the structured pipeline.",
        )

        st.subheader("Planner model", divider="gray")
        st.caption("Turns the question into a query plan. This is the model "
                   "that decides answer quality.")
        planner, planner_key, planner_remove = _model_editor(
            "planner", saved["planner"], secrets, "planner_api_key")
        _test_button(
            "Test planner model", planner,
            planner_key or ("" if planner_remove else secrets.get("planner_api_key", "")),
            "test_planner")

        st.subheader("Verifier model", divider="gray")
        st.caption("Double-checks that a plan really answers the question "
                   "(see Answer checks). A stronger verifier than planner "
                   "catches more wrong answers.")
        same = st.checkbox(
            "Use the planner model for verifying",
            value=saved["verifier"]["same_as_planner"], key=_key("verifier_same"))
        verifier, verifier_key, verifier_remove = dict(saved["verifier"]), "", False
        if not same:
            block = {k: v for k, v in saved["verifier"].items() if k != "same_as_planner"}
            verifier, verifier_key, verifier_remove = _model_editor(
                "verifier", block, secrets, "verifier_api_key")
            _test_button(
                "Test verifier model", verifier,
                verifier_key or ("" if verifier_remove else secrets.get("verifier_api_key", "")),
                "test_verifier")
        verifier["same_as_planner"] = same

        with st.expander("Azure AI Foundry agent settings"):
            st.caption("Used only when the assistant above is the Foundry agent.")
            foundry_endpoint = st.text_input(
                "Project endpoint", value=saved["foundry"]["endpoint"],
                key=_key("foundry_endpoint"), placeholder="Built-in endpoint")
            foundry_model = st.text_input(
                "Model deployment name", value=saved["foundry"]["model"],
                key=_key("foundry_model"), placeholder="Built-in (gpt-5.2)")

    # --------------------------------------------------- Answer checks
    with tabs[1]:
        st.caption(
            "These protect against wrong or unsupported answers. The defaults "
            "are the configuration that was measured (pipeline v11).")
        p = saved["pipeline"]
        request_guard = st.checkbox(
            "Refuse requests to change data", value=p["request_guard"],
            key=_key("request_guard"),
            help='Blocks questions like "Change the Q4 target" before any '
                 "model is called. Queries are read-only regardless.")
        repair_turn = st.checkbox(
            "Let the model fix a rejected plan once", value=p["repair_turn"],
            key=_key("repair_turn"),
            help="When a plan fails validation, the model gets the reason and "
                 "one more try. Off = fewer model calls, more failed questions.")
        answerability = st.checkbox(
            "Verify that the plan answers the question",
            value=p["answerability_check"], key=_key("answerability_check"),
            help="Runs the verifier when the question uses words that are not "
                 "in the data model. Off = unsupported questions such as "
                 "forecasts may be answered with unrelated data.")
        no_metric = st.checkbox(
            "Also verify questions that name no metric",
            value=p["no_metric_trigger"], key=_key("no_metric_trigger"),
            disabled=not answerability,
            help='Catches vague questions such as "Show me the totals".')
        strict_words = st.checkbox(
            "Stricter: a grouping word alone is not a metric (experimental)",
            value=p["strict_metric_words"], key=_key("strict_metric_words"),
            disabled=not answerability,
            help='Catches "Rank the regions". In testing (pipeline v12) it '
                 "declined 6 of 8 vague questions instead of 0, but also "
                 'wrongly declined "Distinct stores per channel", so it is '
                 "off by default.")
        fail_closed = st.checkbox(
            "Do not answer when the verifier's reply is unusable",
            value=p["verifier_fail_closed"], key=_key("verifier_fail_closed"),
            disabled=not answerability,
            help="By default an unreadable verifier reply lets the answer "
                 "through. On = safer, but an occasional good question is "
                 "declined.")
        measure_names = st.checkbox(
            'Decline measures the model does not have ("net profit")',
            value=p["measure_name_check"], key=_key("measure_name_check"),
            help='A "net" or "gross" phrase that names no measure is '
                 "declined with the closest measures, instead of being "
                 "answered with a different measure. Added after the "
                 "measured pipeline v11; not part of its accuracy figures.")
        interpret_wording = st.checkbox(
            "Understand everyday wording, relative dates and typos",
            value=p["interpret_wording"], key=_key("interpret_wording"),
            help='"branch" is read as store, "revenue" as net sales, "this '
                 'year" as the current year, "regoin" as region, and so on; '
                 "the answer says how the question was read. A declined "
                 "question comes with a suggested rephrasing. Added after "
                 "the measured pipeline v11; not part of its accuracy "
                 "figures.")
        understand_step = st.checkbox(
            "Understand questions as plain English first (AI reading step)",
            value=p["understand"], key=_key("understand"),
            help="The AI reads the question freely (typos, synonyms, "
                 "relative dates, vague wording), writes it as an explicit "
                 "business request, then the planner builds the query under "
                 "the model's rules. It declines only requests to change data "
                 "and messages unrelated to the data, and says what it "
                 "assumed. While on, it replaces the wording rules, the "
                 "measure-name check and the answerability check. One extra "
                 "model call per question. Not yet measured.")
        understand_model = st.text_input(
            "Model for the reading step", value=p["understand_model"],
            key=_key("understand_model"), disabled=not understand_step,
            help="A general language model reads plain English better than "
                 "the coding model used for planning. Empty = the planner "
                 "model. Runs on the same Ollama server as the planner.")
        arabic_input = st.checkbox(
            "Accept questions in Arabic",
            value=p.get("arabic_input", True), key=_key("arabic_input"),
            help="An Arabic question (typed or spoken) is translated to "
                 "English before it is read: dataset names (measures, "
                 "cities, channels, months) and Hijri dates are converted "
                 "in code, the rest by the reading-step model, and the "
                 "answer shows the English it was read as. One extra model "
                 "call per Arabic question.")
        arabic_answers = st.checkbox(
            "Answer Arabic questions in Arabic",
            value=p.get("arabic_answers", True), key=_key("arabic_answers"),
            disabled=not arabic_input,
            help="The notes, table headers and well-known values (cities, "
                 "channels, categories, months) are shown in Arabic; the "
                 "query plan and DAX stay in English, and brand and store "
                 "names as they are in the data. Written in code: no extra "
                 "model call.")
        max_rows = st.number_input(
            "Rows shown per answer", min_value=1, max_value=5000,
            value=int(p["max_table_rows"]), step=10, key=_key("max_table_rows"))

    # -------------------------------------------------------- Power BI
    with tabs[2]:
        st.caption(
            "Leave a field empty to use the built-in value or the matching "
            "environment variable.")
        b = saved["powerbi"]
        st.warning(
            "The planner knows the tables, columns and values of the current "
            "dataset from a saved snapshot (`evaluation/semantic_model_schema"
            ".json`). Pointing at a different dataset without refreshing that "
            "snapshot will produce failing queries.",
            icon=":material/warning:")
        one, two = st.columns(2)
        with one:
            dataset_id = st.text_input(
                "Dataset ID (questions)", value=b["dataset_id"],
                key=_key("dataset_id"),
                placeholder=os.environ.get("POWERBI_DATASET_ID", "Built-in dataset"))
            workspace_id = st.text_input(
                "Workspace ID", value=b["workspace_id"], key=_key("workspace_id"),
                placeholder=os.environ.get("POWERBI_WORKSPACE_ID", "My workspace"))
            username = st.text_input(
                "Sign-in account", value=b["username"], key=_key("username"),
                placeholder=os.environ.get("ENTRA_USERNAME", "First signed-in account"),
                help="The Microsoft account that has Power BI. Answers use "
                     "it, and the report panel's sign-in suggests it in the "
                     "account chooser. Leave empty to use the first saved "
                     "sign-in.")
        with two:
            report_id = st.text_input(
                "Report ID (right-hand panel)", value=b["report_id"],
                key=_key("report_id"), placeholder="Built-in report")
            page_id = st.text_input(
                "Report page ID", value=b["page_id"], key=_key("page_id"),
                placeholder="Automatic: the page named AI Canvas",
                help="Leave empty. The page is then looked up by name each "
                     "time, so republishing the report from Power BI Desktop "
                     "cannot break the link. Charts are added to this page.")
            powerbi_timeout = st.number_input(
                "Wait for Power BI (seconds)", min_value=5, max_value=3600,
                value=int(b["timeout_seconds"]), step=5, key=_key("powerbi_timeout"))
        st.caption(
            "Tenant and application IDs come from the `ENTRA_TENANT_ID` and "
            "`ENTRA_CLIENT_ID` environment variables: "
            + ("both are set." if os.environ.get("ENTRA_TENANT_ID")
               and os.environ.get("ENTRA_CLIENT_ID") else "**not set**."))

    # ------------------------------------------------------- Interface
    with tabs[3]:
        i = saved["interface"]
        starters = st.text_area(
            "Starter questions (one per line, up to 8)",
            value="\n".join(i["starter_questions"]), height=150,
            key=_key("starter_questions"),
            help="Shown as buttons on the empty chat screen.")
        col_a, col_b = st.columns(2)
        with col_a:
            chat_height = st.number_input(
                "Chat panel height (pixels)", min_value=300, max_value=2000,
                value=int(i["chat_height"]), step=20, key=_key("chat_height"))
        with col_b:
            show_details = st.checkbox(
                'Show "How this was answered" under each answer',
                value=i["show_query_details"], key=_key("show_query_details"),
                help="The query plan and the DAX that was run.")
        create_charts = st.checkbox(
            "Add a chart of each answer to the Power BI report",
            value=i["create_charts"], key=_key("create_charts"),
            help="Built from the checked query plan, no model involved. A "
                 "chart is added when the answer has one breakdown, uses "
                 "model measures and is not filtered or limited. You must be "
                 "signed in to the report on the right to see it.")

    # ----------------------------------------------------------- Voice
    with tabs[4]:
        v = saved["voice"]
        if not voice_installed:
            st.info(
                "Voice input is not installed yet (see docs/VOICE_INPUT_PLAN"
                ".md). These settings take effect once it is.",
                icon=":material/mic_off:")
        voice_autosend = st.checkbox(
            "Send spoken questions immediately, without review",
            value=v["autosend"], key=_key("voice_autosend"),
            help="Off = the heard text is placed in the box for you to check.")
        voice_model = st.text_input(
            "Speech model", value=v["model"], key=_key("voice_model"),
            help="English and Arabic: medium-q5_0 (540 MB, about 6 s per "
                 "question with detection, 3 s with a fixed language), "
                 "small-q5_1 (190 MB, about 2 s, weaker Arabic) or "
                 "large-v3-turbo-q5_0 (550 MB, best Arabic, about 35 s on "
                 "this CPU). English only: base.en (141 MB, about 1 s). "
                 "Downloaded on first use; loaded on the next spoken question.")
        language_names = {"auto": "English or Arabic (detected)",
                          "en": "English", "ar": "Arabic"}
        voice_language = st.selectbox(
            "Spoken language", list(language_names),
            index=list(language_names).index(v.get("language", "auto")),
            format_func=language_names.get, key=_key("voice_language"),
            help="Detected picks English or Arabic for each question. Fix "
                 "it to one language if short questions are misheard. "
                 "Arabic needs a multilingual model (not one ending in .en).")
        if voice_language != "en" and ".en" in voice_model:
            st.warning(f"{voice_model} understands English only; choose "
                       "medium-q5_0 to speak Arabic.",
                       icon=":material/translate:")

    # ------------------------------------------------------- Documents
    d = saved["documents"]
    with tabs[5]:
        st.caption("The Documents page answers questions from the PDFs in a "
                   "folder, using local Ollama models. PDF text never leaves "
                   "this computer. Each numbered subfolder is searched "
                   "separately and only when its number is entered.")

        st.markdown("**Folder and models**")
        one, two = st.columns(2)
        with one:
            doc_folder = st.text_input(
                "PDF folder", value=d["folder"], key=_key("doc_folder"),
                help="An absolute path, or a folder inside the project. Put "
                     "each group of PDFs in its own subfolder (for example "
                     "102).")
            doc_recursive = st.checkbox(
                "Include subfolders inside each numbered folder",
                value=d["recursive"], key=_key("doc_recursive"))
            doc_url = st.text_input("Ollama address", value=d["ollama_url"],
                                    key=_key("doc_url"))
        with two:
            doc_embedding = st.text_input(
                "Embedding model (search)", value=d["embedding_model"],
                key=_key("doc_embedding"),
                help="Turns passages into vectors for search. English: "
                     "nomic-embed-text; multilingual: bge-m3. Changing it "
                     "rebuilds the index.")
            doc_answer = st.text_input(
                "Answer model", value=d["answer_model"], key=_key("doc_answer"),
                help="Writes the answer from the retrieved passages.")

        st.markdown("**Answer**")
        one, two, three = st.columns(3)
        with one:
            doc_temperature = st.number_input(
                "Temperature", 0.0, 2.0, float(d["answer_temperature"]), step=0.1,
                key=_key("doc_temperature"),
                help="0 = the same answer every time and closest to the "
                     "sources. Higher = freer wording.")
            doc_timeout = st.number_input(
                "Answer timeout (seconds)", 10, 3600, int(d["answer_timeout"]),
                key=_key("doc_timeout"))
        with two:
            doc_num_ctx = st.number_input(
                "Context window (tokens)", 1024, 131072, int(d["answer_num_ctx"]),
                step=1024, key=_key("doc_num_ctx"),
                help="Must hold the instructions, the passages and recent "
                     "turns. Larger uses more memory.")
            doc_keep_alive = st.text_input(
                "Keep the model loaded for", value=d["answer_keep_alive"],
                key=_key("doc_keep_alive"),
                help="Ollama duration such as 5m or 1h; 0 unloads right "
                     "after each answer; empty uses Ollama's default.")
        with three:
            doc_not_found = st.text_input(
                "Reply when the documents do not answer",
                value=d["not_found_text"], key=_key("doc_not_found"))
        doc_prompt = st.text_area(
            "Answer instructions (system prompt)", value=d["system_prompt"],
            height=210, key=_key("doc_prompt"),
            help="Must contain {not_found}, where the reply above goes. A "
                 "rule to ignore instructions inside the documents is always "
                 "added if missing.")

        st.markdown("**Search**")
        one, two, three = st.columns(3)
        with one:
            doc_top_k = st.number_input(
                "Passages per answer", 1, 20, int(d["top_k"]), key=_key("doc_top_k"),
                help="How many passages the answer model reads.")
            doc_candidates = st.number_input(
                "Candidates per search", 1, 200, int(d["candidates"]),
                key=_key("doc_candidates"),
                help="Passages considered by each search before the best are "
                     "picked.")
        with two:
            doc_min_score = st.number_input(
                "Minimum relevance", 0.0, 1.0, float(d["min_score"]), step=0.05,
                key=_key("doc_min_score"),
                help="Below this, and with no keyword match, the page answers "
                     "that the documents do not cover the question, without "
                     "asking the model. With nomic-embed-text unrelated "
                     "questions score about 0.5.")
            doc_fusion_k = st.number_input(
                "Fusion constant", 1, 1000, int(d["fusion_k"]),
                key=_key("doc_fusion_k"),
                help="How meaning and keyword rankings are merged (reciprocal "
                     "rank fusion). Lower favours each list's top results.")
        with three:
            doc_keyword = st.checkbox(
                "Also search by exact words", value=d["keyword_search"],
                key=_key("doc_keyword"),
                help="Finds codes, names and numbers that meaning-based "
                     "search can miss.")

        st.markdown("**Follow-up questions**")
        one, two = st.columns(2)
        with one:
            doc_history = st.number_input(
                "Earlier exchanges remembered", 0, 10, int(d["history_exchanges"]),
                key=_key("doc_history"),
                help="Question-and-answer pairs sent with a new question. 0 "
                     "treats every question on its own.")
        with two:
            doc_followup = st.number_input(
                "Short follow-up: fewer than (words)", 0, 50,
                int(d["followup_words"]), key=_key("doc_followup"),
                help="A question this short is searched together with the "
                     "previous question (\"and the education?\").")

        st.markdown("**Indexing**")
        one, two, three = st.columns(3)
        with one:
            doc_chunk = st.number_input(
                "Passage size (characters)", 300, 5000, int(d["chunk_chars"]),
                step=100, key=_key("doc_chunk"))
            doc_overlap = st.number_input(
                "Passage overlap (characters)", 0, 1000, int(d["overlap_chars"]),
                step=50, key=_key("doc_overlap"))
        with two:
            doc_min_page = st.number_input(
                "Minimum text per page (characters)", 0, 1000,
                int(d["min_page_chars"]), key=_key("doc_min_page"),
                help="Pages with less text are skipped; a file with no such "
                     "page is listed as 'no text layer'.")
            doc_header_share = st.number_input(
                "Header/footer: on at least this share of pages", 0.1, 1.0,
                float(d["header_share"]), step=0.05, key=_key("doc_header_share"),
                help="Short lines repeated on this share of pages are removed "
                     "as headers or footers.")
        with three:
            doc_batch = st.number_input(
                "Embedding batch size", 1, 512, int(d["embed_batch"]),
                key=_key("doc_batch"))
            doc_embed_timeout = st.number_input(
                "Embedding timeout (seconds)", 5, 3600, int(d["embed_timeout"]),
                key=_key("doc_embed_timeout"))
            doc_auto_index = st.checkbox(
                "Index new and changed files when the page opens",
                value=d["auto_index"], key=_key("doc_auto_index"))
        st.caption("Changing the embedding model, passage size, overlap, "
                   "minimum text per page or header/footer share rebuilds the "
                   "index the next time the Documents page indexes.")

        st.markdown("**Page**")
        one, two = st.columns(2)
        with one:
            doc_examples = st.text_area(
                "Example questions (one per line)",
                value="\n".join(d["example_questions"]), height=100,
                key=_key("doc_examples"),
                help="Shown on an empty chat. Up to 6.")
        with two:
            doc_excerpts = st.checkbox(
                "Show the passages used under each answer",
                value=d["show_excerpts"], key=_key("doc_excerpts"))
            doc_downloads = st.checkbox(
                "Show a button to open each source PDF",
                value=d["show_downloads"], key=_key("doc_downloads"))
            doc_read_aloud = st.checkbox(
                "Read aloud button under each answer",
                value=d["read_aloud"], key=_key("doc_read_aloud"),
                help="Uses the browser's own voices (local Windows voices "
                     "first), so the answer is not sent anywhere.")
            doc_rate = st.number_input(
                "Read aloud speed", 0.5, 2.0, float(d["read_aloud_rate"]),
                step=0.1, key=_key("doc_rate"))

    # ---------------------------------------------------------- DBChat
    with tabs[6]:
        dbchat, dbchat_secrets = _dbchat_tab(saved["dbchat"], secrets)

    # ---------------------------------------------------------- Images
    with tabs[7]:
        images = _images_tab(saved["images"])

    # --------------------------------------------------------- Actions
    with tabs[8]:
        actions, action_secrets = _actions_tab(saved["actions"], secrets)
    action_secrets = {**action_secrets, **dbchat_secrets}

    # ----------------------------------------------------------- About
    with tabs[9]:
        st.markdown(
            f"""
* Settings file: `{app_settings.SETTINGS_FILE}`
* API keys: `{app_settings.SECRETS_FILE}` (encrypted for your Windows account)
* Measured accuracy is documented in `docs/EVALUATION.md` and applies **only**
  to the default settings: local `qwen2.5-coder:7b`, all checks as shipped.
  A different model may be better or worse; it has not been measured.
* With a cloud model, each question, the planner instructions (table, column
  and measure names, sample column values) and the draft query plan are sent
  to that provider. Query results are never sent to any model.
* Provider subscriptions for chat apps (for example ChatGPT Plus or Claude
  Pro) do not include API access. You need an API key from the provider's
  developer console, billed per use.
"""
        )

    # ---------------------------------------------------------- Assemble
    edited = {
        "agent": {"mode": agent_mode},
        "planner": planner,
        "verifier": verifier,
        "pipeline": {
            "request_guard": request_guard,
            "repair_turn": repair_turn,
            "answerability_check": answerability,
            "no_metric_trigger": no_metric,
            "strict_metric_words": strict_words,
            "verifier_fail_closed": fail_closed,
            "measure_name_check": measure_names,
            "interpret_wording": interpret_wording,
            "understand": understand_step,
            "understand_model": understand_model,
            "arabic_input": arabic_input,
            "arabic_answers": arabic_answers,
            "max_table_rows": max_rows,
        },
        "powerbi": {
            "dataset_id": dataset_id, "workspace_id": workspace_id,
            "username": username, "report_id": report_id, "page_id": page_id,
            "timeout_seconds": powerbi_timeout,
        },
        "foundry": {"endpoint": foundry_endpoint, "model": foundry_model},
        "interface": {
            "starter_questions": starters.splitlines(),
            "chat_height": chat_height,
            "show_query_details": show_details,
            "create_charts": create_charts,
        },
        "voice": {"autosend": voice_autosend, "model": voice_model,
                  "language": voice_language},
        "documents": {
            "folder": doc_folder, "recursive": doc_recursive,
            "ollama_url": doc_url, "embedding_model": doc_embedding,
            "answer_model": doc_answer, "answer_timeout": doc_timeout,
            "chunk_chars": doc_chunk, "overlap_chars": doc_overlap,
            "top_k": doc_top_k, "min_score": doc_min_score,
            "show_excerpts": doc_excerpts,
            "read_aloud": doc_read_aloud,
            "answer_temperature": doc_temperature,
            "answer_num_ctx": doc_num_ctx,
            "answer_keep_alive": doc_keep_alive,
            "system_prompt": doc_prompt,
            "not_found_text": doc_not_found,
            "candidates": doc_candidates,
            "keyword_search": doc_keyword,
            "fusion_k": doc_fusion_k,
            "history_exchanges": doc_history,
            "followup_words": doc_followup,
            "embed_batch": doc_batch,
            "embed_timeout": doc_embed_timeout,
            "auto_index": doc_auto_index,
            "min_page_chars": doc_min_page,
            "header_share": doc_header_share,
            "example_questions": doc_examples.splitlines(),
            "show_downloads": doc_downloads,
            "read_aloud_rate": doc_rate,
        },
        "dbchat": dbchat,
        "images": images,
        "actions": actions,
    }
    clean, errors = app_settings.validate(edited)
    if action_secrets.get("teams_webhook_url"):
        from src.actions.executors import webhook_url_problem

        problem = webhook_url_problem(action_secrets["teams_webhook_url"])
        if problem:
            errors.append("Actions: " + problem)
    key_changes = bool(planner_key or planner_remove or verifier_key or verifier_remove
                       or action_secrets)
    changed = clean != saved or key_changes

    st.divider()
    if app_settings.uses_cloud(clean):
        st.warning(
            "A cloud model is selected: questions and the data model's names "
            "will be sent to that provider, and each question is billed.",
            icon=":material/cloud:")
    if not app_settings.is_default(clean):
        st.info(
            "These settings differ from the measured defaults, so the "
            "accuracy figures in docs/EVALUATION.md no longer describe the app.",
            icon=":material/science:")
    for error in errors:
        st.error(error, icon=":material/error:")

    save_col, discard_col, reset_col, _ = st.columns([1, 1, 1.3, 2])
    did_save = False
    with save_col:
        if st.button("Save settings", key=_key("save"), type="primary",
                     disabled=bool(errors) or not changed,
                     icon=":material/save:", width="stretch"):
            app_settings.save(clean)
            if planner_remove:
                app_settings.save_secret("planner_api_key", "")
            elif planner_key:
                app_settings.save_secret("planner_api_key", planner_key)
            if verifier_remove:
                app_settings.save_secret("verifier_api_key", "")
            elif verifier_key:
                app_settings.save_secret("verifier_api_key", verifier_key)
            for name, value in action_secrets.items():
                app_settings.save_secret(name, value)
            _clear_widget_state()
            st.session_state.admin_notice = (
                "Settings saved. They apply to the next question.")
            did_save = True
    with discard_col:
        if st.button("Discard changes", key=_key("discard"), disabled=not changed,
                     width="stretch"):
            _clear_widget_state()
            st.rerun()
    with reset_col:
        if st.button("Reset all to defaults", key=_key("reset"),
                     disabled=app_settings.is_default(saved),
                     icon=":material/restart_alt:", width="stretch"):
            app_settings.reset()
            _clear_widget_state()
            st.session_state.admin_notice = (
                "All settings are back to the measured defaults. Saved API "
                "keys were kept.")
            did_save = True
    if changed and not errors:
        st.caption("You have unsaved changes.")
    return did_save
