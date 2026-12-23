"""PakkaOffer: students report suspicious offers from Claude, an officer reviews, everyone can check."""
import hmac
import logging
import os
import secrets
from functools import wraps
from urllib.parse import quote

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix

import db as store
import mcp_server

# works whether the pages sit in templates/ and static/ or next to this file
HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.path.join(HERE, "templates") if os.path.isdir(os.path.join(HERE, "templates")) else HERE
STYLES = os.path.join(HERE, "static") if os.path.isdir(os.path.join(HERE, "static")) else HERE
app = Flask(__name__, template_folder=PAGES, static_folder=None)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
                  MAX_CONTENT_LENGTH=200_000, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")))
USER = os.environ.get("OFFICER_USER", "officer")
PASSWORD = os.environ.get("OFFICER_PASSWORD", "pakka-demo")
store.setup()


def base_url():
    return (os.environ.get("RENDER_EXTERNAL_URL") or request.url_root).rstrip("/")


@app.context_processor
def helpers():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return {"csrf": session["csrf"], "officer": session.get("officer"), "base": base_url()}


@app.before_request
def check_csrf():
    if request.method == "POST" and request.path != "/mcp":
        if not hmac.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "-").encode()):
            abort(400, "This form expired. Go back, refresh and try again.")


def officer_only(view):
    @wraps(view)
    def inner(*args, **kwargs):
        if not session.get("officer"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return inner


@app.get("/static/style.css")
def styles():
    return send_from_directory(STYLES, "style.css")


@app.get("/health")
def health():
    return "ok"


@app.get("/")
def home():
    q = request.args.get("q", "").strip()[:300]
    with store.connect() as db:
        pairs = store.classify(q) if q else []
        results = [store.details(db, c) for c in store.matching_cases(db, pairs)]
        alerts = [store.details(db, c) for c in db.all(
            "SELECT * FROM cases WHERE status = 'published' ORDER BY updated_at DESC LIMIT 30")]
    return render_template("home.html", q=q, usable=bool(pairs), results=results, alerts=alerts)


@app.get("/alert/<case_id>")
def alert(case_id):
    with store.connect() as db:
        case = db.one("SELECT * FROM cases WHERE id = ?", (case_id,)) or abort(404)
        store.details(db, case)
    share = quote(f"Student alert: {case['title']}. Check before you pay: {base_url()}/alert/{case_id}")
    return render_template("alert.html", c=case, share=share)


@app.get("/connect")
def connect_page():
    return render_template("connect.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        good = (hmac.compare_digest(request.form.get("user", "").strip().encode(), USER.encode())
                & hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()))
        if good:
            session["officer"] = True
            target = request.args.get("next", "")
            return redirect(target if target.startswith("/desk") else url_for("desk"))
        flash("That username or password is not right.")
    return render_template("login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.get("/desk")
@officer_only
def desk():
    with store.connect() as db:
        cases = [store.details(db, c) for c in db.all("SELECT * FROM cases ORDER BY updated_at DESC LIMIT 200")]
    return render_template("desk.html", groups=[
        ("Waiting for review", [c for c in cases if c["status"] == "draft"]),
        ("Published", [c for c in cases if c["status"] == "published"]),
        ("Closed", [c for c in cases if c["status"] == "closed"])])


@app.route("/desk/case/<case_id>", methods=["GET", "POST"])
@officer_only
def edit_case(case_id):
    with store.connect() as db:
        case = db.one("SELECT * FROM cases WHERE id = ?", (case_id,)) or abort(404)
        if request.method == "POST":
            f = {k: request.form.get(k, "").strip()[:n] for k, n in
                 (("title", 140), ("claims_to_be", 120), ("summary", 1200), ("advice", 600))}
            action = request.form.get("action")
            if not all(f.values()):
                flash("Nothing was saved. Fill in all four boxes first.")
                case.update(f)
            else:
                status = {"publish": "published", "close": "closed", "unpublish": "draft"}.get(action, case["status"])
                stamp = store.now()
                published = (case["published_at"] or stamp) if status == "published" else case["published_at"]
                db.run("""UPDATE cases SET title=?, claims_to_be=?, summary=?, advice=?, status=?,
                          updated_at=?, published_at=? WHERE id=?""",
                       (*f.values(), status, stamp, published, case_id))
                flash({"publish": "Published. Students can see this alert now.", "close": "Case closed.",
                       "unpublish": "Taken down. It is waiting for review again."}.get(action, "Changes saved."))
                return redirect(url_for("edit_case", case_id=case_id))
        store.details(db, case)
    return render_template("case.html", c=case)


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp():
    if request.method != "POST":
        return "", 405, {"Allow": "POST"}
    msg = request.get_json(silent=True)
    if msg is None:
        return jsonify(jsonrpc="2.0", id=None, error={"code": -32700, "message": "Parse error"}), 400
    try:
        reply = mcp_server.handle(msg, base_url())
    except Exception:
        logging.exception("MCP call failed")
        reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": "Something went wrong. Try again."}}
    return ("", 202) if reply is None else jsonify(reply)


if __name__ == "__main__":
    app.run(port=5000)
