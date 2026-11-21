"""
Messaging Module
Handles outbound messaging via:
- Meta WhatsApp Cloud API (v21.0)
- Meta Instagram Graph API (v21.0)
- Calendly fallback link generator
"""

import os
import re
import logging
import urllib.parse
from typing import Dict, Any, Optional
import requests
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("messaging")
logger.setLevel(logging.INFO)

WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_ACCESS_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
INSTAGRAM_PAGE_ID = os.getenv("INSTAGRAM_PAGE_ID", "me")
INSTAGRAM_ACCESS_TOKEN = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")
CALENDLY_BASE_URL = os.getenv("CALENDLY_URL", "https://calendly.com/auraluxeclinic/consultation")


def clean_phone_number(phone: str) -> str:
    """Strips formatting and '+' sign to format required by Meta Cloud API (e.g., 919876543210)."""
    digits = re.sub(r"[^\d]", "", str(phone))
    return digits


# ------------------------------------------------------------------
# 1. WhatsApp Cloud API
# ------------------------------------------------------------------
def send_whatsapp_message(to_number: str, message_text: str, preview_url: bool = False) -> Dict[str, Any]:
    """
    Sends a text message reply via Meta WhatsApp Cloud API.
    
    Args:
        to_number: Recipient's phone number with country code (e.g., '+919876543210' or '919876543210').
        message_text: Message content (recommended <= 3 short sentences for mobile readability).
        preview_url: Whether to enable URL link previews.
        
    Returns:
        dict: Response status with Meta message ID or simulated status.
    """
    clean_to = clean_phone_number(to_number)
    
    # Check if credentials are placeholders or empty
    if not WHATSAPP_ACCESS_TOKEN or "your_" in WHATSAPP_ACCESS_TOKEN or not WHATSAPP_PHONE_NUMBER_ID or "your_" in WHATSAPP_PHONE_NUMBER_ID:
        logger.info(f"[SIMULATED WHATSAPP OUTBOUND] To: {clean_to} | Content: {message_text}")
        return {
            "status": "simulated",
            "channel": "whatsapp",
            "recipient": clean_to,
            "message": message_text,
            "note": "Meta WhatsApp Cloud API credentials not configured. Message simulated successfully."
        }

    url = f"https://graph.facebook.com/v21.0/{WHATSAPP_PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": clean_to,
        "type": "text",
        "text": {
            "preview_url": preview_url,
            "body": message_text
        }
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        res_data = response.json()
        if response.status_code in [200, 201]:
            logger.info(f"WhatsApp message sent to {clean_to}. Meta ID: {res_data.get('messages', [{}])[0].get('id')}")
            return {"status": "success", "channel": "whatsapp", "meta_response": res_data}
        else:
            logger.error(f"WhatsApp API Error {response.status_code}: {res_data}")
            return {"status": "error", "channel": "whatsapp", "meta_response": res_data}
    except Exception as e:
        logger.error(f"Failed to post to WhatsApp Cloud API: {e}")
        return {"status": "exception", "channel": "whatsapp", "error": str(e)}


# ------------------------------------------------------------------
# 2. Instagram Graph API (Direct Messages)
# ------------------------------------------------------------------
def send_instagram_message(recipient_id: str, message_text: str) -> Dict[str, Any]:
    """
    Sends a direct message reply to an Instagram user via Meta Graph API.
    
    Args:
        recipient_id: Instagram Scoped User ID (IGSID) or PSID from webhook payload.
        message_text: Message content to deliver.
        
    Returns:
        dict: Response status with Meta message ID or simulated status.
    """
    clean_id = str(recipient_id).strip()

    # Check if credentials are placeholders or empty
    if not INSTAGRAM_ACCESS_TOKEN or "your_" in INSTAGRAM_ACCESS_TOKEN:
        logger.info(f"[SIMULATED INSTAGRAM OUTBOUND] To: {clean_id} | Content: {message_text}")
        return {
            "status": "simulated",
            "channel": "instagram",
            "recipient": clean_id,
            "message": message_text,
            "note": "Meta Instagram Graph API credentials not configured. Message simulated successfully."
        }

    url = f"https://graph.facebook.com/v21.0/me/messages"
    headers = {
        "Authorization": f"Bearer {INSTAGRAM_ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }
    payload = {
        "recipient": {"id": clean_id},
        "message": {"text": message_text}
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        res_data = response.json()
        if response.status_code in [200, 201]:
            logger.info(f"Instagram DM sent to {clean_id}. Meta ID: {res_data.get('message_id')}")
            return {"status": "success", "channel": "instagram", "meta_response": res_data}
        else:
            logger.error(f"Instagram API Error {response.status_code}: {res_data}")
            return {"status": "error", "channel": "instagram", "meta_response": res_data}
    except Exception as e:
        logger.error(f"Failed to post to Instagram Graph API: {e}")
        return {"status": "exception", "channel": "instagram", "error": str(e)}


# ------------------------------------------------------------------
# 3. Calendly Fallback Link Generator
# ------------------------------------------------------------------
def generate_calendly_fallback(service_name: str = "", client_name: str = "", email: str = "") -> str:
    """
    Generates an optimized Calendly scheduling link pre-filled with client and service info.
    """
    base_url = CALENDLY_BASE_URL
    params = {}
    if client_name:
        params["name"] = client_name
    if email:
        params["email"] = email
    if service_name:
        params["a1"] = service_name  # Custom answer field in Calendly

    if params:
        query_string = urllib.parse.urlencode(params)
        return f"{base_url}?{query_string}"
    return base_url


def format_calendly_fallback_message(service_name: str = "", client_name: str = "") -> str:
    """Returns a ready-to-send concise fallback text for mobile chat."""
    link = generate_calendly_fallback(service_name=service_name, client_name=client_name)
    return f"Prefer picking a time directly on our calendar? You can book your slot in 30 seconds here: {link}"
