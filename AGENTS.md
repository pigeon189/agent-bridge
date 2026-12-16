# Agent Bridge 安装与维护

处理安装、升级、修复、卸载或首次使用时，先阅读 [交互引导](agent-bridge/references/onboarding.md)。在仓库根目录运行 `python agent-bridge/scripts/guide.py discover`。检测只读。优先调用当前客户端可用的原生提问工具，在同一任务中等待回答。用户已指定的内容直接沿用。不要照抄示例名单，不要把无回答当同意。

只为选中的客户端预览和应用配置。安装无需调用模型、创建会话、启用调度或添加全局 Hook。保护已有的共享数据、配置和凭据。报告实际通过的检查和待处理项。

开发时从独立源码目录运行测试。不要为测试修改真实宿主配置。提交前运行 `python -m unittest discover -s agent-bridge/scripts -v` 和 `node --test agent-bridge/scripts/test_host.mjs`，核对校验清单。
