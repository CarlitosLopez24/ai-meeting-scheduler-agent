"""
Meeting Scheduler API
=====================
Backend service for automated meeting scheduling.
Two orchestration modes: n8n workflow OR autonomous AI agent.

Endpoints (n8n mode - step by step):
    POST /api/parse-email      → AI-powered email interpretation
    POST /api/availability     → Check calendar availability
    POST /api/schedule         → Create meeting & send invitations

Endpoint (agent mode - autonomous):
    POST /api/agent/process    → AI agent handles entire flow autonomously

    GET  /api/health           → Health check
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.schemas import (
    EmailInput,
    EmailParseResponse,
    AvailabilityRequest,
    AvailabilityResponse,
    ScheduleMeetingRequest,
    ScheduledMeeting,
)
from app.services.email_parser import parse_email
from app.services.availability import check_availability
from app.services.scheduler import schedule_meeting

# ──────────────────────────────────────────────
# Logging
# ──────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# App lifecycle
# ──────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info(f"Starting {settings.app_name}")
    logger.info(f"AI Model: {settings.ai_model}")
    logger.info(f"Timezone: {settings.timezone}")
    logger.info(f"Working hours: {settings.working_hours_start}:00 – {settings.working_hours_end}:00")

    has_ai = bool(settings.groq_api_key)
    logger.info(f"Groq API: {'configured' if has_ai else 'NOT configured (set GROQ_API_KEY)'}")

    yield
    logger.info("Shutting down")


# ──────────────────────────────────────────────
# FastAPI app
# ──────────────────────────────────────────────

app = FastAPI(
    title="Meeting Scheduler API",
    description="AI-powered meeting scheduling backend for n8n integration",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # n8n HTTP Request node needs this
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ──────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────

@app.get("/api/health")
async def health_check():
    """Health check endpoint for n8n and monitoring."""
    settings = get_settings()
    return {
        "status": "healthy",
        "service": settings.app_name,
        "ai_configured": bool(settings.groq_api_key),
        "timezone": settings.timezone,
    }


@app.post("/api/parse-email", response_model=EmailParseResponse)
async def api_parse_email(email: EmailInput):
    """
    Parse an incoming email using AI to extract meeting request details.
    
    This endpoint is called by n8n after the Gmail trigger fires.
    It uses Claude to interpret the email and extract:
    - Intent (schedule, reschedule, cancel, inquiry)
    - Participants
    - Preferred dates and times
    - Meeting topic and duration
    """
    logger.info(f"Parsing email from {email.sender_email}: '{email.subject}'")
    result = await parse_email(email)

    if result.success and result.parsed:
        logger.info(
            f"Parsed: intent={result.parsed.intent.value}, "
            f"confidence={result.parsed.confidence}, "
            f"dates={result.parsed.preferred_dates}, "
            f"participants={result.parsed.participants}"
        )
    else:
        logger.warning(f"Parse failed: {result.error}")

    return result


@app.post("/api/availability", response_model=AvailabilityResponse)
async def api_check_availability(request: AvailabilityRequest, preferred_time: str = ""):
    """
    Check calendar availability for all participants.
    
    Called by n8n after email parsing. Queries Google Calendar FreeBusy API
    and returns ranked available time slots.
    
    Query params:
        preferred_time: Optional hint from parsed email (e.g., "morning", "afternoon")
    """
    logger.info(
        f"Checking availability for {request.participants} "
        f"from {request.date_range_start} to {request.date_range_end}"
    )
    result = await check_availability(request, preferred_time_range=preferred_time)
    logger.info(f"Found {len(result.available_slots)} available slots")
    return result


@app.post("/api/schedule", response_model=ScheduledMeeting)
async def api_schedule_meeting(request: ScheduleMeetingRequest):
    """
    Schedule the meeting and send calendar invitations.
    
    Called by n8n as the final step. Creates a Google Calendar event
    with Google Meet link and sends email invitations to all participants.
    """
    logger.info(f"Scheduling '{request.topic}' at {request.start} for {request.participants}")
    result = await schedule_meeting(request)

    if result.success:
        logger.info(f"Meeting scheduled: {result.meeting_id}")
    else:
        logger.error(f"Scheduling failed: {result.error}")

    return result


# ──────────────────────────────────────────────
# Agent Mode (autonomous)
# ──────────────────────────────────────────────

from app.services.agent import process_email_with_agent


@app.post("/api/agent/process")
async def api_agent_process(email: EmailInput):
    """
    Process a meeting request using an autonomous AI agent.
    
    Unlike the n8n endpoints above (which handle one step at a time),
    this endpoint uses Claude's tool-calling capabilities to autonomously:
    1. Parse the email and detect intent
    2. Check calendar availability
    3. Schedule the meeting
    4. Compose a confirmation reply
    
    The agent decides what to do based on the email content.
    All steps are logged and returned in the response for transparency.
    """
    logger.info(f"[AGENT] Processing email from {email.sender_email}: '{email.subject}'")

    result = await process_email_with_agent(
        sender_email=email.sender_email,
        sender_name=email.sender_name,
        subject=email.subject,
        body=email.body,
        received_at=email.received_at.isoformat(),
    )

    if result["success"]:
        logger.info(
            f"[AGENT] Completed in {result['iterations']} iterations, "
            f"{result['total_steps']} steps"
        )
    else:
        logger.error(f"[AGENT] Failed: {result.get('error')}")

    return result


# ──────────────────────────────────────────────
# Run with: uvicorn app.main:app --reload
# ──────────────────────────────────────────────
