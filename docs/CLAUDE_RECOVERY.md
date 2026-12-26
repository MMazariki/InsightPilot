# InsightPilot recovery guide for Claude

Written 2026-11-20 at checkpoint tag `snapshot-2026-11-20`. Purpose: after a
crash or a new session, get back on track from this file alone, without
re-reading the code or the long history. `CLAUDE.md` (project root) has the
short rules; this file has the detail. `docs/STATUS.md` is an older
snapshot (2026-11-17) and is out of date where it differs from this file.

---

## 1. State at the last checkpoint

- Branch `main`, working tree clean except the user's untracked
  `INSIGHTPILOT_CLAUDE_HANDOFF.md` (never touch it). Nothing pushed.
- **1138 tests pass** (`pytest -q tests`, ~35 s, all offline with fakes).
- **App evaluation: 105/105** on the rebuilt dataset (v1 33, v2 31, v3 20,
  v4 11, v5 10), after re-running cases that failed only on network errors.
  This is the baseline; runs before 2026-11-20 used the old dataset and are
  not comparable.
- App running as the scheduled task `InsightPilot` on
  `http://localhost:8501` (agent mode `structured`).
- User confirmed live, 2026-11-20: Arabic typed and spoken questions on
  both pages, Arabic answers, RTL display, per-user email senders, the new
  navigation bar.

### Commits since the previous snapshot (newest first)

| Commit | What |
|---|---|
| 4a6b810 | One navigation bar: Power BI and Documents as equal tabs, admin icons on every page |
| 98fdac5 | Documents page in Arabic (voice + typing), folder names help translation |
| 5cf01e9 | Email address per user; email sent on their behalf |
| 506c0d2 | Answer Arabic questions in Arabic (in code, no model) |
| a1be585 | Arabic right to left; English reading shown before sending |
| a56fd79 | Voice hears Arabic and English (medium-q5_0, language setting) |
| b496b92 | Accept Arabic questions; named values kept as filters |
| 0794462 | Plain "profit" = Gross Profit; a measure named in the question wins |
| a973b22 | Sales and target data rebuilt with realistic variation |
| 8ce7e59 | Chart type buttons for multi-measure charts |
| 0c85d62 | "by periods" = by month |
| 1a6ede6 / 3f8e39c / 3606f02 / c90fdb4 / b329f96 | Understanding-step fixes (wrong values, first rows, declines, compare years, share) |

---

## 2. Architecture (where things are)

### Pages (`src/main.py`, 970 lines)
- Sign-in first (`src/security/login.py`, users in `config/users.json`).
- `navigation_bar()` on every page: tabs `nav_chat` ("Sales data (Power
  BI)"), `nav_documents` and `nav_dbchat`; icons `open_evaluation`, `open_alerts`,
  `open_admin`, `open_access`; account menu `acct_nav`. Each only with its
  permission (`VIEW_PERMISSION`). `go(view)` sets `st.session_state.view`
  and `?view=`.
- Views: `chat` (main page in main.py), `documents`
  (`src/documents_page.py`), `admin` (`src/admin_page.py`), `access`
  (`src/access_page.py`), `alerts` (`src/alerts_page.py`), `evaluation`
  (`src/evaluation_page.py`).
- Global CSS in main.py: `unicode-bidi: plaintext` on chat input,
  messages and alerts (Arabic right to left).

### Power BI question pipeline (`src/structured_agent.py`, pipeline v11)
`ask()` wraps `_ask()`:
1. **Arabic → English** (`src/arabic.py`, option `arabic_input`):
   normalize → Hijri → Gregorian → sales glossary → LLM translation
   (JSON `{"english"}`) with number/name check and one retry; cached
   (64 entries). Failure → declined, no query.
2. **Understanding step** (`src/understand.py`, model
   `qwen2.5:7b-instruct`, option `understand`): LLM reads the question into
   fields; `_correct()` fixes readings deterministically (growth vs
   compare, named years/months/quarters, weekend/weekday, share, derived
   measures AOV/ASP/unit price/basket, "which X", missed target,
   `_named_value_filters`, holidays, "by periods"); `compose()` writes the
   planner request; `to_spec()` growth/share/holiday.
3. **plan()**: request guard + `NOT_RECORDED` screen
   (`evaluation/request_guard.py`), measure-name check, planner
   `qwen2.5-coder:7b`, repair turn, answerability gate (LLM verifier).
4. Plan fixes (`src/interpret.py`), `src/analysis.py` (growth, share,
   holiday periods), compile to DAX, execute (`src/powerbi_query_service.py`),
   chart request (`src/visual_builder.py`).
5. **Arabic answer** (option `arabic_answers`):
   `arabic.localize_answer()` in code: table headers/known values,
   app sentences, notes. Plan/DAX/trace stay English.

Speed: ~45 s per answer, mostly the two 7B models swapping on the 6 GB
GPU (RTX 3050). Not Arabic's cost.

### Images page (`src/images_page.py`), added 2026-11-27
- Mask canvas `src/mask_canvas.py` (Streamlit components v2, inline JS;
  returns a black/white mask at the picture's size).
- Image service `imagegen/server.py` (FastAPI, 127.0.0.1:8610) in
  `.venv-imagegen` (Python 3.12, torch 2.14.1+cu126); started by
  `InsightPilot-Server.ps1` (`Start-ImageService`), stopped by
  `Stop-IPServer`; log `logs/imagegen.log`. Models in
  `models/huggingface`: `Lykon/dreamshaper-8-inpainting` (/describe) and
  `Fantasy-Studio/Paint-by-Example` (/reference; its image encoder is
  loaded by hand: diffusers 0.43 moved it to pipelines/deprecated).
- One model on the GPU at a time, released after 10 idle minutes; the
  page unloads Ollama's models first (`free_ollama`). Crop around the
  mask → work size → blend back with a feathered mask (`imagegen/regions.py`).
- "Paste it exactly" needs no service (Pillow only).
- Quality "best" = SDXL inpainting (`best_model`), `enable_model_cpu_offload`
  on GPUs < 10 GB (`server.needs_offload`). Paint by Example has no SDXL
  version: quality applies to described changes only.
- Maker-checker (`images_page._generate` + `src/image_judge.py`): up to
  `attempts`, consecutive seeds; checker = Ollama vision model
  (`qwen3.5:4b`, `keep_alive: 0` so the GPU is free for the next attempt);
  pass = done and score >= `pass_score` (8); best kept by `rank`; halo/edge
  complaints extend the next negative prompt.
- The model gets a mask 3x `feather` wider than the blend reaches
  (`regions.model_mask`): models draw a dotted line on their mask edge;
  2x still showed it at strength 1.0.
- Tests `tests/test_images.py` (fake pipeline, fake HTTP).

### Documents page (`src/documents_page.py`, `src/rag/`)
- PDFs in `documents\<folder>\` (102 = a CV, 103 = travel brochures);
  index in `rag_index/`; only folders assigned to the user.
- `DocumentService.ask()`: Arabic question → `to_english(..., "documents",
  names=folder names)` (`DocumentService.names()` = names from the
  folder's chunks, e.g. "The Lombard Hotel") → search in English
  (`nomic-embed-text` + BM25) → answer with `qwen2.5:7b-instruct`, in
  Arabic when asked in Arabic (`rag/answer.py` `ARABIC_RULE`), one retry
  if Cyrillic/CJK slips in (`FOREIGN_SCRIPT`).
- Read aloud (`src/read_aloud.py`) picks an Arabic voice for Arabic text.

### DBChat page (`src/dbchat_page.py`, `src/dbchat/`), added 2026-11-27
- Merged from the separate `L:\projects\DBChat` project. View `dbchat`,
  permission `dbchat`, settings block `dbchat` (Admin → DBChat; password
  secret `dbchat_db_password`, else `%APPDATA%\postgresql\pgpass.conf`).
- `service.client()`: one shared `McpClient` (stdio subprocess
  `python -m src.dbchat.mcp_server`, own event loop in a thread), replaced
  when the address/limits change. Server log `logs/dbchat-mcp.log`.
- `agent.Agent.run()` yields events (tool_call/tool_result/token/retry/
  done/error); `NUDGE` once when the answer has SQL whose last run failed;
  Arabic questions get `ARABIC_NOTE` in code (an "answer in the question's
  language" prompt line made the 7B answer English in Arabic).
- Tests `tests/test_dbchat.py` (SQLite copy made by
  `scripts/create_dbchat_sample_db.py`, scripted `FakeLLM`).
- Needs `sqlalchemy` and `psycopg[binary]` in the venv (requirements.txt).

### DBChat analyst team (`src/dbchat/analyst/`), added 2026-12-19
Multi-agent answers to "why" and business-analysis questions (root cause
of a revenue decline, a sudden drop in transactions, how the business is
doing, which segment underperforms). Plain lookups stay with the SQL agent.
- **Routing** (`dbchat_page._answer`): header control Auto / Analyst / SQL
  (default from `settings["dbchat"]["analyst_mode"]`: auto|always|off).
  Auto: `agents.wants_analysis()` (rules) or a follow-up of the last
  analysis; a planner verdict of `lookup` hands back to the SQL agent.
- **Agents** (`team.AnalystTeam.run()` yields agent/query/handoff/done
  events): Translator (Arabic → English via `arabic.to_english`, domain
  "documents") → Planner (rules in `agents.py` + `periods.py` decide intent,
  measure, periods, named values; the model only fills gaps) →
  Investigators (code, `engine.py`) → Lead analyst (model: ranks findings,
  picks ≤ `analyst_drilldowns` drill-downs, optional one question for the
  SQL agent) → Writer (model, JSON) → Critic (`critic.py`, code: every
  number in the text must be in the facts; one rewrite, then unsupported
  sentences are removed).
- **Numbers never come from a model.** `engine.Engine` builds every query
  from the semantic model (`semantic.py`, JSON in
  `settings["dbchat"]["semantic_model"]`, empty = built-in shop model) and
  runs it through the MCP `run_query` tool (read-only guarantees kept).
  Analyses: totals, breakdown, compare (segment contributions; score =
  deviation from proportional change), decompose (log-mean split of revenue
  = placed orders × share not cancelled × units/order × price/unit),
  find_changes (unusual runs vs last year × recent YoY growth, median of
  ratios; days: same weekday of 4 weeks before).
- A detected period (no period named) is explained against the expected
  level: last year's same weeks × growth (`baseline_scale`).
- Intents: explain_change / compare / trend / overview / breakdown / lookup.
- Model: `settings["dbchat"]["analyst"]` (MODEL_DEFAULTS block; Ollama
  `qwen2.5:7b-instruct` default, or Claude via `src/llm.py`; key secret
  `dbchat_analyst_api_key`). Admin → DBChat → "Analyst team".
- Any model failure falls back: rules' plan, default drill-downs
  (`_default_drills`), plain report (`report.fallback`).
- Tests `tests/test_dbchat_analyst.py` (SQLite demo shop, `FakeChat`).
  Evaluation: `python -m evaluation.run_dbchat_analyst_evaluation
  [--no-model] [--model X]` on `evaluation/dbchat_analyst_cases.json`
  (planted causes; results in `evaluation/results/`).
- **Discussion Room** (`src/discussion_page.py`, tab "Discussion Room",
  `?view=discussion`, permission `dbchat`, added 2026-12-26): the same team
  as a group chat. `room.add_event` turns team events into one message per
  agent turn (with hand-off lines, queries attached to the agent that ran
  them; the Writer's message becomes the answer). Side buttons, one per
  agent in `room.AGENTS` (Planner, Investigator, Lead analyst, SQL agent,
  Writer, Critic, Clients (the clients' view, suggests a new or changed
  service), Compliance, Liquidity (cash), and Conclusion, which has the final word and
  reads the last 30 messages, the others 10), call
  `room.opinion(agent, ctx, chat, prompts=...)`: the analyst model answers
  in the agent's persona as JSON `{message, action}` from the findings and
  the chat; sentences with numbers the findings do not support are removed
  (critic); no model or a failure -> rule-based opinion (`room.RULES`).
  Each agent's instructions can be replaced in Admin -> DBChat ->
  "Discussion Room: what each agent is told" (`settings["dbchat"]
  ["agent_prompts"]`, {agent: text}, only non-default kept, max 2000
  chars); the fixed rules (numbers, length, JSON, one action) stay.
  Actions: `target` team (runs the analyst team), sql (the SQL agent,
  `service.sql_agent_for`) or none (advice). "@Critic ..." in the chat box
  asks one agent. State: `room_messages`, `room_answer`, `room_last_plan`.
  Tests: `tests/test_discussion_room.py`.

### DBChat demo data (rebuilt 2026-12-19)
- `scripts/create_dbchat_sample_db.py` (seed 2026) writes the SQLite demo
  (`data/dbchat_sample.db`) and, with `--postgres
  postgresql://postgres@localhost:5432/shop`, replaces the PostgreSQL
  `shop` tables (grants SELECT to `mcp_reader`). 2024-01-01 → 2026-12-18:
  38,462 orders, 73,550 lines, 12,573 customers, 36 products, weekly
  `marketing_spend`. Columns added: customers city/segment/
  acquisition_channel, products unit_cost, orders channel/payment_method/
  coupon_code, order_items unit_price.
- Planted events (`EVENTS` in the script): Electronics stock-out
  10 Mar-6 Apr 2025; mobile app outage 14-27 Jul 2025; Home prices +18%
  from 1 Feb 2026; paid search cut 1 May-30 Jun 2026; competitor in
  Germany from 1 Sep 2026; PayPal failures 9-22 Nov 2026. Plus growth,
  seasons, weekdays and Black Friday.
- Service data (added 2026-12-26, own random stream `seed + 7`, so the
  sales tables are unchanged): `customers.marketing_opt_in` (EU ~45%,
  others ~65%), `payment_attempts` (error codes; PP-TIMEOUT/PP-5XX only in
  the PayPal failure), `shipments` (carrier per country; Germany switched
  Rheinpost -> ParcelOne on 15 Aug 2026: late deliveries ~5% -> ~29%,
  event `germany_carrier`, no effect on order counts), `support_tickets`
  (topics, resolution hours slower under load, satisfaction),
  `product_reviews`, `nps_responses` (comments; Germany mentions the
  competitor Nordkauf), `competitor_prices` (their price as % of ours),
  `stock_levels` (weekly), `business_log` (27 incidents/decisions/news,
  some with no effect). The analyst team reads them through the semantic
  model's `signals` (semantic.SIGNALS; `engine.signal`, `report.
  signal_facts`, `team._signals`: findings of kind signal/log, compared
  over the same periods; a signal that cannot apply the question's
  filter is skipped, a failing one noted). Compliance records:
  `marketing_sends` (weekly newsletter sample + Black Friday SMS, consent
  at send time; Germany win-back email 12-16 Oct 2026 to all past German
  customers, ~54% without consent -> unsubscribes, complaints, objection
  and erasure requests), `privacy_requests` (30-day `due_on`; backlog
  Oct-Dec 2026, ~half late), `refunds` (14-day `due_on`; failed PayPal
  checkouts that took money refunded in 15-40 days), and business-log
  entries for the campaign, an email list shared with an agency without
  a DPA, the refund backlog and a data protection authority letter. The
  Compliance agent's rules read signals marketing_consent, late_refunds,
  privacy_overdue and the privacy/compliance log entries. Day ranges
  ("9-22 November 2026", "same days last year") are read by `periods`.
  Cash (`cashflow()` in the script, stream `seed + 11`): `cash_movements`
  (daily per category: receipts by payment method and their timing,
  marketplace payouts, refunds, supplier payments, marketing, payroll,
  rent, shipping, taxes, capital spending, dividend, interest, credit
  line), `cash_balance` (daily cash, credit line drawn/limit, PayPal
  reserve held), `supplier_invoices` (terms, due, paid). Story: prepaid
  Electronics restock Apr 2025; credit line $250k from Mar 2026 (drawn
  below $60k); warehouse automation $150k Jul + Sep 2026; supplier
  invoices paid late Aug-Sep 2026 (new finance system) -> VoltSupply
  terms 60 -> 30 days from Oct 2026; $250k dividend 30 Sep 2026 -> line
  drawn 2 Oct ($41k), +$80k on 4 Nov (Black Friday stock), $121k by Dec;
  PayPal holds 25% of payouts for 60 days from 12 Nov 2026. Signals
  cash_position, cash_flows, supplier_terms, supplier_late feed the
  Liquidity agent (rules: `room._liquidity`). Side panel order: the
  analysis (work order), business view (Clients, Compliance, Liquidity),
  final word (Conclusion): `AGENTS[...]["group"]`, `room.GROUPS`.
  Backups before the 2026-12-26 loads: `shop_before_service_data_`,
  `shop_before_compliance_data_`, `shop_before_cash_data_20261226.dump`.
  The @ in each agent's button runs in the browser (`MENTION_SCRIPT`,
  st.html with JavaScript): it inserts "@Agent " at the cursor in the chat
  box and keeps the text; its server callback `_mention` only runs without
  the script (AppTest). "@Agent" may appear anywhere in a message
  (`mentions()`); each named agent answers.
  Topics (`room.topic`): a cash question (cash, credit line, afford, ...)
  -> Liquidity speaks first and the Conclusion answers from the cash data
  (`_cash_final`: money in/out, biggest rises, finance decisions, terms,
  credit line, invoices due in the next 30 days vs cash and credit left);
  a customer question (unhappy, need, complain, leaving, ...) -> Clients
  first, Conclusion from complaints and requests (`_customer_view`,
  `_customer_final`). The Conclusion model gets those checked facts.
  Overview questions also read the signals. Data: `customer_requests`
  (`requests()` in the script, stream seed + 13: what customers ask for;
  tracking/next-day delivery in Germany, price match on Home, more payment
  options after PayPal failures); signals `customer_requests`,
  `upcoming_payments` ({due_until} = 30 days after the period), cash
  position adds cash and credit line left at the end; cash_flows rows
  carry a direction (in/out/financing); signal findings keep their rows.
  Backup before this load: `shop_before_customer_requests_20261226.dump`.
  Every question ends with an answer (`discussion_page._answer`): after
  the team answers, the Planner calls on the business agents whose data
  is among the findings (`room.wrap_up`, `CALLED_FOR`), then the
  Conclusion. If the analysis fails the Planner hands the question to the
  SQL agent (`room.rescue`); if that fails too, the Planner says why and
  how to ask again (`room.give_up`). With qwen 7B the wrap-up adds about
  15-20 s per agent (73 s for four on the Germany question).
  Backup before this load:
  `data/backups/shop_before_service_data_20261226.dump`.
- Backup of the old 300-order `shop`:
  `data/backups/shop_before_enrich_20261219.dump` (pg_dump -Fc; restore
  with `L:\PostgreSQL\18\bin\pg_restore.exe -h localhost -U postgres
  -d shop --clean`).

### Voice (`src/voice.py`)
- whisper.cpp via `pywhispercpp`, CPU only (i5-9400F, no CUDA build).
- Default model `medium-q5_0` (in `models/`, gitignored), language
  `auto` (English vs Arabic only), Admin → Voice. Arabic hint
  `ARABIC_PROMPT`; Documents passes folder names as `hints`.
- Speed tricks (measured): `audio_ctx` sized to the clip (not for turbo
  models: they garble), hint ≤ 200 chars for non-base models (515 chars
  took 17.5 s), `single_segment` + `no_context`, **no warm-up clip**
  (warm-up + detection made every transcript repeat twice).
- Timing: ~7 s per question with detection (first of a session ~16 s),
  ~3.7 s with a fixed language. `large-v3-turbo` ~35 s: too slow.
- Transcriber cached by (model, language): Admin changes apply on the
  next question without restart.

### Actions, alerts, users
- Email/Teams/tasks/export drafts (`src/actions/`, `src/action_card.py`),
  approval card, audit `logs/actions.jsonl`.
- Email via SMTP (shared Gmail account) or Graph. **On behalf of the
  user** when they have an email (Users page): From "Name via
  InsightPilot" on the shared account, Reply-To + Cc the user
  (`executors.sender_of/from_name/copy_to_sender`). "Email this to me" =
  the user's own address. Alerts send on behalf of `created_by`.
- Alerts worker `scripts/alerts_worker.py` (started with the server).
- Users: `src/security/users.py` (scrypt, permissions, folders, `email`).

### Settings
`config/settings.json` (gitignored, validated by `src/settings.py`):
`pipeline` (understand, understand_model, arabic_input, arabic_answers,
...), `voice` (model, language, autosend), `documents`, `actions`, ...
Secrets in `config/secrets.bin`. Never print secrets.

---

## 3. Data

- CSVs in `L:\Downloads\Saudi_Retail_MVP_PowerBI_Dataset`; the user
  refreshes the .pbix in Power BI Desktop and publishes. Changes reach the
  app only after publishing.
- Rebuilt 2026-11-20 by `scripts/rebuild_sales_data.py` (seed 2026,
  `--write`; backup `..._backup_before_rebuild_20261120`): 337,046 sales
  lines, 120,569 orders, 5,592 targets, 2021-01-01 to 2026-11-19; store
  events (openings, closure, outage, competitor), outliers, yearly target
  achievement .89/1.10/.87/1.08/.88/1.04.
- The user granted full control of the data; always back up first and
  never publish during an evaluation.
- Evaluation "today" is 2026-11-19.

---

## 4. How to verify (in this order)

1. `git status`, `git log --oneline -12`, `git tag | tail -3`.
2. Tests: `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q tests`
   → 1138 passed (more if tests were added after this file).
3. App: `curl -s http://localhost:8501/_stcore/health` → `ok`; else
   restart with `scripts\Restart-InsightPilot.ps1` (PowerShell) and check
   `logs\server.log`.
4. Live Power BI (needs network): a one-line DAX through
   `PowerBIQueryService().execute_dax('EVALUATE ROW("n", COUNTROWS(FactSales))')`
   → 337046.
5. Full evaluation only when asked or after pipeline changes (sets 1-5,
   sequentially, ~45-60 min). Expect 105/105; network errors are not
   failures.

---

## 5. Open items (not started unless the user asks)

1. **Arabic phase 5 (measurement)**: `evaluation/app_cases_ar.json` = the
   v1-v5 questions in MSA and Saudi dialect with the same reference DAX;
   ~20 recorded Arabic clips from the user for word error rate.
2. **Speed**: ~45 s per Power BI answer from model swaps on the GPU
   (instruct + coder 7B). Options: one model for both steps, smaller
   understanding model, keep_alive tuning.
3. Existing users have no email address yet (Users page) → their emails
   go out as plain "InsightPilot".
4. `hijridate` (Umm al-Qura calendar) could not be installed (blocked);
   the tabular calendar is used, ±1 day at month edges. Used automatically
   if installed.
5. Windows has no Arabic speech voice installed: Read aloud says so until
   one is added (Settings → Time & language → Speech).
6. `docs/STATUS.md` is stale (2026-11-17); this file supersedes it.

---

## 6. Things that went wrong before (don't repeat)

- Translating answer notes with the 7B model: malformed JSON, translated
  quoted English, Chinese output. Arabic answers are done in code.
- `schtasks /End` + `/Run` reported success but left the old server
  running: use `Restart-InsightPilot.ps1`.
- A Streamlit hot reload kept the old `src/settings.py` → `KeyError:
  'language'`; main.py now uses `.get` for new keys, but restart anyway.
- `pip install` was blocked by the permission classifier: ask the user to
  run installs (`! .venv/Scripts/python.exe -m pip install ...`).
- Concurrent evaluation runs → Power BI 10054 resets and HTTP 500s.
- Data published mid-evaluation → mixed results, run discarded.
- Shell heredocs dropped backslashes in Python/regex edits several times.
