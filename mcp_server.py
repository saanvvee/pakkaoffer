"""The MCP part: the actions Claude can use. There is no AI here, only saving and matching."""
import json

import db as store

VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
KINDS = ["job", "internship", "hackathon", "other"]

INSTRUCTIONS = """PakkaOffer is a shared record of suspicious job, internship and hackathon messages sent to students.
When a student shares a message: read it, pull out every phone number, email, UPI ID and link, and call check_sender first.
Tell the student what was found. Only call report_message when the student asks to report it.
A report is not proof. Say "reported", never "confirmed scam". No match does not mean the message is safe.
The company named in a message is often being impersonated, so never blame it.
Never send the student's own name, phone, email or roll number."""

IDS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20,
       "description": "The sender's phone numbers, email addresses, UPI IDs and links, exactly as written. Never the student's own."}

TOOLS = [
    {"name": "check_sender", "title": "Check a sender",
     "description": "Check whether other students have reported the phone numbers, emails, UPI IDs or links in a message. Saves nothing.",
     "inputSchema": {"type": "object", "properties": {"identifiers": IDS}, "required": ["identifiers"]},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "report_message", "title": "Report a message",
     "description": "Save a suspicious message as a report. It joins an existing case if a sender detail matches, otherwise it opens a draft case. A placement officer reviews it before any alert is public.",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "Short neutral headline about what the message does, e.g. 'Hiring mail asks for a registration fee'"},
         "kind": {"type": "string", "enum": KINDS},
         "claims_to_be": {"type": "string", "description": "The organisation the sender says they are from. It may be impersonated."},
         "summary": {"type": "string", "description": "2-3 plain sentences on what the message says and asks for. No personal details of the student."},
         "identifiers": IDS,
         "red_flags": {"type": "array", "items": {"type": "string"}, "maxItems": 8, "description": "Short specific warning signs found in this message"},
         "money_asked": {"type": "string", "description": "Amount asked for, e.g. '₹2,500'. Empty if none."},
         "advice": {"type": "string", "description": "One or two sentences telling students how to check this safely"},
         "college": {"type": "string", "description": "The student's college. Ask if you don't know it."}},
         "required": ["title", "kind", "claims_to_be", "summary", "identifiers", "red_flags", "advice", "college"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "list_alerts", "title": "List published alerts",
     "description": "List the latest alerts that a placement officer has reviewed and published.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]


def public_view(db, case, base):
    """What a student may see. Unreviewed cases only show counts."""
    store.details(db, case)
    out = {"status": {"published": "Reviewed and published", "draft": "Waiting for review",
                      "closed": "Closed by a reviewer"}[case["status"]],
           "reports": case["count"], "colleges": case["colleges"],
           "link": f"{base}/alert/{case['id']}", "is_sample_data": bool(case["is_sample"])}
    if case["status"] == "published":
        out.update(title=case["title"], claims_to_be=case["claims_to_be"],
                   summary=case["summary"], advice=case["advice"], red_flags=case["flags"])
    return out


def text(args, key, limit, required=True):
    value = args.get(key) or ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{key} is required.")
    return value[:limit]


def text_list(args, key, limit):
    values = args.get(key) or []
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"{key} must be a list of text.")
    return [v.strip()[:300] for v in values if v.strip()][:limit]


def call_tool(name, args, base):
    with store.connect() as db:
        if name == "check_sender":
            pairs = store.classify_all(text_list(args, "identifiers", 20))
            if not pairs:
                raise ValueError("No usable phone number, email, UPI ID or link was given.")
            found = [public_view(db, c, base) for c in store.matching_cases(db, pairs)]
            return {"checked": [v for _, v in pairs], "matches": found,
                    "note": "Reports are not proof." if found else "No reports yet. This does not mean the message is safe."}
        if name == "report_message":
            kind = args.get("kind")
            if kind not in KINDS:
                raise ValueError("kind must be one of: " + ", ".join(KINDS))
            case_id, joined = store.add_report(db, {
                "title": text(args, "title", 140), "kind": kind,
                "claims_to_be": text(args, "claims_to_be", 120), "summary": text(args, "summary", 1200),
                "advice": text(args, "advice", 600), "college": text(args, "college", 120),
                "money_asked": text(args, "money_asked", 60, False),
                "identifiers": text_list(args, "identifiers", 20), "red_flags": text_list(args, "red_flags", 8)})
            case = db.one("SELECT * FROM cases WHERE id = ?", (case_id,))
            return {"saved": True, "matched_existing_case": joined, "case": public_view(db, case, base),
                    "officer_edit_link": f"{base}/desk/case/{case_id}"}
        if name == "list_alerts":
            rows = db.all("SELECT * FROM cases WHERE status = 'published' ORDER BY updated_at DESC LIMIT 20")
            return {"alerts": [public_view(db, c, base) for c in rows]}
    raise KeyError(name)


def handle(msg, base):
    """Answer one JSON-RPC message. Returns None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in msg or "method" not in msg:
        return None
    method, params = msg["method"], msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": msg["id"], "result": result}

    def fail(code, message):
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": code, "message": message}}

    if not isinstance(params, dict):
        return fail(-32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "pakkaoffer", "title": "PakkaOffer", "version": "1.0.0"},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in [t["name"] for t in TOOLS] or not isinstance(args, dict):
            return fail(-32602, "Unknown tool or bad arguments")
        try:
            data = call_tool(name, args, base)
        except ValueError as err:
            return ok({"content": [{"type": "text", "text": str(err)}], "isError": True})
        return ok({"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]})
    return fail(-32601, "Method not found")
