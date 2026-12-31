# Clinic AI receptionist on a real phone line

> **Fly.io copy.** This folder runs the demo on Fly.io instead of this laptop: no tunnel, Plivo
> through its REST API (app `clinic-demo-fly`), a password on the demo page. See `DEPLOY.md`.
> The rest of this README describes the local demo it was copied from.

A speech-to-speech AI model answers and makes real phone calls for a pretend clinic,
"Sunrise Family Clinic". The receptionist, Priya, books appointments, reschedules and cancels
them, and says which doctors are in and which are not. There is no speech-to-text or
text-to-speech step: the model hears the caller's voice and speaks back directly.

```
 Mobile phone <--phone network--> Plivo <--WebSocket, 8 kHz phone audio--> server.py <--WebSocket--> OpenAI Realtime
  (anyone)                     (Indian number)                            (this laptop,          (speech-to-speech
                                                                           Cloudflare tunnel)      + tool calls)
                                                                                |
                                                                          clinic.py: doctors, appointments,
                                                                          the tools the AI may call
```

## Run it (entry point)

```powershell
cd clinic-call-demo
.venv\Scripts\python server.py
```

Then open **http://localhost:8000**. Wait until the status box says **Ready** (about 20 to 60
seconds: the new tunnel address has to become reachable before Plivo accepts it).

- **The AI calls someone:** type the mobile number (`+91...`) and the patient's name, press
  **Call**. Priya rings them to confirm an appointment for tomorrow and can reschedule it.
- **Someone calls the AI:** ring the clinic number shown on the page (works once the number is
  linked to the `clinic-demo` app, see below).
- **End call** hangs up at any time. Priya also hangs up by herself after saying goodbye.

The page shows the call status, the live conversation (caller, Priya and every tool the AI
calls), the doctors for tomorrow and the appointments table, which changes as Priya books.

## The three files

| File | What it is |
|---|---|
| `server.py` | Starts the tunnel, points Plivo at it, bridges call audio to OpenAI, serves the page. |
| `clinic.py` | The receptionist's brain: persona text, doctors and their days, appointments, tools. |
| `index.html` | The demo page: Call and End buttons, status, transcript, doctors, appointments. |

Change the persona or the doctors in `clinic.py` and restart; nothing else needs to change.

## Things to try on a call

- "I need to see a dentist on Monday morning." (Dr. Shetty works Monday, Wednesday, Friday.)
- "Can I see Dr. Khan this week?" (He is on leave for the next three days.)
- "I'm Rahul Sharma, I want to move my appointment." (A101 is already booked.)
- Talk over Priya: she stops and listens.
- Switch to Hindi or Kannada halfway through.

## One-time setup (already done on this laptop)

- Python environment: `py -3.12 -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt`.
- `.env` (copy `.env.example`): your OpenAI key and the Plivo number. Never commit it.
- **cloudflared** in `%LOCALAPPDATA%\Programs\cloudflared\` (no admin needed).
- **Plivo CLI** logged in (`plivo login`): the server uses it to make and end calls and to
  update the `clinic-demo` app, so no Plivo auth token is needed.
- For incoming calls, link the number to the app once:
  `plivo numbers update <number> --app-id <clinic-demo app id>`. The server updates the app's
  address on every start, so the link keeps working.

## Limits (it is a demo)

- One call at a time; appointments live in memory and reset on restart.
- The tunnel address changes on every start (the server handles it).
- Both call legs stay in India: an Indian Plivo number calling or called by an Indian phone.
