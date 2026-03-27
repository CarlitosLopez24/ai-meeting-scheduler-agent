from pydantic import BaseModel, Field, EmailStr
from datetime import datetime, date, time
from enum import Enum


# ──────────────────────────────────────────────
# Enums
# ──────────────────────────────────────────────

class MeetingIntent(str, Enum):
    """Possible intents detected from an email."""
    SCHEDULE = "schedule"
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"
    INQUIRY = "inquiry"
    NOT_MEETING_RELATED = "not_meeting_related"


class Urgency(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# ──────────────────────────────────────────────
# Email Parsing
# ──────────────────────────────────────────────

class EmailInput(BaseModel):
    """Raw email received by the system."""
    sender_email: str = Field(..., description="Email address of the sender")
    sender_name: str = Field(default="", description="Display name of the sender")
    subject: str = Field(..., description="Email subject line")
    body: str = Field(..., description="Email body text")
    received_at: datetime = Field(default_factory=datetime.now, description="When the email was received")

    model_config = {"json_schema_extra": {
        "example": {
            "sender_email": "maria.garcia@clinic.com",
            "sender_name": "María García",
            "subject": "Reunión para discutir nuevo equipo",
            "body": "Hola, necesito programar una reunión para el jueves o viernes de esta semana para discutir la compra del nuevo equipo de endoscopia. Participantes: Dr. López y Ing. Ramírez. Preferiblemente en la mañana. Gracias.",
            "received_at": "2026-03-25T10:30:00"
        }
    }}


class ParsedMeetingRequest(BaseModel):
    """Structured data extracted from an email by AI."""
    intent: MeetingIntent = Field(..., description="Detected intent of the email")
    confidence: float = Field(..., ge=0, le=1, description="Confidence score of the parsing")
    topic: str = Field(default="", description="Meeting topic/subject")
    participants: list[str] = Field(default_factory=list, description="Email addresses or names of participants")
    preferred_dates: list[str] = Field(default_factory=list, description="Preferred dates mentioned (ISO format or natural language)")
    preferred_time_range: str = Field(default="", description="Preferred time of day (e.g., 'morning', 'afternoon', '10:00-12:00')")
    duration_minutes: int = Field(default=30, description="Estimated meeting duration in minutes")
    urgency: Urgency = Field(default=Urgency.MEDIUM, description="Urgency level detected")
    notes: str = Field(default="", description="Additional context or notes extracted")


class EmailParseResponse(BaseModel):
    """Response from the email parsing endpoint."""
    success: bool
    parsed: ParsedMeetingRequest | None = None
    raw_ai_response: str = Field(default="", description="Raw AI response for debugging")
    error: str | None = None


# ──────────────────────────────────────────────
# Availability Checking
# ──────────────────────────────────────────────

class TimeSlot(BaseModel):
    """A specific time slot."""
    start: datetime
    end: datetime
    
    @property
    def duration_minutes(self) -> int:
        return int((self.end - self.start).total_seconds() / 60)


class AvailabilityRequest(BaseModel):
    """Request to check availability across participants."""
    participants: list[str] = Field(..., description="Email addresses of participants")
    date_range_start: date = Field(..., description="Start of date range to check")
    date_range_end: date = Field(..., description="End of date range to check")
    duration_minutes: int = Field(default=30, description="Required meeting duration")
    preferred_time_start: time = Field(default=time(8, 0), description="Earliest acceptable time")
    preferred_time_end: time = Field(default=time(18, 0), description="Latest acceptable time")

    model_config = {"json_schema_extra": {
        "example": {
            "participants": ["carlos@company.com", "maria@clinic.com"],
            "date_range_start": "2026-03-26",
            "date_range_end": "2026-03-28",
            "duration_minutes": 30,
            "preferred_time_start": "08:00",
            "preferred_time_end": "18:00"
        }
    }}


class AvailableSlot(BaseModel):
    """An available meeting slot with a suitability score."""
    start: datetime
    end: datetime
    score: float = Field(ge=0, le=1, description="Suitability score (1.0 = best)")
    reason: str = Field(default="", description="Why this slot was ranked this way")


class AvailabilityResponse(BaseModel):
    """Response with available time slots."""
    success: bool
    available_slots: list[AvailableSlot] = Field(default_factory=list)
    participants_checked: list[str] = Field(default_factory=list)
    error: str | None = None


# ──────────────────────────────────────────────
# Meeting Scheduling
# ──────────────────────────────────────────────

class ScheduleMeetingRequest(BaseModel):
    """Request to create a meeting."""
    topic: str = Field(..., description="Meeting subject/title")
    start: datetime = Field(..., description="Meeting start time")
    end: datetime = Field(..., description="Meeting end time")
    participants: list[str] = Field(..., description="Email addresses of all participants")
    description: str = Field(default="", description="Meeting description/agenda")
    organizer_email: str = Field(default="", description="Email of the person organizing")

    model_config = {"json_schema_extra": {
        "example": {
            "topic": "Discusión nuevo equipo de endoscopia",
            "start": "2026-03-27T09:00:00",
            "end": "2026-03-27T09:30:00",
            "participants": ["carlos@company.com", "maria@clinic.com"],
            "description": "Reunión para evaluar la compra del nuevo equipo.",
            "organizer_email": "carlos@company.com"
        }
    }}


class ScheduledMeeting(BaseModel):
    """Response after successfully scheduling a meeting."""
    success: bool
    meeting_id: str = Field(default="", description="Calendar event ID")
    calendar_link: str = Field(default="", description="Link to the calendar event")
    start: datetime | None = None
    end: datetime | None = None
    participants: list[str] = Field(default_factory=list)
    topic: str = ""
    error: str | None = None
