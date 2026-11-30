# AI Meeting Scheduler Agent

An LLM agent that reads meeting-request emails, finds the earliest slot when everyone is free in Google Calendar, creates the event with a Google Meet link and drafts the confirmation reply. No manual work needed.

**Stack:** Python · FastAPI · Pydantic · Groq (LLaMA 3.3 70B, tool calling) · Google Calendar & Gmail APIs · n8n

## How it works

```
Gmail inbox ──► gmail_poller.py ──► POST /api/agent/process
                                         │
                         LLM agent (tool-calling loop, max 8 steps)
                                         │
        parse_meeting_intent → check_calendar_availability → schedule_meeting → compose_reply
                                         │
                       Google Calendar event + Meet link + invitations
```

The same backend supports **two orchestration modes**:

1. **Autonomous agent** (`POST /api/agent/process`): the LLM decides which of four tools to call and in what order. A typical request finishes in 4 iterations. A Gmail poller feeds new emails to the agent and tracks processed IDs so nothing is handled twice.
2. **n8n workflow** (`n8n_workflow.json`): a 7-node visual workflow calls three endpoints step by step (parse → availability → schedule) and branches when an email is not a meeting request.

Both modes share the same availability and scheduling services, so no logic is duplicated.

## Engineering highlights

- **Structured LLM output:** email text is parsed into a validated Pydantic model (intent, participants, preferred dates, duration). A regex strips any markdown fences the LLM adds, which removed random parsing failures.
- **Availability engine:** generates 30-minute candidate slots inside working hours (America/Bogota), skips past slots, then removes overlaps with Google FreeBusy. Slots are sorted earliest first.
- **Race-condition guard:** re-checks FreeBusy for the chosen slot right before booking and moves to the next slot if it was taken.
- **Agent guardrails:** explicit "use the first slot" instruction plus a recommendation field, duplicate-booking detection, error feedback so the agent can retry a bad tool call, and an iteration cap.
- **Input validation:** filters names that are not valid email addresses before calling Google, which would otherwise reject the whole request.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | Health check (AI and calendar configured?) |
| POST | `/api/parse-email` | Parse an email with the LLM |
| POST | `/api/availability` | Find free slots for the participants |
| POST | `/api/schedule` | Create the calendar event and send invitations |
| POST | `/api/agent/process` | Autonomous agent: full flow from one email |

Interactive docs are available at `/docs` (FastAPI OpenAPI UI) once the server is running.

## Run it locally

Requirements: Python 3.11+, a Groq API key (free tier), and optionally a Google Cloud project with the Calendar and Gmail APIs enabled and OAuth credentials saved as `credentials.json`. Without Google credentials the app runs in demo mode.

```bash
pip install -r requirements.txt
cp .env.example .env        # add your GROQ_API_KEY
uvicorn app.main:app --reload
python gmail_poller.py      # optional: autonomous mode from your inbox
python test_api.py          # sample requests against the API
```

For n8n mode, import `n8n_workflow.json` into n8n and point the HTTP Request nodes at your server (for example through ngrok).

Secrets (`.env`, `credentials.json`, OAuth tokens) are git-ignored and never committed.

## Known limitations

- Google FreeBusy only sees calendars shared with the account or in the same Workspace domain, so external participants can appear always free.
- The reply email is composed but not sent (read-only Gmail scope on purpose).
- Single calendar account; production would use per-user OAuth or a service account with domain-wide delegation.

Full write-up: [DOCUMENTATION.md](DOCUMENTATION.md)

**Author:** Carlos Eduardo López Urbais
