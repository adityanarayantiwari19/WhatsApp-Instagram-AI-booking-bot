"""
FastAPI Server & Webhook Handler for WhatsApp & Instagram AI Sales & Booking Bot
Includes:
- Meta Webhook Verification (GET /webhook)
- Meta Webhook Processor (POST /webhook) with BackgroundTasks & Deduplication
- Interactive Web Demo UI (GET /demo)
- Demo Simulator APIs (POST /api/demo/chat, GET /api/demo/appointments, etc.)
- Health Check (GET /health)
"""

import os
import sqlite3
import logging
from typing import Dict, Any, Optional, List
from pathlib import Path
from dotenv import load_dotenv

from fastapi import FastAPI, Request, Query, BackgroundTasks, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import calendar_tools
import messaging
import agent

load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("main_server")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "bot_data.db"
WEBHOOK_VERIFY_TOKEN = os.getenv("WEBHOOK_VERIFY_TOKEN", "aura_luxe_secure_token_2025")

app = FastAPI(
    title="WhatsApp & Instagram AI Sales & Booking Bot",
    description="Production-ready conversational sales & booking agent with Gemini and Google Calendar.",
    version="1.0.0"
)

# Enable CORS for demo and web integrations
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------
# Webhook Deduplication Helpers
# ------------------------------------------------------------------
def is_message_already_processed(message_id: str, channel: str) -> bool:
    """Checks SQLite dedup table to ignore duplicate Meta payloads."""
    if not message_id:
        return False
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM webhook_dedup WHERE message_id = ?", (message_id,))
            exists = cursor.fetchone()
            if exists:
                return True
            cursor.execute(
                "INSERT INTO webhook_dedup (message_id, channel) VALUES (?, ?)",
                (message_id, channel)
            )
            conn.commit()
            return False
    except Exception as e:
        logger.error(f"Error checking webhook dedup: {e}")
        return False


# ------------------------------------------------------------------
# Background Task: Asynchronous Message Processing
# ------------------------------------------------------------------
def background_process_and_reply(
    channel: str,
    sender_id: str,
    user_text: str,
    message_id: str
):
    """
    Executes Gemini conversational reasoning and sends response back via Meta APIs.
    Runs asynchronously in FastAPI background tasks so Meta webhook immediately receives HTTP 200.
    """
    try:
        logger.info(f"Background task starting for {channel} message {message_id} from {sender_id}")
        
        # Run agent logic
        agent_res = agent.process_message(
            user_message=user_text,
            session_id=sender_id,
            channel=channel,
            sender_handle_or_phone=sender_id
        )
        reply_text = agent_res.get("reply", "")

        # Dispatch reply to corresponding channel
        if channel == "whatsapp":
            messaging.send_whatsapp_message(to_number=sender_id, message_text=reply_text)
        elif channel == "instagram":
            messaging.send_instagram_message(recipient_id=sender_id, message_text=reply_text)

        logger.info(f"Background task completed for {sender_id}. Reply sent.")
    except Exception as e:
        logger.error(f"Error in background_process_and_reply: {e}", exc_info=True)


# ------------------------------------------------------------------
# 1. Meta Webhook Verification (GET /webhook)
# ------------------------------------------------------------------
@app.get("/webhook")
async def verify_webhook(
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
):
    """
    Meta Webhook Verification Handshake.
    Handles verification for both WhatsApp Cloud API and Instagram Messaging webhooks.
    """
    logger.info(f"Received webhook verification: mode={hub_mode}, token={hub_verify_token}")
    
    if hub_mode == "subscribe" and hub_verify_token == WEBHOOK_VERIFY_TOKEN:
        logger.info("Webhook verification SUCCESS.")
        # Return hub.challenge directly as plain text with status 200
        return PlainTextResponse(content=hub_challenge or "", status_code=200)
    
    logger.warning("Webhook verification FAILED: token mismatch or invalid mode.")
    raise HTTPException(status_code=403, detail="Verification token mismatch")


# ------------------------------------------------------------------
# 2. Meta Webhook Ingestion (POST /webhook)
# ------------------------------------------------------------------
@app.post("/webhook")
async def handle_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Ingests inbound events from Meta WhatsApp Cloud API and Instagram Graph API.
    Returns HTTP 200 immediately to prevent Meta webhook timeout, queueing response logic.
    """
    try:
        body = await request.json()
    except Exception:
        # Some Meta ping requests may have empty body
        return JSONResponse({"status": "invalid_json"}, status_code=200)

    # Detect object type: 'whatsapp_business_account' or 'instagram' or 'page'
    obj = body.get("object", "")

    # --------------------------------------------------------------
    # A. WhatsApp Cloud API Payload Parsing
    # --------------------------------------------------------------
    if obj == "whatsapp_business_account":
        entries = body.get("entry", [])
        for entry in entries:
            for change in entry.get("changes", []):
                value = change.get("value", {})
                messages = value.get("messages", [])
                for msg in messages:
                    # Ignore status receipts (sent, delivered, read)
                    msg_type = msg.get("type")
                    if msg_type == "text":
                        msg_id = msg.get("id")
                        from_number = msg.get("from")
                        user_text = msg.get("text", {}).get("body", "")

                        # Deduplication check
                        if is_message_already_processed(msg_id, "whatsapp"):
                            logger.info(f"Duplicate WhatsApp message {msg_id} ignored.")
                            continue

                        logger.info(f"Inbound WhatsApp from {from_number}: {user_text}")
                        # Enqueue background task
                        background_tasks.add_task(
                            background_process_and_reply,
                            channel="whatsapp",
                            sender_id=from_number,
                            user_text=user_text,
                            message_id=msg_id
                        )

        return JSONResponse({"status": "received", "channel": "whatsapp"}, status_code=200)

    # --------------------------------------------------------------
    # B. Instagram Direct Messages Payload Parsing
    # --------------------------------------------------------------
    elif obj in ["instagram", "page"]:
        entries = body.get("entry", [])
        for entry in entries:
            messaging_events = entry.get("messaging", [])
            for event in messaging_events:
                # Check for inbound message
                if "message" in event:
                    msg_obj = event.get("message", {})
                    # Skip echo messages sent by our own bot
                    if msg_obj.get("is_echo"):
                        continue

                    msg_id = msg_obj.get("mid")
                    sender_id = event.get("sender", {}).get("id")
                    user_text = msg_obj.get("text", "")

                    if not user_text:
                        continue

                    # Deduplication check
                    if is_message_already_processed(msg_id, "instagram"):
                        logger.info(f"Duplicate Instagram message {msg_id} ignored.")
                        continue

                    logger.info(f"Inbound Instagram DM from {sender_id}: {user_text}")
                    # Enqueue background task
                    background_tasks.add_task(
                        background_process_and_reply,
                        channel="instagram",
                        sender_id=sender_id,
                        user_text=user_text,
                        message_id=msg_id
                    )

        return JSONResponse({"status": "received", "channel": "instagram"}, status_code=200)

    # Generic ACK for unknown or status pings
    return JSONResponse({"status": "unhandled_object", "object": obj}, status_code=200)


# ------------------------------------------------------------------
# 3. Interactive Web Demo & Showcase APIs (GET /demo)
# ------------------------------------------------------------------
class DemoChatRequest(BaseModel):
    message: str
    session_id: str = "demo_client_1"
    channel: str = "whatsapp"
    client_contact: Optional[str] = "+91 98765 00000"


@app.get("/demo", response_class=HTMLResponse)
async def serve_demo():
    """Serves the interactive browser simulation dashboard."""
    html_file = BASE_DIR / "dashboard.html"
    if not html_file.exists():
        return HTMLResponse("<h3>dashboard.html not found</h3>", status_code=404)
    with open(html_file, "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.post("/api/demo/chat")
async def demo_chat(payload: DemoChatRequest):
    """
    Direct endpoint for the browser simulator to interact with the agent.
    Returns agent reply and tool calls executed.
    """
    res = agent.process_message(
        user_message=payload.message,
        session_id=payload.session_id,
        channel=payload.channel,
        sender_handle_or_phone=payload.client_contact
    )
    return JSONResponse(res)


@app.get("/api/demo/appointments")
async def demo_get_appointments(limit: int = 15):
    """Returns recent booked appointments for live dashboard preview."""
    appointments = calendar_tools.list_recent_appointments(limit=limit)
    return JSONResponse({"appointments": appointments, "total": len(appointments)})


@app.get("/api/demo/slots")
async def demo_get_slots(date: str):
    """Returns available slots for the given date."""
    slots = calendar_tools.check_available_slots(date)
    return JSONResponse(slots)


@app.get("/api/demo/config")
async def demo_get_config():
    """Returns current business_config.json for live UI inspection."""
    return JSONResponse(agent.get_business_config())


@app.post("/api/demo/reset")
async def demo_reset(session_id: str = Query("demo_client_1")):
    """Clears conversation history for the demo session."""
    agent.clear_session_history(session_id)
    return JSONResponse({"status": "cleared", "session_id": session_id})


# ------------------------------------------------------------------
# 4. Health & Status Check
# ------------------------------------------------------------------
@app.get("/health")
async def health_check():
    """Returns server and subsystem health status."""
    gcal_active = calendar_tools.get_gcal_service() is not None
    gemini_key_set = bool(os.getenv("GEMINI_API_KEY") and len(os.getenv("GEMINI_API_KEY")) > 15)
    return JSONResponse({
        "status": "healthy",
        "service": "WhatsApp & Instagram AI Sales Bot",
        "calendar_engine": "Google Calendar API" if gcal_active else "SQLite Persistent Calendar (Google Calendar API ready)",
        "gemini_api_configured": gemini_key_set,
        "model": agent.GEMINI_MODEL
    })


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("main:app", host=host, port=port, reload=True)
