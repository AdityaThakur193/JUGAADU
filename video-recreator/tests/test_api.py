"""Local API: queue a job, poll it, download a file; bad requests are refused."""

from __future__ import annotations

import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from tests.fixtures import Truth
from vrec.api.main import create_app

H = {"X-Vrec": "1"}  # the page sends this on every request


def test_api_job_roundtrip(tmp_path: Path, music_edit: Truth, clips_dir: Path) -> None:
    client = TestClient(create_app(tmp_path / "work"), headers=H)
    assert client.post("/jobs", json={}).status_code == 400
    assert client.post("/jobs", json={"input": str(tmp_path / "nope.mp4")}).status_code == 400
    assert client.post("/jobs", json={"url": "not a url"}).status_code == 400
    assert client.post("/jobs", json={"input": str(music_edit.path),
                                      "clips": str(tmp_path / "missing")}).status_code == 400
    assert client.get("/jobs/nothing-here").status_code == 404

    res = client.post("/jobs", json={"input": str(music_edit.path), "clips": str(clips_dir),
                                     "to": "resolve,preview", "no_speech": True})
    assert res.status_code == 202, res.text
    job_id = res.json()["job_id"]
    deadline = time.monotonic() + 600
    while True:
        body = client.get(f"/jobs/{job_id}").json()
        if body["state"] in ("done", "failed") or time.monotonic() > deadline:
            break
        time.sleep(1)
    assert body["state"] == "done", body
    assert body["stages"]["fetch"] == "done" and body["stages"]["export:fcp7xml"] == "done"
    assert {e["exporter"] for e in body["exports"]} == {"fcp7xml", "preview"}
    assert "exports/fcp7xml/timeline.xml" in body["files"]

    xml = client.get(f"/jobs/{job_id}/files/exports/fcp7xml/timeline.xml")
    assert xml.status_code == 200 and b"<xmeml" in xml.content
    assert client.get(f"/jobs/{job_id}/files/../../etc/passwd").status_code == 404
    assert client.get(f"/jobs/{job_id}/files/exports/nope.txt").status_code == 404


def test_web_page_job_list_and_desktop_helpers(tmp_path: Path, music_edit: Truth) -> None:
    from vrec.resolve.check import MENU_NAME

    # desktop helpers are off unless asked for
    plain = TestClient(create_app(tmp_path / "w0"), headers=H)
    page = plain.get("/").text
    assert "Cut my clips" in page
    for asset in re.findall(r'(?:src|href)="(web/[^"]+)"', page):
        assert plain.get("/" + asset).status_code == 200, asset
    assert plain.post("/pick", json={"kind": "folder"}).status_code == 403
    assert plain.put("/settings", json={"clips": "x"}).status_code == 403
    assert plain.post("/resolve/launch").status_code == 403
    assert plain.get("/jobs").json() == []

    scripts = tmp_path / "Utility"
    client = TestClient(create_app(tmp_path / "w", desktop=True, resolve_scripts=scripts),
                        headers=H)
    saved = client.put("/settings", json={"clips": "D:/my clips", "captions": False,
                                          "open_resolve": False}).json()
    assert saved["clips"] == "D:/my clips" and client.get("/settings").json()["captions"] is False
    res = client.post("/jobs", json={"input": str(music_edit.path), "to": "resolve",
                                     "no_speech": True})
    job_id = res.json()["job_id"]
    deadline = time.monotonic() + 600
    while (body := client.get(f"/jobs/{job_id}").json())["state"] in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(1)
    assert body["state"] == "done", body
    assert body["resolve_opened"] is False  # open_resolve is on, but tests can't start it
    # the Resolve menu script now imports this job's timeline
    lua = (scripts / MENU_NAME).read_text(encoding="utf-8")
    assert body["xml_path"] in lua and body["resolve_pointed"] is True
    assert body["resolve_script"].endswith(MENU_NAME)
    listed = client.get("/jobs").json()
    assert listed[0]["job_id"] == job_id and listed[0]["state"] == "done"
    assert listed[0]["has_resolve"] is True
    assert listed[0]["shot_seconds"] and min(listed[0]["shot_seconds"]) > 0
    (scripts / MENU_NAME).unlink()
    assert client.get(f"/jobs/{job_id}").json()["resolve_pointed"] is False
    assert client.post(f"/jobs/{job_id}/resolve").status_code == 200
    assert client.get(f"/jobs/{job_id}").json()["resolve_pointed"] is True
    assert client.post("/jobs/nope/resolve").status_code == 409


def test_forged_requests_are_refused(tmp_path: Path, monkeypatch) -> None:
    from vrec.api import main

    monkeypatch.setattr(main, "_launch_resolve_if_closed", lambda: True)
    client = TestClient(create_app(tmp_path / "w", desktop=True,
                                   resolve_scripts=tmp_path / "s"))
    # a cross-site form/fetch can't add the X-Vrec header
    assert client.post("/resolve/launch").status_code == 403
    assert client.put("/settings", json={"clips": "x"}).status_code == 403
    assert client.post("/jobs", json={"url": "https://youtu.be/x"}).status_code == 403
    # DNS rebinding: a foreign Host header is refused even for reads
    assert client.get("/jobs", headers={"host": "evil.example:8765"}).status_code == 403
    assert client.get("/jobs").status_code == 200
    assert client.get("/jobs", headers={"host": "127.0.0.1:8765"}).status_code == 200
