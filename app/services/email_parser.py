import json
import logging
from datetime import datetime

from groq import Groq

from app.config import get_settings
from app.schemas import (
    EmailInput,
    ParsedMeetingRequest,
    EmailParseResponse,
    MeetingIntent,
    Urgency,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a meeting-request parser. You receive emails and extract structured meeting information.

Today's date is: {today}

Analyze the email and respond ONLY with a valid JSON object (no markdown, no backticks) with these fields:

{{
    "intent": "schedule" | "reschedule" | "cancel" | "inquiry" | "not_meeting_related",
    "confidence": 0.0 to 1.0,
    "topic": "meeting topic extracted from email",
    "participants": ["list", "of", "participant", "names", "or", "emails"],
    "preferred_dates": ["ISO dates or natural language dates mentioned, resolved to actual dates based on today's date"],
    "preferred_time_range": "morning / afternoon / specific range like 10:00-12:00 / empty if not mentioned",
    "duration_minutes": estimated duration as integer (default 30),
    "urgency": "high" | "medium" | "low",
    "notes": "any additional relevant context"
}}

Rules:
- Resolve relative dates ("this Thursday", "next week") to actual ISO dates based on today's date.
- If no specific time is mentioned, leave preferred_time_range empty.
- Include the sender as a participant if they clearly intend to attend.
- Be conservative with confidence scores.
- If the email is NOT about scheduling a meeting, set intent to "not_meeting_related".
"""


async def parse_email(email: EmailInput) -> EmailParseResponse:
    """Parse an email using Groq AI to extract meeting request details."""
    settings = get_settings()

    if not settings.groq_api_key:
        return EmailParseResponse(
            success=False,
            error="Groq API key not configured. Set GROQ_API_KEY in .env",
        )

    client = Groq(api_key=settings.groq_api_key)

    user_message = f"""From: {email.sender_name} <{email.sender_email}>
Subject: {email.subject}
Date: {email.received_at.isoformat()}

{email.body}"""

    try:
        response = client.chat.completions.create(
            model=settings.ai_model,
            max_tokens=1024,
            temperature=0.1,
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT.format(
                        today=datetime.now().strftime("%Y-%m-%d (%A)")
                    ),
                },
                {"role": "user", "content": user_message},
            ],
        )

        raw_text = response.choices[0].message.content.strip()
        logger.info(f"AI raw response: {raw_text}")

        # Clean potential markdown fences (handles ```json, ```, variations)
        import re
        cleaned = re.sub(r'^```\w*\s*', '', raw_text.strip())
        cleaned = re.sub(r'\s*```$', '', cleaned.strip())
        parsed_data = json.loads(cleaned)

        parsed = ParsedMeetingRequest(
            intent=MeetingIntent(parsed_data.get("intent", "not_meeting_related")),
            confidence=parsed_data.get("confidence", 0.5),
            topic=parsed_data.get("topic", ""),
            participants=parsed_data.get("participants", []),
            preferred_dates=parsed_data.get("preferred_dates", []),
            preferred_time_range=parsed_data.get("preferred_time_range", ""),
            duration_minutes=parsed_data.get("duration_minutes", 30),
            urgency=Urgency(parsed_data.get("urgency", "medium")),
            notes=parsed_data.get("notes", ""),
        )

        return EmailParseResponse(
            success=True,
            parsed=parsed,
            raw_ai_response=raw_text,
        )

    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse AI response as JSON: {e}")
        return EmailParseResponse(
            success=False,
            raw_ai_response=raw_text,
            error=f"AI response was not valid JSON: {e}",
        )
    except Exception as e:
        logger.error(f"Unexpected error parsing email: {e}")
        return EmailParseResponse(success=False, error=f"Unexpected error: {str(e)}")
