# K10 无线输入开发与实板调试档案

## 当前板子的启动流程

1. 开机按 A 进入开发模式。K10 开启自己的配网热点；如果已有可用的 Wi-Fi 配置，它也会接入该网络，并显示 `LAN:` 地址。这时开发会话空闲，可以接收无线部署。
2. Mac 或 Windows 与 K10 在同一网络时，使用局域网 IP 打开 `/status`。用 `ota_client.py` 将应用打包，经 Wi-Fi 写到另一个应用槽，校验、重启并试运行。
3. 电脑看到新版本持续运行，确认后把它设为已保存版本。下次开机按 B，运行最近确认的应用。试运行失败会回退，按 A 可继续开发。

开启此流程时对板上的 Python 启动文件做了一次 USB 更新。配网页和重试逻辑也通过 USB 更新了板上常驻 Python 文件。后续输入应用从 A 经 Wi-Fi 部署。配网页改动和关联验证见 [配网更新和读回校验](boot-contract/provisioning-scan.json)及 [启动与联网记录](boot-contract/hardware-validation.json)。开机按 B 已由现场人员确认启动过原有语音应用。

## 复用入口

在项目根目录运行。Windows 可把示例中的 `python` 换成 `py` 或虚拟环境的 Python。

```sh
python ota_client.py status --host <板屏的LAN地址>
python validate_sensor_lab.py --host <板屏的LAN地址> --profile climate
python validate_sensor_lab.py --host <板屏的LAN地址> --profile camera --profile microphone --profile audio_camera
python validate_wifi_transport.py --host <板屏的LAN地址> --camera
```

| 输入或任务 | 入口 | 可复用点 |
| --- | --- | --- |
| 温湿度 | `--profile climate` | AHT20 分为触发和读取两步，检查忙位和 CRC，网络轮询在等待转换时仍可继续 |
| 环境光 | `--profile light` | LTR303 双通道换算。可用遮光、恢复光照验收 |
| 三轴加速度 | `--profile accelerometer` | SC7A20 有符号数据。可用翻转、静置对比。这里的 XYZ 是加速度原始值 |
| 按键和联动 | `--profile buttons`、`--profile controls` | A/B 低有效，短按须跨两次采样。用 `--observe-seconds 30` 或更长时间记录动作 |
| 相机 | `--profile camera`、`--profile camera_stress` | 160×120 RGB565 单缓冲，浏览器从 `/camera` 读取 `/frame`。并发档对两路 HTTP 取帧 |
| 双麦克风 | `--profile microphone` | `StereoCapture` 分块采样；接收器用序号、时间戳和字节数检查丢块、实际速率及间隔 |
| 音视频加传感器 | `--profile audio_camera` | 视频、立体声和低带宽输入同跑，检查 DMA、帧与音频连续性。只有实测通过的组合可作为后续默认值 |
| 无线传输与恢复 | `validate_wifi_transport.py` | 断开 HTTP、重复块、错序、校验失败、取消、写入中重启、确认后重启和回滚；`--camera` 在准备传输期间顺带读帧 |

可复用板端文件在 [sensor_lab](../apps/sensor_lab/)，包括 `inputs.py`、`audio.py`、`profiles.py` 和 `app.py`。每轮生成的 `settings.py` 选定组合。电脑端在 [input_audio_receiver.py](../input_audio_receiver.py)，可通过本机浏览器播放最近的 WAV；浏览器页面源码位于 `firmware/project_program.py` 和对应接收器内。分析电脑回放时要取本轮音频配置 `receiver.json`。电脑主动请求板上的帧和 PCM 块；让 K10 主动上传视频时复用 [camera_push](../apps/camera_push/) 与 [camera_relay.py](../camera_relay.py)。

## 排障记录

| 现象 | 证据、处理和以后怎么查 |
| --- | --- |
| A 打开 `LISTENING`，B 原来启动相机旧例 | 调整常驻启动分支。A 从空闲开发模式进入，B 只认最近一个已确认应用。内部试运行重启与人工按 A 分开。复查 OTA 状态的 `active_version`、`running_version`、`pending` 和 `boot_id`。 |
| K10 配网反复 `No AP found (201)` | 手机热点已被 K10 扫到，实测信号约 −33 dBm；点选中文 SSID 后仍报 201。检查驱动发现旧断开原因可能保留到新连接成功。应用改为每次给完整的 20 秒窗口，取得 IP 才保存，手机热点原名复测连接成功。以后先看扫描是否有目标，再看关联和获址阶段。加密热点须填目标 Wi-Fi 的密码，K10 的热点密码用于加入配网热点。[驱动状态实现](https://github.com/micropython/micropython/blob/v1.26.0/ports/esp32/network_wlan.c) |
| 浏览器一直接收但画面几乎黑 | 历史截图像素平均值约 4.84/255，同次正常局域网样本约 149.31/255。看帧计数之外还要比较帧亮度和哈希，移动镜头可辅助判断。局域网 `/frame` 有新帧后，再查转发服务和公网 HTTP 状态。见 [黑帧对照](camera-public/black-frame-check.json)和 [局域网画面](camera-public/live-lan-validation.json)。 |
| 临时公网地址不稳定 | 曾遇外部通道 HTTP 429。先用局域网核验采集和收帧，避免把临时转发限流计为摄像头故障。公网结果见 [临时观看页验证](camera-public/public-validation.json)。 |
| Wi-Fi 后初始化相机报 DMA 分配失败 | 早期实板相机先启动能取帧；Wi-Fi 先启动时原生相机分配连续 DMA 失败。维持相机先申请单缓冲，读取首帧再启动 Wi-Fi。记录 `esp32.idf_heap_info(0x808)` 的最大连续块，Python 堆和 PSRAM 余量只能作为另两项指标。见 [ DMA 资源基线](../CAMERA_PSRAM_PLAN.md#新功能开发前的资源基线)。 |
| 双路麦有数据，屏幕仍停在 `LISTENING` | 原始双路输入峰值曾在板上实测。连续无板载口令事件时看原生启动、麦克风 codec 和命令事件计数。重做独立运行模式后，实板收到「笑脸」「苦脸」两条口令，语音推理在 K10 完成。见 [双麦峰值](voice-face/mic-metrics-validation.json)和 [离线语音验收](voice-face/offline-validation.json)。 |
| USB 能看到设备名但维护口没有回包 | 一次性修改常驻文件时关闭其他串口工具，按 RST 留在开机菜单后再读板身份和文件哈希。此次复测恢复了串口写入；普通应用仍走无线。 |
| OTA 确认成功，但 `/sensor-lab/state` 返回 404 | 运行器会在 `start()` 返回后安装 OTA 路由，覆盖应用此前设置的处理器。传感器应用改在第一次 `tick()` 挂载路由，并把其他请求交给已有处理器。首轮失败包、HTTP 404 样本与中止前记录保留在 [第一轮](sensor-lab/20261207T162143665046/summary.json)；修正后的证据按新的时间戳归档。 |
| 相机和双麦一起启动后触发 OTA 回退 | 首次并发组合的一个应用轮询耗时 1,835 ms，超过固件 1,500 ms 的试运行预算，已回到上个确认版本。将独立相机、独立双麦和联网后再开始采集的并发版本分别对照。该报错确认了超时回退，不能单凭这一条判定 DMA 耗尽。见 [失败原文](sensor-lab/20261207T162853897855/audio_camera/result.json)。 |
| 电脑能解码双声道，声音仍有断续 | 首轮独立双麦成功启动，电脑收到 51 个可解码块并测出两路峰值；27.6 秒内收到的 PCM 只相当于 3.264 秒，还有 67 个序号缺口。记录中最大采集时间间隔 3.371 秒，最大主机到达间隔 3.442 秒，板端采样表也有约 2 秒的 HTTP 往返。需要分开看实际采集速率和网络丢块。见 [首轮音频](sensor-lab/20261207T162853897855/microphone/result.json)。 |
| 低带宽组合出现历史温湿度错误计数 | 首轮组合观察窗口内测量连续，起始采样时已有一条 AHT20 帧错误。旧实现把忙位、帧短和校验出错合为同一原因。新代码区分这三种情况，对忙位非阻塞重读，最多等待 260 ms。参见 [组合原始结果](sensor-lab/20261207T162853897855/controls/result.json)。 |

## 证据和网络兼容性

- [历史证据索引](sensor-lab/evidence-index.json)保留首次心跳部署、独立语音、局域网相机和公网相机的对应文件。最小应用首次 OTA 和重启已在实板确认，见 [原始心跳部署记录](devkit-runs/ota-smoke-20261207T001934-a3a41a/summary.json)。
- [当前 Mac 经手机热点的复测目录](sensor-lab/20261207T162853897855/)保存每个组合的 `package.json`、逐次采样 `samples.jsonl`、`result.json` 和整轮 `ota-requests.jsonl`。查看 `checks` 中的布尔值及错误原文。
- [无线异常模拟](wifi-transport/loopback-20261207T031639/summary.json)是本机回环 HTTP 测试。断开一条 TCP 连接、Wi-Fi 射频断开和电源重启分别登记，避免混淆恢复条件。
- 设备密钥和录音调试令牌需在实际开发机上配置，历史地址只供复盘。持续保留采样、哈希和统计，接收器在内存保留最近的声音便于浏览器回放。

| 主机 | 组网 | 当前证据 |
| --- | --- | --- |
| macOS | 手机个人热点 | 同一热点配网恢复，真实 OTA 轮次见上方。作为独立网络样本 |
| macOS | 同一路由器 | 历史无线部署、浏览器画面有证据。待用本轮同参数重跑以公平比较 |
| macOS | 电脑开热点 | 待测 |
| Windows | 同一路由器 | 待测 |
| Windows | 电脑开热点 | 待测 |

对照固定设备、应用版本、分辨率、采样率、客户端数量和持续时间。每轮记录主机系统、网络类型、采样时长、OTA 字节数及耗时、状态延迟、收帧率、音频实际速率及丢块、最低 DMA 连续块，以及断网到恢复的时间。只在有同条件数据时比较哪个网络更快。

## 2026-12-07 手机热点实板轮次

Mac 和 K10 接入同一个手机热点。K10 配网成功后以板屏 LAN 地址访问 OTA，读回常驻文件哈希匹配。以下输入应用全程经 Wi-Fi 部署。各组状态响应的中位数来自该组原始日志，板载温度未经外部温度计校准。组间的应用配置和负载有变化。

| 组合 | 实板结果 | 状态请求中位 | DMA 最小连续块 |
| --- | --- | ---: | ---: |
| 温湿度 | 8/8 次状态回包，有连续测量；35.21–35.26 °C，44.75–44.84% RH | 182 ms | 15,360 B |
| 环境光 | 9/9 次状态回包，320.70–323.58；遮光因果测试单列 | 215 ms | 15,360 B |
| 三轴加速度 | 9/9 次状态回包，XYZ 有变化，观察到 `tilt` 输出 | 222 ms | 15,360 B |
| A/B 按键 | 10/10 次状态回包，读到了松开状态；按下事件单列 | 214 ms | 15,360 B |
| 低带宽组合 | 16/16 次状态回包，四项计数递增 | 261 ms | 15,360 B |
| 相机加低带宽输入 | 5/5 次主机取帧；板端帧计数增 21 | 945 ms | 2,048 B |
| 相机双客户端 | 12/12 次主机取帧；板端帧计数增 49，普通重启保留版本，故障版本自动回退 | 245 ms | 2,048 B |
| 双麦加低带宽输入 | 12/12 次状态回包，两声道 PCM 可解码；51 块，缺 67 块，连续性未通过 | 911 ms | 10,240 B |
| 相机、双麦和低带宽输入 | 应用轮询 1,835 ms 超过 1,500 ms，试运行回退 | 未完成 | 未测得 |

原始数据见 [该轮汇总](sensor-lab/20261207T162853897855/summary.json)。相机的网页路由和帧字节均通过了该轮检查；每个用例的 `package.json` 保留实际板端版本。一次手动观察赶上相机档重启，样本中无 `controls`，移出按键验收。见 [手动观察的原始数据](sensor-lab/20261207T164438331075/samples.jsonl)。

同网络下的 [无线异常实板试验](wifi-transport/20261207T164650-064/summary.json)已跑完。重复上传同一块保持偏移，开新 HTTP 连接能继续同一上传，错序、篡改块、缺块确认和 SHA-256 不一致均被拒绝。未完成的上传在重启后清除，已确认的测试版本能重启保留，再通过回滚恢复先前相机应用。相机与暂存上传同时进行时取帧 7/7 次。这里的 `reconnect_resume` 是重新打开 HTTP 连接的结果。

板端主动断开 STA 也做了单独实测。K10 在同一次启动中用 **7,073 ms** 接回当前手机热点，前后 `boot_id` 相同。测试包结束后恢复了 `controls`。见 [原始重连记录](wifi-transport/sta-20261207T170023-885/summary.json)和 [可复用脚本](wifi-transport/recheck_station.py)。复测时用 `python evidence/wifi-transport/recheck_station.py --host <板屏的LAN地址>`，它会通过 Wi-Fi 部署一次临时测试应用。

第二轮提高音频批量和缓冲容量，并降低文字刷屏频率。双麦短测收到 186 块，可解码为 11.904 秒音频，观察跨度 25.119 秒，仍有 86 个序号缺口。相邻采集块的最大时间间隔为 1.406 秒，表明断续涉及板端实际采样节奏，单纯增加 HTTP 缓冲无法满足连续性。相机与语音同时启用、联网后再取帧的版本仍在 1,809 ms 处触发超时回退。保留这两个组合供后续定位。见 [第二轮原始数据](sensor-lab/20261207T164953620062/summary.json)。

[实物联动观察](sensor-lab/20261207T165806039826/summary.json)取得 36/36 次状态回包，事件环记录到 `tilt`、A 按下/松开并暂停、B 按下/松开并切换手动状态。暂停优先级更高，所以该顺序下输出继续保持 `paused`。观察窗口里的环境光约 337–342，未记录到 `dark`，遮光联动保留为待复测。温湿度没有新增错误，启动累计仍有一条 AHT20 忙超时。

实板测试结束后已用 Wi-Fi 将语音表情应用重新部署为 B 的已确认版本 `voice-face-ab-20261207T170257`。现场按 RST 再按 B，屏幕进入 `LISTENING`。试运行包和读回记录见 [语音应用恢复](voice-face/after-sensor-campaign/summary.json)。
