"""KanbanStorage Protocol abstraction layer.

ADR-045 Phase 1: SQLite-only implementation rebound behind a Protocol so a
future PostgreSQL backend can be swapped in without changing callers.

This module is intentionally thin: it re-exports the existing dataclasses and
functions from ``hermes_cli.kanban_db`` under a typed Protocol, then provides a
single ``SqliteKanbanStorage`` implementation that delegates straight back to
``kanban_db``. No behavior changes, no schema changes, no caller changes beyond
importing through this module.
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any, ContextManager, Iterable, Optional, Protocol, runtime_checkable

from hermes_cli import kanban_db as _kb

# Re-export canonical dataclasses and exceptions unchanged so callers don't have
# to import both modules.
Task = _kb.Task
Run = _kb.Run
Comment = _kb.Comment
Attachment = _kb.Attachment
Event = _kb.Event
HallucinatedCardsError = _kb.HallucinatedCardsError


@runtime_checkable
class KanbanStorage(Protocol):
    """Abstract surface used by agent tools and the kanban CLI.

    The Protocol is intentionally narrow: it covers the read/write methods the
    worker/orchestrator tool layer needs. Utility functions that do not touch
    board state (path resolution, board metadata, etc.) stay in ``kanban_db``
    and can be consumed directly where appropriate.
    """

    # ----- connection ---------------------------------------------------------
    def connect(self, board: Optional[str] = None) -> sqlite3.Connection: ...

    def connect_closing(
        self, board: Optional[str] = None
    ) -> ContextManager[Any]: ...

    # ----- writers ----------------------------------------------------------
    def create_task(
        self,
        conn: sqlite3.Connection,
        *,
        title: str,
        body: Optional[str] = None,
        assignee: Optional[str] = None,
        created_by: Optional[str] = None,
        workspace_kind: str = "scratch",
        workspace_path: Optional[str] = None,
        branch_name: Optional[str] = None,
        tenant: Optional[str] = None,
        priority: int = 0,
        parents: Iterable[str] = (),
        triage: bool = False,
        idempotency_key: Optional[str] = None,
        max_runtime_seconds: Optional[int] = None,
        skills: Optional[Iterable[str]] = None,
        max_retries: Optional[int] = None,
        goal_mode: bool = False,
        goal_max_turns: Optional[int] = None,
        initial_status: str = "running",
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> str: ...

    def update_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        title: Optional[str] = None,
        body: Optional[str] = None,
        assignee: Optional[str] = None,
        priority: Optional[int] = None,
        max_runtime_seconds: Optional[int] = None,
        max_retries: Optional[int] = None,
        goal_mode: Optional[bool] = None,
        goal_max_turns: Optional[int] = None,
        model_override: Optional[str] = None,
    ) -> bool: ...

    def complete_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        result: Optional[str] = None,
        summary: Optional[str] = None,
        metadata: Optional[dict] = None,
        created_cards: Optional[Iterable[str]] = None,
        expected_run_id: Optional[int] = None,
    ) -> bool: ...

    def block_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        reason: Optional[str] = None,
        expected_run_id: Optional[int] = None,
    ) -> bool: ...

    def unblock_task(self, conn: sqlite3.Connection, task_id: str) -> bool: ...

    def archive_task(self, conn: sqlite3.Connection, task_id: str) -> bool: ...

    def add_comment(
        self, conn: sqlite3.Connection, task_id: str, author: str, body: str
    ) -> int: ...

    def link_tasks(
        self, conn: sqlite3.Connection, *, parent_id: str, child_id: str
    ) -> None: ...

    def unlink_tasks(
        self, conn: sqlite3.Connection, *, parent_id: str, child_id: str
    ) -> bool: ...

    def _append_event(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        kind: str,
        payload: Optional[dict] = None,
        *,
        run_id: Optional[int] = None,
    ) -> None: ...

    # ----- readers ----------------------------------------------------------
    def list_tasks(
        self,
        conn: sqlite3.Connection,
        *,
        assignee: Optional[str] = None,
        status: Optional[str] = None,
        tenant: Optional[str] = None,
        session_id: Optional[str] = None,
        include_archived: bool = False,
        limit: Optional[int] = None,
        order_by: Optional[str] = None,
    ) -> list[Task]: ...

    def get_task(
        self, conn: sqlite3.Connection, task_id: str
    ) -> Optional[Task]: ...

    def get_events(self, conn: sqlite3.Connection, task_id: str) -> list[Event]: ...


class SqliteKanbanStorage:
    """SQLite-backed KanbanStorage implementation.

    Delegates every method to the existing ``kanban_db`` module. This class is
    the bridge: it satisfies ``KanbanStorage`` at runtime and lets the rest of
    the codebase switch callers from ``kanban_db`` to ``kanban_storage`` without
    behavior changes.
    """

    # Non-Protocol helpers are exposed as properties that resolve the current
    # function from ``kanban_db`` at call time.  This keeps the singleton
    # compatible with tests that monkeypatch ``hermes_cli.kanban_db`` helpers
    # (e.g. ``monkeypatch.setattr(kb, 'add_notify_sub', _boom)``).
    @property
    def parent_ids(self):
        return _kb.parent_ids

    @property
    def child_ids(self):
        return _kb.child_ids

    @property
    def list_comments(self):
        return _kb.list_comments

    @property
    def list_runs(self):
        return _kb.list_runs

    @property
    def latest_run(self):
        return _kb.latest_run

    @property
    def build_worker_context(self):
        return _kb.build_worker_context

    @property
    def recompute_ready(self):
        return _kb.recompute_ready

    @property
    def HallucinatedCardsError(self):
        return _kb.HallucinatedCardsError

    @property
    def add_notify_sub(self):
        return _kb.add_notify_sub

    @property
    def heartbeat_claim(self):
        return _kb.heartbeat_claim

    @property
    def heartbeat_worker(self):
        return _kb.heartbeat_worker

    @property
    def kanban_db_path(self):
        return _kb.kanban_db_path

    @property
    def get_current_board(self):
        return _kb.get_current_board

    @property
    def list_events(self):
        return _kb.list_events

    @property
    def latest_summary(self):
        return _kb.latest_summary

    def __init__(self) -> None:
        pass

    # ----- connection ---------------------------------------------------------
    def connect(self, board: Optional[str] = None) -> sqlite3.Connection:
        return _kb.connect(board=board)

    def connect_closing(self, board: Optional[str] = None):
        """Delegate to ``kanban_db.connect_closing`` for SQLite.

        Returned object is the same context manager produced by
        ``kanban_db.connect_closing``, so callers can write
        ``with storage.connect_closing() as conn: ...`` regardless of
        backend.
        """
        return _kb.connect_closing(board=board)

    # ----- writers ----------------------------------------------------------
    def create_task(
        self,
        conn: sqlite3.Connection,
        *,
        title: str,
        body: Optional[str] = None,
        assignee: Optional[str] = None,
        created_by: Optional[str] = None,
        workspace_kind: str = "scratch",
        workspace_path: Optional[str] = None,
        branch_name: Optional[str] = None,
        tenant: Optional[str] = None,
        priority: int = 0,
        parents: Iterable[str] = (),
        triage: bool = False,
        idempotency_key: Optional[str] = None,
        max_runtime_seconds: Optional[int] = None,
        skills: Optional[Iterable[str]] = None,
        max_retries: Optional[int] = None,
        goal_mode: bool = False,
        goal_max_turns: Optional[int] = None,
        initial_status: str = "running",
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> str:
        return _kb.create_task(
            conn,
            title=title,
            body=body,
            assignee=assignee,
            created_by=created_by,
            workspace_kind=workspace_kind,
            workspace_path=workspace_path,
            branch_name=branch_name,
            tenant=tenant,
            priority=priority,
            parents=parents,
            triage=triage,
            idempotency_key=idempotency_key,
            max_runtime_seconds=max_runtime_seconds,
            skills=skills,
            max_retries=max_retries,
            goal_mode=goal_mode,
            goal_max_turns=goal_max_turns,
            initial_status=initial_status,
            session_id=session_id,
            project_id=project_id,
        )

    def update_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        title: Optional[str] = None,
        body: Optional[str] = None,
        assignee: Optional[str] = None,
        priority: Optional[int] = None,
        max_runtime_seconds: Optional[int] = None,
        max_retries: Optional[int] = None,
        goal_mode: Optional[bool] = None,
        goal_max_turns: Optional[int] = None,
        model_override: Optional[str] = None,
    ) -> bool:
        """Update editable scalar fields on a task. Returns True if changed.

        Implemented as a direct SQL UPDATE so this new Protocol surface does
        not need a matching ``kanban_db`` function; only fields that are not
        None are touched, and an event is emitted when anything actually
        changes.
        """
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = str(title).strip()
        if body is not None:
            updates["body"] = str(body).strip() or None
        if assignee is not None:
            updates["assignee"] = _kb._canonical_assignee(assignee)
        if priority is not None:
            updates["priority"] = int(priority)
        if max_runtime_seconds is not None:
            updates["max_runtime_seconds"] = int(max_runtime_seconds)
        if max_retries is not None:
            updates["max_retries"] = int(max_retries)
        if goal_mode is not None:
            updates["goal_mode"] = 1 if goal_mode else 0
        if goal_max_turns is not None:
            updates["goal_max_turns"] = int(goal_max_turns)
        if model_override is not None:
            updates["model_override"] = str(model_override).strip() or None
        if not updates:
            return False
        with _kb.write_txn(conn):
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if not row:
                return False
            changed = False
            old = _kb.Task.from_row(row)
            for col, new_val in updates.items():
                old_val = getattr(old, col, None)
                if old_val != new_val:
                    changed = True
                    break
            if not changed:
                return True
            set_clause = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE tasks SET {set_clause} WHERE id = ?",
                list(updates.values()) + [task_id],
            )
            _kb._append_event(
                conn, task_id, "updated", {"fields": list(updates.keys())}
            )
        return True

    def complete_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        result: Optional[str] = None,
        summary: Optional[str] = None,
        metadata: Optional[dict] = None,
        created_cards: Optional[Iterable[str]] = None,
        expected_run_id: Optional[int] = None,
    ) -> bool:
        return _kb.complete_task(
            conn,
            task_id,
            result=result,
            summary=summary,
            metadata=metadata,
            created_cards=created_cards,
            expected_run_id=expected_run_id,
        )

    def block_task(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        *,
        reason: Optional[str] = None,
        expected_run_id: Optional[int] = None,
    ) -> bool:
        return _kb.block_task(
            conn, task_id, reason=reason, expected_run_id=expected_run_id
        )

    def unblock_task(self, conn: sqlite3.Connection, task_id: str) -> bool:
        return _kb.unblock_task(conn, task_id)

    def archive_task(self, conn: sqlite3.Connection, task_id: str) -> bool:
        return _kb.archive_task(conn, task_id)

    def add_comment(
        self, conn: sqlite3.Connection, task_id: str, author: str, body: str
    ) -> int:
        return _kb.add_comment(conn, task_id, author, body)

    def link_tasks(
        self, conn: sqlite3.Connection, *, parent_id: str, child_id: str
    ) -> None:
        return _kb.link_tasks(conn, parent_id, child_id)

    def unlink_tasks(
        self, conn: sqlite3.Connection, *, parent_id: str, child_id: str
    ) -> bool:
        return _kb.unlink_tasks(conn, parent_id, child_id)

    def _append_event(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        kind: str,
        payload: Optional[dict] = None,
        *,
        run_id: Optional[int] = None,
    ) -> None:
        return _kb._append_event(conn, task_id, kind, payload, run_id=run_id)

    # ----- readers ----------------------------------------------------------
    def list_tasks(self, conn: sqlite3.Connection, **kwargs) -> list[Task]:
        """Delegate to kanban_db.list_tasks with full pass-through kwargs.

        Pass-through lets new filter arguments (workflow_template_id,
        current_step_key, etc.) reach the SQLite implementation without
        having to widen the Protocol surface every time a caller adds
        a filter. The Postgres implementation mirrors the same shape.
        """
        return _kb.list_tasks(conn, **kwargs)

    def get_task(
        self, conn: sqlite3.Connection, task_id: str
    ) -> Optional[Task]:
        return _kb.get_task(conn, task_id)

    def get_events(self, conn: sqlite3.Connection, task_id: str) -> list[Event]:
        return _kb.list_events(conn, task_id)


# Module-level singleton so the agent tool layer can call ``get_storage()``
# without constructing the class every time.
_storage_instance: Optional[Any] = None


def get_storage(
    backend: Optional[str] = None,
) -> Any:
    """Return the process-wide KanbanStorage implementation.

    The backend is selected by the ``KANBAN_STORAGE`` environment variable or
    the optional ``backend`` argument.  Supported values:

    * ``sqlite`` (default) — existing SQLite implementation.
    * ``pg`` or ``postgres`` — PostgreSQL primary implementation.
    * ``dual`` — SQLite primary + Postgres secondary dual-write (PR-3b soak).
    """
    global _storage_instance
    if backend is None:
        backend = os.environ.get("KANBAN_STORAGE", "sqlite").lower().strip()
    if _storage_instance is not None and getattr(_storage_instance, "_backend", None) == backend:
        return _storage_instance
    if backend in ("pg", "postgres", "postgresql"):
        from hermes_cli import kanban_postgres as _kp

        _storage_instance = _kp.PostgresKanbanStorage()
    elif backend == "dual":
        from hermes_cli import kanban_postgres as _kp

        _storage_instance = _kp.DualWriteKanbanStorage()
    elif backend in ("sqlite", ""):
        _storage_instance = SqliteKanbanStorage()
    else:
        raise ValueError(f"unknown KANBAN_STORAGE backend: {backend}")
    _storage_instance._backend = backend  # type: ignore[attr-defined]
    return _storage_instance
