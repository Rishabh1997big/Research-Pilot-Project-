"""RA14 (tracker T24): the runner. Runs research in the background, reports progress as events, and recovers cleanly.

    runner = ResearchRunner(config)                         # builds the graph with a SQLite checkpointer
    status = runner.start("Electric scooters in Testland")  # returns at once: {"run_id": ..., "status": "queued"}
    runner.submit_outline(run_id, {"action": "approve"})
    for event in runner.events(run_id, after_seq=0): ...    # stored events, then new ones as they happen

- Runs execute in a ThreadPoolExecutor of max_concurrent_runs workers; more runs wait with status "queued".
- A SQLite database (config.runs_db, WAL) keeps the runs (status, error code and ref, idempotency key) and every
  event with an increasing seq per run. It is also the event sink of the whole process.
- Every method that continues a run checks its status first (E_RUN_NOT_AWAITING otherwise) and takes the run's lock
  (E_RUN_BUSY when a step is still running). Worker failures become status failed with a code and a short ref; the
  exception text only goes to the log, and the checkpoint stays so resume() can retry.
- Cancel sets a flag the run's budget checks between steps; the run ends as cancelled and the sections that finished
  are still available as a partial report.
- Restart: runs that were working when the process stopped become "interrupted" (event warning interrupted);
  resume() continues them from their checkpoint. Runs waiting for a person stay as they are.
- start() with an idempotency key that was used before returns that run: a double click makes one run.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command

from app.agents.research import events, prefetch
from app.agents.research.budgets import clear_cancel, forget_run, is_cancel_requested, request_cancel, start_phase
from app.agents.research.config import ResearchConfig
from app.agents.research.errors import (
    E_CHANGE_UNCLEAR,
    E_INTERNAL,
    E_KB_DELIVERY,
    E_LIMIT_REACHED,
    E_RUN_BUSY,
    E_RUN_NOT_AWAITING,
    E_RUN_NOT_FOUND,
    E_TOPIC_INVALID,
    ResearchError,
    RunCancelled,
    new_ref,
    public_message,
)
from app.agents.research.events import Event
from app.agents.research.export import deliver_to_kb
from app.agents.research.graph import build_graph, config_for
from app.agents.research.nodes.compile import checked_report
from app.agents.research.nodes.section import forget_deduper
from app.agents.research.nodes.triage import precheck
from app.agents.research.registry import forget_registry
from app.agents.research.state import new_state

logger = logging.getLogger(__name__)

WORKING = {"queued", "triaging", "planning", "researching", "verifying", "applying_changes"}
COMPLETED = {"completed", "completed_with_warnings"}
TERMINAL = {*COMPLETED, "failed", "cancelled", "refused", "needs_clarification"}
MAX_CHANGE_CHARS = 1000


class RunStore:
    """runs and events in SQLite (WAL). Thread-safe; also the process's event sink."""

    def __init__(self, path: Path | str) -> None:
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(target, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        with self._lock:
            if target != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, topic TEXT, status TEXT, created_at TEXT, updated_at TEXT,
                    idempotency_key TEXT UNIQUE, error_code TEXT, error_ref TEXT, error_message TEXT,
                    cancel_requested INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    run_id TEXT, seq INTEGER, ts TEXT, type TEXT, data_json TEXT, PRIMARY KEY (run_id, seq)
                );
                """
            )
            self._db.commit()

    # ---- runs ----

    def create(self, run_id: str, topic: str, key: str | None) -> None:
        now = _now()
        with self._lock:
            self._db.execute(
                "INSERT INTO runs (run_id, topic, status, created_at, updated_at, idempotency_key) "
                "VALUES (?, ?, 'queued', ?, ?, ?)",
                (run_id, topic, now, now, key),
            )
            self._db.commit()

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def by_key(self, key: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE idempotency_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def delete(self, run_id: str) -> bool:
        """Remove the run and its events (an account deleting its data, G9). True when the run existed."""
        with self._lock:
            removed = self._db.execute("DELETE FROM runs WHERE run_id = ?", (run_id,)).rowcount
            self._db.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
            self._db.commit()
        return bool(removed)

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT * FROM runs ORDER BY created_at DESC, rowid DESC")]

    def update(self, run_id: str, **fields: Any) -> None:
        fields["updated_at"] = _now()
        names = ", ".join(f"{name} = ?" for name in fields)
        with self._lock:
            self._db.execute(f"UPDATE runs SET {names} WHERE run_id = ?", (*fields.values(), run_id))  # noqa: S608
            self._db.commit()
            self._changed.notify_all()

    # ---- events (EventSink) ----

    def append(self, run_id: str, type: str, data: dict[str, Any]) -> Event:
        with self._lock:
            row = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?", (run_id,)).fetchone()
            event = Event(seq=row[0] + 1, ts=_now(), run_id=run_id, type=type, data=data)
            self._db.execute(
                "INSERT INTO events (run_id, seq, ts, type, data_json) VALUES (?, ?, ?, ?, ?)",
                (run_id, event.seq, event.ts, type, json.dumps(data, ensure_ascii=False)),
            )
            self._db.commit()
            self._changed.notify_all()
            return event

    def events_after(self, run_id: str, after_seq: int = 0) -> list[Event]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, ts, type, data_json FROM events WHERE run_id = ? AND seq > ? ORDER BY seq",
                (run_id, after_seq),
            ).fetchall()
        return [Event(seq=r[0], ts=r[1], run_id=run_id, type=r[2], data=json.loads(r[3])) for r in rows]

    def wait(self, timeout: float) -> None:
        with self._changed:
            self._changed.wait(timeout)


class ResearchRunner:
    def __init__(
        self,
        config: ResearchConfig,
        graph: Any = None,
        db_path: Path | str | None = None,
        *,
        kb_ingest: Any = None,
        kb_client: Any = None,
        **graph_kwargs: Any,
    ) -> None:
        self.config = config
        self.kb_ingest = kb_ingest
        self.kb_client = kb_client
        if graph is None:
            from app.agents.research.checkpoint import make_checkpointer

            graph = build_graph(config, checkpointer=make_checkpointer(config.checkpoint_db), **graph_kwargs)
        self.graph = graph
        self.store = RunStore(db_path or config.runs_db)
        events.set_sink(self.store)
        self.executor = ThreadPoolExecutor(max_workers=config.max_concurrent_runs, thread_name_prefix="research")
        self._futures: dict[str, Future] = {}
        self._busy: set[str] = set()
        self._lock = threading.Lock()
        self._recover()

    # ---- starting ----

    def start(self, topic: str, options: dict | None = None, idempotency_key: str | None = None) -> dict:
        if idempotency_key:
            existing = self.store.by_key(idempotency_key)
            if existing:
                return self.status(existing["run_id"])
        clean = " ".join((topic or "").split())
        problem = precheck(clean, self.config)
        if problem:
            raise ResearchError(E_TOPIC_INVALID, problem)
        run_id = uuid.uuid4().hex[:12]
        try:
            self.store.create(run_id, clean, idempotency_key)
        except sqlite3.IntegrityError:  # the same key, sent twice at the same moment
            return self.status(self.store.by_key(idempotency_key or "")["run_id"])  # type: ignore[index]
        self._submit(run_id, lambda: self.graph.invoke(new_state(clean, run_id), self._cfg(run_id)), "triaging")
        return self.status(run_id)

    def clarify(self, run_id: str, topic: str) -> dict:
        """A new run for a narrower topic, after a run ended with needs_clarification."""
        self._require(run_id, {"needs_clarification"})
        return self.start(topic)

    # ---- continuing ----

    def submit_outline(self, run_id: str, decision: dict) -> dict:
        self._require(run_id, {"awaiting_outline"})
        next_status = "planning" if decision.get("action") == "revise" else "researching"
        self._submit(run_id, lambda: self.graph.invoke(Command(resume=decision), self._cfg(run_id)), next_status)
        return self.status(run_id)

    def submit_change(self, run_id: str, text: str) -> dict:
        self._require(run_id, COMPLETED)
        text = " ".join((text or "").split())
        if not text or len(text) > MAX_CHANGE_CHARS:
            raise ResearchError(E_CHANGE_UNCLEAR, "Please describe the change in 1 to 1000 characters.")
        values = self._values(run_id)
        if len(values.get("change_requests", [])) >= self.config.max_change_requests:
            limit = self.config.max_change_requests
            raise ResearchError(E_LIMIT_REACHED, f"A run accepts at most {limit} change requests.")
        self._submit(run_id, lambda: self.graph.invoke({"change_text": text}, self._cfg(run_id)), "applying_changes")
        return self.status(run_id)

    def confirm_change(self, run_id: str, confirm: bool) -> dict:
        self._require(run_id, {"awaiting_change_confirmation"})
        resume = Command(resume={"confirm": bool(confirm)})
        self._submit(run_id, lambda: self.graph.invoke(resume, self._cfg(run_id)), "applying_changes")
        return self.status(run_id)

    def resume(self, run_id: str) -> dict:
        """Continue an interrupted run, or retry a failed one, from its last checkpoint."""
        self._require(run_id, {"interrupted", "failed"})
        snapshot = self.graph.get_state(self._cfg(run_id))
        retry = self._sections_to_retry(snapshot)
        if retry:
            # The graph already ended (every section failed, e.g. the model was down): run those sections again.
            # Without this, invoke(None) had nothing to do and "retry" left the run failed.
            def work() -> None:
                start_phase(run_id, self.config, reset_counts=True)
                update = {"sections_to_run": retry, "status": "researching", "error": None}
                self.graph.update_state(self._cfg(run_id), update, as_node="change_apply")
                self.graph.invoke(None, self._cfg(run_id))
        elif snapshot.values:
            work = lambda: self.graph.invoke(None, self._cfg(run_id))  # noqa: E731 - continue from the checkpoint
        else:
            topic = self.store.get(run_id)["topic"]  # type: ignore[index]
            work = lambda: self.graph.invoke(new_state(topic, run_id), self._cfg(run_id))  # noqa: E731
        self._submit(run_id, work, "researching")
        return self.status(run_id)

    def cancel(self, run_id: str) -> dict:
        run = self._run(run_id)
        if run["status"] in TERMINAL:
            raise ResearchError(E_RUN_NOT_AWAITING, "This run has already ended.")
        if run["status"] == "awaiting_change_confirmation" and not self.is_busy(run_id):
            # The report is finished: "cancel" here means "do not apply this change", not "throw the report away".
            return self.confirm_change(run_id, False)
        with self._lock:  # with _submit's lock: a run is either being cancelled or being started, never both
            request_cancel(run_id)
            self.store.update(run_id, cancel_requested=1)
            working = run_id in self._busy
            if not working:  # waiting for a person or interrupted: nothing to stop, it simply ends
                self.store.update(run_id, status="cancelled")
        if not working:
            events.emit(run_id, events.CANCELLED)
            events.emit(run_id, events.DONE, status="cancelled")
        return self.status(run_id)

    def deliver(self, run_id: str) -> dict:
        """RA16: send the finished report to the chatbot again (after a failed delivery)."""
        self._require(run_id, COMPLETED)
        report = self._values(run_id).get("report")
        if not report:
            raise ResearchError(E_RUN_NOT_AWAITING, "The report is not ready yet.")
        if self.config.kb_mode == "off":
            raise ResearchError(E_KB_DELIVERY, "Delivery to the chatbot is switched off (RA_KB_MODE=off).")
        delivered, code = deliver_to_kb(report, self.config, ingest=self.kb_ingest, client=self.kb_client)
        if not delivered:
            events.emit(run_id, events.WARNING, code=code, message="The report could not be sent to the chatbot")
            raise ResearchError(E_KB_DELIVERY)
        events.emit(run_id, events.KB_DELIVERED, version=report.get("version"))
        return {"run_id": run_id, "delivered": True, "version": report.get("version")}

    def wait(self, run_id: str, timeout: float = 60) -> dict:
        """Block until the run's current step is done (tests and scripts)."""
        with self._lock:
            future = self._futures.get(run_id)
        if future is not None:
            future.result(timeout=timeout)
        return self.status(run_id)

    # ---- reading ----

    def status(self, run_id: str) -> dict:
        run = self._run(run_id)
        values = self._values(run_id)
        outline = values.get("outline") or None
        sections = values.get("sections", {})
        done = sum(1 for i in values.get("outline", []) if sections.get(i["section_id"], {}).get("status") in
                   ("written", "weak", "no_info", "failed", "skipped"))  # fmt: skip
        status: dict[str, Any] = {
            "run_id": run_id,
            "status": run["status"],
            "topic": run["topic"],
            "outline": outline,
            "pending": self._pending(run_id, run["status"], values),
            "progress": {"sections_total": len(values.get("outline", [])), "sections_done": done},
            "warnings": list(values.get("warnings", [])),
            "error": {
                "code": run["error_code"],
                "message": run["error_message"] or public_message(run["error_code"]),
                "ref": run["error_ref"],
            }
            if run["error_code"]
            else None,  # fmt: skip
            "report_version": (values.get("report") or {}).get("version") if values.get("version") else None,
            "sections_ready": self._sections_ready(run_id, run["status"], values),
        }
        return status

    def _sections_ready(self, run_id: str, status: str, values: dict) -> list[dict]:
        """Sections written so far in this research pass, in outline order, with their draft text (Step 2: the
        writing screen shows each section as it finishes). Only while the report is being written."""
        if status not in ("researching", "writing", "verifying", "compiling"):
            return []
        latest: dict[str, dict] = {}
        for event in self.store.events_after(run_id):
            if event.type == events.OUTLINE_APPROVED:
                latest = {}  # only this pass
            elif event.type == events.SECTION_WRITTEN and event.data.get("preview"):
                latest[event.data["section_id"]] = event.data
        titles = {i["section_id"]: i["title"] for i in values.get("outline", [])}
        return [
            {"section_id": sid, "title": titles[sid], "status": latest[sid].get("status"),
             "preview": latest[sid]["preview"]}
            for sid in titles if sid in latest
        ]  # fmt: skip

    def delete(self, run_id: str) -> bool:
        """Delete a run for good (an account deleting its data, G9): a working run is cancelled first, then its
        checkpoint, record and events are removed. True when the run existed. Nothing else calls this."""
        run = self.store.get(run_id)
        if run is None:
            return False
        if run["status"] in WORKING:
            try:
                self.cancel(run_id)
            except Exception:  # already finishing: deleting below is still right
                logger.info("Run %s could not be cancelled before deletion", run_id)
        checkpointer = getattr(self.graph, "checkpointer", None)
        if checkpointer is not None and hasattr(checkpointer, "delete_thread"):
            checkpointer.delete_thread(run_id)
        return self.store.delete(run_id)

    def list(self) -> list[dict]:
        return [
            {
                "run_id": r["run_id"],
                "topic": r["topic"],
                "status": r["status"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }  # fmt: skip
            for r in self.store.all()
        ]

    def events(
        self,
        run_id: str,
        after_seq: int = 0,
        *,
        follow: bool = True,
        poll: float = 0.5,
        stop: threading.Event | None = None,
    ) -> Iterator[Event]:
        """Stored events after `after_seq`, then (with follow) new ones as they come, until a terminal event."""
        self._run(run_id)
        last = after_seq
        while True:
            batch = self.store.events_after(run_id, last)
            for event in batch:
                last = event.seq
                yield event
            if not follow or (stop is not None and stop.is_set()):
                return
            if batch and batch[-1].type in events.TERMINAL_TYPES and not self.is_busy(run_id):
                return
            if not batch and self._run(run_id)["status"] in TERMINAL and not self.is_busy(run_id):
                return
            self.store.wait(poll)

    def report(self, run_id: str) -> dict | None:
        """The report JSON, or None when no section has finished yet."""
        run = self._run(run_id)
        values = self._values(run_id)
        if values.get("report") and run["status"] not in WORKING:
            return values["report"]
        if run["status"] in ("cancelled", "interrupted", "failed"):
            return self._partial_report(run_id, values)
        return values.get("report") or None

    def versions(self, run_id: str) -> list[dict]:
        self._run(run_id)
        return list(self._values(run_id).get("versions", []))

    # ---- internals ----

    def _cfg(self, run_id: str) -> dict:
        topic = (self.store.get(run_id) or {}).get("topic", "")
        return config_for(run_id, self.config, topic)

    def _values(self, run_id: str) -> dict:
        try:
            return dict(self.graph.get_state(self._cfg(run_id)).values)
        except Exception:
            logger.exception("Could not read the state of run %s", run_id)
            return {}

    def _run(self, run_id: str) -> dict:
        run = self.store.get(run_id)
        if run is None:
            raise ResearchError(E_RUN_NOT_FOUND)
        return run

    def is_busy(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._busy

    def _require(self, run_id: str, allowed: set[str], busy_check: bool = True) -> dict:
        run = self._run(run_id)
        if busy_check and self.is_busy(run_id):
            raise ResearchError(E_RUN_BUSY)
        if run["status"] not in allowed:
            raise ResearchError(E_RUN_NOT_AWAITING)
        return run

    def _submit(self, run_id: str, work, next_status: str) -> None:
        with self._lock:
            if run_id in self._busy:
                raise ResearchError(E_RUN_BUSY)
            if (self.store.get(run_id) or {}).get("status") == "cancelled":  # cancelled after _require checked it
                raise ResearchError(E_RUN_NOT_AWAITING, "This run was cancelled.")
            self._busy.add(run_id)
            running = sum(1 for f in self._futures.values() if not f.done())
        clear_cancel(run_id)
        self.store.update(run_id, status="queued" if running >= self.config.max_concurrent_runs else next_status,
                          error_code=None, error_ref=None, error_message=None, cancel_requested=0)  # fmt: skip
        future = self.executor.submit(self._work, run_id, work, next_status)
        with self._lock:
            self._futures[run_id] = future

    def _work(self, run_id: str, work, next_status: str) -> None:
        try:
            self.store.update(run_id, status=next_status)
            work()
            after = self._status_after(run_id)
            if is_cancel_requested(run_id) and after not in TERMINAL:
                # cancelled while triage, planning or change classification ran (nodes that never check the flag)
                raise RunCancelled()
            self.store.update(run_id, status=after)
            run = self.store.get(run_id)
            values = self._values(run_id)
            error = values.get("error")
            if error and run and run["status"] in ("failed", "refused", "needs_clarification"):
                self.store.update(run_id, error_code=error.get("code"), error_message=error.get("message"))
        except RunCancelled:
            self.store.update(run_id, status="cancelled")
            events.emit(run_id, events.CANCELLED)
            events.emit(run_id, events.DONE, status="cancelled")
        except ResearchError as exc:
            ref = new_ref()
            logger.warning("Run %s failed with %s [ref %s]", run_id, exc.code, ref)
            self.store.update(run_id, status="failed", error_code=exc.code, error_ref=ref, error_message=exc.message)
            events.emit(run_id, events.ERROR, code=exc.code, message=exc.message, ref=ref)
            events.emit(run_id, events.DONE, status="failed")
        except Exception:
            ref = new_ref()
            logger.exception("Run %s failed [ref %s]", run_id, ref)
            self.store.update(run_id, status="failed", error_code=E_INTERNAL, error_ref=ref,
                              error_message=public_message(E_INTERNAL))  # fmt: skip
            events.emit(run_id, events.ERROR, code=E_INTERNAL, message=public_message(E_INTERNAL), ref=ref)
            events.emit(run_id, events.DONE, status="failed")
        finally:
            with self._lock:
                self._busy.discard(run_id)
            # The registry and the page de-duplicator are per-step caches; the next step rebuilds them from the
            # saved graph state. Keeping them leaked memory per run and let them drift from the state.
            forget_registry(run_id)
            forget_deduper(run_id)
            prefetch.forget(run_id)
            if (self.store.get(run_id) or {}).get("status") in TERMINAL:
                forget_run(run_id)

    def _sections_to_retry(self, snapshot: Any) -> list[str]:
        """The failed or skipped sections of a run whose graph has ended; [] when it can simply continue."""
        values = snapshot.values or {}
        if snapshot.next or not values.get("outline_approved"):
            return []
        sections = values.get("sections", {})
        return [
            item["section_id"]
            for item in values.get("outline", [])
            if sections.get(item["section_id"], {}).get("status") in ("failed", "skipped", "pending", None)
        ]

    def _status_after(self, run_id: str) -> str:
        snapshot = self.graph.get_state(self._cfg(run_id))
        for task in snapshot.tasks:
            for interruption in task.interrupts:
                kind = (interruption.value or {}).get("type")
                if kind == "outline_review":
                    return "awaiting_outline"
                if kind == "change_plan":
                    return "awaiting_change_confirmation"
        return snapshot.values.get("status") or "failed"

    def _pending(self, run_id: str, status: str, values: dict) -> dict | None:
        if status in ("awaiting_outline", "awaiting_change_confirmation"):
            snapshot = self.graph.get_state(self._cfg(run_id))
            for task in snapshot.tasks:
                for interruption in task.interrupts:
                    return interruption.value
        if status == "needs_clarification":
            return {"type": "clarify", "suggestions": values.get("triage", {}).get("suggestions", [])}
        plan = values.get("pending_plan")
        if plan and plan.get("type") in ("clarify", "unsupported"):
            return plan
        return None

    def _partial_report(self, run_id: str, values: dict) -> dict | None:
        """The finished sections of a stopped run (the rest as skipped), or None when none finished."""
        sections = dict(values.get("sections", {}))
        snapshot = self.graph.get_state(self._cfg(run_id))
        for task in snapshot.tasks:
            if task.name == "section_worker" and isinstance(task.result, dict):
                sections.update(task.result.get("sections", {}))
                values = {**values, "sources": {**values.get("sources", {}), **task.result.get("sources", {})}}
        finished = [s for s in sections.values() if s.get("status") in ("written", "weak", "no_info")]
        if not finished or not values.get("outline"):
            return None
        status = self.store.get(run_id)["status"]  # type: ignore[index]
        try:
            return checked_report({**values, "sections": sections, "status": status}, self.config)
        except ResearchError:
            return None

    def _recover(self) -> None:
        for run in self.store.all():
            if run["status"] in WORKING:
                self.store.update(run["run_id"], status="interrupted")
                message = "The server restarted while this run was working. Resume it to continue."
                events.emit(run["run_id"], events.WARNING, code="interrupted", message=message)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=False)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
