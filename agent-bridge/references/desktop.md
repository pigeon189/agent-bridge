# 桌面实时投递

在可信的单用户电脑上使用。桌面宿主使用当前会话的模型、工具权限和原生审批，可能产生费用。请只授权专用会话和可信工作区。不同宿主账号间不自动迁移会话。

## 快速开始

在 PowerShell 运行。下例假定在目标项目根目录，且已安装 Agent Bridge。使用新版本前先停止旧调度进程，待旧批次完成。

~~~powershell
$wake = "$HOME\.codex\skills\agent-bridge\scripts\wake.ps1"
$cwd = (Get-Location).Path
& $wake desktop --cwd $cwd
& $wake desktop --cwd $cwd --models
& $wake choose zcode coding --desktop-cwd $cwd
& $wake choose dsh review --provider headless --model default
~~~

第二条命令获取 ZCode 桌面端的实际模型目录。接下来的 new 会发送一条可能计费的消息。测试前确认目标客户端在线。记录返回的 sid 并在绑定时使用。桌面受理后由用户选择是否打开会话，不抢焦点。

~~~powershell
& $wake new coding --mode desktop --cwd $cwd --probe
& $wake bind --mode desktop --group '<组号>' --target '<接收方>' --sender '<发送方>' --session '<sid>' --cwd $cwd --candidate coding --limit 1 --minutes 30
& $wake start
& $wake status
~~~

如 control 为 1，请在核对规则后执行 resume。使用 [定向唤醒](wake.md) 的相同规则，包括定向消息种类、就绪状态、计次、暂停和撤销。主动 new 不消耗 bind 的次数。它不会给会话自动分配角色。

## 模式

| --mode | 行为 |
|---|---|
| desktop | 未设置安装偏好时的新建和绑定默认值。通过宿主投递，绑定离线或忙碌时等候，约 30 秒后重查，授权到期停止。单次 new 离线直接返回。 |
| manual | 仅供 bind 使用，保留未读，不自动启动。 |
| background | 使用原 CLI。旧版已授权规则沿用此行为。 |
| auto | 优先桌面。仅 dsh、ZCode 在确认离线且尚未提交时尝试后台。只有确认同一会话可由后台接管时才使用。Codex 不自动跨进程接管。 |

accepted 仅表示宿主已受理，不等同于执行结束、已读或成功生成。不能根据超时重发。unknown 会保留记录并阻止再次调度，应检查原窗口。工作区或模型不符时停止，纠正后重新绑定。桌面离线时请检查宿主插件。桌面后台渲染可能受操作系统节流影响。

## dsh 宿主插件

在仓库根目录使用 dsh 自带的包管理器。请将 dsh 替换为本机 dsh.cmd 的完整路径。插件使用 Node 内置模块，无额外 npm 依赖。

~~~powershell
$src = (Resolve-Path .\agent-bridge\dsh-host).Path.Replace('\','/')
dsh plugin --profile desktop add "file:$src" --offline --ignore-scripts
~~~

首次安装或更新宿主插件后需启动或重新打开 Desktop 一次。不要移走本地包源。卸载使用 dsh plugin --profile desktop remove dsh-agent-bridge-host。插件使用宿主 sessionController 和 workspaceRegistry。它按用户名目录下 .agent-bridge-desktop/dsh 的心跳与短期请求文件通信，不开网络端口。请保护此目录，能写入其中的本机进程可以发起桌面提示。异常退出可能留有未清理的请求文件。使用同一用户账号，勿将该目录同步或共享。模型、凭据和思考强度由 Desktop 管理，候选中的 managed/headless 只影响后台路线。

## ZCode 原生扩展

随附的 zcode-market/host 是 Agent Bridge 自己的 ZCode 扩展，仅使用宿主提供的 sessions、models、grants 和 Node 内置模块。要求 ZCode 扩展 API ^1.4.0、sessions 协议 1。已在 Windows 的 ZCode 3.15.3 上验证扩展加载与模型枚举。其他版本请先核对兼容性。不需要外部网关、手机远控、第三方插件或应用补丁。

使用 ZCode 插件市场的本地目录来源，选择已安装技能下的 zcode-market，安装 Agent Bridge Desktop。也可直接使用客户端自带 CLI。下面假设技能已安装在默认位置，且 zcode 命令已在 PATH。未配置 PATH 时可用 node 加 ZCode 安装目录下的 resources/glm/zcode.cjs 替代 zcode。

~~~powershell
$skill = Join-Path $HOME '.zcode/skills/agent-bridge'
$market = Join-Path $skill 'zcode-market'
zcode plugins validate "$market/host"
zcode plugins marketplace add "$market"
zcode plugins install agent-bridge-desktop@agent-bridge-local
~~~

已有市场时使用 zcode plugins marketplace update agent-bridge-local 和 zcode plugins update agent-bridge-desktop@agent-bridge-local。按宿主要求重启一次。使用下面的命令向 ZCode 请求权限，由用户在客户端中确认。只申请 sessions.read 和 sessions.write，无需完全访问。

~~~powershell
python "$skill/scripts/wake.py" zgrant
python "$skill/scripts/wake.py" desktop --cwd (Get-Location).Path
python "$skill/scripts/wake.py" desktop --cwd (Get-Location).Path --models
~~~

请在已登记的本地项目主目录运行。若数据迁移过，用 wake.py zconfig 指定真实的 v2/provider_config.json。读取其同目录 tasks-index.sqlite 时仅以只读方式核对项目及会话。local-index 表示目录错误或索引不兼容，workspace 表示主目录不唯一或不匹配，not-granted 表示尚未批准会话权限。模型列表可独立读取，不能据此断言会话已获授权。新建与续话均走桌面原生接口，使用所选供应商、模型和思考档位。旧 CLI 会话不会自动迁移。桌面端拒绝、未授权或结果未知时不回退到后台。

扩展通过当前用户目录 .agent-bridge-desktop/zcode 交换短时请求，未开放网络端口。仅在可信的单用户环境安装，能写此目录的本地进程可请求投递，避免共享或同步。异常退出可能残留请求文件。停用或卸载可在插件管理中操作，或执行 zcode plugins uninstall agent-bridge-desktop@agent-bridge-local。原有第三方插件不会被删除。

## Codex（实验）

仅使用 codex app-server proxy 尝试连接共享本机 App Server。需要支持此接口的 CLI 和可用的本机控制套接字。不会自行启动守护进程、开启远控或改动桌面安装。online 只说明协议握手成功，不能保证当前窗口即时显示。Windows 桌面实测尚未完成。
