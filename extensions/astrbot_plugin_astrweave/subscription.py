"""Sign in with ChatGPT for locally hosted OSS installations.

Each installation owns one dynamic public client and one refresh writer. Never
import credentials from another application or expose them to dashboard configs.
"""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from astrbot.core.provider.register import register_provider_adapter
from astrbot.core.provider.sources.openai_responses_source import (
    ProviderOpenAIResponses,
)
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
CALLBACK = "http://127.0.0.1:6185/auth/callback"
DYNAMIC = "dynamic_agent_client"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


class PlanSession:
    def __init__(self, directory=None):
        self.directory = directory
        self.pending = None
        self.lock = asyncio.Lock()

    @property
    def path(self):
        root = self.directory or Path(get_astrbot_data_path()) / "astrweave" / "private"
        return root / "chatgpt.json"

    def saved(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def persist(self, record):
        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=folder, mode="w", encoding="utf-8", delete=False
        ) as f:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.path)

    def start(self, owner):
        record = self.saved()
        if not record.get("host"):
            record["host"] = "urn:uuid:" + str(uuid.uuid4())
            self.persist(record)
        verifier = secrets.token_urlsafe(56)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        client = record.get("client_id", DYNAMIC)
        params = {
            "client_id": client,
            "ext_agent_host_id": record["host"],
            "response_type": "code",
            "scope": SCOPES,
            "resource": RESOURCE,
            "redirect_uri": CALLBACK,
            "state": secrets.token_urlsafe(32),
            "nonce": secrets.token_urlsafe(32),
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        if client == DYNAMIC:
            params["agent_name_hint"] = "AstrWeave"
        self.pending = (owner, time.monotonic() + 600, params, verifier)
        return {
            "state": "pending",
            "url": ISSUER + "/api/accounts/authorize?" + urlencode(params),
        }

    async def exchange(self, data):
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
            result = await http.post(ISSUER + "/api/accounts/oauth/token", data=data)
            result.raise_for_status()
            token = result.json()
        if not token.get("access_token") or int(token.get("expires_in", 0)) < 1:
            raise ValueError("No valid access token")
        return token

    async def complete(self, owner, value):
        async with self.lock:
            if (
                not self.pending
                or self.pending[0] != owner
                or self.pending[1] < time.monotonic()
            ):
                raise ValueError("Sign-in expired")
            _, _, params, verifier = self.pending
            u = urlsplit(value)
            if u._replace(query="", fragment="").geturl() != CALLBACK or u.fragment:
                raise ValueError("Expected the full loopback redirect")
            fields = parse_qs(u.query, strict_parsing=True)
            if any(len(v) != 1 for v in fields.values()) or not secrets.compare_digest(
                fields.get("state", [""])[0], params["state"]
            ):
                raise ValueError("Invalid state")
            if (
                "error" in fields
                or not fields.get("code")
                or fields.get("iss", [ISSUER])[0] != ISSUER
            ):
                self.pending = None
                raise ValueError("Sign-in denied or incomplete")
            client = fields.get("client_id", [params["client_id"]])[0]
            if client == DYNAMIC or params["client_id"] not in {client, DYNAMIC}:
                raise ValueError("Wrong client")
            self.pending = None
            token = await self.exchange(
                {
                    "client_id": client,
                    "code": fields["code"][0],
                    "code_verifier": verifier,
                    "redirect_uri": CALLBACK,
                    "resource": RESOURCE,
                    "grant_type": "authorization_code",
                }
            )
            key = await asyncio.to_thread(
                jwt.PyJWKClient(
                    ISSUER + "/.well-known/jwks.json", timeout=15
                ).get_signing_key_from_jwt,
                token["id_token"],
            )
            claims = jwt.decode(
                token["id_token"],
                key.key,
                algorithms=["RS256"],
                audience=client,
                issuer=ISSUER,
                options={"require": ["sub", "nonce", "exp", "aud", "iss"]},
            )
            old = self.saved()
            if (
                claims["nonce"] != params["nonce"]
                or old.get("sub", claims["sub"]) != claims["sub"]
            ):
                raise ValueError("Identity mismatch")
            grants = set((token.get("scope") or "").split())
            if not {
                "resource.invoke",
                "chatgpt.tokens.use.direct",
            } <= grants or not token.get("refresh_token"):
                raise ValueError("Plan permission required")
            self.persist(
                {
                    "host": params["ext_agent_host_id"],
                    "client_id": client,
                    "sub": claims["sub"],
                    "access_token": token["access_token"],
                    "refresh_token": token["refresh_token"],
                    "id_token": token["id_token"],
                    "expires": time.time() + int(token["expires_in"]),
                }
            )

    async def access(self):
        async with self.lock:
            item = self.saved()
            if not item.get("refresh_token"):
                raise ValueError("Sign in with ChatGPT first")
            if item["expires"] <= time.time() + 90:
                data = await self.exchange(
                    {
                        "grant_type": "refresh_token",
                        "client_id": item["client_id"],
                        "refresh_token": item["refresh_token"],
                        "resource": RESOURCE,
                    }
                )
                if (
                    "scope" in data
                    and "chatgpt.tokens.use.direct" not in data["scope"].split()
                ):
                    raise ValueError("Plan permission expired")
                for field in ("access_token", "refresh_token", "id_token"):
                    if data.get(field):
                        item[field] = data[field]
                item["expires"] = time.time() + int(data["expires_in"])
                self.persist(item)
            return item["access_token"]

    async def models(self):
        async with httpx.AsyncClient(timeout=20) as http:
            result = await http.get(
                RESOURCE + "/models",
                headers={"Authorization": "Bearer " + await self.access()},
            )
            result.raise_for_status()
            return [
                v["slug"]
                for v in result.json()["models"]
                if v.get("visibility") == "list"
            ]


plan = PlanSession()


@register_provider_adapter("astrweave_chatgpt", "ChatGPT plan (Responses)")
class ChatGPTPlan(ProviderOpenAIResponses):
    def __init__(self, provider_config, provider_settings):
        # Allow no custom proxy, model-specific URLs or headers to see the grant.
        clean = {
            k: provider_config[k]
            for k in ("id", "type", "model", "enable", "provider_type")
            if k in provider_config
        }
        super().__init__(
            {**clean, "key": ["managed-session"], "api_base": RESOURCE},
            provider_settings,
        )
        self.client._client.event_hooks["request"].append(self._authorize)
        self.client.max_retries = 0

    async def _authorize(self, request):
        if str(request.url) != RESOURCE + "/responses" or request.method != "POST":
            raise RuntimeError("Unsupported ChatGPT plan operation")
        request.headers["Authorization"] = "Bearer " + await plan.access()

    async def get_models(self):
        return await plan.models()

    async def _query(self, payloads, tools, **kwargs):
        async for result in self._query_stream(payloads, tools, **kwargs):
            if not result.is_chunk:
                return result
        raise RuntimeError("Incomplete plan response")

    async def _query_stream(self, payloads, tools, **kwargs):
        kwargs["request_max_retries"] = 1
        async for result in super()._query_stream(payloads, tools, **kwargs):
            yield result

    async def generate_image(self, prompt, image_urls=None):
        """Use the plan's built-in Responses tool. Never fall back to a paid endpoint."""
        from .images import image_payload, write_image

        prompt_parts = [{"type": "input_text", "text": prompt}]
        for uri in (image_urls or [])[:8]:
            prompt_parts.append(
                {"type": "input_image", "image_url": await image_payload(uri)}
            )
        stream = await self.client.responses.create(
            model=self.get_model(),
            input=[{"role": "user", "content": prompt_parts}],
            tools=[{"type": "image_generation"}],
            tool_choice={"type": "image_generation"},
            store=False,
            stream=True,
        )
        async with stream:
            async for event in stream:
                if event.type == "response.completed":
                    for item in event.response.output:
                        if item.type == "image_generation_call" and item.result:
                            return await write_image(item.result)
        raise RuntimeError("Plan did not return an image. No API fallback was used.")
