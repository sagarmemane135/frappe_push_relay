"""Firebase Admin SDK wrapper for multi-project FCM delivery."""

import logging
from typing import Any

import firebase_admin
from firebase_admin import credentials, messaging

logger = logging.getLogger("frappe_push_relay")

# FCM multicast limit is 500 tokens per batch
FCM_BATCH_SIZE = 500


class FirebaseDispatcher:
    def __init__(self, projects: dict[str, dict[str, Any]]) -> None:
        self.projects = projects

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
        """Send an FCM data message to a list of tokens.

        Returns (success_count, dead_tokens_to_prune).
        """
        if not tokens:
            return 0, []

        app = self._get_app(project_name)

        # Frappe's sw.js reads payload.data.{title, body, click_action, notification_icon}.
        # FCM requires every value in `data` to be a string.
        payload: dict[str, str] = {}
        if extra_data:
            for k, v in extra_data.items():
                if v is not None:
                    payload[str(k)] = str(v)
        payload["title"] = str(title or "")
        payload["body"] = str(body or "")

        success_count = 0
        dead_tokens: list[str] = []

        for i in range(0, len(tokens), FCM_BATCH_SIZE):
            batch = tokens[i : i + FCM_BATCH_SIZE]
            message = messaging.MulticastMessage(data=payload, tokens=batch)
            response = messaging.send_each_for_multicast(message, app=app)
            success_count += response.success_count

            for idx, send_resp in enumerate(response.responses):
                if not send_resp.success:
                    exc = send_resp.exception
                    logger.warning("FCM send failed for token index %d: %s", i + idx, exc)
                    if isinstance(exc, (messaging.UnregisteredError, ValueError)):
                        dead_tokens.append(batch[idx])

        return success_count, dead_tokens
