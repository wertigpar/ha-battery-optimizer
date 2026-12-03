"""Issue #44: DeviceRegistry compatibility on HA Core < 2026.8."""
import types

import tests

mod = tests.load_coordinator()[0]
C = mod.BatteryOptimizerCoordinator


def _coord():
    c = object.__new__(C)
    c.hass = object()
    c._emaldo_entry_id = "entry456"
    c._emaldo_device_id = "dev123"
    return c


def test_resolve_emaldo_registry_device_id_pre_2026_8_fallback(monkeypatch):
    calls = []

    class LegacyDevReg:
        def async_get_device(self, *, identifiers=None):
            calls.append(identifiers)
            return types.SimpleNamespace(id="uuid-legacy")

    monkeypatch.setattr(mod.dr, "async_get", lambda hass: LegacyDevReg())
    assert _coord()._resolve_emaldo_registry_device_id() == "uuid-legacy"
    assert calls == [{(mod.EMALDO_DOMAIN, "dev123")}]


def test_resolve_emaldo_registry_device_id_2026_8_uses_by_identifier(monkeypatch):
    calls = []

    class ModernDevReg:
        def async_get_device_by_identifier(self, identifier, config_entry_id):
            calls.append((identifier, config_entry_id))
            return types.SimpleNamespace(id="uuid-modern")

    monkeypatch.setattr(mod.dr, "async_get", lambda hass: ModernDevReg())
    assert _coord()._resolve_emaldo_registry_device_id() == "uuid-modern"
    assert calls == [((mod.EMALDO_DOMAIN, "dev123"), "entry456")]


def test_resolve_emaldo_registry_device_id_returns_none_when_missing(monkeypatch):
    class EmptyDevReg:
        def async_get_device(self, *, identifiers=None):
            return None

    monkeypatch.setattr(mod.dr, "async_get", lambda hass: EmptyDevReg())
    assert _coord()._resolve_emaldo_registry_device_id() is None
