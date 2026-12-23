"""The first-install form must label every field the options form labels.

Both forms are built by the same ``_build_schema``, so they show the same
fields.  The labels live in two places (``config.step.user.data`` and
``options.step.init.data``), and the first-install copy had fallen behind:
25 fields, among them the pre-charge group with ``precharge_publish_hour``,
showed their raw key and no help text on a fresh install (#40).
"""
import json
from pathlib import Path

import pytest

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "battery_optimizer"
FILES = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_first_install_form_has_every_options_label(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    user = data["config"]["step"]["user"]["data"]
    options = data["options"]["step"]["init"]["data"]
    missing = sorted(k for k in options if k not in user)
    assert not missing, f"{path.name}: no first-install label for {missing}"
