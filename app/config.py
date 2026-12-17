"""Configuration loader for frappe-push-relay."""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any


class Settings:
    def __init__(self) -> None:
        self.database_path: str = os.getenv("DATABASE_PATH", "./data/relay.db")
        self.projects_config_path: str = os.getenv("PROJECTS_CONFIG_PATH", "./projects.json")

        raw_origins = os.getenv("ALLOWED_ORIGINS", "*").strip()
        if raw_origins == "*":
            self.allowed_origins: list[str] = ["*"]
        else:
            self.allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]

        raw_domains = os.getenv("ALLOWED_SITE_DOMAINS", "").strip()
        self.allowed_site_domains: list[str] = [
            d.strip().lower() for d in raw_domains.split(",") if d.strip()
        ]

        self.webhook_timeout_seconds: float = float(os.getenv("WEBHOOK_TIMEOUT_SECONDS", "10"))
        self.verify_webhook_ssl: bool = os.getenv("VERIFY_WEBHOOK_SSL", "true").lower() in (
            "1",
            "true",
            "yes",
        )
        self.require_https_webhook: bool = os.getenv("REQUIRE_HTTPS_WEBHOOK", "true").lower() in (
            "1",
            "true",
            "yes",
        )
        self.fcm_max_retries: int = int(os.getenv("FCM_MAX_RETRIES", "2"))

    def load_projects(self) -> dict[str, dict[str, Any]]:
        path = Path(self.projects_config_path)
        if not path.exists():
            raise FileNotFoundError(
                f"Projects config file not found at '{path}'. "
                "Copy projects.example.json to projects.json and fill in your Firebase details."
            )
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("projects.json must be a JSON object keyed by project_name (e.g. 'hrms')")
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
