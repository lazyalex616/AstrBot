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
