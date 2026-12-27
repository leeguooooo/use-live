# Use Live Family · 0.11 开发预览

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

## MCP 任务接口

`use-live mcp` 与 `use-live family mcp` 默认只开放两个规划工具。客户端已有的 `use-live --mcp plan.json` 仍提供原来的单个 live_plan。工具返回可解析的 JSON 文本。支持 2025-06-18 的客户端还会收到 structuredContent。较旧的 2025-03-26 和 2024-11-05 客户端按其请求版本握手。

1. 优先用 `family_route({"task":"检查 Mac 的内存压力"})`。它只生成计划，不执行命令。next 提示下一步，candidate_jobs 只列出当前服务配置的同类任务，仍须核对任务是否符合意图。
2. 要确认安装情况，用 `family_discover({"query":"手机"})`。不指定 query 返回精简清单。detail=true 附带适配方式。只缓存工具清单 15 秒，refresh=true 强制刷新，不缓存检查结果。
3. 启动时用 `use-live mcp --catalog /absolute/path/example-mcp.json` 启用预设任务。示例依赖 thermo，命令只返回汇总状态。更换目录后重启 MCP 进程。

以下为 tools/call 的工具名与参数示例。

```json
{"name":"live_run","arguments":{"jobs":["mac_monitor"],"run_id":"health1","wait_ms":100}}
{"name":"live_status","arguments":{"run_id":"health1","wait_ms":500}}
{"name":"live_cancel","arguments":{"run_id":"health1","job":"mac_monitor"}}
{"name":"live_replace","arguments":{"run_id":"health2","job":"mac_monitor"}}
{"name":"live_pause","arguments":{"job":"mac_monitor"}}
{"name":"live_resume","arguments":{"job":"mac_monitor"}}
{"name":"live_release","arguments":{}}
```

- 任务由本地目录定义。调用者只能选别名，不能传入新目标、命令或动作。默认只读。允许预设动作需要服务端显式加 --execute。Wi-Fi 应用目录需要同时使用 --wifi-apps --wifi-only --execute。
- 每批最多 8 个不同目标，每个目标最多一个任务。整组预检冲突会拒绝提交，已运行的跨设备任务无法回滚。run_id 以字母开头，最多 36 个英文字母、数字、下划线或连字符。相同会话和同一 ID、同一任务顺序只会返回已有结果。ID 不跨进程持久化。最多保留 512 批。
- live_run 默认等待 200 毫秒，live_status 默认立即返回。wait_ms 上限 1500 毫秒。finished=false 时继续查询。live_cancel 不带 job 会取消整批的剩余工作。不能撤销已发出的动作。中断后要核对 issued 和 acknowledged。
- 所有任务结束后调用 live_release 释放目录占用的设备和连接。旧 ID 仍然有效。unknown、interrupted 等不确定结果不得重新提交动作；先检查设备。MCP 调用本身成功不表示每台设备都通过验证。complete 代表完成，matched 才代表条件匹配。
- 输出仅包含运行摘要、有限布尔证据和本机汇总值，不回传原始页面内容。请使用可解释且不含私人信息的目录别名。

- live_replace 停掉这台设备上正在运行和排队的任务，再用新的 run_id 启动指定任务，其他设备不受影响。动作已经发出时返回 in_flight 并拒绝替换。live_pause 取消该设备的任务并暂停接收，live_resume 恢复接收，并接着跑暂停前那个只读监视，从当前页面重新比较。动作不会重跑。

### 临时观察与唤醒

```sh
use-live mcp --allow-add --wake-ocs self
```

--allow-add 开放 live_add，可以不带 --catalog 单独使用。它只登记只读观察任务，服务端会拒绝动作步骤，即使同时使用了 --execute。登记后用 live_run 启动。

```json
{"name":"live_add","arguments":{"job":"order","kind":"chrome","target":"order-page","samples":600,"wait_change_ms":10000,"until_gone":"等待付款"}}
```

知道要等什么时，写 until_gone（这段文字消失）或 until（这段文字出现），倒计时之类的变化就不会唤醒 Agent。文字先从页面上照抄。页面不会自己更新时（例如订单记录），再加 reload_every，单位是秒，最少 60。结果是 signed_out 时先登录再重新开始。支付进行中的页面不要刷新。kind 用 iphone 时，同样的写法等的是手机屏幕上的文字，手机要先可用，等待超过 5 分钟时先用 iphone-use 的 phone_hold 保留。kind 用 android 时，target 是 android-use daemon 的端口，不需要保留。

--wake-ocs 需要已安装 ocs。观察到变化或任务结束时，它给指定会话发一条只含任务名、状态和编号的消息，Agent 不必轮询 live_status。self 使用 ocs 识别到的当前会话，识别不到时服务不启动。投递没有得到确认时，live_status 对应任务会带 wake=undelivered，不会重发。Codex 会话能否被唤醒取决于 ocs 的支持情况。

## 主动记忆提示

可选的 memory-use 快速版启用后，family_route 和 family_preflight 通过本机私有 Unix 套接字询问当前任务是否有匹配的简短提示。没有 allow-family 本地开关时不会查询。提示不是授权，不替代真实状态检查。next 为 verify_hint 时先验证提醒中的前提，有必要再深入检索。同一进程内相同会话和项目不重复注入。显式全文查询权限不变。设置 MEMORY_USE_RECALL_OFF=1 可为当前进程停用该通道。
