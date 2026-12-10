"""
Unit Tests for Action Synchronizer and Window Tile Engine.

Audit fix P0-2/C2: the synchronizer must really mirror navigation and gestures
(covered here with fake pages), not just probe /json endpoints.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nazak.core.synchronizer import (
    SynchronizerManager,
    SynchronizerSession,
    _bezier_path,
    _jittered_point,
    sync_client_js,
    tile_windows_win32,
)


def test_synchronizer_session_init_and_state():
    session = SynchronizerSession(
        master_profile_id="master_1", worker_profile_ids=["master_1", "worker_a", "worker_b"], humanize_jitter=True
    )
    # Ensure master is filtered out from workers
    assert session.master_profile_id == "master_1"
    assert session.worker_profile_ids == ["worker_a", "worker_b"]
    assert session.humanize_jitter is True
    assert session.active is False

    d = session.to_dict()
    assert d["master_profile_id"] == "master_1"
    assert len(d["worker_profile_ids"]) == 2


def test_synchronizer_manager_lifecycle():
    mock_launcher = MagicMock()
    mock_launcher.profile_pids = {"master_1": 1001, "worker_a": 1002, "worker_b": 1003}
    mock_launcher.get_cdp_info.return_value = {"port": 9222, "ws_endpoint": "ws://..."}

    mgr = SynchronizerManager(mock_launcher)
    status = mgr.get_status()
    assert status["active"] is False

    session = mgr.start_session("master_1", ["worker_a", "worker_b"])
    assert session.active is True
    assert mgr.get_status()["active"] is True

    stopped = mgr.stop_session()
    assert stopped is not None
    assert stopped.active is False
    assert mgr.get_status()["active"] is False


def test_tile_windows_empty_handling():
    # Calling tile_windows with empty list returns False safely without crash
    res = tile_windows_win32([])
    assert res is False


# ---------------------------------------------------------------------------
# Audit C2 fixes: real mirroring (fake pages, no browser needed)
# ---------------------------------------------------------------------------


class _Wheel:
    def __init__(self) -> None:
        self.calls: list[tuple] = []


class _Keyboard:
    def __init__(self) -> None:
        self.presses: list[str] = []

    def press(self, key: str):
        self.presses.append(key)


class _FakeSyncPage:
    def __init__(self) -> None:
        self.clicks: list[tuple] = []
        self.evals: list[tuple] = []
        self.gotos: list[str] = []
        self.mouse = SimpleNamespace(click=self._click)
        self.keyboard = _Keyboard()
        self.is_closed_flag = False
        self._scroll = {"x": 0, "y": 0}

    def _click(self, x, y, button="left"):
        self.clicks.append((x, y, button))

    def evaluate(self, expr, *args):
        self.evals.append((expr, args))
        if "scrollX" in expr:
            return dict(self._scroll)
        if "scrollTo" in expr:
            import re

            m = re.findall(r"-?\d+", expr)
            if len(m) >= 2:
                self._scroll = {"x": int(m[0]), "y": int(m[1])}
        return True

    def goto(self, url, **kwargs):
        self.gotos.append(url)
        return None

    def is_closed(self) -> bool:
        return self.is_closed_flag


def test_jittered_point_bounds_and_identity():
    x, y = _jittered_point(100.0, 200.0, 0)
    assert (x, y) == (100, 200)
    for _ in range(50):
        jx, jy = _jittered_point(100.0, 200.0, 5)
        assert 95 <= jx <= 105
        assert 195 <= jy <= 205


def test_sync_client_js_has_install_guard():
    # audit R3-round2: брендовые имена убраны (страница могла определить Nazak),
    # но guard от двойной установки и нейтральное имя binding'а остались.
    # Anti-detect F-05: имя binding'а теперь рандомизировано на профиль,
    # шаблон подставляет его при установке.
    from nazak.core.cdp_injector import random_sync_binding_name

    name = random_sync_binding_name()
    client = sync_client_js(name)
    assert "__nazakSyncInstalled" not in client
    assert "__nazak" not in client
    assert name in client
    for etype in ("click", "keydown", "scroll", "input"):
        assert f"'{etype}'" in client or f'"{etype}"' in client

    # F-05: two profiles must never share the same binding name.
    names = {random_sync_binding_name() for _ in range(50)}
    assert len(names) == 50
    # Hunt A-40: the names must carry NO tool-attributable structure — a
    # greppable prefix (`__nse_ev_`) was a farm-wide constant every
    # fingerprint dictionary matches with startsWith().
    assert all(n.isalnum() and len(n) == 16 for n in names), (
        f"the binding names must be pure unstructured random (A-40): {sorted(names)[:3]}"
    )
    assert not any("__nse" in n or "nazak" in n.lower() for n in names), (
        "the binding names must not contain any brand marker (A-40)"
    )
    # ...and the rendered client contains the per-profile name, not a constant.
    specific_name = random_sync_binding_name()
    specific = sync_client_js(specific_name)
    assert specific_name in specific
    # A-45: the fixed window.__nse_c property was a farm-wide detector.
    assert "__nse_c" not in client
    assert "Object.defineProperty(window," not in client
    assert "Object.defineProperty(binding, key" in client


def test_sync_client_supports_digit_leading_binding_names():
    """Runtime.addBinding accepts any string; a digit-leading random name is
    not a valid JS identifier after ``window.`` (A-47 live SyntaxError)."""
    import json
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    client = sync_client_js("7vjpvfk15xvtuppz", "guard")
    assert 'window["7vjpvfk15xvtuppz"]' in client
    node = shutil.which("node")
    if node:
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "client.js"
            script.write_text(client, encoding="utf-8")
            result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
            assert result.returncode == 0, result.stderr


def test_submit_event_routing():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    assert mgr.submit_event("master_1", {"type": "click"}) is False  # no session
    mgr.start_session("master_1", ["worker_a"])
    try:
        assert mgr.submit_event("master_1", {"type": "click", "x": 10, "y": 20}) is True
        assert mgr.submit_event("worker_a", {"type": "click"}) is False  # only master writes
        assert mgr.submit_event("master_1", {"nope": 1}) is False
    finally:
        mgr.stop_session()


def test_click_dispatch_applies_coordinate_jitter():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["worker_a"], humanize_jitter=True, coordinate_jitter_px=3)
    page = _FakeSyncPage()
    try:
        ok = mgr._dispatch_event(page, mgr.current_session, {"type": "click", "x": 100, "y": 200})
        assert ok is True
        assert len(page.clicks) == 1
        x, y, btn = page.clicks[0]
        assert 97 <= x <= 103 and 197 <= y <= 203
        assert btn == "left"
    finally:
        mgr.stop_session()


def test_click_dispatch_without_humanization_is_exact():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["worker_a"], humanize_jitter=False)
    page = _FakeSyncPage()
    try:
        assert mgr._dispatch_event(page, mgr.current_session, {"type": "click", "x": 100, "y": 200}) is True
        assert page.clicks[0] == (100, 200, "left")
    finally:
        mgr.stop_session()


def test_scroll_dispatch_executes_scrollto():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["worker_a"], humanize_jitter=False)
    page = _FakeSyncPage()
    try:
        ok = mgr._dispatch_event(page, mgr.current_session, {"type": "scroll", "x": 0, "y": 500})
        assert ok is True
        assert page._scroll == {"x": 0, "y": 500}
    finally:
        mgr.stop_session()


def test_keydown_dispatch_presses_single_chars():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["worker_a"])
    page = _FakeSyncPage()
    try:
        assert mgr._dispatch_event(page, mgr.current_session, {"type": "keydown", "key": "a"}) is True
        assert page.keyboard.presses == ["a"]
        assert mgr._dispatch_event(page, mgr.current_session, {"type": "keydown", "key": "F13"}) is False
    finally:
        mgr.stop_session()


def test_mirror_one_replicates_event_to_all_workers():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["wa", "wb"], humanize_jitter=False)
    try:
        # S-01: the worker page cache is SESSION-scoped now.
        pages = {wid: {"page": _FakeSyncPage(), "total": 0, "browser": None} for wid in ("wa", "wb")}
        mgr.current_session.worker_pages = pages
        item = {"profile_id": "master_1", "event": {"type": "click", "x": 50, "y": 60}, "ts": 0.0}
        mgr._mirror_one(None, mgr.current_session, item)
        assert mgr.current_session.worker_pages["wa"]["page"].clicks == [(50, 60, "left")]
        assert mgr.current_session.worker_pages["wb"]["page"].clicks == [(50, 60, "left")]
        assert mgr.current_session.total_replicated_events == 1
    finally:
        mgr.stop_session()


def test_a59_bezier_path_lands_exactly_and_scales_with_distance():
    """A-59: replicated clicks used five fixed linear steps from (0,0).
    The path must start from the given cursor position, curve, scale its
    step count with distance, and land EXACTLY on the target."""
    path = _bezier_path((0.0, 0.0), (400.0, 300.0), humanize=True)
    assert path[-1] == (400, 300), "the final point must be the exact target"
    assert 6 <= len(path) <= 28
    assert path[0] != (0, 0) or len(path) == 1, "the walk must actually travel"
    # monotonic progress along the dominant axis (curved, not teleporting)
    xs = [p[0] for p in path]
    assert xs[-1] > xs[0]
    # short hop: few points, still exact
    short = _bezier_path((100.0, 100.0), (104.0, 102.0), humanize=True)
    assert short[-1] == (104, 102)
    # zero distance: single exact point
    assert _bezier_path((5.0, 5.0), (5.0, 5.0), humanize=True) == [(5, 5)]
    # deterministic mode: fixed 5-step linear walk, exact landing
    lin = _bezier_path((0.0, 0.0), (100.0, 50.0), humanize=False)
    assert len(lin) == 5 and lin[-1] == (100, 50)


def test_a67_bezier_intermediate_points_are_fractional():
    """A-67 (AgentCake whole-pixel rule): at DPR>=2 real pointer positions
    are fractional; an all-integer trajectory is itself a scored signal.
    Intermediate Bezier points must stay fractional; only the landing
    point is exact."""
    fractional = 0
    total = 0
    for _ in range(30):
        path = _bezier_path((10.0, 10.0), (500.0, 380.0), humanize=True)
        for x, y in path[:-1]:
            total += 1
            if x != int(x) or y != int(y):
                fractional += 1
    assert total > 0 and fractional / total > 0.8, (
        f"intermediate points must be mostly fractional (got {fractional}/{total})"
    )


def test_a65_input_branch_uses_trusted_keyboard_and_gate():
    """A-65: the synchronizer 'input' branch bypassed the A-60 gate and set
    el.value directly (untrusted, no InputEvent). It must go through the
    visibility gate and page.keyboard.type."""
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    session = SynchronizerSession("master_1", ["wa"], humanize_jitter=False, delay_range_ms=(0, 0))

    class _InputPage:
        def __init__(self, visible=True):
            self.typed = []
            self.visible = visible
            self.keyboard = SimpleNamespace(type=lambda text, delay=0: self.typed.append(text))

        def evaluate(self, expr):
            return {"v": "visible" if self.visible else "hidden", "f": self.visible}

    page = _InputPage(visible=True)
    assert mgr._dispatch_event(page, session, {"type": "input", "value": "hello"}) is True
    assert page.typed == ["hello"]

    hidden = _InputPage(visible=False)
    before = session.dropped_events
    assert mgr._dispatch_event(hidden, session, {"type": "input", "value": "x"}) is False
    assert hidden.typed == []
    assert session.dropped_events == before + 1


def test_a60_dispatch_skips_hidden_document():
    """A-60: trusted input into a hidden document is a hard signal. A page
    reporting visibilityState 'hidden' must receive NO click and the drop
    must be counted."""
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    session = SynchronizerSession("master_1", ["wa"], humanize_jitter=False, delay_range_ms=(0, 0))

    class _HiddenPage:
        def __init__(self):
            self.clicks = []
            self.mouse = SimpleNamespace(
                move=lambda *a, **k: None,
                click=lambda x, y, button=None: self.clicks.append((x, y, button)),
            )

        def evaluate(self, expr):
            return {"v": "hidden", "f": False}

    page = _HiddenPage()
    before = session.dropped_events
    ok = mgr._dispatch_event(page, session, {"type": "click", "x": 10, "y": 10})
    assert ok is False
    assert page.clicks == []
    assert session.dropped_events == before + 1


def test_navigate_worker_calls_goto_and_reports():
    launcher = MagicMock()
    mgr = SynchronizerManager(launcher)
    mgr.start_session("master_1", ["wa"], humanize_jitter=False)
    try:
        info = {"page": _FakeSyncPage(), "total": 0, "browser": None}
        ok = mgr._navigate_worker_sync(info, "wa", mgr.current_session, "https://example.com")
        assert ok is True
        assert info["page"].gotos == ["https://example.com"]
        assert mgr._navigate_worker_sync(None, "wa", mgr.current_session, "https://example.com") is False
    finally:
        mgr.stop_session()
