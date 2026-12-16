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


def test_short_window_wins_over_old_start_date():
    today = datetime.date(2026, 11, 21)
    assert mod.emaldo_feed_staleness("2026-08-02", 40, 96, today) == "short_window"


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


def test_stale_issue_cleared_on_sensor_source_path():
    # Switching the price source to sensor is the recommended remedy for a
    # stale Emaldo feed, but it stops _parse_emaldo_price_data running, so the
    # persistent issue must be deleted in _parse_price_data itself (#43).
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_parse_price_data"
    )
    deleted = {
        arg.value
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "async_delete_issue"
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    }
    assert "emaldo_price_feed_stale" in deleted, (
        "_parse_price_data must clear the stale issue on the sensor-source path"
    )


def test_nordpool_state_change_ignores_unavailable_blip():
    import types

    created = []
    coord = object.__new__(mod.BatteryOptimizerCoordinator)
    coord.hass = types.SimpleNamespace(
        async_create_task=lambda coro: (created.append(coro), coro.close())
    )
    coord._has_tomorrow_prices = lambda: False
    coord._price_data_missing = False
    runs = []
    coord.run_optimizer = lambda **kw: (runs.append(kw), _noop_coro())[1]
    coord._async_check_locale_money = lambda: _noop_coro()

    for bad in (None, types.SimpleNamespace(state="unavailable"), types.SimpleNamespace(state="unknown")):
        event = types.SimpleNamespace(data={"new_state": bad})
        coord._nordpool_state_change(event)
    assert created == [], "unavailable/unknown sensor blips must not trigger run_optimizer"

    good = types.SimpleNamespace(state="1.898")
    # A plain price tick without tomorrow's prices only re-checks the locale
    # money defaults; it must not force a full optimizer run and push.
    coord._nordpool_state_change(types.SimpleNamespace(data={"new_state": good}))
    assert len(created) == 1
    assert runs == []

    # Tomorrow's prices available: the forced run fires.
    coord._has_tomorrow_prices = lambda: True
    coord._nordpool_state_change(types.SimpleNamespace(data={"new_state": good}))
    assert len(created) == 3
    assert runs == [{"reason": "nordpool_update", "force": True}]

    # The last run had no prices: the first valid update replans at once,
    # even without tomorrow's prices.
    coord._has_tomorrow_prices = lambda: False
    coord._price_data_missing = True
    coord._nordpool_state_change(types.SimpleNamespace(data={"new_state": good}))
    assert len(created) == 5
    assert len(runs) == 2


async def _noop_coro():
    return None


def test_no_price_data_issue_created_before_await_snapshot():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_optimizer"
    )
    issue_line = None
    snapshot_line = None
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "async_create_issue"
            and any(
                isinstance(a, ast.Constant) and a.value == "no_price_data"
                for a in node.args
            )
        ):
            issue_line = node.lineno
            # Find the enclosing `if prices_today is None:` block's snapshot await
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "prices_today"
        ):
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "_capture_run_snapshot"
                ):
                    snapshot_line = sub.lineno
    assert issue_line is not None and snapshot_line is not None
    assert issue_line < snapshot_line, (
        "async_create_issue('no_price_data') must run before await _capture_run_snapshot"
    )

