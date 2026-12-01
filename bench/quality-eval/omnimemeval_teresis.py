"""Teresis add/search adapter for the OmniMemEval user-memory protocol."""

import os
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from teresis import MemoryStore
from teresis.store import Weights


class TeresisClient:
    def __init__(self, database: Path | None = None):
        if database is None:
            database = Path(os.environ["OMNIMEMEVAL_TERESIS_DB"])
        self._time = 0.0
        self.store = MemoryStore(
            database, embedder=None, reranker=None, weights=Weights(), clock=lambda: self._time,
        )

    @staticmethod
    def scope(user_id: str) -> str:
        return "omnimemeval/" + sha256(user_id.encode()).hexdigest()

    def add(self, messages: list[dict], user_id: str) -> None:
        for message in messages:
            timestamp = message["chat_time"]
            self._time = datetime.fromisoformat(timestamp).timestamp()
            content = message["content"]
            if not message.get("name"):
                content = f"{message['role'].title()}: {content}"
            self.store.remember(
                f"[{timestamp}] {content}",
                kind="episode",
                scope=self.scope(user_id),
                source="omnimemeval",
            )

    def search(self, query: str, user_id: str, top_k: int) -> list[str]:
        scope = self.scope(user_id)
        latest = self.store.recall(scope=scope, inherit=False, k=1, touch=False)
        if not latest:
            return []
        self._time = latest[0].updated_at
        return [
            memory.content
            for memory in self.store.recall(query, scope=scope, inherit=False, k=top_k, touch=False)
        ]

    def close(self) -> None:
        self.store.close()
