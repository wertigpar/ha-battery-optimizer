"""Issue #42: every translation file must carry the new GGR keys."""
import ast
import json
from pathlib import Path

BASE = (
    Path(__file__).resolve().parents[1]
    / "custom_components" / "battery_optimizer"
)
CONFIG_FLOW = BASE / "config_flow.py"

FIELDS = ["battery_range_low_marker", "reserved_bottom_kwh", "reserved_top_kwh"]
ERRORS = [
    "invalid_reserved_band",
    "invalid_soc_band",
    "reserved_exceeds_capacity",
]
FILES = ["strings.json"] + [
    f"translations/{lang}.json" for lang in ("en", "fi", "sv", "da", "nb")
]


def _load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


def test_every_file_has_the_new_field_labels():
    for name in FILES:
        doc = _load(name)
        steps = {
            "config.step.user": doc["config"]["step"]["user"],
            "options.step.init": doc["options"]["step"]["init"],
        }
        for where, step in steps.items():
            data = step["data"]
            for field in FIELDS:
                assert field in data, f"{name}: missing {where}.data.{field}"
                assert data[f"{field}_description"].strip(), (
                    f"{name}: empty {where}.data.{field}_description"
                )


def test_every_file_has_the_new_error_keys():
    for name in FILES:
        doc = _load(name)
        for block in (doc["config"]["error"], doc["options"]["error"]):
            for key in ERRORS:
                assert key in block, f"{name}: missing error key {key}"


def test_options_step_description_shows_the_effective_band():
    for name in FILES:
        doc = _load(name)
        description = doc["options"]["step"]["init"]["description"]
        assert "{effective_band}" in description, (
            f"{name}: options init description lacks {{effective_band}}"
        )


ISSUE_KEYS = ["emaldo_price_feed_stale", "no_price_data"]


def test_every_file_has_the_price_feed_issue_keys():
    for name in FILES:
        doc = _load(name)
        issues = doc["issues"]
        for key in ISSUE_KEYS:
            assert key in issues, f"{name}: missing issue key {key}"
            assert issues[key]["title"].strip(), f"{name}: empty title for {key}"
            assert issues[key]["description"].strip(), (
                f"{name}: empty description for {key}"
            )


def _weekday_keys() -> tuple[str, ...]:
    """Read WEEKDAY_KEYS from config_flow.py without importing Home Assistant."""
    tree = ast.parse(CONFIG_FLOW.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "WEEKDAY_KEYS":
                    return tuple(
                        elt.value
                        for elt in node.value.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    )
    raise AssertionError("WEEKDAY_KEYS not found in config_flow.py")


def test_weekday_selector_options_are_translated():
    """The weekday SelectSelector offers WEEKDAY_KEYS ("monday".."sunday").

    The frontend looks a chip up as selector.weekday.options.<value>; keys
    left as "0".."6" never match, so the chips showed raw "monday",
    "tuesday", ... in every language.
    """
    weekday_keys = _weekday_keys()
    assert len(weekday_keys) == 7, weekday_keys

    for name in FILES:
        options = _load(name)["selector"]["weekday"]["options"]
        assert sorted(options) == sorted(weekday_keys), name
