"""Issue #43.3: a stale or unusable price feed must raise a repair issue."""
import ast
import datetime
from pathlib import Path

import tests

mod = tests.load_coordinator()[0]

SRC = (
    Path(__file__).resolve().parents[1]
    / "custom_components" / "battery_optimizer" / "coordinator.py"
)


def test_window_not_current_is_stale():
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness("2026-08-02", 96, 96, today) == "window_not_current"


def test_short_window_is_stale():
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness("2026-11-21", 40, 96, today) == "short_window"


def test_current_full_window_is_healthy():
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness("2026-11-21", 96, 96, today) is None


def test_missing_start_date_is_not_flagged_as_stale():
    # Older ha-emaldo builds do not expose start_date; absence must not raise an issue.
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness(None, 96, 96, today) is None
    assert mod.emaldo_feed_staleness("", 96, 96, today) is None


def test_unparseable_start_date_is_not_flagged_as_stale():
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness("not-a-date", 96, 96, today) is None


def test_both_issues_are_created_and_deleted():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    created, deleted = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("async_create_issue", "async_delete_issue"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        (created if node.func.attr == "async_create_issue" else deleted).add(arg.value)
    for key in ("emaldo_price_feed_stale", "no_price_data"):
        assert key in created, f"{key} never created"
        assert key in deleted, f"{key} never cleared"