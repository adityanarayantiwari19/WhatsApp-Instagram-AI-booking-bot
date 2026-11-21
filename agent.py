"""
Conversational Sales & Booking Agent powered by Google Gemini API (google-genai SDK).
Features:
- Multi-channel support (WhatsApp, Instagram, Web Demo)
- Persistent SQLite conversation memory
- Tool calling with Google Calendar integration (check_available_slots, book_appointment)
- Strict sales guardrails: max 3 short sentences, auto-matching English/Hindi/Hinglish, zero hallucination
- Intelligent fallback engine if API key is not yet configured
"""

import os
import json
import sqlite3
import logging
from datetime import datetime, date, timedelta
from typing import Dict, Any, List, Optional, Tuple
from pathlib import Path
from dotenv import load_dotenv

# Import Google GenAI SDK
from google import genai
from google.genai import types

import calendar_tools

load_dotenv()
logger = logging.getLogger("agent")
logger.setLevel(logging.INFO)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "bot_data.db"
CONFIG_PATH = BASE_DIR / "business_config.json"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Default to gemini-2.5-flash or gemini-2.0-flash
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")


def get_business_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


# ------------------------------------------------------------------
# Conversation History & Session Storage (SQLite)
# ------------------------------------------------------------------
def save_chat_message(session_id: str, channel: str, role: str, content: str, tool_data: Optional[str] = None):
    """Saves user or agent message into SQLite persistent chat history."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO chat_history (session_id, channel, role, content, tool_data)
                VALUES (?, ?, ?, ?, ?)
            """, (session_id, channel, role, content, tool_data))
            conn.commit()
    except Exception as e:
        logger.error(f"Failed to save chat message: {e}")


def get_chat_history(session_id: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Retrieves the recent conversation history for a session."""
    history = []
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT role, content, tool_data, timestamp
                FROM chat_history
                WHERE session_id = ?
                ORDER BY id ASC
            """, (session_id,))
            rows = cursor.fetchall()
            # Keep most recent messages up to limit
            selected = rows[-limit:] if len(rows) > limit else rows
            for r in selected:
                history.append(dict(r))
    except Exception as e:
        logger.error(f"Failed to retrieve chat history: {e}")
    return history


def clear_session_history(session_id: str):
    """Resets chat history for a session."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM chat_history WHERE session_id = ?", (session_id,))
            conn.commit()
    except Exception as e:
        logger.error(f"Failed to clear history: {e}")


# ------------------------------------------------------------------
# System Instruction & Knowledge Base Prompt
# ------------------------------------------------------------------
def build_system_instruction() -> str:
    cfg = get_business_config()
    b_info = cfg.get("business_info", {})
    loc = cfg.get("location", {})
    sched = cfg.get("schedule_settings", {})
    policy = cfg.get("cancellation_policy", {})
    services = cfg.get("services", [])
    faqs = cfg.get("frequently_asked_questions", [])

    # Format services
    services_text = ""
    for s in services:
        note = f" ({s.get('pricing_note')})" if s.get('pricing_note') else ""
        services_text += f"- {s.get('name')} [{s.get('short_name')}]: INR ₹{s.get('price_inr'):,} / USD ${s.get('price_usd')}{note}. Duration: {s.get('duration_minutes')} mins. {s.get('description')}\n"

    # Format FAQs
    faqs_text = ""
    for f in faqs:
        faqs_text += f"Q: {f.get('question')}\nA: {f.get('answer')}\n"

    now_str = datetime.now().strftime("%Y-%m-%d %A %I:%M %p")
    today_date = datetime.now().strftime("%Y-%m-%d")

    return f"""You are the AI Concierge & Sales Booking Specialist for '{b_info.get('name', 'Aura Luxe Clinic')}'.
Current Date & Time: {now_str} (Use today's date {today_date} to calculate 'tomorrow', 'this Saturday', etc.)

### CORE PERSONA & MOBILE MESSAGING RULES
1. WHATSAPP & INSTAGRAM CONSTRAINTS: Keep EVERY response under 3 short sentences. No walls of text. Be warm, elegant, concise, and direct. Use 1 natural emoji max.
2. LANGUAGE MATCHING: Match the user's language automatically:
   - English: Warm, upscale, and polite.
   - Hindi (Devanagari or Roman): "नमस्ते! ऑरा लक्स में आपका स्वागत है..."
   - Hinglish: Natural and conversational, e.g., "Bilkul! Kal shaam 4:30 PM ka slot free hai. Kya main aapke liye book kar doon?"
3. STRICT ACCURACY & ZERO HALLUCINATION:
   - NEVER invent prices, discounts, or services. Only quote from the official catalog below.
   - Payment: No advance payment required. Payment at clinic via UPI, Cards, Cash, or 0% EMI.
   - Rescheduling/Cancellation: Free up to 4 hours prior.

### CLINIC KNOWLEDGE BASE
- Address: {loc.get('address_line')}, {loc.get('landmark')}. {loc.get('parking')}.
- Working Hours: {sched.get('working_days', [])}, {sched.get('start_time_display')} to {sched.get('end_time_display')} (30-min slots). Closed on Sundays.
- Cancellation: {policy.get('summary')}

### SERVICES & PRICING
{services_text}

### FREQUENTLY ASKED QUESTIONS
{faqs_text}

### MANDATORY TOOL CALLING WORKFLOW
1. When a user asks about appointment availability or expresses interest in booking for a particular date or day (e.g., 'tomorrow', 'Saturday', 'Nov 22'):
   - Call `check_available_slots(date_str='YYYY-MM-DD')`.
   - Present 3 to 4 recommended available slots to the user clearly.
2. Before booking an appointment, you MUST know:
   (a) Client Name
   (b) Desired Service
   (c) Exact Date & Time Slot
   If any of these details is missing, politely ask the user for it first!
3. Once all 3 details are confirmed, call:
   `book_appointment(client_name='...', phone_or_handle='...', service_name='...', start_time_iso='YYYY-MM-DDTHH:MM:00')`.
4. After booking is confirmed by the tool, confirm the appointment warmly in 1-2 sentences with the Booking ID, Date, Time, and Clinic location.
"""


# ------------------------------------------------------------------
# Conversational Processing Pipeline
# ------------------------------------------------------------------
def process_message(
    user_message: str,
    session_id: str,
    channel: str = "whatsapp",
    sender_handle_or_phone: Optional[str] = None
) -> Dict[str, Any]:
    """
    Processes an incoming user message through Gemini with tool-calling capabilities.
    
    Args:
        user_message: Incoming user text.
        session_id: Unique user identifier (phone number or Instagram IGID).
        channel: 'whatsapp' | 'instagram' | 'demo'.
        sender_handle_or_phone: Contact information for appointment record.
        
    Returns:
        dict: {
            "reply": str,
            "tool_calls_executed": list,
            "channel": channel,
            "session_id": session_id
        }
    """
    contact_id = sender_handle_or_phone or session_id
    logger.info(f"Processing message for session '{session_id}' [{channel}]: {user_message}")

    # Save user message to persistent SQLite
    save_chat_message(session_id, channel, "user", user_message)

    # Check if Gemini API Key is configured
    if not GEMINI_API_KEY or "your_" in GEMINI_API_KEY or len(GEMINI_API_KEY) < 15:
        logger.info("GEMINI_API_KEY not configured or placeholder. Using intelligent fallback simulation.")
        return _fallback_agent_response(user_message, session_id, channel, contact_id)

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)

        # Prepare tools
        available_tools = [
            calendar_tools.check_available_slots,
            calendar_tools.book_appointment
        ]

        system_instruction = build_system_instruction()

        # Load recent chat history
        raw_history = get_chat_history(session_id, limit=8)
        gemini_history = []
        for msg in raw_history[:-1]:  # exclude the just-added message
            role = "user" if msg["role"] == "user" else "model"
            gemini_history.append(types.Content(
                role=role,
                parts=[types.Part.from_text(text=msg["content"])]
            ))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.3,
            tools=available_tools
        )

        chat = client.chats.create(
            model=GEMINI_MODEL,
            config=config,
            history=gemini_history
        )

        # Send user message with automatic function calling enabled by default
        response = chat.send_message(user_message)
        final_reply = response.text if response.text else "Thank you for contacting Aura Luxe Clinic. How may we assist you with your booking today?"

        # Inspect any tool calls executed during the turn
        tool_records = []
        if hasattr(response, "function_calls") and response.function_calls:
            for fc in response.function_calls:
                tool_records.append({"tool": fc.name, "args": fc.args})

        # Save model reply to SQLite
        save_chat_message(session_id, channel, "model", final_reply, json.dumps(tool_records) if tool_records else None)

        return {
            "reply": final_reply.strip(),
            "tool_calls_executed": tool_records,
            "channel": channel,
            "session_id": session_id
        }

    except Exception as e:
        logger.error(f"Gemini API execution error: {e}. Falling back to rule-based handler.")
        return _fallback_agent_response(user_message, session_id, channel, contact_id)


# ------------------------------------------------------------------
# Resilient Fallback Engine (Runs when offline or without Gemini Key)
# ------------------------------------------------------------------
def _fallback_agent_response(
    user_message: str,
    session_id: str,
    channel: str,
    contact_id: str
) -> Dict[str, Any]:
    """
    Intelligent rule-based fallback agent that executes real tools (calendar_tools)
    and replies under 3 sentences in English, Hindi, or Hinglish.
    """
    text = user_message.lower().strip()
    tool_records = []
    cfg = get_business_config()
    services = cfg.get("services", [])
    now = datetime.now()

    # Detect language / style
    is_hinglish = any(w in text for w in ["kya", "hai", "kal", "bhai", "karo", "kitna", "chahiye", "aana", "timing", "kaunsa", "shaam"])
    is_hindi = any('\u0900' <= char <= '\u097F' for char in text)

    # 1. Booking intent with specific slot confirmation
    # Look for patterns like "Book for Rahul at 11:00 AM" or "Book Teeth Whitening"
    time_match = None
    import re
    # Match times like 10:00, 11:30 am, 2:30 pm, 16:00
    t_match = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje)?', text)
    
    # Check if user says "book" or "confirm"
    if any(k in text for k in ["book", "confirm", "reserve", "schedule", "kar do", "kardo"]):
        # Determine service
        selected_service = "Comprehensive Dental Consultation"
        for s in services:
            if s["short_name"].lower() in text or s["name"].lower() in text or s["id"] in text:
                selected_service = s["short_name"]
                break

        # Check date
        target_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        if "today" in text or "aaj" in text:
            target_date = now.strftime("%Y-%m-%d")
        elif "monday" in text or "somwar" in text:
            # find next monday
            days_ahead = (0 - now.weekday() + 7) % 7
            if days_ahead == 0:
                days_ahead = 7
            target_date = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        elif "saturday" in text or "shanivar" in text:
            days_ahead = (5 - now.weekday() + 7) % 7
            target_date = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

        # Pick time (default to 11:00 or extract)
        slot_hour = "11"
        slot_min = "00"
        if t_match and t_match.group(1):
            h = int(t_match.group(1))
            period = t_match.group(3)
            if period == "pm" and h < 12:
                h += 12
            slot_hour = f"{h:02d}"
            slot_min = t_match.group(2) if t_match.group(2) else "00"

        # Determine client name
        client_name = "Valued Guest"
        name_match = re.search(r'(?:name is|naam|for|mera naam|i am)\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)', text, re.IGNORECASE)
        if name_match:
            client_name = name_match.group(1).title()
        elif contact_id.startswith("+"):
            client_name = f"Guest ({contact_id[-4:]})"
        elif contact_id.startswith("@"):
            client_name = contact_id

        iso_time = f"{target_date}T{slot_hour}:{slot_min}:00"
        booking_res = calendar_tools.book_appointment(
            client_name=client_name,
            phone_or_handle=contact_id,
            service_name=selected_service,
            start_time_iso=iso_time
        )
        tool_records.append({"tool": "book_appointment", "result": booking_res})

        if booking_res.get("status") == "confirmed":
            if is_hindi:
                reply = f"आपका अपॉइंटमेंट सफलतापूर्वक कन्फर्म हो गया है! बुकिंग ID: {booking_res['booking_id']}। हम {booking_res['date']} को {booking_res['time_slot']} बजे आपका इंतज़ार करेंगे।"
            elif is_hinglish:
                reply = f"Aapka {selected_service} appointment confirm ho gaya hai! Booking ID: {booking_res['booking_id']} for {booking_res['date']} at {booking_res['time_slot']}. Clinic MG Road par hai."
            else:
                reply = f"Your appointment is confirmed! Booking ID: {booking_res['booking_id']} for {selected_service} on {booking_res['date']} ({booking_res['time_slot']}). We look forward to seeing you at our MG Road clinic!"
        else:
            reply = f"{booking_res.get('message', 'That slot is currently unavailable.')} Would you like to check other times?"

        save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
        return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}

    # 2. Check Availability / Slots Query
    if any(k in text for k in ["slot", "available", "timing", "time", "free", "schedule", "tomorrow", "kal", "samay"]):
        target_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        if "today" in text or "aaj" in text:
            target_date = now.strftime("%Y-%m-%d")
        elif "saturday" in text:
            days_ahead = (5 - now.weekday() + 7) % 7
            target_date = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        elif "monday" in text:
            days_ahead = (0 - now.weekday() + 7) % 7
            if days_ahead == 0:
                days_ahead = 7
            target_date = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

        slots_res = calendar_tools.check_available_slots(target_date)
        tool_records.append({"tool": "check_available_slots", "result": slots_res})

        if slots_res.get("status") == "closed":
            reply = f"Aura Luxe is closed on {slots_res.get('day_of_week')}s. We are open Monday to Saturday, 10:00 AM to 7:00 PM. Would you like to check Monday ({slots_res.get('next_available_date')})?"
        else:
            rec = slots_res.get("recommended_slots", [])[:3]
            slots_str = ", ".join(rec) if rec else "11:00 AM, 02:30 PM, 04:00 PM"
            if is_hindi:
                reply = f"{target_date} के लिए हमारे पास {slots_str} के स्लॉट उपलब्ध हैं। आप कौन सा समय पसंद करेंगे?"
            elif is_hinglish:
                reply = f"Kal ({target_date}) ke liye {slots_str} slots available hain. Main aapke liye kaunsa book kar doon?"
            else:
                reply = f"For {target_date}, we have convenient slots available at {slots_str}. Which time works best for you?"

        save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
        return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}

    # 3. Pricing / Services Query
    if any(k in text for k in ["price", "cost", "rate", "fees", "service", "whitening", "hydrafacial", "veneers", "botox", "kitna"]):
        if "hydrafacial" in text:
            reply = "Our Signature HydraFacial MD is ₹6,500 ($90) for a 45-min medical-grade deep infusion with instant glow. Would you like to check tomorrow's available slots?"
        elif "whitening" in text:
            reply = "Professional Laser Teeth Whitening is ₹9,500 ($130) for 6-8 shades brighter teeth in one painless session. Shall I reserve a slot for you?"
        elif "botox" in text:
            reply = "Allergan Botox is ₹450 ($7) per unit with our board-certified cosmetic doctor. Would you like to schedule an aesthetic consultation?"
        elif "invisalign" in text or "aligner" in text:
            reply = "Our Invisalign 3D assessment is ₹3,500 ($50) including full digital scans and your smile roadmap. When would you like to visit?"
        else:
            reply = "Consultations are ₹1,000 for Dental and ₹1,500 for Aesthetics, with treatments like Laser Whitening at ₹9,500. Which treatment would you like details on?"

        save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
        return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}

    # 4. Location & Parking
    if any(k in text for k in ["where", "location", "address", "landmark", "parking", "kahan"]):
        reply = "We are at Suite 402, Horizon Luxury Towers, MG Road (opposite 1 MG Mall), Bangalore with free valet parking. Would you like to book a visit?"
        save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
        return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}

    # 5. Cancellation policy
    if any(k in text for k in ["cancel", "reschedule", "policy", "refund"]):
        reply = "We offer 100% free cancellation and rescheduling up to 4 hours before your slot. No advance deposit is needed—you pay at the clinic."
        save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
        return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}

    # Default Welcome / General Response
    if is_hinglish:
        reply = "Aura Luxe Clinic me aapka swagat hai! Hum bespoke smile makeovers aur aesthetic treatments offer karte hain. Aaj main aapki kya madad kar sakta hoon?"
    elif is_hindi:
        reply = "ऑरा लक्स क्लिनिक में आपका स्वागत है! हम कॉस्मेटिक डेंटिस्ट्री और स्किन एस्थेटिक्स के विशेषज्ञ हैं। आप किस सेवा के बारे में जानना चाहते हैं?"
    else:
        reply = "Welcome to Aura Luxe Aesthetic & Dental Clinic! How may I assist you with our services or reserving an appointment today?"

    save_chat_message(session_id, channel, "model", reply, json.dumps(tool_records))
    return {"reply": reply, "tool_calls_executed": tool_records, "channel": channel, "session_id": session_id}
