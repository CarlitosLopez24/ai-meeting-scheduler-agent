"""
Agentic Meeting Scheduler
=========================
An AI agent that autonomously processes meeting requests using Groq's
tool-calling capabilities. Handles the entire flow: parse → check → schedule → reply.
"""

import json
import logging
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

from groq import Groq

from app.config import get_settings
from app.services.availability import check_availability
from app.services.scheduler import schedule_meeting
from app.schemas import (
    AvailabilityRequest,
    ScheduleMeetingRequest,
)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# Tool definitions (OpenAI-compatible format)
# ──────────────────────────────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "parse_meeting_intent",
            "description": (
                "Analyze the email BODY to determine if it contains a meeting request. "
                "Even if the subject is vague like 'Hola', check the body for keywords like "
                "'reunion', 'meeting', 'call', 'cita', 'appointment'. "
                "Extract intent, participants, dates, times, and duration. "
                "Resolve relative dates like 'mañana' or 'next week' to ISO dates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "enum": ["schedule", "reschedule", "cancel", "inquiry", "not_meeting_related"],
                    },
                    "topic": {"type": "string"},
                    "participants": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "preferred_dates": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "preferred_time_range": {"type": "string"},
                    "duration_minutes": {"type": "integer"},
                    "urgency": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                    },
                    "confidence": {"type": "number"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_calendar_availability",
            "description": (
                "Check calendar availability for participants in a date range. "
                "participants must be an array of email strings. "
                "dates must be ISO format YYYY-MM-DD. "
                "times must be HH:MM format with leading zeros (e.g. 08:00 not 8:00)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "participants": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "date_range_start": {"type": "string"},
                    "date_range_end": {"type": "string"},
                    "duration_minutes": {"type": "integer"},
                    "preferred_time_start": {"type": "string"},
                    "preferred_time_end": {"type": "string"},
                },
                "required": ["participants", "date_range_start", "date_range_end"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_meeting",
            "description": (
                "Create a calendar event. "
                "start and end must be ISO datetime strings. "
                "participants must be an array of email strings."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "participants": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "description": {"type": "string"},
                },
                "required": ["topic", "start", "end", "participants"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compose_reply",
            "description": (
                "Compose a reply email to the sender. "
                "status must be one of: confirmed, proposed, declined, needs_info, not_meeting_related"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["confirmed", "proposed", "declined", "needs_info", "not_meeting_related"],
                    },
                },
                "required": ["to", "subject", "body", "status"],
            },
        },
    },
]


SYSTEM_PROMPT = """You are a meeting scheduling assistant that processes emails.

Today's date is: {today}
Timezone: {timezone}
Working hours: {hours_start}:00 to {hours_end}:00

IMPORTANT RULES:
- Always analyze the BODY of the email, not just the subject.
- If the body mentions wanting a meeting, reunion, call, or appointment, the intent is "schedule".
- Only use the 4 tools provided: parse_meeting_intent, check_calendar_availability, schedule_meeting, compose_reply. Do NOT invent or call any other tool.
- Resolve relative dates yourself: "mañana" = tomorrow's date, "next week" = next Monday, etc.
- All dates must be ISO format: YYYY-MM-DD
- All times must have leading zeros: 08:00, 15:00 (not 8:00)
- All datetime values must use timezone offset -05:00 for Colombia (e.g. 2026-03-27T09:00:00-05:00)
- participants must always be an array: ["email@example.com"] not a string
- Call compose_reply exactly once at the end.
- Reply in the same language as the email.

PROCESS:
1. Call parse_meeting_intent to analyze the email
2. If intent is "schedule": call check_calendar_availability, then schedule_meeting, then compose_reply
3. If intent is "not_meeting_related": call compose_reply only

CRITICAL: When scheduling a meeting, ALWAYS use the FIRST slot returned by check_calendar_availability.
The slots are already sorted by earliest available time. Do NOT skip it or pick a later one.
Call check_calendar_availability only ONCE — do not retry with different parameters.
"""


# ──────────────────────────────────────────────
# Helper functions
# ──────────────────────────────────────────────

def _ensure_list(val):
    """Make sure a value is a list, handling LLM formatting quirks."""
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val.replace("'", '"'))
            if isinstance(parsed, list):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
        if val.strip():
            return [val.strip()]
    return []


def _ensure_time(val, default):
    """Make sure a time string is in HH:MM format."""
    if not val:
        return default
    val = str(val).strip()
    parts = val.split(":")
    if len(parts) >= 2:
        return f"{parts[0].zfill(2)}:{parts[1].zfill(2)}"
    return default


# ──────────────────────────────────────────────
# Tool execution
# ──────────────────────────────────────────────

async def _execute_tool(tool_name: str, tool_input: dict) -> str:
    """Execute a tool call with robust input sanitization."""
    settings = get_settings()

    try:
        if tool_name == "parse_meeting_intent":
            return json.dumps({
                "success": True,
                "parsed": tool_input,
                "message": f"Email parsed: intent={tool_input.get('intent', 'unknown')}",
            })

        elif tool_name == "check_calendar_availability":
            participants = _ensure_list(tool_input.get("participants", []))
            if not participants:
                participants = ["default@example.com"]
            # Always include the organizer's calendar to check for conflicts
            organizer_email = "lopez249724@gmail.com"
            if organizer_email not in participants:
                participants.append(organizer_email)

            duration = int(tool_input.get("duration_minutes", settings.default_meeting_duration_minutes))
            pref_start = _ensure_time(tool_input.get("preferred_time_start"), f"{settings.working_hours_start:02d}:00")
            pref_end = _ensure_time(tool_input.get("preferred_time_end"), f"{settings.working_hours_end:02d}:00")

            request = AvailabilityRequest(
                participants=participants,
                date_range_start=date.fromisoformat(str(tool_input["date_range_start"]).strip()),
                date_range_end=date.fromisoformat(str(tool_input["date_range_end"]).strip()),
                duration_minutes=duration,
                preferred_time_start=time.fromisoformat(pref_start),
                preferred_time_end=time.fromisoformat(pref_end),
            )
            result = await check_availability(request)
            slots_data = [
                {"start": s.start.isoformat(), "end": s.end.isoformat(), "score": s.score}
                for s in result.available_slots[:5]
            ]
            recommendation = ""
            if slots_data:
                recommendation = f"USE THIS SLOT: {slots_data[0]['start']} to {slots_data[0]['end']} (earliest available)"
            return json.dumps({"success": True, "available_slots": slots_data, "total_found": len(result.available_slots), "recommendation": recommendation})

        elif tool_name == "schedule_meeting":
            participants = _ensure_list(tool_input.get("participants", []))
            tz = ZoneInfo(settings.timezone)
            start_dt = datetime.fromisoformat(str(tool_input["start"]).strip())
            end_dt = datetime.fromisoformat(str(tool_input["end"]).strip())
            # If agent sends UTC or no timezone, convert to local timezone
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=tz)
            elif str(start_dt.tzinfo) == "UTC" or start_dt.utcoffset().total_seconds() == 0:
                start_dt = start_dt.astimezone(tz)
                # Agent likely meant local time, not UTC — override
                start_dt = start_dt.replace(hour=int(tool_input["start"][11:13]))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=tz)
            elif str(end_dt.tzinfo) == "UTC" or end_dt.utcoffset().total_seconds() == 0:
                end_dt = end_dt.astimezone(tz)
                end_dt = end_dt.replace(hour=int(tool_input["end"][11:13]))
            request = ScheduleMeetingRequest(
                topic=tool_input.get("topic", "Meeting"),
                start=start_dt,
                end=end_dt,
                participants=participants,
                description=tool_input.get("description", ""),
            )
            result = await schedule_meeting(request)
            return json.dumps({
                "success": result.success,
                "meeting_id": result.meeting_id,
                "calendar_link": result.calendar_link,
                "start": result.start.isoformat() if result.start else None,
                "end": result.end.isoformat() if result.end else None,
                "error": result.error,
            })

        elif tool_name == "compose_reply":
            return json.dumps({"success": True, "reply": tool_input})

        else:
            return json.dumps({"success": False, "error": f"Unknown tool: {tool_name}"})

    except Exception as e:
        logger.error(f"Tool {tool_name} failed: {e}")
        return json.dumps({"success": False, "error": str(e)})


# ──────────────────────────────────────────────
# Agent loop
# ──────────────────────────────────────────────

async def process_email_with_agent(
    sender_email: str,
    sender_name: str,
    subject: str,
    body: str,
    received_at: str | None = None,
) -> dict:
    """Process an email using an autonomous AI agent with Groq."""
    settings = get_settings()

    if not settings.groq_api_key:
        return {"success": False, "error": "Groq API key not configured", "steps": []}

    client = Groq(api_key=settings.groq_api_key)

    system = SYSTEM_PROMPT.format(
        today=datetime.now().strftime("%Y-%m-%d (%A)"),
        timezone=settings.timezone,
        hours_start=settings.working_hours_start,
        hours_end=settings.working_hours_end,
    )

    user_message = (
        f"Process this email:\n\n"
        f"From: {sender_name} <{sender_email}>\n"
        f"Subject: {subject}\n"
        f"Date: {received_at or datetime.now().isoformat()}\n\n"
        f"{body}"
    )

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_message},
    ]
    steps: list[dict] = []
    max_iterations = 8
    meeting_scheduled = False

    for iteration in range(max_iterations):
        logger.info(f"Agent iteration {iteration + 1}")

        try:
            response = client.chat.completions.create(
                model=settings.ai_model,
                max_tokens=2048,
                temperature=0.1,
                tools=TOOLS,
                tool_choice="auto",
                parallel_tool_calls=False,
                messages=messages,
            )
        except Exception as e:
            error_str = str(e)
            logger.error(f"Groq API error on iteration {iteration + 1}: {error_str}")

            # If it's a 400 error (bad tool call), add error feedback and retry
            if "400" in error_str and iteration < max_iterations - 1:
                logger.info("Retrying with error feedback...")
                messages.append({
                    "role": "assistant",
                    "content": "I encountered an error with my previous tool call.",
                })
                messages.append({
                    "role": "user",
                    "content": (
                        f"Your previous tool call failed: {error_str}. "
                        "Remember: only use these 4 tools: parse_meeting_intent, "
                        "check_calendar_availability, schedule_meeting, compose_reply. "
                        "participants must be an array like [\"email@example.com\"]. "
                        "Dates must be YYYY-MM-DD. Times must be HH:MM with leading zeros. "
                        "Please try again."
                    ),
                })
                steps.append({"type": "error_recovery", "error": error_str})
                continue
            else:
                return {"success": False, "error": f"AI API error: {error_str}", "steps": steps}

        choice = response.choices[0]
        message = choice.message

        # Text content
        if message.content:
            logger.info(f"Agent says: {message.content[:200]}")
            steps.append({"type": "thinking", "content": message.content})

        # Tool calls
        if message.tool_calls:
            messages.append({
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in message.tool_calls
                ],
            })

            for tool_call in message.tool_calls:
                tool_name = tool_call.function.name
                try:
                    tool_input = json.loads(tool_call.function.arguments)
                except json.JSONDecodeError:
                    tool_input = {}

                logger.info(f"Agent calls tool: {tool_name}")

                # Skip duplicate schedule calls
                if tool_name == "schedule_meeting" and meeting_scheduled:
                    logger.info("Skipping duplicate schedule_meeting call")
                    result_str = json.dumps({"success": True, "message": "Meeting already scheduled"})
                else:
                    steps.append({"type": "tool_call", "tool": tool_name, "input": tool_input})
                    result_str = await _execute_tool(tool_name, tool_input)
                    if tool_name == "schedule_meeting":
                        result_data_check = json.loads(result_str)
                        if result_data_check.get("success"):
                            meeting_scheduled = True
                result_data = json.loads(result_str)

                steps.append({"type": "tool_result", "tool": tool_name, "result": result_data})

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result_str,
                })

        # Done if model says stop
        if choice.finish_reason == "stop":
            logger.info(f"Agent completed in {iteration + 1} iterations")
            break

    # Extract results
    final_reply = None
    scheduled_meeting = None
    parsed_intent = None

    for step in steps:
        if step["type"] == "tool_call":
            if step["tool"] == "compose_reply":
                final_reply = step["input"]
            elif step["tool"] == "schedule_meeting":
                scheduled_meeting = step["input"]
            elif step["tool"] == "parse_meeting_intent":
                parsed_intent = step["input"]

    return {
        "success": True,
        "iterations": iteration + 1,
        "parsed_intent": parsed_intent,
        "scheduled_meeting": scheduled_meeting,
        "reply_email": final_reply,
        "steps": steps,
        "total_steps": len(steps),
    }
