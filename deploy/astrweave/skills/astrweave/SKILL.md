---
name: astrweave
description: Help a beginner install AstrWeave Assistant (星织助手) on a NAS, PC or VPS, pair personal WhatsApp, select Gemini through Google AI Pro, and debug AstrBot rules and jobs with aw.
---

# AstrWeave operations

## When starting from zero

Follow the [Chinese installation guide](../../README.md) on the `astrweave-bundle` branch. Ask one question at a time. Do not ask the user to diagnose infrastructure for you.

1. Establish whether your shell is local, remote or disposable. Consider the current Windows machine, existing NAS, other always-on home computers and an existing VPS separately. Check only user-confirmed devices or authorized inventory. A mapped drive or a router lease is a lead. Unknown devices, unknown billing and unknown uptime stay unverified. Do not scan subnets, rent servers or change power settings during discovery.
2. Run `python deploy/astrweave/aw.py preflight --docker` on each authorized candidate. This command needs neither httpx nor an API key. It checks the current host, selected local Docker engine, conflicts and loopback bind. The check never contacts a remote Docker context. Use `--port 16185` to check an alternative host port. Check container disk capacity separately. On Windows, check lid closure, sleep, hibernation, Docker Desktop sign-in dependence and unattended recovery. Recommend a known Linux amd64 container host and wait for host selection. Avoid overwriting existing names, volumes, image tags or ports.
3. Build from the bundle checkout or load a verified image. Use `compose.astrweave.yaml`. For remote hosts use an existing trusted HTTPS route or an SSH tunnel to the loopback publication. Verify the URL from the browser's machine. Keep dashboard access private. The owner controls first login, phone linking and Google authorization.
4. Pair the user's personal WhatsApp under Connections. Wait for the online state and a linked device on the phone. For a stored account, try reconnecting first. A confirmed phone unlink requires an explicit link of the original account. Use a separate instance for a different account. Let the owner choose a recently synced chat, or match one live test message using a five-minute code from another account. The short code identifies a chat only. Never use a wildcard to compensate for a missing chat ID.
5. The bundle includes the Antigravity ACP plugin and Google CLI. Never accept an account notice for the user or request login secrets. The user checks the subscription identity in Google, completes the sign-in in the initiating browser, and chooses a specific Gemini Pro entry from the current catalog. Use the returned provider ID. Do not assume a fixed name, switch the global model or enable overages. Distinguish account plan, ACP verification, available quota and actual inference. The model name alone cannot prove plan entitlement. A restart or expiration of the short verification window may require a catalog recheck.
6. Keep the main switch off in a new installation. Preview an enabled draft with and without a trigger. Only after the user agrees to spend quota, run one isolated trial against the chosen provider. Confirm the exact conversation before saving or enabling automatic replies. Verify delivery only with authorization. Hand back the actual URL, pause control and observed results for each stage. Preserve existing working services.

Use `aw` in the bundle, or `python deploy/astrweave/aw.py` with httpx from the checkout. The server defaults to loopback port 6185. For a remote instance, set `ASTRBOT_URL` to its verified HTTPS origin. Read an AstrBot key with plugin scope through `ASTRBOT_API_KEY_FILE` or an injected `ASTRBOT_API_KEY`. Keep secrets, chats and personal identifiers out of transcripts. Pairing uses the dashboard owner's browser. Never request cookies, QR payloads, approval codes or callback URLs in chat.

## Diagnose first

- Run `aw doctor` and verify the intended instance, enabled state, revision, platform and provider IDs. Loaded IDs establish registration only. The owner dashboard shows connection state.
- Read `aw show` privately for the exact rule, provider details, personas, active skills and tools. A target combines the platform **instance** ID with a group ID or private session ID. An exact rule wins even when disabled. A wildcard covers other conversations on one instance. A deny takes precedence over an allow.
- To investigate silence, check the global switch, plugin activation, platform, exact rule, sender permissions, trigger, AstrBot's provider switch and selected model, in that order. Keep the scope narrowed to the requested target.
- `aw jobs` reads job metadata without loading the skill catalog. `skipped` means no reply was attempted. `completed` means the platform accepted the reply. Confirm receipt separately. Only the dashboard owner can clear memory. Use `aw cancel JOB_ID` only for the requested active job. A stopped job cannot undo previous tool calls. For uncertain delivery, inspect the actual destination if authorized. Never repeat an uncertain delivery automatically.

## Evaluate a draft

Supply a single JSON object on stdin. Use synthetic text first.

```sh
echo '{"rule":{"platform_id":"demo","session_id":"room","mode":"mention"},"text":"Hello","mentioned":true}' | aw preview
```

Repeat without the mention and, if relevant, with a denied `sender_id`, `private`, `quoted` or a keyword. Preview evaluates one supplied rule. It never invokes a model or sends a message. An `aware` or `chat` outcome still needs a live model decision.

When the user authorizes model use, `aw test` accepts `rule`, `text` and an optional `private` boolean to select the default persona for a direct chat. Set an explicit `rule.provider_id`. It exercises the model and persona in isolation without history, tools or chat delivery. This may consume quota. Compare the same synthetic prompt before and after changing one variable. A successful sample does not establish delivery or tool readiness.

## Change only the requested settings

- For instruction-only tuning use `aw tune` with exactly `revision`, `platform_id`, `session_id` and `instructions`. Supply the current revision and exact existing target. Preserve the user's tone and all unrelated constraints. Keep permissions out of prompt text.
- To change capabilities, edit the latest `aw show` object in memory and pass `revision`, `enabled` and the complete `rules` array to `aw apply`. Set `enabled` explicitly on each rule. Preserve unrelated rules, switches, provider IDs, sender restrictions and all unrequested fields. Never turn a one-chat change into a wildcard. Skills supply instructions. Tools grant actions and require separate selection.
- Use `aw add-provider` for an explicitly selected endpoint and model. It needs plugin and provider scopes and a separate `PROVIDER_API_KEY_FILE` or injected `PROVIDER_API_KEY`. Supply `id`, `api_base`, `model` and optionally `type` and `image_model`. Supported types are `openai_chat_completion`, `openai_responses` and `googlegenai_chat_completion`. Verify the endpoint with the owner before transmitting credentials. Use the dashboard for personal subscriptions.
- Read back the revision and changed fields. On 409, fetch fresh settings and reconcile the requested change. On an ambiguous result, check state before attempting another write. Report the exact tests performed and any remaining account, device or delivery checks.
