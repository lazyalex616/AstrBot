---
name: astrweave
description: Configure, debug and tune AstrWeave Assistant (星织助手) on AstrBot using the aw CLI. Use for platform routing, persona and model selection, trigger previews, tools, memory, drawing and stuck jobs.
---

# AstrWeave operations

Use `aw` in the bundle, or `python deploy/astrweave/aw.py` with httpx from the checkout. The server defaults to loopback port 6185. For a remote instance, set `ASTRBOT_URL` to its verified HTTPS origin. Read an AstrBot key with plugin scope through `ASTRBOT_API_KEY_FILE` or an injected `ASTRBOT_API_KEY`. Keep secrets, chats and personal identifiers out of transcripts. Pairing uses the dashboard owner's browser. Never request cookies, QR payloads, approval codes or callback URLs in chat.

## Diagnose first

- Run `aw doctor` and verify the intended instance, enabled state, revision, platform and provider IDs. Loaded IDs establish registration only. The owner dashboard shows connection state.
- Read `aw show` privately for the exact rule, provider details, personas, active skills and tools. A target combines the platform **instance** ID with a group ID or private session ID. An exact rule wins even when disabled. A wildcard covers other conversations on one instance. A deny takes precedence over an allow.
- To investigate silence, check the global switch, plugin activation, platform, exact rule, sender permissions, trigger, AstrBot's provider switch and selected model, in that order. Keep the scope narrowed to the requested target.
- `aw jobs` shows bounded job metadata. Use `aw cancel JOB_ID` only for the requested active job. A stopped job cannot undo previous tool calls. For uncertain delivery, inspect the actual destination if authorized. Never repeat an uncertain delivery automatically.

## Evaluate a draft

Supply a single JSON object on stdin. Use synthetic text first.

```sh
echo '{"rule":{"platform_id":"demo","session_id":"room","mode":"mention"},"text":"Hello","mentioned":true}' | aw preview
```

Repeat without the mention and, if relevant, with a denied `sender_id`, `private`, `quoted` or a keyword. Preview evaluates one supplied rule. It never invokes a model or sends a message. An `aware` or `chat` outcome still needs a live model decision.

When the user authorizes model use, `aw test` accepts only `rule` and `text`. Set an explicit `rule.provider_id`. It exercises the model and persona in isolation without history, tools or chat delivery. This may consume quota. Compare the same synthetic prompt before and after changing one variable. A successful sample does not establish delivery or tool readiness.

## Change only the requested settings

- For instruction-only tuning use `aw tune` with exactly `revision`, `platform_id`, `session_id` and `instructions`. Supply the current revision and exact existing target. Preserve the user's tone and all unrelated constraints. Keep permissions out of prompt text.
- To change capabilities, edit the latest `aw show` object in memory and pass `revision`, `enabled` and the complete `rules` array to `aw apply`. Preserve unrelated rules, switches, provider IDs, sender restrictions and all unrequested fields. Never turn a one-chat change into a wildcard. Skills supply instructions. Tools grant actions and require separate selection.
- Use `aw add-provider` for an explicitly selected endpoint and model. It needs plugin and provider scopes and a separate `PROVIDER_API_KEY_FILE` or injected `PROVIDER_API_KEY`. Supply `id`, `api_base`, `model` and optionally `type` and `image_model`. Supported types are `openai_chat_completion`, `openai_responses` and `googlegenai_chat_completion`. Verify the endpoint with the owner before transmitting credentials. Use the dashboard for personal subscriptions.
- Read back the revision and changed fields. On 409, fetch fresh settings and reconcile the requested change. On an ambiguous result, check state before attempting another write. Report the exact tests performed and any remaining account, device or delivery checks.
