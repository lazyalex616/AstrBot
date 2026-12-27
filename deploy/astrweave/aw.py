#!/usr/bin/env python3
"""AstrWeave administration over AstrBot's authenticated plugin extension API."""

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

try:
    import httpx
except ImportError:
    httpx = None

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
        if response.status_code == 409 and path == PROVIDERS:
            raise SystemExit(
                "Provider conflict. Check existing providers before retrying."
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
                or not all(
                    _target(r) and isinstance(r.get("enabled"), bool)
                    for r in body["rules"]
                )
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
        allowed = {"rule", "text", "private"}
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


def _inspect(*args):
    """Run only a fixed local diagnostic, keeping its errors out of CLI output."""
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=8, check=True, stdin=subprocess.DEVNULL
        )
        return result.stdout.decode("utf-8", errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _sleep_timeout(setting):
    output = _inspect("powercfg.exe", "/query", "SCHEME_CURRENT", "SUB_SLEEP", setting)
    values = re.findall(r"0[xX]([0-9A-Fa-f]{8})\s*$", output or "", re.MULTILINE)
    if len(values) < 2:
        return None
    return int(values[-2], 16)


def _docker_details():
    """Never contact an inherited remote Docker context from a host check."""
    host = os.environ.get("DOCKER_HOST", "").strip()
    if not host or os.environ.get("DOCKER_CONTEXT"):
        host = _inspect(
            "docker",
            "context",
            "inspect",
            "--format",
            '{{(index .Endpoints "docker").Host}}',
        )
    if not host or not (
        host.startswith("unix:///") or host.lower().startswith("npipe:////./pipe/")
    ):
        return {"status": "unknown_or_remote_context_skipped"}
    details = _inspect("docker", "info", "--format", "{{.OSType}}/{{.Architecture}}")
    if not details:
        return {"status": "unavailable_or_permission_denied"}
    supported = details.lower() in {"linux/x86_64", "linux/amd64"}
    conflicts = {}
    for key, command, match in (
        ("image_tag_detected", ["image", "ls"], "reference=astrbot-astrweave:local"),
        ("astrbot_named_containers_detected", ["ps", "-a"], "name=astrbot"),
        ("bundle_volume_detected", ["volume", "ls"], "name=astrweave"),
    ):
        value = _inspect("docker", *command, "--filter", match, "--quiet")
        conflicts[key] = None if value is None else bool(value)
    return {
        "status": "linux_amd64"
        if supported
        else "check_architecture_or_container_mode",
        "engine": details if re.fullmatch(r"[a-zA-Z0-9_/.-]+", details) else "unknown",
        **conflicts,
    }


def preflight(port, inspect_docker):
    """Summarize one candidate host. Never infer continuous availability from uptime."""
    if not 1 <= port <= 65535:
        raise SystemExit("Use a port between 1 and 65535.")
    system = platform.system()
    machine = platform.machine().lower()
    check = {
        "os": system,
        "architecture": machine,
        "native_x86_64": machine in {"x86_64", "amd64", "x64"},
        "working_disk_free_gib": round(shutil.disk_usage(Path.cwd()).free / 2**30, 1),
        "port": port,
        "continuous_availability": "confirm_power_sleep_and_restart_with_owner",
        "docker_cli": bool(shutil.which("docker")),
        "docker": {"status": "not_checked"},
        "inside_container": Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists(),
    }
    if system == "Windows":
        check["ac_idle_sleep_seconds"] = _sleep_timeout("STANDBYIDLE")
        check["ac_idle_hibernate_seconds"] = _sleep_timeout("HIBERNATEIDLE")
    if system == "Linux":
        try:
            memory = Path("/proc/meminfo").read_text(encoding="ascii")
            if match := re.search(r"MemTotal:\s+(\d+) kB", memory):
                check["memory_gib"] = round(int(match[1]) / 2**20, 1)
        except OSError:
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
            check["loopback_bind_available"] = True
    except OSError:
        check["loopback_bind_available"] = False
    if inspect_docker and check["docker_cli"]:
        check["compose"] = _inspect("docker", "compose", "version", "--short") or None
        check["docker"] = _docker_details()
    return check


def main():
    """Run one CLI operation and emit JSON on success."""
    parser = argparse.ArgumentParser(
        description="Manage AstrWeave with plugin scope. add-provider also needs provider scope. Supply JSON on stdin."
    )
    commands = parser.add_subparsers(dest="cmd", required=True)
    inspect = commands.add_parser(
        "preflight",
        help="Check this candidate host before installation. No API key or httpx required.",
    )
    inspect.add_argument("--port", type=int, default=6185)
    inspect.add_argument(
        "--docker",
        action="store_true",
        help="Include the local Docker engine and possible name conflicts.",
    )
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
    if args.cmd == "preflight":
        out = preflight(args.port, args.docker)
    elif httpx is None:
        raise SystemExit(
            "Install httpx to use the assistant API, or run aw inside the bundle."
        )
    elif args.cmd == "jobs":
        out = request("GET", ROOT + "/jobs")["jobs"]
    elif args.cmd in {"doctor", "show"}:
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
            out["verified"] = "dashboard_api_only"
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
