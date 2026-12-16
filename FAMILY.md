# Use Live Family · 0.10 开发预览

安装后，先用以下命令规划。use 管理器有 live 路由时，也可以写成 use live family。

```sh
use-live family list
use-live family route '按上次资料填写网页表单'
printf '%s\n' '查询快递' | use-live family route -
```

发现范围包括 PATH 中的可执行文件和常见的本机技能目录。工具列表里的 available 只代表找到了程序或说明。扫描不会执行找到的工具。新安装的 *-use 可按全名发现，自动意图匹配和执行需要显式适配。路由在本机通过中英文规则生成，不向模型发送任务。不要在任务文本中写入密码、验证码、地址或其他私人值。

## 已接入的检查

| 本机命令 | 仅返回 |
|---|---|
| `use-live family check memory-use --query "example project"` | 本地笔记是否命中 |
| `use-live family check profile-use` | 联系、地址、身份三个分类各自是否有已填写的字段 |
| `use-live family check message-use` | Messages 数据库是否可读 |
| `use-live family check bitwarden-use` | 本地客户端是否报告已解锁 |

检查会调用对应的真实程序，可能涉及本机私人数据。子程序输出只在本机解析，原始值和错误内容不返回给 Agent。unavailable 也可能意味着驱动、权限或配置问题。不会解锁、提取凭据、填表、发送或提交。缺少同名 CLI 时支持 profile-use 与 memory-use 的已安装辅助脚本。

```sh
use-live family preflight --allow profile-use --allow message-use '检查短信和表单资料'
```

preflight 只并发检查匹配且已明确允许的工具。回忆需要单独提供关键词，不会自动把完整任务转为笔记查询。工具清单和步骤建议不代表操作已完成。

## Agent 接入

默认的 MCP 服务仅含 family_discover 和 family_route。启动时额外指定 --allow 才会提供对应的 family_check 和可用的 family_preflight。已安装插件时无需再重复注册同名服务。

```sh
codex mcp add use-live-family -- "$(command -v use-live)" family mcp
claude mcp add --scope user use-live-family -- "$(command -v use-live)" family mcp
```

新会话可使用 skills/use-live-family/SKILL.md 的任务指引。也可以将仓库作为本地插件源，目录内附 Codex 和 Claude 插件清单。仅在支持相应格式的客户端中加载。其他 stdio MCP 客户端的程序为 use-live，参数为 family、mcp。尚未验证 ChatGPT Skydive 自动加载第三方 MCP。已有的 --mcp 固定设备计划独立配置。

## macOS 桌面面板

macOS 14+，需要 Python 3.9+ 和 Swift 工具链。在源码或解压后的目录中构建，然后把 dist/Use Live.app 移到个人 Applications 文件夹。

```sh
sh macos/build-panel.sh
use-live family panel
```

面板的任务框、生成步骤、复制步骤和刷新按钮带有可访问名称。它可以被支持 macOS 界面操作的助手使用。面板仅规划，复制时只复制步骤和工具名。请避免把敏感内容写入任务框。窗口不授予助手任何新增的设备或数据权限。面板为本机构建，未公证。
