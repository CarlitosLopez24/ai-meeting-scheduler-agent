# Automated Meeting Scheduling Integration

**Author:** Carlos Eduardo Lopez — lcarlose@unbosque.edu.co
**Date:** March 2026

---

## What this project does

This is a backend system that automates meeting scheduling from emails. The idea is simple: someone sends you an email asking for a meeting, and the system reads it, figures out when everyone is free, creates a Google Calendar event, and sends the invites. No manual work needed.

I built it with Python (FastAPI) and integrated it with Google Calendar and Gmail. For the AI part — understanding what the email is actually asking for — I used Groq's free API with the LLaMA model.

---

## How it works (the flow)

The end-to-end process goes like this:

1. An email arrives in Gmail
2. The system reads the email and uses AI to figure out: is this a meeting request? Who should attend? When do they want to meet?
3. It checks Google Calendar to find when everyone is actually available
4. It picks the earliest free slot that works
5. It creates the calendar event, adds a Google Meet link, and sends invitations to all participants

I implemented two different ways to run this flow, which I'll explain below.

---

## Two orchestration modes

### Mode 1: n8n workflow (step by step)

In this mode, an n8n Cloud workflow controls the process. It calls three separate API endpoints on my FastAPI server, one after the other:

- `POST /api/parse-email` — sends the email text, gets back structured data (intent, participants, dates, etc.)
- `POST /api/availability` — sends the participant list and date range, gets back a list of free time slots
- `POST /api/schedule` — sends the chosen slot and participant info, creates the calendar event

n8n acts as the orchestrator here. It decides what to do based on each response — for example, if the email is not about a meeting, it skips the scheduling steps and just responds. The workflow has 7 nodes total: webhook trigger, parse, decision branch, availability check, schedule, and two response nodes.

Since n8n Cloud runs on the internet and my FastAPI server runs locally, I used ngrok to expose localhost:8000 with a public URL.

### Mode 2: Autonomous AI agent

In this mode, a single endpoint (`POST /api/agent/process`) handles everything. Instead of n8n calling each step, an AI agent decides on its own which tools to use and in what order.

The agent has access to 4 tools (defined as functions in the OpenAI tool-calling format):
- `parse_meeting_intent` — analyze the email content
- `check_calendar_availability` — query the calendar
- `schedule_meeting` — create the event
- `compose_reply` — write a confirmation email

The agent runs in a loop (max 8 iterations). Each iteration, the LLM picks a tool, I execute it, return the result, and the LLM decides the next step. For a typical meeting request, it goes: parse → check availability → schedule → compose reply. Done in 4 iterations.

To trigger this mode automatically, I built a Gmail poller (`gmail_poller.py`) that checks the inbox every 30 seconds. When it finds a new unread email, it sends it to the agent endpoint. It keeps track of processed email IDs in a JSON file so it doesn't process the same email twice.

---

## Project structure

```
meeting-scheduler/
├── app/
│   ├── main.py              # FastAPI app, all routes
│   ├── config.py             # Settings (env vars, timezone, working hours)
│   ├── schemas.py            # Pydantic models for requests/responses
│   └── services/
│       ├── email_parser.py   # AI email parsing (n8n mode)
│       ├── availability.py   # Slot generation + Google FreeBusy
│       ├── scheduler.py      # Google Calendar event creation
│       └── agent.py          # Autonomous AI agent (tool-calling loop)
├── gmail_poller.py           # Gmail inbox monitor for agent mode
├── n8n_workflow.json         # Exportable n8n workflow
├── credentials.json          # Google OAuth credentials (not in git)
├── token.json                # Google Calendar token (not in git)
├── gmail_token.json          # Gmail token (not in git)
├── requirements.txt          # Python dependencies
└── .gitignore
```

The services folder is the core of the application. Both orchestration modes use the same `availability.py` and `scheduler.py` — I didn't duplicate logic. The `email_parser.py` is only used by the n8n mode (the agent does its own parsing internally through tool calls). The `agent.py` is only used by the autonomous mode.

---

## Tech stack and why I chose each piece

**FastAPI** — I needed an async Python web framework. FastAPI is fast, has automatic OpenAPI docs, and Pydantic validation out of the box. It also handles async well, which matters because I'm making external API calls to Google and Groq.

**Groq API (LLaMA model)** — I needed an AI provider for email parsing and the agent's decision-making. Groq offers a free tier with good rate limits, and it supports tool-calling (function calling) which is what the agent mode relies on. I used `llama-3.3-70b-versatile` — it's good enough for this task and responds fast.

**Google Calendar API** — For checking availability (FreeBusy endpoint) and creating events. I used OAuth 2.0 with offline access so the token refreshes automatically.

**Gmail API** — For the poller that watches the inbox. Read-only scope, just needs to list and fetch messages.

**n8n Cloud** — For the visual workflow mode. I chose Cloud over self-hosted because setting up n8n locally had compatibility issues with my Node.js version.

**ngrok** — To give n8n Cloud a way to reach my local FastAPI server. Simple and works.

---

## How the AI parsing works

When an email comes in, I send it to Groq with a system prompt that explains exactly what to extract. The AI returns a JSON object with fields like `intent`, `participants`, `preferred_dates`, `duration_minutes`, etc.

One thing I ran into: the LLM sometimes wraps its JSON response in markdown code fences (like ```json ... ```). The simple string stripping I had initially didn't catch all variations, so I switched to a regex approach that strips any ``` fences regardless of the language tag. Small fix but it prevented random failures.

The parsed data goes into a Pydantic model (`ParsedMeetingRequest`) which validates everything and gives me type safety for the rest of the flow.

---

## How availability checking works

The availability service has two stages:

**Stage 1 — Generate candidates.** I create all possible 30-minute slots within the requested date range and working hours (8 AM to 6 PM, America/Bogota timezone). If the date is today, I skip any slots that have already passed — it rounds up to the next half-hour boundary so I don't suggest, say, 10:00 AM when it's already 10:15.

**Stage 2 — Filter with FreeBusy.** I call Google Calendar's FreeBusy API with all participant emails. For each busy period returned, I remove any candidate slot that overlaps with it. What's left are the actually-available slots.

The slots are sorted by **earliest time first**. The assessment asks for the "earliest available" slot, so that's the priority. I also compute a preference score (mid-morning and mid-afternoon get a small bonus) but it's only used as a tiebreaker, not the primary sort.

---

## How scheduling works

Once I have the best slot, the scheduler creates a Google Calendar event through the Events API. It includes:
- All participant emails as attendees (with automatic email invitations)
- A Google Meet video conference link (generated automatically)
- Reminders (email 30 min before, popup 10 min before)

Before creating the event, it does a quick FreeBusy check on just that slot to make sure nothing was booked between the availability check and now. If there's a conflict, it tries the next 30-minute slot, and keeps trying for up to 8 hours. This avoids race conditions.

I also added email validation: if the AI extracted something like "Maria Garcia" (a name, not an email), the scheduler filters it out before sending it to Google's API. Otherwise Google rejects the whole request with an "Invalid attendee email" error.

---

## The agent in more detail

The agent loop is in `agent.py`. Here's what happens step by step:

1. I build a system prompt with today's date, timezone, and working hours
2. I send the email content as the user message
3. The LLM responds with a tool call (e.g., `parse_meeting_intent` with the extracted data)
4. I execute that tool locally, get the result
5. I append the tool result to the conversation and call the LLM again
6. Repeat until the LLM says "stop" (finish_reason == "stop")

The tools are defined in OpenAI's function-calling format because Groq's API is compatible with that standard. The agent usually completes in 4 iterations for a normal meeting request.

I added a few guardrails to keep the agent on track:
- The system prompt explicitly says "ALWAYS use the FIRST slot" — otherwise the LLM sometimes picks a "nicer" time like 2 PM over the perfectly valid 8 AM
- The availability tool response includes a "recommendation" field pointing to the first slot
- Duplicate schedule_meeting calls are detected and skipped
- If a Groq API call fails (bad tool parameters, etc.), the agent gets error feedback and can retry

---

## Known limitations

**FreeBusy only works for shared calendars.** Google's FreeBusy API can only see busy times for calendars that are shared with the authenticated account, or belong to the same Google Workspace organization. If I check availability for an external participant (say, a gmail.com user who hasn't shared their calendar), FreeBusy will just return empty — making them look "always free." This is a Google API limitation, not something I can fix from my side. In a production environment, all participants would typically be in the same Workspace domain, so this wouldn't be an issue.

**The agent depends on LLM behavior.** Even with explicit instructions in the system prompt, the LLM might occasionally do unexpected things (pick a different slot, call a tool with wrong parameters). The guardrails I added reduce this, but it's inherent to working with language models. The max iteration cap and error recovery logic handle the worst cases.

**No email sending yet.** The agent composes a reply email, but doesn't actually send it through Gmail. It returns the reply text in the API response. Adding Gmail send would be straightforward (just another API call) but I kept it read-only for safety during development.

**Single calendar account.** The system uses one Google account for calendar operations. In a real deployment, you'd want per-user OAuth or a service account with domain-wide delegation.

---

## How to run it

**Prerequisites:** Python 3.11+, a Google Cloud project with Calendar and Gmail APIs enabled, OAuth credentials downloaded as `credentials.json`, and a Groq API key.

**Setup:**
```bash
# Install dependencies
pip install -r requirements.txt

# Set environment variables (or create .env file)
export GROQ_API_KEY=your_key_here

# Start the server
uvicorn app.main:app --reload

# (Optional) Start the Gmail poller for autonomous mode
python gmail_poller.py
```

On first run, it will open a browser window to authorize Google Calendar and Gmail access.

**For n8n mode:** Import `n8n_workflow.json` into n8n, update the HTTP Request node URLs to point to your server (or use ngrok), and activate the workflow.

---

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/health` | Health check, shows if AI and calendar are configured |
| POST | `/api/parse-email` | Parse an email with AI, extract meeting info |
| POST | `/api/availability` | Find available time slots for participants |
| POST | `/api/schedule` | Create Google Calendar event and send invitations |
| POST | `/api/agent/process` | Autonomous agent — handles the entire flow from one email |

---

## Dependencies

- fastapi 0.115.6
- uvicorn 0.34.0
- pydantic 2.10.4 + pydantic-settings 2.7.1
- groq 0.25.0
- google-api-python-client 2.159.0
- google-auth-oauthlib 1.2.1
- httpx 0.28.1
