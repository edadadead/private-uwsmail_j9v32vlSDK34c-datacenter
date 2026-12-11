import os
import secrets
from urllib.parse import urlparse

import requests
from flask import Flask, jsonify, render_template, request, session

# ==============================================================================
# ADD A DATA CENTER: just add "Name": "https://your-render-url.onrender.com"
# ==============================================================================
DATA_CENTERS = {
    "Primary DC": "https://uwsmail.onrender.com",
    "DC 2": "https://usumail-dc2.onrender.com",
}
# ==============================================================================

CLUSTER_SECRET = os.environ.get("CLUSTER_SECRET") or ""


def current_dc() -> tuple[str, str]:
    """Return (dc_name, dc_url) matching the current request host, or the first DC."""
    host = (request.headers.get("X-Forwarded-Host") or request.host or "").split(":")[0].lower()
    for name, url in DATA_CENTERS.items():
        if urlparse(url).hostname == host:
            return name, url
    first_name = next(iter(DATA_CENTERS))
    return first_name, DATA_CENTERS[first_name]


@app.get("/")
def home():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    dc_name, dc_url = current_dc()
    return render_template(
        "index.html",
        csrf_token=session["csrf_token"],
        domain=DOMAIN,
        dc_name=dc_name,
        dc_url=dc_url,
        data_centers=DATA_CENTERS,
    )


@app.get("/api/me")
def me():
    dc_name, dc_url = current_dc()
    uid = session.get("user_id")
    if not uid:
        return jsonify({
            "user": None,
            "csrf_token": session.get("csrf_token"),
            "dc_name": dc_name,
            "dc_url": dc_url,
        })
    try:
        ensure_db()
        with get_db() as db:
            row = db.execute("SELECT id, username, email FROM users WHERE id = %s", (uid,)).fetchone()
    except Exception:
        return jsonify({"error": "Database unavailable."}), 503
    if not row:
        session.clear()
        return jsonify({"user": None})
    return jsonify({
        "user": dict(row),
        "csrf_token": session.get("csrf_token"),
        "dc_name": dc_name,
        "dc_url": dc_url,
    })


@app.post("/api/cluster/deliver")
def cluster_deliver():
    """Receive mail sent from another Usumail data center for a local user."""
    if not CLUSTER_SECRET:
        return jsonify({"error": "Cluster secret not set"}), 503
    provided = request.headers.get("X-Cluster-Secret", "")
    if not provided or not secrets.compare_digest(provided, CLUSTER_SECRET):
        return jsonify({"error": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    target_username = (data.get("target_username") or "").strip().lower()
    sender_email = (data.get("sender_email") or "").strip().lower()
    subject = (data.get("subject") or "(No subject)").strip()[:140]
    body = (data.get("body") or "").strip()[:10000]

    if not USERNAME_RE.match(target_username) or not sender_email.endswith(f"@{DOMAIN}") or not body:
        return jsonify({"error": "Invalid payload"}), 400

    try:
        ensure_db()
        with get_db() as db:
            recipient = db.execute("SELECT id FROM users WHERE username = %s", (target_username,)).fetchone()
            if not recipient:
                return jsonify({"error": "User not on this DC"}), 404
            db.execute(
                "INSERT INTO messages (sender_email, recipient_id, subject, body) VALUES (%s, %s, %s, %s)",
                (sender_email, recipient["id"], subject, body),
            )
            db.commit()
    except Exception:
        return jsonify({"error": "Database error"}), 503

    return jsonify({"ok": True}), 201


def forward_to_other_dcs(
    active_url: str,
    target_username: str,
    sender_email: str,
    subject: str,
    body: str,
) -> str | None:
    """Try delivering to target_username on other configured data centers."""
    if not CLUSTER_SECRET:
        return None
    for name, url in DATA_CENTERS.items():
        if url.rstrip("/") == active_url.rstrip("/"):
            continue
        try:
            resp = requests.post(
                url.rstrip("/") + "/api/cluster/deliver",
                headers={"X-Cluster-Secret": CLUSTER_SECRET},
                json={
                    "target_username": target_username,
                    "sender_email": sender_email,
                    "subject": subject,
                    "body": body,
                },
                timeout=6,
            )
            if resp.status_code == 201:
                return name
        except Exception:
            continue
    return None
