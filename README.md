# AI Agency Life Simulator

Give a simulated AI agency a real task ("Build a Bible web app", "Research the market for Bible apps",
"Grow the social media page for a Bible app"). An orchestrator plans the work. Up to 30 specialist agents in
10 sectors then do it with the Claude API, while they live their days in a small 2D city: they wake up, eat
breakfast, drive to the office, work, take lunch, drive home, eat dinner and sleep, through day and night
and four seasons.

**Safety rule:** nothing is ever posted or sent outside the app unless you approved that exact item. This
is enforced in the backend publish function (`app/publishing.py`), not only in the UI, and is covered by
automated tests.

## Setup

Requires Python 3.10+ and a modern browser.

```bash
cd agency-sim
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...                    # Windows: set ANTHROPIC_API_KEY=...
python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

Without `ANTHROPIC_API_KEY` the app starts in **dry-run mode**. Dry-run mode makes no Claude API calls,
publishes only to the built-in fake platform, and produces sample outputs, so you can try the whole flow,
including the post queue, for free. Turn dry run off in **Settings** once your key is set.

Run the tests (they never call the API or a real platform):

```bash
python -m pytest -q
```

## Hosting it online

To run it on a server (for example a Hostinger VPS) with a password and HTTPS, see **[HOSTING.md](HOSTING.md)**.
Setting `AGENCY_PASSWORD` turns on the sign-in page; the Docker setup requires it.

## Configuration

Everything below is in **Settings** in the app and is saved in `data/agency.db`.

| Setting | Default | Notes |
|---|---|---|
| API key | `ANTHROPIC_API_KEY` env var | Never stored by the app. Restart after setting it. |
| Dry run | on if no key | No API calls; publishing goes to the fake platform only. |
| Model for orchestrator, sector leads and code | `claude-opus-5-5` | Env `AGENCY_MODEL_LEAD` sets the initial value. |
| Model for other specialists | `claude-sonnet-5-5` | Env `AGENCY_MODEL_SPECIALIST`. |
| Effort | `high` (leads), `medium` (specialists) | low, medium, high, xhigh, max. Higher means better but slower and costlier. |
| Spending limit | $5 per project; optional global limit | The run pauses and asks before a job would exceed it. |
| Live web search | off | Lets research, product, marketing, sales and finance agents search the web (about $0.01 per search). Sources are listed in the output. |
| Run all automatically | off | Skips sector approval pauses. **Never skips post approval.** Plan approval is still required. |
| Work hours | 09:00 to 17:00 | Each agent's `work_offset_min` shifts their own day. |
| Weekends off | on | Agents stay home Saturday and Sunday, so no work progresses then. |
| Days per season | 7 | |
| Simulation speed | Normal (1 real second = 1 simulated minute) | Pause, Normal, 10x, 60x and 240x in the top bar. |

Paths can be changed with the environment variables `AGENCY_DATA_DIR` (database, generated projects, media),
`AGENCY_AGENTS_FILE` and `AGENCY_SECRETS_DIR`.

### Agents

All 31 agents are in **`agents.yaml`**: the orchestrator plus 3 agents in each of 10 sectors, with one lead
per sector. Each has a name, sector, role, system prompt, workload (the most tasks it can hold at once),
home, office, daily schedule and lead flag. Edit the file and restart, or use **Agents > Edit** in the app,
which writes back to the file.

## Connecting social media accounts

Open **Settings > Social media accounts**. The app signs in once to verify the credentials, then stores
them in your OS keychain (via `keyring`), or if no keychain is available, in
`~/.agency_sim/credentials.json` with owner-only permissions (0600). Credentials never go into the
database, the source code, logs or API responses.

- **Mastodon:** on your instance go to Preferences > Development > New application. Give it the scopes
  `write:statuses`, `write:media` and `read`, then copy "Your access token". Enter your instance URL
  (e.g. `https://mastodon.social`) and the token.
- **Bluesky:** go to Settings > Privacy and security > App passwords > Add app password. Enter your
  handle (e.g. `name.bsky.social`) and the app password. Never use your main password.

A **Fake platform (test)** account always exists. Posts to it are saved locally and viewable at `/fake/<id>`.

## Using it

1. Type a task and press **Send to orchestrator**. This creates a project if you have none. Use **New project**
   for separate projects with their own spending limits.
2. The orchestrator writes a plan: task type, the sectors and agents it needs in order, what each will do, the
   deliverables, whether posts will be proposed, and an **estimated cost**. Review it from the orange
   approvals box. You can edit goals and instructions, reorder or remove sectors, add or remove agents, change
   steps and output types, ask for a new plan, cancel, or **Approve plan and start**.
3. Agents work only while they are at their office during work hours. Watch them in the city and on the
   **Timeline**, which shows each sector and agent with its status (idle, queued, working, waiting for
   approval, done, redo), progress, load against workload, and the handoffs between sectors.
4. Sectors work one at a time. Within a sector, agents with the same `step` work in parallel, and later
   steps see earlier teammates' work. The sector lead then combines everything into one deliverable, which
   waits for you: **Approve and hand off**, edit it, or redo the sector with notes. You can also open any one
   agent's output to approve, edit or redo just that one.
5. Social media tasks put each proposed post in the **post approval queue** (the approvals box and the Posts
   tab). Each post shows the platform, account, exact text, hashtags, media, time and the agent who wrote it.
   You can approve for its time, approve and publish now, edit (including the account, time and an
   image or video), reject with notes (the agent revises it and asks again) or reject outright.
6. Approved posts publish on **real** time: immediately, or at the approved date and time. The **Publishing log**
   lists every attempt with its time, platform, link to the live post and the approval it was based on.
   Failures are shown with the error and are never retried silently.
7. **Outputs** has the final combined report and every deliverable, plus downloads: the code project as a zip
   (code is in `code/` with its own README), the report in Markdown, the posts as CSV (date, platform,
   caption, hashtags, approval status), and a printable view you can save as PDF.
8. Follow-up tasks in the same project (e.g. "now create the launch social media plan") get the project's
   earlier approved outputs, including earlier code, as context.

Projects, tasks, outputs, posts, approvals, the log and the simulation clock are stored in SQLite and survive
restarts. Work that was in progress when the app stopped is restarted when the agent is next at the office.

## How the approval rule is enforced

`publishing.publish()` refuses a post unless all of these hold:

- publishing is not paused;
- the post's status is `approved`;
- an approval record exists whose content hash matches the post's current platform, account, text,
  hashtags, media and scheduled time;
- the approved time has arrived.

Any edit, by you or by an agent, sets the post back to `needs_approval` and revokes its approvals. Plan and
sector approvals, and "run all automatically", never create post approvals. A post is claimed atomically
before it is sent, so it can't be published twice. In dry-run mode real platforms are never called. See
`tests/test_publishing.py`.

## Design decisions

- **Architecture.** A Python FastAPI backend with SQLite. Three background loops: the simulation clock,
  the work engine (driven by simulated time) and the publisher (driven by real time). Agents are
  configuration plus computed state: an agent's activity is a pure function of its schedule and the clock.
  Only work jobs, planning and the final summary call Claude.
- **City rendering.** A plain HTML canvas with no build step or game library. The scenery is drawn once per
  season into an offscreen canvas, so each frame only draws cars, people, lighting and weather. This stays
  smooth with all 31 agents. The server sends each driving agent's road path and start and end times, and
  the browser moves the car between polls. A 2D top-down view, as specified.
- **Work and time.** A job's API call starts when the agent sits down to it at the office. The result is
  delivered once the agent has also spent the job's simulated time on it (about 2 hours for a document, 4
  hours for code, 1.5 hours for a lead to combine). At high speeds the engine advances in 15-minute steps,
  so lunch and evenings are never counted as work. Planning runs as soon as you submit a task, so you don't
  wait for the orchestrator's office hours.
- **Models.** Claude Opus 5.5 for the orchestrator, sector leads and anything that writes code, where
  quality matters most. Claude Sonnet 5.5 for other specialists, at lower cost. Both use adaptive thinking
  and streaming. Server-side refusal fallback is enabled, so if a safety classifier declines a request the
  API retries it on a suitable fallback model. Both models can be changed in Settings.
- **Platforms.** Mastodon and Bluesky. Both have free, official, well-documented posting APIs with personal
  tokens or app passwords, and no app review. X's API is paid, and Instagram and Facebook require Meta app
  review and a business account. More platforms can be added as modules in `app/platforms/`.
- **Code output.** Engineers write complete files in a simple delimited format that the app parses. Files
  are merged in step order, and the lead's integration pass and Security's fixes override earlier
  versions. Files are written to disk only when you approve the sector.
- **Posts** enter the queue when you approve the Social Media sector, so posts from a version you sent
  back never appear. If the lead finalised the post list, the posts are attributed to the lead.
- **Research without web search** is labelled as based on Claude's own knowledge. Agents are told never to
  invent sources.

## Known limitations

- Not yet tested against the live Claude API or a real Mastodon or Bluesky account. The real API path is
  tested with the SDK mocked, and the platform clients follow the official APIs. Before relying on it,
  run one cheap task with your key and connect a test account.
- Cost estimates are approximate (shown as a range). Actual cost is tracked from API usage and shown
  next to the estimate.
- Generated code quality depends on the model. The app does not run the generated project's tests itself.
  Run them locally from the zip.
- Redo is available for a sector waiting for approval and for individual agents in the current sector.
  To change an already approved sector, give a follow-up task.
- Agents do not generate images. Posts include a media idea, and you can attach your own image or video in
  the queue.
- Metrics (likes, reposts, replies) can be pulled for published posts with the button in the Posts tab.
  They are not yet fed back to the analytics agents automatically.
- Single user. Locally there is no login; online (see HOSTING.md) one password protects everything.
