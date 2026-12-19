"""The old set builder's web routes are closed in every app (Sets ruling P3): sets are made on
the Sets page now (``test_window_sets_*``). The engine behind them still serves the command
line ``librarian setplan`` (``test_setplan_*``)."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from librarian.webapp.app import create_app
from librarian.webapp.state import AppConfig
from librarian.window.sets_routes import SETPLAN_CLOSED

from conftest import make_library, tree_digest


def _client(tmp_path: Path) -> tuple[TestClient, Path]:
    root = tmp_path / "lib"; root.mkdir(exist_ok=True)
    cfg = AppConfig(library_root=root, runs_dir=tmp_path / "runs")
    return TestClient(create_app(cfg), base_url="http://127.0.0.1"), root


def test_the_old_set_builder_is_closed_without_the_window_too(tmp_path):
    client, root = _client(tmp_path)
    make_library(root, [f"Artist{i} - Track{i}.mp3" for i in range(12)])
    before = tree_digest(root)
    for method, path, kw in (("post", "/api/setplan", {"json": {"minutes": 9}}),
                             ("get", "/api/setplan/sp-00000000", {}),
                             ("post", "/api/setplan/sp-00000000/reroll", {"json": {"from_slot": 1}}),
                             ("get", "/api/setplan/sp-00000000/export?fmt=m3u8", {})):
        r = getattr(client, method)(path, **kw)
        assert r.status_code == 410 and r.json()["detail"] == SETPLAN_CLOSED, path
    page = client.get("/setplan.html")
    assert page.status_code == 410 and 'href="/sets.html"' in page.text
    assert tree_digest(root) == before and not (tmp_path / "runs").exists()


def test_the_old_doors_still_check_host_and_origin_first(tmp_path):
    client, _root = _client(tmp_path)
    evil = client.post("/api/setplan", json={"minutes": 9}, headers={"Origin": "http://evil.example"})
    assert evil.status_code in (400, 403)
