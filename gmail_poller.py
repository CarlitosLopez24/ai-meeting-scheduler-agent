"""
Gmail Polling Service
=====================
Monitors a Gmail inbox for new meeting-related emails every 30 seconds.
When a new email arrives, it sends it to the AI agent for autonomous processing.

Flow: Gmail → Poll every 30s → New email detected → POST /api/agent/process → Done

Setup:
    1. Go to https://console.cloud.google.com
    2. Create a project (or use existing)
    3. Enable Gmail API: APIs & Services → Library → search "Gmail API" → Enable
    4. Create OAuth credentials: APIs & Services → Credentials → Create → OAuth Client ID
       - Application type: Desktop app
       - Download the JSON and save as `credentials.json` in this directory
    5. Run this script: python gmail_poller.py
       - First run will open browser for Google login authorization
       - After that, it runs automatically

Usage:
    python gmail_poller.py                    # Poll every 30 seconds
    python gmail_poller.py --interval 60      # Poll every 60 seconds
    python gmail_poller.py --label INBOX      # Only check INBOX
"""

import os
import sys
import json
import time
import argparse
import logging
from datetime import datetime, timezone
from base64 import urlsafe_b64decode

import httpx
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

# ──────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────

API_BASE_URL = "http://localhost:8000"
AGENT_ENDPOINT = f"{API_BASE_URL}/api/agent/process"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS_FILE = "credentials.json"
TOKEN_FILE = "gmail_token.json"
PROCESSED_FILE = "processed_emails.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# Gmail Authentication
# ──────────────────────────────────────────────

def get_gmail_service():
    """Authenticate with Gmail API and return the service object."""
    creds = None

    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("Refreshing expired Gmail token...")
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                logger.error(
                    f"'{CREDENTIALS_FILE}' not found!\n"
                    "Download it from Google Cloud Console:\n"
                    "  1. Go to https://console.cloud.google.com\n"
                    "  2. APIs & Services → Credentials\n"
                    "  3. Create OAuth Client ID (Desktop app)\n"
                    "  4. Download JSON → save as 'credentials.json'"
                )
                sys.exit(1)

            logger.info("First-time setup: opening browser for Gmail authorization...")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)

        with open(TOKEN_FILE, "w") as token:
            token.write(creds.to_json())
            logger.info(f"Token saved to {TOKEN_FILE}")

    return build("gmail", "v1", credentials=creds)


# ──────────────────────────────────────────────
# Processed emails tracking
# ──────────────────────────────────────────────

def load_processed_ids() -> set:
    """Load set of already-processed email IDs."""
    if os.path.exists(PROCESSED_FILE):
        with open(PROCESSED_FILE, "r") as f:
            return set(json.load(f))
    return set()


def save_processed_ids(ids: set):
    """Save processed email IDs to disk."""
    with open(PROCESSED_FILE, "w") as f:
        json.dump(list(ids), f)


# ──────────────────────────────────────────────
# Email extraction
# ──────────────────────────────────────────────

def extract_email_data(service, msg_id: str) -> dict | None:
    """Fetch full email and extract sender, subject, and body."""
    try:
        msg = service.users().messages().get(
            userId="me", id=msg_id, format="full"
        ).execute()

        headers = msg.get("payload", {}).get("headers", [])
        header_map = {h["name"].lower(): h["value"] for h in headers}

        sender_raw = header_map.get("from", "")
        subject = header_map.get("subject", "(no subject)")
        date_str = header_map.get("date", "")

        # Parse sender: "Name <email>" or just "email"
        if "<" in sender_raw and ">" in sender_raw:
            sender_name = sender_raw.split("<")[0].strip().strip('"')
            sender_email = sender_raw.split("<")[1].split(">")[0]
        else:
            sender_name = ""
            sender_email = sender_raw.strip()

        # Extract body text
        body = _get_body_text(msg.get("payload", {}))

        # Extract To and CC recipients
        to_raw = header_map.get("to", "")
        cc_raw = header_map.get("cc", "")
        all_recipients = f"{to_raw}, {cc_raw}".strip(", ")

        # Prepend sender and recipient info so the agent includes everyone
        enhanced_body = f"Sender: {sender_name} <{sender_email}>\n"
        enhanced_body += f"All recipients: {all_recipients}\n"
        enhanced_body += f"IMPORTANT: Include the sender AND all recipients as meeting participants.\n\n"
        enhanced_body += body

        return {
            "sender_email": sender_email,
            "sender_name": sender_name,
            "subject": subject,
            "body": enhanced_body,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

        return {
            "sender_email": sender_email,
            "sender_name": sender_name,
            "subject": subject,
            "body": enhanced_body,
            "received_at": datetime.now(timezone.utc).isoformat(),
        }

    except Exception as e:
        logger.error(f"Failed to extract email {msg_id}: {e}")
        return None


def _get_body_text(payload: dict) -> str:
    """Recursively extract plain text body from Gmail message payload."""
    # Direct body
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")

    # Multipart: look for text/plain in parts
    for part in payload.get("parts", []):
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            return urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")

    # Nested multipart
    for part in payload.get("parts", []):
        result = _get_body_text(part)
        if result:
            return result

    return "(could not extract email body)"


# ──────────────────────────────────────────────
# Agent communication
# ──────────────────────────────────────────────

def send_to_agent(email_data: dict) -> dict | None:
    """Send extracted email data to the AI agent endpoint."""
    try:
        response = httpx.post(AGENT_ENDPOINT, json=email_data, timeout=120)
        if response.status_code == 200:
            return response.json()
        else:
            logger.error(f"Agent returned status {response.status_code}: {response.text}")
            return None
    except httpx.ConnectError:
        logger.error(
            "Cannot connect to FastAPI server. "
            "Make sure it's running: python -m uvicorn app.main:app --reload"
        )
        return None
    except Exception as e:
        logger.error(f"Failed to send to agent: {e}")
        return None


# ──────────────────────────────────────────────
# Main polling loop
# ──────────────────────────────────────────────

def poll_gmail(service, processed_ids: set, label: str = "INBOX", max_results: int = 5):
    """Check for new emails and process them through the agent."""
    try:
        results = service.users().messages().list(
            userId="me",
            labelIds=[label],
            maxResults=max_results,
            q="is:unread",
        ).execute()

        messages = results.get("messages", [])

        if not messages:
            return 0

        new_count = 0
        for msg_info in messages:
            msg_id = msg_info["id"]

            if msg_id in processed_ids:
                continue

            # Extract email content
            email_data = extract_email_data(service, msg_id)
            if not email_data:
                continue

            logger.info(
                f"📧 New email from {email_data['sender_name']} "
                f"<{email_data['sender_email']}>: \"{email_data['subject']}\""
            )

            # Send to AI agent
            logger.info("🤖 Sending to AI agent for processing...")
            result = send_to_agent(email_data)

            if result and result.get("success"):
                logger.info(
                    f"✅ Agent processed in {result.get('iterations', '?')} iterations, "
                    f"{result.get('total_steps', '?')} steps"
                )

                # Log what the agent did
                if result.get("parsed_intent"):
                    intent = result["parsed_intent"].get("intent", "unknown")
                    logger.info(f"   Intent: {intent}")

                if result.get("scheduled_meeting"):
                    meeting = result["scheduled_meeting"]
                    logger.info(
                        f"   📅 Scheduled: {meeting.get('topic')} "
                        f"at {meeting.get('start')}"
                    )

                if result.get("reply_email"):
                    reply = result["reply_email"]
                    logger.info(f"   ✉️  Reply composed to: {reply.get('to')}")
                    logger.info(f"   Subject: {reply.get('subject')}")
            else:
                error = result.get("error", "Unknown error") if result else "No response"
                logger.warning(f"⚠️  Agent failed: {error}")

            # Mark as processed
            processed_ids.add(msg_id)
            save_processed_ids(processed_ids)
            new_count += 1

        return new_count

    except Exception as e:
        logger.error(f"Polling error: {e}")
        return 0


def main():
    parser = argparse.ArgumentParser(description="Gmail Polling Service for Meeting Scheduler")
    parser.add_argument("--interval", type=int, default=30, help="Polling interval in seconds (default: 30)")
    parser.add_argument("--label", type=str, default="INBOX", help="Gmail label to monitor (default: INBOX)")
    args = parser.parse_args()

    print()
    print("=" * 55)
    print("  📬 Gmail Polling Service — Meeting Scheduler Agent")
    print("=" * 55)
    print(f"  Polling interval: {args.interval}s")
    print(f"  Monitoring label: {args.label}")
    print(f"  Agent endpoint:   {AGENT_ENDPOINT}")
    print("=" * 55)
    print()

    # Verify FastAPI server is running
    try:
        r = httpx.get(f"{API_BASE_URL}/api/health", timeout=5)
        if r.status_code == 200:
            logger.info("✅ FastAPI server is running")
        else:
            logger.warning("⚠️  FastAPI server returned unexpected status")
    except httpx.ConnectError:
        logger.error(
            "❌ FastAPI server is not running!\n"
            "   Start it first: python -m uvicorn app.main:app --reload"
        )
        sys.exit(1)

    # Connect to Gmail
    logger.info("Connecting to Gmail...")
    service = get_gmail_service()
    logger.info("✅ Connected to Gmail")

    # Load already-processed emails
    processed_ids = load_processed_ids()
    logger.info(f"📋 {len(processed_ids)} previously processed emails")

    # Start polling
    logger.info(f"👀 Watching for new emails every {args.interval} seconds... (Ctrl+C to stop)\n")

    try:
        while True:
            new = poll_gmail(service, processed_ids, label=args.label)
            if new == 0:
                pass  # Silent when no new emails
            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\n")
        logger.info("🛑 Polling stopped. Goodbye!")
        save_processed_ids(processed_ids)


if __name__ == "__main__":
    main()