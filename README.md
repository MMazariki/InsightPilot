# InsightPilot

Ask questions about your Power BI sales model in plain language. InsightPilot
plans a query with a local model, validates it, and reads the answer from
Power BI with a read-only query. The live report sits beside the chat.

## Using it

After the one-time setup below, InsightPilot is always running in the
background while you are signed in to Windows.

| Button | Where | What it does |
|---|---|---|
| **InsightPilot** | Desktop, Start Menu | Opens the app in your browser (starts it first if needed) |
| **Restart InsightPilot** | Start Menu → InsightPilot | Restarts the background server and opens the app |
| **Stop InsightPilot** | Start Menu → InsightPilot | Stops the server until the next sign-in or the next time you open it |

The app address is <http://localhost:8501>. It is reachable from this
computer only.

**Light or dark mode:** the moon / sun button in the navigation bar, next
to your name, switches the whole interface: pages, inputs, tables, charts
and the Read aloud button. The choice is kept per browser. Switching reloads
the page: you stay signed in, but open chats start over. Until you choose,
the app follows Windows' light or dark setting. (The embedded Power BI
report and email previews keep their own colours.)

## Sign-in, users and folder access

Everyone signs in (`src/security/`).

* **First run:** when no account exists, the app asks to **create the
  administrator account**. That account has every permission and every
  document folder.
* **Users and folder access** (the people icon next to the gear, for users
  with that permission) has four tabs:
  * **Users:** add a user (a temporary password is shown once; they choose
    their own at the first sign-in), and edit, deactivate or unlock a user.
    Under **Edit a user**:
    * **Change password** types a new password for that user, with an
      option to make them change it at the next sign-in.
    * **Temporary password** has the app make one and show it once.
    * **Delete user** removes the account; it asks you to confirm.
    * You change your own password from the account menu instead.
  * **Document folders:** a grid of folders × users. Tick who may open each
    folder; you can also create a folder there.
  * **Sign-in policy** and the **Security log**.
* **Permissions** are assigned per user. Each one opens a part of the app;
  the buttons and pages a user may not use are hidden, and opening them by
  link sends the user back.

  | Permission | Opens |
  |---|---|
  | Power BI | the main chat and report |
  | Documents | the Documents page, only the folders assigned to the user |
  | DBChat | the DBChat page (questions about the SQL database, read-only) |
  | Actions | email, reminders and exports from the chat |
  | Evaluation | the evaluation dashboard |
  | Admin page | Admin settings (models, checks, Power BI, actions), Alerts, and the Documents index buttons |
  | Users & folders | the Users and folder access page |

* **Passwords** are stored as salted scrypt hashes in `config\users.json`
  (not committed); never in clear and never in a log.
* **Lockout:** after 5 failed sign-ins the account is locked for 15 minutes.
* **Idle sign-out** after 8 hours.
* **Reloading the tab keeps you signed in.** The browser keeps a random
  token in a cookie for this site; only its hash is stored. It ends after
  8 hours unused, at sign-out, and when the password changes or the account
  is deactivated or deleted. A password change ends it in every browser.
* All of these limits can be changed under Sign-in policy.
* The app always keeps at least one active account that can manage users;
  you cannot delete, deactivate or demote yourself.
* **Forgotten administrator password:** run
  `.venv\Scripts\python.exe scripts\reset_user_password.py <username>`
  on this PC. It sets a temporary password that must be changed at sign-in.
* **Limits:** this protects the app on this PC (it listens on `localhost`
  only). The PDFs, settings and logs are ordinary files, so anyone with
  access to the Windows account can still read them. Power BI queries run
  as the one configured Power BI account for every user. Email actions go
  from the one configured email account.

## Asking in your own words

Before a question is planned, everyday wording is read into the model's
terms, and the answer starts with a line saying how it was read:

| You say | Read as |
|---|---|
| revenue, turnover, income, earnings, money, sales | net sales |
| branch, shop, outlet, location | store |
| pieces, quantity, volume | units sold |
| profitability, profit margin | gross margin % |
| performance, "how did we do", "perform best" | net sales (highest / lowest) |
| period, over time | year and month |
| day of week, weekday | day name |
| this / last year, month, quarter; today; yesterday | the actual dates, from today's date |
| typos ("regoin", "reveneu") | the closest model word |

"Compare 2025 and 2026" is answered as a breakdown by year. Three kinds of
question are worked out around the query (`src/analysis.py`):

* **growth**: "Which store grew the most between 2021 and 2026?", "How did
  units sold change between 2023 and 2026 by category?", "Net sales growth
  year over year" give each value, the change and the change %, ranked by
  change %;
* **share**: "Delivery share of net sales by year", "Share of net sales by
  channel", "Cash share of orders by region" give each part's % of its
  total (a 100% stacked or pie chart in the report);
* **holiday periods**: Ramadan, Eid (al-Fitr), National Day and White
  Friday, with a year or else the latest one, become exact date ranges.

Month and day names are listed in calendar order. When a question
still cannot be answered (it names no measure, or a measure the model does
not have, such as net profit), the answer suggests rephrased questions as
buttons. All of this is switched off with Admin → Answer checks →
"Understand everyday wording". It was added after the accuracy in
`docs/EVALUATION.md` was measured and is not covered by it.

## Asking your documents (PDFs)

The **Documents** button next to "New chat" (or
<http://localhost:8501/?view=documents>) opens a second chat that answers
only from the PDF files in the project's `documents` folder (another folder
can be set in Admin → Documents). Every answer names the file and page of
its sources, shows the passages used, and offers the PDF to open. When the
documents do not cover a question, it says so instead of guessing.

* **Folders are separate.** Put each group of PDFs in its own numbered
  subfolder (for example `documents\102`). A question is answered only from
  the folder chosen in **Folder**, and the list holds only the folders an
  administrator assigned to the signed-in user (see "Sign-in, users and
  folder access" above). A link such as
  <http://localhost:8501/?view=documents&folder=102> opens that folder only
  if it is assigned to the user. The library, sources and chat history show
  only that folder. PDFs placed directly in `documents` are never searched.
* **Adding files:** copy PDFs into a folder under `documents`. New,
  changed and deleted files are indexed when the page opens, or with
  **Index now**. Only text PDFs are read; scanned PDFs are listed as "no
  text layer".
* **Local:** text extraction with `pypdf`, search with the Ollama model
  `nomic-embed-text` (meaning) plus keyword matching, answers by
  `qwen2.5:7b-instruct`. Nothing leaves this computer. The PDFs and the
  index (`rag_index/`) are not committed to git.
* **Asking by voice** works as on the Power BI page: click the microphone
  in the question box, speak, click the tick; the words appear in the box
  to check (or are sent at once when Admin → Voice → auto-send is on).
  Speech is turned into text on this computer (whisper.cpp), with a
  neutral prompt rather than the Power BI page's sales vocabulary.
* **Read aloud** under each answer speaks it with the browser's own voices
  (local Windows voices such as Microsoft David or Zira are preferred, so
  the text is not sent anywhere); click again to stop. Switch it off in
  Admin → Documents.
* **Search only in** limits a question to chosen files; short follow-up
  questions ("and for returns?") use the previous question too.
* Design and decisions: [`docs/RAG_PLAN.md`](docs/RAG_PLAN.md).

## Asking the SQL database (DBChat)

The **DBChat** tab (or <http://localhost:8501/?view=dbchat>) answers
questions about a SQL database, by default the PostgreSQL `shop` database.
A local model (`qwen2.5:7b-instruct`) looks up the tables, writes SQL and
runs it through a **read-only MCP server** (`src/dbchat/mcp_server`). The
answer shows every step: the tables it looked at, each query with its rows,
and a failed query's database error (the model then fixes its SQL).

* **Who:** users with the DBChat permission (Users and folder access).
* **Chat:** follow-up questions remember the last 4 questions. **New chat**
  starts over. Arabic questions are answered in Arabic.
* **Result** under an answer: all rows of the last query, with a CSV
  download. **Open in SQL editor** copies the answer's SQL to the editor.
* **Schema** (right): every table and view with its columns, primary keys
  and foreign keys; **Preview rows** and **Ask about it**.
* **SQL editor** (right): run your own read-only query.
* **Read-only, four layers:** one statement starting with `SELECT`, `WITH`
  or `EXPLAIN`; a read-only transaction (and `mcp_reader` has only `SELECT`
  grants); every transaction rolled back and rows capped; the database
  cancels a query after the time limit.
* **Settings:** Admin → DBChat: the database address (any SQLAlchemy URL:
  PostgreSQL, SQLite, MySQL), an optional password (stored encrypted like
  the API keys; else PostgreSQL's `pgpass.conf`), row and time limits,
  notes about the data for the model, the model and its options, example
  questions, whether steps and the SQL editor are shown. **Test the
  connection** lists the tables.
* The server's own log is `logs\dbchat-mcp.log`. A demo SQLite copy of the
  data: `.venv\Scripts\python.exe scripts\create_dbchat_sample_db.py`
  makes `data\dbchat_sample.db` (address
  `sqlite:///L:/projects/InsightPilot/data/dbchat_sample.db`).
* This page was the separate DBChat project (`L:\projects\DBChat`); it now
  runs inside InsightPilot, with its sign-in, permissions and settings.

## Editing pictures (Images)

The **Images** tab (or <http://localhost:8501/?view=images>) changes part of
a picture with a local image model on this PC's GPU. Pictures never leave the
computer. Claude models cannot make images, so this uses open models.

1. **Upload a picture** (PNG, JPG, WebP, BMP).
2. **Paint a mask** over the part to change: brush, eraser, rectangle,
   brush size, **Whole image** (the mask can cover everything), invert,
   undo (Ctrl+Z) and clear.
3. **Choose what goes there:**
   * **Describe the change** in words ("a red vintage car"; describe the
     result, in English). Model: `Lykon/dreamshaper-8-inpainting`. **How
     much may change** (More options) keeps more of the original when lower.
   * **Replace with another picture:** upload a second picture, then
     **Blend it in (AI)** (Paint by Example: the model redraws the area to
     look like your picture, matching light and perspective) or **Paste it
     exactly** (your picture cut to the mask; fill the area or show it whole).
     With **Match the picture's sharpness** (on by default), a sharper or
     higher-resolution picture is toned down to the level of detail just
     around the mask (scaled down and back up until it is no sharper), so it
     blends in; the result line says how much. It never sharpens.
4. **Quality, attempts and checking** (for model edits):
   * **Quality:** *Fast* (Stable Diffusion 1.5 inpainting, about 15 s an
     attempt) or *Best (slower)* (SDXL inpainting: sharper and follows the
     description better; on a 6 GB GPU it runs partly from main memory, so
     an attempt takes about 5-10 minutes here: 526 s measured at the default
     1024 px and 40 steps). Best applies to described changes. In the same
     test, Best's first attempt passed the checker with 9/10 and no halo,
     where Fast needed three attempts to reach 8/10. A smaller working size
     (768) was not reliably faster and looked worse.
   * **Attempts** (default 10, up to 30) and **Check each attempt** (on): a
     *maker-checker* loop. After each attempt a local vision model
     (`qwen3.5:4b` in Ollama) compares the original with the edit and
     answers yes/no: is the requested thing there; did anything else appear
     that nobody asked for; is there a halo, ring or outline; is anything
     distorted; plus a score 1-10. An attempt passes only with no defect in
     a close-up of the edited area *and* in a second look at the whole
     picture, and a whole-picture score of 8 or more. The page redoes the
     edit with the next seed until one passes or the attempts run out; then
     it keeps the one with the fewest defects. Each defect found adds words
     against it to the next attempt's negative prompt. Progress shows live.
     With checking off, every attempt is made and you choose.
   * **Quality first:** with checking on, a try that misses the request or
     scores below **7/10** is thrown away. It does not count as an attempt,
     is never offered to choose from and never becomes the result; the page
     paints again instead, up to **40 tries** per edit (Admin → Images:
     *Lowest score kept*, *Most tries per edit*). If no try reaches 7 by
     then there is no result, only a message saying so. If the checker
     fails twice in a row the run stops rather than let unchecked results
     through.
   * **Clear the area first** (off by default, for model edits): the old
     content is wiped before the new goes in. The edit area grows by 16 px
     (Admin → Images) to catch edges and shadows the mask missed, and is
     filled smoothly with the colours around it, so nothing of the old
     content shows through the soft edge or guides the model when "How much
     may change" is below 1. No extra time. Measured: at full strength the
     models never use what is *inside* the mask (same seed, original vs. the
     area painted magenta: the same result); what can merge is at the edges.
     A model-drawn "empty background" first pass was tried and dropped: SD
     1.5 invented objects (a giant roll, sofa parts) in it.
   * **Results to choose from** (default 1, up to 6): how many of the best
     attempts are shown side by side above the result, each with its verdict
     and **Use this one**. At least that many attempts are made; with the
     checker on, the page keeps going until that many pass (or the attempts
     run out), then offers the best ones.
5. **Generate.** The result shows before/after and the checker's verdict,
   with **Download PNG**, **Try again** (new random seed), **Keep editing
   this** (the result becomes the picture to edit), **All attempts** (each
   with its verdict and **Use this one**) and earlier results. The same seed
   repeats a result.

Measured on this PC (RTX 3050, 6 GB), on 12 Fast attempts graded by eye
(4 clean, 8 with a stray disc, ball, rope, second pot or a halo): the first
checker, which asked only for scores, passed 4 of the 8 bad ones. The
yes/no checker passes none of the 8 bad ones; it is strict, so it also
rejects some clean ones (1 of the 4 passed), which only means more
attempts. A look takes about 8 s, a passing attempt two looks (the vision
model is unloaded after each so the image model has the GPU). A live run
rejected a rope, an unfinished plant and a dotted outline, then passed the
4th attempt: about 2.5 minutes in all.

How it works: only the area around the mask is sent to the model, at its
working size, and the result is blended back with a soft edge, so the rest
of the picture stays exactly as it was. A 6 GB GPU cannot hold a chat model
and an image model together, so Ollama's models are unloaded before each
edit (they reload on the next question); the image model is released after
10 idle minutes. The first edit loads the model (about a minute); later
ones take about 10-40 s.

* **Who:** users with the Images permission.
* **Settings:** Admin → Images: models, steps, guidance, change strength,
  avoid-list (negative prompt), working sizes, context around the mask,
  soft edge, upload limit, unloading Ollama, timeout; default quality and
  the best-quality model, its steps and working size; attempts, results to choose from, clearing first, checking
  on/off, the checker model, the passing score and its timeout.
* **Install (once):** `.\scripts\setup_imagegen.ps1 -Models` in PowerShell
  in the project folder: a separate Python 3.12 environment
  (`.venv-imagegen`, PyTorch for CUDA 12.6) and the two models (about 7 GB
  in `models\huggingface`). The InsightPilot server then starts the image
  service (`imagegen/server.py`, `127.0.0.1:8610`); its log is
  `logs\imagegen.log`.

## Charts in the Power BI report

When you are signed in to the report on the right, every answered question
also puts a visual on the report's "AI Canvas" page, replacing the previous
one. It is built from the checked query plan, not by a model:

* a single total becomes a card; one breakdown becomes a pie (a
  part-of-whole answer with up to six slices, or a question about share,
  split or breakdown), otherwise a column, bar or line chart
  (column-and-line for two measures); two breakdowns use the second as the
  legend; three or more become a table;
* the **Chart type** selector above the report (Auto, Pie, Donut, Column,
  Bar, Line) redraws the latest answer's chart without asking again; pie
  and donut appear when the answer has one breakdown and one measure;
* you can name the chart: add "as a pie chart", "donut chart", "bar chart",
  "column chart" or "line chart" to the question; "create a chart of ..."
  without a type also works (the words are removed before the question is
  checked);
* the answer's filters, including "top N", are applied to the visual so it
  shows the same rows as the table, and the question is its title;
* a calculated ratio (for example units per order) cannot be shown in a
  report visual; the answer says when something was left out.

After changing `frontend/src/index.ts`, rebuild with `npm run build` in
`powerbi_embed_component/powerbi_embed_component/frontend` and copy
`build/index-*.js` over the one in
`.venv/Lib/site-packages/powerbi_embed_component/frontend/build`.

## The data

The Power BI dataset is imported from CSV files in
`L:\Downloads\Saudi_Retail_MVP_PowerBI_Dataset` (synthetic Saudi retail
data, 1 Jan 2021 to 19 Nov 2026, 337,046 sales lines in 120,569 orders).
`scripts/rebuild_sales_data.py` regenerated the sales lines and the
monthly targets on 2026-11-20 (the dimension tables are unchanged) so the
data behaves like a real retailer:
- stores differ up to six-fold, with two openings, a renovation closure, a store losing sales to a competitor, and outage and event days
- uneven years: a COVID tail, a 2023 Q3 slowdown and a soft 2025 summer
- holiday peaks, including pilgrims in Makkah and Madinah
- a rising brand and a falling one, a brand launch, and out-of-stock products
- price and cost changes, bulk and B2B orders
- customers joining and leaving over the years
- targets planned from the previous year: missed in 2021, 2023 and 2025

Run it without `--write` to see a profile of the data it would write.
Earlier generators (`extend_sales_data.py`, `add_history_years.py`,
`rescale_targets.py`) built the previous, much more uniform data. Backups:
the sibling folders ending `_backup_before_rebuild_20261120` (the data
before the rebuild), `_backup_2025_only` and `_backup_before_history`.
Changes to the CSV files reach the app only after
the dataset is refreshed: open the report's `.pbix` in Power BI Desktop,
choose Refresh, then Publish to the same workspace.

**New measures.** After adding or renaming measures or columns in Power BI
Desktop and publishing, run
`.venv\Scripts\python.exe scripts\sync_model_schema.py` to see the
differences and add `--write` to make them available to questions (then
restart the app). Check what a new measure computes first; `--skip "Name"`
keeps one out.

## Acting on an answer (email, Teams, To Do, export)

After a data answer, ask in the chat:

* "Email this to Sara", "send it to me", "share the table with the CFO"
* "Post this to the Teams channel"
* "Create a task for every store below 85%", "remind me to review this by Friday"
* "Save this as Excel", "export the answer to CSV"
* or both at once: "Email net sales by region in 2025 to Layla" (answered
  first, then drafted)

**Emails show the report's chart** above the table. When the email is
drafted, the app reads the points the report visual plots from Power BI
(one read-only query with the visual's own fields and filters,
`src/actions/visual_data.py`) and draws the same chart on this computer
(Pillow):
* the same type: column, bar, line, column-and-line, pie or donut,
  including a type chosen in the chart type selector;
* the same categories, legend (for example one line per store), filters
  and top N;
* Power BI's default colours and sort order, with values shortened
  (412.3K).

If Power BI cannot be reached, the chart is drawn from the answer table.
Answers shown as a table or a card get no picture. You can switch it off
on the card ("Include a chart picture"), and the card's preview shows it.
Alerts draw their chart from the matching rows only.

Or use the **buttons under the latest data answer**: **Email**, **Excel**,
**Reminder** (**To Do task** when tasks go to To Do) and **Teams**. Only
the kinds switched on in Admin → Actions are shown, and only to users with
the Actions permission. A button opens the same draft card as a typed
request. Email starts with no recipient (choose one on the card), Excel
can be switched to CSV, and the reminder has no due date until you set
one.

The assistant drafts the action on a card: recipients, subject, your note,
the attachment, the task list, with a preview of exactly what will be sent.
Fields can be edited. **Nothing happens until you click Approve**, and each
draft runs once. A draft expires after 15 minutes or when you ask a new
question. Recipients come only from the address book, the allowed email
domains, or yourself. The message is built by the app from the checked
answer, never written by the model, and text inside the data can never
start an action. Every draft, approval and result is listed in
Admin → Actions → History (`logs/actions.jsonl`).

Actions are **off by default**. To turn them on: Admin → Actions → Enable,
fill the address book and allowed domains. Export works straight away
(files go to `exports\`). Teams needs a Workflows webhook address for the
channel (Teams: channel ⋯ → Workflows → *Post to a channel when a webhook
request is received*).

Email can go out two ways (Admin → Actions → Email):

* **My own email account (SMTP)**, for example Gmail: enter the address and
  an *app password* (Google Account → Security → 2-Step Verification → App
  passwords; not your normal password). It is stored encrypted. "Send a test
  email to myself" checks it. "Email this to me" goes to this account.
* **Microsoft 365 mailbox (Graph)**: needs `Mail.Send` (delegated, admin
  consent) on the app registration **and an Exchange Online mailbox** on
  the signed-in account; a Power BI-only account has none.

Tasks are either **calendar reminders** (an `.ics` file saved with the
exports; open it to add the reminders to Outlook, Google or Apple Calendar)
or **Microsoft To Do** (`Tasks.ReadWrite` and an Exchange mailbox). Design
and rules: `docs/AGENT_ACTIONS_PLAN.md`.

## Alerts

The bell next to the gear (Admin page permission) opens **Alerts**: a data
question checked every day at a set time, with an email when the answer
meets a condition.

* **An alert** has:
  * a name;
  * a question ("Target achievement % by store this month");
  * a condition ("below 80%", "above 100000", "at least 95%"; empty means
    send the answer every time, as a scheduled report);
  * a time and days (Sunday to Thursday by default);
  * recipients from the address book, or "me".
* **When it runs**, the question is answered like a chat question, read-only.
  If rows meet the condition, one email goes out with only those rows, the
  chart and (optionally) the rows as Excel. If nothing matches, nothing is
  sent.
* **Test (no email)** shows what would be sent. **Run now** checks and
  sends at once. Every check is listed under **History**
  (`logs\alerts.jsonl`); alerts are stored in `config\alerts.json`.
* **Creating the alert is the approval;** later emails go without a card.
  Each email is still checked like a chat action: address book or allowed
  domains, the sending account, and the daily email limit, which it shares
  with chat emails.
* **Checked every minute** by a small worker process
  (`scripts\alerts_worker.py`). It starts and stops with the app, so alerts
  run even when nobody has the app open. If the computer is off at an
  alert's time, the alert runs when the app is next running that day. The
  Alerts page warns if the worker is not running; its output is in
  `logs\alerts_worker.log`.

## Evaluation dashboard

The chart button next to the gear (or <http://localhost:8501/?view=evaluation>)
shows how often each assistant answers correctly on its fixed question set:
headline scores, pass rate by question group (Power BI) or from search to
cited answer (Documents), the trend across runs, plain-language insights,
and the failed questions. **Rerun evaluation** runs a set again in the
background with the current settings (several minutes, one at a time) and
adds the result as a new run. Methods and caveats: `docs/EVALUATION.md`.

## Admin settings

The gear button next to "New chat" (or <http://localhost:8501/?view=admin>)
opens the Admin page. Saved changes apply to the next question; no restart
is needed.

| Tab | What you can change |
|---|---|
| **Models** | Which assistant answers; the planner model and, separately, the verifier model. Each can be a local Ollama model, any OpenAI-compatible API (OpenAI, OpenRouter, Groq, Gemini, LM Studio ...) or Anthropic Claude. Per model: name, service address, API key, timeout, output-token limit, temperature, top-p, seed, context window and keep-loaded time (Ollama), JSON mode, token-limit parameter and reasoning effort (OpenAI-compatible), effort and refusal fallback (Claude). A Test button sends one tiny request. |
| **Answer checks** | Refuse data-changing requests, the one-time repair turn, the answerability check and its two triggers, what happens when the verifier's reply is unusable, rows shown per answer. |
| **Power BI** | Dataset, workspace, sign-in account, the report and page shown on the right, timeout. |
| **Interface** | Starter questions, chat panel height, whether the query plan and DAX are shown, whether a chart of each answer is added to the Power BI report. |
| **Voice** | Auto-send, speech model and spoken language (English, Arabic or detected). |
| **DBChat** | The DBChat page: database address, password, row and time limits, notes for the model; Ollama address, model, temperature, context window, keep-loaded time, timeout, tool rounds, rows the model reads; example questions, steps and SQL editor on or off. Test the connection. |
| **Documents** | Everything on the Documents page: PDF folder and subfolders; search and answer models and Ollama address; answer temperature, context window, keep-loaded time, timeout, the answer instructions (system prompt) and the not-found reply; passages per answer, candidates, minimum relevance, keyword search, fusion constant; follow-up memory; passage size and overlap, minimum text per page, header/footer detection, embedding batch and timeout, indexing on page open; example questions, passages and PDF buttons under answers, read aloud and its speed. Settings that change the index rebuild it automatically. |

Things to know:

* Settings are saved in `config\settings.json`. API keys are saved
  separately in `config\secrets.bin`, encrypted for your Windows account.
  Neither file is committed.
* The accuracy measured in `docs/EVALUATION.md` applies only to the default
  settings. The page tells you when you have moved away from them, and
  "Reset all to defaults" brings them back.
* With a cloud model, each question and the data model's table, column and
  measure names (plus sample column values) are sent to that provider and
  billed per use. Query results are never sent to any model.
* A chat subscription (ChatGPT Plus, Claude Pro) does not include API
  access; you need an API key from the provider's developer console.
* The page has no password. The app is only reachable from this computer.

## Asking by voice

Click the microphone in the question box, ask your question, and stop the
recording. InsightPilot writes what it heard into the box; check it and
press Enter. The first time, the browser asks for permission to use the
microphone.

Speech is turned into text on this computer (whisper.cpp). Questions can
be asked in English or Arabic (Modern Standard or Saudi dialect, mixed
with English names such as "Net Sales"): the language is detected for
each question, or fixed under Admin settings (gear button) → Voice. The
default model, `medium-q5_0`, is downloaded into `models\` on first use
(540 MB) and takes about 6 seconds per question on this computer's CPU
(3 seconds with the language fixed). The English-only `base.en` (141 MB,
about 1 second) cannot hear Arabic. To send spoken questions without the review step,
switch on auto-send in the same place.

Arabic questions, spoken or typed, are translated to English before they
are answered (`src/arabic.py`): dataset names, Arabic digits and Hijri
dates ("رمضان ١٤٤٦" → Ramadan 2025) are converted in code, the rest by
the reading-step model, and the answer shows the English it was read as.
Switch it off under Admin → Pipeline → "Accept questions in Arabic".

## One-time setup

In PowerShell, from the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\Install-InsightPilot.ps1
```

This registers a scheduled task named `InsightPilot` that starts the server
hidden at every sign-in and restarts it if it exits, creates the shortcuts
above, and starts the server. Run it again if you move or rename the project
folder. `scripts\Uninstall-InsightPilot.ps1` removes the task and shortcuts.

Requirements: the `.venv` Python environment, [Ollama](https://ollama.com)
with `qwen2.5-coder:7b`, and the `ENTRA_TENANT_ID` / `ENTRA_CLIENT_ID`
environment variables for Power BI sign-in.

## Why a sign-in task and not IIS or a Windows service

* Power BI access uses your own sign-in, stored encrypted for your Windows
  account. A service or IIS application pool runs as a different account and
  cannot read it.
* The sign-in redirect is registered for `http://localhost:8501`, which is
  the address the app already serves.
* The app is a Streamlit (Python, WebSocket) server. IIS could only sit in
  front of it as a reverse proxy, and something would still have to keep the
  Python process alive.

## Troubleshooting

* **Two Microsoft accounts.** The report panel always opens Microsoft's
  account chooser, with the account the app's answers use (Admin → Power BI
  → Sign-in account, or the saved sign-in) suggested. After loading, the
  panel says which account it is signed in as and warns if it differs.
  "Use a different account" next to the status reopens the chooser.
* Logs are in `logs\`: `server.log` (starts, stops, restarts),
  `app.err.log` and `app.out.log` (the app itself).
* "Local model offline" in the header means Ollama is not responding. The
  server tries to start it; otherwise start Ollama and ask again.
* Agent selection: the background server uses the local structured pipeline
  (`INSIGHTPILOT_AGENT=structured`). Running `python -m streamlit run
  src/main.py` by hand without that variable uses the original Azure AI
  Foundry agent.

## Development

```powershell
.venv\Scripts\python.exe -m pytest tests -q
```

Evaluation method and measured results: [`docs/EVALUATION.md`](docs/EVALUATION.md).

**Report panel component** (`powerbi_embed_component/`). The app runs an
installed copy, and its built JavaScript is not in git. After changing
`frontend/src/index.ts`:

```powershell
cd powerbi_embed_component\powerbi_embed_component\frontend; npm run build; cd ..\..\..
Remove-Item -Recurse -Force powerbi_embed_component\build -ErrorAction SilentlyContinue
.venv\Scripts\python.exe -m pip install --no-deps --force-reinstall .\powerbi_embed_component
```

Then check that `.venv\Lib\site-packages\powerbi_embed_component\frontend\build`
holds exactly one `index-*.js`, restart the app and reload the browser with
Ctrl+F5.
