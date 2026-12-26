"""Streamlit pieces for the analyst team's answers on the DBChat page."""

import streamlit as st

AGENT_ICONS = {
    "Translator": ":material/translate:",
    "Planner": ":material/route:",
    "Investigator": ":material/query_stats:",
    "Lead analyst": ":material/psychology:",
    "SQL agent": ":material/database:",
    "Writer": ":material/edit_note:",
    "Critic": ":material/fact_check:",
}


def _frame(table):
    import pandas as pd

    if not table or not table.get("columns"):
        return None
    return pd.DataFrame(table["rows"], columns=[str(c) for c in table["columns"]])


def render_steps(steps, key):
    """The agents' timeline, with the queries folded under it."""

    queries = [s for s in steps if s["type"] == "query"]
    for step in steps:
        if step["type"] == "agent":
            icon = AGENT_ICONS.get(step["agent"], ":material/smart_toy:")
            st.markdown(f"{icon} **{step['agent']}** · {step['text']}")
    if queries:
        total = sum(q["ms"] for q in queries) / 1000
        with st.popover(f"{len(queries)} queries ({total:.1f} s)", icon=":material/code:"):
            for number, query in enumerate(queries):
                status = "failed · " if query["error"] else ""
                st.caption(f"{number + 1}. {query['purpose']} · {status}{query['rows']} row(s) "
                           f"· {query['ms']} ms")
                st.code(query["sql"], language="sql", wrap_lines=True)
                if query["params"]:
                    st.caption("Parameters: " + ", ".join(f"{k} = {v}" for k, v in
                                                         query["params"].items()))
                if query["error"]:
                    st.error(query["error"])


def render_charts(charts, key):
    import pandas as pd

    for number, chart in enumerate(charts[:2]):
        st.caption(chart["title"])
        if chart["kind"] == "line":
            frame = pd.DataFrame(chart["series"], index=pd.to_datetime(chart["x"]))
            st.line_chart(frame, height=220)
        elif chart["kind"] == "bar":
            frame = pd.DataFrame(chart["data"], columns=["Segment", "Value"])
            st.bar_chart(frame, x="Segment", y="Value", horizontal=True, height=260,
                         sort="-Value")


def render_answer(message, index, show_steps, queue):
    """``queue(question)``: what a follow-up button does."""

    answer = message.get("answer") or {}
    steps = message.get("steps") or []
    if steps and show_steps:
        seconds = (answer.get("ms") or message.get("ms") or 0) / 1000
        agents = len({s["agent"] for s in steps if s["type"] == "agent"})
        with st.expander(f"Analyst team · {agents} agents · {seconds:.0f} s",
                         icon=":material/groups:"):
            render_steps(steps, f"a{index}")
    if message.get("error"):
        st.error(message["error"], icon=":material/error:")
    if answer.get("markdown"):
        st.markdown(answer["markdown"])
    if answer.get("charts"):
        render_charts(answer["charts"], f"a{index}")
    evidence = [f for f in answer.get("findings") or [] if f.get("table") or f.get("facts")]
    if evidence:
        with st.expander(f"Evidence · {len(evidence)} findings", icon=":material/table:"):
            for finding in evidence:
                st.markdown(f"**{finding['id']} · {finding['title']}**")
                for fact in finding.get("facts") or []:
                    st.caption(fact)
                frame = _frame(finding.get("table"))
                if frame is not None and len(frame):
                    st.dataframe(frame, hide_index=True, width="stretch",
                                 height=min(38 + 35 * len(frame), 280))
    notes = [n for n in answer.get("notes") or [] if n]
    review = answer.get("review")
    if notes or review:
        st.caption(" · ".join(([f":material/fact_check: {review}"] if review else []) + notes))
    for number, question in enumerate(answer.get("next_questions") or []):
        st.button(question, key=f"dbchat_next_{index}_{number}", icon=":material/subdirectory_arrow_right:",
                  on_click=queue, args=(question,))


def run_live(team, question, previous, force, status, text_slot):
    """Run the team, showing each step in ``status``. Returns the message."""

    message = {"role": "assistant", "kind": "analysis", "content": "", "steps": [],
               "answer": None, "error": "", "handoff": False}
    queries = 0
    for event in team.run(question, previous=previous, force=force):
        kind = event["type"]
        if kind == "agent":
            message["steps"].append(event)
            icon = AGENT_ICONS.get(event["agent"], ":material/smart_toy:")
            status.update(label=f"{event['agent']}: {event['text'][:80]}")
            status.markdown(f"{icon} **{event['agent']}** · {event['text']}")
        elif kind == "query":
            message["steps"].append(event)
            queries += 1
            if event["error"]:
                status.markdown(f":material/error: {event['purpose']}: {event['error']}")
        elif kind == "handoff":
            message["handoff"] = True
            return message
        elif kind == "error":
            message["error"] = event["message"]
        elif kind == "done":
            message["answer"] = event["answer"]
            message["content"] = event["answer"]["markdown"]
            message["ms"] = event["answer"]["ms"]
    return message
