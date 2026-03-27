"""
Quick test script — run with: python test_api.py
Requires the server to be running: uvicorn app.main:app --reload
"""

import httpx
import json
from datetime import datetime, timedelta

BASE_URL = "http://localhost:8000"


def test_health():
    print("=" * 50)
    print("1. HEALTH CHECK")
    print("=" * 50)
    r = httpx.get(f"{BASE_URL}/api/health")
    print(f"Status: {r.status_code}")
    print(json.dumps(r.json(), indent=2))
    print()


def test_parse_email():
    print("=" * 50)
    print("2. PARSE EMAIL")
    print("=" * 50)
    payload = {
        "sender_email": "maria.garcia@clinic.com",
        "sender_name": "María García",
        "subject": "Reunión para discutir nuevo equipo de endoscopia",
        "body": (
            "Hola Carlos,\n\n"
            "Necesito programar una reunión para este jueves o viernes "
            "para discutir la compra del nuevo equipo de endoscopia Olympus 180. "
            "Participarían el Dr. López y la Ing. Ramírez.\n\n"
            "Preferiblemente en la mañana, máximo 45 minutos.\n\n"
            "Gracias,\nMaría"
        ),
        "received_at": datetime.now().isoformat(),
    }
    r = httpx.post(f"{BASE_URL}/api/parse-email", json=payload, timeout=30)
    print(f"Status: {r.status_code}")
    print(json.dumps(r.json(), indent=2))
    print()
    return r.json()


def test_availability():
    print("=" * 50)
    print("3. CHECK AVAILABILITY")
    print("=" * 50)
    tomorrow = (datetime.now() + timedelta(days=1)).date()
    day_after = (datetime.now() + timedelta(days=2)).date()
    
    payload = {
        "participants": ["carlos@company.com", "maria.garcia@clinic.com"],
        "date_range_start": str(tomorrow),
        "date_range_end": str(day_after),
        "duration_minutes": 45,
        "preferred_time_start": "08:00",
        "preferred_time_end": "13:00",
    }
    r = httpx.post(
        f"{BASE_URL}/api/availability",
        json=payload,
        params={"preferred_time": "morning"},
    )
    print(f"Status: {r.status_code}")
    data = r.json()
    print(f"Available slots: {len(data.get('available_slots', []))}")
    for slot in data.get("available_slots", [])[:5]:
        print(f"  → {slot['start']} – {slot['end']}  (score: {slot['score']})")
    print()
    return data


def test_schedule():
    print("=" * 50)
    print("4. SCHEDULE MEETING")
    print("=" * 50)
    tomorrow_9am = datetime.combine(
        (datetime.now() + timedelta(days=1)).date(),
        datetime.strptime("09:00", "%H:%M").time(),
    )
    payload = {
        "topic": "Discusión equipo de endoscopia Olympus 180",
        "start": tomorrow_9am.isoformat(),
        "end": (tomorrow_9am + timedelta(minutes=45)).isoformat(),
        "participants": ["carlos@company.com", "maria.garcia@clinic.com"],
        "description": "Reunión para evaluar la compra del equipo Olympus Serie 180.",
        "organizer_email": "carlos@company.com",
    }
    r = httpx.post(f"{BASE_URL}/api/schedule", json=payload)
    print(f"Status: {r.status_code}")
    print(json.dumps(r.json(), indent=2))
    print()


def test_agent():
    print("=" * 50)
    print("5. AGENT MODE (autonomous)")
    print("=" * 50)
    payload = {
        "sender_email": "maria.garcia@clinic.com",
        "sender_name": "María García",
        "subject": "Reunión para discutir nuevo equipo de endoscopia",
        "body": (
            "Hola Carlos,\n\n"
            "Necesito programar una reunión para este jueves o viernes "
            "para discutir la compra del nuevo equipo de endoscopia Olympus 180. "
            "Participarían el Dr. López (drlopez@clinic.com) y la Ing. Ramírez "
            "(ing.ramirez@clinic.com).\n\n"
            "Preferiblemente en la mañana, máximo 45 minutos.\n\n"
            "Gracias,\nMaría"
        ),
        "received_at": datetime.now().isoformat(),
    }
    r = httpx.post(f"{BASE_URL}/api/agent/process", json=payload, timeout=60)
    print(f"Status: {r.status_code}")
    data = r.json()
    print(f"Success: {data.get('success')}")
    print(f"Iterations: {data.get('iterations')}")
    print(f"Total steps: {data.get('total_steps')}")
    print(f"\nParsed intent: {json.dumps(data.get('parsed_intent'), indent=2)}")
    print(f"\nScheduled: {json.dumps(data.get('scheduled_meeting'), indent=2)}")
    print(f"\nReply email: {json.dumps(data.get('reply_email'), indent=2)}")
    print()


if __name__ == "__main__":
    print("\n🚀 Meeting Scheduler API — Test Suite\n")
    test_health()
    test_parse_email()
    test_availability()
    test_schedule()
    test_agent()
    print("✅ All tests completed!")
