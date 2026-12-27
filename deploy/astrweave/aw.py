#!/usr/bin/env python3
"""AstrWeave administration over AstrBot's authenticated plugin extension API."""

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

ROOT = "/api/v1/plugins/extensions/astrbot_plugin_astrweave/assistant"
PROVIDERS = "/api/v1/providers"
TYPES = {
    "openai_chat_completion": "openai",
    "openai_responses": "openai",
    "googlegenai_chat_completion": "google",
}
RULE_KEYS = {
    "platform_id",
    "session_id",
    "mode",
    "enabled",
    "instructions",
    "keywords",
    "allow_users",
    "deny_users",
    "persona_id",
    "provider_id",
    "skills",
    "tools",
    "drawing",
    "memory",
    "quote",
    "context_limit",
    "timeout_seconds",
}


def _secret(name):
    key = os.getenv(name)
    if not key and (file := os.getenv(name + "_FILE")):
        try:
            key = Path(file).read_text(encoding="utf-8-sig")
        except (OSError, ValueError):
            raise SystemExit(f"Cannot read {name}_FILE.") from None
    key = (key or "").strip()
    if not key or not key.isascii() or not key.isprintable():
        raise SystemExit(f"Set {name}_FILE or {name} from a secret store.")
    return key


def _url(value, *, dashboard=False):
    try:
        endpoint = httpx.URL(value)
    except (httpx.InvalidURL, TypeError, ValueError):
        raise SystemExit("Invalid endpoint URL.") from None
    if (
        endpoint.scheme not in {"https", "http"}
        or not endpoint.host
        or endpoint.userinfo
        or endpoint.query
        or endpoint.fragment
        or (
            dashboard
            and endpoint.scheme == "http"
            and endpoint.host not in {"127.0.0.1", "::1", "localhost"}
        )
    ):
        raise SystemExit(
            "Use an endpoint without credentials or query parameters. Remote dashboards require HTTPS."
        )
    return str(endpoint)


def request(method, path, data=None):
    """Make one request. Never expose upstream bodies or retry uncertain writes."""
    origin = _url(
        os.getenv("ASTRBOT_URL", "http://127.0.0.1:6185"), dashboard=True
    ).rstrip("/")
    key = _secret("ASTRBOT_API_KEY")
    try:
        response = httpx.request(
            method,
            origin + path,
            json=data,
            headers={"X-API-Key": key},
            timeout=130,
            follow_redirects=False,
            trust_env=False,
        )
        if response.status_code == 409:
            raise SystemExit(
                "Conflict. Read the new revision and reconcile changes before retrying."
            )
        if not response.is_success:
            scope = "provider" if path == PROVIDERS else "plugin"
            raise SystemExit(
                f"AstrBot HTTP {response.status_code}. Check the route and {scope} scope. No automatic retry."
            )
        payload = response.json()
        if (
            not isinstance(payload, dict)
            or payload.get("status") != "ok"
            or not isinstance(payload.get("data"), dict)
        ):
            raise ValueError
        return payload["data"]
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise SystemExit(
            "No verified result. Read the state before repeating a write."
        ) from None


def read_json():
    """Read one UTF-8 object, including when Windows uses a legacy code page."""
    try:
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        body = json.load(stream)
        if not isinstance(body, dict):
            raise ValueError
        return body
    except (ValueError, RecursionError):
        raise SystemExit("Provide one UTF-8 JSON object on stdin.") from None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _target(rule):
    return (
        isinstance(rule, dict)
        and not (set(rule) - RULE_KEYS)
        and all(_text(rule.get(k)) for k in ("platform_id", "session_id"))
    )


def _draft(command, body):
    if command in {"apply", "tune"}:
        if type(body.get("revision")) is not int or body["revision"] < 0:
            raise SystemExit("Supply the current integer revision from show.")
        if command == "apply":
            if (
                not isinstance(body.get("enabled"), bool)
                or not isinstance(body.get("rules"), list)
                or not all(map(_target, body["rules"]))
            ):
                raise SystemExit("Provide enabled and a list of rules from show.")
            return {k: body[k] for k in ("revision", "enabled", "rules")}
        if (
            set(body) != {"revision", "platform_id", "session_id", "instructions"}
            or not all(_text(body[k]) for k in ("platform_id", "session_id"))
            or not isinstance(body["instructions"], str)
            or len(body["instructions"]) > 12000
        ):
            raise SystemExit(
                "Provide revision, platform_id, session_id and instructions (up to 12000 characters)."
            )
    else:
        flags = {"mentioned", "private", "quoted"}
        allowed = {"rule", "text"}
        if command == "preview":
            allowed |= flags | {"sender_id"}
        if (
            set(body) - allowed
            or not _target(body.get("rule"))
            or not _text(body.get("text"))
            or len(body["text"]) > 12000
            or any(not isinstance(body[k], bool) for k in flags & body.keys())
            or not isinstance(body.get("sender_id", ""), str)
            or (command == "test" and not _text(body["rule"].get("provider_id")))
        ):
            raise SystemExit(
                "Provide rule and text. Preview accepts sender_id and boolean mentioned, private or quoted. Test requires rule.provider_id."
            )
    return body


def _add_provider(body):
    body.setdefault("type", "openai_chat_completion")
    if (
        set(body) - {"id", "api_base", "model", "type", "image_model"}
        or not all(_text(body.get(k)) for k in ("id", "api_base", "model"))
        or not all(_text(value) and value.isprintable() for value in body.values())
        or body["type"] not in TYPES
    ):
        raise SystemExit(
            "Specify id, api_base and model, optionally type and image_model. Credentials are read separately."
        )
    config = {key: value.strip() for key, value in body.items()}
    config["api_base"] = _url(config["api_base"])
    before = request("GET", ROOT)
    if not isinstance(before.get("providers"), list) or not isinstance(
        before.get("provider_details"), list
    ):
        raise SystemExit(
            "Cannot verify assistant provider inventory. No write attempted."
        )
    if config["id"] in before["providers"]:
        raise SystemExit("Provider ID already active. No write attempted.")
    config.update(
        provider=TYPES[config["type"]],
        provider_type="chat_completion",
        enable=True,
        key=[_secret("PROVIDER_API_KEY")],
    )
    # ProviderConfigRequest accepts a nested config. A successful creation returns
    # an empty data object even when a provider adapter could not be loaded.
    request("POST", PROVIDERS, {"config": config})
    try:
        details = request("GET", ROOT).get("provider_details")
    except SystemExit:
        raise SystemExit(
            "Creation accepted but verification failed. Check show before any retry."
        ) from None
    if not isinstance(details, list) or not any(
        isinstance(item, dict)
        and all(item.get(k) == config[k] for k in ("id", "type", "model"))
        for item in details
    ):
        raise SystemExit(
            "Creation accepted but the requested provider and model are not active. Check show before any retry."
        )
    return {"id": config["id"], "loaded": True}


def main():
    """Run one CLI operation and emit JSON on success."""
    parser = argparse.ArgumentParser(
        description="Manage AstrWeave with plugin scope. add-provider also needs provider scope. Supply JSON on stdin."
    )
    commands = parser.add_subparsers(dest="cmd", required=True)
    for name, desc in {
        "doctor": "Summarize runtime capabilities without chat content",
        "show": "Read rules, instructions and available resources",
        "apply": "Replace settings using revision, enabled and rules",
        "preview": "Evaluate rule and text locally at the server, without AI or delivery",
        "test": "Try rule and text with an explicit provider, without tools or delivery",
        "tune": "Edit revision, platform_id, session_id and instructions for one rule",
        "jobs": "List redacted work states",
        "add-provider": "Register id, api_base and model. Read the secret from PROVIDER_API_KEY_FILE or PROVIDER_API_KEY",
    }.items():
        commands.add_parser(name, help=desc, description=desc)
    commands.add_parser("cancel", help="Cancel one pending job").add_argument("job_id")
    args = parser.parse_args()
    if args.cmd in {"doctor", "show", "jobs"}:
        out = request("GET", ROOT)
        if (
            not {"revision", "enabled", "platforms", "providers", "jobs", "rules"}
            <= out.keys()
        ):
            raise SystemExit(
                "Incomplete assistant response. Check the installed plugin."
            )
        if args.cmd == "doctor":
            out = {k: out[k] for k in ("revision", "enabled", "platforms", "providers")}
            out["connected"] = True
        elif args.cmd == "jobs":
            out = out["jobs"]
    elif args.cmd == "cancel":
        if not args.job_id.replace("-", "").isalnum():
            raise SystemExit("Invalid job ID")
        out = request(
            "POST", ROOT + "/jobs/" + quote(args.job_id, safe="") + "/cancel", {}
        )
    elif args.cmd == "add-provider":
        out = _add_provider(read_json())
    else:
        body = _draft(args.cmd, read_json())
        out = request(
            "POST", ROOT + ("" if args.cmd == "apply" else "/" + args.cmd), body
        )
        if args.cmd == "apply":
            out = {k: out.get(k) for k in ("revision", "enabled")}
    result = json.dumps(out, ensure_ascii=False, indent=2)
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write((result + "\n").encode("utf-8"))
    else:
        print(result)


if __name__ == "__main__":
    main()
