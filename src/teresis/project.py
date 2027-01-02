"""Return to one project in a consistent snapshot, with optional private checkpoints."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import checkpoints, clients, decisions, handoff, provenance, reference_check, restore

if TYPE_CHECKING:
    from .store import MemoryStore


@dataclass(frozen=True)
class Project:
    """An exact scope. The host supplies the client identity, never a tool argument."""

    store: MemoryStore
    scope: str
    client: str | None = None
    read_only: bool | None = None

    def __post_init__(self):
        if not clients.is_project_scope(self.scope):
            raise ValueError("expected one exact scope such as project/atlas, without spaces or wildcards")
        if self.client is not None:
            object.__setattr__(self, "client", clients.clean_id(self.client))

    @contextmanager
    def _access(self, *, write=False, deferred=False):
        writable = not (self.store.read_only if self.read_only is None else self.read_only)
        if write and (not writable or self.store.read_only):
            raise PermissionError("project writes are disabled")
        with self.store._transaction(deferred=deferred) if write else self.store._snapshot():
            if self.client:
                grants = clients.load_or_deny(self.store, self.client)
                if not grants.can_read(self.scope):
                    raise PermissionError("scope is outside this client's read grants")
                writable = writable and grants.can_write(self.scope)
                if write and not writable:
                    raise PermissionError("scope is outside this client's write grants")
            yield writable

    def ask(self, query: str, *, limit: int = 5, budget_tokens: int = 800) -> dict:
        """Quote complete matching records from this exact project with source IDs."""
        with self._access():
            return self.store.ask(query, scope=self.scope, inherit=False, limit=limit, budget_tokens=budget_tokens)

    def check_citations(self, references: list[dict]) -> dict:
        """Compare cited IDs and revisions with the records visible now in this exact scope."""
        with self._access():
            return reference_check.check(self.store, self.scope, references)

    def checkpoint(self, name: str) -> dict:
        """Save an immutable mark or return the existing one on retry."""
        return checkpoints.save(self, name)

    def checkpoints(self) -> dict:
        with self._access():
            return checkpoints.list_saved(self.store, self.scope, client=self.client)

    def drop_checkpoint(self, name: str) -> dict:
        with self._access(write=True):
            return checkpoints.drop(self.store, self.scope, name, client=self.client)

    def changes(self, name: str, *, limit: int = 20, offset: int = 0) -> dict:
        """Compare the mark with what is visible now, without advancing it."""
        with self._access():
            return checkpoints.changes(self.store, self.scope, name, client=self.client, limit=limit, offset=offset)

    def impact(self, source_id: str, *, replace_with: str | None = None, limit: int = 20, offset: int = 0) -> dict:
        """Preview the direct effect on decisions and handoffs if a live source goes away."""
        if not self.client:
            raise PermissionError("decision receipts require a named client")
        with self._access():
            return decisions.impact(self.store, self.scope, source_id, replace_with=replace_with,
                                    limit=limit, offset=offset)

    def preview_restore(self, source_id: str) -> dict:
        with self._access():
            return restore.preview(self.store, self.scope, source_id)

    def restore(self, source_id: str, token: str, *, agent: str | None = None) -> dict:
        """Apply a still-current preview as a new version with fresh attribution."""
        with self._access(write=True):
            origin = provenance.ASSISTANT_TOOL if self.client else provenance.USER_TOOL
            return restore.apply(self.store, self.scope, source_id, token, client=self.client, agent=agent, origin=origin)

    def goal(self, operation: str, **data) -> dict:
        """Operate on one persistent responsibility within this project's grants."""
        from . import goals
        from . import learning
        if operation in learning.OPERATIONS:
            return learning.run(self, {"id": data.get("id")}, operation, data)
        return goals.run(self, operation, data)

    def goal_context(self, goal_id: str, *, family: str, model="", host="", budget=300, task=None) -> dict:
        """Host-only, versioned context selection within existing project grants."""
        from . import learning
        return learning.context(self, {"id": goal_id}, family=family, model=model, host=host, budget=budget, task=task)

    def resume(self, *, since: str | None = None, limit: int = 5, brief: bool = False, include_goals: bool = True,
               goal_model: str = "", goal_host: str = "") -> dict:
        """Resume from pins and recent work, a checkpoint, or a short cross-client brief."""
        if type(limit) is not int or not 1 <= limit <= 8:
            raise ValueError("limit must be an integer from 1 to 8")
        if type(brief) is not bool:
            raise ValueError("brief must be a boolean")
        if brief and since is not None:
            raise ValueError("choose either brief or since")
        with self._access() as writable:
            result = {"scope": self.scope, "as_of": self.store._read_time()}
            shown = set()
            view = checkpoints.BriefFacts(self.store, self.scope) if brief else None
            if self.client:
                states = decisions.live_states(self.store, [self.scope], now=result["as_of"])
                visible = view.visible_subject if view else None
                subjects = {mid: ok for mid, ok in states.items() if not ok and visible(mid)} if visible else states
                blocked = decisions.review_queue(self.store, self.scope, limit=limit, states=subjects)
                tasks = handoff.inbox(self.store, self.scope, self.client, writable=writable, limit=limit,
                                      states=states, visible=visible)
                next_step = tasks.pop("next", None)
                if blocked["items"]:
                    next_step = {"kind": "decision", "id": blocked["items"][0]["id"], "action": "inspect"}
                result.update(blocked=blocked, handoffs=tasks, next=next_step)
                shown.update(row["id"] for row in tasks["items"])
            if view:
                # Keep detailed goal reports and learning guidance in full resume.
                highlights, more = view.select(limit)
                return dict(result, brief=True, highlights=highlights, more=more)
            if since is not None:
                changes = checkpoints.changes(self.store, self.scope, since, client=self.client, limit=limit)
                result["changes"] = changes
                shown.update(row["id"] for row in changes["items"])
            from . import goals
            step = result.get("next") or {}
            focus = step["id"] if step.get("kind") == "handoff" and step["action"] != "inspect" else None
            if include_goals and (active := goals._resume(self, limit, writable=writable, focus=focus)):
                result["goals"] = active
                if focus:
                    for goal in active:
                        task = next((t for t in goal["tasks"] if t["id"] == step["id"] and t.get("family")), None)
                        if task:
                            guidance = self.goal_context(goal["id"], family=task["family"], task=task["id"],
                                                         model=goal_model, host=goal_host)
                            if guidance["text"]:
                                result["guidance"] = guidance
                            break
            facts = checkpoints.highlights(self.store, self.scope, limit=limit + len(shown))
            result["highlights"] = [row for row in facts if row["id"] not in shown][:limit]
            return result
