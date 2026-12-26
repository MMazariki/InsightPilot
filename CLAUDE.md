# InsightPilot: instructions for Claude

Read this first in every session. The full recovery guide (architecture,
recent work, how to verify, open items) is **`docs/CLAUDE_RECOVERY.md`**:
read it before changing anything after a crash or a fresh start.

## What this is

Streamlit app (`src/main.py`) on Windows. Four main pages after sign-in, as
equal tabs: **Sales data (Power BI)** (plain-language questions → local
Ollama models plan a JSON query → read-only DAX → Power BI REST API, chart
pushed into an embedded report), **Documents** (questions answered from
PDFs per folder, with citations), **DBChat** (`src/dbchat_page.py`,
`src/dbchat/`: a tool-calling Ollama model queries a SQL database, default
PostgreSQL `shop`, through the read-only MCP server
`src/dbchat/mcp_server`; settings `settings["dbchat"]`, Admin → DBChat,
permission `dbchat`; "why"/business-analysis questions go to the analyst
team `src/dbchat/analyst/`: planner, code investigators, lead analyst,
writer, critic; numbers only from `engine.py`, see the recovery guide; the **Discussion Room** tab `src/discussion_page.py` (`?view=discussion`, same permission) shows the team as a group chat with a button per agent) and **Images** (`src/images_page.py`: paint a mask
with `src/mask_canvas.py`, then describe the change or give a picture;
done by the local image service `imagegen/server.py` in its own Python
3.12 env `.venv-imagegen` on 127.0.0.1:8610, diffusers on the GPU;
settings `settings["images"]`, permission `images`). English and Arabic,
typed or spoken (local whisper.cpp; DBChat and Images are typed only).

The image service cannot run in `.venv` (Python 3.15 has no CUDA PyTorch):
install with `scripts\setup_imagegen.ps1`; it gets PyTorch from the CUDA
12.6 index (driver 560; the default index gives a CPU-only build).
`imagegen/regions.py` is Pillow-only and shared by both environments.

## Resume after a crash

1. `git status` and `git log --oneline -15`; the last checkpoint is the
   newest `snapshot-*` tag (`git tag | tail -3`).
2. Read `docs/CLAUDE_RECOVERY.md` → "State at the last checkpoint" and
   "Open items".
3. Run the tests (below). They must all pass before new work.
4. Check the app is up: `curl -s http://localhost:8501/_stcore/health` → `ok`.

## Commands (Git Bash, project root)

- Python: `.venv/Scripts/python.exe` with `PYTHONIOENCODING=utf-8`
  (system Python lacks the packages).
- Tests: `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q tests`
- Restart the app (PowerShell tool): `& "L:\projects\InsightPilot\scripts\Restart-InsightPilot.ps1"`,
  then check `logs\server.log` shows a new "App started". `schtasks /End`
  does **not** stop the old process.
- App evaluation (takes ~10 min per set; run sets **one after another**,
  never in parallel — Power BI resets connections):
  `.venv/Scripts/python.exe -m evaluation.run_app_evaluation --set evaluation/app_cases_vN.json`
  (N = 1..5) > `logs/eval_app_vN_<tag>.log`.

## Rules (from the user)

- Terse directives. "commit it" = commit what was verified; commit only
  when asked, and measure (tests, live check, evaluation) first.
- End commit messages with the `Co-Authored-By` line from the session's
  instructions. Commits stay local; never push unless asked.
- Never touch the untracked `INSIGHTPILOT_CLAUDE_HANDOFF.md` (the user's).
- The user has full control of the dataset and allows rebuilding it;
  always back up first (see recovery guide, "Data").
- Report honestly: say what was tested live and what was not.

## Pitfalls that cost time before

- Light/dark mode (`src/theme.py`): colours in CSS are `var(--ip-...)`
  from `theme.LIGHT`/`theme.DARK`; never hard-code a light colour. The
  Streamlit widget themes are `--theme.light.*`/`--theme.dark.*` in
  `scripts/InsightPilot-Server.ps1`; a plain `--theme.base` there would
  pin every browser to one mode.

- Shell heredocs and `python -c` eat backslashes (`\b`, `\n`, `\\`, line
  continuations). Edit code with the Edit tool, or write a script file
  with the Write tool and run it.
- Streamlit hot reload keeps old copies of imported `src/*` modules:
  restart the app after changing them.
- The two 7B models are nondeterministic even at temperature 0: prefer
  deterministic fixes in code (`src/understand.py` `_correct`,
  `src/arabic.py`) over prompt wording.
- Don't publish/refresh the Power BI dataset during an evaluation:
  references are computed live.
- Power BI 10054 / "Max retries" errors in evaluation logs are network
  failures, not wrong answers: re-run those cases.
