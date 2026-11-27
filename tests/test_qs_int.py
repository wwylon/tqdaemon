"""F-337: bounded integer query parameters."""

from __future__ import annotations

import pytest

from tqdaemon.web.routes_read import _qs_int


@pytest.mark.parametrize(
    ("qs", "expected"),
    [
        ({}, 100),
        ({"limit": ["25"]}, 25),
        ({"limit": ["-1"]}, 1),  # used to reach SQLite as LIMIT -1 = unlimited
        ({"limit": ["0"]}, 1),
        ({"limit": ["999999"]}, 1000),
        ({"limit": ["abc"]}, 100),
        ({"limit": [""]}, 100),
    ],
)
def test_clamped_and_defaulted(qs: dict, expected: int) -> None:
    assert _qs_int(qs, "limit", 100, 1, 1000) == expected


def test_queue_history_dashboard_use_the_helper() -> None:
    import inspect

    from tqdaemon.web import routes_read

    src = inspect.getsource(routes_read)
    assert src.count('_qs_int(qs, "limit"') >= 3
    assert 'min(int(qs.get("limit", [100])[0]), 1000)' not in src
