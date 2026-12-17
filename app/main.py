"""Standalone Frappe-compatible Push Notification Relay (FastAPI + SQLite + FCM).

Implements all endpoints expected by Frappe Framework v15, v16+ (`frappe/push_notification.py`)
and Frappe HRMS PWA (`frappe-push-notification.js`).
"""

import asyncio
import json
import logging
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.db import RelayDB
from app.firebase_client import FirebaseDispatcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("frappe_push_relay")


def create_app(
    settings: Settings | None = None,
    db: RelayDB | None = None,
    dispatcher: FirebaseDispatcher | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    relay_db = db or RelayDB(cfg.database_path)
    projects = cfg.load_projects() if dispatcher is None else dispatcher.projects
    fcm = dispatcher or FirebaseDispatcher(projects, max_retries=cfg.fcm_max_retries)

    app = FastAPI(
        title="Frappe Push Notification Relay",
        version="1.0.0",
        description="Self-hosted FCM push notification relay compatible with Frappe v15/v16+.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    async def extract_params(request: Request) -> dict[str, Any]:
        """Extract params from query string, form body, or JSON body.

        FrappeClient.post_api() sends params as query parameters, while newer/custom clients
        may send form-encoded or JSON bodies. Supporting all three ensures v15/v16+ compatibility.
        """
        params: dict[str, Any] = dict(request.query_params)
        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params.update(body)
            except Exception:
                pass
        elif "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
            try:
                form = await request.form()
                params.update({k: v for k, v in form.items()})
            except Exception:
                pass
        return params

    def require_auth(request: Request, site_name: str) -> None:
        """Validate FrappeClient's `Authorization: token <api_key>:<api_secret>` header."""
        auth_header = request.headers.get("authorization") or ""
        if not auth_header.lower().startswith("token "):
            raise HTTPException(status_code=401, detail="Missing token authorization header")
        token_part = auth_header[6:].strip()
        if ":" not in token_part:
            raise HTTPException(status_code=401, detail="Malformed token authorization header")
        api_key, api_secret = token_part.split(":", 1)
        if not relay_db.verify_site_credentials(site_name, api_key, api_secret):
            raise HTTPException(status_code=401, detail="Invalid API credentials for site")

    def require_project(project_name: str) -> dict[str, Any]:
        if not project_name or project_name not in projects:
            raise HTTPException(status_code=404, detail=f"Unknown project '{project_name}'")
        return projects[project_name]

    # --- Health Check ---

    @app.get("/health")
    async def health():
        return {"status": "ok", "projects": list(projects.keys())}

    # --- 1. Public Web Config (called directly by mobile PWA browser) ---

    @app.get("/api/method/notification_relay.api.get_config")
    async def get_config(project_name: str):
        project_cfg = require_project(project_name)
        # Top-level keys required by frappe-push-notification.js
        return JSONResponse(
            {
                "config": project_cfg["web_config"],
                "vapid_public_key": project_cfg["vapid_public_key"],
            }
        )

    # --- 2. Domain Verification & Credential Handshake ---

    @app.post("/api/method/notification_relay.api.auth.get_credential")
    async def get_credential(request: Request):
        params = await extract_params(request)
        endpoint = (params.get("endpoint") or "").strip()
        protocol = (params.get("protocol") or "https").strip()
        port = str(params.get("port") or "").strip()
        token = (params.get("token") or "").strip()
        webhook_route = (params.get("webhook_route") or "/api/method/frappe.push_notification.auth_webhook").strip()
        project_name = (params.get("project_name") or "").strip()
        site_name = (params.get("site_name") or endpoint).strip()

        require_project(project_name)

        if not endpoint or not token:
            return {"message": {"success": False, "message": "Missing endpoint or registration token"}}

        if protocol not in ("https", "http") or (cfg.require_https_webhook and protocol != "https"):
            return {
                "message": {
                    "success": False,
                    "message": "Webhook protocol must be https",
                }
            }

        if not webhook_route.startswith("/api/method/"):
            return {
                "message": {
                    "success": False,
                    "message": "Invalid webhook route",
                }
            }

        if cfg.allowed_site_domains and endpoint.lower() not in cfg.allowed_site_domains:
            logger.warning("Rejected registration from non-allowlisted domain: %s", endpoint)
            return {
                "message": {
                    "success": False,
                    "message": f"Domain '{endpoint}' is not allowed on this relay server",
                }
            }

        port_suffix = f":{port}" if port else ""
        webhook_url = f"{protocol}://{endpoint}{port_suffix}{webhook_route}"
        logger.info("Verifying site '%s' via webhook: %s", site_name, webhook_url)

        try:
            async with httpx.AsyncClient(
                timeout=cfg.webhook_timeout_seconds,
                verify=cfg.verify_webhook_ssl,
                follow_redirects=False,
            ) as client:
                resp = await client.get(webhook_url)
        except Exception as exc:
            logger.warning("Webhook request failed for %s: %s", webhook_url, exc)
            return {
                "message": {
                    "success": False,
                    "message": "Domain is not reachable or webhook route is not valid",
                }
            }

        if resp.status_code != 200 or resp.text.strip() != token:
            logger.warning(
                "Webhook verification mismatch for %s (status=%s)", webhook_url, resp.status_code
            )
            return {
                "message": {
                    "success": False,
                    "message": "Domain is not reachable or webhook route is not valid",
                }
            }

        api_key, api_secret = relay_db.issue_site_credentials(site_name)
        logger.info("Issued relay credentials for site '%s'", site_name)
        return {
            "message": {
                "success": True,
                "credentials": {"api_key": api_key, "api_secret": api_secret},
            }
        }

    # --- 3. Device Token Management ---

    @app.post("/api/method/notification_relay.api.token.add")
    async def add_token(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        user_id = params.get("user_id", "")
        fcm_token = params.get("fcm_token", "")

        require_auth(request, site_name)
        require_project(project_name)
        if not user_id or not fcm_token:
            return {"message": {"success": False, "message": "Missing user_id or fcm_token"}}

        relay_db.add_token(site_name, project_name, user_id, fcm_token)
        return {"message": {"success": True, "message": "Token added"}}

    @app.post("/api/method/notification_relay.api.token.remove")
    async def remove_token(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        user_id = params.get("user_id", "")
        fcm_token = params.get("fcm_token", "")

        require_auth(request, site_name)
        require_project(project_name)
        if not user_id or not fcm_token:
            return {"message": {"success": False, "message": "Missing user_id or fcm_token"}}

        relay_db.remove_token(site_name, project_name, user_id, fcm_token)
        return {"message": {"success": True, "message": "Token removed"}}

    # --- 4. Topic Management ---

    @app.post("/api/method/notification_relay.api.topic.add")
    async def add_topic(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        topic_name = params.get("topic_name", "")

        require_auth(request, site_name)
        require_project(project_name)
        relay_db.add_topic(site_name, project_name, topic_name)
        return {"message": {"success": True}}

    @app.post("/api/method/notification_relay.api.topic.remove")
    async def remove_topic(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        topic_name = params.get("topic_name", "")

        require_auth(request, site_name)
        require_project(project_name)
        relay_db.remove_topic(site_name, project_name, topic_name)
        return {"message": {"success": True}}

    @app.post("/api/method/notification_relay.api.topic.subscribe")
    async def subscribe_topic(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        topic_name = params.get("topic_name", "")
        user_id = params.get("user_id", "")

        require_auth(request, site_name)
        require_project(project_name)
        relay_db.subscribe_topic(site_name, project_name, topic_name, user_id)
        return {"message": {"success": True}}

    @app.post("/api/method/notification_relay.api.topic.unsubscribe")
    async def unsubscribe_topic(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        topic_name = params.get("topic_name", "")
        user_id = params.get("user_id", "")

        require_auth(request, site_name)
        require_project(project_name)
        relay_db.unsubscribe_topic(site_name, project_name, topic_name, user_id)
        return {"message": {"success": True}}

    # --- 5. Send Notifications ---

    def _parse_extra_data(raw_data: Any) -> dict[str, Any]:
        if isinstance(raw_data, dict):
            return raw_data
        if isinstance(raw_data, str) and raw_data.strip():
            try:
                parsed = json.loads(raw_data)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}

    @app.post("/api/method/notification_relay.api.send_notification.user")
    async def send_notification_user(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        user_id = params.get("user_id", "")
        title = params.get("title", "")
        body = params.get("body", "")
        extra_data = _parse_extra_data(params.get("data"))

        require_auth(request, site_name)
        require_project(project_name)

        tokens = relay_db.get_user_tokens(site_name, project_name, user_id)
        if not tokens:
            return {"message": {"success": True}}

        sent, dead = await asyncio.to_thread(
            fcm.send_to_tokens, project_name, tokens, title, body, extra_data
        )
        if dead:
            relay_db.delete_dead_tokens(site_name, project_name, dead)
        logger.info("Sent notification to user '%s' on '%s' (%d/%d delivered)", user_id, site_name, sent, len(tokens))
        return {"message": {"success": True}}

    @app.post("/api/method/notification_relay.api.send_notification.topic")
    async def send_notification_topic(request: Request):
        params = await extract_params(request)
        site_name = params.get("site_name", "")
        project_name = params.get("project_name", "")
        topic_name = params.get("topic_name", "")
        title = params.get("title", "")
        body = params.get("body", "")
        extra_data = _parse_extra_data(params.get("data"))

        require_auth(request, site_name)
        require_project(project_name)

        tokens = relay_db.get_topic_tokens(site_name, project_name, topic_name)
        if not tokens:
            return {"message": {"success": True}}

        sent, dead = await asyncio.to_thread(
            fcm.send_to_tokens, project_name, tokens, title, body, extra_data
        )
        if dead:
            relay_db.delete_dead_tokens(site_name, project_name, dead)
        logger.info(
            "Sent notification to topic '%s' on '%s' (%d/%d delivered)",
            topic_name,
            site_name,
            sent,
            len(tokens),
        )
        return {"message": {"success": True}}

    return app


# Uvicorn entrypoint (`uvicorn app.main:app --host 0.0.0.0 --port 8085`)
try:
    app = create_app()
except FileNotFoundError:
    # Allows importing app.main in unit tests before projects.json exists
    app = None  # type: ignore[assignment]
