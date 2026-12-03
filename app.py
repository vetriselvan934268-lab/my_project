import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"
DB_PATH = Path(os.environ.get("NEXORA_DB_PATH", ROOT / "instance" / "nexora.db"))
APP_ENV = os.environ.get("APP_ENV", "development").lower()
PAYMENT_MODE = os.environ.get("PAYMENT_MODE", "simulated").lower()
SESSION_TTL = 60 * 60 * 12
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("nexora")


class APIError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def connect_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize_db():
    with closing(connect_db()) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                website_url TEXT NOT NULL,
                price_paise INTEGER NOT NULL CHECK (price_paise > 0),
                image_url TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL,
                contact_email TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                project_id INTEGER NOT NULL REFERENCES projects(id),
                customer_email TEXT NOT NULL,
                customer_phone TEXT NOT NULL DEFAULT '',
                amount_paise INTEGER NOT NULL,
                status TEXT NOT NULL,
                gateway_order_id TEXT NOT NULL DEFAULT '',
                gateway_payment_id TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                csrf_token TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                recipient TEXT NOT NULL,
                event TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS orders_created_idx ON orders(created_at DESC);
            CREATE INDEX IF NOT EXISTS notifications_created_idx ON notifications(created_at DESC);
            """
        )
        db.commit()


def now():
    return int(time.time())


def effective_payment_mode():
    if APP_ENV == "production" and PAYMENT_MODE == "simulated":
        return "disabled"
    return PAYMENT_MODE


def email_valid(value):
    return isinstance(value, str) and len(value) <= 254 and EMAIL_RE.fullmatch(value) is not None


def clean_text(value, label, limit, required=True):
    if not isinstance(value, str):
        raise APIError(400, f"{label} is required.")
    value = value.strip()
    if required and not value:
        raise APIError(400, f"{label} is required.")
    if len(value) > limit:
        raise APIError(400, f"{label} must be {limit} characters or fewer.")
    return value


def secure_url(value, label, optional=False):
    value = clean_text(value, label, 2048, required=not optional)
    if not value and optional:
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        hostname = parsed.hostname
    except ValueError:
        raise APIError(400, f"{label} must be a valid HTTPS URL.")
    if parsed.scheme != "https" or not hostname or parsed.username or parsed.password:
        raise APIError(400, f"{label} must be a valid HTTPS URL.")
    return value


def price_in_paise(value):
    try:
        raw_price = Decimal(str(value))
        if not raw_price.is_finite():
            raise InvalidOperation
        price = raw_price.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise APIError(400, "Enter a valid project price.")
    if raw_price != price:
        raise APIError(400, "Project price can have no more than two decimal places.")
    if price <= 0 or price > Decimal("10000000"):
        raise APIError(400, "Project price must be greater than ₹0 and no more than ₹1,00,00,000.")
    return int(price * 100)


def public_project(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "website_url": row["website_url"],
        "price_paise": row["price_paise"],
        "image_url": row["image_url"],
        "category": row["category"],
        "contact_email": row["contact_email"],
        "published": bool(row["published"]),
        "created_at": row["created_at"],
    }


def razorpay_request(path, data=None, method=None):
    key_id = os.environ.get("RAZORPAY_KEY_ID", "")
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "")
    if not key_id or not key_secret:
        raise APIError(503, "Razorpay is not configured. Add the required server environment variables.")
    body = json.dumps(data).encode("utf-8") if data is not None else None
    request = urllib.request.Request(
        "https://api.razorpay.com/v1/" + path.lstrip("/"),
        data=body,
        method=method or ("POST" if body is not None else "GET"),
        headers={"Authorization": "Basic " + base64.b64encode(
            f"{key_id}:{key_secret}".encode("utf-8")
        ).decode("ascii"), "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        log.error("Razorpay API returned HTTP %s", error.code)
        raise APIError(502, "The payment provider could not process this request. Please try again.")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        log.exception("Razorpay API request failed")
        raise APIError(502, "The payment provider is temporarily unavailable.")


def record_notification(db, order_id, channel, recipient, event, status, detail=""):
    db.execute(
        "INSERT INTO notifications(order_id,channel,recipient,event,status,detail,created_at) VALUES(?,?,?,?,?,?,?)",
        (order_id, channel, recipient, event, status, detail[:500], now()),
    )


def notify_email(db, order, project, event, subject, body):
    recipient = order["customer_email"] if event.startswith("customer_") else (
        os.environ.get("OWNER_NOTIFICATION_EMAIL") or os.environ.get("OWNER_EMAIL", "")
    )
    if not email_valid(recipient):
        record_notification(db, order["id"], "email", recipient or "(not configured)", event, "not_configured")
        return
    host = os.environ.get("SMTP_HOST", "")
    sender = os.environ.get("SMTP_FROM", "")
    if not host or not sender:
        record_notification(db, order["id"], "email", recipient, event, "not_configured")
        return
    try:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = sender
        message["To"] = recipient
        message.set_content(body)
        port = int(os.environ.get("SMTP_PORT", "587"))
        user = os.environ.get("SMTP_USER", "")
        password = os.environ.get("SMTP_PASSWORD", "")
        if os.environ.get("SMTP_USE_SSL", "").lower() == "true":
            with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                smtp.starttls()
                if user:
                    smtp.login(user, password)
                smtp.send_message(message)
        record_notification(db, order["id"], "email", recipient, event, "sent")
    except (OSError, smtplib.SMTPException, ValueError):
        log.exception("Email notification delivery failed")
        record_notification(db, order["id"], "email", recipient, event, "failed", "Email provider delivery failed")


def notify_sms(db, order, event, message):
    phone = order["customer_phone"]
    if event.startswith("owner_"):
        phone = os.environ.get("OWNER_NOTIFICATION_PHONE", "")
    if not phone:
        return
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    sender = os.environ.get("TWILIO_FROM_NUMBER", "")
    if not sid or not token or not sender:
        record_notification(db, order["id"], "sms", phone, event, "not_configured")
        return
    data = urllib.parse.urlencode({"To": phone, "From": sender, "Body": message}).encode("utf-8")
    auth = __import__("base64").b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        data=data,
        headers={"Authorization": "Basic " + auth, "Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status not in (200, 201):
                raise OSError("SMS provider rejected the request")
        record_notification(db, order["id"], "sms", phone, event, "sent")
    except (OSError, urllib.error.URLError):
        log.exception("SMS notification delivery failed")
        record_notification(db, order["id"], "sms", phone, event, "failed", "SMS provider delivery failed")


def send_order_notifications(db, order, project, success=False):
    if success:
        event = "customer_payment_success"
        subject = f"Payment confirmed — {project['name']}"
        body = (
            f"Your payment for {project['name']} has been verified.\n"
            f"Order ID: {order['id']}\n"
            f"Open your project: {project['website_url']}\n"
            "Never share your UPI PIN or OTP."
        )
        owner_event = "owner_payment_success"
        owner_subject = f"Payment received — {project['name']}"
        owner_body = f"Payment verified for order {order['id']} ({project['name']})."
        customer_sms = f"NEXORA HUB: Payment confirmed for {project['name']}. Order {order['id']}."
        owner_sms = f"NEXORA HUB: Payment verified for {project['name']}. Order {order['id']}."
    else:
        event = "customer_order_confirmation"
        subject = f"Order received — {project['name']}"
        body = (
            f"Your order for {project['name']} is awaiting payment.\n"
            f"Order ID: {order['id']}\n"
            "Project access is provided only after payment verification."
        )
        owner_event = "owner_new_order"
        owner_subject = f"New project order — {project['name']}"
        owner_body = f"New order {order['id']} for {project['name']} from {order['customer_email']}."
        customer_sms = f"NEXORA HUB: Order {order['id']} received for {project['name']}. Awaiting payment."
        owner_sms = f"NEXORA HUB: New order {order['id']} for {project['name']}."
    notify_email(db, order, project, event, subject, body)
    notify_email(db, order, project, owner_event, owner_subject, owner_body)
    notify_sms(db, order, event, customer_sms)
    notify_sms(db, order, owner_event, owner_sms)


def send_payment_failure_notifications(db, order, project):
    customer_subject = f"Payment not completed — {project['name']}"
    customer_body = (
        f"We could not confirm a payment for {project['name']}.\n"
        f"Order ID: {order['id']}\n"
        "Your order remains pending. You can safely try checkout again."
    )
    owner_subject = f"Payment attempt failed — {project['name']}"
    owner_body = f"A payment attempt for order {order['id']} ({project['name']}) was not completed."
    notify_email(db, order, project, "customer_payment_failure", customer_subject, customer_body)
    notify_email(db, order, project, "owner_payment_failure", owner_subject, owner_body)
    notify_sms(
        db, order, "customer_payment_failure",
        f"NEXORA HUB: Payment for {project['name']} was not confirmed. Order {order['id']} remains pending.",
    )
    notify_sms(
        db, order, "owner_payment_failure",
        f"NEXORA HUB: Payment attempt failed for {project['name']}. Order {order['id']}.",
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "NexoraHub/1.0"

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.address_string(), fmt % args)

    def send_json(self, status, data, headers=None):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def send_file(self, path, content_type):
        try:
            payload = path.read_bytes()
        except FileNotFoundError:
            raise APIError(404, "Page not found.")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; script-src 'self' https://checkout.razorpay.com; connect-src 'self' https://*.razorpay.com; frame-src https://*.razorpay.com; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise APIError(400, "Invalid request body.")
        if length < 0 or length > 1024 * 1024:
            raise APIError(413, "Request body is too large.")
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "Content-Type must be application/json.")
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise APIError(400, "Request body must be valid JSON.")
        if not isinstance(payload, dict):
            raise APIError(400, "Request body must be a JSON object.")
        return payload

    def enforce_origin(self):
        origin = self.headers.get("Origin", "")
        forwarded_proto = self.headers.get("X-Forwarded-Proto", "")
        scheme = "https" if (APP_ENV == "production" or forwarded_proto == "https") else "http"
        if not origin or not hmac.compare_digest(origin.rstrip("/"), f"{scheme}://{self.headers.get('Host', '')}".rstrip("/")):
            raise APIError(403, "Request origin could not be verified.")

    def owner(self, csrf=False):
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        morsel = cookie.get("nexora_session")
        if not morsel:
            raise APIError(401, "Please log in as the owner.")
        token_hash = hashlib.sha256(morsel.value.encode("utf-8")).hexdigest()
        with closing(connect_db()) as db:
            session = db.execute(
                "SELECT csrf_token FROM sessions WHERE token_hash=? AND expires_at>?",
                (token_hash, now()),
            ).fetchone()
        if not session:
            raise APIError(401, "Your session has expired. Please log in again.")
        if csrf and not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), session["csrf_token"]):
            raise APIError(403, "Request could not be verified. Refresh and try again.")

    def do_GET(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                return self.send_file(TEMPLATES / "index.html", "text/html; charset=utf-8")
            if path == "/static/styles.css":
                return self.send_file(STATIC / "styles.css", "text/css; charset=utf-8")
            if path == "/static/app.js":
                return self.send_file(STATIC / "app.js", "text/javascript; charset=utf-8")
            if path == "/health":
                return self.send_json(200, {"ok": True})
            if path == "/api/session":
                return self.session_info()
            if path == "/api/projects":
                with closing(connect_db()) as db:
                    rows = db.execute("SELECT * FROM projects WHERE published=1 ORDER BY created_at DESC").fetchall()
                return self.send_json(200, {
                    "projects": [public_project(row) for row in rows],
                    "payment_mode": effective_payment_mode(),
                })
            if path == "/api/admin/projects":
                self.owner()
                with closing(connect_db()) as db:
                    rows = db.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
                return self.send_json(200, {"projects": [public_project(row) for row in rows]})
            if path == "/api/admin/summary":
                self.owner()
                with closing(connect_db()) as db:
                    counts = db.execute(
                        """SELECT
                           (SELECT COUNT(*) FROM projects WHERE published=1) AS projects,
                           (SELECT COUNT(*) FROM orders) AS orders,
                           (SELECT COUNT(*) FROM orders WHERE status='paid') AS paid_orders,
                           (SELECT COALESCE(SUM(amount_paise),0) FROM orders WHERE status='paid') AS revenue"""
                    ).fetchone()
                    recent = db.execute(
                        """SELECT o.id,o.customer_email,o.amount_paise,o.status,o.created_at,p.name AS project_name
                           FROM orders o JOIN projects p ON p.id=o.project_id ORDER BY o.created_at DESC LIMIT 8"""
                    ).fetchall()
                return self.send_json(200, {
                    "summary": dict(counts),
                    "recent_orders": [dict(row) for row in recent],
                    "payment_mode": effective_payment_mode(),
                })
            if path == "/api/admin/orders":
                self.owner()
                with closing(connect_db()) as db:
                    rows = db.execute(
                        """SELECT o.id,o.customer_email,o.customer_phone,o.amount_paise,o.status,o.created_at,
                                  o.updated_at,p.name AS project_name
                           FROM orders o JOIN projects p ON p.id=o.project_id ORDER BY o.created_at DESC LIMIT 200"""
                    ).fetchall()
                return self.send_json(200, {"orders": [dict(row) for row in rows]})
            if path == "/api/admin/notifications":
                self.owner()
                with closing(connect_db()) as db:
                    rows = db.execute(
                        "SELECT id,order_id,channel,recipient,event,status,detail,created_at FROM notifications ORDER BY created_at DESC LIMIT 100"
                    ).fetchall()
                return self.send_json(200, {"notifications": [dict(row) for row in rows]})
            order_match = re.fullmatch(r"/api/orders/([A-Za-z0-9-]+)", path)
            if order_match:
                return self.get_order(order_match.group(1))
            return self.send_json(404, {"error": "Page not found."})
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except Exception:
            log.exception("Unhandled request error")
            self.send_json(500, {"error": "Something went wrong. Please try again."})

    def do_POST(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/login":
                return self.login()
            if path == "/api/logout":
                self.enforce_origin()
                self.owner(csrf=True)
                return self.logout()
            if path == "/api/admin/projects":
                self.enforce_origin()
                self.owner(csrf=True)
                return self.create_project()
            if path == "/api/orders":
                self.enforce_origin()
                return self.create_order()
            if path == "/api/webhooks/razorpay":
                return self.razorpay_webhook()
            order_match = re.fullmatch(r"/api/orders/([A-Za-z0-9-]+)/(simulate|verify)", path)
            if order_match:
                self.enforce_origin()
                if order_match.group(2) == "simulate":
                    return self.simulate_payment(order_match.group(1))
                return self.verify_payment(order_match.group(1))
            return self.send_json(404, {"error": "Page not found."})
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except Exception:
            log.exception("Unhandled request error")
            self.send_json(500, {"error": "Something went wrong. Please try again."})

    def do_PATCH(self):
        try:
            self.enforce_origin()
            self.owner(csrf=True)
            match = re.fullmatch(r"/api/admin/projects/(\d+)", urllib.parse.urlsplit(self.path).path)
            if not match:
                return self.send_json(404, {"error": "Page not found."})
            return self.update_project(int(match.group(1)))
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except Exception:
            log.exception("Unhandled request error")
            self.send_json(500, {"error": "Something went wrong. Please try again."})

    def do_DELETE(self):
        try:
            self.enforce_origin()
            self.owner(csrf=True)
            match = re.fullmatch(r"/api/admin/projects/(\d+)", urllib.parse.urlsplit(self.path).path)
            if not match:
                return self.send_json(404, {"error": "Page not found."})
            with closing(connect_db()) as db:
                project = db.execute("SELECT id FROM projects WHERE id=?", (int(match.group(1)),)).fetchone()
                if not project:
                    raise APIError(404, "Project not found.")
                active = db.execute("SELECT 1 FROM orders WHERE project_id=? AND status='pending' LIMIT 1", (project["id"],)).fetchone()
                if active:
                    raise APIError(409, "This project has an unpaid order and cannot be removed yet.")
                db.execute("UPDATE projects SET published=0 WHERE id=?", (project["id"],))
                db.commit()
            return self.send_json(200, {"ok": True})
        except APIError as error:
            self.send_json(error.status, {"error": error.message})
        except Exception:
            log.exception("Unhandled request error")
            self.send_json(500, {"error": "Something went wrong. Please try again."})

    def session_info(self):
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        morsel = cookie.get("nexora_session")
        if not morsel:
            return self.send_json(200, {"authenticated": False})
        token_hash = hashlib.sha256(morsel.value.encode("utf-8")).hexdigest()
        with closing(connect_db()) as db:
            session = db.execute("SELECT csrf_token FROM sessions WHERE token_hash=? AND expires_at>?", (token_hash, now())).fetchone()
        if not session:
            return self.send_json(200, {"authenticated": False})
        return self.send_json(200, {"authenticated": True, "csrf": session["csrf_token"]})

    def login(self):
        self.enforce_origin()
        body = self.read_json()
        email = body.get("email", "")
        password = body.get("password", "")
        owner_email = os.environ.get("OWNER_EMAIL", "")
        owner_password = os.environ.get("OWNER_PASSWORD", "")
        if not owner_email or not owner_password:
            raise APIError(503, "Owner login is not configured. Set OWNER_EMAIL and OWNER_PASSWORD.")
        if not isinstance(email, str) or not isinstance(password, str) or not (
            hmac.compare_digest(email.strip().lower().encode("utf-8"), owner_email.strip().lower().encode("utf-8"))
            and hmac.compare_digest(password.encode("utf-8"), owner_password.encode("utf-8"))
        ):
            raise APIError(401, "Email or password is incorrect.")
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with closing(connect_db()) as db:
            db.execute("DELETE FROM sessions WHERE expires_at<=?", (now(),))
            db.execute("INSERT INTO sessions(token_hash,csrf_token,expires_at) VALUES(?,?,?)",
                       (hashlib.sha256(token.encode("utf-8")).hexdigest(), csrf, now() + SESSION_TTL))
            db.commit()
        secure = "; Secure" if APP_ENV == "production" else ""
        cookie = f"nexora_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}{secure}"
        return self.send_json(200, {"authenticated": True, "csrf": csrf}, {"Set-Cookie": cookie})

    def logout(self):
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        morsel = cookie.get("nexora_session")
        if morsel:
            with closing(connect_db()) as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(morsel.value.encode("utf-8")).hexdigest(),))
                db.commit()
        secure = "; Secure" if APP_ENV == "production" else ""
        return self.send_json(200, {"ok": True}, {"Set-Cookie": f"nexora_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0{secure}"})

    def project_values(self, body):
        name = clean_text(body.get("name"), "Project name", 100)
        description = clean_text(body.get("description"), "Description", 2000)
        website_url = secure_url(body.get("website_url"), "Project website URL")
        price = price_in_paise(body.get("price"))
        image_url = secure_url(body.get("image_url", ""), "Project image URL", optional=True)
        category = clean_text(body.get("category"), "Category", 60)
        contact_email = clean_text(body.get("contact_email"), "Contact email", 254)
        if not email_valid(contact_email):
            raise APIError(400, "Enter a valid contact email.")
        return name, description, website_url, price, image_url, category, contact_email

    def create_project(self):
        values = self.project_values(self.read_json())
        with closing(connect_db()) as db:
            cursor = db.execute(
                """INSERT INTO projects(name,description,website_url,price_paise,image_url,category,contact_email,published,created_at)
                   VALUES(?,?,?,?,?,?,?,1,?)""", (*values, now()),
            )
            project = db.execute("SELECT * FROM projects WHERE id=?", (cursor.lastrowid,)).fetchone()
            db.commit()
        return self.send_json(201, {"project": public_project(project)})

    def update_project(self, project_id):
        values = self.project_values(self.read_json())
        with closing(connect_db()) as db:
            cursor = db.execute(
                """UPDATE projects SET name=?,description=?,website_url=?,price_paise=?,image_url=?,category=?,contact_email=?
                   WHERE id=? AND published=1""", (*values, project_id),
            )
            if cursor.rowcount == 0:
                raise APIError(404, "Project not found.")
            project = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            db.commit()
        return self.send_json(200, {"project": public_project(project)})

    def create_order(self):
        body = self.read_json()
        try:
            project_id = int(body.get("project_id"))
        except (TypeError, ValueError):
            raise APIError(400, "Select a valid project.")
        customer_email = clean_text(body.get("customer_email"), "Email", 254)
        if not email_valid(customer_email):
            raise APIError(400, "Enter a valid email address.")
        customer_phone = clean_text(body.get("customer_phone", ""), "Phone number", 30, required=False)
        with closing(connect_db()) as db:
            project = db.execute("SELECT * FROM projects WHERE id=? AND published=1", (project_id,)).fetchone()
        if not project:
            raise APIError(404, "This project is no longer available.")
        order_id = "NX-" + uuid.uuid4().hex[:16].upper()
        gateway_order_id = ""
        mode = effective_payment_mode()
        if mode == "razorpay":
            gateway_order = razorpay_request("orders", {
                "amount": project["price_paise"], "currency": "INR", "receipt": order_id,
                "notes": {"app_order_id": order_id, "project_id": str(project_id)},
            })
            gateway_order_id = gateway_order.get("id", "")
            if not gateway_order_id:
                raise APIError(502, "Payment provider did not return an order reference.")
        elif mode != "simulated":
            raise APIError(503, "Payment mode is not configured correctly.")
        timestamp = now()
        with closing(connect_db()) as db:
            db.execute(
                """INSERT INTO orders(id,project_id,customer_email,customer_phone,amount_paise,status,gateway_order_id,created_at,updated_at)
                   VALUES(?,?,?,?,?,'pending',?,?,?)""",
                (order_id, project_id, customer_email, customer_phone, project["price_paise"], gateway_order_id, timestamp, timestamp),
            )
            order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            db.commit()
        with closing(connect_db()) as db:
            send_order_notifications(db, order, project)
            db.commit()
        result = {
            "order_id": order_id, "status": "pending", "amount_paise": project["price_paise"],
            "project_name": project["name"], "payment_mode": mode,
        }
        if mode == "razorpay":
            result.update({
                "gateway_order_id": gateway_order_id,
                "key_id": os.environ.get("RAZORPAY_KEY_ID", ""),
            })
        return self.send_json(201, result)

    def get_order(self, order_id):
        with closing(connect_db()) as db:
            row = db.execute(
                """SELECT o.*,p.name AS project_name,p.description AS project_description,p.website_url,
                          p.category AS project_category
                   FROM orders o JOIN projects p ON p.id=o.project_id WHERE o.id=?""", (order_id,),
            ).fetchone()
        if not row:
            raise APIError(404, "Order not found.")
        result = {
            "order_id": row["id"], "status": row["status"], "amount_paise": row["amount_paise"],
            "project_name": row["project_name"], "created_at": row["created_at"],
        }
        if row["status"] == "paid":
            result.update({
                "project_description": row["project_description"],
                "website_url": row["website_url"],
                "project_category": row["project_category"],
            })
        return self.send_json(200, result)

    def set_paid(self, order_id, payment_id, expected_gateway_order_id=None, expected_amount_paise=None):
        with closing(connect_db()) as db:
            order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if not order:
                raise APIError(404, "Order not found.")
            if expected_gateway_order_id and order["gateway_order_id"] != expected_gateway_order_id:
                raise APIError(400, "Payment does not match this order.")
            if expected_amount_paise is not None and order["amount_paise"] != expected_amount_paise:
                raise APIError(400, "Payment amount does not match this order.")
            if order["status"] == "paid":
                return order, False
            updated_count = db.execute(
                "UPDATE orders SET status='paid',gateway_payment_id=?,updated_at=? WHERE id=? AND status='pending'",
                (payment_id, now(), order_id),
            )
            if updated_count.rowcount != 1:
                latest = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
                if latest and latest["status"] == "paid":
                    return latest, False
                raise APIError(409, "This order is not awaiting payment.")
            project = db.execute("SELECT * FROM projects WHERE id=?", (order["project_id"],)).fetchone()
            updated = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            db.commit()
        with closing(connect_db()) as db:
            send_order_notifications(db, updated, project, success=True)
            db.commit()
        return updated, True

    def simulate_payment(self, order_id):
        if effective_payment_mode() != "simulated":
            raise APIError(403, "Simulated payments are disabled.")
        self.read_json()
        order, changed = self.set_paid(order_id, "SIM-" + secrets.token_hex(8))
        return self.send_json(200, {"order_id": order["id"], "status": "paid", "already_paid": not changed})

    def verify_payment(self, order_id):
        if effective_payment_mode() != "razorpay":
            raise APIError(403, "Gateway verification is not enabled.")
        body = self.read_json()
        payment_id = clean_text(body.get("razorpay_payment_id"), "Payment reference", 100)
        gateway_order_id = clean_text(body.get("razorpay_order_id"), "Payment order reference", 100)
        signature = clean_text(body.get("razorpay_signature"), "Payment signature", 256)
        with closing(connect_db()) as db:
            order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order:
            raise APIError(404, "Order not found.")
        if order["gateway_order_id"] != gateway_order_id:
            raise APIError(400, "Payment does not match this order.")
        secret = os.environ.get("RAZORPAY_KEY_SECRET", "")
        expected = hmac.new(secret.encode("utf-8"), f"{gateway_order_id}|{payment_id}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise APIError(400, "Payment signature could not be verified.")
        payment = razorpay_request(f"payments/{urllib.parse.quote(payment_id, safe='')}")
        if (
            payment.get("order_id") != gateway_order_id
            or payment.get("status") != "captured"
            or payment.get("amount") != order["amount_paise"]
            or payment.get("currency") != "INR"
        ):
            raise APIError(409, "Payment has not been captured yet. Please wait and check again.")
        order, _ = self.set_paid(order_id, payment_id, gateway_order_id, order["amount_paise"])
        return self.send_json(200, {"order_id": order["id"], "status": "paid"})

    def razorpay_webhook(self):
        if effective_payment_mode() != "razorpay":
            raise APIError(404, "Webhook is unavailable.")
        secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
        if not secret:
            raise APIError(503, "Payment webhook is not configured.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise APIError(400, "Invalid webhook body.")
        if length <= 0 or length > 1024 * 1024:
            raise APIError(400, "Invalid webhook body.")
        raw = self.rfile.read(length)
        signature = self.headers.get("X-Razorpay-Signature", "")
        expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(signature, expected):
            raise APIError(401, "Webhook signature could not be verified.")
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            raise APIError(400, "Invalid webhook payload.")
        if event.get("event") == "payment.captured":
            entity = event.get("payload", {}).get("payment", {}).get("entity", {})
            gateway_order_id = entity.get("order_id")
            payment_id = entity.get("id")
            if not all(isinstance(item, str) and item for item in (gateway_order_id, payment_id)):
                raise APIError(400, "Webhook payment details are incomplete.")
            with closing(connect_db()) as db:
                order = db.execute("SELECT id,amount_paise FROM orders WHERE gateway_order_id=?", (gateway_order_id,)).fetchone()
            if not order:
                raise APIError(404, "Payment order reference was not found.")
            if entity.get("amount") != order["amount_paise"] or entity.get("currency") != "INR":
                raise APIError(400, "Payment amount does not match this order.")
            self.set_paid(order["id"], payment_id, gateway_order_id, order["amount_paise"])
        elif event.get("event") == "payment.failed":
            entity = event.get("payload", {}).get("payment", {}).get("entity", {})
            gateway_order_id = entity.get("order_id")
            if not isinstance(gateway_order_id, str) or not gateway_order_id:
                raise APIError(400, "Webhook payment order reference is missing.")
            with closing(connect_db()) as db:
                order = db.execute("SELECT * FROM orders WHERE gateway_order_id=?", (gateway_order_id,)).fetchone()
                if order and order["status"] == "pending":
                    project = db.execute("SELECT * FROM projects WHERE id=?", (order["project_id"],)).fetchone()
                    send_payment_failure_notifications(db, order, project)
                    db.commit()
        return self.send_json(200, {"ok": True})


def main():
    initialize_db()
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer((host, port), Handler)
    log.info("NEXORA HUB is available at http://%s:%s (payment mode: %s)", host, port, effective_payment_mode())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Shutting down NEXORA HUB")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
