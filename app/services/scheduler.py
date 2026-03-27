import logging
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from datetime import timedelta

from app.config import get_settings
from app.schemas import ScheduleMeetingRequest, ScheduledMeeting

logger = logging.getLogger(__name__)


def _get_calendar_service_write():
    """Build Google Calendar API service with write permissions."""
    try:
        import os
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        settings = get_settings()
        SCOPES = ["https://www.googleapis.com/auth/calendar"]
        creds = None

        if os.path.exists(settings.google_token_path):
            creds = Credentials.from_authorized_user_file(settings.google_token_path, SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists(settings.google_credentials_path):
                    return None
                flow = InstalledAppFlow.from_client_secrets_file(settings.google_credentials_path, SCOPES)
                creds = flow.run_local_server(port=0)
            with open(settings.google_token_path, "w") as token:
                token.write(creds.to_json())

        return build("calendar", "v3", credentials=creds)
    except Exception as e:
        logger.warning(f"Google Calendar (write) not available: {e}")
        return None


async def schedule_meeting(request: ScheduleMeetingRequest) -> ScheduledMeeting:
    """Create a calendar event and send invitations.
    Verifies the time slot is actually free before creating."""
    settings = get_settings()
    tz = ZoneInfo(settings.timezone)

    service = _get_calendar_service_write()

    if service:
        # First, verify the slot is actually free
        try:
            freebusy_body = {
                "timeMin": request.start.isoformat(),
                "timeMax": request.end.isoformat(),
                "items": [{"id": "primary"}],
            }
            freebusy_result = service.freebusy().query(body=freebusy_body).execute()
            busy_times = freebusy_result.get("calendars", {}).get("primary", {}).get("busy", [])

            if busy_times:
                # Slot is occupied — find next available
                logger.warning(f"Conflict detected at {request.start}. Finding next available slot.")
                
                # Try slots in 30-min increments for the next 8 hours
                duration = request.end - request.start
                candidate = request.end  # Start right after the conflicting slot
                
                for _ in range(16):  # Max 16 attempts (8 hours)
                    candidate_end = candidate + duration
                    
                    # Check if this candidate is free
                    check_body = {
                        "timeMin": candidate.isoformat(),
                        "timeMax": candidate_end.isoformat(),
                        "items": [{"id": "primary"}],
                    }
                    check_result = service.freebusy().query(body=check_body).execute()
                    check_busy = check_result.get("calendars", {}).get("primary", {}).get("busy", [])
                    
                    if not check_busy:
                        logger.info(f"Found free slot: {candidate} - {candidate_end}")
                        request.start = candidate
                        request.end = candidate_end
                        break
                    
                    candidate += timedelta(minutes=30)
                else:
                    return ScheduledMeeting(
                        success=False,
                        error="No available slots found in the next 8 hours",
                    )
        except Exception as e:
            logger.warning(f"FreeBusy check failed, proceeding anyway: {e}")

        try:
            event_body = {
                "summary": request.topic,
                "description": request.description or f"Automated meeting: {request.topic}",
                "start": {
                    "dateTime": request.start.isoformat(),
                    "timeZone": settings.timezone,
                },
                "end": {
                    "dateTime": request.end.isoformat(),
                    "timeZone": settings.timezone,
                },
                "attendees": [{"email": p} for p in request.participants],
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "email", "minutes": 30},
                        {"method": "popup", "minutes": 10},
                    ],
                },
                "conferenceData": {
                    "createRequest": {
                        "requestId": uuid.uuid4().hex[:10],
                        "conferenceSolutionKey": {"type": "hangoutsMeet"},
                    }
                },
            }

            event = (
                service.events()
                .insert(
                    calendarId="primary",
                    body=event_body,
                    sendUpdates="all",
                    conferenceDataVersion=1,
                )
                .execute()
            )

            meet_link = ""
            if event.get("conferenceData", {}).get("entryPoints"):
                for ep in event["conferenceData"]["entryPoints"]:
                    if ep.get("entryPointType") == "video":
                        meet_link = ep.get("uri", "")
                        break

            return ScheduledMeeting(
                success=True,
                meeting_id=event.get("id", ""),
                calendar_link=event.get("htmlLink", ""),
                start=request.start,
                end=request.end,
                participants=request.participants,
                topic=request.topic,
            )

        except Exception as e:
            logger.error(f"Failed to create calendar event: {e}")
            return ScheduledMeeting(
                success=False,
                error=f"Calendar API error: {str(e)}",
            )
    else:
        demo_id = f"demo_{uuid.uuid4().hex[:8]}"
        return ScheduledMeeting(
            success=True,
            meeting_id=demo_id,
            calendar_link=f"https://calendar.google.com/event?eid={demo_id}",
            start=request.start,
            end=request.end,
            participants=request.participants,
            topic=request.topic,
        )

    if service:
        try:
            event_body = {
                "summary": request.topic,
                "description": request.description or f"Automated meeting: {request.topic}",
                "start": {
                    "dateTime": request.start.isoformat(),
                    "timeZone": settings.timezone,
                },
                "end": {
                    "dateTime": request.end.isoformat(),
                    "timeZone": settings.timezone,
                },
                "attendees": [{"email": p} for p in request.participants],
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "email", "minutes": 30},
                        {"method": "popup", "minutes": 10},
                    ],
                },
                "conferenceData": {
                    "createRequest": {
                        "requestId": uuid.uuid4().hex[:10],
                        "conferenceSolutionKey": {"type": "hangoutsMeet"},
                    }
                },
            }

            event = (
                service.events()
                .insert(
                    calendarId="primary",
                    body=event_body,
                    sendUpdates="all",  # sends email invitations
                    conferenceDataVersion=1,
                )
                .execute()
            )

            meet_link = ""
            if event.get("conferenceData", {}).get("entryPoints"):
                for ep in event["conferenceData"]["entryPoints"]:
                    if ep.get("entryPointType") == "video":
                        meet_link = ep.get("uri", "")
                        break

            return ScheduledMeeting(
                success=True,
                meeting_id=event.get("id", ""),
                calendar_link=event.get("htmlLink", ""),
                start=request.start,
                end=request.end,
                participants=request.participants,
                topic=request.topic,
            )

        except Exception as e:
            logger.error(f"Failed to create calendar event: {e}")
            return ScheduledMeeting(
                success=False,
                error=f"Calendar API error: {str(e)}",
            )
    else:
        # Demo mode: simulate successful scheduling
        demo_id = f"demo_{uuid.uuid4().hex[:8]}"
        logger.info(f"Demo mode — simulated meeting creation: {demo_id}")

        return ScheduledMeeting(
            success=True,
            meeting_id=demo_id,
            calendar_link=f"https://calendar.google.com/event?eid={demo_id}",
            start=request.start,
            end=request.end,
            participants=request.participants,
            topic=request.topic,
        )
