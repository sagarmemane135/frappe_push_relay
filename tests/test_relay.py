"""End-to-end tests verifying Frappe v15/v16 PushNotification protocol compatibility."""

import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import RelayDB
from app.main import create_app


class FakeDispatcher:
    def __init__(self, projects, dead_tokens=None):
        self.projects = projects
        self.dead_tokens = set(dead_tokens or [])
        self.sent_calls = []

    def send_to_tokens(self, project_name, tokens, title, body, extra_data=None):
        self.sent_calls.append(
            {
                "project_name": project_name,
                "tokens": list(tokens),
                "title": title,
                "body": body,
                "extra_data": extra_data or {},
            }
        )
        dead = [t for t in tokens if t in self.dead_tokens]
        return len(tokens) - len(dead), dead


def _build_test_client(tmp_dir: Path, allowed_domains=None, dead_tokens=None):
    projects = {
        "hrms": {
            "web_config": {
                "apiKey": "fake-key",
                "authDomain": "fake.firebaseapp.com",
                "projectId": "fake-project",
                "messagingSenderId": "12345",
                "appId": "1:12345:web:abc",
            },
            "vapid_public_key": "fake-vapid-public-key",
            "service_account_path": "/does/not/matter/in/mock",
        }
    }
    settings = Settings()
    settings.allowed_site_domains = allowed_domains or []
    db = RelayDB(str(tmp_dir / "test_relay.db"))
    dispatcher = FakeDispatcher(projects, dead_tokens=dead_tokens)
    app = create_app(settings=settings, db=db, dispatcher=dispatcher)
    return TestClient(app), db, dispatcher


def test_full_frappe_push_lifecycle():
    with tempfile.TemporaryDirectory() as tmp:
        client, db, dispatcher = _build_test_client(
            Path(tmp),
            allowed_domains=["erp.example.com"],
            dead_tokens=["stale-token-2"],
        )

        # 1. Health check
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # 2. Browser PWA calls get_config -> top-level keys (NOT wrapped in `message`)
        r = client.get("/api/method/notification_relay.api.get_config", params={"project_name": "hrms"})
        assert r.status_code == 200
        body = r.json()
        assert body["config"]["projectId"] == "fake-project"
        assert body["vapid_public_key"] == "fake-vapid-public-key"

        # 3. Domain allowlist blocks unauthorized site
        r = client.post(
            "/api/method/notification_relay.api.auth.get_credential",
            params={
                "endpoint": "evil.example.com",
                "protocol": "https",
                "port": "",
                "token": "tok123",
                "webhook_route": "/api/method/frappe.push_notification.auth_webhook",
                "project_name": "hrms",
                "site_name": "evil.example.com",
            },
        )
        assert r.status_code == 200
        assert r.json()["message"]["success"] is False

        # 4. Authorized site completes auth_webhook handshake (query params like FrappeClient.post_api)
        mock_resp = AsyncMock()
        mock_resp.status_code = 200
        mock_resp.text = "reg-token-xyz"
        with patch("httpx.AsyncClient.get", return_value=mock_resp):
            r = client.post(
                "/api/method/notification_relay.api.auth.get_credential",
                params={
                    "endpoint": "erp.example.com",
                    "protocol": "https",
                    "port": "",
                    "token": "reg-token-xyz",
                    "webhook_route": "/api/method/frappe.push_notification.auth_webhook",
                    "project_name": "hrms",
                    "site_name": "erp.example.com",
                },
            )
        assert r.status_code == 200
        msg = r.json()["message"]
        assert msg["success"] is True
        api_key = msg["credentials"]["api_key"]
        api_secret = msg["credentials"]["api_secret"]
        headers = {"Authorization": f"token {api_key}:{api_secret}"}

        # 5. Unauthorized token.add rejected
        r = client.post(
            "/api/method/notification_relay.api.token.add",
            params={
                "site_name": "erp.example.com",
                "project_name": "hrms",
                "user_id": "emp@example.com",
                "fcm_token": "tok-1",
            },
        )
        assert r.status_code == 401

        # 6. Register two tokens (one valid, one stale)
        for tok in ["valid-token-1", "stale-token-2"]:
            r = client.post(
                "/api/method/notification_relay.api.token.add",
                headers=headers,
                params={
                    "site_name": "erp.example.com",
                    "project_name": "hrms",
                    "user_id": "emp@example.com",
                    "fcm_token": tok,
                },
            )
            assert r.status_code == 200
            assert r.json()["message"]["success"] is True

        # 7. Send notification to user -> dispatches to both & prunes stale token
        r = client.post(
            "/api/method/notification_relay.api.send_notification.user",
            headers=headers,
            params={
                "site_name": "erp.example.com",
                "project_name": "hrms",
                "user_id": "emp@example.com",
                "title": "Leave Application",
                "body": "Your Leave Application was Approved",
                "data": json.dumps({"click_action": "https://erp.example.com/hrms/leave-applications/1"}),
            },
        )
        assert r.status_code == 200
        assert r.json()["message"]["success"] is True
        assert len(dispatcher.sent_calls) == 1
        assert set(dispatcher.sent_calls[0]["tokens"]) == {"valid-token-1", "stale-token-2"}
        assert db.get_user_tokens("erp.example.com", "hrms", "emp@example.com") == ["valid-token-1"]

        # 8. Topic subscribe & send_notification.topic
        r = client.post(
            "/api/method/notification_relay.api.topic.subscribe",
            headers=headers,
            params={
                "site_name": "erp.example.com",
                "project_name": "hrms",
                "topic_name": "announcements",
                "user_id": "emp@example.com",
            },
        )
        assert r.json()["message"]["success"] is True

        r = client.post(
            "/api/method/notification_relay.api.send_notification.topic",
            headers=headers,
            params={
                "site_name": "erp.example.com",
                "project_name": "hrms",
                "topic_name": "announcements",
                "title": "Holiday Notice",
                "body": "Office closed Friday",
            },
        )
        assert r.json()["message"]["success"] is True
        assert dispatcher.sent_calls[-1]["tokens"] == ["valid-token-1"]

        # 9. Remove token
        r = client.post(
            "/api/method/notification_relay.api.token.remove",
            headers=headers,
            params={
                "site_name": "erp.example.com",
                "project_name": "hrms",
                "user_id": "emp@example.com",
                "fcm_token": "valid-token-1",
            },
        )
        assert r.json()["message"]["success"] is True
        assert db.get_user_tokens("erp.example.com", "hrms", "emp@example.com") == []
