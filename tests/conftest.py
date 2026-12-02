import asyncio

import pytest
from bluesky.run_engine import RunEngine, TransitionError


@pytest.fixture
def RE(request: pytest.FixtureRequest) -> RunEngine:
    loop = asyncio.new_event_loop()
    RE = RunEngine({}, call_returns_result=True, loop=loop)

    def clean_event_loop():
        if RE.state not in ("idle", "panicked"):
            try:
                RE.halt()
            except TransitionError:
                pass
        loop.call_soon_threadsafe(loop.stop)
        RE._th.join()
        loop.close()

    request.addfinalizer(clean_event_loop)
    return RE
