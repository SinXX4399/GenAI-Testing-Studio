"""Read consistent in-memory worker snapshots without holding locks during rendering."""
from typing import Any


def snapshot_cache(worker) -> dict[str, dict[str, Any]]:
    with worker.lock:
        return {key: dict(value) for key, value in worker.cache.items()}
