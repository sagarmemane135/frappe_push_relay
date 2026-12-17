"""Firebase Admin SDK wrapper for multi-project FCM delivery with retries & WebPush priority."""

import logging
import time
from typing import Any

import firebase_admin
from firebase_admin import credentials, exceptions, messaging

logger = logging.getLogger("frappe_push_relay")

# FCM multicast limit is 500 tokens per batch
FCM_BATCH_SIZE = 500

TRANSIENT_FCM_ERRORS = (
    exceptions.UnavailableError,
    exceptions.InternalError,
    exceptions.DeadlineExceededError,
)


class FirebaseDispatcher:
    def __init__(self, projects: dict[str, dict[str, Any]], max_retries: int = 2) -> None:
        self.projects = projects
        self.max_retries = max(0, max_retries)

    def _get_app(self, project_name: str) -> firebase_admin.App:
        if project_name not in self.projects:
            raise KeyError(f"Unknown project_name: '{project_name}'")

        try:
            return firebase_admin.get_app(project_name)
        except ValueError:
            project_cfg = self.projects[project_name]
            sa_path = project_cfg.get("service_account_path")
            sa_dict = project_cfg.get("service_account")

            if sa_path:
                cred = credentials.Certificate(sa_path)
            elif sa_dict:
                cred = credentials.Certificate(sa_dict)
            else:
                raise ValueError(
                    f"Project '{project_name}' must define 'service_account_path' or 'service_account'"
                )
            return firebase_admin.initialize_app(cred, name=project_name)

    def send_to_tokens(
        self,
        project_name: str,
        tokens: list[str],
        title: str,
        body: str,
        extra_data: dict[str, Any] | None = None,
    ) -> tuple[int, list[str]]:
        """Send an FCM data message to a list of tokens with high WebPush urgency and transient retries.

        Returns (success_count, dead_tokens_to_prune).
        """
        if not tokens:
            return 0, []

        app = self._get_app(project_name)

        # Frappe's sw.js reads payload.data.{title, body, click_action, notification_icon}.
        # Keep it data-only (no top-level Notification) to avoid duplicate alerts in Chrome,
        # while setting high WebPush urgency + 24h TTL for reliable iOS 16.4+ & Android Doze wakeups.
        payload: dict[str, str] = {}
        if extra_data:
            for k, v in extra_data.items():
                if v is not None:
                    payload[str(k)] = str(v)
        payload["title"] = str(title or "")
        payload["body"] = str(body or "")

        webpush_cfg = messaging.WebpushConfig(
            headers={
                "Urgency": "high",
                "TTL": "86400",
            }
        )

        success_count = 0
        dead_tokens: list[str] = []

        for i in range(0, len(tokens), FCM_BATCH_SIZE):
            pending = tokens[i : i + FCM_BATCH_SIZE]
            attempt = 0

            while pending:
                message = messaging.MulticastMessage(
                    data=payload,
                    tokens=pending,
                    webpush=webpush_cfg,
                )
                try:
                    response = messaging.send_each_for_multicast(message, app=app)
                except Exception as exc:
                    if attempt < self.max_retries:
                        attempt += 1
                        backoff = 0.5 * attempt
                        logger.warning(
                            "FCM batch transport error (attempt %d/%d), retrying in %.1fs: %s",
                            attempt,
                            self.max_retries,
                            backoff,
                            exc,
                        )
                        time.sleep(backoff)
                        continue
                    logger.error("FCM batch failed permanently after retries: %s", exc)
                    break

                success_count += response.success_count
                retry_tokens: list[str] = []

                for idx, send_resp in enumerate(response.responses):
                    if not send_resp.success:
                        exc = send_resp.exception
                        tok = pending[idx]
                        if isinstance(
                            exc,
                            (messaging.UnregisteredError, exceptions.InvalidArgumentError, ValueError),
                        ):
                            dead_tokens.append(tok)
                        elif isinstance(exc, TRANSIENT_FCM_ERRORS) and attempt < self.max_retries:
                            retry_tokens.append(tok)
                        else:
                            logger.warning("FCM send failed for token: %s", exc)

                if retry_tokens and attempt < self.max_retries:
                    attempt += 1
                    backoff = 0.5 * attempt
                    logger.info(
                        "Retrying %d transient FCM failures (attempt %d/%d) in %.1fs",
                        len(retry_tokens),
                        attempt,
                        self.max_retries,
                        backoff,
                    )
                    time.sleep(backoff)
                    pending = retry_tokens
                else:
                    break

        return success_count, dead_tokens
