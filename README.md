# K10 本地开发与调试

## 开机选择模式

开机后屏幕等待右侧单键选择。按 **A** 进入开发，按 **B** 进入运行。同时按下需先松开，再按单键。
按键确认后板子会短暂内部重启，再进入所选模式。以后按 RST 或重新上电会回到选择菜单。
当前板的两个键是低电平有效的 I²C 扩展器输入，A 接 P1.4，B 接 P0.2。

| 模式 | 开机后的行为 |
| --- | --- |
| A · 开发 | 启用保护配网热点，并尝试使用原有 Wi-Fi 配置接入局域网。需要更改网络时，连接屏幕所示热点，再打开屏幕显示的配网地址。开发机和板子接入同一个 Wi-Fi 后，可通过局域网地址访问状态页。摄像头、板载传感器和音频停用。 |
| B · 运行 | 启动现有相机预览与板载应用，继续支持 USB 传感器和调试，板载 Wi-Fi 保持关闭。 |

当前版本的开发模式提供配网与状态页。代码包接收协议留待下一步设计。

### 安装与调试当前版本

当前版本是板上 `main.py` 的应用更新，实测环境为厂商 MicroPython
`1.26.0-preview / 05bed2375-dirty / 2026-04-30`。已运行本仓库实验程序的板上需要保有
`project_program.py`、`forme_k10.py` 和 `lab_support.py`。新板先准备兼容的原生环境与板上依赖。
板上配网页继续使用已有的网络配置文件。

1. 将电脑连接到板子的 USB，执行 `k10.cmd ports`，确认串口号。以下使用 Windows 的 `COM6` 作示例。安装电脑端依赖见[首次使用](#首次使用)。
2. 暂停实验台采样或关闭串口助手。若板子正在运行应用，先按 RST 回到选择菜单，再按文件备份、部署和重启。

```powershell
.\k10.cmd deploy --port COM6 main.py
.\k10.cmd restart --port COM6
```

3. 从菜单选 **A** 后，从实验台或板屏读取地址。连接板上热点进入配网页，或从同一 Wi-Fi 打开局域网地址的 `/status` 确认连通。**B** 通过 USB 查看相机帧计数、传感器与静音状态。
4. 恢复实验台采样，或启动控制台后打开 `http://127.0.0.1:8766/`。如需回退，用部署命令打印的备份目录执行 `k10.cmd restore --port COM6 main.py <备份目录>`，再执行 `restart`。

```powershell
.\.venv\Scripts\python.exe -X utf8 console_server.py --port COM6
```

USB `lab_status.mode` 的三个值是 `select`、`development`、`run`，可用来核对启动状态。
下文的联网相机性能、`check` / `cycle --camera-first`、`validate_camera.py` 与 OTA 安装流程
用于之前的联网实验版本。当前 B 模式用 USB 与板上画面验收。

实板已通过实体 A、B 键验证。A 沿用已有网络配置，热点与局域网状态页就绪，摄像头和
传感器关闭。B 的 Wi-Fi 关闭，USB 回报连续三次新帧，每帧 38,400 B。两种模式均保持静音。
本机记录见 `.local/console-20261203T082908-b22bcac2/mode-validation.json` 和
`.local/console-20261203T083328-23bfaf0b/mode-validation.json`。

## 2026-12-03 联网摄像头与传感器实验记录

当时的联网实验入口使用相机优先、静音、软件 SPI 屏幕和原生 160×120 RGB565 预览。
摄像头与 Wi-Fi 已取得完整应用取帧证据。低 DMA 余量下的硬件 SPI 分块方案仍出现过
看门狗复位，因此没有保留为最终路径。调试过程、性能数据与尚未完成的 PSRAM DMA
目标见 [摄像头测试记录](CAMERA_PSRAM_PLAN.md)。下方较早的失败记录保留作对照。

开始新功能前，先查[资源基线和验收步骤](CAMERA_PSRAM_PLAN.md#新功能开发前的资源基线)。
该节汇总片内内存对账、DMA 余量、屏幕与监控开销，以及新功能接入时要复测的指标。

最终版本通过 3 次普通硬重启、9 次完整 HTTP 验帧，并完成约 3 分钟、74 组摄像头与
传感器联合采样，均通过且保持静音。默认配置下持续取帧约 2.46 fps，HTTP 传图中位
约 1.64 秒。DMA 连续余量最低仍只有 1,408 B，Wi-Fi 优先及原生 PSRAM DMA 方案尚未解决。

本地控制台新增温湿度、光线、三轴加速度、A/B 按键、取帧率和屏幕刷新策略。
默认屏幕每 2 秒刷新，可切换为每秒或暂停板上预览；摄像头与 HTTP 取帧继续运行。
资源页仍分别显示 Python 堆、内部内存与 DMA 最大连续块，不能把它们相加，
也不能把 CPU 频率或单次任务耗时当成 CPU 占用百分比。
资源区按物理容量绘制两张分段油量表：片内 SRAM 512 KiB、外部 PSRAM 8 MiB。
SRAM 表内单列具备 DMA 能力的区域中已占用的部分，以及 DMA 最大连续空闲块。
灰色表示当前池内可分配的空闲空间，指针把池内已用和当前池外容量合计。池外容量
用红色标出，具体用途需要对应固件的内存映射。PSRAM 表内使用 `gc.mem_alloc()` 估算 Python
对象占用，余下的已用空间归入其余占用。遥测按内存池汇总，无法逐个归属到驱动或程序。
暂停或失联后，仪表会变淡并标注历史数据；没有有效读数时不显示占用百分比。

```powershell
# 启动控制台，浏览器打开 http://127.0.0.1:8766
.\.venv\Scripts\python.exe -X utf8 console_server.py --port COM6

# 先在网页暂停采样、释放 USB，再单独运行以下验证；完成后恢复采样。
.\.venv\Scripts\python.exe -X utf8 validate_camera.py --port COM6 --seconds 180
.\.venv\Scripts\python.exe -X utf8 validate_sensors.py --port COM6 --seconds 120
```

两个验证器只采样，不刷写固件；在独立 `.local/console-*/` 目录写入逐条数据和 JSON 汇总。
关键功能看板还可读取 `validate_feature_memory.py --port COM6` 的最近一次结果。
此脚本在控制台运行时自动暂停和恢复采样，进行两轮屏幕暂停、每 2 秒刷新、每秒刷新和
持续 HTTP 传图对照，完成后恢复原预览策略。占用是整池净变化，板上已创建的绘制缓冲
在暂停预览时仍保留。取帧率和 USB 延迟用于比较运行影响。
温湿度、光线、加速度及 A/B 状态已完成 120 秒、239 组读取验证，全部返回有效读数。
这不代表传感器已校准，A/B 的按下/松开过程也尚未完成实物验证。

本轮只部署 `main.py`；板上的私有配网文件保持原状。OTA 开发组件尚未在本轮安装、
实板 Wi-Fi 更新验收仍未完成，不能由下方离线 OTA 测试的通过推断已烧录成功。
离线自检：42 项测试中 40 项通过、2 项 POSIX 串口测试在 Windows 跳过；`main.py`
通过 `mpy-cross` 编译。实板 `capabilities` 查询也已验证，不再触发音频实例化。

## 早期实验：Wi-Fi 更新应用与常驻开发组件

早期 OTA 原型展示应用层更新流程：一次 USB 安装后，电脑通过局域网 HTTP 上传 Python 程序包，
板子校验、切换应用槽并重启运行。它不重刷 ESP32 整片固件。原有静音设置继续生效。
原型记录对应提交 `8365ceb`，尚未完成实板无线更新验收。开机选择模式目前提供配网与状态页，
代码包传输需要后续接入。

| 部分 | 板上位置 | 更新方式 |
| --- | --- | --- |
| 常驻开发组件 | `main.py`、`lab_support.py`、`ota_runtime.py`、原有板级适配程序 | 单独通过 USB 安装；应用 OTA 不接受这些路径 |
| 用户应用 | `user_apps/a/`、`user_apps/b/` | Wi-Fi 上传到非活动槽，验证后切换 |
| 版本状态 | `dev_state.json` | 开发组件管理，临时文件写入后重命名 |
| 设备认证密钥 | 板上 `dev.key`；电脑 `.local/dev-key.hex` | 安装时生成或复用，不放进应用包或网页 |

这是更新接口与目录的分离，**不是 Python 安全沙箱或硬件写保护**。应用和开发组件共享
MicroPython 解释器；任意 Python 仍能直接操作文件系统、改硬件寄存器或阻塞主循环。
只运行自己信任的程序。若需抵御任意应用破坏，需进一步制作含只读常驻模块的定制固件，
并限制应用权限。当前状态接口会重新计算常驻文件 SHA-256；上传端在确认前比较哈希。

### 一次 USB 安装

先在控制台暂停采样并释放串口，再执行（端口以 `k10.cmd ports` 为准）：

```powershell
.\.venv\Scripts\python.exe -X utf8 install_ota.py --port COM6 --expected-device K10ID-dcb4d92b4d34
```

安装器保存原应用及被替换的扩展文件，核对设备标识，校验传输哈希后安装并重启。
备份在 `.local/<本轮目录>/`。原有配网文件和 `project_program.py` 保留。
首次启动采用 Wi-Fi 优先保护状态；不会为了 OTA 再触发摄像头优先实验。
安装失败应先检查日志与备份，不要反复强制重启。安装后从遥测取得实际 LAN 地址。

### 程序包与应用接口

最小 `app.py`：

```python
def start(board):
    board.text({'text': 'My Wi-Fi app', 'font_size': 24})

def tick(board, now_ms):
    pass

def status():
    return {'mode': 'ready'}
```

`start(board)` 必须存在；`tick(board, now_ms)` 和 `status()` 可选。主循环反复调用
`tick`，应用用 `time.ticks_diff()` 实现计时，避免长时间 `sleep` 或自己的无限循环。
`tick` 返回后若耗时超过 200 ms，会触发回退；完全阻塞时依靠 30 秒看门狗尝试恢复。
底层驱动卡死仍可能需要物理复位，不能保证所有硬件故障自动恢复。
`status()` 返回可 JSON 序列化的字典，序列化长度不超过 512 字符。
应用内辅助模块使用相对导入，例如 `from . import helper`。

包允许 1–6 个扁平目录的 `.py` 文件，必须包含 `app.py`，单文件最多 32 KiB，
总源码最多 64 KiB；不接受路径、常驻文件名、额外配置和任意压缩包。
版本号必须唯一且最多 40 字符，使用英文字母、数字、点、下划线或短横线。
本地打包和设备激活前都会检查语法及 SHA-256。

```powershell
# 准备了两个静音示例：常亮低亮度蓝灯、每秒变化的低亮度绿灯
.\.venv\Scripts\python.exe -X utf8 ota_client.py pack apps/blue --version blue-v1 --output packages/blue-v1.k10.json
.\.venv\Scripts\python.exe -X utf8 ota_client.py pack apps/green --version green-v2 --output packages/green-v2.k10.json
# 以下地址需替换为板子当前 LAN 地址
.\.venv\Scripts\python.exe -X utf8 ota_client.py status --host 192.168.0.106
.\.venv\Scripts\python.exe -X utf8 ota_client.py deploy --host 192.168.0.106 packages/blue-v1.k10.json
.\.venv\Scripts\python.exe -X utf8 ota_client.py deploy --host 192.168.0.106 packages/green-v2.k10.json
.\.venv\Scripts\python.exe -X utf8 ota_client.py rollback --host 192.168.0.106
```

也可以在本机控制台的“Wi-Fi 应用更新”区域选择 `.k10.json` 文件上传。
首次安装前或设备不可达时，页面不会把等待状态显示成已验收。
CLI 上传只用 Wi-Fi；控制台上传时会释放 USB，完成后按原状态恢复采样。
网页是本机工具的操作入口，不把设备认证密钥交给浏览器。

每次写请求使用 HMAC-SHA256 和 30 秒有效的一次性随机挑战；HTTP 不加密源码，
用于可信局域网。新版本必须运行至少 3 秒且经过至少 10 次 tick，上传端检查新启动
标识和健康状态后确认。启动异常、60 秒未确认或试运行时重启会回退。
完整看门狗复位也会尝试回退到保存的上一版本；没有上一版本时保留开发服务。
开始下一次上传会复用旧备份槽，因此中断上传保留当前程序，但旧备份可能已被移除。
同一开机期间重新上传相同包可从已接收的偏移继续；板子重启后需重新上传整个包。
每次成功上传的请求耗时与版本证据保存到 `.local/ota-runs/`。

### 无人值守续跑与验收

`continue_ota_on_connect.py` 仅接受 VID/PID `303A:1001` 且 USB 序列号
`DC:B4:D9:2B:4D:34` 的这块板子。等待期间暂停 USB 采样，避免早期探测干扰启动。
发现它后先只监听到 ready，备份安装常驻组件，再监听新启动至 ready 并取得 IP。
随后关闭 USB，仅通过 Wi-Fi 完成验收。
控制台需先在端口 8766 运行。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-ota-on-connect.ps1 -Hours 12
# 在等待阶段取消；正在更新时脚本会拒绝停止
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop-ota-on-connect.ps1
# 已安装组件后可单独运行纯 Wi-Fi 实板验收
.\.venv\Scripts\python.exe -X utf8 validate_ota_hardware.py --host 192.168.0.106
```

续跑只尝试一次；默认等待 12 小时，失败后记录原因，不无限重烧。不设置开机自启，
电脑需保持开机且不休眠。状态在 `.local/ota-pending.json`，输出在
`.local/ota-auto.stdout.log` / `ota-auto.stderr.log`。只有状态 `complete` 且
`.local/ota-validation/<轮次>/result.json` 的 `passed` 为真，才代表实板验收完成。
测试覆盖错误认证、受保护路径、损坏包、两个版本及新行为、重启保留、手动回退、
启动异常自动回退、中断上传保留当前应用，并最终留下绿灯应用和可回退的蓝灯版本。
自动验收遇到非示例的现有应用会停止，不擅自替换。

2026-12-03 本地准备阶段：设备从 USB 枚举消失且 Wi-Fi 不可达，尚未安装并验收
这版 OTA。离线测试采用模拟硬件和真实本机 HTTP；其通过不代表实板成功。
交叉编译仅作 MicroPython 语法检查，`.mpy` 产物不部署到未知版本的厂商解释器。

## 本机可视化控制台（静音实验版）

本机入口为 **http://127.0.0.1:8766/**，当前局域网入口为
**http://192.168.0.103:8766/**。电脑 IP 改变后，以启动日志打印的地址为准。
8765 已被其他本机程序使用，因此本项目使用 8766，并独占监听端口。

```powershell
cd C:\Users\Administrator\k10-usb-lab
.\start-console.cmd
# 停止后台服务
powershell -NoProfile -ExecutionPolicy Bypass -File .\stop-console.ps1
```

控制台后台运行，不会随浏览器关闭而停止；当前没有设置 Windows 开机自启。
网页提供 Python 堆、内部 RAM、DMA 最大连续块、原生 PSRAM、CPU 频率、
USB 往返时间、应用 tick 耗时、摄像头状态、串口日志和冷启动实验记录。
图表保留最近 900 个样本；完整采样保存到 `.local/console-*/metrics.jsonl`。
请求完成后间隔两秒再采样，实际频率受板上主循环和 USB 延迟影响。
暂停、执行实验或超过 15 秒无新样本时，会标记历史数据过期。

注意统计口径：DMA 和内部 RAM 按能力筛选且重叠，不可相加；Python 堆和原生
PSRAM 的分配器口径不同，也不可相加。tick 耗时和 CPU 频率不是 CPU 占用率。
页面不展示无法可靠取得的 CPU 利用率。

所有网页操作由一个工作线程串行执行。使用 `k10.cmd` 或 `mpremote` 前，
先在网页点击“暂停 / 释放串口”，待操作完成再使用命令行；结束后恢复采样。
网页“普通重启”使用应用 RPC，避免 LVGL 回调吞掉 Ctrl+C 导致 raw REPL 进入失败。
快照操作仍需 raw REPL，失败时先检查记录；不要同时打开其他串口工具。

**静音**：`main.py` 在启动早期及外设初始化后关闭 0x20 I/O 扩展器的功放位，
保留其余输出。扬声器单例替换为静音对象，播放、TTS 和 ASR 启动 RPC 被禁用。
本机实测旧厂商 `Speaker.stop_music()` 使用的 0x2a 命令返回 ENODEV，改用
端口 1 bit 7 的读改写后声音停止，已由使用者确认。没有构造扬声器 I²S 对象。

首次或更新遥测扩展时，在释放串口后执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 install_lab.py --port COM6
```

安装器备份原 `main.py` 和已有 `lab_support.py`，校验 SHA-256 后写入，
再普通重启。原有热点配置与其他应用文件保留。
`device/lab_support.py` 是新增的设备端模块，部署到板上的 `lab_support.py`；
不要把它放进 `firmware/`，否则旧 `k10.py snapshot` 会把它当作必须存在的原始文件。
网页备份会额外保存该模块；安装器的 `.local/*/main-backup` 可用于 `k10.py restore`。

### 可复现的性能实验

网页可启动两轮实验；也可在释放串口后运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 lab_experiments.py --port COM6 --repeat 2
# 仅重测某个条件
.\.venv\Scripts\python.exe -X utf8 lab_experiments.py --port COM6 --repeat 2 --scenarios camera_wifi
```

每轮从硬重启开始，分别测试冷启动运算、受限内存分配、纯相机、Wi-Fi 构造、
Wi-Fi 后相机、相机后 Wi-Fi。试验请求关闭文件并同步后才重启，启动时先消费请求，
再启动 20 秒看门狗；完成或异常后自动回到静音的普通应用。
配置损坏会被跳过，避免无限重复失败试验。未收到试验数据记为工具问题，
不作为板子性能失败证据。观察到异常但成功恢复也不等于功能测试通过。

证据在 `.local/experiments-*/`：每轮 `.log` 保存原生日志，`.json` 保存步骤、
内存、帧大小和耗时，`summary.json` 汇总。控制台从这些真实记录读取结果。
测试不录音、不播放、不驱动电机，也不改 Wi-Fi 凭据。
Wi-Fi 对比试验只构造驱动，不创建未加密热点；不能用其通过来替代 HTTP 共存验证。
相机基准为 160×120 RGB565、单缓冲、每轮 8 帧，耗时不包含显示和网络。
内存测试最高分配 1 MiB 且限制在可用 Python 堆的四分之一以内，只给出已验证下限。

本机 2026-12-02 的关键观察：冷启动 DMA 最大连续块约 120 KiB；纯相机初始化后
约 88 KiB；完整 Wi-Fi 应用中约 15 KiB，尽管 Python 堆仍有约 7 MiB。
Python 堆有余量并不能说明摄像头的内部 DMA 分配能成功。当前证据更支持
内部内存/驱动初始化资源约束，不能直接称为 Python 堆溢出，也尚未定位到具体原生分配点。

两轮受控对比的结果如下（完整证据在 `.local/experiments-20261202T153944/`；
基线和分配在 `.local/experiments-20261202T153258/`）：

| 条件 | 两轮结果 | 观测 |
| --- | --- | --- |
| 冷启动运算 | 通过 | 160 MHz 下 20,000 次固定运算循环约 114 ms |
| Python 分配 / 释放 | 通过 | 64 KiB、256 KiB、1 MiB 均成功，DMA 最大连续块不变 |
| 纯相机 | 通过 | 每轮 8 个完整 38,400 B 帧，取帧中位耗时约 60–62 ms |
| Wi-Fi 构造 | 通过 | DMA 最大连续块从 120 KiB 降至 21 KiB |
| Wi-Fi → 相机 | 两轮失败、均恢复 | `Camera Init Failed`，原生日志为 `cam_dma_config failed` |
| 相机 → Wi-Fi 构造 | 通过 | Wi-Fi 构造后仍能取帧，但 DMA 最大连续块只剩 9 KiB |

最后一项没有激活热点或 HTTP 服务，**不代表完整摄像头网页应用已稳定**。
完整应用摄像头优先启动仍观察到早期失联；应保留日志，不自动无限重试。
主应用新增 30 秒看门狗，但它在 Python 初始化后才启动，不能保证恢复更早阶段的卡死。
必须物理断电恢复时，先只监听启动，避免并发发送命令掩盖第一条异常。

为改善本机交互，静音扩展的主循环每次最多接收 128 个字符，再回到外设 tick，
替代原来每读一个字符就执行一次 tick。实测同类遥测往返从约 3.7–5.3 秒降至
78–141 ms；这是当时负载下的响应测量，不是 USB 物理带宽上限。

最终网页操作验证：温湿度、光照、加速度和 A/B 按键均返回成功；GC 一次回收
141,040 B Python 内存（约 138 KiB），DMA 最大连续块仍为 15,360 B，没有增加。
连续 36 个样本覆盖约 73 秒，遥测往返中位 94 ms，未观察到重启或静音状态丢失。
这段观测不足以证明长时间无内存泄漏。验证记录在 `.local/live-validation.json`
和 `.local/console-stability.json`。

控制台只提供固定静态资源和有限操作 API，不提供任意文件浏览或任意代码执行。
写操作检查 Host、Origin 和页面令牌；局域网可访问它的设备仍可操作板子。
如果换到受防火墙保护的网络后无法从其他设备访问，可在管理员 PowerShell 运行
`allow-console-lan.ps1`，它只开放本子网到此 Python 程序的 TCP 8766。

在接有行空板 K10 的电脑上运行。Codex 可以直接读串口、按文件写入 MicroPython 源码、重启板子，再从同一局域网取帧。设备端包含本轮实验的六个可编辑 Python 文件；运行环境沿用板上带有 `k10_base`、`unihiker_k10` 的厂商 MicroPython 和 Forme 0.3.0 适配程序。适用于当前已配网、已烧入 Forme 摄像头实验程序的板子。空白 ESP32-S3 需要先装兼容的 K10 厂商固件。

## 首次使用

1. 用支持数据的 USB 线连接 K10，关闭占用串口的浏览器调试页或串口助手。电脑和板子连同一个可互访的局域网。
2. 克隆并进入仓库，安装 Python 3.10 或更高版本及依赖。以下为 macOS/Linux 命令。

   ```sh
   git clone https://github.com/LyonIsland/k10-usb-lab.git
   cd k10-usb-lab
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements.txt
   python k10.py ports
   ```

   Windows PowerShell 中使用 `py -3 -m venv .venv`，后续命令的 `python` 可以直接写为 `.\.venv\Scripts\python.exe`。Windows 端口形如 `COM5`，macOS 形如 `/dev/cu.usbmodem…`，Linux 常见 `/dev/ttyACM0`。对照插拔前后端口确认。Linux 遇到权限错误时检查设备所属用户组及当前用户权限。

3. 先对正在运行的板子取一次基线。下面所有命令都要将端口替换为本机实际值。

   ```sh
   python k10.py check --port /dev/ttyACM0 --seconds 30
   ```

   `check` 发送应用层 probe，实时打印运行日志。当前板子如果启动到了 Wi-Fi 优先，预期会以非零状态结束并保存原因。启动原生日志的纯监听命令是 `python k10.py monitor --port /dev/ttyACM0`，按 Ctrl+C 结束。需要抓从第一行开始的日志时，先打开监听，再按一次板上 RST。串口重新枚举为同名时会自动重连，端口名变更时重新指定。

## Windows 本地开发入口

在本机已配置的 `C:\Users\Administrator\k10-usb-lab` 目录打开 PowerShell。
`k10.cmd` 会使用项目 `.venv` 中的 Python，并启用 UTF-8，无需激活环境或修改执行策略。
当前连接的 K10 为 `COM6`；重新插拔后先用 `ports` 确认。

```powershell
cd C:\Users\Administrator\k10-usb-lab
.\k10.cmd ports
.\k10.cmd check --port COM6 --seconds 30
.\k10.cmd monitor --port COM6
```

监听时按 Ctrl+C 退出，再执行其他串口命令。开发时编辑 `firmware` 中的源码，
按文件部署；`deploy` 自动保存目标文件原件并校验写入结果。

```powershell
.\k10.cmd snapshot --port COM6
.\k10.cmd deploy --port COM6 main.py
.\k10.cmd cycle --port COM6 --camera-first
.\k10.cmd cycle --port COM6
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
```

`snapshot` 会中断板上程序，完成后用 `restart` 或 `cycle` 重启。
离线自检中的两个 POSIX 伪终端测试在 Windows 上会跳过，USB 和 HTTP 仍需实板验证。
若启动卡死并持续提示 `Write timeout`，先保存日志，再按板上 RST 恢复。
所有实板日志、结果和应用快照都在 `.local`，不要提交其中的私有配置。

## 让本地 Codex 继续

在仓库根目录打开本地 Codex，可以把下面这段发给它。

> 阅读 AGENTS.md 和 README.md，找出我连接的 K10 串口。先读取当前程序的诊断，保存基线。如果是音频按需版，请运行一次 camera-first 的 cycle，读完整日志和结果。若失败，围绕第一条异常一次只改一个变量，通过 USB 更新相关文件后再测。成功后再做一次普通重启复测。告诉我两次的本次启动模式、实时帧状态和 HTTP 取帧结果。

## 每轮测试与恢复

```sh
# 保存板上六个应用文件。snapshot、deploy、restore 会进入 raw REPL 并中断当前程序。
python k10.py snapshot --port /dev/ttyACM0

# 测已安装的音频按需版。清除上轮保护标记，硬重启，自动读串口并验帧。
python k10.py cycle --port /dev/ttyACM0 --camera-first

# 需要修改启动顺序时，编辑 firmware/main.py 后只写入这一个文件。
python k10.py deploy --port /dev/ttyACM0 main.py
python k10.py cycle --port /dev/ttyACM0 --camera-first

# 再普通重启一次，验证下一次启动仍可连续取帧。
python k10.py cycle --port /dev/ttyACM0

# 回到某次写入前的程序。用那次命令打印的本地目录替换路径。
python k10.py restore --port /dev/ttyACM0 main.py .local/SNAPSHOT_DIRECTORY
python k10.py restart --port /dev/ttyACM0
```

每次 deploy 都先保存目标文件原件，再上传临时文件，校验 SHA-256 后替换并读回校验。restore 核对设备标识和快照校验值。每次命令独占串口；若已开启 monitor，先结束监听。若在复制阶段中断，重试前可用 snapshot 确认板上版本。工具按文件更新应用层程序；这里的 snapshot 是应用源码快照。用户原有的整片 Flash 备份另行保管。

局域网地址通常由串口 probe 自动取得；电脑直接连板子热点时可以加 `--host 192.168.4.1`（以板屏实际地址为准）。公开的 project_program.py 保留 k1001 热点名，从板上的配网文件读取路由器配置，热点密钥由板子随机生成并显示在板屏。只部署 main.py 时，原板上的热点设置继续生效。如需沿用私有定制，在本机快照的代码基础上做改动，勿提交其中的口令。

## 怎样判定成功

每次运行的路径会打印在终端。monitor 和 check/cycle 逐行刷新 `.local/<轮次>/serial.log`。check/cycle 完成后写 `result.json`，退出码 0 表示本轮全部通过，1 表示失败。默认给启动和连接留 60 秒，可以传 `--seconds 90`。电脑要能从板子回报的 LAN 地址发起 HTTP 请求。一次通过要求连续三次匹配的新 probe 都回报本次摄像头优先、有新帧，且每次 GET /frame 都返回 HTTP 200 和完整的 38,400 字节 RGB565 图像。采样间隔约两秒，结果包含各帧长度和 SHA-256。网页能打开、USB ready 或一条旧的取帧成功记录都不足以判定通过。

| 已有实板证据 | 可以确定的事 |
| --- | --- |
| Wi-Fi 初始化前有过一帧 38,400 字节 | 摄像头在该启动顺序下至少成功过一次 |
| Wi-Fi 优先时 dma_largest=21504，随后 cam_dma_config failed | 那次启动中相机 DMA 配置失败；该数值是当时最大连续 DMA 块 |
| 先取帧后，导入外设库时 I2S 分配失败并报 ENOMEM | 那次启动在音频初始化阶段耗尽了可用的相应内存 |
| probe 回报 boot=wifi_first、fresh_frame=false，但历史 stage 为 before_wifi_frame_ok | 最近一次提前取帧记录仍在闪存，当前启动没有新帧 |

音频按需版在尝试摄像头优先之前写入保护标记，热点监听就绪且有帧后清除。启动提前中断会使下次走 Wi-Fi 优先。较早的单次取帧版只在第一次试验摄像头优先；可在 probe 中通过 `audio_startup=deferred` 识别音频按需版。目标是在实板上验证摄像头、热点和局域网 HTTP 能稳定共存。

## 离线自检

```sh
python -m unittest discover -s tests -v
```

测试使用虚拟串口和本机 HTTP，不需要接板。真实传感器、Wi-Fi、摄像头 DMA 和上电顺序仍需要接板测试。串口依赖与设备文件传输分别使用 [pySerial](https://pyserial.readthedocs.io/en/latest/pyserial_api.html) 和 [MicroPython mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html)。
