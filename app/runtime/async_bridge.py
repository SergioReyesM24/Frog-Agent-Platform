"""Run an async operation from synchronous orchestration code."""

import asyncio
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

_T = TypeVar("_T")


def run_coroutine_sync(coroutine: Coroutine[Any, Any, _T]) -> _T:
    """Run a coroutine even when the caller already owns an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    # Future.result propagates exceptions, including cancellation, to the caller.
    with ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="sync-async-bridge"
    ) as executor:
        return executor.submit(asyncio.run, coroutine).result()
