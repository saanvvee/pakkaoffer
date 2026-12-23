"""Database helpers. Uses Postgres when DATABASE_URL is set, else a local SQLite file."""
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlparse

DATABASE_URL = os.environ.get("DATABASE_URL", "")
SQLITE_PATH = os.environ.get("SQLITE_PATH", "pakkaoffer.db")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS cases (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
        claims_to_be TEXT NOT NULL, summary TEXT NOT NULL, advice TEXT NOT NULL,
        status TEXT NOT NULL, is_sample INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, published_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY, case_id TEXT NOT NULL, college TEXT NOT NULL,
        summary TEXT NOT NULL, red_flags TEXT NOT NULL, money_asked TEXT NOT NULL,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS identifiers (
        report_id TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_identifiers ON identifiers (kind, value)",
    "CREATE INDEX IF NOT EXISTS idx_reports_case ON reports (case_id)",
]

# Thousands of genuine people use these, so sharing one is not a match.
# Big company sites are here too because scammers often paste the real link.
SHARED_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com",
    "hotmail.com", "live.com", "rediffmail.com", "icloud.com", "proton.me", "protonmail.com",
    "google.com", "forms.gle", "linkedin.com", "whatsapp.com", "wa.me", "t.me", "telegram.me",
    "bit.ly", "tinyurl.com", "unstop.com", "devfolio.co", "naukri.com", "internshala.com",
    "indeed.com", "instagram.com", "youtube.com", "github.com", "netlify.app", "vercel.app",
    "tata.com", "tcs.com", "infosys.com", "wipro.com", "accenture.com", "amazon.com",
    "amazon.in", "microsoft.com", "deloitte.com", "ibm.com", "ac.in", "edu.in", "gov.in", "nic.in",
}


class DB:
    def __init__(self, con, pg):
        self.con, self.pg = con, pg

    def run(self, sql, args=()):
        return self.con.execute(sql.replace("?", "%s") if self.pg else sql, args)

    def all(self, sql, args=()):
        return [dict(r) for r in self.run(sql, args).fetchall()]

    def one(self, sql, args=()):
        row = self.run(sql, args).fetchone()
        return dict(row) if row else None


@contextmanager
def connect():
    if DATABASE_URL:
        import psycopg
        from psycopg.rows import dict_row
        con = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=15)
    else:
        con = sqlite3.connect(SQLITE_PATH, timeout=15)
        con.row_factory = sqlite3.Row
    try:
        yield DB(con, bool(DATABASE_URL))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id():
    return secrets.token_hex(5)


def is_shared(host):
    return any(host == d or host.endswith("." + d) for d in SHARED_DOMAINS)


def classify(raw):
    """Turn a phone, email, UPI ID or link into cleaned (kind, value) pairs."""
    text = str(raw).strip().lower()[:300]
    if not text:
        return []
    if "@" in text and "/" not in text:
        text = text.removeprefix("mailto:").strip("<>.,; ")
        name, _, host = text.rpartition("@")
        if not name or not host or " " in text:
            return []
        if "." not in host:
            return [("upi", text)]
        pairs = [("email", text)]
        if not is_shared(host):
            pairs.append(("domain", host))
        return pairs
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 8 and re.fullmatch(r"[\d\s()+.\-]+", text):
        return [("phone", digits[-10:])]
    if "." in text and " " not in text:
        try:
            link = urlparse(text if "://" in text else "https://" + text)
            host = (link.hostname or "").removeprefix("www.")
        except ValueError:
            return []
        if "." not in host:
            return []
        if is_shared(host):
            path = link.path.rstrip("/")
            return [("link", host + path + ("?" + link.query if link.query else ""))] if path else []
        return [("domain", host)]
    return []


def classify_all(values):
    found = []
    for value in values or []:
        for pair in classify(value):
            if pair not in found:
                found.append(pair)
    return found


def matching_cases(db, pairs):
    cases = {}
    for kind, value in pairs:
        for row in db.all(
            """SELECT DISTINCT c.* FROM cases c JOIN reports r ON r.case_id = c.id
               JOIN identifiers i ON i.report_id = r.id WHERE i.kind = ? AND i.value = ?""",
            (kind, value)):
            cases[row["id"]] = row
    return sorted(cases.values(), key=lambda c: c["created_at"])


def details(db, case):
    """Add reports, counts and identifiers to a case."""
    reports = db.all("SELECT * FROM reports WHERE case_id = ? ORDER BY created_at DESC", (case["id"],))
    for r in reports:
        r["red_flags"] = json.loads(r["red_flags"])
    flags = []
    for r in reports:
        flags += [f for f in r["red_flags"] if f not in flags]
    case.update(
        reports=reports, count=len(reports), flags=flags[:8],
        colleges=len({r["college"].strip().lower() for r in reports if r["college"].strip()}),
        identifiers=db.all(
            """SELECT i.kind, i.value, COUNT(DISTINCT i.report_id) AS seen FROM identifiers i
               JOIN reports r ON r.id = i.report_id WHERE r.case_id = ?
               GROUP BY i.kind, i.value ORDER BY seen DESC, i.kind, i.value""", (case["id"],)))
    return case


def add_report(db, data, sample=False):
    """Save one report. Join it to a case that shares an identifier, or open a new draft."""
    pairs = classify_all(data["identifiers"])
    if not pairs:
        raise ValueError("Give at least one phone number, email address, UPI ID or link from the message.")
    matches, stamp = matching_cases(db, pairs), now()
    if matches:
        case_id = matches[0]["id"]
        # this report links several unpublished cases together, so join them
        for other in matches[1:]:
            if other["status"] == "draft" and other["is_sample"] == matches[0]["is_sample"]:
                db.run("UPDATE reports SET case_id = ? WHERE case_id = ?", (case_id, other["id"]))
                db.run("DELETE FROM cases WHERE id = ?", (other["id"],))
        # a new report on a closed case needs a fresh look
        status = "draft" if matches[0]["status"] == "closed" else matches[0]["status"]
        db.run("UPDATE cases SET updated_at = ?, status = ? WHERE id = ?", (stamp, status, case_id))
    else:
        case_id = new_id()
        db.run("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            case_id, data["title"], data["kind"], data["claims_to_be"], data["summary"],
            data["advice"], "draft", int(sample), stamp, stamp, None))
    report_id = new_id()
    db.run("INSERT INTO reports VALUES (?,?,?,?,?,?,?)", (
        report_id, case_id, data["college"], data["summary"], json.dumps(data["red_flags"]),
        data["money_asked"], stamp))
    for kind, value in pairs:
        db.run("INSERT INTO identifiers VALUES (?,?,?)", (report_id, kind, value))
    return case_id, bool(matches)


def setup():
    with connect() as db:
        for statement in SCHEMA:
            db.run(statement)
        if not db.one("SELECT id FROM cases LIMIT 1"):
            seed(db)


def seed(db):
    """Made-up starting reports, shown as sample data everywhere in the app."""
    def report(college, title, kind, org, summary, ids, flags, money, advice):
        return add_report(db, dict(college=college, title=title, kind=kind, claims_to_be=org,
                                   summary=summary, identifiers=ids, red_flags=flags,
                                   money_asked=money, advice=advice), sample=True)[0]

    job = ("Hiring mail asks for a refundable laptop deposit", "job", "A large IT company")
    advice = "Do not pay. Look for the role on the company's own careers page and ask your placement cell."
    a = report("Sample College A", *job, "Offer letter without any interview. Asks for a laptop deposit before joining.",
               ["hr@campus-hiring-desk.example", "+91 00000 00101", "joiningdesk@samplebank"],
               ["No interview", "Asks for money before joining", "Sender is not on the company's domain"], "₹2,500", advice)
    report("Sample College B", *job, "Same laptop deposit, sent on WhatsApp after a mail.",
           ["+91 00000 00101", "joiningdesk@samplebank"], ["Asks for money before joining", "Pay within 2 hours"], "₹2,500", advice)
    report("Sample College C", *job, "Selected directly from resume, told to pay to confirm the seat.",
           ["hr@campus-hiring-desk.example"], ["No interview", "Pressure to act today"], "₹1,999", advice)
    db.run("UPDATE cases SET status = 'published', published_at = ? WHERE id = ?", (now(), a))
    report("Sample College B", "Hackathon invite charges a fee to release prize money", "hackathon",
           "A national hackathon", "Says the student already won a prize and must pay a processing fee to claim it.",
           ["https://national-hack-prize.example/claim", "prizes@national-hack-prize.example"],
           ["Won an event they never entered", "Fee to release a prize"], "₹499",
           "Do not pay to claim a prize. Check the event with your college's technical club.")
