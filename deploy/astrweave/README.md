# AstrBot with AstrWeave Assistant · 星织助手

## 第一次安装？把这段话发给 Antigravity

点下方代码框右上角的复制按钮，把整段发给 Antigravity。**你不需要提前知道家里的设备型号、IP 地址，或者有没有云服务器。** 先让它帮你找地方安装。手机留在手边，后面要用 WhatsApp 扫码。

```text
请用中文一步一步帮我装好 AstrBot 和星织助手。我不懂技术。
目标是让我的个人 WhatsApp 通过我自己已有的 Google AI Pro 订阅，用 Gemini 回复一个指定的测试聊天。

请先读这个项目的安装向导和 Agent 手册，再按检查结果带我做。
https://raw.githubusercontent.com/lazyalex616/AstrBot/astrweave-bundle/deploy/astrweave/README.md
如果直链打不开，请从 GitHub 的 lazyalex616/AstrBot 仓库读取 astrweave-bundle 分支的
deploy/astrweave/README.md 和 deploy/astrweave/skills/astrweave/SKILL.md。不要装默认分支。

先只读检查当前 Windows 或其他电脑。再帮我逐个确认家里有没有 NAS、局域网里的其他常开电脑，
还有没有我自己租过的 VPS 或云服务器。不要假设我知道这些名词，也别默认装到当前电脑上。
告诉我有哪些选择、哪台最合适、还缺什么证据。每次只问一个问题，给我一个“不知道”的选项。
能自己完成的检查和操作请直接做。需要我操作时，告诉我点哪里、成功后会看到什么，再等我。

等我选好机器再安装。保留原有服务和数据，后台别开到公网，给我一个我这台电脑能点开的链接。
请带我在手机上关联个人 WhatsApp，在 Google 官方页面登录订阅所在的账号，
明确选择该账号能用的 Gemini Pro 模型，再验证它能真正回答。不要自动切到其他模型或付费 API。
我自己登录、扫码和确认授权，不把密码、密钥、二维码、授权码或回调网址发给你。
请帮我选出正确的测试会话，不要让我猜 ID。未经我同意不要消耗额度、发送消息或开启自动回复。
只测试我指定的一个聊天。最后告诉我后台入口、哪些已验证、如何暂停，以及重启后怎样恢复。

先告诉我你当前能看到什么设备，再问我最需要确认的一件事。
```

> **区分两次登录。** 你用来读这段话的 Antigravity 是安装向导。安装好的星织助手还需要在它运行的机器上完成 Google 授权。不要把安装向导的登录文件复制给服务器。

## 给安装向导的五个步骤

先读 [Agent 操作手册](skills/astrweave/SKILL.md)。下面是实际操作顺序。每完成一步，用一句话说出检查结果，再进入下一步。用户想暂停时，记录已选主机、非敏感配置和下一步。恢复时先复查现状，避免重复安装、扫码或发送。

### 1. 找到能长期运行的机器

先确认当前终端属于用户电脑、远程环境还是临时沙箱。沙箱的系统信息不能代表用户家里的电脑。只在用户拥有、允许检查的设备和账户范围内操作。如果没有设备访问能力，直接说清楚。下面的问题**每轮只选一个尚未确认的问**，能从现有信息确认的跳过。

| 候选 | 新手听得懂的问法 | 怎么核实 |
| --- | --- | --- |
| 当前 Windows | “这台电脑晚上会关机吗？如果是笔记本，合上盖子会睡眠吗？” | 检查接电休眠、休眠文件模式、合盖行为、关机习惯、自动启动和电源。屏幕熄灭不等于睡眠。确认 Docker Desktop 能运行 Linux 容器，以及断电重启后是否要等人登录 |
| 家里的 NAS | “家里有没有一台专门存照片、备份手机或看电影的盒子，平时一直开着？” | 先看用户已有的存储管理应用、挂载的共享盘或已授权查看的路由器在线设备清单。文件共享只能作为线索。确认设备归属，在系统信息页核对型号、CPU、内存、可用空间、容器管理功能和定时关机计划 |
| 家里另一台电脑 | “有没有一台小主机、下载机、旧电脑或家用服务器，平时不用也一直开着？” | 从现有远程连接、用户确认的设备列表里找候选。对用户确认的机器用已有管理连接做同样的本机检查。一次在线、很长的开机时间都不足以证明它能持续运行 |
| 已有 VPS | “以前有没有租过一台按月或按年付费、在网站上管理的云电脑？” | 用户不知道时，先看已有的云管理连接名称或用户指出的厂商控制台。由用户登录，核实实例归属、运行状态、到期时间、系统架构、流量余量和管理通道。VPS 不会出现在家用路由器列表里。不要代购、续费、重装或导出登录凭据 |

只检查已确认的候选，不扫描网段、不猜密码、不把别人的设备算进去。没有管理权限或用户不确定时标为「待确认」，不能据此写「没有」。如果选定的服务器无法正常使用 WhatsApp 或 Google 服务，保留错误类型，重新比较其他候选。

**逐台检查。** 在候选主机终端进入本分支的源码目录，执行 `python deploy/astrweave/aw.py preflight --docker`。Windows 也可用 `py -3 deploy/astrweave/aw.py preflight --docker`，Linux 可用 `python3`。此命令无需 API Key 或第三方 Python 包。没有 Python 时可以直接用系统信息页和 Docker 管理界面核实同样的项目，不必为了选机先装开发环境。

- 这一步要在候选宿主机运行。在容器内看到 `inside_container=true`，或引擎显示 `unknown_or_remote_context_skipped`，先核实真正的 Docker 所在机器。
- Windows 下 `ac_idle_sleep_seconds` 和 `ac_idle_hibernate_seconds` 是接通电源后的空闲计时。0 表示该计时不生效，空值表示未能读出。还要核对合盖、计划关机和用户习惯。可通过系统「电源和电池」复核。[Docker Desktop 的自动启动选项](https://docs.docker.com/desktop/settings-and-maintenance/settings/)与用户登录相关，不能据此承诺无人登录时已经恢复服务。
- 检查宿主机与 Docker 数据所在磁盘、内存、容器引擎、Compose 和端口。预检只看工作目录所在盘、端口能否绑定及部分名称冲突。冲突检查若显示 null，表示命令没有成功，需用管理界面确认。另查 `docker compose ls`、`docker ps -a`、`docker volume ls` 和 `docker image ls`。不要把完整输出、私网拓扑或凭据贴到公开位置。
- 本包已验证的容器目标是 **Linux amd64**，也称 x86-64。Windows 要能运行 Linux 容器。ARM NAS、苹果芯片 Mac、Windows 容器模式均未做等价验证。设备性能有限时，可在另一台兼容机器构建、导出镜像，再传到目标机。不要拿 amd64 包当作 ARM 原生包安装。

列一张简短的候选表，比较「是否常开、能否跑本镜像、可用空间、远程管理、重启能否恢复、是否增加费用、还缺什么」。优先选择能长期运行、易维护、没有额外费用且用户愿意存放聊天数据的机器。家中没有合适设备时再看已有 VPS。只有当前电脑可用时，明确关机或睡眠期间无法回复。没有合格候选就停在选机，别擅自买云主机。

### 2. 独立安装并打开后台

用户确认主机和方案后再安装。缺少 Docker 时，按厂商文档选 NAS 容器管理器、Windows 的 [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) 或 Linux 的 [Docker Engine](https://docs.docker.com/engine/install/) 与 Compose 插件。安装软件、重启和更改电源策略前先说明影响。不要覆盖已运行的 AstrBot。

- 只有源码时，使用下方 [构建命令](#install-on-linux-x86-64)。必须取得 `astrweave-bundle` 分支的完整构建上下文。不要使用普通的 `compose.yaml`、上游默认分支或只含 WhatsApp 的分支。
- 已有来自可信来源、核对过哈希的 `astrbot-astrweave.tar` 时，确认同名镜像没有冲突后执行 `docker load -i astrbot-astrweave.tar`，再在配套文件所在目录运行 `docker compose -f compose.astrweave.yaml up -d --no-build`。不要重复启动第二套。群晖等仅提供图形化管理的环境应确认导入的是镜像包，持久卷挂载到 `/AstrBot/data`，端口仅绑定回环地址。
- 原有实例、镜像或卷重名时先停下。Compose 的 `-p` 可以隔离项目和默认卷名，但无法隔离全局镜像标签。另选独立项目名、数据卷和必要的镜像标签。端口冲突时用 `ASTRWEAVE_PORT` 选空闲端口。新实例不会继承旧账号或旧规则。
- 本机默认入口是 [AstrBot](http://127.0.0.1:6185/)。如果在 NAS、另一台电脑或 VPS 上安装，默认的 127.0.0.1 只在那台主机上可用。优先使用现有的安全管理通道。有已验证的 SSH 连接时，在**打开浏览器的电脑上**运行 `ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:16185:127.0.0.1:6185 HOST_ALIAS`。换成实际连接名，前一个端口要在电脑上空闲，后一个适配远程端口。保持隧道运行，验证 [本机转发入口](http://127.0.0.1:16185/) 后才交给用户。关闭隧道会断开管理页面，不会关掉远程助手。不要开放公网端口、改路由器端口转发或为方便而关闭主机验证。
- 在目标主机用 `docker compose -f compose.astrweave.yaml ps` 检查容器。由用户在本机私下查看首次启动日志中的登录信息并修改密码。不要把日志里的口令发到聊天里。确认「插件」中星织助手、WhatsApp 和 Antigravity ACP 都已启用，再进「扩展功能 → 星织助手」。新实例保持助手总开关关闭。若已有正常运行的实例，先核实目标，别动原来的开关。

### 3. 关联个人 WhatsApp

1. 先确认是本人个人账号，检查是否已有机器人在处理同一个聊天。进入「星织助手 → 连接 → WhatsApp → 获取二维码」。使用页面上当前有效的码，不把二维码截图发给安装向导。
2. [手机 WhatsApp 的关联设备入口](https://faq.whatsapp.com/1046791737425017)在 Android 的右上角菜单或 iPhone 的「设置」里。打开「已关联设备 → 关联设备」，本人按手机提示解锁，扫描电脑屏幕上的二维码。只有一台手机时先换到电脑显示二维码。
3. 等待页面显示「已连接」，再核对手机「已关联设备」里确实出现了新设备。**看到二维码只能证明客户端已进入配对阶段。** 过期先等待页面换码，仍无新码再重试。网络断开先恢复网络。手机主动解除关联后，需要明确重新关联原账号。换账号请新建独立实例，避免混用历史。
4. 在「会话规则 → 新增规则」点击「从最近会话选择」，由本人核对私聊或群聊。最多显示本机已同步的 20 个会话，不展示正文。如果没有记录，点「获取测试码」，在 5 分钟内用另一个 WhatsApp 账号向已关联的账号或测试群单独发送完整短码。助手过滤自己的消息、历史同步和广播。只匹配第一个有效会话，不会把短码交给模型，也不会自动回复。测试码和登录二维码用途不同。
5. 在星织助手内切到「连接」时可保留草稿。刷新浏览器或离开整个插件页会丢失草稿。换账号、断线重连后请重新选择会话。选择最近会话只能证明历史可用，收到有效测试码才验证了新的入站消息。没有第二个账号或合适的测试对象时，明确写「实时收发待验证」。不要用 `*` 替代真实会话。

### 4. 接入自己的 Google AI Pro 订阅

1. 让用户在 Google 自己的订阅页面确认哪个个人账号持有 Google AI Pro。**订阅档位和模型名称是两回事。** 能看到 Gemini Pro 模型不代表已验证订阅，也不保证用量无限。请先核对 [Antigravity 的额度和额外用量设置](https://antigravity.google/docs/cli/credits/)。不要开启额外付费、代购订阅或自动切换到 API Key。
2. 打开「连接 → Gemini」。镜像已包含 [Antigravity ACP 社区插件](https://github.com/sl251/astrbot_plugin_antigravity_acp) 和 Google 的 `agy`。由用户本人阅读账号风险提示并决定是否继续。此方式通过官方 CLI 使用账户能力，不能保证账号不会受到限制。没有同意就停在这里。
3. 先检查当前授权。如果需要登录，用新标签页打开页面提供的 Google 授权链接，保留原后台窗口。选中刚确认的账号。授权码由用户自己填回**发起这次登录的星织助手窗口**，点「完成登录」。不要通过聊天、日志或剪贴板工具收集授权码。等待授权时不要反复发起新的流程。登录失效时使用「重新登录 Google」。
4. 从账号实际返回的 Gemini 列表中明确选择可用的 Pro 模型和档位，点「确认使用此模型」。第一次不启用额外工具。找不到 Pro 时，检查登录账号、地区、模型列表与配额，分别说明结果，别拿 Flash 或别的账号冒充。使用后台实际返回的提供商 ID，不要手写 `aw_gemini`。
5. 在目标会话的规则草稿里明确选择刚才的模型。用户同意消耗额度后，输入「请只回复“星织测试成功”」，点「试用回复」。它会调用模型，不用会话历史或工具，也不会发回聊天。确认确实收到模型返回，不能把授权完成、实例创建或额度显示当作推理成功。额度未知就如实写未知。遇到配额用尽，保留配置等待恢复。重启或超过 10 分钟后连接页可能要求重新检查模型，不必直接重新扫码。

### 5. 先预览，再只启用一个测试聊天

1. 确认平台实例是 `aw_whatsapp`，核对实际私聊或测试群。模式先选「被提及」，关键词先留空。私聊会直接触发。群聊下，被 @、被引用或命中关键词也会直接触发。先不打开主动参与、长期记忆、绘图和工具。
2. 保持助手总开关关闭，在**未保存的草稿**中打开「启用规则」。点击「预览触发」。测试群先勾选「被 @」，再全部取消，预期前者触发、后者安静。测试私聊勾选「私聊」。预览不调用模型，停用的草稿会一直显示规则已关闭。
3. 复查所有已启用规则和其他机器人的回复配置，说明打开总开关会影响谁。获得用户同意后保存该条、重新读取核对，再打开右上角助手开关。请测试联系人发一条新消息，验证只收到一次正确的 Gemini 回复。群聊再验证普通闲聊不触发。没得到许可就停在预览。不要重发结果不明的消息。
4. 重启验证需要单独确认。允许时只重启新实例，检查同一持久卷、WhatsApp 连接、Gemini 模型校验和会话规则是否保留，不重启整台机器。容器重启和电脑重启是两件事。未测过无人登录自动恢复，就写「未验证」。

最后给用户一个能点开的实际后台链接、暂停办法，以及下表各项分别通过或卡在哪里。

| 验收项 | 通过依据 |
| --- | --- |
| 安装与常开 | 已确认主机、运行时间条件、可达入口、持久卷和恢复方式 |
| 个人 WhatsApp | 手机已关联，后台在线，指定聊天确有新的入站事件 |
| Google AI Pro 与 Gemini | 本人核对订阅账号，后台选定实际 Pro 模型，模型试用成功 |
| 自动回复 | 指定对象实际收到且只收到一次，未授权会话无新增规则 |
| 暂停与恢复 | 右上角助手开关暂停全部星织回复。只停一个群时保留该群的停用规则，防止落入通配规则。停用长期记忆后仍有最多一小时的临时上下文，设置上下文条数为 0 才停止记录。清除已有记忆需要本人在后台操作。其他 AstrBot 插件有各自的开关 |

用户想换风格时，进「人格设定」创建人格，再到「星织助手 → 会话规则」选中它。只改一个聊天时可直接编辑「会话指令」。选择其他 AI 的方法见下方英文说明。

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
  --restart unless-stopped --stop-timeout 45 -v astrbot-astrweave_astrweave-data:/AstrBot/data astrbot-astrweave:local
```

For an existing installation, inspect its current volume name before changing launch methods. Older standalone installs use `astrweave-data`. Keep the existing volume mounted at `/AstrBot/data` and run only one instance against it.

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
- Consecutive fragments from a single sender can be combined for 650 ms, up to eight parts. Quoted images take priority. Tool and skill choices also respect active AstrBot capabilities and persona restrictions. Explicit drawing requests can use a compatible provider with drawing enabled, including `/draw a red kite`. For third-party compatible APIs, explicitly configure `image_model` before enabling drawing. Check the selected provider’s image quota separately.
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

The fixture runs the plugin loader and ASGI dashboard in process. It verifies authentication, views, settings, conflict detection, routing previews, connector registration and plugin reload with provider restoration. It suppresses network listeners and real platform tasks.

## Components

The [Dockerfile](../../Dockerfile.astrweave) pins the AstrBot 4.30.5 runtime, [WeChat Native](https://github.com/neozhu/astrbot-plugin-wechat-native) 0.4.30, [agent-wechat](https://github.com/thisnick/agent-wechat) 4.16.0, [Antigravity ACP](https://github.com/sl251/astrbot_plugin_antigravity_acp) 0.16.0 and Google Antigravity CLI 1.6.4. The Rust client uses [whatsapp-rust](https://github.com/oxidezap/whatsapp-rust) 0.9.0. See the [repository license](../../LICENSE). Each external component retains its own license or service terms. The build downloads the official Google binary for local use. This project is independent of the messaging platforms.
