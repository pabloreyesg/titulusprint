"""QA (5ª ronda): renombrado TitulusPrint, i18n, perfiles experimentales y regresión TSPL."""
from __future__ import annotations

import ast
import json
import os
import string
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from app import i18n
from app.backend.api import ConnState, PrintOptions
from app.backend.protocols.registry import PROFILES, detect_profile, validate_settings
from app.backend.service import PrinterError, PrinterService
from app.backend.transports.mock import MockTransport, mock_device
from app.locales.es import MESSAGES
from app.model.label import LabelDocument, QRElement, TextElement, BarcodeElement

from .conftest import connect_mock, wait_until

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"


def ph(s: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(s) if f is not None}


# ========================================================================= i18n
UI_TEXT_CALLS = {"tr", "_act", "AddElementsCommand", "RemoveElementsCommand", "ReorderCommand",
                 "ChangeElementsCommand", "ChangeLabelCommand"}


def _translatable_literals() -> list[tuple[str, int, str]]:
    out = []
    for p in APP.rglob("*.py"):
        if "locales" in p.parts:
            continue
        tree = ast.parse(p.read_text("utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if name not in UI_TEXT_CALLS:
                continue
            args = list(node.args)
            if name == "tr":
                cand = args[:1]
            elif name == "_act":
                cand = args[:1] + [k.value for k in node.keywords if k.arg == "tip"]
            else:   # comandos: el texto es el 3er argumento posicional o text=
                cand = args[2:3] + [k.value for k in node.keywords if k.arg == "text"]
            for a in cand:
                if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value:
                    out.append((str(p.relative_to(ROOT)), node.lineno, a.value))
            # textos por defecto de los comandos
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name.endswith("Command"):
                for fn in node.body:
                    if isinstance(fn, ast.FunctionDef) and fn.name == "__init__":
                        for d in fn.args.defaults:
                            if isinstance(d, ast.Constant) and isinstance(d.value, str) and d.value:
                                out.append((str(p.relative_to(ROOT)), fn.lineno, d.value))
    return out


def test_every_tr_literal_has_spanish_translation() -> None:
    lits = _translatable_literals()
    assert len(lits) > 300
    same_in_all_languages = {"QR"}
    missing = [x for x in lits if x[2] not in MESSAGES and x[2] not in same_in_all_languages]
    assert not missing, missing[:20]


def test_placeholders_identical_in_translations() -> None:
    bad = [(k, v) for k, v in MESSAGES.items() if ph(k) != ph(v)]
    assert not bad, bad[:10]
    bad_lits = [x for x in _translatable_literals() if x[2] in MESSAGES and ph(x[2]) != ph(MESSAGES[x[2]])]
    assert not bad_lits


def test_indirect_ui_strings_translated(qapp) -> None:  # noqa: ANN001
    try:                                  # linux_lp importa fcntl: no existe en Windows
        import app.backend.transports.linux_lp as ll
        udev_hint = [ll.UDEV_HINT]
    except ImportError:
        udev_hint = []
    import app.backend.transports.win_spooler as ws
    import app.backend.transports.mock as mk
    import app.ui.batch as b
    import app.ui.batch_dialog as bd
    import app.ui.connect_dialog as cd
    import app.ui.conn_status as cs
    import app.ui.document as doc
    import app.ui.fake_backend as fb
    import app.ui.label_panel as lp
    import app.ui.main_window as mw
    import app.ui.properties_panel as pp
    import app.version as v
    consts = [mw.FILE_FILTER, pp.IMAGE_FILTER, v.APP_TAGLINE, bd.UNASSIGNED, lp.CUSTOM,
              fb.CANCELLED_MESSAGE, *udev_hint, ws.UNVERIFIED_SUFFIX, mk.SIMULATED_NAME,
              "out of paper", "cover open", "overheated"]
    consts += [x for x in doc.ELEMENT_NAMES.values() if x != "QR"]
    consts += list(doc.SHAPE_NAMES.values()) + list(cd.TRANSPORT_NAMES.values())
    consts += list(cs.TRANSPORT_LABEL.values()) + list(b.DELIMITERS.values()) + [n for n, _ in cd.TABS]
    consts += [p.description for p in PROFILES.values()]
    missing = [c for c in consts if c not in MESSAGES and c not in ("USB", "Bluetooth")]
    assert not missing, missing


def test_preset_names_translate(qapp) -> None:  # noqa: ANN001
    from app.ui.label_panel import preset_label
    i18n.set_language("es")
    assert preset_label("Continuo 15 mm") == "Continuo 15 mm"
    assert preset_label("4 × 6 in (shipping)") == "4 × 6 in (envíos)"
    i18n.set_language("en")
    assert preset_label("Continuo 15 mm") == "Continuous 15 mm"


def test_tr_fallback_and_formatting() -> None:
    assert i18n.tr("Connected to {name}", name="X") == "Connected to X"
    i18n.set_language("es")
    assert i18n.tr("Connected to {name}", name="X") == "Conectado a X"
    assert i18n.tr("this string does not exist {a}", a=1) == "this string does not exist 1"
    assert i18n.set_language("fr") == "en" and i18n.set_language("es_ES") == "es"
    assert i18n.set_language(None) == "en"


def test_language_resolution(tmp_path, monkeypatch, qapp) -> None:  # noqa: ANN001
    from PySide6.QtCore import QSettings
    import app.main as m
    s = QSettings(str(tmp_path / "l.ini"), QSettings.Format.IniFormat)
    assert m.resolve_language(s) == "en"                          # por defecto inglés
    s.setValue("ui/language", "es")
    assert m.resolve_language(s) == "es"                          # preferencia guardada
    monkeypatch.setenv("TITULUSPRINT_LANG", "en")
    assert m.resolve_language(s) == "en"                          # la variable gana
    monkeypatch.setenv("TITULUSPRINT_LANG", "xx")
    assert m.resolve_language(s) == "en"


def test_backend_messages_spanish(svc) -> None:  # noqa: ANN001
    i18n.set_language("es")
    msgs: list[str] = []
    svc.on_status(lambda st: msgs.append(st.message))
    dev = mock_device()
    assert dev.name == "Impresora simulada"
    svc.connect(dev).result(5)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    svc._transport.status_reply = b"\x01"
    with pytest.raises(PrinterError, match="No se puede imprimir: Tapa abierta"):
        svc.print_label(LabelDocument(), PrintOptions()).result(10)
    svc.disconnect().result(5)
    j = " | ".join(msgs)
    for frag in ("Conectando a Impresora simulada", "Conectado a Impresora simulada",
                 "Impresión enviada", "Desconectado"):
        assert frag in j, j


def test_backend_messages_english_default(svc) -> None:  # noqa: ANN001
    assert i18n.language() == "en"
    assert svc.status().message == "Not connected"
    svc.connect(mock_device()).result(5)
    assert svc.status().message.startswith("Connected to Simulated printer (jobs saved in ")
    with pytest.raises(ValueError, match="Unknown profile: nope"):
        svc.set_profile("nope")


def test_spanish_ui_in_process(qapp, real_bridge, settings, dialogs, no_exec) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QComboBox, QLabel
    from .conftest import _make_window, _teardown_window
    i18n.set_language("es")
    w = _make_window(real_bridge, settings)
    try:
        qapp.processEvents()
        assert w.findChild(QLabel, "connLabel").text() == "● Sin conectar"
        assert w.findChild(QLabel, "propTitle").text() == "Sin selección"
        oc = w.findChild(QComboBox, "orientationCombo")
        assert [oc.itemText(i) for i in range(oc.count())] == ["Horizontal", "Vertical"]
        menus = [a.text().replace("&", "") for a in w.menuBar().actions()]
        assert "Archivo" in menus and "Ayuda" in menus
        assert w.findChild(QAction, "actConnect").iconText().startswith("Conectar")
        t = w.add_text()
        assert t.text == "Texto"
    finally:
        _teardown_window(w, qapp)


def test_english_ui_default(window) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QComboBox, QLabel
    assert window.findChild(QLabel, "connLabel").text() == "● Not connected"
    assert window.findChild(QLabel, "propTitle").text() == "No selection"
    oc = window.findChild(QComboBox, "orientationCombo")
    assert [oc.itemText(i) for i in range(oc.count())] == ["Landscape", "Portrait"]
    t = window.add_text()
    assert window.findChild(__import__("PySide6.QtWidgets", fromlist=["QListWidget"]).QListWidget,
                            "layersList").item(0).text() == "Text: Text"
    window.add_shape()
    assert window.undo.undoText()          # texto del comando
    assert "TitulusPrint" in window.windowTitle()


def test_language_menu_saves_and_warns_restart(window, dialogs, settings) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QMenu
    assert window.findChild(QMenu, "languageMenu") is not None
    en, es = window.findChild(QAction, "actLangEn"), window.findChild(QAction, "actLangEs")
    assert en.isChecked() and not es.isChecked()
    es.trigger()
    assert settings.value("ui/language") == "es"
    assert any(k == "information" and "Reinicia" in m for k, m in dialogs["log"])
    assert i18n.language() == "en"                         # se aplica al reiniciar
    assert es.isChecked()


def test_about_dialog(window, dialogs) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from app.version import __version__
    window.findChild(QAction, "actAbout").trigger()
    about = [m for k, m in dialogs["log"] if k == "about"]
    assert about and "TitulusPrint" in about[0] and __version__ in about[0]


def test_version_identity() -> None:
    from app.version import APP_NAME, __version__
    assert APP_NAME == "TitulusPrint" and __version__ == "0.1.0b1"


def test_spanish_subprocess_app_main(tmp_path, qa_config) -> None:  # noqa: ANN001
    doc = tmp_path / "es.titulus"
    LabelDocument(elements=[QRElement()]).save(doc)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "TITULUSPRINT_CONFIG": str(qa_config),
           "TITULUSPRINT_LANG": "es", "QA_SETTINGS_DIR": str(tmp_path / "qs"),
           "QA_OUT": str(tmp_path / "o.json"), "PYTHONPATH": str(ROOT)}
    env.pop("PRINTLABEL_CONFIG", None)
    r = subprocess.run([sys.executable, str(Path(__file__).with_name("_run_main.py")), str(doc)],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    out = json.loads((tmp_path / "o.json").read_text("utf-8"))
    assert out["conn"] == "● Sin conectar" and out["elements"] == 1
    assert "Archivo" in [m.replace("&", "") for m in out["menus"]]
    assert out["status"] == "Sin conectar"


# ======================================================== renombrado / config
def test_config_env_precedence(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from app.backend.config import config_path_from_env
    monkeypatch.setenv("TITULUSPRINT_CONFIG", str(tmp_path / "a.json"))
    monkeypatch.setenv("PRINTLABEL_CONFIG", str(tmp_path / "b.json"))
    assert config_path_from_env() == tmp_path / "a.json"
    monkeypatch.delenv("TITULUSPRINT_CONFIG")
    assert config_path_from_env() == tmp_path / "b.json"        # alias


def test_legacy_config_migration(tmp_path) -> None:  # noqa: ANN001
    from app.backend.config import migrate_legacy_config
    old = tmp_path / "old" / "config.json"
    new = tmp_path / "new" / "config.json"
    old.parent.mkdir()
    old.write_text('{"profile": "pt260_escpos"}', encoding="utf-8", newline="")
    assert migrate_legacy_config(new, old) and json.loads(new.read_text("utf-8"))["profile"] == "pt260_escpos"
    new.write_text('{"profile": "pt260_tspl"}', encoding="utf-8", newline="")
    assert not migrate_legacy_config(new, old)                  # no pisa la nueva
    assert json.loads(new.read_text("utf-8"))["profile"] == "pt260_tspl"


def test_legacy_mock_dir_value_mapped(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    import app.backend.config as c
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"mock_dir": c.LEGACY_JOBS_DIR}), encoding="utf-8", newline="")
    assert c.Config(cfg).get("mock_dir") == str(c.DEFAULT_JOBS_DIR)


def test_default_paths_renamed() -> None:
    import app.backend.config as c
    import importlib
    fresh = importlib.reload(c)       # sin el monkeypatch del fixture
    try:
        assert fresh.DEFAULT_CONFIG_PATH == Path.home() / ".titulusprint" / "config.json"
        assert fresh.DEFAULT_JOBS_DIR == Path.home() / "Documents" / "TitulusPrint jobs"
        assert fresh.LEGACY_CONFIG_PATH == Path.home() / ".printlabel" / "config.json"
    finally:
        importlib.reload(c)


@pytest.mark.parametrize("var", ["TITULUSPRINT_FAKE", "PRINTLABEL_FAKE"])
def test_fake_env_aliases(monkeypatch, var) -> None:  # noqa: ANN001
    from app.ui.backend_factory import get_backend
    from app.ui.fake_backend import FakeBackend
    monkeypatch.setenv(var, "1")
    b, sim = get_backend()
    assert isinstance(b, FakeBackend) and sim


def test_save_default_titulus_and_open_plabel(window, dialogs, tmp_path) -> None:  # noqa: ANN001
    window.add_qr()
    dialogs["save"] = str(tmp_path / "nueva")
    window.save_file_as()
    assert (tmp_path / "nueva.titulus").exists()
    dialogs["save"] = str(tmp_path / "otra.plabel")             # extensión explícita respetada
    window.save_file_as()
    assert (tmp_path / "otra.plabel").exists()
    assert window.load_path(str(tmp_path / "otra.plabel"))
    assert window.load_path(str(tmp_path / "nueva.titulus"))


# Regresión de BUG-14 (corregido): se compara SOLO fileName() de los almacenes nativos.
@pytest.mark.skipif(sys.platform != "darwin", reason="rutas de plist de macOS")
def test_qsettings_migration_targets_app_store(qapp) -> None:  # noqa: ANN001
    from PySide6.QtCore import QCoreApplication, QSettings
    import app.main as m
    saved = (QCoreApplication.organizationName(), QCoreApplication.organizationDomain(),
             QCoreApplication.applicationName(), QSettings.defaultFormat())
    try:
        QSettings.setDefaultFormat(QSettings.Format.NativeFormat)     # como en producción
        QCoreApplication.setOrganizationName(m.ORG_NAME)
        QCoreApplication.setOrganizationDomain(m.ORG_DOMAIN)
        QCoreApplication.setApplicationName("TitulusPrint")
        app_store = QSettings().fileName()
        old_store = m.old_settings().fileName()
    finally:
        QCoreApplication.setOrganizationName(saved[0])
        QCoreApplication.setOrganizationDomain(saved[1])
        QCoreApplication.setApplicationName(saved[2])
        QSettings.setDefaultFormat(saved[3])
    assert app_store.endswith("com.titulusprint-app.TitulusPrint.plist")
    assert old_store.endswith("com.printlabel-local.PrintLabel.plist")   # el que usaba la app vieja


def _ini(tmp_path, name):  # noqa: ANN001, ANN202
    from PySide6.QtCore import QSettings
    return QSettings(str(tmp_path / name), QSettings.Format.IniFormat)


def test_migrate_old_settings_ini(tmp_path, qapp) -> None:  # noqa: ANN001
    import app.main as m
    old, new = _ini(tmp_path, "old.ini"), _ini(tmp_path, "new.ini")
    old.setValue("printer/last_device", '{"transport": "mock"}')
    old.setValue("print/density", 13)
    old.setValue("files/recent", ["/a.plabel"])
    old.setValue("window/geometry", b"xx")
    old.setValue("AppleLanguages", "es")              # claves globales de macOS: se ignoran
    old.setValue("NSNavPanel", "x")
    old.setValue("otro/clave", "x")                   # fuera de los prefijos de la app
    new.setValue("print/density", 5)                  # ya existe: no se pisa
    assert m.migrate_old_settings(new, old) is True
    assert new.value("printer/last_device") == '{"transport": "mock"}'
    assert int(new.value("print/density")) == 5
    assert new.value("files/recent") in (["/a.plabel"], "/a.plabel")
    for k in ("AppleLanguages", "NSNavPanel", "otro/clave"):
        assert not new.contains(k)
    assert new.value("meta/migrated_from_printlabel", False, type=bool)
    old.setValue("ui/language", "es")
    assert m.migrate_old_settings(new, old) is False  # no re-migra
    assert not new.contains("ui/language")


def test_migrate_old_settings_empty_old(tmp_path, qapp) -> None:  # noqa: ANN001
    import app.main as m
    new = _ini(tmp_path, "n.ini")
    assert m.migrate_old_settings(new, _ini(tmp_path, "o.ini")) is False
    assert new.value("meta/migrated_from_printlabel", False, type=bool)


# ===================================================== perfiles experimentales
@pytest.mark.parametrize("info,exp", [
    ({"MODEL": "PT260", "COMMAND SET": "TSC/ESC/POS"}, "pt260_tspl"),
    ({"MDL": "PT-260"}, "pt260_tspl"),
    ({"MODEL": "XP-420B", "COMMAND SET": "TSPL"}, "generic_tspl"),
    ({"MODEL": "TDP-225", "CMD": "TSC"}, "generic_tspl"),
    ({"MODEL": "POS-58", "COMMAND SET": "ESC/POS"}, "generic_escpos"),
    ({"MODEL": "Desconocida"}, None), ({}, None),
])
def test_detect_profile(info, exp) -> None:  # noqa: ANN001
    assert detect_profile(info) == exp


def test_profiles_verified_flags(svc) -> None:  # noqa: ANN001
    by = {p.name: p for p in svc.list_profiles()}
    assert by["pt260_tspl"].verified
    assert not by["generic_tspl"].verified and not by["generic_escpos"].verified
    s = svc.get_profile_settings("pt260_tspl")
    assert s["verified"] and not s["editable"] and s["dpi"] == 203


def _with_device_id(monkeypatch, info) -> None:  # noqa: ANN001
    monkeypatch.setattr(MockTransport, "device_id", lambda self: dict(info), raising=False)


def test_auto_profile_on_connect(svc, monkeypatch, qa_config) -> None:  # noqa: ANN001
    _with_device_id(monkeypatch, {"MODEL": "XP-420B", "COMMAND SET": "TSPL"})
    connect_mock(svc)
    assert svc.detected_profile() == "generic_tspl"
    assert svc.get_profile().name == "generic_tspl"
    assert "experimental" in svc.status().message.lower()
    # la autodetección es solo en memoria: no se guarda como elección del usuario
    cfg = json.loads(qa_config.read_text("utf-8"))
    assert cfg.get("profile", "pt260_tspl") == "pt260_tspl"
    assert not (cfg.get("device_profiles") or {})


def test_auto_profile_disabled(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"auto_profile": False, "mock_dir": str(tmp_path / "j")}), encoding="utf-8", newline="")
    _with_device_id(monkeypatch, {"MODEL": "XP-420B", "COMMAND SET": "TSPL"})
    s = PrinterService(config_path=cfg)
    try:
        connect_mock(s)
        assert s.detected_profile() == "generic_tspl"
        assert s.get_profile().name == "pt260_tspl"
    finally:
        s.shutdown()


def test_no_device_id_keeps_profile(svc) -> None:  # noqa: ANN001
    svc.set_profile("generic_escpos")
    connect_mock(svc)
    assert svc.detected_profile() is None and svc.get_profile().name == "generic_escpos"


def test_transport_device_id_default_empty() -> None:
    from app.backend.transports.base import Transport
    assert Transport.device_id(MockTransport()) == {}


# ---------------------------------------------------------------- ajustes
@pytest.mark.parametrize("vals", [
    {"dpi": 200}, {"dpi": True}, {"printhead_width_mm": 9.9}, {"printhead_width_mm": 120.1},
    {"x_offset_mm": -20.1}, {"y_offset_mm": 20.5}, {"gap_mm": -0.1}, {"gap_mm": 21},
    {"density": 16}, {"density": 7.5}, {"density": -1}, {"speed": 0}, {"speed": 7}, {"speed": 2.5},
    {"direction": 2}, {"direction": True}, {"mirror": 1}, {"mirror": "yes"}, {"foo": 1},
    {"printhead_width_mm": "abc"},
])
def test_settings_validation_rejects(svc, vals) -> None:  # noqa: ANN001
    with pytest.raises(ValueError):
        svc.set_profile_settings("generic_tspl", vals)


@pytest.mark.parametrize("vals", [
    {"dpi": 203}, {"dpi": 300}, {"printhead_width_mm": 10}, {"printhead_width_mm": 120},
    {"x_offset_mm": -20}, {"y_offset_mm": 20}, {"gap_mm": 0}, {"gap_mm": 20}, {"density": 0},
    {"density": 15}, {"speed": None}, {"speed": 1}, {"speed": 6}, {"direction": 0},
    {"mirror": True},
])
def test_settings_validation_accepts(svc, vals) -> None:  # noqa: ANN001
    svc.set_profile_settings("generic_tspl", vals)
    k, v = next(iter(vals.items()))
    assert svc.get_profile_settings("generic_tspl")[k] == v


def test_pt260_and_unknown_not_editable(svc) -> None:  # noqa: ANN001
    with pytest.raises(ValueError):
        svc.set_profile_settings("pt260_tspl", {"density": 3})
    with pytest.raises(ValueError):
        svc.set_profile_settings("nope", {"density": 3})
    with pytest.raises(ValueError):
        svc.reset_profile_settings("pt260_tspl")
    with pytest.raises(ValueError):
        svc.get_profile_settings("nope")


def test_settings_persist_and_reset(svc, qa_config) -> None:  # noqa: ANN001
    svc.set_profile_settings("generic_tspl", {"dpi": 300, "printhead_width_mm": 48})
    s2 = PrinterService()
    try:
        assert s2.get_profile_settings("generic_tspl")["dpi"] == 300
    finally:
        s2.shutdown()
    svc.reset_profile_settings("generic_tspl")
    s = svc.get_profile_settings("generic_tspl")
    assert s["dpi"] == 203 and s["printhead_width_mm"] == 104.0


def test_invalid_saved_settings_ignored(tmp_path) -> None:  # noqa: ANN001
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"profile": "generic_tspl", "mock_dir": str(tmp_path / "j"),
                               "profile_settings": {"generic_tspl": {"dpi": 999}}}), encoding="utf-8", newline="")
    s = PrinterService(config_path=cfg)
    try:
        assert s.get_profile().dpi == 203
    finally:
        s.shutdown()


# ------------------------------------------------------------------ TSPL
def _bin(jobs_dir: Path) -> bytes:
    bins = sorted(jobs_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime_ns)
    return bins[-1].read_bytes()


def _bitmap_hdr(data: bytes) -> tuple[int, int, int, int]:
    import re
    m = re.search(rb"BITMAP (\d+),(\d+),(\d+),(\d+),0,", data)
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def demo() -> LabelDocument:
    return LabelDocument(name="demo", elements=[
        TextElement(text="App PrintLabel", font_size_pt=14, bold=True, width_mm=30, height_mm=8),
        QRElement(x_mm=34, y_mm=1, size_mm=14), BarcodeElement(y_mm=18, width_mm=30, height_mm=10)])


@pytest.mark.parametrize("copies,density", [(1, 8), (3, 0), (2, 15)])
def test_CRITICAL_pt260_bytes_identical_to_verified(svc, jobs_dir, copies, density) -> None:  # noqa: ANN001, N802
    doc = demo()
    connect_mock(svc)
    assert svc.get_profile().name == "pt260_tspl"
    svc.print_label(doc, PrintOptions(copies=copies, density=density)).result(10)
    expected = (b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n"
                + f"DENSITY {density}\r\n".encode() + b"CLS\r\nBITMAP 0,0,50,240,0,"
                + svc.render(doc).tobytes() + b"\r\n" + f"PRINT 1,{copies}\r\n".encode())
    assert _bin(jobs_dir) == expected
    png = next(jobs_dir.glob("*.png"))
    assert Image.open(png).convert("1").tobytes() == svc.render(doc).tobytes()


def test_pt260_after_auto_detect_still_identical(svc, jobs_dir, monkeypatch) -> None:  # noqa: ANN001
    _with_device_id(monkeypatch, {"MODEL": "PT260", "COMMAND SET": "TSC/ESC/POS"})
    svc.set_profile("generic_tspl")
    connect_mock(svc)
    assert svc.get_profile().name == "pt260_tspl"
    doc = demo()
    svc.print_label(doc, PrintOptions()).result(10)
    assert _bin(jobs_dir).startswith(b"SIZE 50 mm,30 mm\r\nGAP 3 mm,0 mm\r\nDIRECTION 1,0\r\n"
                                     b"DENSITY 8\r\nCLS\r\nBITMAP 0,0,50,240,0,")
    assert b"SPEED" not in _bin(jobs_dir)


def test_pt260_wider_label_warns_never_crops(svc, jobs_dir) -> None:  # noqa: ANN001
    connect_mock(svc)
    doc = LabelDocument(width_mm=60, height_mm=40, elements=[QRElement(x_mm=45)])
    svc.print_label(doc, PrintOptions()).result(10)
    data = _bin(jobs_dir)
    assert data.startswith(b"SIZE 60 mm,40 mm\r\n")
    assert _bitmap_hdr(data) == (0, 0, 60, 320)
    i = data.index(b"BITMAP 0,0,60,320,0,") + len(b"BITMAP 0,0,60,320,0,")
    assert data[i:i + 60 * 320] == svc.render(doc).tobytes()
    assert "50 mm" in svc.status().message and "60 mm" in svc.status().message


def test_generic_tspl_300dpi(svc, jobs_dir) -> None:  # noqa: ANN001
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"dpi": 300})
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    data = _bin(jobs_dir)
    assert data.startswith(b"SIZE 50 mm,30 mm\r\n")
    assert _bitmap_hdr(data) == (0, 0, 74, 354)      # ceil(590.6)=591->592 px, round(354.3)


def test_generic_tspl_crop_to_head(svc, jobs_dir) -> None:  # noqa: ANN001
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"printhead_width_mm": 48})
    connect_mock(svc)
    doc = LabelDocument(elements=[QRElement(x_mm=0, size_mm=10)])
    svc.print_label(doc, PrintOptions()).result(10)
    data = _bin(jobs_dir)
    assert _bitmap_hdr(data) == (0, 0, 47, 240)      # floor(383.6)=383 -> 376 px
    assert data.startswith(b"SIZE 50 mm,30 mm\r\n")
    assert "crop" in svc.status().message.lower()


@pytest.mark.parametrize("xo,yo,hdr", [(2, 0, (16, 0, 50, 240)), (0, 1.5, (0, 12, 50, 240)),
                                       (-1, 0, (0, 0, 49, 240)), (0, -1, (0, 0, 50, 232))])
def test_generic_tspl_offsets(svc, jobs_dir, xo, yo, hdr) -> None:  # noqa: ANN001
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"x_offset_mm": xo, "y_offset_mm": yo})
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    assert _bitmap_hdr(_bin(jobs_dir)) == hdr


def test_generic_tspl_negative_offset_shifts_content(svc, jobs_dir) -> None:  # noqa: ANN001
    from app.model.label import ShapeElement
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"x_offset_mm": -1})
    connect_mock(svc)
    doc = LabelDocument(elements=[ShapeElement(filled=True, x_mm=2, y_mm=0, width_mm=1, height_mm=1)])
    svc.print_label(doc, PrintOptions()).result(10)
    data = _bin(jobs_dir)
    i = data.index(b"BITMAP 0,0,49,240,0,") + len(b"BITMAP 0,0,49,240,0,")
    row0 = data[i:i + 49]
    assert row0[1] == 0x00 and row0[2] == 0xFF       # el cuadrado (x=16..23) ahora en x=8..15


def test_generic_tspl_speed_direction_mirror(svc, jobs_dir) -> None:  # noqa: ANN001
    svc.set_profile("generic_tspl")
    svc.set_profile_settings("generic_tspl", {"speed": 3, "direction": 0, "mirror": True})
    connect_mock(svc)
    svc.print_label(LabelDocument(), PrintOptions()).result(10)
    d = _bin(jobs_dir)
    assert b"SPEED 3\r\n" in d and b"DIRECTION 0,1\r\n" in d
    svc.print_label(LabelDocument(), PrintOptions(speed=5)).result(10)
    assert b"SPEED 5\r\n" in _bin(jobs_dir)


def test_calibrate(svc, monkeypatch) -> None:  # noqa: ANN001
    with pytest.raises(PrinterError, match="No printer connected"):
        svc.calibrate().result(5)
    connect_mock(svc)
    t = svc._transport
    with pytest.raises(PrinterError):
        svc.calibrate().result(5)                    # PT-260 sin force
    assert b"GAPDETECT" not in bytes(t.loose_bytes)
    svc.calibrate(force=True).result(5)
    assert bytes(t.loose_bytes).count(b"GAPDETECT\r\n") == 1
    svc.set_profile("generic_tspl")
    svc.calibrate().result(5)
    assert bytes(t.loose_bytes).count(b"GAPDETECT\r\n") == 2
    svc.set_profile("generic_escpos")
    with pytest.raises(PrinterError, match="TSPL"):
        svc.calibrate().result(5)


# ======================================================== UI ajustes impresora
def _open_settings(window, no_exec):  # noqa: ANN001, ANN202
    from PySide6.QtGui import QAction
    window.findChild(QAction, "actPrinterSettings").trigger()
    return [d for d in no_exec if d.objectName() == "printerSettingsDialog"][-1]


def test_printer_settings_dialog_flow(window, no_exec, svc, jobs_dir, dialogs) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLabel, QPushButton, QSpinBox
    dlg = _open_settings(window, no_exec)
    pc = dlg.findChild(QComboBox, "settingsProfileCombo")
    badge = dlg.findChild(QLabel, "profileBadge")
    assert pc.currentData() == "pt260_tspl" and badge.property("verified") is True
    for n, cls in [("dpiCombo", QComboBox), ("headWidthSpin", QDoubleSpinBox),
                   ("offsetXSpin", QDoubleSpinBox), ("offsetYSpin", QDoubleSpinBox),
                   ("defaultGapSpin", QDoubleSpinBox), ("defaultDensitySpin", QSpinBox),
                   ("speedCombo", QComboBox), ("directionCombo", QComboBox), ("mirrorCheck", QCheckBox)]:
        w = dlg.findChild(cls, n)
        assert w is not None and not w.isEnabled(), n
    assert dlg.findChild(QLabel, "detectedProfileLabel") is not None
    assert not dlg.findChild(QPushButton, "btnTestLabel").isEnabled()     # sin conexión
    pc.setCurrentIndex(pc.findData("generic_tspl"))
    assert badge.property("verified") is False
    dpi = dlg.findChild(QComboBox, "dpiCombo")
    assert dpi.isEnabled()
    dpi.setCurrentIndex(dpi.findData(300))
    dlg.findChild(QDoubleSpinBox, "headWidthSpin").setValue(48)
    dlg.findChild(QDoubleSpinBox, "offsetXSpin").setValue(1.0)
    dlg.findChild(QPushButton, "btnSaveSettings").click()
    assert svc.get_profile().name == "generic_tspl"
    s = svc.get_profile_settings("generic_tspl")
    assert (s["dpi"], s["printhead_width_mm"], s["x_offset_mm"]) == (300, 48.0, 1.0)
    assert window.scene.head_width_mm == pytest.approx(48.0)
    assert window.scene.exceeds_head()                                     # 50 mm > 48 mm
    dlg.findChild(QPushButton, "btnRestoreDefaults").click()
    assert svc.get_profile_settings("generic_tspl")["dpi"] == 203
    assert dpi.currentData() == 203
    connect_mock(svc)
    wait_until(lambda: dlg.findChild(QPushButton, "btnTestLabel").isEnabled())
    dlg.findChild(QPushButton, "btnTestLabel").click()
    wait_until(lambda: any(jobs_dir.glob("*.bin")), 10)
    wait_until(lambda: window.findChild(QLabel, "experimentalNotice").isVisible(), 3)


def test_detect_gap_requires_confirmation(window, no_exec, svc) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QPushButton
    svc.set_profile("generic_tspl")
    connect_mock(svc)
    dlg = _open_settings(window, no_exec)
    t = svc._transport
    wait_until(lambda: dlg.findChild(QPushButton, "btnDetectGap").isEnabled())
    dlg._confirm = lambda *_a: False
    dlg.findChild(QPushButton, "btnDetectGap").click()
    wait_until(lambda: True, 0.2)
    assert b"GAPDETECT" not in bytes(t.loose_bytes)
    dlg._confirm = lambda *_a: True
    dlg.findChild(QPushButton, "btnDetectGap").click()
    wait_until(lambda: b"GAPDETECT\r\n" in bytes(t.loose_bytes), 3)


def test_detect_gap_pt260_refused(window, no_exec, svc, dialogs) -> None:  # noqa: ANN001
    from PySide6.QtWidgets import QPushButton
    connect_mock(svc)
    dlg = _open_settings(window, no_exec)
    t = svc._transport
    dlg._confirm = lambda *_a: True
    wait_until(lambda: dlg.findChild(QPushButton, "btnDetectGap").isEnabled())
    dlg.findChild(QPushButton, "btnDetectGap").click()
    wait_until(lambda: any(k == "warning" for k, _ in dialogs["log"]), 3)
    assert b"GAPDETECT" not in bytes(t.loose_bytes)


def test_experimental_notice_and_connect_text(window, svc, monkeypatch) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QLabel
    connect_mock(svc)
    wait_until(lambda: window.findChild(QLabel, "connLabel").property("connState") == "connected")
    assert not window.findChild(QLabel, "experimentalNotice").isVisible()
    assert window.findChild(QAction, "actConnect").iconText() == "Simulated"
    svc.disconnect().result(5)
    _with_device_id(monkeypatch, {"MODEL": "XP-420B", "COMMAND SET": "TSPL"})
    connect_mock(svc)
    wait_until(lambda: window.findChild(QLabel, "experimentalNotice").isVisible(), 3)
    assert window.findChild(QAction, "actConnect").iconText() == "Simulated (exp.)"
    assert window.findChild(QLabel, "connLabel").text() == "● Connected: Simulated printer"


def test_print_dialog_head_warning(window, no_exec, svc) -> None:  # noqa: ANN001
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QDoubleSpinBox, QLabel
    window.findChild(QDoubleSpinBox, "labelWidthSpin").setValue(60)
    window.findChild(QAction, "actPrint").trigger()
    pd = [d for d in no_exec if d.objectName() == "printDialog"][-1]
    w = pd.findChild(QLabel, "printHeadWarning")
    assert w.isVisibleTo(pd) and "60" in w.text() and "50" in w.text()
    assert window.scene.exceeds_head()
    window.findChild(QDoubleSpinBox, "labelWidthSpin").setValue(50)
    assert not window.scene.exceeds_head()


# Regresión de BUG-15 (corregido)
def test_canvas_head_width_follows_connect_dialog_profile(window, no_exec, svc) -> None:  # noqa: ANN001
    """Cambiar el perfil desde el diálogo Conectar debe actualizar el aviso de cabezal."""
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QComboBox, QDoubleSpinBox
    window.findChild(QDoubleSpinBox, "labelWidthSpin").setValue(60)
    assert window.scene.exceeds_head()                       # pt260: 50 mm
    window.findChild(QAction, "actConnect").trigger()
    dlg = [d for d in no_exec if d.objectName() == "connectDialog"][-1]
    pc = dlg.findChild(QComboBox, "profileCombo")
    pc.setCurrentIndex(pc.findData("generic_tspl"))          # 104 mm
    wait_until(lambda: True, 0.1)
    assert svc.get_profile().name == "generic_tspl"
    assert not window.scene.exceeds_head()
