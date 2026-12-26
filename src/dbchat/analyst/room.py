"""The Discussion Room: the analyst team as a group chat.

The page (``src/discussion_page.py``) shows the team's work as messages
between the agents, and the user can call on any agent to give its opinion
on the investigation so far or to suggest an action.

    transcript(events)          team events -> chat messages, as they come
    opinion(agent, context)     one agent's view: {"text", "action"}

An opinion comes from the analyst model when there is one (JSON reply,
every number checked against the findings by the critic); without a model,
or when it fails, the agent answers from rules over the findings.

An action is ``{"label", "question", "target"}``: ``target`` "team" asks the
analyst team ``question``, "sql" asks the SQL agent, and None is advice for
the business with nothing to run.
"""

import re

from src.dbchat.analyst import agents, critic, report, semantic
from src.dbchat.analyst.periods import Period

# The agents with a button, in the order of the side panel: the analysis in the
# order the team works, then the business view, then the final word.
AGENTS = {
    "Planner": {
        "group": "analysis",
        "icon": ":material/route:",
        "role": "reads the question and decides the metric, the periods and the comparison",
        "ask": "Is the framing right?",
        "focus": "Say whether the question was framed well (metric, periods, comparison). "
                 "Suggest one different angle worth analysing: another metric, another "
                 "period or another comparison."},
    "Investigator": {
        "group": "analysis",
        "icon": ":material/query_stats:",
        "role": "runs the queries: totals, the split of the change, every segment",
        "ask": "What should we dig into?",
        "focus": "Point at the one finding most worth digging into and suggest the "
                 "drill-down that would show more (a segment by another dimension)."},
    "Lead analyst": {
        "group": "analysis",
        "icon": ":material/psychology:",
        "role": "ranks the findings and names the most likely root cause",
        "ask": "What is the root cause?",
        "focus": "Give your verdict on the most likely root cause and how sure you are, "
                 "then suggest the next step for the business."},
    "SQL agent": {
        "group": "analysis",
        "icon": ":material/database:",
        "role": "checks a detail on the raw tables with its own SQL",
        "ask": "What should we check in the raw data?",
        "focus": "Suggest one concrete check on the raw tables (orders, order items, "
                 "customers, products, marketing spend) that would confirm or rule out "
                 "the main explanation. Write the check as a plain-English question."},
    "Writer": {
        "group": "analysis",
        "icon": ":material/edit_note:",
        "role": "explains the findings in plain words",
        "ask": "How do we tell the managers?",
        "focus": "Give the two-sentence version for a busy manager, then suggest a "
                 "practical business action that follows from the findings."},
    "Critic": {
        "group": "analysis",
        "icon": ":material/fact_check:",
        "role": "checks every number and challenges the conclusion",
        "ask": "What could be wrong?",
        "focus": "Challenge the conclusion: weak evidence, another explanation, "
                 "seasonality, a missing comparison. Suggest the one check that would "
                 "settle it."},
    "Clients": {
        "group": "business",
        "icon": ":material/support_agent:",
        "role": "speaks for the shop's clients: how the findings look from their side",
        "ask": "What would our clients say?",
        "focus": "Speak as the voice of the shop's clients: start with \"As your "
                 "clients,\" and say \"we\". Using the findings, say what probably frustrated "
                 "us or pushed us away (payment, delivery, prices, stock, the app or website, "
                 "support, a better offer elsewhere). Then name one concrete new service or "
                 "change to a service that would keep us, tied to the main finding, for "
                 "example: a second way to pay, a price promise, alerts when items are back in "
                 "stock, faster delivery in one country, a loyalty discount, live chat "
                 "support. Your action is that service, written as advice for the shop "
                 "(\"question\": null), never a request for more analysis and never a vague "
                 "goal such as \"improve the customer experience\".",
        # The action is always advice for the business, never a question to run.
        "advice_only": True,
        "evidence": ["customer_requests", "nps_comments", "review_comments", "tickets",
                     "late_deliveries", "payment_failures", "nps", "ratings", "competitors"]},
    "Compliance": {
        "group": "business",
        "icon": ":material/verified_user:",
        "role": "checks the findings and the suggested actions for compliance risks",
        "ask": "Is this allowed?",
        "focus": "Review the findings and the actions the other agents suggested for "
                 "compliance risks: customers' personal data (names, emails) and privacy "
                 "rules such as GDPR for EU customers, marketing sent without consent, privacy "
                 "requests answered after the 30-day deadline, refunds later than the 14 days "
                 "EU consumer law allows, personal data shared without a data processing "
                 "agreement, letters from authorities, fair pricing (no unjustified price "
                 "differences between countries or customer groups), and presenting "
                 "estimates as facts in reports. Base what you say on the findings and the "
                 "business log. Say what is fine and what needs care, and suggest one "
                 "safeguard or remedy.",
        "evidence": ["marketing_consent", "marketing_reactions", "privacy_requests",
                     "privacy_overdue", "late_refunds", "consent", "business_log"]},
    "Liquidity": {
        "group": "business",
        "icon": ":material/account_balance:",
        "role": "watches the company's cash: the balance, the credit line, money held back or "
                "owed, and supplier payment terms",
        "ask": "Can we afford it?",
        "focus": "Say what the findings mean for cash: how much cash there is and where it went "
                 "(the company cash flows and position, supplier payment terms, refunds owed, "
                 "money a payment provider holds back, one-off payments such as dividends or "
                 "projects in the business log). Say whether the credit line is at risk and how "
                 "the actions the other agents suggested would affect cash. Suggest one action "
                 "to protect liquidity, and name its trade-off. Your action is that advice "
                 "(\"question\": null), never a request for more analysis.",
        "evidence": ["cash_position", "cash_flows", "upcoming_payments", "supplier_terms",
                     "supplier_late", "late_refunds", "business_log"],
        "advice_only": True},
    "Conclusion": {
        "group": "final",
        "icon": ":material/gavel:",
        "role": "has the final word: weighs the findings and what every agent said",
        "ask": "What is the final word?",
        "focus": "Close the discussion. Weigh the findings and what the other agents said "
                 "(including any doubts and compliance concerns), then state: the conclusion "
                 "(the most likely root cause), how sure the team is, and the one action to "
                 "take next. Mention the agents you agree or disagree with by name."}
}
GROUPS = {"analysis": "The analysis", "business": "Business view",
          "final": "Final word"}
ICONS = {name: spec["icon"] for name, spec in AGENTS.items()}
ICONS["Translator"] = ":material/translate:"
ICONS["Team"] = ":material/groups:"

# What an agent says when it takes over from another, so the work reads as
# a conversation.
HANDOFFS = {
    ("Translator", "Planner"): "Thanks, Translator.",
    ("Planner", "Investigator"): "Thanks, Planner. I'll run the numbers.",
    ("Investigator", "Lead analyst"): "Thanks, Investigator. Let me rank what you found.",
    ("Lead analyst", "Investigator"): "On it.",
    ("Lead analyst", "SQL agent"): "Checking that on the raw tables.",
    ("SQL agent", "Lead analyst"): "Thanks, SQL agent.",
    ("SQL agent", "Writer"): "I have everything I need.",
    ("Investigator", "Writer"): "Thanks, everyone. I'll write it up.",
    ("Lead analyst", "Writer"): "Thanks, Lead analyst. I'll write it up.",
    ("Writer", "Critic"): "Writer, I checked your draft.",
}

MAX_TEXT = 900
MAX_QUESTION = 220
HISTORY = 10
HISTORY_CONCLUSION = 30
DRIVERS = ("driver", "drill", "segment", "sql", "seasonality", "unusual", "metric")


# ------------------------------------------------------------ transcript

def new_message(agent, text="", kind="work"):
    return {"role": "agent", "agent": agent, "lines": [text] if text else [], "kind": kind,
            "queries": [], "charts": [], "action": None, "markdown": ""}


def add_event(messages, event):
    """Fold one team event into ``messages`` (a list of chat messages).
    Returns the message that changed, or None."""

    kind = event["type"]
    if kind == "agent":
        name = event["agent"]
        last = messages[-1] if messages else None
        if last and last.get("role") == "agent" and last["agent"] == name \
                and last["kind"] == "work":
            last["lines"].append(event["text"])
            return last
        before = last["agent"] if last and last.get("role") == "agent" else None
        greeting = HANDOFFS.get((before, name), "")
        message = new_message(name)
        message["lines"].append(f"{greeting} {event['text']}".strip() if greeting
                                else event["text"])
        messages.append(message)
        return message
    if kind == "query":
        for message in reversed(messages):
            if message.get("role") == "agent":
                message["queries"].append(event)
                return message
        return None
    if kind == "done":
        answer = event["answer"]
        writer = next((m for m in reversed(messages)
                       if m.get("role") == "agent" and m["agent"] == "Writer"), None)
        if writer is None:
            writer = new_message("Writer")
            messages.append(writer)
        writer["kind"] = "answer"
        writer["markdown"] = answer["markdown"]
        writer["charts"] = answer.get("charts") or []
        writer["next_questions"] = answer.get("next_questions") or []
        return writer
    if kind == "error":
        message = new_message("Team", event["message"], kind="error")
        messages.append(message)
        return message
    return None


def transcript(events):
    messages = []
    for event in events:
        add_event(messages, event)
    return messages


def message_text(message):
    """A message as plain text, for the model's view of the chat."""

    if message.get("role") == "user":
        return f"User: {message['content']}"
    body = message.get("markdown") or " ".join(message.get("lines") or [])
    action = message.get("action")
    if action:
        body += f" (suggested: {action['label']})"
    return f"{message['agent']}: {body}"


# ------------------------------------------------------------ context

def context(question, answer, messages, model):
    """What every agent knows: the question, the plan, the findings, the chat."""

    return {"question": question or "", "answer": answer or None,
            "messages": list(messages or []), "model": model}


def _findings(ctx):
    return (ctx["answer"] or {}).get("findings") or []


def facts(ctx):
    out = []
    for finding in _findings(ctx):
        out.append(finding["summary"])
        out.extend(finding.get("facts") or [])
    return out


def _drivers(ctx):
    return sorted([f for f in _findings(ctx) if f["kind"] in DRIVERS and not f.get("spread")],
                  key=lambda f: -f["strength"])


def _plan(ctx):
    return (ctx["answer"] or {}).get("plan") or {}


def _period(ctx, key="current"):
    period = Period.from_dict(_plan(ctx).get(key))
    return period.text() if period else ""


def _metric_label(ctx):
    metric = _plan(ctx).get("metric")
    if not metric:
        return "revenue"
    return semantic.label(ctx["model"], metric).lower()


def findings_text(ctx):
    lines = []
    for finding in sorted(_findings(ctx), key=lambda f: -f["strength"]):
        lines.append(f"{finding['id']} [{finding['kind']}] {finding['title']} "
                     f"(strength {finding['strength']:.2f})")
        lines.extend(f"  - {fact}" for fact in (finding.get("facts") or [finding["summary"]])[:6])
    return "\n".join(lines)


# ------------------------------------------------------------ opinions

OPINION = """You are the {agent} in a team of data analysts investigating an online
shop's database. Your job: you {role}.
The user asked you for your opinion. {focus}

Rules:
- Speak as yourself, in the first person, to the user and the team. You may
  agree or disagree with another agent by name.
- 2 to 4 short sentences. Plain business language, no SQL, no markdown headings.
- Use only numbers that appear in the findings, written as they are there.
  If there are no findings yet, use no numbers.
- Suggest at most one action. If the team or the SQL agent can answer it from
  the data, write it as a question for them ("question"); otherwise it is
  advice for the business and "question" is null.

Reply with one JSON object only:
{{"message": "...", "action": {{"label": "short action", "question": "... or null",
"target": "team|sql|null"}}}}
Use "action": null when you have nothing to suggest."""


def instructions(agent, prompts=None):
    """The agent's instructions: the administrator's prompt from Admin ->
    DBChat (``settings["dbchat"]["agent_prompts"]``), else the built-in one."""

    custom = ((prompts or {}).get(agent) or "").strip()
    return custom or AGENTS[agent]["focus"]


def _prompt(agent, ctx, request="", prompts=None):
    spec = AGENTS[agent]
    system = OPINION.format(agent=agent, role=spec["role"], focus=instructions(agent, prompts))
    parts = []
    if ctx["question"]:
        parts.append(f"The question: {ctx['question']}")
        plan = _plan(ctx)
        if plan:
            period = _period(ctx)
            baseline = _period(ctx, "baseline")
            parts.append(f"The plan: {plan.get('intent', '').replace('_', ' ')} of "
                         f"{_metric_label(ctx)}"
                         + (f", {period}" if period else "")
                         + (f" vs {baseline}" if baseline else ""))
    else:
        parts.append("No question has been asked yet.")
    name, lead = topic(ctx["question"])
    sources = spec.get("evidence") or []
    if agent == "Conclusion" and lead:
        sources = AGENTS[lead]["evidence"]
    evidence = [f for name_ in sources for f in _findings(ctx) if f.get("signal") == name_]
    if lead and agent in (lead, "Conclusion"):
        parts.append(f"This is {TOPIC_WORDS[name]}: answer it from the evidence below"
                     + ("" if agent == lead else f" and what {lead} said")
                     + "; the sales findings are only context.")
    if agent == "Conclusion" and lead:
        final = (_cash_final(ctx) if name == "cash" else _customer_final(ctx)) or {}
        if final.get("text"):
            parts.append("The checked facts that answer the question (build your final word "
                         "on them):\n" + final["text"].replace("Final word: ", "", 1))
    if evidence:
        parts.append("The evidence most relevant to you:\n" + "\n".join(
            f"- {fact}" for f in evidence for fact in (f.get("facts") or [f["summary"]])[:4]))
    text = findings_text(ctx)
    parts.append("Findings:\n" + text if text else "No findings yet.")
    # The conclusion weighs the whole discussion; the others its last turns.
    tail = HISTORY_CONCLUSION if agent == "Conclusion" else HISTORY
    chat = [message_text(m) for m in ctx["messages"][-tail:]]
    if chat:
        parts.append("The chat so far:\n" + "\n".join(chat))
    if agent == "Conclusion":
        heard = spoke(ctx)
        parts.append("Agents who have spoken: " + (", ".join(heard) if heard else "none")
                     + ". Mention only these agents by name; never mention or speak for an "
                       "agent who has not spoken.")
    if request:
        parts.append(f"The user asks you directly: {request}\nAnswer that, as the {agent}.")
    else:
        parts.append(f"Now give your opinion as the {agent}.")
    return [{"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(parts)}]


def _clean_action(raw, agent):
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") or "").strip()
    question = raw.get("question")
    question = str(question).strip() if question not in (None, "", "null") else ""
    target = raw.get("target")
    if question:
        target = target if target in ("team", "sql") else ("sql" if agent == "SQL agent"
                                                           else "team")
    else:
        target = None
    if not label and not question:
        return None
    return {"label": (label or question)[:MAX_QUESTION],
            "question": question[:MAX_QUESTION] or None, "target": target}


def _checked(text, known):
    """The sentences of ``text`` whose numbers the findings support, and how
    many were removed."""

    kept, removed = [], 0
    for sentence in critic.SENTENCE.split(text or ""):
        if critic.unsupported(sentence, known):
            removed += 1
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), removed


def spoke(ctx):
    """The agents with a message in the chat, in the side panel's order."""

    names = {m["agent"] for m in ctx["messages"] if m.get("role") == "agent"}
    return [a for a in list(AGENTS) + ["Translator"] if a in names]


PLAIN_WORDS = {"Clients", "Compliance", "Conclusion"}


def _mentions(sentence, agent):
    """Whether ``sentence`` names ``agent``: "the Critic", "Compliance concerns
    are valid", "the critic's view". Plain words are not names: "the clients",
    "Clients in Germany", "compliance"."""

    text = sentence.strip()
    for match in re.finditer(rf"\b{re.escape(agent)}\b", text):
        if match.start() > 0:
            return True                     # capitalised inside a sentence: the agent
        if agent not in PLAIN_WORDS or not re.match(
                rf"{re.escape(agent)} (?:in|of|who|from|are|were|will|have|had)\b", text):
            return True
    # "the critic said": a role in lower case; "the clients" are just clients.
    return agent not in PLAIN_WORDS and bool(
        re.search(rf"\bthe {re.escape(agent.lower())}\b", text, re.IGNORECASE))


def only_spoken(text, ctx, agent="Conclusion"):
    """Remove the sentences that name an agent who has not spoken.
    Returns ``(text, removed_count)``."""

    silent = [a for a in AGENTS if a != agent and a not in spoke(ctx)]
    kept, removed = [], 0
    for sentence in critic.SENTENCE.split(text or ""):
        if any(_mentions(sentence, other) for other in silent):
            removed += 1
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), removed


def opinion(agent, ctx, chat=None, request="", prompts=None):
    """``{"text", "action", "source", "removed", "unheard", "note"}``: the
    agent's view. ``removed``: sentences with unsupported numbers taken out;
    ``unheard``: sentences naming an agent who has not spoken (Conclusion).
    ``request``: what the user asked this agent directly (may be empty).
    ``prompts``: {agent: instructions} set by the administrator.
    ``source`` is "model" or "rules"."""

    if agent not in AGENTS:
        raise ValueError(f"Unknown agent: {agent}")
    note = ""
    if chat is not None:
        try:
            data = agents.call_json(chat, _prompt(agent, ctx, request, prompts))
        except agents.AgentError as exc:
            note = f"The model failed ({exc}); answered from the findings."
        else:
            text = re.sub(r"\s+", " ", str(data.get("message") or "")).strip()[:MAX_TEXT]
            text, removed = _checked(text, facts(ctx))
            unheard = 0
            if agent == "Conclusion":
                text, unheard = only_spoken(text, ctx)
            action = _clean_action(data.get("action"), agent)
            if action and AGENTS[agent].get("advice_only"):
                action = dict(action, question=None, target=None) if action["label"] else None
            if action and action["question"] and critic.unsupported(action["question"],
                                                                     facts(ctx)):
                action = None
            if text:
                return {"text": text, "action": action, "source": "model",
                        "removed": removed, "unheard": unheard, "note": ""}
            note = ("The model's reply spoke for agents who have not spoken; "
                    if unheard and not removed else
                    "The model's reply used numbers the findings do not support; ") \
                + "answered from the findings."
    out = RULES[agent](ctx)
    out.update(source="rules", removed=0, unheard=0, note=note)
    return out


# ------------------------------------------------------------ rules

def _ask(label, question, target="team"):
    return {"label": label, "question": question, "target": target}


def _other_dimension(ctx, used):
    for dim in semantic.drivers(ctx["model"]):
        if dim != used:
            return dim
    return None


def _planner(ctx):
    if not ctx["answer"]:
        return {"text": "Ask me about a change in the business and I will pick the metric, "
                        "the periods and what to compare them with. \"Why\" questions work "
                        "best, for example a drop in revenue or in orders.",
                "action": _ask("Start with the recent drop",
                               "Why was there a sudden drop in transactions recently?")}
    plan = _plan(ctx)
    metric = plan.get("metric") or "revenue"
    other = "orders" if metric != "orders" else "revenue"
    other_label = semantic.label(ctx["model"], other).lower() \
        if other in semantic.metric_names(ctx["model"]) else other
    period, baseline = _period(ctx), _period(ctx, "baseline")
    framed = f"We looked at {_metric_label(ctx)}" + (f" for {period}" if period else "") \
        + (f" against {baseline}" if baseline else "") + "."
    when = f" in {period}" if period else " recently"
    return {"text": f"{framed} To be sure this is not the story of one metric only, I would "
                    f"look at {other_label} over the same periods.",
            "action": _ask(f"Explain {other_label}{when}", f"Why did {other_label} change{when}?")}


def _investigator(ctx):
    drivers = [f for f in _drivers(ctx) if f.get("segment")]
    if not drivers:
        return {"text": "I have nothing to dig into yet. Once there is a question I measure "
                        "the totals, split the change into its parts and compare every segment.",
                "action": None}
    top = drivers[0]
    by = _other_dimension(ctx, top.get("dimension"))
    text = f"The strongest signal is {top['title']}: {top['summary']}"
    if not by:
        return {"text": text, "action": None}
    by_label = semantic.label(ctx["model"], by).lower()
    period = _period(ctx)
    return {"text": text + f" I would break {top['segment']} down by {by_label} to see where "
                           "inside it the change happened.",
            "action": _ask(f"Break {top['segment']} down by {by_label}",
                           f"Break down {_metric_label(ctx)} for {top['segment']} by {by_label}"
                           + (f" in {period}" if period else ""))}


def _lead(ctx):
    drivers = _drivers(ctx)
    if not drivers:
        return {"text": "No verdict yet: I rank the findings once the investigator has run "
                        "the numbers. Ask the team a question first.", "action": None}
    top = drivers[0]
    sure = "fairly sure" if top["strength"] >= 0.5 else "not yet sure"
    text = f"My read: the main cause is {top['title']}. {top['summary']} I am {sure} of it."
    if len(drivers) > 1:
        text += f" {drivers[1]['title']} comes second."
    segment = top.get("segment")
    action = (_ask(f"Follow {segment} over 12 months",
                   f"How has {_metric_label(ctx)} in {segment} developed over the last "
                   "12 months?") if segment else None)
    return {"text": text, "action": action}


def _sql(ctx):
    drivers = [f for f in _drivers(ctx) if f.get("segment")]
    if not drivers:
        return {"text": "Ask me anything that needs a plain lookup on the tables, for example "
                        "the top customers or the orders per status.",
                "action": _ask("Orders per status", "How many orders are there per status?",
                               "sql")}
    top = drivers[0]
    period = _period(ctx)
    question = (f"How many orders and how much revenue per week were there for "
                f"{top['segment']}" + (f" in {period}" if period else "") + "?")
    return {"text": f"The analysis points at {top['segment']}. I can check that on the raw "
                    "order rows, week by week, so we can see exactly when it started.",
            "action": _ask("Check it week by week", question, "sql")}


def _writer(ctx):
    answer = ctx["answer"] or {}
    markdown = answer.get("markdown") or ""
    if not markdown:
        return {"text": "Nothing to write up yet. Ask the team a question and I will explain "
                        "the findings in plain words.", "action": None}
    first = critic.SENTENCE.split(markdown.split("\n\n")[0].strip())[0]
    drivers = _drivers(ctx)
    text = f"For a manager, in one line: {first}"
    if drivers:
        text += f" The thing to act on is {drivers[0]['title']}."
    return {"text": text, "action": None}


def _critic(ctx):
    findings = _findings(ctx)
    if not findings:
        return {"text": "I check every number the writer uses against the query results, and "
                        "I will challenge the conclusion once there is one.", "action": None}
    doubts = []
    seasonal = [f for f in findings if f["kind"] == "seasonality"]
    if seasonal:
        doubts.append(seasonal[0]["summary"])
    weak = [f for f in _drivers(ctx) if f["strength"] < 0.3]
    if weak:
        doubts.append(f"{weak[0]['title']} is a weak signal; I would not act on it alone.")
    notes = [n for n in (ctx["answer"] or {}).get("notes") or [] if n]
    doubts.extend(notes[:1])
    if not doubts:
        doubts.append("The numbers check out, but one period against another can hide the "
                      "season.")
    period = _period(ctx)
    action = (_ask("Compare with last year",
                   f"Did {_metric_label(ctx)} change the same way a year before {period}?")
              if period else None)
    return {"text": " ".join(doubts), "action": action}


PERSONAL = re.compile(r"\b(email|e-mail|name|names|address|phone|customer list|"
                      r"individual customers?|which customers|top customers?)\b", re.I)
EU = ("Germany", "France", "Netherlands", "Spain", "Italy", "Belgium", "Austria", "Ireland",
      "Sweden", "Poland", "Denmark", "Finland", "Portugal")


def _compliance(ctx):
    suggested = [m["action"] for m in ctx["messages"]
                 if m.get("role") == "agent" and m.get("action")]
    if not ctx["answer"]:
        return {"text": "I check the findings and every suggested action for privacy, "
                        "consent, refund and fair-treatment risks. The analysis itself uses "
                        "totals only, no personal data.", "action": None}
    points, remedy = [], None
    # What the compliance records show (semantic model signals), most serious first.
    for name, why, fix in (
            ("marketing_consent", "Under GDPR marketing needs consent; this is a breach to "
                                  "report to the data protection officer.",
             "Stop sending to customers without consent and review the campaign list"),
            ("late_refunds", "EU consumer law requires refunds within 14 days.",
             "Clear the refund backlog first and tell the affected customers"),
            ("privacy_overdue", "GDPR gives 30 days to answer these requests.",
             "Add staff to the privacy request queue until it is within 30 days"),
    ):
        found = _signal(ctx, name)
        if found:
            points.append(f"{found['summary']} {why}")
            remedy = remedy or fix
    log = _signal(ctx, "business_log")
    for fact in (log or {}).get("facts") or []:
        if re.search(r"\((privacy|compliance)\)", fact):
            points.append(fact.split(". ")[0].replace("Business log, ", "The business log has ")
                          + ".")
            remedy = remedy or "Sign a data processing agreement or stop the data sharing"
    personal = [a for a in suggested if PERSONAL.search(
        f"{a.get('label', '')} {a.get('question') or ''}")]
    if personal:
        points.append(f"The suggestion \"{personal[-1]['label']}\" would look at individual "
                      "customers: keep it to aggregates, or limit who sees names and emails.")
    consent = _signal(ctx, "consent")
    if consent and len(points) < 3:
        points.append(consent["summary"] + " A campaign may only reach the customers who "
                      "opted in.")
    text = " ".join(facts(ctx))
    if not points:
        eu = [c for c in EU if c in text]
        if eu:
            points.append(f"Customers in {eu[0]} are covered by GDPR: any follow-up campaign "
                          "needs their marketing consent.")
        points.append("The analysis uses totals only and no personal data, so nothing here "
                      "needs care.")
    return {"text": " ".join(points[:4]),
            "action": {"label": remedy or "Report only aggregated figures, no customer-level "
                                          "data", "question": None, "target": None}}


SERVICE_IDEAS = {
    "payment_method": ("Paying with {s} let many of us down: orders failed or were cancelled.",
                       "Fix {s} payments, offer another way to pay at checkout, and tell the "
                       "clients whose orders failed."),
    "channel": ("The {s} let us down, so many of us gave up.",
                "Make the {s} reliable, with a clear status message and support when it fails."),
    "country": ("In {s} we may have found a better offer elsewhere.",
                "Give clients in {s} a reason to stay: faster local delivery, a loyalty offer "
                "or support in their language."),
    "category": ("We buy less {s} than before: prices, stock or the range no longer suit us.",
                 "Review {s} prices and stock, and tell us when items are back."),
    "acquisition_channel": ("Fewer of us find the shop through {s}.",
                            "Win back clients from {s} with a welcome offer or a newsletter."),
    "customer_type": ("{s} clients are ordering less.",
                      "Ask {s} clients what changed, and reward the ones who come back."),
    "segment": ("{s} clients are ordering less.",
                "Offer {s} clients a service that fits them, such as a dedicated contact."),
}


def _signal(ctx, name):
    """The finding of one service signal (semantic model "signals"), or None."""

    return next((f for f in _findings(ctx) if f.get("signal") == name), None)


def _clients(ctx):
    drivers = [f for f in _drivers(ctx) if f.get("segment")]
    if ctx["answer"] and topic(ctx["question"])[0] == "customers":
        issues, needs, words = _customer_view(ctx)
        if issues:
            return {"text": "Speaking for the clients: what bothers us most is "
                            + _names(issues) + "." + (f" In our words: {words}" if words else "")
                            + (" What we ask for and need: " if asked_any(ctx) else " What we need: ")
                    + "; ".join(needs[:4]) + ".",
                    "action": {"label": needs[0][0].upper() + needs[0][1:], "question": None,
                               "target": None}}
    if not drivers:
        return {"text": "We are the shop's clients. Ask the team about a drop in sales or "
                        "orders, and we will tell you how it looks from our side and which "
                        "service would keep us.", "action": None}
    top = drivers[0]
    feeling, idea = SERVICE_IDEAS.get(top.get("dimension"), (
        "Something about {s} pushed us away.",
        "Ask clients in {s} what went wrong and fix the service they name."))
    heard = ""
    for name in ("nps_comments", "review_comments"):
        quotes = _signal(ctx, name)
        if quotes:
            heard = " This is what we tell you: " + quotes["summary"].split(": ", 1)[-1]
            break
    return {"text": f"Speaking for the clients: {feeling.format(s=top['segment'])}{heard} "
                    f"What would bring us back: {idea.format(s=top['segment'])[0].lower()}"
                    f"{idea.format(s=top['segment'])[1:]}",
            "action": {"label": idea.format(s=top["segment"]), "question": None,
                       "target": None}}


FINANCE_FIRST = ("Dividend", "PayPal holds", "shortens payment terms", "Warehouse",
                 "paid in advance", "Accounts payable")


def _liquidity(ctx):
    if not ctx["answer"]:
        return {"text": "I watch the cash: the balance, the credit line, money a payment "
                        "provider holds back, refunds we owe and supplier terms. Ask the team a "
                        "question and I will say what it means for cash.", "action": None}
    position = _signal(ctx, "cash_position")
    flows = _signal(ctx, "cash_flows")
    terms = _signal(ctx, "supplier_terms")
    late = _signal(ctx, "supplier_late")
    refunds = _signal(ctx, "late_refunds")
    log = _signal(ctx, "business_log")
    finance = [f for f in (log or {}).get("facts") or [] if "(finance)" in f
               and any(word in f for word in FINANCE_FIRST)]
    finance.sort(key=lambda f: next(i for i, w in enumerate(FINANCE_FIRST) if w in f))
    position_text = " ".join((position or {}).get("facts") or [])
    drawn = "credit line drawn" in position_text
    reserve = "PayPal reserve" in position_text
    if not (position or terms or late or finance):
        return {"text": "Nothing in the cash data moved with this change; liquidity is not the "
                        "issue here.", "action": None}
    points = ["Cash is under pressure." if drawn or reserve else "Cash moved, but it is not a "
              "worry yet."]
    if position:
        points.extend(f for f in position["facts"] if "lowest cash" in f
                      or "credit line drawn" in f or "PayPal reserve" in f)
    points.extend(f.split(". ")[0].replace("Business log, ", "The business log has ") + "."
                  for f in finance[:1])
    if flows:
        points.extend([f for f in flows["facts"] if "credit line" not in f][:2])
    if terms:
        points.append(terms["summary"])
    due = _signal(ctx, "upcoming_payments")
    if due:
        points.append(due["summary"])
    if late:
        points.append(late["summary"])
    if refunds:
        points.append(refunds["summary"] + " That money is still owed to customers.")
    if reserve:
        remedy = ("Ask PayPal to release the reserve now that the failures are fixed; the "
                  "trade-off is a few weeks of tighter checks on our payouts")
    elif terms:
        remedy = ("Agree an on-time payment plan with the supplier to win back longer terms; "
                  "the trade-off is less flexibility on payment dates")
    elif drawn:
        remedy = ("Hold back non-urgent spending until the credit line is repaid; the "
                  "trade-off is slower investment")
    else:
        remedy = "Keep a cash buffer of at least two months of costs"
    return {"text": " ".join(points[:8]),
            "action": {"label": remedy, "question": None, "target": None}}


def _conclusion(ctx):
    drivers = _drivers(ctx)
    if not ctx["answer"]:
        return {"text": "There is nothing to conclude yet. Ask the team a question, hear the "
                        "agents out, then call on me for the final word.", "action": None}
    name = topic(ctx["question"])[0]
    final = (_cash_final(ctx) if name == "cash" else
             _customer_final(ctx) if name == "customers" else None)
    if final:
        return final
    if not drivers:
        found = _findings(ctx)
        if not found:
            return {"text": "Final word: the team found no data that answers this question. "
                            "Ask again with a measure and a period, for example \"revenue by "
                            "month in 2026\".", "action": None}
        return {"text": f"Final word: {found[0]['summary']} There is no change to explain "
                        "here, so that is the answer.", "action": None}
    top = drivers[0]
    sure = "fairly sure" if top["strength"] >= 0.5 else "not yet sure"
    said = [m for m in ctx["messages"] if m.get("role") == "agent" and m["kind"] == "opinion"]
    heard = sorted({m["agent"] for m in said})
    parts = [f"Final word: the most likely root cause is {top['title']}. {top['summary']}",
             f"The team is {sure} of it."]
    if heard:
        parts.append("I weighed what " + ", ".join(heard) + " said.")
    concerns = [m for m in said if m["agent"] in ("Critic", "Compliance")]
    if concerns:
        parts.append(f"The {concerns[-1]['agent'].lower()}'s concerns stand and should be "
                     "addressed before acting.")
    actions = [m["action"] for m in said if m.get("action")]
    action = actions[-1] if actions else (
        _ask(f"Follow {top['segment']} over 12 months",
             f"How has {_metric_label(ctx)} in {top['segment']} developed over the last "
             "12 months?") if top.get("segment") else None)
    return {"text": " ".join(parts), "action": action}


# ------------------------------------------------------------ topic

# What a question is about, and the agent who owns that topic: that agent
# speaks first and the Conclusion answers from its evidence.
TOPICS = (
    ("cash", "Liquidity", re.compile(
        r"\b(cash|liquidity|credit line|overdraft|afford|cash ?flow|working capital|"
        r"run(?:ning)? (?:short|low|out)|pay (?:our |the )?suppliers|payment terms)\b",
        re.IGNORECASE)),
    ("customers", "Clients", re.compile(
        r"\b(unhappy|complain\w*|complaints?|dissatisf\w*|satisf\w*|needs?|wants?|"
        r"leav(?:e|es|ing)|churn\w*|stop(?:ped)? buying|loyal\w*|experience|nps|"
        r"reviews?|feedback|frustrat\w*)\b", re.IGNORECASE)),
)
TOPIC_WORDS = {"cash": "a question about cash", "customers": "a question about what "
               "customers think and need"}


def topic(question):
    """``(name, agent)`` of the question's topic, or ``(None, None)``."""

    for name, agent, pattern in TOPICS:
        if pattern.search(question or ""):
            return name, agent
    return None, None


def _spec(ctx, name):
    for spec in (ctx.get("model") or {}).get("signals") or semantic.SIGNALS:
        if spec["name"] == name:
            return spec
    return {"name": name}


def _moves(ctx, name, direction="up"):
    """The rows of a signal with their value before: ``[(segment, now,
    before)]``, the biggest move in ``direction`` first."""

    finding = _signal(ctx, name)
    if not finding:
        return []
    before = {r.get("segment"): r.get("value") for r in finding.get("before") or []}
    rows = [(r.get("segment"), r.get("value"), before.get(r.get("segment")))
            for r in finding.get("rows") or [] if r.get("value") is not None]
    sign = 1 if direction == "up" else -1
    return sorted(rows, key=lambda r: -sign * (r[1] - (r[2] or 0)))


def _shown(ctx, name, value):
    return report.signal_value(_spec(ctx, name), value)


def _label(segment):
    text = str(segment).replace("_", " ")
    return {"paypal": "PayPal", "mobile app": "the mobile app"}.get(text, text)


# Customer complaints: (signal, how to say it, what customers need).
NEEDS = {
    "delivery": "deliveries that arrive on time, or an early warning when a parcel is late",
    "payment": "a checkout that works: fix PayPal and offer a second way to pay",
    "price": "fair prices: match the cheaper competitors on the items they undercut",
    "service": "faster answers from customer service",
}


def _customer_view(ctx):
    """``(issues, needs, words)``: what customers are unhappy about, what they
    need, and their own words, from the service data."""

    issues, needs = [], []

    def need(kind):
        if NEEDS[kind] not in needs:
            needs.append(NEEDS[kind])

    for seg, now, before in _moves(ctx, "late_deliveries")[:1]:
        if before is None or now > before:
            issues.append(f"late deliveries in {_label(seg)} ({_shown(ctx, 'late_deliveries', now)}"
                          + (f", was {_shown(ctx, 'late_deliveries', before)})"
                             if before is not None else ")"))
            need("delivery")
    for seg, now, before in _moves(ctx, "payment_failures")[:1]:
        if before is None or now > before:
            issues.append(f"failed payments with {_label(seg)} "
                          f"({_shown(ctx, 'payment_failures', now)}"
                          + (f", was {_shown(ctx, 'payment_failures', before)})"
                             if before is not None else ")"))
            need("payment")
    for seg, now, before in _moves(ctx, "tickets")[:2]:
        if now > (before or 0) and "price" in str(seg).lower():
            issues.append(f"prices ({now:,.0f} tickets about {_label(seg)}"
                          + (f", was {before:,.0f})" if before else ")"))
            need("price")
    if _signal(ctx, "competitors"):
        need("price")
    for seg, now, before in _moves(ctx, "support_quality")[:1]:
        if before and now > before * 1.2:
            issues.append(f"slower customer service ({now:.1f} hours to resolve, was "
                          f"{before:.1f})")
            need("service")
    # What customers ask for themselves comes first among the needs.
    asked = [(seg, now, before) for seg, now, before in _moves(ctx, "customer_requests")
             if now >= 8 and now > (before or 0) * 1.3][:3]
    if asked:
        words_of = {"delivery": "deliver", "payment": "pay", "price": "price",
                    "service": "service"}
        needs = [n for n in needs if not any(
            words_of[k] in str(seg) for seg, _, _ in asked
            for k, v in NEEDS.items() if v == n)]
        needs[:0] = [f"{_label(seg)} ({now:,.0f} requests" + (f", was {before:,.0f})"
                                                             if before else ", none before)")
                     for seg, now, before in asked]
    words = ""
    for name in ("nps_comments", "review_comments"):
        quotes = _signal(ctx, name)
        if quotes:
            words = quotes["summary"].split(": ", 1)[-1]
            break
    return issues, needs, words


def asked_any(ctx):
    return bool(_signal(ctx, "customer_requests"))


def _customer_final(ctx):
    issues, needs, words = _customer_view(ctx)
    if not issues:
        return None
    parts = ["Final word: customers are unhappy about " + _names(issues) + "."]
    for seg, now, before in _moves(ctx, "nps", "down")[:1]:
        if before is not None and now < before:
            parts.append(f"The NPS in {seg} fell to {_shown(ctx, 'nps', now)} from "
                         f"{_shown(ctx, 'nps', before)}.")
    if words:
        parts.append(f"In their words: {words}")
    parts.append(("What they ask for and need: " if asked_any(ctx) else "What they need: ")
                 + "; ".join(needs[:4]) + ".")
    return {"text": " ".join(parts),
            "action": {"label": needs[0][0].upper() + needs[0][1:], "question": None,
                       "target": None}}


def _cash_final(ctx):
    flows, position = _signal(ctx, "cash_flows"), _signal(ctx, "cash_position")
    if not flows:
        return None
    now, before = flows.get("rows") or [], flows.get("before") or []

    def total(rows, direction):
        return sum(r.get("value") or 0 for r in rows if r.get("direction") == direction)

    in_now, in_before = total(now, "in"), total(before, "in")
    out_now, out_before = total(now, "out"), total(before, "out")
    money = report.money
    net, net_before = in_now - out_now, in_before - out_before
    if net < 0:
        lead = (f"Final word: cash got tight because more money goes out than comes in: "
                f"{money(out_now)} went out and {money(in_now)} came in"
                + (f", after losing {money(-net_before)} the period before."
                   if net_before < 0 else "."))
    elif net_before < 0:
        lead = (f"Final word: this period's flows are positive ({money(net)} net), but the "
                f"period before lost {money(-net_before)}, and cash has not recovered.")
    else:
        lead = (f"Final word: cash flows are positive in both periods ({money(net)} net now); "
                "any squeeze comes from one-off payments.")
    parts = [lead]
    was = {r["segment"]: r["value"] for r in before}
    rises = sorted(((r["value"] - was.get(r["segment"], 0), r["segment"], r["value"])
                    for r in now if r.get("direction") == "out"), reverse=True)
    rises = [f"{seg} {money(value)} ("
             + (f"was {money(value - rise)})" if value - rise >= 1 else "none before)")
             for rise, seg, value in rises[:2] if rise >= 15000]
    if rises:
        parts.append("The biggest increases: " + ", ".join(rises) + ".")
    for seg, now_days, before_days in _moves(ctx, "supplier_terms", "down")[:1]:
        if before_days and now_days < before_days:
            parts.append(f"{seg} now gives us {now_days:.0f} days to pay instead of "
                         f"{before_days:.0f}, so its invoices come due sooner.")
    now_seg = {r["segment"]: r["value"] for r in now}
    drains = [f"{r['segment']} ({money(r['value'])})" for r in before
              if r.get("direction") == "out" and r["value"] >= 100000
              and now_seg.get(r["segment"], 0) < r["value"] / 2]
    if drains:
        parts.append("The period before had already drained cash: " + ", ".join(drains)
                     + ".")
    log = [f for f in (_signal(ctx, "business_log") or {}).get("facts") or []
           if "(finance)" in f and any(word in f for word in FINANCE_FIRST[:4])]
    log.sort(key=lambda f: next(i for i, w in enumerate(FINANCE_FIRST) if w in f))
    if log:
        parts.append("Decisions behind it: " + "; ".join(
            f.split(": ", 1)[-1].split(". ")[0].split(", from ")[0] for f in log[:3]) + ".")
    held = {r.get("segment"): r.get("value") for r in (position or {}).get("rows") or []}
    if held.get("highest credit line drawn"):
        parts.append(f"The credit line covers the gap: up to "
                     f"{money(held['highest credit line drawn'])} drawn.")
    if held.get("highest PayPal reserve held"):
        parts.append(f"PayPal holds back up to {money(held['highest PayPal reserve held'])} "
                     "of our payouts.")
    due = _signal(ctx, "upcoming_payments")
    if due:
        rows = sorted(due.get("rows") or [], key=lambda r: -r["value"])
        left = [money(held[k]) + w for k, w in (("cash at the end", " in cash"),
                                                  ("credit line left at the end",
                                                   " left on the credit line"))
                if held.get(k) is not None]
        parts.append(f"Next: {money(sum(r['value'] for r in rows))} of supplier invoices fall "
                     "due in the next 30 days"
                     + (f", {money(rows[0]['value'])} of it to {rows[0]['segment']}"
                        if rows else "")
                     + (f", against {' and '.join(left)}." if left else "."))
    said = [m for m in ctx["messages"] if m.get("role") == "agent"
            and m["agent"] == "Liquidity" and m.get("action")]
    action = said[-1]["action"] if said else _liquidity(ctx)["action"]
    return {"text": " ".join(parts), "action": action}


# ------------------------------------------------------------ moderation

# The business agents the Planner calls on after an answer, and what makes
# each one relevant: its own data among the findings, or a business log
# entry in its area.
CALLED_FOR = {
    "Clients": ({"customer_requests", "nps_comments", "review_comments", "tickets",
                 "support_quality",
                 "late_deliveries", "carriers", "payment_failures", "payment_errors", "nps",
                 "ratings", "competitors"}, ()),
    "Compliance": ({"marketing_consent", "marketing_reactions", "privacy_requests",
                    "privacy_overdue", "late_refunds", "consent"},
                   ("(privacy)", "(compliance)")),
    "Liquidity": ({"cash_position", "cash_flows", "supplier_terms", "supplier_late",
                   "upcoming_payments"},
                  ("(finance)",)),
}


def _names(agents):
    return agents[0] if len(agents) == 1 else ", ".join(agents[:-1]) + " and " + agents[-1]


def wrap_up(ctx):
    """``(planner_text, agents)``: once the team has answered, the Planner
    calls on the business agents with something to say, then the Conclusion,
    so that every question ends with a final word."""

    found = {f.get("signal") for f in _findings(ctx)}
    log = " ".join((_signal(ctx, "business_log") or {}).get("facts") or [])
    called = [agent for agent, (signals, areas) in CALLED_FOR.items()
              if found & signals or any(area in log for area in areas)]
    name, lead = topic(ctx["question"])
    if lead:
        rest = [agent for agent in called if agent != lead]
        text = (f"The analysis is done. This is {TOPIC_WORDS[name]}, so {lead} speaks first"
                + (f", then {_names(rest)}" if rest else "")
                + ". Then the Conclusion has the final word.")
        return text, [lead] + rest + ["Conclusion"]
    if called:
        text = (f"The analysis is done. {_names(called)}: what does this mean from your "
                "side? Then the Conclusion has the final word.")
    else:
        text = ("The analysis is done, and the clients, compliance and cash data show "
                "nothing for this question. Conclusion, the final word please.")
    return text, called + ["Conclusion"]


def rescue(problem):
    """The Planner's words when the analysis could not finish."""

    return (f"The analysis could not finish ({problem.rstrip('.')}). I am giving the "
            "question to the SQL agent instead.")


def give_up(problem):
    """The Planner's last word when no agent could answer."""

    return ("Neither the analysis nor the SQL agent could answer this: "
            f"{problem.rstrip('.')}. Ask again with a measure, a period and, if you like, a "
            "segment, for example \"revenue by country in Q3 2026\".")


RULES = {"Planner": _planner, "Investigator": _investigator, "Lead analyst": _lead,
         "SQL agent": _sql, "Writer": _writer, "Critic": _critic,
         "Compliance": _compliance, "Clients": _clients, "Liquidity": _liquidity,
         "Conclusion": _conclusion}
