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

accepted 仅表示宿主已受理，不等同于执行结束、已读或成功生成。不能根据超时重发。unknown 会保留记录并阻止再次调度，应检查原窗口。工作区或模型不符时停止，纠正后重新绑定。无可用网关时请先排查配置。桌面后台渲染可能受操作系统节流影响。

## dsh 宿主插件

在仓库根目录使用 dsh 自带的包管理器。请将 dsh 替换为本机 dsh.cmd 的完整路径。插件使用 Node 内置模块，无额外 npm 依赖。

~~~powershell
$src = (Resolve-Path .\agent-bridge\dsh-host).Path.Replace('\','/')
dsh plugin --profile desktop add "file:$src" --offline --ignore-scripts
~~~

首次安装或更新宿主插件后需启动或重新打开 Desktop 一次。不要移走本地包源。卸载使用 dsh plugin --profile desktop remove dsh-agent-bridge-host。插件使用宿主 sessionController 和 workspaceRegistry。它按用户名目录下 .agent-bridge-desktop/dsh 的心跳与短期请求文件通信，不开网络端口。请保护此目录，能写入其中的本机进程可以发起桌面提示。异常退出可能留有未清理的请求文件。使用同一用户账号，勿将该目录同步或共享。模型、凭据和思考强度由 Desktop 管理，候选中的 managed/headless 只影响后台路线。

## ZCode

使用已配置的 [Suian Common 和 App MCP 库](https://github.com/ONEGAYI/ZCode-Plugins)，需要 Node.js 24+，保持现有网关和 ZCode Desktop 在线。读取本机市场源码目录的 control.mjs、sessions.mjs、common-client.mjs。可通过 BRIDGE_SUIAN_ROOT 指向兼容的可信 App MCP 源码目录。仅使用系统消息投递，不伪造发信会话。项目应已在桌面端登记。调用 zconfig 指定桌面 provider_config.json 路径，任务索引取同目录 tasks-index.sqlite。模型 ID 和思考档位须与目标相符。旧版独立 CLI 测试会话不自动出现在桌面端，请重新创建桌面会话。

## Codex（实验）

仅使用 codex app-server proxy 尝试连接共享本机 App Server。需要支持此接口的 CLI 和可用的本机控制套接字。不会自行启动守护进程、开启远控或改动桌面安装。online 只说明协议握手成功，不能保证当前窗口即时显示。Windows 桌面实测尚未完成。
