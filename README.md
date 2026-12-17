# Frappe Push Notification Relay

A lightweight, self-hosted **Push Notification Relay Server** built with **FastAPI + SQLite + Firebase Admin SDK** — designed as a drop-in replacement for Frappe Cloud's proprietary push relay.

> **Zero changes to Frappe, ERPNext, or HRMS.** No Frappe bench, MariaDB, Redis, or Node required on the relay server (~40 MB RAM).

---

## Why Use This?

Starting with Frappe v15, apps like **Frappe HR (HRMS PWA)** route mobile & browser push notifications through a relay server (`push_relay_server_url`). Frappe Cloud provides a managed relay, but its backend is not open-sourced for self-hosted deployments.

This standalone Python service lets you:
- **Own your data & credentials** using your own free **Firebase Cloud Messaging (FCM)** project.
- **Stay upgrade-safe** across **Frappe v15, v16, and future versions** without patching Frappe core.
- **Serve multiple Frappe sites & apps** (production, staging, `hrms`, custom apps) from a single tiny container.

---

## Compatibility

| Component | Support |
| :--- | :--- |
| **Frappe Framework** | v15, v16+ (any version using `frappe.push_notification.PushNotification`) |
| **Frappe Apps** | Frappe HR (`hrms`) PWA, custom Frappe PWAs & mobile apps |
| **Mobile Browsers** | Android (Chrome, Edge, Firefox), iOS 16.4+ (Safari Home Screen Web App) |
| **Desktop Browsers** | Chrome, Edge, Firefox, Safari (macOS 13+) |

---

## How It Works

```mermaid
flowchart LR
    PWA["Mobile PWA (/hrms)"]
    ERP["Your Frappe / ERP Site"]
    Relay["frappe-push-relay\n(FastAPI + SQLite)"]
    FCM["Your Firebase Project\n(FCM / APNs)"]

    PWA -->|"1. GET get_config (Firebase public config + VAPID)"| Relay
    PWA -->|"2. Request device token"| FCM
    PWA -->|"3. Subscribe token"| ERP
    ERP -->|"4. First-time handshake: get_credential"| Relay
    Relay -->|"5. Verify domain: GET auth_webhook"| ERP
    ERP -->|"6. token.add / send_notification.user"| Relay
    Relay -->|"7. High-urgency WebPush via firebase-admin"| FCM
    FCM -->|"8. Wake phone & display alert"| PWA
```

### Production-Ready Built-In Features
- **Non-blocking FCM delivery:** Offloads Firebase SDK network I/O to worker threads (`asyncio.to_thread`) so concurrent pushes never stall `/health` or `get_config`.
- **iOS 16.4+ & Android Doze friendly:** Sends `data`-only payloads with `WebpushConfig(Urgency: high, TTL: 86400)` — wakes locked phones reliably without causing duplicate notifications in Chrome.
- **Automatic transient retries:** Retries temporary Google FCM `503`/timeout errors with exponential backoff.
- **Automatic token hygiene:** Prunes expired/unregistered browser tokens (`UnregisteredError`, `InvalidArgumentError`) from SQLite automatically.
- **Hardened by default:** Enforces HTTPS `auth_webhook` verification, optional domain allowlist (`ALLOWED_SITE_DOMAINS`), scoped CORS (`ALLOWED_ORIGINS`), SHA-256 hashed API secrets, and a non-root Docker container.

---

## Step 1: Set Up Your Free Firebase Project (5 Minutes)

Firebase Cloud Messaging (FCM) is **free** on both Firebase Spark and Blaze plans.

1. Open the [Firebase Console](https://console.firebase.google.com/) and click **Add project** (e.g., `company-hrms-push`).
2. **Get your Web Config:**
   - On Project Overview, click the **Web (`</>`)** icon to register a web app (e.g., `Frappe HR PWA`).
   - Copy the `firebaseConfig` object (`apiKey`, `authDomain`, `projectId`, `storageBucket`, `messagingSenderId`, `appId`).
3. **Generate a Web Push VAPID Public Key:**
   - Go to **Project Settings** (gear icon) -> **Cloud Messaging** -> **Web configuration** -> **Web Push certificates**.
   - Click **Generate key pair** and copy the **Key pair** string.
4. **Download your Service Account Private Key:**
   - Go to **Project Settings** -> **Service accounts** -> **Firebase Admin SDK (Python)**.
   - Click **Generate new private key** and save the `.json` file securely.

---

## Step 2: Deploy with Docker Compose

Clone this repo on your server (can be the same server running Frappe or a separate VPS):

```bash
git clone https://github.com/sagarmemane135/frappe_push_relay.git
cd frappe_push_relay

cp .env.example .env
cp projects.example.json projects.json
mkdir -p firebase
```

1. **Copy your Firebase Service Account JSON** into `./firebase/hrms-service-account.json`.
2. **Edit `.env`** and lock down your ERP domain(s):
   ```env
   ALLOWED_ORIGINS=https://erp.example.com
   ALLOWED_SITE_DOMAINS=erp.example.com
   REQUIRE_HTTPS_WEBHOOK=true
   FCM_MAX_RETRIES=2
   ```
   *(Multiple domains can be comma-separated, e.g. `erp.example.com,staging.example.com`.)*
3. **Edit `projects.json`** with your Firebase Web Config and VAPID key:
   ```json
   {
     "hrms": {
       "web_config": {
         "apiKey": "AIzaSy...",
         "authDomain": "your-project.firebaseapp.com",
         "projectId": "your-project",
         "storageBucket": "your-project.appspot.com",
         "messagingSenderId": "123456789012",
         "appId": "1:123456789012:web:abcdef..."
       },
       "vapid_public_key": "BEl62iUYgUivxIkv...",
       "service_account_path": "/config/firebase/hrms-service-account.json"
     }
   }
   ```
   *(You can add additional projects like `"raven"` or `"my_app"` as top-level keys in the same `projects.json`.)*
4. **Start the container:**
   ```bash
   docker compose up -d --build
   ```
5. **Verify it is running:**
   ```bash
   curl http://127.0.0.1:8085/health
   curl "http://127.0.0.1:8085/api/method/notification_relay.api.get_config?project_name=hrms"
   ```

---

## Step 3: Put HTTPS (Nginx + SSL) in Front of the Relay

Browsers require HTTPS for `push_relay_server_url`. Point a DNS record (e.g., `push-relay.example.com`) to your server and add an Nginx reverse proxy (issue SSL with `certbot --nginx -d push-relay.example.com`):

```nginx
server {
    listen 443 ssl http2;
    server_name push-relay.example.com;

    ssl_certificate     /etc/letsencrypt/live/push-relay.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/push-relay.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8085;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30s;
    }
}
```

---

## Step 4: Connect Your Frappe v15 / v16 Site

On your Frappe bench:

```bash
# Point Frappe to your self-hosted relay (NO trailing slash)
bench --site <your-site> set-config push_relay_server_url "https://push-relay.example.com"
bench --site <your-site> clear-cache
```

Then in Frappe Desk:
1. Open **Push Notification Settings** (`/app/push-notification-settings`).
2. *(If switching from Frappe Cloud's relay)* Clear any old **API Key** and **API Secret**.
3. Check **Enable Push Notification Relay** and click **Save**.
4. On your phone, open `https://erp.example.com/hrms` -> install to Home Screen -> **Bell Icon** -> **Settings** -> toggle **Enable Push Notifications** ON.

---

## Configuration Reference (`.env`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `ALLOWED_ORIGINS` | `*` | Comma-separated browser origins allowed by CORS for `get_config`. Set to `https://erp.example.com` in production. |
| `ALLOWED_SITE_DOMAINS` | *(empty)* | **Recommended in production.** Comma-separated ERP hostnames allowed to register via `auth_webhook`. Prevents unauthorized sites from using your Firebase project. |
| `REQUIRE_HTTPS_WEBHOOK` | `true` | Rejects non-HTTPS webhook verification callbacks. Set to `false` only for local HTTP testing. |
| `VERIFY_WEBHOOK_SSL` | `true` | Verifies TLS certificates when calling back your Frappe site's `auth_webhook`. |
| `WEBHOOK_TIMEOUT_SECONDS` | `10` | HTTP timeout for the `auth_webhook` callback. |
| `FCM_MAX_RETRIES` | `2` | Number of retries with exponential backoff on transient Google FCM failures (`503`/timeout). |
| `DATABASE_PATH` | `/data/relay.db` | Path to the SQLite database file inside the container. |
| `PROJECTS_CONFIG_PATH` | `/config/projects.json` | Path to your Firebase projects configuration file. |

---

## Troubleshooting

| Symptom / Error | Cause | Fix |
| :--- | :--- | :--- |
| **`Domain is not reachable or webhook route is not valid`** | Your Frappe site's `auth_webhook` is unreachable over HTTPS, or a dev bench appended `:8000` to `get_url()`. | Test `curl -i https://erp.example.com/api/method/ping` from the relay server. On dev benches behind a tunnel, set `host_name` and `webserver_port: ""` in `site_config.json`. |
| **`Domain '...' is not allowed on this relay server`** | Your ERP hostname isn't listed in `ALLOWED_SITE_DOMAINS`. | Add the hostname (without `https://`) to `ALLOWED_SITE_DOMAINS` in `.env` and run `docker compose up -d`. |
| **`Push Notification Relay is not configured properly`** in PWA | Browser blocked `get_config` due to CORS or wrong `push_relay_server_url`. | Verify `ALLOWED_ORIGINS` includes your exact ERP origin (`https://erp.example.com`, no trailing slash) and `curl https://push-relay.example.com/api/method/notification_relay.api.get_config?project_name=hrms` returns `200 OK`. |
| **`401 Invalid API credentials`** after switching relays | Frappe still has the old relay's `api_key` / `api_secret` saved. | Open **Push Notification Settings** in Desk, clear **API Key** and **API Secret**, save, and re-toggle push on mobile. |
| **Push works on Android but not iPhone** | iOS requires iOS 16.4+ and blocks Web Push inside regular Safari tabs. | In Safari on iPhone, tap **Share -> Add to Home Screen** and open Frappe HR from the Home Screen icon before enabling push. |

---

## Running Locally Without Docker & Running Tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run locally
DATABASE_PATH=./data/relay.db PROJECTS_CONFIG_PATH=./projects.json \
  uvicorn app.main:app --host 0.0.0.0 --port 8085

# Run automated test suite
pip install pytest
PYTHONPATH=. pytest -v tests/test_relay.py
```

---

## Operations: Logs, Updates & Backups

```bash
# View live logs
docker compose logs -f

# Pull updates and rebuild
git pull && docker compose up -d --build

# Backup SQLite database (optional — if lost, sites auto-re-register)
docker compose exec frappe-push-relay python -c \
  "import sqlite3; src=sqlite3.connect('/data/relay.db'); dst=sqlite3.connect('/data/relay.backup.db'); src.backup(dst)"
```
