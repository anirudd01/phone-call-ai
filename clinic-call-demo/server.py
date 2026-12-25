"""Clinic AI receptionist on a real phone line.

    phone  <--PSTN-->  Plivo  <--WebSocket, 8 kHz mu-law-->  this server  <--WebSocket-->  OpenAI Realtime
                                                                                         (speech-to-speech)
Run:  .venv\\Scripts\\python server.py      then open http://localhost:8000

On start it opens a Cloudflare quick tunnel (a public https address for this laptop) and points the
Plivo app "clinic-demo" at it. Plivo is driven through the logged-in `plivo` CLI, so no Plivo token
is needed here.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response

import clinic

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
OPENAI_KEY = os.environ["OPENAI_API_KEY"]
MODEL = os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime-2.1")
VOICE = os.getenv("OPENAI_REALTIME_VOICE", "marin")
PLIVO_NUMBER = os.environ["PLIVO_NUMBER"]  # e.g. +9180XXXXXXXX
PORT = int(os.getenv("PORT", "8000"))
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")  # empty = start a Cloudflare quick tunnel
APP_NAME = "clinic-demo"
WS_SECRET = secrets.token_urlsafe(16)  # media socket path; changes on every start
MAX_CALL_SECS = 300

# One call at a time: this is what the demo page shows.
STATE: dict = {"ready": False, "status": "idle", "direction": "", "call_uuid": "", "started": 0.0, "transcript": []}


def log(who: str, text: str) -> None:
    print(f"[{who}] {text}", flush=True)
    STATE["transcript"].append({"who": who, "text": text, "t": time.time()})


# ---------------------------------------------------------------- Plivo (through the CLI)
def plivo(*args: str) -> dict:
    exe = shutil.which("plivo") or "plivo"
    res = subprocess.run([exe, *args, "-o", "json"], check=False, capture_output=True, text=True, timeout=30)
    try:
        out = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        out = {}
    if res.returncode != 0:
        raise RuntimeError(f"plivo {' '.join(args[:3])} failed: {res.stdout[-400:]} {res.stderr[-400:]}")
    return out.get("data", out)


def point_plivo_app_here() -> None:
    """Create or update the Plivo app so calls to the number (once linked) reach this server."""
    apps = plivo("account", "applications", "list").get("objects", [])
    app = next((a for a in apps if a.get("app_name") == APP_NAME), None)
    urls = ["--answer-url", f"{PUBLIC_URL}/answer", "--answer-method", "POST",
            "--hangup-url", f"{PUBLIC_URL}/hangup"]
    if app:
        plivo("account", "applications", "update", app["app_id"], *urls)
        print(f"Plivo app {APP_NAME} ({app['app_id']}) now points at {PUBLIC_URL}")
    else:
        plivo("account", "applications", "create", "--app-name", APP_NAME, *urls)
        print(f"Plivo app {APP_NAME} created, pointing at {PUBLIC_URL}")


# ---------------------------------------------------------------- Cloudflare quick tunnel
def start_tunnel() -> tuple[subprocess.Popen, str]:
    exe = shutil.which("cloudflared") or str(
        Path(os.environ["LOCALAPPDATA"]) / "Programs" / "cloudflared" / "cloudflared.exe")
    logfile = HERE / "tunnel.log"  # cloudflared's own output, handy if the tunnel misbehaves
    with open(logfile, "w") as out:
        proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{PORT}"],
                                stdout=out, stderr=subprocess.STDOUT)
    for _ in range(90):
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", logfile.read_text(errors="replace"))
        if m:
            return proc, m.group(0)
        if proc.poll() is not None:
            break
        time.sleep(1)
    proc.kill()
    raise RuntimeError(f"cloudflared gave no trycloudflare.com URL; see {logfile}")


async def wait_and_point_plivo() -> None:
    """A new tunnel address takes a minute or so to resolve; Plivo rejects it until then."""
    for _ in range(30):
        try:
            await asyncio.to_thread(point_plivo_app_here)
            STATE["ready"] = True
            print("READY: calls can be made now", flush=True)
            return
        except Exception as exc:  # noqa: BLE001
            print("Plivo setup not possible yet (tunnel warming up?), retrying in 10 s:",
                  str(exc).strip().splitlines()[-1][:160], flush=True)
            await asyncio.sleep(10)
    print("GAVE UP pointing the Plivo app at the tunnel; restart the server", flush=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global PUBLIC_URL
    tunnel = None
    if not PUBLIC_URL:
        tunnel, PUBLIC_URL = await asyncio.to_thread(start_tunnel)
    print(f"Public URL: {PUBLIC_URL}")
    print(f"\n  Demo page:  http://localhost:{PORT}\n")
    setup = asyncio.create_task(wait_and_point_plivo())
    yield
    setup.cancel()
    if tunnel:
        tunnel.kill()


app = FastAPI(lifespan=lifespan)


# ---------------------------------------------------------------- demo page API
@app.get("/")
async def page():
    return FileResponse(HERE / "index.html")


@app.get("/api/state")
async def state():
    return {**STATE, "now": time.time(), "number": PLIVO_NUMBER,
            "appointments": clinic.APPOINTMENTS,
            "doctors_day": f"{clinic.date.today() + clinic.timedelta(days=1):%A %d %b}",
            "doctors": clinic.doctors_on(clinic.date.today() + clinic.timedelta(days=1))}


@app.post("/api/call")
async def call(request: Request):
    body = await request.json()
    to, name = body.get("to", "").replace(" ", ""), body.get("name", "").strip() or "the patient"
    if STATE["status"] in ("ringing", "in call"):
        return JSONResponse({"error": "a call is already running"}, 409)
    if not STATE["ready"]:
        return JSONResponse({"error": "still connecting the tunnel to Plivo, try again shortly"}, 503)
    appt = clinic.seed_outbound_patient(name, to)
    STATE.update(status="ringing", direction="outbound", started=0.0, transcript=[],
                 outbound_appt=appt, caller="", patient_phone=to)
    log("system", f"Calling {name} on {to} ...")
    try:
        res = await asyncio.to_thread(
            plivo, "voice", "calls", "make", "--from", PLIVO_NUMBER, "--to", to,
            "--answer-url", f"{PUBLIC_URL}/answer", "--answer-method", "POST",
            "--hangup-url", f"{PUBLIC_URL}/hangup", "--yes")
    except Exception as exc:  # noqa: BLE001
        STATE["status"] = "idle"
        log("system", f"Call failed: {exc}")
        return JSONResponse({"error": str(exc)}, 502)
    STATE["call_uuid"] = res.get("request_uuid", "")  # Plivo uses it as the call's UUID
    return {"ok": True}


@app.post("/api/hangup")
async def hangup_button():
    await hang_up("ended from the demo page")
    return {"ok": True}


async def hang_up(reason: str) -> None:
    uuid = STATE.get("call_uuid")
    if uuid and STATE["status"] in ("ringing", "in call"):
        log("system", f"Hanging up ({reason})")
        try:
            await asyncio.to_thread(plivo, "voice", "calls", "hangup", uuid, "--yes")
        except Exception as exc:  # noqa: BLE001
            print("hangup:", exc)
    STATE["status"] = "ended"


# ---------------------------------------------------------------- Plivo webhooks
@app.post("/answer")
async def answer(request: Request):
    form = await request.form()
    direction = "inbound" if form.get("Direction") == "inbound" else "outbound"
    if direction == "inbound":
        # On an outbound call "From" is the clinic's own number, so only take it here.
        STATE.update(direction="inbound", transcript=[], outbound_appt=None,
                     caller=form.get("From", ""), patient_phone=form.get("From", ""))
        log("system", f"Incoming call from {form.get('From', 'unknown')}")
    STATE.update(status="in call", call_uuid=form.get("CallUUID", ""), started=time.time())
    log("system", "Call answered")
    ws = PUBLIC_URL.replace("https://", "wss://") + f"/media/{WS_SECRET}"
    xml = ('<?xml version="1.0" encoding="UTF-8"?><Response>'
           '<Stream bidirectional="true" keepCallAlive="true" '
           f'contentType="audio/x-mulaw;rate=8000" streamTimeout="{MAX_CALL_SECS}">{ws}</Stream>'
           '</Response>')
    return Response(xml, media_type="application/xml")


@app.post("/hangup")
async def hangup_hook(request: Request):
    form = await request.form()
    if STATE["status"] != "idle":
        STATE["status"] = "ended"
        log("system", f"Call ended ({form.get('HangupCauseName', 'hung up')})")
    return Response("OK")


# ---------------------------------------------------------------- the bridge
@app.websocket("/media/{secret}")
async def media(ws: WebSocket, secret: str):
    await ws.accept()
    if secret != WS_SECRET:
        await ws.close(4401)
        return
    stream_id = ""
    audio_end = 0.0  # when the audio we already sent to Plivo will have finished playing
    ending = False

    url = f"wss://api.openai.com/v1/realtime?model={MODEL}"
    async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {OPENAI_KEY}"},
                                  max_size=None) as ai:
        await ai.send(json.dumps({"type": "session.update", "session": {
            "type": "realtime",
            "instructions": clinic.instructions(STATE["direction"], STATE.get("caller", ""),
                                                STATE.get("outbound_appt")),
            "audio": {
                "input": {"format": {"type": "audio/pcmu"},  # phone audio as is: no conversion
                          "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
                          "transcription": {"model": "gpt-4o-mini-transcribe"}},
                "output": {"format": {"type": "audio/pcmu"}, "voice": VOICE}},
            "tools": clinic.TOOLS, "tool_choice": "auto"}}))
        await ai.send(json.dumps({"type": "response.create"}))  # the receptionist speaks first

        async def phone_to_ai() -> None:
            nonlocal stream_id
            while True:
                msg = json.loads(await ws.receive_text())
                if msg.get("event") == "start":
                    stream_id = msg["start"].get("streamId", "")
                elif msg.get("event") == "media":
                    await ai.send(json.dumps({"type": "input_audio_buffer.append",
                                              "audio": msg["media"]["payload"]}))
                elif msg.get("event") == "stop":
                    return

        async def ai_to_phone() -> None:
            nonlocal audio_end, ending
            tool_called = False
            async for raw in ai:
                ev = json.loads(raw)
                kind = ev["type"]
                if kind == "response.output_audio.delta":
                    await ws.send_text(json.dumps({"event": "playAudio", "streamId": stream_id, "media": {
                        "contentType": "audio/x-mulaw", "sampleRate": 8000, "payload": ev["delta"]}}))
                    audio_end = max(audio_end, time.time()) + len(ev["delta"]) * 3 / 4 / 8000
                elif kind == "input_audio_buffer.speech_started":  # caller talks over the AI
                    await ws.send_text(json.dumps({"event": "clearAudio", "streamId": stream_id}))
                    audio_end = time.time()
                elif kind == "conversation.item.input_audio_transcription.completed":
                    if ev.get("transcript", "").strip():
                        log("caller", ev["transcript"].strip())
                elif kind == "response.output_audio_transcript.done":
                    log("agent", ev.get("transcript", ""))
                elif kind == "response.function_call_arguments.done":
                    if ev["name"] == "end_call":
                        ending, out = True, '{"ok": true}'
                    else:
                        out = clinic.run_tool(ev["name"], ev["arguments"], STATE.get("patient_phone", ""))
                    log("tool", f"{ev['name']}({ev['arguments']}) -> {out[:300]}")
                    await ai.send(json.dumps({"type": "conversation.item.create", "item": {
                        "type": "function_call_output", "call_id": ev["call_id"], "output": out}}))
                    tool_called = True
                elif kind == "response.done":
                    if ending:  # let the goodbye finish playing, then hang up
                        await asyncio.sleep(max(0.0, audio_end - time.time()) + 0.7)
                        await hang_up("receptionist ended the call")
                        return
                    if tool_called:  # let the AI speak about the tool result
                        tool_called = False
                        await ai.send(json.dumps({"type": "response.create"}))
                elif kind == "error":
                    log("system", f"OpenAI error: {ev.get('error', {}).get('message')}")

        tasks = [asyncio.create_task(phone_to_ai()), asyncio.create_task(ai_to_phone())]
        try:
            done, _ = await asyncio.wait(tasks, timeout=MAX_CALL_SECS,
                                         return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
                    log("system", f"bridge stopped: {t.exception()!r}")
            if not done:
                await hang_up("time limit")
        finally:
            for t in tasks:
                t.cancel()


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
