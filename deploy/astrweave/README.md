# AstrBot with AstrWeave Assistant · 星织助手

Use the stock AstrBot WebUI and add a conversation policy plugin. The [Rust WhatsApp client](../../clients/whatsapp/README.md) and [platform plugin](../../extensions/astrbot_plugin_whatsapp_rust/README.md) also work separately. All changes are additive. The fork's `master` stays available for upstream synchronization. The `feat/whatsapp-rust` branch contains only the client and platform plugin. Use `astrweave-bundle` for the assistant, packaging and Agent tools.

## Install on Linux x86-64

From a checkout of this branch with Docker Compose v2, use a fresh named volume. Choose another port through `ASTRWEAVE_PORT` if 6185 is taken. Avoid mounting an existing AstrBot installation or any desktop profile into this build.

```sh
git clone --branch astrweave-bundle --single-branch https://github.com/lazyalex616/AstrBot.git
cd AstrBot
docker compose -f compose.astrweave.yaml up -d --build
docker compose -f compose.astrweave.yaml ps
```

For an existing local image archive, load it and use the same Compose file with `--no-build`. With only the archive, use the following commands instead.

```sh
docker load -i astrbot-astrweave.tar
docker run -d --name astrbot-astrweave -p 127.0.0.1:6185:6185 \
  --restart unless-stopped -v astrweave-data:/AstrBot/data astrbot-astrweave:local
```

Open [AstrBot](http://127.0.0.1:6185/) on the Docker host. Check the first-start banner privately in the container logs for the generated dashboard credentials, then change the password. A mounted secret file specified by `ASTRWEAVE_INITIAL_PASSWORD_FILE` can supply the initial password instead. For remote access use a trusted HTTPS reverse proxy or a secure local tunnel. Keep the single exposed port restricted. The local WeChat API listens only on container loopback. Set `ASTRWEAVE_WECHAT=0` to leave the WeChat helper off.

The volume stores chat profiles, readable history and media, provider settings, session credentials and plugin state. Keep it private. The image installs bundled plugins as real directories so that AstrBot can serve their views. It rejects pre-existing unmanaged plugin directories and detects local conflicts during upgrades. Avoid dashboard auto-updates for bundled components. Rebuild with reviewed dependency updates.

## Open the assistant

1. Choose **Extensions → 星织助手** or the view icon on the installed plugin. The [assistant view](http://127.0.0.1:6185/#/plugin-view/astrbot_plugin_astrweave/assistant) lives in the normal WebUI. The plugin uses Vue 3, TypeScript, Vite and Vuetify with the AstrBot view bridge.
2. Under **连接**, pair a personal WeChat or WhatsApp account. Use a separate linked device for the desktop client. Existing AstrBot bots remain manageable in **Platforms**. A loaded connector or model still needs a live account check.
3. Create one or more providers under **Providers**, or sign in with a supported personal account in **连接**. Choose a model for new rules. ChatGPT uses [OpenAI's public sign-in flow](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) and the [Responses API](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference). Copy the full loopback callback URL from the authorizing browser directly into the owner view. Gemini uses [Antigravity ACP](https://github.com/sl251/astrbot_plugin_antigravity_acp) and Google's CLI. Paste the official one-time code only into the owner view. The plugin uses the account's advertised model list. Availability and supported tools depend on the account. API keys, subscriptions and their quotas are separate.
4. Under **会话规则**, set a platform instance and exact group or private session ID. Choose a persona, model, instructions, members and capabilities. Start with mentions and a narrow allow list. Use **预览触发** to check routing. **试用回复** submits a text sample to the provider without tools or chat delivery and may consume quota.
5. Save and enable the intended rule, then turn on the assistant. The assistant starts off with disabled wildcard rules for `aw_wechat` and `aw_whatsapp`. Other instances keep AstrBot routing until matched. Disabling or removing the plugin itself can restore upstream replies. Stop paired platforms before uninstalling the assistant if silence is required.

## Behavior and limits

- Direct requests include private messages, mentions, replies to the account and configured keywords. An exact rule overrides its platform wildcard. Denied senders stay excluded. The optional aware mode uses two model checks, and proactive mode waits for quiet. Both limit unsolicited turns. More model checks can consume additional quota.
- Consecutive fragments from a single sender can be combined for 650 ms, up to eight parts. Quoted images take priority. Tool and skill choices also respect active AstrBot capabilities and persona restrictions. Explicit drawing requests can use a compatible provider with drawing enabled, including `/draw a red kite`. An API-based image provider may require its own image model and quota.
- Optional memory keeps up to 1,000 text entries per room and policy context. The bridge supports selective clearing. Delivery claims expire after 30 days. Recall handling depends on platform events. Stop jobs under **任务**. Cancelling a job cannot undo a tool action or a send already accepted by a network.
- The desktop client covers chat, groups, attachments, history, search, replies, reactions and local organization. See its [limits](../../clients/whatsapp/README.md#verification-and-limits) before pairing. Real-device interoperability, personal sign-in, quotas and actual delivery require separate testing.
- This repository contains general-purpose rules and integrations only. It ships without private business workflows, account data or preconfigured chats.

## Agent and developer workflows

Use [the Agent skill](skills/astrweave/SKILL.md) with the `aw` CLI inside the image or [aw.py](aw.py) with Python and httpx. The image includes the skill under `/opt/astrweave/skills/astrweave`. Inject credentials only into the CLI process. The dashboard owner's personal login stays outside the Agent API.

```sh
aw doctor
echo '{"rule":{"platform_id":"demo","session_id":"room","mode":"mention"},"text":"Hello","mentioned":true}' | aw preview
aw jobs
```

Build the plugin view with pnpm in `extensions/astrbot_plugin_astrweave/webui` using `pnpm install --frozen-lockfile` and `pnpm build`. The checked-in assets under `views/assistant` allow installation without Node. To run offline checks from the repository root with AstrBot's development dependencies installed, use the commands below.

```sh
python -m pytest -o addopts="" extensions/astrbot_plugin_astrweave/tests extensions/astrbot_plugin_whatsapp_rust/tests deploy/astrweave/tests
docker run --rm --network none --tmpfs /AstrBot/data:rw,mode=0700 \
  -e TESTING=true -e ASTRBOT_TEST_MODE=true astrbot-astrweave:local --check
docker run --rm --network none --tmpfs /AstrBot/data:rw,mode=0700 \
  -e TESTING=true -e ASTRBOT_TEST_MODE=true -e ASTRWEAVE_FIXTURE=1 \
  --entrypoint python astrbot-astrweave:local /opt/astrweave/verify.py
```

The fixture runs the plugin loader and ASGI dashboard in process. It verifies authentication, views, settings, conflict detection, routing previews and connector registration, suppressing network listeners and real platform tasks.

## Components

The [Dockerfile](../../Dockerfile.astrweave) pins the AstrBot 4.30.5 runtime, [WeChat Native](https://github.com/neozhu/astrbot-plugin-wechat-native) 0.4.30, [agent-wechat](https://github.com/thisnick/agent-wechat) 4.16.0, [Antigravity ACP](https://github.com/sl251/astrbot_plugin_antigravity_acp) 0.16.0 and Google Antigravity CLI 1.6.4. The Rust client uses [whatsapp-rust](https://github.com/oxidezap/whatsapp-rust) 0.9.0. See the [repository license](../../LICENSE). Each external component retains its own license or service terms. The build downloads the official Google binary for local use. This project is independent of the messaging platforms.
