"""Clinic AI receptionist on a real phone line (Fly.io version).

    phone  <--PSTN-->  Plivo  <--WebSocket, 8 kHz mu-law-->  this server  <--WebSocket-->  OpenAI Realtime
                                                                                         (speech-to-speech)
Run:  fly deploy (see DEPLOY.md), then open https://<app>.fly.dev and log in with DEMO_PASSWORD.
Locally:  .venv\\Scripts\\python server.py      then open http://localhost:8080

No tunnel here: the public address comes from PUBLIC_URL (or https://$FLY_APP_NAME.fly.dev on Fly).
Plivo is driven through its REST API with PLIVO_AUTH_ID and PLIVO_AUTH_TOKEN, and the Plivo app is
"clinic-demo-fly", so it never touches the local demo's "clinic-demo" app.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import uvicorn
import websockets
from dotenv import load_dotenv
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import clinic

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")
OPENAI_KEY = os.environ["OPENAI_API_KEY"]
MODEL = os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime-2.1")
VOICE = os.getenv("OPENAI_REALTIME_VOICE", "marin")
PLIVO_NUMBER = os.environ["PLIVO_NUMBER"]  # e.g. +91XXXXXXXXXX
PLIVO_AUTH_ID = os.getenv("PLIVO_AUTH_ID", "")
PLIVO_AUTH_TOKEN = os.getenv("PLIVO_AUTH_TOKEN", "")
DEMO_PASSWORD = os.environ["DEMO_PASSWORD"]  # guards the page and /api/*, so strangers cannot dial numbers
PORT = int(os.getenv("PORT", "8080"))
_FLY_URL = f"https://{os.environ['FLY_APP_NAME']}.fly.dev" if os.getenv("FLY_APP_NAME") else ""
PUBLIC_URL = (os.getenv("PUBLIC_URL") or _FLY_URL).rstrip("/")
if not PUBLIC_URL:
    raise SystemExit("Set PUBLIC_URL (e.g. https://<app>.fly.dev)")
APP_NAME = "clinic-demo-fly"  # NOT "clinic-demo": that one belongs to the local demo
WS_SECRET = secrets.token_urlsafe(16)  # media socket path; changes on every start
HOOK_SECRET = secrets.token_urlsafe(16)  # webhook path, so only Plivo (told on every start) can call them
MAX_CALL_SECS = 300

# One call at a time: this is what the demo page shows.
STATE: dict = {"ready": False, "status": "idle", "direction": "", "call_uuid": "", "started": 0.0, "transcript": []}


def log(who: str, text: str) -> None:
    print(f"[{who}] {text}", flush=True)
    STATE["transcript"].append({"who": who, "text": text, "t": time.time()})


# ---------------------------------------------------------------- Plivo (REST API)
def plivo(method: str, path: str, data: dict | None = None) -> dict:
    """Call https://api.plivo.com/v1/Account/{auth_id}/{path} with Basic auth."""
    if not (PLIVO_AUTH_ID and PLIVO_AUTH_TOKEN):
        raise RuntimeError("PLIVO_AUTH_ID / PLIVO_AUTH_TOKEN are not set")
    auth = base64.b64encode(f"{PLIVO_AUTH_ID}:{PLIVO_AUTH_TOKEN}".encode()).decode()
    req = urllib.request.Request(
        f"https://api.plivo.com/v1/Account/{PLIVO_AUTH_ID}/{path}", method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"plivo {method} {path.split('/')[0]} failed: HTTP {exc.code} "
                           f"{exc.read()[-400:].decode(errors='replace')}") from None
    return json.loads(raw or b"{}")


def hook_urls() -> dict:
    return {"answer_url": f"{PUBLIC_URL}/answer/{HOOK_SECRET}", "answer_method": "POST",
            "hangup_url": f"{PUBLIC_URL}/hangup/{HOOK_SECRET}", "hangup_method": "POST"}


def point_plivo_app_here() -> None:
    """Create or update the Plivo app so calls to the number (once linked) reach this server."""
    apps = plivo("GET", "Application/?limit=20").get("objects", [])
    app = next((a for a in apps if a.get("app_name") == APP_NAME), None)
    if app:
        plivo("POST", f"Application/{app['app_id']}/", hook_urls())
        print(f"Plivo app {APP_NAME} ({app['app_id']}) now points at {PUBLIC_URL}")
    else:
        plivo("POST", "Application/", {"app_name": APP_NAME, **hook_urls()})
        print(f"Plivo app {APP_NAME} created, pointing at {PUBLIC_URL}")


async def wait_and_point_plivo() -> None:
    """Retry for a while: a fresh deploy's address can take a moment before Plivo accepts it."""
    for _ in range(30):
        try:
            await asyncio.to_thread(point_plivo_app_here)
            STATE["ready"] = True
            print("READY: calls can be made now", flush=True)
            return
        except Exception as exc:  # noqa: BLE001
            print("Plivo setup not possible yet, retrying in 10 s:",
                  str(exc).strip().splitlines()[-1][:160], flush=True)
            await asyncio.sleep(10)
    print("GAVE UP pointing the Plivo app at this server; restart it", flush=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    print(f"Public URL: {PUBLIC_URL}")
    print(f"\n  Demo page:  {PUBLIC_URL} (local: http://localhost:{PORT})\n")
    setup = asyncio.create_task(wait_and_point_plivo())
    yield
    setup.cancel()


app = FastAPI(lifespan=lifespan)
basic = HTTPBasic(realm="clinic demo")


def guard(cred: Annotated[HTTPBasicCredentials, Depends(basic)]) -> None:
    """Browser login box: any user name, password = DEMO_PASSWORD. Plivo's webhooks do not use it."""
    if not secrets.compare_digest(cred.password.encode(), DEMO_PASSWORD.encode()):
        raise HTTPException(401, "wrong password", headers={"WWW-Authenticate": 'Basic realm="clinic demo"'})


# ---------------------------------------------------------------- demo page API
@app.get("/", dependencies=[Depends(guard)])
async def page():
    return FileResponse(HERE / "index.html")


@app.get("/api/state", dependencies=[Depends(guard)])
async def state():
    return {**STATE, "now": time.time(), "number": PLIVO_NUMBER,
            "appointments": clinic.APPOINTMENTS,
            "doctors_day": f"{clinic.date.today() + clinic.timedelta(days=1):%A %d %b}",
            "doctors": clinic.doctors_on(clinic.date.today() + clinic.timedelta(days=1))}


@app.post("/api/call", dependencies=[Depends(guard)])
async def call(request: Request):
    body = await request.json()
    to, name = body.get("to", "").replace(" ", ""), body.get("name", "").strip() or "the patient"
    if STATE["status"] in ("ringing", "in call"):
        return JSONResponse({"error": "a call is already running"}, 409)
    if not STATE["ready"]:
        return JSONResponse({"error": "still setting up the Plivo app, try again shortly"}, 503)
    appt = clinic.seed_outbound_patient(name, to)
    STATE.update(status="ringing", direction="outbound", started=0.0, transcript=[],
                 outbound_appt=appt)
    log("system", f"Calling {name} on {to} ...")
    try:
        res = await asyncio.to_thread(
            plivo, "POST", "Call/", {"from": PLIVO_NUMBER, "to": to, **hook_urls()})
    except Exception as exc:  # noqa: BLE001
        STATE["status"] = "idle"
        log("system", f"Call failed: {exc}")
        return JSONResponse({"error": str(exc)}, 502)
    STATE["call_uuid"] = res.get("request_uuid", "")  # Plivo uses it as the call's UUID
    return {"ok": True}


@app.post("/api/hangup", dependencies=[Depends(guard)])
async def hangup_button():
    await hang_up("ended from the demo page")
    return {"ok": True}


async def hang_up(reason: str) -> None:
    uuid = STATE.get("call_uuid")
    if uuid and STATE["status"] in ("ringing", "in call"):
        log("system", f"Hanging up ({reason})")
        try:
            await asyncio.to_thread(plivo, "DELETE", f"Call/{uuid}/")
        except Exception as exc:  # noqa: BLE001
            try:  # not answered yet: cancel the call request instead
                await asyncio.to_thread(plivo, "DELETE", f"Request/{uuid}/")
            except Exception:  # noqa: BLE001
                print("hangup:", exc)
    STATE["status"] = "ended"


# ---------------------------------------------------------------- Plivo webhooks
@app.post("/answer/{key}")
async def answer(request: Request, key: str):
    if not secrets.compare_digest(key, HOOK_SECRET):
        return Response("forbidden", 403)
    form = await request.form()
    direction = "inbound" if form.get("Direction") == "inbound" else "outbound"
    if direction == "inbound":
        STATE.update(direction="inbound", transcript=[], outbound_appt=None)
        log("system", f"Incoming call from {form.get('From', 'unknown')}")
    STATE.update(status="in call", call_uuid=form.get("CallUUID", ""), started=time.time(),
                 caller=form.get("From", ""))
    log("system", "Call answered")
    ws = PUBLIC_URL.replace("https://", "wss://") + f"/media/{WS_SECRET}"
    xml = ('<?xml version="1.0" encoding="UTF-8"?><Response>'
           '<Stream bidirectional="true" keepCallAlive="true" '
           f'contentType="audio/x-mulaw;rate=8000" streamTimeout="{MAX_CALL_SECS}">{ws}</Stream>'
           '</Response>')
    return Response(xml, media_type="application/xml")


@app.post("/hangup/{key}")
async def hangup_hook(request: Request, key: str):
    if not secrets.compare_digest(key, HOOK_SECRET):
        return Response("forbidden", 403)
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
                        out = clinic.run_tool(ev["name"], ev["arguments"])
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
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")  # Fly needs 0.0.0.0
