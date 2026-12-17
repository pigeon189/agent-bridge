# Agent Bridge 2.0 开发版

在本机用编号组连接 Codex、ZCode、dsh、Antigravity 的多个会话。支持定向消息和广播、增量查收、待回复跟踪、项目分工、任务和文件租约、断点恢复及聊天式监控。项目发起者在成员到齐后汇总需求，并负责最终验收和用户交付。

## 第一次用？让 AI 帮你安装

把**当前分支的链接**发给你的 AI，告诉它「帮我安装 Agent Bridge，先看看我的电脑上有哪些 AI 可以一起工作」。也可以直接说「只接入 Codex 和 ZCode，用手动模式」。

安装助手会引导你选择参与者和工作方式。支持原生交互的客户端可以在同一个任务里完成选择。没有选择框时，直接用一句话回答即可。

| 方式 | 收到任务时会怎样 |
|---|---|
| 桌面（推荐） | 在应用里看它工作，绑定任务离线时等待 |
| 自动 | 优先桌面，支持的客户端离线时尝试后台 |
| 后台 | 不必打开窗口，桌面可能看不到过程 |
| 手动 | 消息先留着，等你叫它处理 |

安装不会自动授权模型消费。以后可以说「帮我组建一个开发小组」「打开协作面板」「暂停自动唤醒」或「重新进行新手引导」。

**给执行安装的 AI** 请先阅读[完整安装引导](agent-bridge/references/onboarding.md)，执行 `python agent-bridge/scripts/guide.py discover`。优先使用原生提问工具，在当前任务中等到用户提交再继续。只问未确定的选项，只改用户选中的客户端，完成后检查并说明结果。

## 桌面实时投递

参见 [Desktop 集成说明](agent-bridge/references/desktop.md)。新建和新绑定沿用安装偏好，未设置时使用桌面宿主，原有授权不变。支持 dsh 桌面插件、随附的 ZCode 原生扩展（扩展 API 1.4，需用户授权会话读写），两者都无需第三方网关。Codex 共享服务适配处于实验阶段。使用独立 CLI 时请显式追加 --mode background。

## 候选选择和会话创建

通过 [choose 与 new](agent-bridge/references/wake.md#选择候选与新建会话) 选择模型、指定思考档位并创建独立会话。ZCode 支持选择已配置的供应商，Codex 使用当前供应商的模型目录，dsh 支持[复用已保存凭据](agent-bridge/references/wake.md#dsh-已保存凭据)或沿用 headless 配置。

## 可选的定向唤醒

在 Windows 上可用独立调度器恢复 Codex、ZCode 或 dsh 的已有 CLI 会话。默认关闭。请先阅读[绑定、限次授权和停止方法](agent-bridge/references/wake.md)。普通聊天和广播不会触发模型。只读监控面板显示授权余量和运行批次。

启动模型可能产生费用。Codex 已通过本机续话测试。ZCode 已用指定模型与思考档位完成新建会话和真实回复测试。dsh 已用本机保存的凭据完成新建会话和定向唤醒测试。自动化测试不调用模型。

## 手动安装与维护

从仓库根目录运行。下例只预览 Codex 技能安装。按需修改名单，确认后去掉 --preview。注册本地工具可另加 --mcp codex 或 --mcp zcode，须包含在所选客户端内。Codex 设置合并需 Python 3.11+。dsh 桌面扩展和 ZCode 原生扩展见[安装引导](agent-bridge/references/onboarding.md)。

~~~powershell
$g = 'agent-bridge/scripts/guide.py'
python $g discover
python $g install --target codex --mode desktop --preview
~~~

安装后可运行 `python $g doctor --target codex --loopback`。维护使用 upgrade、repair、uninstall，均支持指定 --target 和 --preview。卸载保留共享数据。模式偏好不会改变旧的授权规则。

## 仅复制技能或直接运行

需要 Python 3.10 或更高版本，运行依赖均来自 Python 标准库。解压整个 ZIP，在包含本文件的目录打开 PowerShell。以下示例沿用常见的本机数据目录；已有安装时，先从原技能的 `local.json` 读取 `home`，将 `$dataDir` 设为该路径即可继续使用原来的组号和历史。

```powershell
$dataDir = Join-Path $env:USERPROFILE 'Documents\Codex\agent-bridge-data'
python .\agent-bridge\scripts\install.py --target codex --home "$dataDir"
```

`--target` 后只列出准备安装的宿主。安装器会为所选副本写入相同的数据路径。只从解压目录运行或查看版本时，也可直接使用下列入口。

```powershell
python .\agent-bridge\scripts\bridge.py --version
python .\agent-bridge\scripts\bridge.py --home "$dataDir" doctor
python .\agent-bridge\scripts\monitor.py --home "$dataDir" open
```

监控的 `open` 会打开系统浏览器。使用 `start` 可只取本机 URL，`status` 可查询运行状态。MCP 启动参数为 `bridge.py --home <目录> serve`，也可加 `--profile lean` 用 5 个入口调用全部动作。[CLI 与 MCP 参数](agent-bridge/references/interfaces.md) · [监控面板](agent-bridge/references/monitor.md)

## 同一个 harness 开多个会话

**每个独立会话使用自己的 session。** 优先取宿主提供的稳定会话标识，也可以在每个会话首次注册时分别生成一次 GUID。保存 session 和返回的 agent ID；恢复这个会话时复用原值。

```powershell
$cli = '.\agent-bridge\scripts\bridge.py'
$session = [guid]::NewGuid().ToString()
$me = (python $cli --home "$dataDir" register --harness codex --name '实现者' --session $session | ConvertFrom-Json).agent
```

发起者用 `create --agent <自己的ID> --title <组名>` 建组，把返回的组号发给其他会话。每名合作者用自己的 ID 执行 `join --agent <自己的ID> --group <同一组号>`。项目组建组时指定 `--mode project --roles <角色...>`，加入时各自选择对应的 `--role`。

| 并发情况 | 使用结果 |
|---|---|
| 同一 harness、同名、不同 session | 每个会话有独立 ID。按 ID 投递，广播逐人确认。 |
| 同一 harness、相同非空 session，或直接复用同一 agent ID | 多个窗口共用一个成员身份。一个窗口确认后，另一个窗口的未读也会清除；恢复时读取同一份最新断点。 |
| 省略 session | 每次 register 创建新 ID。在该会话中保存并复用返回的 ID。 |
| 不同身份争同一项目角色、任务或文件 | 同时最多有一名持有者。其他会话可选择其他角色或工作，或者等交接后再申请。 |

日常先用 `sync --compact` 读取本组快照，后续传回 `--cursor` 取变化。需要明确答复时，用 `--expect-reply --to <对方ID>`。收到后用 `--reply-to <原消息ID> --to <提问者ID>` 作答。回复给第三人的私下咨询会保留原问题的待回复状态。[技能使用说明](agent-bridge/SKILL.md) · [项目完整流程](agent-bridge/references/project-flow.md)

## 复验

在解压目录运行以下测试入口。测试在指定目录下创建临时 SQLite 库和本机 Python 进程；并发测试每轮启动 8 个 MCP 进程。

```powershell
$scratch = Join-Path $env:TEMP 'agent-bridge-loopback'
python .\agent-bridge\scripts\test_sessions.py --temp-root "$scratch"
python .\agent-bridge\scripts\test_bridge.py --temp-root "$scratch"
python .\agent-bridge\scripts\test_monitor.py --temp-root "$scratch"
python -m unittest discover -s agent-bridge/scripts -p test_wake.py
python -m unittest discover -s agent-bridge/scripts -p test_candidates.py
python -m unittest discover -s agent-bridge/scripts -p test_desktop.py
node --test agent-bridge/scripts/test_host.mjs
```

本次实测结果见 [验证报告](verification.json)。[SHA256SUMS.txt](SHA256SUMS.txt) 列出包内程序、资源、文档及报告的 SHA-256。
