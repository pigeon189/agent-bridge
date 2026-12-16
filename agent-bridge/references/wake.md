# Agent Bridge 2.0 定向唤醒

默认关闭。使用本机 Python 3.10+、原有共享数据库和已有的客户端登录。用户只授权组队时不要开启。模型服务可能计费，次数按启动批数计，无法限定单次模型费用。消息正文会进入对应模型上下文。仅在相互信任、使用同一电脑的客户端之间启用，成员 ID 是协作标识，不是账号认证。不要向外部暴露本地数据库。

新建与新绑定按显式 --mode、当前技能安装偏好、[桌面模式](desktop.md) 的顺序取值。手动偏好会阻止未指定模式的新建。下文 CLI 运行说明针对 --mode background。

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

## 选择候选与新建会话

在 PowerShell 中用上文的 $wake 查看客户端目录。若 ZCode 的桌面端和 CLI 使用不同目录，先执行 zconfig，指向桌面端的 provider_config.json。它只保存文件路径。本地候选表只存别名、客户端、供应商 ID、模型 ID 和思考强度。不会修改宿主的全局默认模型。已运行的调度器需要重新启动以加载路径变更。

~~~powershell
& $wake zconfig '<桌面端 provider_config.json 的绝对路径>'
& $wake models zcode
& $wake choose zcode coding
& $wake candidates
~~~

choose 依次显示供应商、该供应商的模型及配置里声明的思考档位。也可以传入 --provider、--model 和 --effort 明确指定 ID。没有思考档位时省略 --effort。重复使用别名会更新该候选。目录不能证明账户余额或实时可用性。

以下操作会提交真实请求，仅在用户明确同意后执行。new 创建独立会话，使用首条消息使会话持久化。不要在命令行消息中包含凭据。--probe 和 --message 二选一，前者只做简短连通测试。输出的 session 为宿主 ID。新会话不会自动加入项目、占据角色或获得自动执行额度。CLI 会话是否出现在桌面列表取决于宿主。

~~~powershell
& $wake new coding --mode background --cwd (Get-Location).Path --probe
~~~

向 bind 追加 --candidate coding 固定此时的选择。别名后续修改不会改变旧授权，换模型需重新绑定。ZCode 的已有会话必须与选择的模型、强度和目录一致，否则停止，不自动换线路。ZCode 候选使用本机 app-server，会把消息交给宿主执行，可能使用宿主已有工具权限。请只使用可信、空闲的专用工作区。未指定候选仍使用旧的 CLI 路径。

Codex 从 models_cache.json 列出当前供应商缓存中的模型及思考档位。dsh 可选择凭据来源，模型仍由 headless 配置决定。它们均不枚举其他供应商。ZCode 读取本机 provider_config.json 中的供应商模型排序及选项，依赖支持 session/create、session/resume、session/send 的版本。第三方客户端版本变化可能使目录或会话协议失效。

## dsh 已保存凭据

如果桌面模型可用，headless 却报告 MISSING_CREDENTIAL，可在 PowerShell 使用上文的 $wake 保存一个独立候选。

~~~powershell
& $wake choose dsh dsh-desktop --provider managed --model default
& $wake candidates
~~~

新建会话时用该候选名。下一条命令会调用模型，可能计费。

~~~powershell
& $wake new dsh-desktop --mode background --cwd (Get-Location).Path --probe
~~~

为已有会话授权时，在 bind 命令后添加 --candidate dsh-desktop。旧绑定不会自动切换凭据。若调度器正在运行，应先停止并等进程退出，再用新版本启动并按需恢复。

managed 按 [dsh 官方说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/bundle/headless/README.md#credentials) 用 --patch 为本次进程启用 credentials、authorization 和 deepseek-account。补丁只有三个开关。dsh 自行读取其凭据库，已保存的凭据优先于环境变量。请使用同一系统用户及相同的 DSH_HOME，只在可信工作目录中运行。模型和请求地址沿用 headless 的设置，启动前请核对目标线路。此选项不复制桌面模型清单，不改写 Profile，不会在失败时自动改用其他线路。

需要原行为时用 --provider headless --model default 创建另一候选。未指定候选时也保留原行为。
