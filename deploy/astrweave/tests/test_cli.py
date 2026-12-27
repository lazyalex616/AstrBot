"""Check the deployed CLI against the native schema, with no HTTP traffic."""

import asyncio
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

spec = importlib.util.spec_from_file_location(
    "aw", Path(__file__).resolve().parents[1] / "aw.py"
)
aw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aw)


def test_preflight_does_not_query_remote_docker_or_require_httpx(monkeypatch, capsys):
    calls = []

    def inspect(*args):
        calls.append(args)
        if args[0] == "powercfg.exe":
            return "AC: 0x00000384\nDC: 0x00000000"
        if "context" in args:
            return "ssh://unrelated.example"
        return "2.40"

    monkeypatch.setattr(aw, "_inspect", inspect)
    monkeypatch.setattr(aw.platform, "system", lambda: "Windows")
    monkeypatch.setattr(aw.shutil, "which", lambda name: "docker")
    monkeypatch.setattr(aw, "httpx", None)
    monkeypatch.setenv("DOCKER_CONTEXT", "remote")
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    monkeypatch.setattr(sys, "argv", ["aw", "preflight", "--port", "16185", "--docker"])
    aw.main()
    data = json.loads(capsys.readouterr().out)
    assert data["docker"]["status"] == "unknown_or_remote_context_skipped"
    assert not any("info" in row for row in calls)
    assert data["ac_idle_sleep_seconds"] == 900 and data["port"] == 16185
    assert "unrelated" not in str(data)


def test_preflight_reports_conflicts_without_reporting_names(monkeypatch):
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    replies = {
        "info": "linux/aarch64",
        "ps": "example",
        "volume": "private-volume",
        "image": "existing",
    }
    monkeypatch.setattr(aw, "_inspect", lambda *args: replies[args[1]])
    data = aw._docker_details()
    assert data["status"] == "check_architecture_or_container_mode"
    assert data["image_tag_detected"] and data["bundle_volume_detected"]
    assert "private-volume" not in str(data)
    with pytest.raises(SystemExit):
        aw.preflight(0, False)


@pytest.fixture
def cli(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("ASTRBOT_URL", "https://dashboard.invalid")
    monkeypatch.setenv("ASTRBOT_API_KEY", "mock-dashboard")
    monkeypatch.setenv("PROVIDER_API_KEY", "mock-provider")
    calls = []
    replies = []

    def exchange(method, url, **kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        assert kwargs["headers"] == {"X-API-Key": "mock-dashboard"}
        assert url.startswith("https://dashboard.invalid/api/v1/")
        calls.append((method, httpx.URL(url).path, kwargs["json"]))
        value = replies.pop(0)
        if isinstance(value, Exception):
            raise value
        return (
            value
            if isinstance(value, httpx.Response)
            else httpx.Response(200, json={"status": "ok", "data": value})
        )

    monkeypatch.setattr(aw.httpx, "request", exchange)

    def run(command, body=None):
        monkeypatch.setattr(
            sys, "stdin", io.StringIO(json.dumps(body, ensure_ascii=False))
        )
        monkeypatch.setattr(sys, "argv", ["aw.py", command])
        aw.main()
        output = capsys.readouterr()
        for secret in ("mock-dashboard", "mock-provider", "private-diagnostic"):
            assert secret not in output.out + output.err
        return json.loads(output.out)

    return run, calls, replies


@pytest.mark.parametrize(
    ("kind", "family"),
    [
        ("openai_chat_completion", "openai"),
        ("openai_responses", "openai"),
        ("googlegenai_chat_completion", "google"),
    ],
)
def test_provider_config_and_actual_empty_creation_reply(cli, kind, family):
    from astrbot.dashboard.api import plugins, providers
    from astrbot.dashboard.schemas import ProviderConfigRequest

    run, calls, replies = cli
    assert providers.require_provider_scope.scope == "provider"
    assert plugins.require_plugin_scope.scope == "plugin"
    sample = {"id": "local", "type": kind, "model": "demo"}
    draft = {**sample, "api_base": "https://models.invalid/v1"}
    service = SimpleNamespace(create_provider=AsyncMock())
    receipt = asyncio.run(
        providers.create_provider(ProviderConfigRequest(config=draft), service=service)
    )
    assert receipt["status"] == "ok" and receipt["data"] == {}
    replies.extend(
        [
            {"providers": [], "provider_details": []},
            httpx.Response(200, json=receipt),
            {"provider_details": [sample]},
        ]
    )
    assert run("add-provider", draft) == {"id": "local", "loaded": True}
    assert [(m, path) for m, path, _ in calls] == [
        ("GET", aw.ROOT),
        ("POST", "/api/v1/providers"),
        ("GET", aw.ROOT),
    ]
    config = ProviderConfigRequest.model_validate(calls[1][2]).to_dashboard_config()
    assert config == {
        **draft,
        "enable": True,
        "provider_type": "chat_completion",
        "provider": family,
        "key": ["mock-provider"],
    }


def test_unverified_write_is_never_retried_or_reported_as_loaded(cli):
    run, calls, replies = cli
    draft = {"id": "local", "model": "demo", "api_base": "https://models.invalid/v1"}
    replies.extend(
        [
            {"providers": [], "provider_details": []},
            {},
            {
                "provider_details": [
                    {
                        "id": "local",
                        "type": "openai_chat_completion",
                        "model": "different",
                    }
                ]
            },
        ]
    )
    with pytest.raises(SystemExit, match="not active"):
        run("add-provider", draft)
    assert len([c for c in calls if c[0] == "POST"]) == 1


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(403, text="private-diagnostic"),
        httpx.Response(307, headers={"Location": "https://other.invalid"}),
        httpx.ReadTimeout("private-diagnostic"),
    ],
)
def test_preflight_denial_does_not_send_provider_credentials(cli, failure):
    run, calls, replies = cli
    replies.append(failure)
    with pytest.raises(SystemExit) as stopped:
        run(
            "add-provider",
            {"id": "id", "api_base": "https://model.invalid", "model": "demo"},
        )
    assert "private-diagnostic" not in str(stopped.value)
    assert calls == [("GET", aw.ROOT, None)]


def test_preview_and_tune_are_separate_from_delivery_and_apply(cli):
    run, calls, replies = cli
    rule = {"platform_id": "p", "session_id": "r"}
    preview = {"rule": rule, "text": "你好", "mentioned": True}
    tune = {**rule, "revision": 3, "instructions": "只回答一个句子"}
    replies.extend(
        [
            {"reason": "mentioned", "direct": True},
            {"revision": 4},
            httpx.Response(409, text="private-diagnostic"),
        ]
    )
    assert run("preview", preview)["direct"]
    assert run("tune", tune) == {"revision": 4}
    with pytest.raises(SystemExit, match="Conflict"):
        run("tune", tune)
    assert calls == [
        ("POST", aw.ROOT + "/preview", preview),
        ("POST", aw.ROOT + "/tune", tune),
        ("POST", aw.ROOT + "/tune", tune),
    ]
    for invalid in ({"instructions": "missing revision"}, {**tune, "enabled": True}):
        with pytest.raises(SystemExit):
            run("tune", invalid)
    with pytest.raises(SystemExit):
        run("preview", {**preview, "mentioned": "false"})
    assert len(calls) == 3


def test_secret_file_and_noninteractive_output_are_private(cli, monkeypatch, tmp_path):
    run, calls, replies = cli
    key = tmp_path / "fixture"
    key.write_text("mock-dashboard\n", encoding="utf-8-sig")
    monkeypatch.delenv("ASTRBOT_API_KEY")
    monkeypatch.setenv("ASTRBOT_API_KEY_FILE", str(key))
    state = {
        "revision": 1,
        "enabled": False,
        "rules": [{"instructions": "private-diagnostic"}],
        "platforms": [],
        "providers": [],
        "jobs": [],
    }
    replies.append(state)
    assert run("doctor")["connected"]
    monkeypatch.setenv("ASTRBOT_URL", "http://remote.invalid")
    with pytest.raises(SystemExit):
        run("doctor")
    assert len(calls) == 1

def test_probe_errors_are_unknown_and_jobs_are_narrow(monkeypatch,cli):
    monkeypatch.delenv("DOCKER_CONTEXT",raising=False)
    monkeypatch.setenv("DOCKER_HOST","unix:///var/run/docker.sock")
    monkeypatch.setattr(aw,"_inspect",lambda *args:"linux/amd64" if args[1]=="info" else None)
    assert aw._docker_details()["image_tag_detected"] is None
    run,calls,replies=cli
    replies.append({"jobs":[]})
    assert run("jobs")==[]
    assert calls == [("GET",aw.ROOT+"/jobs",None)]
    with pytest.raises(SystemExit):
        run("apply",{"revision":0,"enabled": True, "rules":[{"platform_id":"p","session_id":"*"}]})
    assert len(calls)==1


def test_plugin_install_repairs_missing_files_and_resumes(tmp_path,monkeypatch):
    import os
    spec=importlib.util.spec_from_file_location("entry", Path(aw.__file__).with_name("entry.py"))
    entry=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    entry.DATA=tmp_path/"data"
    entry.BUNDLE=tmp_path/"bundle"
    entry.PRIVATE=entry.DATA/"private"
    entry.TOKEN=entry.PRIVATE/"token"
    monkeypatch.setattr(entry,"os",SimpleNamespace(umask=lambda _:None,environ={}))
    monkeypatch.setattr(Path,"home",lambda:tmp_path/"home")
    name="astrbot_plugin_fixture"
    src=entry.BUNDLE/"plugins"/name
    dest=entry.DATA/"plugins"/name
    src.mkdir(parents=True)
    (src/"old.py").write_text("v1")
    with monkeypatch.context() as patch:
        patch.setattr(entry.shutil,"copy2",lambda *_: (_ for _ in ()).throw(OSError("interrupted")))
        with pytest.raises(OSError,match="interrupted"):
            entry.prepare()
    entry.prepare()
    assert (dest/"old.py").read_text()=="v1"
    (dest/"old.py").unlink()
    entry.prepare()
    assert (dest/"old.py").read_text()=="v1"
    os.replace(src/"old.py",src/"new.py")
    (dest/"user.cfg").write_text("keep")
    entry.prepare()
    assert not (dest/"old.py").exists()
    assert (dest/"user.cfg").read_text()=="keep"
    (dest/"new.py").write_text("local")
    with pytest.raises(RuntimeError,match="Changed plugin"):
        entry.prepare()
    assert (dest/"new.py").read_text()=="local"
