import logging
from datetime import datetime, timedelta, date, time, timezone
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.schemas import (
    AvailabilityRequest,
    AvailabilityResponse,
    AvailableSlot,
)

logger = logging.getLogger(__name__)


def _get_calendar_service():
    """Build Google Calendar API service. Returns None if credentials are not set up."""
    try:
        import os
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        settings = get_settings()
        SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]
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
        logger.warning(f"Google Calendar not available: {e}")
        return None


def _fetch_busy_times(
    service,
    participants: list[str],
    time_min: datetime,
    time_max: datetime,
) -> dict[str, list[dict]]:
    """Query Google Calendar FreeBusy API for all participants."""
    body = {
        "timeMin": time_min.isoformat(),
        "timeMax": time_max.isoformat(),
        "items": [{"id": email} for email in participants],
    }
    result = service.freebusy().query(body=body).execute()
    busy_map: dict[str, list[dict]] = {}
    for email in participants:
        calendar_info = result.get("calendars", {}).get(email, {})
        errors = calendar_info.get("errors", [])
        busy_map[email] = calendar_info.get("busy", [])

        if errors:
            logger.warning(f"FreeBusy for {email}: access denied or calendar not shared — busy times unavailable")
        elif busy_map[email]:
            logger.info(f"FreeBusy for {email}: {len(busy_map[email])} busy period(s) found")
        else:
            logger.info(f"FreeBusy for {email}: fully available (or calendar not shared)")

    return busy_map


def _generate_candidate_slots(
    date_start: date,
    date_end: date,
    time_start: time,
    time_end: time,
    duration_minutes: int,
    tz: ZoneInfo,
    step_minutes: int = 30,
) -> list[AvailableSlot]:
    """Generate all possible meeting slots within the date/time range."""
    slots: list[AvailableSlot] = []
    current_date = date_start
    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=step_minutes)

    now = datetime.now(tz)

    while current_date <= date_end:
        # Skip weekends
        #if current_date.weekday() >= 5:
        #   current_date += timedelta(days=1)
        #   continue

        slot_start = datetime.combine(current_date, time_start, tzinfo=tz)
        day_end = datetime.combine(current_date, time_end, tzinfo=tz)

        # If date is today, skip slots that already passed
        if current_date == now.date() and slot_start < now:
            # Round up to next 30-min boundary
            minutes = now.minute
            if minutes <= 30:
                rounded = now.replace(minute=30, second=0, microsecond=0)
            else:
                rounded = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
            slot_start = max(slot_start, rounded)

        while slot_start + duration <= day_end:
            slots.append(AvailableSlot(
                start=slot_start,
                end=slot_start + duration,
                score=1.0,
                reason="Available",
            ))
            slot_start += step

        current_date += timedelta(days=1)

    return slots


def _is_conflicting(slot: AvailableSlot, busy_periods: list[dict]) -> bool:
    """Check if a slot conflicts with any busy period."""
    for busy in busy_periods:
        busy_start = datetime.fromisoformat(busy["start"])
        busy_end = datetime.fromisoformat(busy["end"])
        if slot.start < busy_end and slot.end > busy_start:
            return True
    return False


def _score_slot(slot: AvailableSlot, preferred_time_range: str = "") -> float:
    """Score a slot based on preference heuristics. Higher is better."""
    score = 0.7  # base score for any available slot

    hour = slot.start.hour

    # Prefer mid-morning (9-11) and mid-afternoon (14-16)
    if 9 <= hour <= 11:
        score += 0.2
    elif 14 <= hour <= 16:
        score += 0.15
    elif hour == 8 or hour >= 17:
        score -= 0.1  # edges of working hours less ideal

    # Boost if matches stated preference
    if preferred_time_range:
        pref = preferred_time_range.lower()
        if "mañana" in pref or "morning" in pref:
            if hour < 12:
                score += 0.15
            else:
                score -= 0.2
        elif "tarde" in pref or "afternoon" in pref:
            if hour >= 12:
                score += 0.15
            else:
                score -= 0.2

    # Prefer sooner dates (slight bias)
    days_away = (slot.start.date() - date.today()).days
    if days_away <= 1:
        score += 0.05
    elif days_away >= 5:
        score -= 0.05

    return round(max(0.0, min(1.0, score)), 2)


def _is_valid_email(s: str) -> bool:
    """Basic check if a string looks like an email address."""
    import re
    return bool(re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', s.strip()))


async def check_availability(
    request: AvailabilityRequest,
    preferred_time_range: str = "",
) -> AvailabilityResponse:
    """Find available meeting slots for all participants."""
    settings = get_settings()
    tz = ZoneInfo(settings.timezone)

    # Filter out non-email participants to avoid API errors
    request.participants = [p for p in request.participants if _is_valid_email(p)]

    # Generate all candidate slots
    candidates = _generate_candidate_slots(
        date_start=request.date_range_start,
        date_end=request.date_range_end,
        time_start=request.preferred_time_start,
        time_end=request.preferred_time_end,
        duration_minutes=request.duration_minutes,
        tz=tz,
    )

    if not candidates:
        return AvailabilityResponse(
            success=True,
            available_slots=[],
            participants_checked=request.participants,
            error="No candidate slots in the given date/time range.",
        )

    # Try to get real calendar data
    service = _get_calendar_service()
    
    if service:
        try:
            time_min = datetime.combine(request.date_range_start, request.preferred_time_start, tzinfo=tz)
            time_max = datetime.combine(request.date_range_end, request.preferred_time_end, tzinfo=tz)
            busy_map = _fetch_busy_times(service, request.participants, time_min, time_max)

            # Filter out conflicting slots
            all_busy = []
            for periods in busy_map.values():
                all_busy.extend(periods)

            available = [s for s in candidates if not _is_conflicting(s, all_busy)]
        except Exception as e:
            logger.warning(f"Calendar query failed, returning all candidates: {e}")
            available = candidates
    else:
        logger.info("Google Calendar not configured — returning all candidate slots (demo mode)")
        available = candidates

    # Score slots (for informational purposes)
    for slot in available:
        slot.score = _score_slot(slot, preferred_time_range)
        if not service:
            slot.reason = "Demo mode — calendar not connected"

    # Sort by earliest time first (primary), then by score (tiebreaker)
    available.sort(key=lambda s: (s.start, -s.score))

    # Return top 10
    return AvailabilityResponse(
        success=True,
        available_slots=available[:10],
        participants_checked=request.participants,
    )
