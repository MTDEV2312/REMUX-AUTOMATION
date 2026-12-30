"""Application coordination layer (PySide6 controllers, state, and QThread workers)."""

from app.controller import AppController
from app.state import (
    APP_NAME,
    APP_REPO_NAME,
    APP_REPO_OWNER,
    APP_VERSION,
    UI_STATE_LABELS,
    AppState,
)

__all__ = [
    "APP_NAME",
    "APP_REPO_NAME",
    "APP_REPO_OWNER",
    "APP_VERSION",
    "AppController",
    "AppState",
    "UI_STATE_LABELS",
]
