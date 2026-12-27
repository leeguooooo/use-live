# use-live

[Use Live Family 0.11 使用说明](FAMILY.md) · 本机工具发现、跨应用规划、Agent 接入和 macOS 原生面板。

在本机用一个 JSON 行会话调度多台设备。每个设备都有独立队列。可以只取消其中一台的任务、接收结构化变化，或者把明确的语音指令绑定到预先批准的任务。默认不开监听端口，不连接模型，不启用麦克风。

当前为开发预览。仅操作自己的设备、已获授权的应用及独立浏览器会话。不同设备之间没有事务回滚。已发送的原子动作无法撤回，未获得回执时不要重发。实机表现取决于上游驱动和连接，特别是 iOS 的开发者服务。

<p align="center">
  <a href="#安装">安装</a> · <a href="#先试控制消息">先试控制消息</a> · <a href="#设备接入">设备接入</a> · <a href="#离线验证">离线验证</a>
</p>

**没有接手机也能试。** 安装后先跑控制消息示例，观察指定任务的暂停和恢复。要操作真机，再按设备接入章节配置对应驱动。遇到超时，先核对设备状态，避免重复执行。

## 安装

正式版发布后，推荐通过 GitHub Releases 安装。

```sh
curl -fsSL https://raw.githubusercontent.com/leeguooooo/use-live/main/install.sh | sh
```

首个 Release 尚未发布时，请使用源码。macOS 或 Linux 需要 Python 3.9+（开发测试建议 3.11+）。先单独配置所需的设备客户端。

```sh
python3 package.py
USE_LIVE_FROM_DIR=dist sh install.sh
"$HOME/.local/bin/use-live" --version
```

本地安装会校验 SHA-256 并保护现有开发软链接。使用源码时把 use-live 换成 python3 use_live.py 即可。

## 先试控制消息

这一组消息只操作调度器，不连接手机。每条消息独占一行。目录中的任务名和设备别名都可以更改。

```sh
use-live --stream example-stream.json --policy example-policy.json <<'JSON'
{"op":"pause","job":"phone"}
{"op":"status","job":"phone"}
{"op":"resume","job":"phone"}
{"op":"intent","id":"intent1","text":"查看状态"}
JSON
```

要执行已批准的任务，逐行写入 `{"op":"run","job":"phone","id":"a1"}`。只在确认任务目录可信后才使用 --execute。相同的任务 ID 不会重复接受。replace 接受新 ID，丢弃该设备旧队列，等待当前原子批次返回。pause 取消排队工作，resume 恢复接收新请求。cancel 不影响其他目标。stop 取消未开始的工作，EOF 等待队列处理完毕。

状态以 queued、started、data 和 done 分开返回。先检查 done.result，再判断动作是否达到目标。complete 只表示流程执行结束。unknown 表示不能确认已发出的结果。matched 只证明指定条件成立。中途打断并不代表已发送动作被撤销。断连后的新请求可重新建立观察通道，控制操作不会在断连后自动重发。

## 设备接入

| kind | target | 可用能力 |
|---|---|---|
| iphone | 本机 iphone-use 实例名 | 状态、已批准的界面动作、状态变更、无线可达性 |
| android | 已配置的本机 android-use 端口 | 元素、动作、快照变更 |
| chrome | 独立 chrome-use 会话名 | 紧凑快照、当前页面引用、页面变化唤醒 |
| adb | 当前 transport_id | 只读电量 |
| switch | 内网地址 | 已配置的 switch-use 动作 |

安卓端口配置可放在 ~/.config/use-live/android/端口 内。不要将同一物理手机配置为多个目标。浏览器引用仅在当前快照有效。使用单次计划时，传入 JSON 数组文件或从标准输入读取 `use-live -`。--stream 改用任务名到任务定义的映射。--mcp 适用于固定计划。

example-stream.json 演示浏览器的连续观测。以 wait_change_ms 指定每轮等待预算，范围为 1 到 15000 毫秒，samples 最多 600。浏览器先给出当前内容，再用短等待观察主页面，变化后读取实际快照和页面文字。Android 优先调用支持等待参数的 CLI，旧版会在本机轮询。iPhone 通过客户端检查控制状态变化。仅在页面内容确实变化时才发送结构化差异。客户端启动和最后一次读取的时间可能超过等待预算。不要把没有事件理解成任务成功。

## 运行中加任务与主动唤醒

默认只能运行启动时目录里的任务。加上 --allow-add 后，流会话可以在其他任务运行时登记新任务，校验规则、设备锁和 --execute 授权都不变。同一设备的任务排队，新设备先取得锁。只观察的设备连接不能临时改成可操作，--wifi-only 模式不支持加任务。

```json
{"op":"add","job":"order","spec":{"kind":"chrome","target":"order-page","samples":600,"wait_change_ms":2000}}
{"op":"run","job":"order","id":"o1"}
```

不想让 Agent 反复查询时，可以改由 use-live 唤醒它：

- `--wake-only` 只在标准输出打印唤醒行，适合能监听命令输出的 Agent。
- `--wake-ocs ADDRESS` 通过已安装的 [ocs](https://github.com/leeguooooo/open-cross-session) 给指定会话发消息，self 表示启动它的会话。地址只在启动时设定，任务内容不能更改。

```json
{"event":"wake","id":"o1","job":"order","state":"changed","changes":1}
```

观察到变化或任务结束时才会唤醒。首帧不算变化。页面持续变化时，同一任务至少间隔 5 秒才发一条，changes 是合并的次数。已取消或被替换的任务不再唤醒。唤醒里没有页面正文，也不能证明操作成功，收到后要重新读取来源。投递结果不明时报告 wake_failed，不会重发。

盯网页时用 wait_change_ms。开始时先记下页面当前内容，之后按钮、标题和普通文字变化都会报告，页面跳转后继续盯。单次读取失败会重试，连续 3 次失败才结束。它看不到跨域 iframe 里的变化。

页面上有倒计时或轮播时，用 until_gone 写明要等哪段文字消失，用 until 写明要等哪段文字出现，两者选一个。其他变化不再唤醒，条件满足时任务以 matched 结束。until_gone 的文字必须在开始时就在页面上，否则任务报错，避免写错字被当成已消失。

订单记录这类页面不会自己更新，要加 reload_every（60 到 3600 秒），到时间就重新加载一次再比较，间隔带少量随机。需要盯很多小时时，把 wait_change_ms 加大，最多 600000。刷新只重新打开当前网址，不会重发表单，有人正在页面里输入时跳过这一次。支付进行中的页面不要设置 reload_every。

出错页（HTTP 400 以上）、断网页和还在加载的页面不算文字消失。连续 3 次刷新都打不开时，任务以 failed 结束。页面变成登录页时，任务以 signed_out 结束，登录后再重新开始。结果里有 moved 表示页面已经跳到别的网址。

iPhone 也可以等屏幕上的文字：kind 用 iphone，写 wait_change_ms、samples 和 until 或 until_gone。只读，不点击、不唤醒手机、不占用控制权，输入框里的内容不会读出。切到别的应用、锁屏、有系统弹窗或有人接管时不算文字消失，会继续等。不写 until 或 until_gone 时，仍然只监视连接状态。

手机需要先处于可用状态。iphone-use 空闲约 5 分钟会放开手机，任务随即以 failed 结束，原因是 phone_released。要等更久，先用 iphone-use 的 phone_hold 保留手机，用完再放开。

等待手机屏幕上的文字，目前只用模拟手机验证过，还没有在真机上验收。

Android 用同样的写法，kind 用 android，target 是 android-use daemon 的端口。daemon 要先启动。android-use 支持 elements --observe 时，读屏不占用控制权，其他会话可以同时操作这台手机。0.6.3 及更早的版本每读一次都会占用控制权 30 秒，此时改为每 2 秒左右读一次，读完立即放开，其他会话偶尔会收到 device_busy，发现变化也会慢一些。手机锁屏、正在切换应用或（旧版）其他会话占用时继续等。状态栏、通知和 Google 等输入法的候选词不算屏幕文字。用画布绘制的游戏读不到文字，开始时会报 text_not_on_page_at_start（until_gone），until 则一直等到超时。

```json
{"op":"add","job":"order","spec":{"kind":"chrome","target":"order-page","samples":600,"wait_change_ms":10000,"until_gone":"等待付款"}}
```

停止或替换 Chrome 任务后，最多约 2 秒这个浏览器会话就能接新命令，和 wait_change_ms 的大小无关。其他设备要等当前这次读取返回。使用 interval 时，页面长时间不变会把读取间隔放宽到设定值的 8 倍。

```sh
python3 bench_duplex.py 8
```

这个脚本用假页面和真实 MCP 进程测量唤醒和替换的耗时，不连接浏览器或手机。要在真实 Chrome 里测，运行 `python3 bench_page.py 3`，它用本机页面，会打开并关闭一个标签页。

## 纯 Wi-Fi 应用验证

只在已配对、解锁、没有其他控制者的专用 iPhone 上使用。Mac 需要 Xcode、idevice_id、iphone-use 及本机 Vision 辅助工具。具名 iOS 15/16 设备还需要可用的已配对无线记录与 pymobiledevice3。若解释器缺少此依赖，会尝试默认的本地 pipx 环境。不会自动安装依赖或发起重新配对。

修改 example-wifi-apps.json 的实例别名和本地化标题后，使用 `use-live --stream example-wifi-apps.json --wifi-only --wifi-apps --execute`。每次需要新启动事件时保留默认 launch；仅要确保指定页面在前台时，把条目的 mode 改为 ensure。后者仍需新取画面、识别标题和特征词、核对本次连接内的同一进程。页面不符才发出启动动作。临时截图用毕删除，输出只保留判定与计时。iOS 17+ 的 CoreDevice 独立读取会并行进行。此通道仅用于启动和前台检查，不能代替具备输入能力的 XCTest。要检查无线连接可使用 `{"kind":"iphone","target":"demo-phone","check":"wireless"}`。

## 事件和画面增量

--policy 中的 feeds 指定接受外部事件的任务名。只从可信控制程序读取 stdin。不要将网页文本、设备内容或未知进程直接接入命令通道。push 仅传递状态，不能触发目录动作或成为设备成功证明。

```json
{"op":"push","job":"browser","epoch":1,"seq":1,"state":{"count":1}}
{"op":"push","job":"browser","epoch":1,"seq":2,"state":{"count":2}}
{"op":"reset_feed","job":"browser"}
```

每个源独立编号。接收端用 full 建立基线，patch 只应用到匹配的 base。丢帧后返回 gap，先 reset_feed 再从新 epoch 的 seq=1 提交完整状态。没有变化时不重复发送。图像生产者可以把 state 替换成 width、height、pixels。pixels 为行优先 RGBA8 的标准 Base64，最多 1048576 像素。完整帧 rgba 和局部 tiles 数据先 zlib 压缩再 Base64 编码。每个块为 [x,y,data]，边长 64，边缘裁剪。该模式会输出可还原的画面，不要记录隐私内容。

## 本地决策与语音

example-policy.json 中 phrases 把完整指令映射到目录内的动作。只匹配归一化的完整句子，拒绝不完整语句。predict 统计当前会话中同一设备已匹配的任务顺序，达到两次且占比至少 75% 时可给出 prediction 提示，不会自动执行。未命中的 intent 只有显式指定已配置的 route 且设置 --models 时才会调用模型。

```sh
printf '%s\n' '暂停手机' '继续手机' '停止手机' | use-live --stream example-stream.json --policy example-policy.json --voice
```

--voice 的输入是每行一句最终识别结果。可选 --speak 使用 say 或 espeak 播报固定状态，下一条指令会打断播报。建议使用耳机并选择不易误触的指令。不要把支付、发送、删除等敏感操作绑定到语音。

voice_source.py 需要自行安装 openai-whisper、PyTorch、FFmpeg，麦克风另外需要 sounddevice 和系统录音权限。只加载你信任的本地模型。测试文件可用 --files 替换 --microphone。仅运行以下带麦克风开关的命令才开始采集。分段识别存在等待时间。

```sh
python3 voice_source.py --model /path/to/base.pt --language zh --microphone | use-live --stream example-stream.json --policy example-policy.json --voice
```

## 可选模型

--models 指向可信的 JSON 配置，例如 `{"planner":["./apple_stream","planner"],"judge":["./apple_stream","judge"]}`。这两个数组是本机进程参数，绝不能来自模型或外部页面。macOS 27 SDK 可用 `xcrun swiftc apple_stream.swift -o apple_stream` 编译示例，需要系统模型可用。每个角色复用一个独立进程。可将两个角色分别配置为不同供应商的程序。模型只接收任务文本和选项别名或结果枚举，远程程序会把这些信息发出本机。

```json
{"op":"intent","id":"q","text":"Check the browser","route":"observe"}
```

规划器从本地目录的有限选项中选出一行字母。首行可提前开始调度。查看 selected 中的 tasks，等全部 done 事件后，使用 `{"op":"review","id":"audit1","tasks":["q_1"],"audit":true}` 强制复核。未指定 audit 且全部匹配时在本地复核。模型结论不能替代设备回执。工作进程协议为 NDJSON，输入含 id、prompt，输出为同一 id 的 delta 事件（text）以及 done 事件（usage，含 input、output、cached 非负整数）。模型停止或断连不会重发动作。

## 离线验证

```sh
python3 -m unittest discover
python3 stress_live.py
```

合成数据测试不会操作实体设备。真实网络、系统工具、授权状态和前台界面会影响实际延迟与成功率。
