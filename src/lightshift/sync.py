"""Push schedules to the controllers.

Controllers subscribe to ``<path>/<date>`` in a Firebase Realtime Database and
switch their relays from the ``events`` list. ``firebase-admin`` is an optional
dependency; the in-memory backend lets you test the flow without credentials.
"""

from __future__ import annotations

import copy
import os
from typing import Any, Protocol

from .config import FirebaseSettings


class ScheduleSink(Protocol):
    def publish(self, doc: dict[str, Any]) -> str:
        """Store the schedule document and return where it was written."""


class InMemorySink:
    """Drop-in stand-in for Firebase, used in tests and dry runs."""

    def __init__(self, path: str = "lighting/schedules") -> None:
        self.path = path.strip("/")
        self.store: dict[str, dict[str, Any]] = {}

    def publish(self, doc: dict[str, Any]) -> str:
        key = f"{self.path}/{doc['date']}"
        self.store[key] = copy.deepcopy(doc)
        return key


class FirebaseSink:
    """Firebase Realtime Database sink (requires ``pip install lightshift[firebase]``)."""

    def __init__(self, settings: FirebaseSettings, app=None) -> None:
        try:
            import firebase_admin
            from firebase_admin import credentials, db
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("install the 'firebase' extra: pip install 'lightshift[firebase]'") from exc
        if not settings.database_url:
            raise RuntimeError("firebase.database_url is not set")
        if app is None:
            cred_path = os.environ.get(settings.credentials_env)
            cred = credentials.Certificate(cred_path) if cred_path else credentials.ApplicationDefault()
            app = firebase_admin.initialize_app(cred, {"databaseURL": settings.database_url}, name="lightshift")
        self._db = db
        self._app = app
        self.path = settings.path.strip("/")

    def publish(self, doc: dict[str, Any]) -> str:
        key = f"{self.path}/{doc['date']}"
        self._db.reference(key, app=self._app).set(doc)
        return key
