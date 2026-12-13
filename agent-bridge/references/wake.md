# Agent Bridge 2.0 定向唤醒

默认关闭。使用本机 Python 3.10+、原有共享数据库和已有的客户端登录。用户只授权组队时不要开启。模型服务可能计费，次数按启动批数计，无法限定单次模型费用。消息正文会进入对应模型上下文。仅在相互信任、使用同一电脑的客户端之间启用，成员 ID 是协作标识，不是账号认证。不要向外部暴露本地数据库。

## 设置

1. 在各客户端使用 agent-bridge 注册自己的独立身份，加入同一组。正式项目须完成 ready、需求确认和 kickoff。发起者与协作者都可以作为接收方。暂不使用的接收方执行 checkpoint 进入 waiting_peer。waiting_user、paused 和尚未开工的项目不会启动。
2. 准备同一客户端已存在、可由 CLI 恢复的专用空闲会话。不要使用正在交互的聊天。Codex 用线程 UUID，dsh 用 session- 加 UUID，ZCode 用 sess_ 加 UUID。Bridge 注册的 session 可以是任意稳定标识，不能直接当作客户端会话 ID。绑定前核对身份与目录。
3. 在 PowerShell 设置下列变量。使用 status 打印的实际成员 ID 和真实组号替换占位符，工作目录与该组一致。

~~~powershell
$dir = "$HOME\.codex\skills\agent-bridge\scripts"
$wake = "$dir\wake.ps1"
& "$dir\bridge.ps1" status --group G02 --agent '<本人 ID>'
& $wake bind --group G02 --target '<接收方 ID>' --sender '<发信人 ID>' --session '<接收方客户端会话 ID>' --cwd '<项目绝对路径>' --limit 1 --minutes 30
& $wake start
& $wake status
~~~

反向通知需单独授权，交换 target 和 sender 并改用另一方自己的会话 ID。默认只允许之后的一批、30 分钟，最多 20 批和 1440 分钟。重新绑定会重置额度，忽略之前的积压消息。start 启动一个隐藏的本地进程，无开机自启。run 前台运行，once 只检查一轮。机器重启需重新 start。

## 触发与停止

定向 send 使用 --to 以及 --kind task、question 或 result。聊天、广播、进度和 ACK 不唤醒。多个未确认消息合并计一次，间隔至少 30 秒。调度器每 3 秒检查一次，串行执行。目标 working 且最近 180 秒有心跳时等待。Bridge 无法直接得知桌面客户端中未上报的活动。不要同时从多个窗口操作同一会话。

~~~powershell
& $wake pause
& $wake revoke --group G02 --target '<接收方 ID>' --sender '<发信人 ID>'
& $wake stop
~~~

pause 阻止新批次，stop 还会让调度器退出。两者都不强杀在途模型调用。在途任务请在对应客户端手动停止。stop 后重新 start 保持暂停，核对授权后执行 resume。status 的 control 取值 0 可调度、1 暂停、2 停止，workers 显示最近心跳。监控面板按组展示剩余额度和执行中批次。

## 运行与故障

- 使用 codex exec resume 的只读模式、dsh headless 的 read-only、ZCode CLI 的 plan。不会自动放宽文件写入权限，不保证桌面窗口即时刷新。CLI 可能与桌面有不同的模型配置。ZCode 需要 Node.js，默认安装资源目录 E:\ZCode\resources，可用 ZCODE_RESOURCES 覆盖。若 CLI 缺少相邻的内置服务商目录，会复制 CLI 和内置目录文件至共享数据下 wake-runtime。未启用 Suian App MCP。Windows dsh 默认安装于 E:\DSH-Windows，可用 DSH_INSTALL_DIR 覆盖。安装目录变量在启动调度器前设置。
- Codex 和 dsh 使用标准输入附上最早 10 条通知的前 3000 字，完整内容按原身份 sync。ZCode 需自行 sync。处理后由接收方按确切 ID 确认，调度器不会代为 ACK。新一轮启动不代表任务完成。
- returned 表示 CLI 正常返回。credentials 检查 headless 账户，balance 检查套餐，unavailable 检查目录和程序。出错后该会话现有额度归零。超时或崩溃遗留的 unknown、running 会阻止自动重投。先核实原会话和进程是否已结束，再运行 & $wake resolve '<batch>' 解除拦截。请手动 sync 处理未读消息，重新授权只接收新消息。不要直接重发付费任务。
