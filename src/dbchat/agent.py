"""The tool-calling loop between a local model and the MCP tools.

``Agent.run()`` is a generator of events, so the page can show every step:

    {"type": "thinking", "text": ...}      reasoning tokens (models that think)
    {"type": "token", "text": ...}         answer tokens
    {"type": "tool_call", "id", "name", "args"}
    {"type": "tool_result", "id", "name", "ok", "result", "ms"}
    {"type": "retry", "reason"}            the text streamed so far was not the answer (see NUDGE)
    {"type": "done", "content", "ms"}
    {"type": "error", "message"}
"""

import json
import re
import time

from src.dbchat.mcp_client import ToolError
from src.dbchat.ollama import OllamaError

SYSTEM_PROMPT = """You are a careful data analyst with read-only access to a {dialect} database through tools.

How to work:
1. Call list_tables, then describe_table for each table you need. Never guess table or column names.
2. Always run your SQL with run_query (ONE SELECT statement) before answering; never just show SQL. Join tables on their foreign keys.
   Aggregate, filter, sort and LIMIT in SQL instead of fetching many rows.
3. If a tool returns an error, read the message, fix the SQL and try again.
4. Answer only from tool results. Be concise; use a short markdown table for lists of rows.
   End with the SQL you used in a ```sql code block.
5. Money questions ("spent", "revenue", "sales", "value") mean amounts (quantity times price), not counts.
Answer in English unless the question asks otherwise.
Remember the schema you already looked up earlier in the conversation.

Server notes: {instructions}"""

# Small models sometimes answer with SQL they never ran (or whose last run
# failed). They get this one reminder per question.
NUDGE = ("Your answer contains SQL that has not run successfully. Call run_query with it now, then "
         "answer from the actual result rows.")

# How many result rows the model sees by default (the page always gets every
# row the tool returned).
ROWS_FOR_MODEL = 50

ARABIC_LETTERS = re.compile(r"[؀-ۿ]")
ARABIC_NOTE = ("\n\n(Answer in Arabic. Keep table names, column names and the SQL "
               "as they are.)")


def user_message(question):
    """The question as the model receives it: an Arabic question gets a note
    to answer in Arabic (decided here, not left to the model)."""

    content = question
    if ARABIC_LETTERS.search(question):
        content += ARABIC_NOTE
    return {"role": "user", "content": content, "question": True}


def _for_model(result, rows_for_model):
    """Shrink large query results before handing them to a small model."""

    if (isinstance(result, dict) and isinstance(result.get("rows"), list)
            and len(result["rows"]) > rows_for_model):
        result = {**result, "rows": result["rows"][:rows_for_model],
                  "note": f"Showing {rows_for_model} of {len(result['rows'])} rows. "
                          "Aggregate or add LIMIT."}
    return json.dumps(result, default=str)


def _get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


class Agent:
    """``llm.chat(model=, messages=, tools=, options=, stream=True)`` yields
    Ollama chunks; ``call_tool(name, args)`` returns the tool's JSON result
    or raises ``ToolError``."""

    def __init__(self, llm, call_tool, tools, max_rounds=12, options=None,
                 rows_for_model=ROWS_FOR_MODEL):
        self.llm = llm
        self.call_tool = call_tool
        self.tools = tools
        self.max_rounds = max_rounds
        self.options = {"temperature": 0, **(options or {})}
        self.rows_for_model = rows_for_model

    @staticmethod
    def system_message(dialect, instructions, extra=""):
        content = SYSTEM_PROMPT.format(dialect=dialect, instructions=instructions)
        if extra.strip():
            content += "\n\nAbout this database: " + extra.strip()
        return {"role": "system", "content": content}

    def run(self, model, messages):
        """Answer the last user message. Appends the assistant and tool
        messages to ``messages`` in place."""

        started = time.monotonic()
        call_no = 0
        query_ok = nudged = False  # did the most recent run_query succeed?
        for _ in range(self.max_rounds):
            content, tool_calls = "", []
            try:
                for chunk in self.llm.chat(model=model, messages=messages, tools=self.tools,
                                           options=self.options, stream=True):
                    msg = _get(chunk, "message")
                    if msg is None:
                        continue
                    if text := _get(msg, "thinking"):
                        yield {"type": "thinking", "text": text}
                    if text := _get(msg, "content"):
                        content += text
                        yield {"type": "token", "text": text}
                    tool_calls.extend(_get(msg, "tool_calls") or [])
            except OllamaError as exc:
                yield {"type": "error", "message": str(exc)}
                return

            assistant = {"role": "assistant", "content": content}
            if tool_calls:
                assistant["tool_calls"] = [
                    {"function": {"name": _get(_get(c, "function"), "name"),
                                  "arguments": dict(_get(_get(c, "function"), "arguments") or {})}}
                    for c in tool_calls
                ]
            messages.append(assistant)

            if not tool_calls and "```sql" in content.lower() and not query_ok and not nudged:
                nudged = True
                messages.append({"role": "user", "content": NUDGE})
                yield {"type": "retry",
                       "reason": "The answer had SQL that never ran successfully; "
                                 "asked the model to run it."}
                continue

            if not tool_calls:
                yield {"type": "done", "content": content,
                       "ms": int((time.monotonic() - started) * 1000)}
                return

            for call in assistant["tool_calls"]:
                call_no += 1
                name, args = call["function"]["name"], call["function"]["arguments"]
                call_id = f"call-{call_no}"
                yield {"type": "tool_call", "id": call_id, "name": name, "args": args}
                t0 = time.monotonic()
                try:
                    result = self.call_tool(name, args)
                    ok = not (isinstance(result, dict) and "error" in result)
                except ToolError as exc:
                    result, ok = {"error": str(exc)}, False
                except Exception as exc:  # bad arguments, server hiccup: the model sees it and recovers
                    result, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
                if name == "run_query":
                    query_ok = ok
                yield {"type": "tool_result", "id": call_id, "name": name, "ok": ok,
                       "result": result, "ms": int((time.monotonic() - t0) * 1000)}
                messages.append({"role": "tool", "tool_name": name,
                                 "content": _for_model(result, self.rows_for_model)})

        yield {"type": "error",
               "message": f"Stopped after {self.max_rounds} rounds of tool calls without an answer."}
