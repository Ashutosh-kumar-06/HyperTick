"""Small best-effort progress updates for long-running graph nodes."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from pymongo import MongoClient

from swarm_orchestrator.config import Settings

logger = logging.getLogger(__name__)


def set_current_stage(task_id: str, stage: str) -> None:
    """Publish the active node before its blocking model request starts."""
    if not task_id:
        return
    client = None
    try:
        client = MongoClient(
            Settings().mongodb_url,
            connectTimeoutMS=2_000,
            serverSelectionTimeoutMS=2_000,
            socketTimeoutMS=2_500,
        )
        database = client.get_default_database()
        if database is not None:
            database.backtest_jobs.update_one(
                {"job_id": task_id, "status": "running"},
                {"$set": {"current_stage": stage, "updated_at": datetime.now(timezone.utc)}},
            )
    except Exception:
        # Progress is advisory; a MongoDB hiccup must not prevent strategy work.
        logger.debug("Could not publish progress for task %s", task_id, exc_info=True)
    finally:
        if client is not None:
            client.close()
