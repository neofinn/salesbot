"""The prospect list: who to reach today, what happened, and what may be sent."""

from __future__ import annotations

import re
import time
from datetime import date, timedelta
from typing import Any

from ..config import Settings
from ..store import Store
from . import sources

# Days to wait after the previous step, and what to do. After the last one the prospect rests, then starts again.
CADENCE = ((0, "call"), (1, "email"), (3, "call"), (4, "email"), (5, "call"), (7, "email"), (10, "call"))
REST_DAYS = 90
DAYS_BETWEEN_EMAILS = 3
# How we came to have an email address. Canada needs consent, which only the first three can show.
BASES = {"published": "the company publishes it for business contact", "gave_it_to_us": "the person gave it to us",
         "existing_customer": "we already do business", "public_record": "from a government record",
         "data_provider": "bought or looked up"}
CONSENT = ("published", "gave_it_to_us", "existing_customer")
OUTCOMES = ("no_answer", "voicemail", "call_back", "interested", "not_interested", "wrong_person", "replied", "won")
EMAIL = re.compile(r"[^@\s<>,;]+@[a-z0-9-]+(\.[a-z0-9-]+)+", re.I)
BLANK = re.compile(r"\[[A-Za-z][^\]]*\]|\{[^}]*\}")
SUFFIX = re.compile(r"[\s,]+(inc|incorporated|ltd|limited|llc|corp|corporation|co|company|ltee|ulc|lp|llp)\.?$", re.I)

SUBJECT = "Backup trucks for {company}"
BODY = """{greeting}

{reason} When you have a truckload your regular carriers can't cover, or a container to move, we can arrange it.

Who handles freight at {company}? If it's you, which lane would you want a backup on?"""

JOINED = "SELECT p.*, l.name, l.company, l.email, l.phone, l.status, l.notes FROM freight_prospects p JOIN leads l ON l.id = p.lead_id"


class FreightError(Exception):
    """Something the rules or the records do not allow, in words the owner can act on."""


def today() -> date:
    return date.today()


def company_key(name: str) -> str:
    plain = re.sub(r"[^a-z0-9 ]", "", name.lower().replace("&", " and ")).strip()
    while (shorter := SUFFIX.sub("", plain)) != plain:
        plain = shorter
    return " ".join(plain.split())


def display_name(company: str) -> str:
    """HILLTOP FOODS LLC -> Hilltop Foods, for use in a sentence."""
    name = company.strip()
    while (shorter := SUFFIX.sub("", name)) != name:
        name = shorter
    if name.isupper():
        small = {"AND": "and", "OF": "of", "THE": "The"}
        name = " ".join(small.get(w) or (w if len(w) <= 3 or "&" in w or "." in w else w.capitalize()) for w in name.split())
    return name


async def _all(store: Store, sql: str, *args: Any) -> list[dict[str, Any]]:
    async with store.db.execute(sql, args) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def prospect(store: Store, lead_id: int) -> dict[str, Any]:
    rows = await _all(store, f"{JOINED} WHERE p.lead_id = ?", lead_id)
    if not rows:
        raise FreightError(f"There is no freight prospect #{lead_id}.")
    return rows[0]


async def history(store: Store, lead_id: int) -> list[dict[str, Any]]:
    return await _all(store, "SELECT day, channel, outcome, note, by FROM freight_touches WHERE lead_id = ? ORDER BY id",
                      lead_id)


# --- finding shippers -------------------------------------------------------


async def find(store: Store, settings: Settings, source: str, product: str, state: str = "", limit: int = 50) -> int:
    """Add up to `limit` shippers we do not have yet, due for a first touch today. Returns how many were added."""
    if source not in sources.SOURCES:
        raise FreightError(f"source must be one of: {', '.join(sources.SOURCES)}")
    state = (state or "").strip().upper()
    if state and not re.fullmatch("[A-Z]{2}", state):
        raise FreightError("state is a two-letter US state or Canadian province")
    limit = max(1, min(int(limit), 1000))
    known = {(r["company_key"], r["country"]) for r in await _all(store, "SELECT company_key, country FROM freight_prospects")}
    found: list[dict[str, Any]] = []
    try:
        async for item in sources.SOURCES[source](product.strip().lower(), state, settings.data_dir):
            key = (company_key(item["company"]), item["country"])
            if key in known or sources.SKIP.search(item["company"]):
                continue
            known.add(key)
            if any([await store.opted_out(item[k]) for k in ("email", "phone") if item.get(k)]):
                continue
            found.append(item)
            if len(found) == limit:
                break
    except sources.SourceError as exc:
        if not found:
            raise FreightError(str(exc)) from exc
    for item in found:
        await add(store, item)
    await store.db.commit()
    return len(found)


async def add(store: Store, item: dict[str, Any]) -> int:
    now = time.time()
    email = item.get("email", "") if EMAIL.fullmatch(item.get("email", "")) else ""
    cur = await store.db.execute(
        "INSERT INTO leads (name, company, email, phone, status, notes, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'new', ?, ?, ?)",
        ("Shipping manager", item["company"], email, item.get("phone", ""), item.get("notes", ""), now, now))
    await store.db.execute(
        "INSERT INTO freight_prospects (lead_id, company_key, country, state, city, products, trailer, size, source, reason,"
        " email_source, next_due) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (cur.lastrowid, company_key(item["company"]), item["country"], item["state"], item["city"], item["products"],
         item["trailer"], item["size"], item["source"], item["reason"], item["source"], today().isoformat()))
    return cur.lastrowid


# --- working the list -------------------------------------------------------


async def due(store: Store, limit: int = 25) -> list[dict[str, Any]]:
    """Who to reach today: warm prospects first, then the longest overdue. Those waiting on an approval come last."""
    waiting = await _waiting(store)
    rows = await _all(store, f"{JOINED} WHERE p.next_due <= ? AND l.status NOT IN ('lost', 'won')"
                      " ORDER BY l.status = 'qualified' DESC, p.next_due, p.step DESC, p.lead_id LIMIT ?",
                      today().isoformat(), limit + len(waiting))
    rows = sorted(rows, key=lambda row: row["lead_id"] in waiting)[:limit]
    for row in rows:
        row["do"] = CADENCE[row["step"]][1]
        if row["lead_id"] in waiting:
            row["do"] = "approve the waiting email"
        elif row["status"] == "qualified":
            row["do"] = "call"
        elif row["do"] == "email" and await email_problems(store, row):
            row["do"] = "call"
        if row["do"] == "call" and not row["phone"]:
            row["do"] = "find a phone number or email"
    return rows


async def _waiting(store: Store) -> set[int]:
    return {a["payload"]["lead_id"] for a in await store.list_pending() if a["payload"].get("lead_id")}


async def log(store: Store, lead_id: int, channel: str, outcome: str, note: str = "", follow_up: str = "",
              by: str = "owner") -> dict[str, Any]:
    """Record a touch and set the next one."""
    row = await prospect(store, lead_id)
    if outcome not in (*OUTCOMES, "sent"):
        raise FreightError(f"outcome must be one of: {', '.join(OUTCOMES)}")
    if channel not in ("call", "email", "other"):
        raise FreightError("channel must be call, email or other")
    if follow_up:
        try:
            when = date.fromisoformat(follow_up)
        except ValueError:
            raise FreightError("The follow-up date must look like 2027-01-31") from None
        if when < today():
            raise FreightError("The follow-up date has passed")
    elif outcome == "call_back":
        raise FreightError("A call back needs a follow-up date")
    step, status = row["step"], row["status"]
    if outcome in ("not_interested", "won"):
        status, next_due = ("lost" if outcome == "not_interested" else "won"), None
    else:
        if outcome in ("interested", "replied"):
            status, wait = "qualified" if outcome == "interested" else "contacted", 2
        else:
            status = "contacted" if status == "new" else status
            if CADENCE[step][1] == channel:
                step += 1
            wait = 2
            if step == len(CADENCE):
                step, wait = 0, REST_DAYS
            elif step != row["step"]:
                wait = CADENCE[step][0]
        next_due = follow_up or (today() + timedelta(days=wait)).isoformat()
    await store.db.execute("INSERT INTO freight_touches (lead_id, day, channel, outcome, note, by) VALUES (?, ?, ?, ?, ?, ?)",
                           (lead_id, today().isoformat(), channel, outcome, note.strip(), by))
    await store.db.execute("UPDATE freight_prospects SET step = ?, next_due = ? WHERE lead_id = ?", (step, next_due, lead_id))
    await store.update_lead(lead_id, status=status)
    return {"status": status, "next": next_due}


async def update(store: Store, lead_id: int, **facts: str) -> None:
    """Save what we learned: the contact, how we got their email, and their freight."""
    row = await prospect(store, lead_id)
    facts = {k: str(v).strip() for k, v in facts.items() if v}
    email = facts.get("email", "").lower()
    if email and email != row["email"]:
        if not EMAIL.fullmatch(email):
            raise FreightError(f"{email!r} is not an email address")
        if facts.get("email_basis") not in BASES:
            raise FreightError(f"A new email needs email_basis, one of: {', '.join(BASES)}")
        if not facts.get("email_source"):
            raise FreightError("A new email needs email_source: the page or person it came from")
    basis = facts.get("email_basis")
    if basis and basis not in BASES:
        raise FreightError(f"email_basis must be one of: {', '.join(BASES)}")
    if basis and not facts.get("email_source"):
        raise FreightError("email_basis needs email_source: the page or person that shows it")
    if basis == "published" and not re.match(r"https?://\S+\.\S+", facts.get("email_source", "")):
        raise FreightError("A published email needs the web page it is on as email_source")
    ours = {k: facts[k] for k in ("lanes", "trailer", "volume", "products", "email_basis", "email_source") if k in facts}
    if ours:
        await store.db.execute(f"UPDATE freight_prospects SET {', '.join(f'{k} = ?' for k in ours)} WHERE lead_id = ?",
                               (*ours.values(), lead_id))
        await store.db.commit()
    lead = {"name": facts.get("contact", ""), "email": email, "phone": facts.get("phone", "")}
    if facts.get("note"):
        lead["notes"] = "\n".join(filter(None, (row["notes"], facts["note"])))[-4000:]
    await store.update_lead(lead_id, **{k: v for k, v in lead.items() if v})


async def opt_out(store: Store, address: str = "", lead_id: int | None = None, reason: str = "asked us to stop") -> str:
    """Never contact these details again, close the prospect, and drop anything waiting to go to them."""
    values = [address.strip()] if address.strip() else []
    leads = []
    if lead_id is not None:
        row = await prospect(store, lead_id)
        leads.append(lead_id)
        values += [v for v in (row["email"], row["phone"]) if v]
    for value in values:
        if not (EMAIL.fullmatch(value) or re.fullmatch(r"@?[a-z0-9-]+(\.[a-z0-9-]+)+", value, re.I) and re.search("[a-z]", value, re.I)
                or len(re.sub(r"\D", "", value)) >= 10):
            raise FreightError(f"{value!r} is not an email address, a company domain or a phone number")
    for value in values:
        await store.opt_out(value, reason)
    for row in await _all(store, f"{JOINED} WHERE l.status != 'lost'"):
        if row["lead_id"] in leads or any([await store.opted_out(row[k]) for k in ("email", "phone") if row[k]]):
            await store.db.execute("UPDATE freight_prospects SET next_due = NULL WHERE lead_id = ?", (row["lead_id"],))
            await store.update_lead(row["lead_id"], status="lost")
    for action in await store.list_pending():
        if action["payload"].get("lead_id") in leads or await store.opted_out(action["payload"]["to"]):
            await store.resolve_pending(action["id"], "rejected", "They opted out")
    return "They will not be contacted again."


# --- email ------------------------------------------------------------------


def setup_problems(settings: Settings) -> list[str]:
    needed = {"freight_company": "company name", "freight_address": "mailing address", "freight_contact": "reply phone or email",
              "freight_authority": "MC number or other broker authority"}
    return [label for key, label in needed.items() if not getattr(settings, key)]


async def email_problems(store: Store, row: dict[str, Any]) -> list[str]:
    """Why this prospect may not be emailed now. Empty when they may."""
    if not row["email"]:
        return ["no email address"]
    problems = []
    if await store.opted_out(row["email"]):
        problems.append("they opted out")
    if row["status"] in ("lost", "won"):
        problems.append(f"marked {row['status']}")
    if (row["country"] == "CA" or row["email"].endswith(".ca")) and row["email_basis"] not in CONSENT:
        problems.append("Canada needs consent first, so phone them")
    last = await _all(store, "SELECT MAX(day) AS day FROM freight_touches WHERE lead_id = ? AND channel = 'email'"
                      " AND outcome = 'sent'", row["lead_id"])
    if last[0]["day"] and (today() - date.fromisoformat(last[0]["day"])).days < DAYS_BETWEEN_EMAILS:
        problems.append(f"emailed on {last[0]['day']}, wait {DAYS_BETWEEN_EMAILS} days")
    return problems


def fill(text: str, row: dict[str, Any]) -> str:
    company = display_name(row["company"])
    first = row["name"].split()[0] if row["name"] and row["name"] != "Shipping manager" else ""
    values = {"greeting": f"Hi {first}," if first else "Hello,", "company": company, "city": row["city"],
              "state": row["state"], "products": row["products"], "reason": row["reason"].replace("{company}", company)}
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), text)


async def write_email(store: Store, settings: Settings, lead_id: int, subject: str, body: str) -> dict[str, Any]:
    """The finished email, or a FreightError saying why it cannot go."""
    if missing := setup_problems(settings):
        raise FreightError(f"Fill in Connections, Freight brokerage first: {', '.join(missing)}")
    row = await prospect(store, lead_id)
    if problems := await email_problems(store, row):
        raise FreightError(f"{row['company']}: {'; '.join(problems)}")
    if lead_id in await _waiting(store):
        raise FreightError(f"{row['company']}: an email is already waiting for approval")
    subject, body = fill(subject, row).strip(), fill(body, row).strip()
    if not subject or not body:
        raise FreightError("The email needs a subject and a body")
    if blank := BLANK.search(subject + body):
        raise FreightError(f"The email still has a blank to fill in: {blank[0]}")
    s = settings
    footer = (f"{s.freight_company} | {s.freight_authority}\n{s.freight_address}\n{s.freight_contact}\n"
              "This is a business advertisement. Reply STOP and we will not contact you again.")
    return {"to": row["email"], "subject": subject, "body": f"{body}\n\n--\n{footer}", "lead_id": lead_id}


async def write_batch(store: Store, settings: Settings, subject: str, body: str, limit: int = 25, product: str = "",
                      state: str = "") -> list[dict[str, Any]]:
    """One email each for prospects due today who may be emailed."""
    rows = await _all(store, f"{JOINED} WHERE p.next_due <= ? AND l.status IN ('new', 'contacted') AND l.email != ''"
                      " AND (? = '' OR p.products LIKE ?) AND (? = '' OR p.state = ?) ORDER BY p.next_due, p.lead_id",
                      today().isoformat(), product, f"%{product}%", state.upper(), state.upper())
    waiting, written, seen = await _waiting(store), [], set()
    for row in rows:
        if len(written) >= max(1, min(int(limit), 200)):
            break
        if row["lead_id"] in waiting or row["email"] in seen or await email_problems(store, row):
            continue
        seen.add(row["email"])
        written.append(await write_email(store, settings, row["lead_id"], subject, body))
    return written


async def before_send(store: Store, settings: Settings, payload: dict[str, Any]) -> None:
    """Checked again at the moment of sending, because days may have passed."""
    row = await prospect(store, payload["lead_id"])
    if problems := await email_problems(store, row):
        raise FreightError(f"{row['company']}: {'; '.join(problems)}")
    sent = await _all(store, "SELECT COUNT(*) AS n FROM freight_touches WHERE day = ? AND channel = 'email'"
                      " AND outcome = 'sent'", today().isoformat())
    if sent[0]["n"] >= settings.freight_daily_emails:
        raise FreightError(f"Today's limit of {settings.freight_daily_emails} freight emails is reached. Approve the rest tomorrow")


# --- teaching and results ---------------------------------------------------


async def teach(store: Store, lesson: str) -> int:
    lesson = " ".join(lesson.split())
    if not 5 <= len(lesson) <= 500:
        raise FreightError("A lesson is one or two sentences, up to 500 characters")
    cur = await store.db.execute("INSERT INTO freight_lessons (lesson, created_at) VALUES (?, ?)", (lesson, time.time()))
    await store.db.commit()
    return cur.lastrowid


async def lessons(store: Store) -> list[dict[str, Any]]:
    return await _all(store, "SELECT id, lesson FROM (SELECT * FROM freight_lessons ORDER BY id DESC LIMIT 30) ORDER BY id")


async def forget(store: Store, lesson_id: int) -> bool:
    cur = await store.db.execute("DELETE FROM freight_lessons WHERE id = ?", (lesson_id,))
    await store.db.commit()
    return cur.rowcount > 0


async def results(store: Store) -> dict[str, Any]:
    """Counts by stage, and which products and states get answers."""
    stages = await _all(store, "SELECT l.status, COUNT(*) AS n FROM freight_prospects p JOIN leads l ON l.id = p.lead_id"
                        " GROUP BY l.status")
    by = {}
    for column in ("products", "state", "source"):
        value = "CASE WHEN p.source LIKE 'FMCSA%' THEN 'FMCSA' ELSE p.source END" if column == "source" else f"p.{column}"
        by[column] = await _all(store, f"SELECT {value} AS value, COUNT(DISTINCT t.lead_id) AS reached, COUNT(DISTINCT CASE"
                                " WHEN t.outcome IN ('interested', 'replied', 'call_back', 'won') THEN t.lead_id END) AS answered"
                                " FROM freight_touches t JOIN freight_prospects p ON p.lead_id = t.lead_id"
                                " GROUP BY 1 ORDER BY answered DESC, reached DESC LIMIT 10")
    row = (await _all(store, "SELECT SUM(channel = 'call') AS calls, SUM(channel = 'email' AND outcome = 'sent') AS emails"
                      " FROM freight_touches WHERE day = ?", today().isoformat()))[0]
    ready = await _all(store, "SELECT COUNT(*) AS n FROM freight_prospects p JOIN leads l ON l.id = p.lead_id"
                       " WHERE p.next_due <= ? AND l.status NOT IN ('lost', 'won')", today().isoformat())
    return {"stages": {r["status"]: r["n"] for r in stages}, "due_today": ready[0]["n"],
            "calls_today": row["calls"] or 0, "emails_today": row["emails"] or 0, "answers_by": by}
