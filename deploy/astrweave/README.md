# AstrBot with AstrWeave Assistant · 星织助手

## 第一次安装？把下面这段话发给 Antigravity

点代码框右上角的复制按钮，把整段发给 **Antigravity**。不需要提前知道 NAS 型号、IP 地址或 Docker 是什么。最好在准备安装的电脑上打开 Antigravity。用 NAS 的话，也可以从同一局域网里的电脑开始。

**第一次的目标是让一个测试会话能正常回复。** 你可以先装好后台再决定接哪个账号。密码、密钥和授权码都在对应页面自己填写。扫码前请确认手机上显示的是你要接入的账号。

```text
我不懂技术。请用中文一步一步带我安装 AstrBot 和星织助手。
我可能有 NAS，也可能只有一台平时不关机的电脑。请先帮我选设备。

请先读这个分支的「给安装向导的五个步骤」和「给安装向导的操作细节」。
https://raw.githubusercontent.com/lazyalex616/AstrBot/astrweave-bundle/deploy/astrweave/README.md
若链接打不开，请从 GitHub 的 lazyalex616/AstrBot 仓库切换到
astrweave-bundle 分支，读取 deploy/astrweave/README.md。不要装默认分支。

先只读检查你能访问的设备，别默认装在当前电脑上。每次只问我一个问题。
能帮我做的就直接做，需要我操作时告诉我点哪里、成功后会看到什么。
确认方案后再独立安装，保留原有服务和数据，不把后台开放到公网。
给我能点开的后台地址。先接一个 AI，再接微信或 WhatsApp 中的一个。
我自己在对应页面登录和扫码。不要让我把密码、密钥或授权码发到聊天里。
先用草稿预览，只在我同意后才消耗额度、开启自动回复或测试真实收发。
只测试我指定的一个会话。最后教我暂停回复、换模型和调整说话风格。

现在请从选设备开始。如果你看不到我的设备，就问我家里平时有哪些设备一直开着。
```

### 给安装向导的五个步骤

请结合 [Agent 操作手册](skills/astrweave/SKILL.md) 逐步协助用户。

- 每次只讲当前一步。告诉我你查到了什么、建议选什么、我会看到什么。能在授权范围内自己检查和操作的就直接做。需要我选择、登录或扫码时只问一个问题，等我完成后再继续。别一次扔给我一串命令。
- 一开始只做只读检查，先确认你能操作的是哪台设备。不要把运行 Antigravity 的电脑直接当作安装目标。不能访问我的设备时，按实际界面告诉我下一步点哪里。不要向我索要密码、API Key、Cookie、二维码、授权码或回调网址。

#### 第一步，帮我选机器

先确认我有没有一台通常不关机的 NAS 或电脑。如果我不知道，教我找到系统或型号。能自动识别的部分请查出来。检查系统、处理器架构、可用内存和磁盘、是否经常休眠、Docker 和 Compose 是否能用、是否已装 AstrBot、6185 端口是否被占用。有多个选择时，推荐一台并解释原因。没有合适设备就停在选机这一步。我也可以选择只装后台，稍后再接账号。

这个整合包目前以 Linux amd64 容器为目标。优先选择能运行它的 x86-64 NAS 或 Linux 电脑。Windows 或 Mac 要确认 Docker 能运行 Linux 容器。ARM NAS 和苹果芯片 Mac 不能直接当成已验证的原生环境。若兼容性不确定，先找更合适的主机，或讲清模拟运行的限制再让我选。安装软件、变更系统设置或重启前说清影响，先征得我同意。

#### 第二步，独立安装

等我确认设备和方案后再开始。只使用 lazyalex616/AstrBot 的 astrweave-bundle 分支和根目录的 compose.astrweave.yaml。不要使用默认 master、仅含 WhatsApp 的分支或普通 AstrBot 的 Compose 文件。

构建或导入前先查同名项目、数据卷、镜像标签和端口。如果发现冲突，先停下，按文档给我独立部署的选择。新实例不会自动继承原来账号、机器人和配置。不要删除、覆盖或接管已有服务。不要向公网开放管理后台，不要做路由器端口转发。

如果已有可信的 astrbot-astrweave.tar，核对来源后导入，用 --no-build 启动。只有源码就按本页命令从该分支完整构建，不要只下载一个 YAML 就尝试构建。

装在当前电脑上就给我可点击的本机地址。装在 NAS 或另一台电脑上时，默认端口只绑定那台机器自己的 127.0.0.1。请用已有的安全访问方式或帮我建立本地 SSH 隧道，验证我这台电脑能打开，再发给我正确链接。没有可用通道就讲清下一步，不要把 NAS 的 localhost 当成我的。

确认容器健康、数据能持久保存，教我在本机私下查看首次登录信息、修改密码。登录后带我进入“扩展功能 → 星织助手”。看不到入口时检查分支、镜像、插件是否加载和启用。新实例保持助手总开关关闭。如果打开后发现助手已在运行，先确认是不是进了旧实例，别动原来的开关。

#### 第三步，只接一个 AI

问我想用 ChatGPT、Gemini，还是已有的 API。不要假设我已经有订阅、API 余额或开发者账号。解释订阅和 API 费用的区别，不要自动购买或换成付费接口。

ChatGPT 或 Gemini 从星织助手的“连接”进入，我自己在官方页面登录并按页面提示完成授权。API 从 AstrBot 的“模型提供商”添加，我自己填入密钥。确认“模型”页能选到对应模型。在我同意使用额度后，从工作台“测试助手”选一条预置的停用规则，临时选择模型，用“请只回复测试成功”试用一次，不保存草稿。没有合适的规则可以留到第五步再试。不要把模型显示在列表里当作调用成功。

#### 第四步，只接一个聊天账号

问我先用个人微信还是 WhatsApp。告诉我会关联哪台设备。已有机器人时先检查能否沿用，避免同一账号重复登录或两个机器人一起回复。新账号从“连接”选对应平台，我自己扫码。WhatsApp 用手机的“已关联设备 → 关联设备”。等后台显示在线，再确认能收到一条经我同意的测试消息。

#### 第五步，先试再启用

在“会话规则”里选一个我允许的测试私聊或测试群。请从实际收到的测试事件确认平台实例 ID 和会话 ID，找不到就继续排查，不要猜，也不要开星号通配规则。新规则先选“被提及”，明确选择模型。第三步没做模型试用的话，在我同意后先补测一次。群聊先留空关键词，私聊收到消息会直接触发。先不开主动参与、长期记忆、绘图和额外工具。

保持助手总开关关闭，只在未保存的草稿里打开“启用规则”。点“预览触发”，群聊先勾选“被 @”测一次，再取消勾选测一次。前者应触发，后者应保持安静。私聊则勾选“私聊”验证。预览不会调用模型。“试用回复”会调用模型，但不会发到聊天里。

检查其他已启用规则和原有机器人，告诉我打开总开关后哪些会话会受到影响。只有我明确同意后，才保存启用目标规则、打开总开关并做真实收发测试。确认只回复一次，群内普通闲聊不会误触发。未获同意就停在预览状态。

#### 最后，请用中文留下四样东西

我能直接点击的后台入口、已经验证成功和仍未验证的部分、怎样暂停或恢复回复、以后怎样换模型和调人格。告诉我机器休眠或断电会有什么影响。遇到失败时保留现状，告诉我卡在哪一步和最小的下一步，不要反复扫码、发消息、重装或清空数据。

### 接入后常用的入口

| 想做什么 | 在哪里操作 |
| --- | --- |
| 看接入状态 | AstrBot 左栏「扩展功能 → 星织助手 → 连接」 |
| 只让一个群停下来 | 「会话规则」中停用该群的具体规则并保存。保留这条停用规则能防止它落入通配规则 |
| 暂停星织助手的全部回复 | 关闭星织助手右上角的助手开关，保留插件启用状态。其他 AstrBot 插件有自己的开关 |
| 改说话风格 | 在 AstrBot「人格设定」编辑人格，在星织助手「会话规则」选中它，或只改该会话的「会话指令」 |
| 查看统计或安装插件 | AstrBot 左栏「数据与日志 → 统计」或「插件 → 插件市场」 |

### 给安装向导的操作细节

| 当前情况 | 确认后再进行下一步 |
| --- | --- |
| 本地常开电脑 | 用 `docker context show` 和 `docker info --format '{{.OSType}}/{{.Architecture}}'` 核对 Docker 实际目标，用 `docker compose version` 核对 Compose。Windows 上的 Docker 引擎要能运行 Linux 容器。休眠期间助手无法处理新消息 |
| 远程 NAS | 先确认是否有已获授权的管理连接。能通过现有 SSH 或 NAS 管理界面操作时再部署。只能导入镜像的 NAS，可以在兼容的电脑上构建后用 `docker save` 导出，核对哈希后传到 NAS。没有主机访问权时先指导用户找到容器管理页面，不要猜厂商菜单 |
| 已有服务 | 先查 `docker compose ls`、`docker ps -a`、`docker volume ls`、`docker image ls` 和主机监听端口。Compose 的 `-p` 能隔离项目及默认卷名，无法隔离同名镜像。已有不同的 `astrbot-astrweave:local` 时不要直接导入覆盖。可以在另一个 Docker 引擎构建，或用独立 Compose 覆盖文件指定不同镜像名后从源码构建 |
| 已有镜像包 | 在没有标签冲突的前提下执行 `docker load -i astrbot-astrweave.tar`，然后在配套 YAML 所在目录运行 `docker compose -f compose.astrweave.yaml up -d --no-build`。有完整源码才使用下方的 `--build` 路线。不要两种方式都启动 |
| NAS 已启动，电脑打不开 | 有已验证的 SSH 连接时，在浏览器所在电脑运行 `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:16185:127.0.0.1:6185 NAS_ALIAS`。将 `NAS_ALIAS` 换成真实连接名。前一个端口必须在电脑上空闲，后一个端口应与 NAS 端实际映射相符。保持隧道运行，再打开 [本机转发入口](http://127.0.0.1:16185/)。关闭隧道只断开管理页面，不会停止 NAS 上的助手 |
| 只看到原版后台 | 在「插件」里检查 `astrbot_plugin_astrweave` 是否加载并启用，再打开「扩展功能 → 星织助手」。容器健康仅说明后台响应。先核实插件视图、实际模型调用、入站消息，最后才验证授权的出站回复 |
| 找不到会话 ID | 只检查刚才那条获准的测试事件。星织助手使用平台实例 ID 加群 ID，私聊用会话 ID。不要填群昵称、平台类型或整个统一消息来源字符串。缺少目标 ID 时停在试用阶段 |

若需通过 CLI 调试，先读 [Agent 操作手册](skills/astrweave/SKILL.md)。普通用户可以只用网页，不需要为安装向导创建 API Key。界面里的 ChatGPT 和 Gemini 属于个人授权接入，登录、模型和工具可用性取决于实际账号。外部 Agent 需要先以 AstrBot 对话提供商的形式接入，单独安装一个 Agent 客户端不会自动出现在模型列表里。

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
