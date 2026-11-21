# 💎 Production WhatsApp & Instagram AI Sales & Booking Bot

A production-ready conversational sales & appointment booking AI agent built with **FastAPI**, **Google Gemini API (`google-genai` SDK with function calling)**, and **Google Calendar API**.

Engineered for luxury medical, aesthetic, and dental clinics (pre-configured for **Aura Luxe Aesthetic & Dental Clinic**), easily customizable for any service business.

---

## 🚀 Key Features

- **Omnichannel Support**: Native Meta Cloud API webhook integration for **WhatsApp** and **Instagram Direct Messages (DMs)**.
- **FastAPI BackgroundTasks Architecture**: Responds to Meta webhooks with `HTTP 200` instantly within milliseconds to eliminate timeout issues.
- **Webhook Deduplication**: SQLite deduplication engine automatically detects and ignores re-delivered Meta message IDs.
- **Google Gemini 2.5 Flash Agent**:
  - Max 3 short sentences per message constraint for mobile reading.
  - Automatic language matching: **English**, **Hindi**, and natural **Hinglish**.
  - Zero hallucination guardrail: Prices and availability are strictly queried from `business_config.json` and calendar tools.
- **Google Calendar API Integration (with SQLite Hybrid Persistence)**:
  - `check_available_slots(date_str)`: Calculates free 30-minute intervals between 10:00 AM - 7:00 PM.
  - `book_appointment(...)`: Validates slot, prevents double bookings, creates the Google Calendar event, and generates a unique confirmation ID (`ALC-YYYYMMDD-XXXX`).
- **Interactive Web Demo Simulator (`GET /demo`)**:
  - Test live inside your browser without waiting for Meta business verification.
  - Toggle between WhatsApp and Instagram DM visual themes.
  - Live Booked Appointments feed and 30-min slot inspector.
- **Calendly Smart Fallback**: Automatically generates pre-filled self-booking links for clients who prefer manual scheduling.

---

## 📁 Project Architecture

```
WhatsApp AI Sales & Booking Bot/
├── main.py                  # FastAPI server, webhook verification & background processor
├── agent.py                 # Gemini conversational sales agent with persistent session memory
├── calendar_tools.py        # Google Calendar API integration & 30-min slot management
├── messaging.py             # Meta WhatsApp Cloud API & Instagram Graph API dispatchers
├── business_config.json     # Clinic services, INR/USD pricing, operating hours, & policies
├── dashboard.html           # Interactive web chat simulator served at GET /demo
├── .env.example             # Documented environment variables template
├── requirements.txt         # Production Python dependencies
├── data/                    # SQLite database directory (chat history, bookings, deduplication)
└── README.md                # Documentation & setup guide
```

---

## 🛠️ Quickstart & Local Setup

### 1. Create Virtual Environment & Install Dependencies

```powershell
# Create virtual environment
python -m venv .venv

# Activate virtual environment
# Windows:
.\.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env`:

```powershell
cp .env.example .env
```

Edit `.env` and fill in your keys:
- `GEMINI_API_KEY`: Get from [Google AI Studio](https://aistudio.google.com/app/apikey).
- `WEBHOOK_VERIFY_TOKEN`: Any secure passphrase (e.g. `aura_luxe_secure_token_2025`).
- `WHATSAPP_PHONE_NUMBER_ID` & `WHATSAPP_ACCESS_TOKEN`: From Meta Developer Portal.
- `INSTAGRAM_PAGE_ID` & `INSTAGRAM_ACCESS_TOKEN`: From Meta Developer Portal.
- `GOOGLE_CALENDAR_CREDENTIALS_FILE`: Path to your `credentials.json` (Service Account or OAuth).

> **Note**: If `credentials.json` or Meta tokens are not yet provided, the application runs seamlessly in **Local Hybrid Mode** using SQLite, so you can test all booking and sales flows immediately!

### 3. Run the Server

```powershell
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Visit the interactive simulator in your browser:
👉 **http://localhost:8000/demo**

---

## 🌐 Meta Cloud API Webhook Setup

### WhatsApp Cloud API:
1. In Meta Developer Portal, go to **WhatsApp > Configuration**.
2. Set **Callback URL**: `https://your-domain.com/webhook`
3. Set **Verify Token**: Match `WEBHOOK_VERIFY_TOKEN` from your `.env`.
4. Subscribe to the `messages` webhook field.

### Instagram Direct Messages:
1. In Meta Developer Portal, go to **Instagram > Webhooks**.
2. Set **Callback URL**: `https://your-domain.com/webhook`
3. Set **Verify Token**: Match `WEBHOOK_VERIFY_TOKEN`.
4. Subscribe to `messages` and `messaging_postbacks`.

---

## 🧪 Testing the End-to-End Booking Flow

Run the automated test suite:

```powershell
.\.venv\Scripts\python test_flow.py
```

Or test in the browser simulator at `http://localhost:8000/demo`:
1. Ask: *"What is the cost of laser teeth whitening?"*
2. Ask: *"Are there any slots available for tomorrow?"*
3. Ask: *"Book Teeth Whitening for Rahul Sharma tomorrow at 3:00 PM"*
4. Check the **Live Booked Appointments** panel to see the confirmed appointment and booking ID!
