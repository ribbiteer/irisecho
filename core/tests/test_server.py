# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("IRISECHO_HOME", str(tmp_path))
    from irisecho_core.server import create_app

    with TestClient(create_app(token="t0ken"), base_url="http://127.0.0.1") as c:
        yield c


def test_page_sets_session_cookie(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "irisecho_session" in r.cookies


def test_api_requires_session(client):
    client.cookies.clear()
    assert client.get("/api/bootstrap").status_code == 401


def test_bootstrap_with_session(client):
    client.get("/")
    data = client.get("/api/bootstrap").json()
    assert {m["id"] for m in data["models"]} >= {"kokoro", "z-image-turbo"}
    assert data["jobs"] == []


def test_mutation_needs_header(client):
    client.get("/")
    assert client.post("/api/settings/rescan").status_code == 403
    assert client.post("/api/settings/rescan", headers={"X-IrisEcho": "1"}).status_code == 200


def test_foreign_host_rejected(client):
    r = client.get("/", headers={"Host": "evil.example"})
    assert r.status_code == 403


def test_unknown_model_is_404(client):
    client.get("/")
    r = client.post("/api/jobs", json={"model": "nope"}, headers={"X-IrisEcho": "1"})
    assert r.status_code == 404


def test_not_ready_model_is_409_with_needs(client):
    client.get("/")
    r = client.post(
        "/api/jobs", json={"model": "kokoro", "params": {"text": "hi"}}, headers={"X-IrisEcho": "1"}
    )
    assert r.status_code == 409
    assert "download" in r.json()["needs"]


def test_the_agent_guide_names_this_installation(client, tmp_path):
    r = client.get("/agents.md")
    assert r.status_code == 200
    from irisecho_core import guide

    assert str(tmp_path) in r.text and guide.cli_command() in r.text
    assert "$cli" not in r.text and "$data" not in r.text
    client.get("/")
    assert client.get("/api/bootstrap").json()["guide"]["path"] == str(tmp_path / "AGENTS.md")


def test_the_linux_package_command_line_is_the_one_the_guide_names(monkeypatch):
    from irisecho_core import guide

    monkeypatch.setenv("IRISECHO_CLI", "/usr/bin/irisecho")
    assert guide.cli_command() == "/usr/bin/irisecho"
    monkeypatch.delenv("IRISECHO_CLI")
    assert guide.cli_command() != "/usr/bin/irisecho"


def test_show_in_folder_on_linux_selects_the_file(monkeypatch, tmp_path):
    """The file manager's ShowItems over D-Bus; the folder alone when that fails."""
    import subprocess
    from types import SimpleNamespace

    from irisecho_core import server

    ran, opened = [], []
    answer = {"code": 0}
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/gdbus")
    monkeypatch.setattr(
        server.subprocess,
        "run",
        lambda args, **kw: ran.append((args, kw)) or SimpleNamespace(returncode=answer["code"]),
    )
    monkeypatch.setattr(server.subprocess, "Popen", lambda args, **kw: opened.append((args, kw)))
    picture = tmp_path / "it's a fox.png"

    server.show_in_file_manager(picture)
    ((args, kw),) = ran
    assert args[:2] == ["/usr/bin/gdbus", "call"]
    assert "org.freedesktop.FileManager1.ShowItems" in args
    assert args[-2] == f"['{picture.as_uri()}']" and "'" not in picture.as_uri()
    assert kw["stdin"] is subprocess.DEVNULL and not opened

    answer["code"] = 1  # no file manager answered
    server.show_in_file_manager(picture)
    assert opened == [(["xdg-open", str(tmp_path)], {"stdin": subprocess.DEVNULL})]

    opened.clear()
    monkeypatch.setattr(server.shutil, "which", lambda name: None)  # no gdbus at all
    server.show_in_file_manager(picture)
    assert opened == [(["xdg-open", str(tmp_path)], {"stdin": subprocess.DEVNULL})]


def test_every_command_the_guide_mentions_exists(client):
    import re

    from irisecho_core import cli

    text = client.get("/agents.md").text
    used = set(re.findall(r"^irisecho (\w+)", text, flags=re.MULTILINE))
    used |= set(re.findall(r"^\| `([a-z]+) [A-Z]", text, flags=re.MULTILINE))  # the commands table
    assert used >= {"models", "image", "say", "music", "setup", "link", "api", "clone", "write"}
    for command in used:
        with pytest.raises(SystemExit) as stop:  # --help exits 0; an unknown command exits 2
            cli.main([command, "--help"])
        assert stop.value.code == 0, command


def test_api_command_says_when_nothing_is_running(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("IRISECHO_HOME", str(tmp_path / "empty"))
    from irisecho_core import cli

    assert cli.main(["api", "GET", "/api/models"]) == 1
    assert "not running" in capsys.readouterr().err


def test_api_command_accepts_every_way_of_writing_a_path():
    from irisecho_core.cli import api_path

    forms = ["models", "api/models", "/api/models", "C:/Program Files/Git/api/models"]
    assert {api_path(f) for f in forms} == {"/api/models"}
    assert api_path("jobs?kind=image&limit=5") == "/api/jobs?kind=image&limit=5"


def _job(db, job_id, model, kind, params, created, favorite=0):
    db.insert(
        {
            "id": job_id,
            "model": model,
            "kind": kind,
            "params": params,
            "status": "done",
            "created": created,
            "favorite": favorite,
        }
    )


def test_library_search(client):
    client.get("/")
    db = client.app.state.core.db
    _job(db, "a1", "z-image-turbo", "image", {"prompt": "A red fox on a basalt cliff"}, 1000)
    _job(db, "a2", "flux-dev", "image", {"prompt": "Foxes playing in snow"}, 2000, favorite=1)
    _job(db, "a3", "kokoro", "voice", {"text": "The quick brown fox jumps"}, 3000)
    _job(db, "a4", "kokoro", "voice", {"text": "Nothing to see"}, 4000)

    def ids(**params):
        return [j["id"] for j in client.get("/api/jobs", params=params).json()]

    assert ids(q="fox") == ["a3", "a2", "a1"]  # stemmed: "foxes" matches "fox"
    assert ids(q="fo") == ["a3", "a2", "a1"]  # the last word is a prefix
    assert ids(q="red fox") == ["a1"]  # every word must match
    assert ids(q="fox", kind="image") == ["a2", "a1"]
    assert ids(q="fox", model="flux-dev") == ["a2"]
    assert ids(q="fox", favorite="true") == ["a2"]
    assert ids(q="fox", after=1500, before=2500) == ["a2"]
    assert ids(q="kokoro") == ["a4", "a3"]  # the model name is searchable too
    assert ids(q='"; DROP TABLE jobs; --') == []
    assert ids(q="!!!") == []
    assert len(ids()) == 4


def test_job_count_matches_search(client):
    client.get("/")
    db = client.app.state.core.db
    _job(db, "c1", "z-image-turbo", "image", {"prompt": "A red fox"}, 1000)
    _job(db, "c2", "flux-dev", "image", {"prompt": "Foxes in snow"}, 2000, favorite=1)
    _job(db, "c3", "kokoro", "voice", {"text": "Nothing to see"}, 3000)

    def total(**params):
        return client.get("/api/jobs/count", params=params).json()["total"]

    assert total() == 3
    assert total(q="fox") == 2
    assert total(kind="voice") == 1
    assert total(favorite="true") == 1
    assert total(status="done") == 3
    assert total(status="failed") == 0
    assert total(q="!!!") == 0
    assert total(before=2500, after=1500) == 1


def test_search_follows_edits_and_deletes(client):
    client.get("/")
    db = client.app.state.core.db
    _job(db, "b1", "z-image-turbo", "image", {"prompt": "lighthouse"}, 1)
    assert [j["id"] for j in db.list(q="lighthouse")] == ["b1"]
    db.update("b1", params={"prompt": "harbor"})
    assert db.list(q="lighthouse") == []
    assert [j["id"] for j in db.list(q="harbor")] == ["b1"]
    db.delete("b1")
    assert db.list(q="harbor") == []


def test_settings_reject_unusable_folder(client, tmp_path):
    client.get("/")
    a_file = tmp_path / "not-a-folder"
    a_file.write_text("x")
    for key in ("models_dir", "outputs_dir"):
        r = client.patch("/api/settings", json={key: str(a_file)}, headers={"X-IrisEcho": "1"})
        assert r.status_code == 400
    assert client.get("/api/settings").json()["models_dir"] == ""


def test_models_folder_and_a_linked_folder_must_differ(client, tmp_path):
    client.get("/")
    h = {"X-IrisEcho": "1"}
    shared = tmp_path / "comfy-models"
    shared.mkdir()
    r = client.post("/api/settings/linked-dirs", json={"dirs": [str(shared)]}, headers=h)
    assert r.status_code == 200
    # A linked folder can't become the models folder...
    r = client.patch("/api/settings", json={"models_dir": str(shared)}, headers=h)
    assert r.status_code == 400 and "overlaps" in r.text
    assert client.get("/api/settings").json()["models_dir"] == ""
    # ...and the models folder can't be linked.
    own = client.get("/api/settings").json()["models_path"]
    r = client.post("/api/settings/linked-dirs", json={"dirs": [str(shared), own]}, headers=h)
    assert r.status_code == 400 and "overlaps" in r.text
    assert client.get("/api/settings").json()["linked_model_dirs"] == [str(shared)]


def test_saved_bad_folder_does_not_block_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRISECHO_HOME", str(tmp_path / "home"))
    from irisecho_core import settings

    a_file = tmp_path / "not-a-folder"
    a_file.write_text("x")
    s = settings.Settings(models_dir=str(a_file), outputs_dir=str(a_file))
    assert s.models_path.is_dir() and s.models_path != a_file
    assert s.outputs_path.is_dir() and s.outputs_path != a_file


def test_loopback_client_ignores_proxy_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("IRISECHO_HOME", str(tmp_path))
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:9")
    from irisecho_core.cli import Remote

    remote = Remote(8000, "t0ken")
    assert not remote.http._mounts
    assert Remote.find() is None


def test_unload_is_for_this_computer_only(client):
    from irisecho_core import lan

    client.get("/")
    r = client.post("/api/system/unload", headers={"X-IrisEcho": "1"})
    assert r.status_code == 200
    assert r.json()["resident"] is None and "vram" in r.json()
    assert not lan.device_may("POST", "/api/system/unload")
