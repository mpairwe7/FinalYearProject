"""Regression tests for readiness handling in the live smoke suite."""

import asyncio

import pytest

from App.tests.load.tax_education_load_suite import _wait_for_space_ready


class _StatusResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _SequenceClient:
    def __init__(self, statuses: list[int]) -> None:
        self._statuses = iter(statuses)
        self.calls = 0

    async def get(self, _url: str, *, timeout: float) -> _StatusResponse:
        assert timeout > 0
        self.calls += 1
        return _StatusResponse(next(self._statuses))


def test_smoke_readiness_retries_until_health_and_ready_are_ok() -> None:
    client = _SequenceClient([502, 502, 200, 503, 200, 200])

    health, ready = asyncio.run(
        _wait_for_space_ready(client, timeout_s=1.0, poll_s=0.1)
    )

    assert health.status_code == 200
    assert ready.status_code == 200
    assert client.calls == 6


def test_smoke_readiness_fails_after_its_deadline() -> None:
    client = _SequenceClient([502, 502])

    with pytest.raises(RuntimeError, match="did not become ready"):
        asyncio.run(_wait_for_space_ready(client, timeout_s=0.0, poll_s=0.1))

    assert client.calls == 2
