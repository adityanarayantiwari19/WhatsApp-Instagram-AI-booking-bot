"""
Google Calendar API & Slot Management Module
Provides Gemini function-calling tools:
1. check_available_slots(date_str: str) -> dict
2. book_appointment(client_name: str, phone_or_handle: str, service_name: str, start_time_iso: str) -> dict
"""

import os
import json
import uuid
import sqlite3
import logging
from datetime import datetime, date, time, timedelta
from typing import Dict, Any, List, Optional
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("calendar_tools")
logger.setLevel(logging.INFO)

# Config & paths
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "bot_data.db"
CONFIG_PATH = BASE_DIR / "business_config.json"

TIMEZONE_DEFAULT = os.getenv("CLINIC_TIMEZONE", "Asia/Kolkata")
CREDENTIALS_FILE = os.getenv("GOOGLE_CALENDAR_CREDENTIALS_FILE", "credentials.json")
CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")

# Load business config
def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

BUSINESS_CONFIG = load_config()


def init_db():
    """Initializes local SQLite tables for appointments, sessions, and deduplication."""
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        # Appointments table (records all bookings, serves as local mirror / primary when offline)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS appointments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                booking_id TEXT UNIQUE NOT NULL,
                client_name TEXT NOT NULL,
                phone_or_handle TEXT NOT NULL,
                service_name TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                date_str TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'confirmed',
                gcal_event_id TEXT,
                gcal_link TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Conversation history table for persistent session memory
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                channel TEXT NOT NULL, -- 'whatsapp' | 'instagram' | 'demo'
                role TEXT NOT NULL,    -- 'user' | 'model' | 'tool'
                content TEXT,
                tool_data TEXT,        -- JSON string of tool calls or responses
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Webhook deduplication table to ignore duplicate Meta payloads
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS webhook_dedup (
                message_id TEXT PRIMARY KEY,
                channel TEXT NOT NULL,
                processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()

init_db()


# ------------------------------------------------------------------
# Google Calendar API Client Setup
# ------------------------------------------------------------------
def get_gcal_service():
    """
    Attempts to initialize Google Calendar API service using:
    1. Service account JSON file
    2. OAuth client secret file
    Returns Google Calendar resource object or None if credentials are not configured.
    """
    creds_path = BASE_DIR / CREDENTIALS_FILE
    if not creds_path.exists():
        # Fall back to root or env path
        creds_path = Path(CREDENTIALS_FILE)

    if not creds_path.exists():
        logger.info(f"Google Calendar credentials not found at '{creds_path}'. Using local SQLite calendar engine.")
        return None

    try:
        from googleapiclient.discovery import build
        from google.oauth2 import service_account

        # Try as service account first
        scopes = ['https://www.googleapis.com/auth/calendar']
        try:
            creds = service_account.Credentials.from_service_account_file(
                str(creds_path), scopes=scopes
            )
            service = build('calendar', 'v3', credentials=creds)
            logger.info("Successfully connected to Google Calendar via Service Account.")
            return service
        except Exception as sa_err:
            logger.debug(f"Service account load failed: {sa_err}. Trying OAuth credentials...")

        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), scopes)
        creds = flow.run_local_server(port=0)
        service = build('calendar', 'v3', credentials=creds)
        logger.info("Successfully connected to Google Calendar via OAuth.")
        return service
    except Exception as e:
        logger.warning(f"Could not initialize Google Calendar API: {e}. Fallback to SQLite calendar active.")
        return None


# ------------------------------------------------------------------
# Slot Generation & Verification Helpers
# ------------------------------------------------------------------
def get_booked_slots_for_date(target_date: str) -> List[str]:
    """
    Returns a list of start times (format 'HH:MM') that are already booked for target_date.
    Checks both Google Calendar (if connected) and local SQLite storage.
    """
    booked_times = set()

    # 1. Local SQLite check
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT start_time FROM appointments 
                WHERE date_str = ? AND status = 'confirmed'
            """, (target_date,))
            rows = cursor.fetchall()
            for (start_iso,) in rows:
                try:
                    dt = datetime.fromisoformat(start_iso)
                    booked_times.add(dt.strftime("%H:%M"))
                except Exception:
                    pass
    except Exception as e:
        logger.error(f"Error checking local appointments: {e}")

    # 2. Google Calendar API check (if configured)
    gcal = get_gcal_service()
    if gcal:
        try:
            time_min = f"{target_date}T00:00:00Z"
            time_max = f"{target_date}T23:59:59Z"
            events_result = gcal.events().list(
                calendarId=CALENDAR_ID,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy='startTime'
            ).execute()
            events = events_result.get('items', [])
            for event in events:
                start_raw = event.get('start', {}).get('dateTime') or event.get('start', {}).get('date')
                if start_raw and 'T' in start_raw:
                    dt = datetime.fromisoformat(start_raw.replace('Z', '+00:00'))
                    booked_times.add(dt.strftime("%H:%M"))
        except Exception as e:
            logger.warning(f"Google Calendar slot check failed: {e}")

    return sorted(list(booked_times))


# ------------------------------------------------------------------
# Exposed Tool 1: check_available_slots
# ------------------------------------------------------------------
def check_available_slots(date_str: str) -> Dict[str, Any]:
    """
    Check free 30-minute appointment slots during business hours (10:00 AM - 7:00 PM).
    
    Args:
        date_str: Target date in 'YYYY-MM-DD' format (e.g., '2026-11-21').
        
    Returns:
        dict: A structured dictionary containing available slots, day of the week, and booking advice.
    """
    logger.info(f"Tool check_available_slots invoked for date: {date_str}")
    
    # Clean input
    date_str = str(date_str).strip()
    try:
        target_dt = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return {
            "status": "error",
            "message": f"Invalid date format '{date_str}'. Please provide the date in YYYY-MM-DD format (e.g. 2026-11-21)."
        }

    day_name = target_dt.strftime("%A")
    closed_days = BUSINESS_CONFIG.get("schedule_settings", {}).get("closed_days", ["Sunday"])

    # Check if clinic is closed on this day
    if day_name in closed_days:
        next_day = target_dt + timedelta(days=1)
        return {
            "status": "closed",
            "date": date_str,
            "day_of_week": day_name,
            "message": f"Aura Luxe Clinic is closed on {day_name}s. We are open Monday to Saturday, 10:00 AM - 7:00 PM.",
            "next_available_date": next_day.strftime("%Y-%m-%d"),
            "available_slots": []
        }

    # Business hours: 10:00 AM to 7:00 PM (19:00) with 30-min slots
    start_hour, start_min = 10, 0
    end_hour, end_min = 19, 0
    slot_minutes = BUSINESS_CONFIG.get("schedule_settings", {}).get("slot_duration_minutes", 30)
    lunch_break = "13:30"  # 1:30 PM - 2:00 PM reserved for sanitization & lunch

    all_slots = []
    curr_time = datetime.combine(target_dt, time(start_hour, start_min))
    end_time_dt = datetime.combine(target_dt, time(end_hour, end_min))

    while curr_time < end_time_dt:
        time_24 = curr_time.strftime("%H:%M")
        # Exclude lunch break
        if time_24 != lunch_break:
            all_slots.append(time_24)
        curr_time += timedelta(minutes=slot_minutes)

    # Filter out already booked slots
    booked = get_booked_slots_for_date(date_str)
    available_24 = [s for s in all_slots if s not in booked]

    # Convert to friendly 12-hour AM/PM format
    formatted_available = []
    for s in available_24:
        t_obj = datetime.strptime(s, "%H:%M")
        formatted_available.append(t_obj.strftime("%I:%M %p"))

    return {
        "status": "success",
        "date": date_str,
        "day_of_week": day_name,
        "business_hours": "10:00 AM - 07:00 PM",
        "total_available_slots": len(formatted_available),
        "available_slots": formatted_available,
        "recommended_slots": formatted_available[:4] if formatted_available else [],
        "note": "Each slot is 30 minutes. To book, please confirm client name, service, and chosen slot."
    }


# ------------------------------------------------------------------
# Exposed Tool 2: book_appointment
# ------------------------------------------------------------------
def book_appointment(client_name: str, phone_or_handle: str, service_name: str, start_time_iso: str) -> Dict[str, Any]:
    """
    Creates a clinic appointment on Google Calendar and local database.
    
    Args:
        client_name: Full name of the client (e.g., 'Ananya Sharma').
        phone_or_handle: Client's phone number or Instagram handle (e.g., '+919876543210' or '@ananya_s').
        service_name: Name of the service/treatment (e.g., 'Teeth Whitening', 'HydraFacial MD').
        start_time_iso: Start time in ISO-8601 format (e.g. '2026-11-21T11:00:00').
        
    Returns:
        dict: Confirmation details including booking ID, time, date, and location.
    """
    logger.info(f"Tool book_appointment invoked: name='{client_name}', service='{service_name}', time='{start_time_iso}'")
    
    # Parse and validate start time
    try:
        # Handle various ISO shapes
        clean_time = start_time_iso.replace("Z", "").split("+")[0]
        start_dt = datetime.fromisoformat(clean_time)
    except Exception as err:
        return {
            "status": "error",
            "message": f"Could not parse start_time_iso '{start_time_iso}'. Please provide a valid ISO format like '2026-11-21T11:00:00'."
        }

    date_str = start_dt.strftime("%Y-%m-%d")
    time_24 = start_dt.strftime("%H:%M")
    slot_minutes = BUSINESS_CONFIG.get("schedule_settings", {}).get("slot_duration_minutes", 30)
    end_dt = start_dt + timedelta(minutes=slot_minutes)
    end_time_iso = end_dt.isoformat()

    # Validate within working hours (10:00 to 19:00)
    if start_dt.hour < 10 or (start_dt.hour == 18 and start_dt.minute > 30) or start_dt.hour >= 19:
        return {
            "status": "error",
            "message": f"Appointment time {start_dt.strftime('%I:%M %p')} is outside business hours (10:00 AM - 7:00 PM)."
        }

    # Verify not Sunday
    if start_dt.strftime("%A") in ["Sunday"]:
        return {
            "status": "error",
            "message": "Aura Luxe Clinic is closed on Sundays. Please select a slot between Monday and Saturday."
        }

    # Check for conflict
    booked_slots = get_booked_slots_for_date(date_str)
    if time_24 in booked_slots:
        return {
            "status": "conflict",
            "message": f"The slot at {start_dt.strftime('%I:%M %p')} on {date_str} has just been taken. Please choose another available slot.",
            "date": date_str
        }

    # Generate unique booking ID: ALC-YYYYMMDD-XXXX
    unique_suffix = uuid.uuid4().hex[:4].upper()
    booking_id = f"ALC-{target_tag(date_str)}-{unique_suffix}"

    gcal_event_id = None
    gcal_link = None
    storage_engine = "local_sqlite"

    # Attempt Google Calendar Insertion
    gcal = get_gcal_service()
    if gcal:
        try:
            event_body = {
                "summary": f"Aura Luxe: {service_name} - {client_name}",
                "description": (
                    f"Aura Luxe Aesthetic & Dental Clinic\n"
                    f"-----------------------------------------\n"
                    f"Booking ID: {booking_id}\n"
                    f"Client Name: {client_name}\n"
                    f"Contact: {phone_or_handle}\n"
                    f"Service: {service_name}\n"
                    f"Status: Confirmed\n"
                    f"Notes: Booked via AI WhatsApp/Instagram Sales Agent."
                ),
                "location": BUSINESS_CONFIG.get("location", {}).get("address_line", "MG Road, Bangalore"),
                "start": {
                    "dateTime": f"{date_str}T{time_24}:00",
                    "timeZone": TIMEZONE_DEFAULT
                },
                "end": {
                    "dateTime": f"{end_dt.strftime('%Y-%m-%d')}T{end_dt.strftime('%H:%M')}:00",
                    "timeZone": TIMEZONE_DEFAULT
                },
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "popup", "minutes": 120},
                        {"method": "email", "minutes": 1440}
                    ]
                }
            }
            created_event = gcal.events().insert(calendarId=CALENDAR_ID, body=event_body).execute()
            gcal_event_id = created_event.get("id")
            gcal_link = created_event.get("htmlLink")
            storage_engine = "google_calendar_and_sqlite"
            logger.info(f"Google Calendar event created successfully. ID: {gcal_event_id}")
        except Exception as gcal_err:
            logger.warning(f"Could not create Google Calendar event: {gcal_err}. Falling back to SQLite record.")

    # Save to SQLite database
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO appointments (
                    booking_id, client_name, phone_or_handle, service_name,
                    start_time, end_time, date_str, status, gcal_event_id, gcal_link
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                booking_id, client_name, phone_or_handle, service_name,
                start_dt.isoformat(), end_time_iso, date_str, "confirmed",
                gcal_event_id, gcal_link
            ))
            conn.commit()
    except Exception as db_err:
        logger.error(f"Failed to record appointment in SQLite: {db_err}")
        return {
            "status": "error",
            "message": f"Database recording error: {db_err}"
        }

    formatted_time_display = f"{start_dt.strftime('%I:%M %p')} - {end_dt.strftime('%I:%M %p')}"
    clinic_addr = BUSINESS_CONFIG.get("location", {}).get("address_line", "MG Road, Bangalore")

    return {
        "status": "confirmed",
        "booking_id": booking_id,
        "client_name": client_name,
        "phone_or_handle": phone_or_handle,
        "service": service_name,
        "date": date_str,
        "day": start_dt.strftime("%A"),
        "time_slot": formatted_time_display,
        "clinic_location": clinic_addr,
        "google_calendar_link": gcal_link,
        "storage_mode": storage_engine,
        "message": f"Appointment successfully confirmed for {client_name} on {start_dt.strftime('%A, %b %d')} at {start_dt.strftime('%I:%M %p')}."
    }


def target_tag(date_str: str) -> str:
    """Helper to format YYYY-MM-DD into YYYYMMDD"""
    return date_str.replace("-", "")


def list_recent_appointments(limit: int = 15) -> List[Dict[str, Any]]:
    """Fetches recent appointments for the demo dashboard view."""
    appointments = []
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT booking_id, client_name, phone_or_handle, service_name,
                       start_time, end_time, date_str, status, gcal_link, created_at
                FROM appointments
                ORDER BY id DESC
                LIMIT ?
            """, (limit,))
            rows = cursor.fetchall()
            for r in rows:
                appointments.append(dict(r))
    except Exception as e:
        logger.error(f"Error fetching appointments: {e}")
    return appointments
