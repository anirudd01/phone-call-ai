# Clinic AI receptionist on a real phone line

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

## What `server.py` sets up for you on start

1. **Cloudflare tunnel.** It runs this command and reads the public address from its output
   (also written to `tunnel.log`):

   ```powershell
   cloudflared tunnel --no-autoupdate --url http://localhost:8000
   ```

   This gives the laptop a public `https://<random>.trycloudflare.com` address (Plivo must be able
   to reach us). No Cloudflare account, no admin rights. The address changes on every start.
2. **Plivo app.** Using the logged-in Plivo CLI, it creates or updates the app `clinic-demo` so
   its answer address points at the new tunnel. Equivalent command:

   ```powershell
   plivo account applications update <clinic-demo app id> --answer-url https://<tunnel>/answer --answer-method POST --hangup-url https://<tunnel>/hangup
   ```

3. **Ready.** When Plivo accepts the address (often a retry or two while the new address becomes
   reachable), the page switches to **Ready**.

Nothing else to do per run. Calls are placed and ended with `plivo voice calls make` and
`plivo voice calls hangup`, run by the server.

### Run the tunnel by hand (only if you want to see it or debug it)

```powershell
cloudflared tunnel --url http://localhost:8000                       # prints the public address
$env:PUBLIC_URL="https://<that address>"; .venv\Scripts\python server.py   # server skips its own tunnel
```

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
  To put the number back on its previous flow later:
  `plivo numbers update <number> --app-id <previous app id>`
- The Plivo CLI sign-in lasts 30 days. When it expires, the server keeps printing "Plivo setup
  not possible yet"; run `plivo login` again and restart.

## Limits (it is a demo)

- One call at a time; appointments live in memory and reset on restart.
- The tunnel address changes on every start (the server handles it).
- Both call legs stay in India: an Indian Plivo number calling or called by an Indian phone.

## Architecture slide

Open `architecture.html` in a browser (double-click it): the call path, why speech-to-speech,
the steps of one call, and two short code snippets.
