# Sync — a PM's PM, living inside Slack

**Sync is an AI agent that acts like a great project manager embedded in your team's Slack.** It quietly watches the channels it's added to, understands what people *commit to*, *decide*, and *depend on*, checks those claims against reality, and makes sure nothing important is forgotten, contradicted, or dropped between people or teams — always leaving a human in control.

Built for the **Slack Agent Builder Challenge** (New Slack Agent track).

---

## The problem

In every growing company, the most expensive failures don't come from people not working hard — they come from things falling through the cracks between people:

- A sales rep promises a customer a feature by a date the product team never agreed to.
- Two teams quietly assume different launch dates for the same project.
- A hot lead goes cold because a follow-up slipped.
- A commitment made in one channel contradicts a decision made in another, and nobody notices until it's too late.

A great project manager catches these things early. But great PMs are expensive, don't scale, and can't read every message in every channel. **Sync does exactly that job, continuously, for the whole team.**

---

## What makes a great PM — and how Sync embodies it

Sync was designed by asking a simple question: *what do the best project managers actually do?* Each core PM quality is built into the product.

1. **Tracks every commitment so nothing slips.** Sync detects commitments, decisions, and dependencies the moment they're said, and keeps them in one place.
2. **Surfaces risks early.** It flags risky promises *before* they become fires — especially anything customer-facing or high-stakes.
3. **Prevents overcommitment.** When someone promises something that conflicts with reality, Sync catches it and suggests safer wording — diplomatically.
4. **Keeps a single source of truth.** A live ledger of every open commitment, what's at risk, and what's overdue, always current.
5. **Escalates by stakes, not panic.** It nudges gently first and only escalates to managers when stakes are high — it doesn't cry wolf.
6. **Keeps humans in control and stays transparent.** Sync *recommends*; it never acts on its own. Every action is logged and you can always see the evidence behind a flag.
7. **Understands the business context.** It checks claims against *your* roadmap, *your* policies, and *your* team structure — not generic assumptions.

On top of those seven, Sync also includes three "senior PM" capabilities:

8. **Prioritizes ruthlessly** — ranks what to handle first by risk, urgency, and stakes.
9. **Synthesizes trends over time** — "where is risk concentrated this week?"
10. **Sends proactive updates** — scheduled per-team digests so people stay informed without asking.

---

## How it works (the loop)

1. **Reads** messages in the channels it's been invited to (live, in real time, via Slack Socket Mode).
2. **Detects** three kinds of items — *commitments, decisions, dependencies* — and classifies and risk-scores each one using a local AI model.
3. **Verifies** risky or checkable claims against evidence: the company roadmap, GitHub, Jira, and past Slack history.
4. **Flags contradictions** across channels and **routes dependencies** to the team that owns them.
5. **Posts interactive cards**, maintains a living **Ledger canvas**, and **reminds/escalates** by stakes — with a human always confirming before anything happens.

---

## Feature tour — and what each one proves

| Capability | What it does | Where you see it |
|---|---|---|
| **Catches overpromises** | Detects a risky promise, checks it against the roadmap, flags conflicts, and suggests safer wording | The Sync card under a flagged message |
| **Single source of truth** | A live Ledger canvas: Active / Waiting / Worth-checking / Overdue / Conflicts / Done | The "Sync Ledger" canvas tab |
| **Cross-team conflict detection** | Spots when two messages give conflicting answers (e.g. two different dates for the same deliverable) | The "Conflicts" section of the ledger |
| **Escalation by stakes** | Nudges the owner, then escalates to managers only when stakes are high or things go unaddressed | DMs / channel nudges, tiered |
| **Company context** | You give Sync your company name, roadmap, policies, and vocabulary; it verifies against them | `/sync company` modal + roadmap config |
| **Prioritization** | Ranks open items by risk + overdue + stakes, with a plain-English reason for each | `/sync priorities` and the App Home dashboard |
| **Trend synthesis** | Summarizes patterns over time — overdue counts, where risk is concentrated | `/sync trends` and the App Home dashboard |
| **Scheduled digests** | Posts a per-team digest on a daily/weekly cadence | Configurable; posts to each team's channel |
| **Human-in-control** | Confirm / Edit / Reassign / Set status / Dismiss / Escalate buttons on every card | The interactive cards |
| **Transparency / audit** | Every action is logged; you can ask why something was flagged and see the evidence | `/sync audit` + App Home transparency block |
| **Operational health** | A quick status check of the whole system | `/sync health` |

### Slash commands
`/sync status` · `/sync overdue` · `/sync risky` · `/sync mine` · `/sync digest` · `/sync priorities` · `/sync trends` · `/sync health` · `/sync audit` · `/sync company` · `/sync setup` · `/sync scan` · `/sync link`

---

## Architecture

- **Language:** Python 3.12+
- **Slack:** Bolt for Python, in **Socket Mode** (no public URL needed)
- **AI model:** a **local** model — **Qwen2.5-14B-Instruct** — run via **LM Studio** over an OpenAI-compatible API. *No message data ever leaves the machine; nothing is sent to any cloud AI service.*
- **Storage:** local **SQLite** (`sync.db`) — items, contradictions, team registry, company profile/roadmap, and the audit log
- **Evidence sources:** company roadmap (config), GitHub, Jira, and Slack history via **Real-Time Search (RTS)**
- **Scheduling:** APScheduler (escalation scans + scheduled digests)

### Reliability
Every AI call that must return structured data is validated against a schema and retried once; on a second failure Sync degrades safely — no crash, and no false flag.

---

## Privacy & safety

- **Local-only AI.** Message content is analyzed by a local model; it never goes to an external cloud.
- **Opt-in per channel.** Sync only reads channels it's been explicitly added to. It never reads DMs between other users.
- **Secret redaction.** Sensitive strings (API keys, card numbers) are stripped *before* anything is sent to the model, stored, or rendered.
- **No autonomous actions.** Sync never posts as a user, edits a message, or writes to GitHub/Jira without a human button click.
- **Full audit trail.** Every action is logged and inspectable via `/sync audit`.
- **Permission model.** Only an item's owner or a team manager can confirm, complete, or reassign it.

---

## Honest scope: prototype vs. production

Sync is a **working prototype**, and the distinction between what's real and what's planned matters:

**What is fully real and live:**
- Message reading, commitment/decision/dependency detection, risk scoring
- Verification logic, contradiction detection, dependency routing
- Escalation, the ledger, interactive cards, prioritization, trends, digests, audit log
- Real-time reaction to messages, and Slack-history search via RTS

**What is mocked or simplified for the prototype:**
- **GitHub & Jira** run against **mock data** (`SYNC_USE_MOCKS=true`). The integration and verification logic is real; it reads canned fixtures rather than a live account. The architecture is built to swap in live API clients.
- **Single workspace.** Sync is designed for one Slack workspace; multi-workspace/multi-tenant is not built.
- **Roadmap loads at startup.** Editing the roadmap config is picked up on the next restart (the `/sync company` profile updates live). Live auto-sync from a roadmap tool is a roadmap item.
- **Local storage.** Memory lives in a local SQLite file; a production deployment would use a hosted database.

This honesty is deliberate: Sync is a complete, working proof of the idea, architected so the mocked pieces can be replaced with live connections.

### Roadmap (what's next)
- Live GitHub / Jira / roadmap-tool (e.g. Productboard, Confluence) integrations
- Hosted deployment + Slack Directory listing so any workspace can install it
- Multi-workspace support, encryption at rest, SSO/RBAC
- Live roadmap auto-sync (no restart needed)

---

## Running it locally

> Sync runs on your own machine and connects to your own Slack workspace using your own tokens. There is no hosted version; when the app process is stopped, Sync is off. Others experience Sync via a live screen-share or the demo video — not by installing it.

### Prerequisites
- Python 3.12+
- [LM Studio](https://lmstudio.ai/) with a model loaded (default: `qwen2.5-14b-instruct`), serving on `http://localhost:1234/v1`
- A Slack workspace where you can install an app (a Slack developer sandbox works)

### 1. Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure
Create a `.env` file (see `.env.example`) with your Slack tokens and settings:
```
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
SLACK_SIGNING_SECRET=...
SLACK_USER_TOKEN=xoxp-...          # required for RTS (Slack-history search)
LLM_BASE_URL=http://localhost:1234/v1
LLM_API_KEY=lm-studio
LLM_MODEL=qwen2.5-14b-instruct
SYNC_LEDGER_CHANNEL=C...           # the channel for the workspace ledger
SYNC_DEFAULT_TIMEZONE=UTC
SYNC_DB_PATH=./sync.db
SYNC_USE_MOCKS=true
```

### 3. Slack app setup
- Create a Slack app (Socket Mode enabled).
- Add the bot scopes: `chat:write`, `chat:write.customize`, `commands`, `channels:history`, `groups:history`, `channels:read`, `groups:read`, `reactions:read`, `reactions:write`, `users:read`, `usergroups:read`, `app_mentions:read`, `im:write`, `canvases:read`, `canvases:write`, `assistant:write`.
- Subscribe to events: `message.channels`, `message.groups`, `reaction_added`, `member_joined_channel`, `app_home_opened`.
- Install to your workspace and **invite the bot to the channels you want it to watch** (`/invite @Sync`).

### 4. Run
```bash
.venv/bin/python app.py
```
Then add Sync to a channel and start talking — or open the App Home tab to see the dashboard.

---

## Demo: the Acme deal

The demo follows one story — a B2B SaaS company ("Vela") closing a $480K deal with Acme Corp — across three acts, each showing a different Sync superpower. It's driven by a simulation engine (`python -m demo.play`) that plays a realistic team conversation across the channels. **The conversation is scripted (like any demo), but Sync's analysis of it is completely real and live** — every flag and verdict is the model genuinely reasoning about the message, not a pre-baked result.

- **Act 1 — The Save (`#deal-acme`):** A rep promises "SSO by June 30." Sync checks it against the roadmap (which says Q4), flags it as **Contradicted**, and suggests safer wording — stopping a deal-killing overpromise.
- **Act 2 — The Catch (`#demand-gen`):** A hot lead is about to go cold. Sync escalates with an urgent nudge so the follow-up actually happens.
- **Act 3 — The Misalignment (`#engineering` vs `#deal-acme`):** Sales commits to "live by July 20"; engineering says "not until August 15." Sync catches the cross-team conflict before it reaches the customer.

### Running the demo
```bash
# Terminal 1 — the app (leave running):
.venv/bin/python app.py

# Terminal 2 — play the demo:
.venv/bin/python -m demo.play --reset
```
The `--reset` clears prior demo data first, then plays all three acts. Use `--act act1-save` to play a single act, or `--dry-run` to preview without posting.

---

## Project structure

```
app.py                 # entry point: events, pipeline, scheduler
config.py              # environment + settings
llm.py                 # local-model client (OpenAI-compatible)
core/                  # detection, verification, contradiction, risk,
                       #   routing, escalation, prioritization, trends,
                       #   dedupe, mutes, redaction, audit, company context
listeners/             # Slack handlers: messages, commands, actions, events, home
integrations/          # Slack client, canvas, GitHub, Jira, RTS search
slack/                 # cards, ledger digest, App Home, display formatting
models/                # item, team, contradiction, company data models
store/                 # SQLite persistence + migrations
prompts/               # detection / verification / contradiction prompts
demo/                  # the demo simulation engine + Vela script
tests/                 # full test suite
```

---

## Status

All core features and the three "senior PM" capabilities are built and verified end-to-end, with a full passing test suite. Sync is a complete, working prototype demonstrating an AI agent that does the job of a great project manager — inside the tool teams already live in.
