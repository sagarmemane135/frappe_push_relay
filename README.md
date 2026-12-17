# Frappe Push Notification Relay (Standalone Python + FCM)

A lightweight, self-hosted Push Notification Relay built with **FastAPI + SQLite + Firebase Admin SDK**.
Works seamlessly with **Frappe Framework v15, v16, and future versions** (Frappe HR / HRMS PWA, Raven, or custom Frappe apps) with **zero changes to Frappe core** and **no Frappe bench required** on the relay server.

---

## Features

- **100% Frappe Push Notification Client Compatible:** Implements `get_config`, `auth.get_credential` (`auth_webhook` verification), `token.add`/`remove`, `topic.add`/`remove`/`subscribe`/`unsubscribe`, and `send_notification.user`/`topic`.
- **Multi-Site & Multi-Project:** One tiny container (~40 MB RAM) can serve multiple Frappe sites (staging, production) and multiple projects (`hrms`, custom apps).
- **Secure by Default:**
  - Per-site `api_key` + hashed `api_secret` issued via Frappe's `auth_webhook` handshake.
  - Optional `ALLOWED_SITE_DOMAINS` allowlist so unauthorized external sites cannot register.
  - Configurable CORS (`ALLOWED_ORIGINS`) for browser `get_config` requests.
- **Automatic Dead-Token Cleanup:** Automatically prunes expired/unregistered FCM tokens from SQLite.

---

## 1. Firebase (FCM) Setup

1. Create a free Firebase project at https://console.firebase.google.com.
2. **Web App Config:** Project Overview -> Add Web App (`</>`) -> copy `apiKey`, `authDomain`, `projectId`, `storageBucket`, `messagingSenderId`, `appId`.
3. **VAPID Public Key:** Project Settings -> Cloud Messaging -> Web Push certificates -> **Generate key pair** -> copy the key pair string.
4. **Service Account JSON:** Project Settings -> Service accounts -> **Generate new private key** -> save as `firebase/hrms-service-account.json`.

---

## 2. Configure & Deploy with Docker Compose

```bash
cp .env.example .env
cp projects.example.json projects.json
mkdir -p firebase
# Place your downloaded Firebase service account JSON at:
# ./firebase/hrms-service-account.json
```

1. Edit `.env` and set your ERP domain(s):
   ```env
   ALLOWED_ORIGINS=https://erp.example.com
   ALLOWED_SITE_DOMAINS=erp.example.com
   ```
2. Edit `projects.json` with your Firebase `web_config`, `vapid_public_key`, and `service_account_path`.
3. Start the relay:
   ```bash
   docker compose up -d --build
   ```
4. Verify health locally:
   ```bash
   curl http://127.0.0.1:8085/health
   curl "http://127.0.0.1:8085/api/method/notification_relay.api.get_config?project_name=hrms"
   ```

---

## 3. Expose Over HTTPS (Nginx Reverse Proxy Example)

Browsers require HTTPS for `push_relay_server_url`. Add an Nginx server block (with Let's Encrypt SSL via Certbot) pointing `https://push-relay.example.com` to `127.0.0.1:8085`:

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
    }
}
```

---

## 4. Connect Your Frappe v15 / v16 Site

On your Frappe bench:
```bash
bench --site <your-site> set-config push_relay_server_url "https://push-relay.example.com"
bench --site <your-site> clear-cache
```

Then in Frappe Desk:
1. Open **Push Notification Settings** (`/app/push-notification-settings`).
2. *(If switching from another relay)* Clear any existing **API Key** and **API Secret**.
3. Check **Enable Push Notification Relay** and click **Save**.
4. In the **Frappe HR PWA** (`/hrms` -> Bell icon -> **Settings**), toggle **Enable Push Notifications** ON.

---

## 5. Running Locally Without Docker (Optional)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
DATABASE_PATH=./data/relay.db PROJECTS_CONFIG_PATH=./projects.json \
  uvicorn app.main:app --host 0.0.0.0 --port 8085
```
