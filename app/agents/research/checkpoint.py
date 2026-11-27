"""RA7 (tracker T11): the SQLite checkpointer. A run paused for outline approval or change confirmation survives a
restart of the API process, because LangGraph saves its state after every step (thread_id = run_id).

    saver = make_checkpointer(config.checkpoint_db)    # RA_CHECKPOINT_DB, default data/research_checkpoints.sqlite
    graph = build_graph(config, checkpointer=saver)

The connection is opened with check_same_thread=False (runs execute in worker threads; the saver has its own lock)
and in WAL mode, so readers do not block the writer. This saver is synchronous: call the graph with invoke(), from
plain `def` code or worker threads, not with ainvoke().
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver


def make_checkpointer(path: Path | str) -> SqliteSaver:
    target = str(path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(target, check_same_thread=False)
    if target != ":memory:":
        connection.execute("PRAGMA journal_mode=WAL")
    saver = SqliteSaver(connection)
    saver.setup()
    return saver


def purge_stale(runs_db: Path | str, saver: SqliteSaver, days: int = 7) -> list[str]:
    """Delete the checkpoints of runs that have waited in awaiting_outline for more than `days` days and mark them
    cancelled in the runs database. Returns their run ids. Not scheduled anywhere: call it from an admin task."""
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    with sqlite3.connect(str(runs_db)) as db:
        stale = [
            row[0]
            for row in db.execute(
                "SELECT run_id FROM runs WHERE status = 'awaiting_outline' AND updated_at < ?", (cutoff,)
            )
        ]
        for run_id in stale:
            saver.delete_thread(run_id)
            db.execute(
                "UPDATE runs SET status = 'cancelled', updated_at = ? WHERE run_id = ?",
                (datetime.now(UTC).isoformat(timespec="seconds"), run_id),
            )
    return stale
