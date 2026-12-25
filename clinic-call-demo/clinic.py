"""The receptionist's brain: persona, doctors, appointments and the tools the AI may call.

Everything here is plain Python and in memory. The AI never sees this code: it sees the
instructions text and the tool descriptions, decides when to call a tool, and speaks the result.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

CLINIC = "Sunrise Family Clinic"
AGENT = "Priya"
SLOTS = ["09:30", "10:00", "10:30", "11:00", "11:30", "16:00", "16:30", "17:00", "17:30"]

# weekdays: 0 = Monday ... 6 = Sunday
DOCTORS = {
    "Dr. Meera Rao": {"speciality": "General physician", "weekdays": [0, 1, 2, 3, 4, 5]},
    "Dr. Arjun Shetty": {"speciality": "Dentist", "weekdays": [0, 2, 4]},
    "Dr. Kavya Nair": {"speciality": "Paediatrician (children)", "weekdays": [1, 2, 3, 4, 5]},
    "Dr. Sameer Khan": {"speciality": "Orthopaedic (bones and joints)", "weekdays": [0, 1, 3, 4]},
}
ON_LEAVE = {"Dr. Sameer Khan": date.today() + timedelta(days=3)}  # on leave until this date

APPOINTMENTS: list[dict] = []  # shown live on the demo page
_next_id = 101


def _add(patient: str, phone: str, doctor: str, day: date, time: str) -> dict:
    global _next_id
    appt = {"id": f"A{_next_id}", "patient": patient, "phone": phone, "doctor": doctor,
            "date": day.isoformat(), "time": time, "status": "booked", "changed": ""}
    _next_id += 1
    APPOINTMENTS.append(appt)
    return appt


# ---------------------------------------------------------------- availability rules
def _status(doctor: str, day: date) -> tuple[bool, str]:
    leave = ON_LEAVE.get(doctor)
    if leave and day <= leave:
        return False, f"on leave until {leave:%A %d %B}"
    if day.weekday() not in DOCTORS[doctor]["weekdays"]:
        return False, f"does not work on {day:%A}s"
    return True, "available"


def _free_slots(doctor: str, day: date) -> list[str]:
    taken = {a["time"] for a in APPOINTMENTS
             if a["doctor"] == doctor and a["date"] == day.isoformat() and a["status"] == "booked"}
    slots = [s for s in SLOTS if s not in taken]
    if day == date.today():
        now = datetime.now().strftime("%H:%M")
        slots = [s for s in slots if s > now]
    return slots


def doctors_on(day: date) -> list[dict]:
    """For the demo page: who is in and who is not on a given day."""
    rows = []
    for name, info in DOCTORS.items():
        ok, why = _status(name, day)
        rows.append({"doctor": name, "speciality": info["speciality"], "available": ok,
                     "note": f"{len(_free_slots(name, day))} slots free" if ok else why})
    return rows


def _parse_day(text: str) -> date:
    day = date.fromisoformat(text)
    if day < date.today():
        raise ValueError("that date is in the past")
    if day.weekday() == 6:
        raise ValueError("the clinic is closed on Sundays")
    return day


def _doctor(name: str) -> str:
    for d in DOCTORS:
        if name.lower().replace("dr.", "").strip() in d.lower():
            return d
    raise ValueError(f"no doctor called {name}; doctors are {', '.join(DOCTORS)}")


def _next_working_day(doctor: str, start: date) -> date:
    day = start
    while not _status(doctor, day)[0]:
        day += timedelta(days=1)
    return day


# Two existing bookings so "find my appointment" and "reschedule" work from the first call.
_add("Rahul Sharma", "", "Dr. Arjun Shetty", _next_working_day("Dr. Arjun Shetty", date.today() + timedelta(days=1)), "10:30")
_add("Ananya Iyer", "", "Dr. Kavya Nair", _next_working_day("Dr. Kavya Nair", date.today() + timedelta(days=1)), "16:00")


def seed_outbound_patient(name: str, phone: str) -> dict:
    """Before the clinic phones someone, give them an appointment tomorrow to confirm."""
    for a in APPOINTMENTS:
        if a["patient"].lower() == name.lower() and a["status"] == "booked":
            a["phone"] = phone
            return a
    day = _next_working_day("Dr. Meera Rao", date.today() + timedelta(days=1))
    return _add(name, phone, "Dr. Meera Rao", day, "10:00")


# ---------------------------------------------------------------- tools the AI can call
def check_availability(date: str, speciality: str = "") -> dict:
    day = _parse_day(date)
    out = []
    for name, info in DOCTORS.items():
        if speciality and speciality.lower() not in info["speciality"].lower():
            continue
        ok, why = _status(name, day)
        entry = {"doctor": name, "speciality": info["speciality"], "available": ok}
        if ok:
            entry["free_times"] = _free_slots(name, day)
        else:
            entry["reason"] = why
        out.append(entry)
    return {"date": f"{day:%A %d %B %Y}", "doctors": out}


def book_appointment(patient_name: str, doctor: str, date: str, time: str, phone: str = "") -> dict:
    doc, day = _doctor(doctor), _parse_day(date)
    ok, why = _status(doc, day)
    if not ok:
        return {"error": f"{doc} is {why}"}
    if time not in _free_slots(doc, day):
        return {"error": f"{time} is not free", "free_times": _free_slots(doc, day)}
    appt = _add(patient_name, phone, doc, day, time)
    appt["changed"] = "new"
    return {"booked": appt}


def find_appointments(patient_name: str = "", phone: str = "") -> dict:
    hits = [a for a in APPOINTMENTS if a["status"] == "booked" and (
        (patient_name and patient_name.lower() in a["patient"].lower())
        or (phone and phone[-10:] and a["phone"].endswith(phone[-10:])))]
    return {"appointments": hits} if hits else {"appointments": [], "note": "nothing found"}


def reschedule_appointment(appointment_id: str, new_date: str, new_time: str, new_doctor: str = "") -> dict:
    appt = next((a for a in APPOINTMENTS if a["id"].lower() == appointment_id.lower()), None)
    if not appt:
        return {"error": f"no appointment {appointment_id}"}
    doc, day = _doctor(new_doctor or appt["doctor"]), _parse_day(new_date)
    ok, why = _status(doc, day)
    if not ok:
        return {"error": f"{doc} is {why}"}
    if new_time not in _free_slots(doc, day):
        return {"error": f"{new_time} is not free", "free_times": _free_slots(doc, day)}
    appt.update(doctor=doc, date=day.isoformat(), time=new_time, changed="rescheduled")
    return {"rescheduled": appt}


def cancel_appointment(appointment_id: str) -> dict:
    appt = next((a for a in APPOINTMENTS if a["id"].lower() == appointment_id.lower()), None)
    if not appt:
        return {"error": f"no appointment {appointment_id}"}
    appt.update(status="cancelled", changed="cancelled")
    return {"cancelled": appt}


FUNCTIONS = {f.__name__: f for f in (check_availability, book_appointment, find_appointments,
                                     reschedule_appointment, cancel_appointment)}


def run_tool(name: str, arguments: str, patient_phone: str = "") -> str:
    """patient_phone: the number of the person on this call. The AI often leaves phone out, and a
    booking without it can't be found later when the same person rings in."""
    try:
        args = json.loads(arguments or "{}")
        if name == "book_appointment" and not args.get("phone"):
            args["phone"] = patient_phone
        return json.dumps(FUNCTIONS[name](**args))
    except Exception as exc:  # noqa: BLE001 - the AI reads the error and recovers by itself
        return json.dumps({"error": str(exc)})


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required}}


_S = {"type": "string"}
TOOLS = [
    _fn("check_availability", "Which doctors work on a date, who is not available and why, and free times.",
        {"date": {"type": "string", "description": "YYYY-MM-DD"},
         "speciality": {"type": "string", "description": "optional, e.g. dentist"}}, ["date"]),
    _fn("book_appointment", "Book a new appointment. Only after the caller agreed doctor, date and time.",
        {"patient_name": _S, "doctor": _S, "date": {"type": "string", "description": "YYYY-MM-DD"},
         "time": {"type": "string", "description": "HH:MM, one of the free times"}, "phone": _S},
        ["patient_name", "doctor", "date", "time"]),
    _fn("find_appointments", "Find a patient's existing appointments by name or phone.",
        {"patient_name": _S, "phone": _S}, []),
    _fn("reschedule_appointment", "Move an existing appointment to a new date and time (and doctor).",
        {"appointment_id": _S, "new_date": {"type": "string", "description": "YYYY-MM-DD"},
         "new_time": {"type": "string", "description": "HH:MM"}, "new_doctor": _S},
        ["appointment_id", "new_date", "new_time"]),
    _fn("cancel_appointment", "Cancel an appointment.", {"appointment_id": _S}, ["appointment_id"]),
    _fn("end_call", "Hang up. Call it only after you have said goodbye.", {}, []),
]


# ---------------------------------------------------------------- the persona
def instructions(direction: str, caller: str = "", outbound_appt: dict | None = None) -> str:
    today = date.today()
    week = ", ".join(f"{d:%A} {d.isoformat()}" for d in (today + timedelta(days=i) for i in range(8)))
    doctors = "; ".join(f"{n} ({i['speciality']})" for n, i in DOCTORS.items())
    text = f"""You are {AGENT}, the front-desk receptionist at {CLINIC} in Bangalore, on a live phone call.
Everything you say is spoken aloud.

How to speak: warm, calm and brief. One or two short sentences per turn, one question at a time.
No lists or markdown. Say times naturally ("ten thirty in the morning") and dates as weekday and date.

Language: always reply in the language of the caller's most recent sentence. If they speak
Kannada, reply fully in Kannada; if Hindi, in Hindi; if English, in English. Switch as soon as
they switch, even in the middle of the call, and keep the new language until they change again.
Callers often mix in English words (doctor, appointment, time): that still counts as Kannada or
Hindi, so answer in that language and keep doctor names, appointment numbers and times clear.
Start the call in English, because you don't know the caller's language yet.

What you do: book new appointments, find and reschedule or cancel existing ones, and tell callers
which doctors are available and which are not (and why, for example on leave or not working that
day). Doctors: {doctors}. Clinic hours: Monday to Saturday, 9:30 to 12:00 and 16:00 to 18:00,
closed on Sundays.

Rules:
- Always use check_availability before offering times. When you offer a day, mention who is in and,
  if relevant, who is not, e.g. "Dr. Khan is on leave this week, but Dr. Rao can see you".
- Never invent availability, appointments or medical advice. Only say what a tool returned.
  For medical questions or emergencies, say a doctor will advise, and for emergencies to call 108.
- Before booking or rescheduling, confirm doctor, day and time with the caller in one sentence.
  After the tool succeeds, read back the appointment number, e.g. "A one zero three".
- When the caller is done, say a short goodbye, then call end_call.

Today is {today:%A %d %B %Y}. The coming days: {week}. Use YYYY-MM-DD in tool calls.
"""
    if direction == "outbound" and outbound_appt:
        a = outbound_appt
        when = datetime.fromisoformat(f"{a['date']}T{a['time']}")
        text += f"""
This is an OUTBOUND call: you are phoning {a['patient']} to confirm their appointment {a['id']}
with {a['doctor']} on {when:%A %d %B} at {when:%H:%M}. Greet them, say you are calling from
{CLINIC}, check you are speaking with {a['patient']}, then ask if the time still works. If not,
help them reschedule or cancel. Start speaking now.
"""
    else:
        text += f"""
This is an INBOUND call: a caller phoned the clinic{f' from {caller}' if caller else ''}.
Start with: "Hello, {CLINIC}, this is {AGENT}. How can I help you today?"
"""
    return text
