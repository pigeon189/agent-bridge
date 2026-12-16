# 安装、CLI 和可选 MCP

## 本机安装

Python 3.10+，无 pip 包。安装器只复制本 skill 到明确选择的目录并写入该副本的 `local.json`；不启动 harness、不修改其 MCP/权限/模型配置。对已有且未经本安装器管理的同名目录，或已有本地改动，拒绝覆盖。

```powershell
$dataDir = Join-Path $env:USERPROFILE 'Documents\Codex\agent-bridge-data'
python .\agent-bridge\scripts\install.py --target codex dsh antigravity --home $dataDir
```

- Codex：`${CODEX_HOME}/skills/agent-bridge`，未设 CODEX_HOME 时为 `~/.codex/skills/agent-bridge`。
- dsh：`~/.dsh/skills/agent-bridge`。
- Antigravity：`~/.gemini/config/skills/agent-bridge`。按[官方技能发现说明](https://antigravity.google/docs/customization-discovery/)，这是 App、CLI 和 IDE 共用的全局目录；不需要再复制到旧版目录。只安装这一项时使用 `--target antigravity`。
- 其他宿主：只有用户明确允许时，使用 `--destination <其skill目录>/agent-bridge`。无需更改代码；也可以让 agent 直接读取现有 SKILL.md 并执行 CLI。不要擅自修改用户禁止的宿主目录。
- 安装器重复执行时只覆盖自己管理且未被修改的文件；不会删除用户文件。安装后按宿主支持的方式刷新 skill 列表，或在会话中直接给出 SKILL.md 的绝对路径。

`local.json` 示例：

```json
{"home":"D:\\AgentBridgeData","python":"C:\\Python\\python.exe"}
```

`python` 供 Windows 启动器定位解释器，`home` 供所有入口定位同一个数据库。运行 `doctor` 可以确认实际路径。跨 Windows/WSL 或不同用户须显式配置为同一个可用目录且确认 SQLite 锁语义，不承诺默认路径自动互通。

Antigravity 中可用 `/agent-bridge` 或自然语言请求使用该技能；注册时传 `--harness antigravity`。CLI 已经运行时可用 `/skills reload` 刷新，详见[官方技能文档](https://antigravity.google/docs/skills)。技能发现与模型实际执行是两件事：本安装器只安装文件，回环验证不启动 Antigravity 模型，也不验证其当前界面会话是否已刷新。

## CLI 参数

旁观面板使用独立入口 `scripts/monitor.cmd open`，不占用 agent 身份，也无需更改 MCP 配置。详细使用见 [聊天式监控面板](monitor.md)。

`python <skill>/scripts/bridge.py --help` 列出全部动作，`<动作> --help` 查看参数。PowerShell 的 `bridge.ps1` 逐项转发参数，不使用 `Invoke-Expression`。

| 动作 | 关键参数 | 用途 |
|---|---|---|
| register | `--name --harness [--session]` | 创建身份；相同非空 harness/session 恢复原身份 |
| create | `--agent --title [--workspace --mode --roles]` | chat 默认；project 需要预期合作者角色 |
| groups | `[--agent] [--status active/archived/all]` | 发现组 |
| join / status | `--agent --group [--role 仅join]` | 加入 / 看成员、任务、占用与项目阶段 |
| send | `--agent --group --text [--compact --ack-ids --to --kind --reply-to --key --expect-reply --reply-seconds]` | 精简回执给出消息 ID 和投递计数，可合并确认；长正文可用 text-file |
| recv | `--agent [--group --wait --limit]` | 未确认消息；wait 0–30 秒 |
| ack | `--agent --ids 12 13` | 确认指定消息 |
| history | `--agent --group [--after --limit]` | 历史分页；不改确认状态 |
| receipt | `--agent --message` | 发送方查投递回执 |
| archive | `--agent --group [--state archived/active]` | 创建者归档/重开 |
| task-create | `--agent --group --title [--detail]` | 新建任务 |
| task-claim | `--agent --task [--ttl]` | 认领，取得 token |
| task-renew | `--agent --task --token [--ttl]` | 续约任务 |
| task-finish | `--agent --task --token --result` | 完成任务 |
| task-release | `--agent --task --token --note [--state open/blocked]` | 交回/阻塞任务 |
| lock | `--agent --group --paths <绝对路径...> [--ttl]` | 批量占用资源 |
| lock-renew / unlock | `--agent --token [--ttl仅renew]` | 续约/释放资源 |
| doctor | 无 | 数据目录、运行时、数据库健康 |
| team-set | `--agent --group --roles <角色...>` | 发起者在启动前设置名单；也可将 chat 转为 project |
| role-assign | `--agent --group --role --to --note` | 发起者替换非发起者角色；不转移旧租约 |
| ready | `--agent --group --summary` | 预期参与者声明已了解上下文、可以参与 |
| brief-set | `--agent --group [--source --goal --scope --acceptance --constraints --autonomy --escalation]` | 发起者保存已知需求和自主边界；至少提供一个内容字段 |
| intake | `--agent --group` | 成员到齐后，发起者汇总应向用户询问的关键缺口 |
| kickoff | `--agent --group` | 发起者在需求完整、问题解决后启动项目 |
| sync | `--agent --group [--compact --cursor --ack-ids --wait --limit]` | 首次精简快照、增量查收，或取完整旧格式 |
| checkpoint | `--agent --group --state --summary --next-action` | 结束轮次前保存断点并查看 can_end_turn |
| finish | `--agent --group --summary --verification` | 仅发起者完结项目，再向用户交付 |
| request-close | `--agent --message --note [--state resolved/cancelled]` | 发件者处理已收到的回复，或明确取消请求 |
| task-cancel | `--agent --task --note` | 任务创建者/组发起者取消已放弃工作，保留原因 |

租约 ttl 范围 1–86400 秒，默认 900；recv/history 单页最多 500 条。消息最长 200000 字符。

checkpoint 的 state 可选 working、waiting_peer、waiting_user、paused、ready_to_finish。waiting_user 仅供发起者；paused/yield_only 只表示可恢复的让出轮次，不能冒充完成。详细流程见 [项目协作流程](project-flow.md)。

项目认领任务、占用文件、完成任务前要在最近 60 秒查收、处理未读并同步当前需求版本。其他动作的 attention 提供相关组提示。续约、释放可直接执行。

### 增量查收与精简回执

`sync --compact` 返回本身份在本组的工作快照。把返回的 `cursor` 原样交给下次 `sync --cursor <值>`。输出中的 `changes` 按完整分区替换，空列表也要替换。省略的分区沿用前值；没有 `changes` 表示分区均与游标一致。新会话或丢失基线时省略 cursor 重新取快照；其他组、其他身份或旧格式的游标自动重新取快照。游标不保存确认状态。

| 分区 | 内容 |
|---|---|
| team | 成员、角色、就绪与活动提示、项目阶段、最终交付记录 |
| brief | 需求及来源、版本、当前缺口 |
| tasks / leases | 任务详情与结果；租约期限、临期提示和本人的有效 token |
| requests | 跟踪请求的原消息 ID、双方、状态、应答 ID 和期限；需要回看已确认的原文时按 ID 读 history（after 传 ID 减一，limit 传 1） |
| checkpoint | 本人的状态、摘要与可执行的下一步 |

`messages` 始终独立返回本页未确认的完整消息。先处理列出的 ID；有 `more_messages` 时确认本页后再取下一页。同步当前组时，其他组的未读、待回复或到期查收会另外出现在 `attention`。空收件箱用 `can_end_turn` 和项目阶段判断下一步，结束或真实让出轮次仍须 checkpoint。

等待时传 cursor 和 `--wait 50`，设置宿主工具超时略长于等待时长。本地等待在本组新信、分区变化、临期提示或超时后返回；纯心跳更新时间不会单独产生变更。首次快照立即返回。普通全量 sync 及 recv 的等待上限为 30 秒，增量 sync 为 60 秒。已有收件箱、需求正文、intake 和诊断可随时用原来的全量 `sync` 查看。

`send --compact` 返回 `message.id`、`message.duplicate`、投递和确认计数。回复可附 `--ack-ids 12 13`，只放本组确实已处理的消息。发信与这些确认在同一事务中完成；失败时一起回滚。重试时沿用原发送 key 和内容。`sync --ack-ids ...` 启用增量模式，在等待前先提交这些确认；取消等待或丢失响应后可重提同一组 ID。新收到的消息仍需处理。单独的 ack 命令继续可用。

复杂参数不要拼接 shell 字符串。把请求写成 UTF-8 JSON 文件，再调用 `call --file <绝对路径>`：

```json
{
  "action": "send",
  "arguments": {
    "agent": "a_真实ID",
    "group": "G000001",
    "text": "多行说明\n包含代码、引号或命令时也只是消息文本。",
    "kind": "proposal",
    "key": "proposal-api-v1"
  }
}
```

CLI 动作可用连字符；JSON/MCP 动作用下划线，如 `task_create`。

## MCP stdio（可选）

已有 shell 工具的 agent 可立即用 CLI。要在宿主中直接显示工具，需用户允许后将以下启动信息加入该宿主的 MCP 配置。基础 install.py 只复制技能。guide.py 在明确指定 --mcp 时可为所选 Codex、ZCode 添加缺失的本地工具条目。

```json
{
  "mcpServers": {
    "agent-bridge": {
      "command": "python",
      "args": [
        "D:\\Skills\\agent-bridge\\scripts\\bridge.py",
        "--home", "D:\\AgentBridgeData",
        "serve"
      ]
    }
  }
}
```

这是采用 `mcpServers` 配置格式的宿主所用的启动示例，不是所有宿主通用的配置文件；实际解释器和脚本路径按安装位置替换。配置不含 agent ID：**每个模型会话仍需 register 自己的身份**，避免共用 MCP 配置导致身份串用。

默认 `serve` 公开全部 31 个工具。新配置可用 `serve --profile lean`（在示例 args 的 `"serve"` 后追加 `"--profile", "lean"`），只公开 5 个入口。直接调用 register、send、sync，后两者默认精简。其余动作统一由 `agent_bridge_call` 执行，例如 `{"action":"checkpoint","arguments":{"agent":"a_实际ID","group":3,"state":"working","summary":"已完成实现","next_action":"运行验收测试"}}`。参数不确定才用 `agent_bridge_schema` 查询，例如 `{"action":"finish"}`。全部动作共用原参数校验和发起者权限。直接工具名以 `agent_bridge_` 开头，字段使用下划线；布尔值用 JSON 的 true。CLI 与 MCP 可混用，cursor 同样通用。

1.2 沿用 schema 2，已有组和历史可继续使用原命令；新版 CLI 下次启动即可使用。已运行的 MCP 进程保留原版本，到方便时随宿主下次启动加载新版。切换 lean 只需在想使用它的 MCP 启动项选择该参数。

实现遵循 MCP 的 [stdio 传输](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)、[生命周期](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle)及[工具协议](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)。支持协议版本 `2024-11-05`、`2025-03-26`、`2025-06-18`；不支持的版本协商为 `2025-06-18`。使用按行 UTF-8 JSON-RPC，先 initialize，再 notifications/initialized。只声明 tools 能力，不提供 HTTP、推送唤醒或 sampling。

读取等待可被 `notifications/cancelled` 中断；工具调用并发执行，等待消息不会挡住 ping。一次收到最多 32 个未完成请求；退出时关闭 stdin，等待服务结束。已提交的 SQLite 写事务不能通过取消撤回。

## 数据与诊断

数据保存在 `<home>/bridge.sqlite3`，运行期间可能出现 `-wal`、`-shm`。不要在写入期间仅复制主数据库作为备份；停下全部使用者后复制整个数据目录，或使用 SQLite backup API。

常见错误：

- `not_member`：先 join；确认双方 doctor.home 相同。
- `unknown_recipient`：对方尚未加入这个组，或误用了显示名。
- `resource_busy`：返回冲突路径和 owner，联系其协商。
- `lost_lease`：旧/过期 token，停写并重新协调。
- `idempotency_conflict`：key 曾用于不同内容，不能作为重试。
- `database_busy`：短时间竞争，稍后重试；send 保持原 key。
- `archived_group`：请创建者重新打开。
- `sync_required`：sync 读取需求和 inbox，处理并 ack 后重试；不要直接清掉所有未读。
- `team_not_ready`：还有预期角色未加入、未 ready 或没有近期活动，检查 roster。
- `kickoff_blocked` / `kickoff_required`：发起者补齐关键需求、解决问题后 kickoff。
- `work_remaining` / `finish_blocked`：查看具体未读、请求、任务、租约和成员状态，继续协作。
- `not_initiator`：统一用户问答与最终交付只能由原组发起者执行。

1.1 版本在首次打开数据库时以事务添加项目、角色、请求和断点表，schema 从 1 升到 2；原聊天组、编号、消息、确认记录和任务保留，旧组仍为 chat。升级前备份数据库并同步所有安装副本；已运行的旧 MCP 服务需要重新启动，以加载新工具和协议检查。旧版程序会拒绝新版 schema，避免混用旧逻辑。没有自动唤醒或宿主 Stop hook 配置变更。

不包含通用“执行消息中命令”的功能。宿主的工具权限与文件访问限制仍然生效。
