# NEXORA HUB

A responsive digital-project marketplace powered by NEXORA and founded by B. Vetriselvan – B.Tech. The app uses Python's standard library, SQLite, and plain HTML/CSS/JavaScript; no Python packages are required.

## Features

- Responsive marketplace, project details, owner login, and animated owner dashboard.
- Owner-only project publishing, editing, payment records, customer details, and notification activity.
- SQLite persistence for projects, orders, sessions, and notification delivery attempts.
- Opaque, expiring, HTTP-only owner sessions; credentials and provider secrets are read from environment variables.
- Development simulated payments that never transfer money.
- Optional Razorpay checkout. The server verifies payment signatures and confirms the captured payment with Razorpay before unlocking the project. A signed `payment.captured` webhook is also supported.
- Optional SMTP email and Twilio SMS notifications. Missing or failed provider configuration is recorded for the owner.

## Run locally

Install Python 3.10 or later, then set the required owner credentials before starting the server.

PowerShell:

```powershell
$env:OWNER_EMAIL = "owner@example.com"
$env:OWNER_PASSWORD = "use-a-long-unique-password"
$env:PAYMENT_MODE = "simulated"
python app.py
```

Open [http://localhost:8000](http://localhost:8000). If your Python launcher is `py`, run `py -3 app.py`. The database is created at `instance/nexora.db` by default; set `NEXORA_DB_PATH` to change it.

The application intentionally refuses owner login until `OWNER_EMAIL` and `OWNER_PASSWORD` are set. Keep the `.env.example` file as a reference only: this app does not load `.env` files. Set secrets in your process environment or hosting provider's secret settings.
Simulated payments are automatically disabled when `APP_ENV=production`; checkout stays unavailable until Razorpay is configured.

## Payments

### Development

`PAYMENT_MODE=simulated` is the default. The checkout creates a pending order; the explicit **Simulate verified payment** action marks it paid for development. It does not create a QR code or transfer funds. Never describe a simulated order as a real payment.

### Razorpay

1. Create a Razorpay account and obtain test keys first. Set `PAYMENT_MODE=razorpay`, `RAZORPAY_KEY_ID`, and `RAZORPAY_KEY_SECRET` in the server environment.
2. Set `RAZORPAY_WEBHOOK_SECRET` and register `https://YOUR-DOMAIN/api/webhooks/razorpay` in Razorpay, subscribing to the `payment.captured` event.
3. Use a publicly reachable HTTPS deployment, enable automatic payment capture in the Razorpay account (the app only unlocks captured payments), and test the full checkout and webhook flow with the provider's test mode before switching to live keys.

The browser only receives the public key ID and gateway order reference. The secret never leaves the server. Project access is withheld until a valid checkout signature and a server-fetched `captured` payment state are confirmed, or a valid signed capture webhook is received. A QR scan or a client-side success screen alone does not grant access. Do not collect UPI PINs, OTPs, or banking passwords.

## Notifications

Email is sent when `SMTP_HOST` and `SMTP_FROM` are configured. TLS is used by default; set `SMTP_USE_SSL=true` for implicit TLS. Configure `SMTP_PORT`, `SMTP_USER`, and `SMTP_PASSWORD` as required by your provider.

SMS is optional and uses Twilio when `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_FROM_NUMBER` are configured. Customer phone numbers are optional. Set `OWNER_NOTIFICATION_EMAIL` and/or `OWNER_NOTIFICATION_PHONE` to direct owner alerts; owner email otherwise falls back to `OWNER_EMAIL`. Delivery attempts and configuration failures are visible in the dashboard.

## Deploy to Render

1. Push this folder to a Git repository and create a Render **Web Service** using the Python runtime.
2. Set the build command to `python -m compileall -q .` and the start command to `python app.py`.
3. Add `OWNER_EMAIL`, `OWNER_PASSWORD`, `APP_ENV=production`, `PAYMENT_MODE`, and provider secrets in Render's environment settings. Render supplies `PORT`; the server binds to `0.0.0.0`.
4. For persistent SQLite data, attach a Render persistent disk and set `NEXORA_DB_PATH` to a file on that disk (for example `/var/data/nexora.db`). Without a persistent disk, local SQLite data may be lost when the service restarts or redeploys.
5. Configure the Razorpay webhook against the final HTTPS service URL and verify test transactions before going live.

Use a unique, long owner password and rotate provider credentials through their respective dashboards. This lightweight standard-library server is suitable for a small single-instance deployment; use a managed database and a production-grade WSGI server if you need horizontal scaling or higher traffic.
