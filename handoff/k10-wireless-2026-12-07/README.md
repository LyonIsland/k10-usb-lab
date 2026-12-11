# K10 无线开发交接包

这份交接包用于把 K10 当作输入设备开发。在 A 模式通过 Wi‑Fi 部署应用，电脑通过局域网读取摄像头、双麦克风和板载传感器。确认成功的应用会保留，重新开机按 B 可运行。

**2026-12-08 更新**　收录 12 月 7 日晚间的实板补测、原始数据及复用脚本。

**2026-12-11 更新**　原演示台新增 USB 有线视频，继续支持 A 无线部署与 B 启动。USB 演示使用板端 JPEG，默认 160×120，有线基准为 20.97 fps；横屏 240×176 为 13.04 fps，竖屏 240×320 为 9.36 fps。96×96 RGB565 的基准最快，为 24.94 fps。

- [演示台启动与使用](k10-usb-lab/README.md#网页演示台) · [课堂输入开发规范](k10-usb-lab/INPUT_STANDARD.md)
- [USB 板端程序](k10-usb-lab/device/usb_video_probe.py) · [USB 接收与协议](k10-usb-lab/usb_video.py) · [测试脚本](k10-usb-lab/validate_usb_video.py)
- [JPEG 安装与编译](k10-usb-lab/native/k10jpeg/README.md) · [实板基准](k10-usb-lab/evidence/usb-video-20261211/benchmark-summary.json) · [Chrome 回放验证](k10-usb-lab/evidence/usb-video-20261211/console-verification.json)

## 从哪里开始

| 内容 | 文件或目录 |
| --- | --- |
| 实测结果、故障复盘、兼容性和待复测项 | [无线开发与调试手册](k10-usb-lab/evidence/K10-WIRELESS-DEBUG.md) |
| 本次实测、历史试验和恢复后的版本 | [证据索引](k10-usb-lab/evidence/sensor-lab/evidence-index.json) · [最新轮次索引](k10-usb-lab/evidence/sensor-lab/current-campaign.json) |
| 板端 A/B 启动、配网、无线部署运行器 | [启动程序](k10-usb-lab/firmware/main.py) · [配网和摄像头](k10-usb-lab/firmware/project_program.py) · [无线应用运行器](k10-usb-lab/device/ota_runtime.py) |
| 板端可复用输入模块 | [温湿度、光照、三轴加速度和按键](k10-usb-lab/apps/sensor_lab/inputs.py) · [双麦采集](k10-usb-lab/apps/sensor_lab/audio.py) · [组合配置](k10-usb-lab/apps/sensor_lab/profiles.py) |
| 电脑端、浏览器和示例应用 | [无线工具](k10-usb-lab/ota_client.py) · [音频接收与浏览器回放](k10-usb-lab/input_audio_receiver.py) · [视频接收和观看页](k10-usb-lab/camera_relay.py) · [示例应用](k10-usb-lab/apps/) |
| 实板复测脚本 | [最小无线部署](k10-usb-lab/validate_dev_ota.py) · [输入组合](k10-usb-lab/validate_sensor_lab.py) · [无线异常](k10-usb-lab/validate_wifi_transport.py) · [STA 断开与恢复](k10-usb-lab/evidence/wifi-transport/recheck_station.py) |
| 课堂输入标准和验收 | [课堂输入开发规范](k10-usb-lab/INPUT_STANDARD.md) · [音视频启动诊断](k10-usb-lab/validate_media_diagnostics.py) · [遮光复测](k10-usb-lab/validate_light_stimulus.py) |
| 资源预算与项目完整说明 | [相机与 DMA 资源基线](k10-usb-lab/CAMERA_PSRAM_PLAN.md) · [原项目说明](k10-usb-lab/README.md) |

## 在另一台电脑上复用

1. 在终端进入本包里的 `k10-usb-lab`。使用 Python 3.10 或更高版本。需要 USB 装板或读串口时，执行 `python -m pip install -r requirements.txt`。Windows 可把命令中的 `python` 换成 `py`。
2. 在已安装 A Dev 的 K10 上按 A。若要重新配网，连板屏上的配网热点，打开板屏的 Setup 地址，点选目标 Wi‑Fi 并填密码。让电脑和 K10 加入同一网络，记下板屏 `LAN:` 后的 IPv4。
3. 在实际开发机上使用对应这块板的 `.local/dev-key.hex`。同一台板可以从自己的原项目私下复制已有密钥。第一次安装兼容 K10 的 A Dev 时，`install_ota.py` 会处理板端和电脑端密钥。新板安装步骤见[原项目说明](k10-usb-lab/README.md#验证-a-dev-无线部署)。
4. 先读状态，再选需要的测试。示例 `192.168.1.50` 要替换成这块板现在的 LAN 地址。验证脚本会安装测试应用，确认后会成为 B 可运行的版本。

```text
python ota_client.py status --host 192.168.1.50
python validate_dev_ota.py --host 192.168.1.50
python validate_sensor_lab.py --host 192.168.1.50 --profile climate
python validate_sensor_lab.py --host 192.168.1.50 --profile camera
python validate_wifi_transport.py --host 192.168.1.50 --camera
python validate_sensor_lab.py --host 192.168.1.50 --profile microphone --qualify-audio 90
```

测试输出写入项目内的 `.local/`。本交接包随附的历史数据在 `evidence/`，便于同时查看旧结果和新一轮的输出。测试板端重连可以运行 `python evidence/wifi-transport/recheck_station.py --host 192.168.1.50`，该脚本会暂时断开 K10 的客户端 Wi‑Fi 并记录重连时间。

试听双麦时，部署 `microphone` 后，用 `python input_audio_receiver.py --host 192.168.1.50 --receiver-config <本轮的receiver.json>` 启动接收器，再从浏览器打开本机的 `http://127.0.0.1:8771/`。需要相机并行验收上传时，先确认当前运行的是相机应用，再运行 `validate_wifi_transport.py --camera`。

## 实板结论与复测边界

- **已验证**　A 按键进入无线开发，B 启动已确认应用；Mac 与 K10 同连手机热点时完成部署、启停、重启、回退和输入采集。板端主动断开 Wi‑Fi 后 **7.073 秒**恢复，`boot_id` 保持一致。双客户端相机取帧 **12/12** 成功。
- **输入联动**　温湿度、环境光、三轴加速度及 A/B 按键各有实板记录。补测遮光取得 84/84 次状态回包，遮住触发 `dark`，移开恢复 `normal`。[遮光复测](k10-usb-lab/evidence/sensor-lab/light-stimulus-20261207T231650686441/summary.json)
- **双麦缓冲采集通过**　96 块环形缓冲、批次上限 12 块。90.887 秒收 1,410 块，零缺块、无重启，连续 DMA 余量最低 11,264 B。电脑端最长到达间隔 1.629 秒，低延时互动仍待验收。[双麦长测](k10-usb-lab/evidence/sensor-lab/20261207T232111961443/microphone/result.json)
- **音视频并发未通过**　双麦先启动时，Wi-Fi 热点驱动初始化失败。相机与 Wi-Fi 先启动时，电脑收帧 12/12，启动双麦前只剩约 2 KiB 连续 DMA，触发当前配置的 24 KiB 启动保护。[两种顺序和分段耗时](k10-usb-lab/evidence/K10-WIRELESS-DEBUG.md#音视频并发的启动定位)
- **待验证**　低延时双麦、音视频并发、板载口令识别与 Wi-Fi 同跑，以及外接传感器与 Windows、macOS 的同路由器和电脑热点对照。组网比较使用相同版本、采样配置、测试时长和客户端数量。

## 历史记录和密钥

设备开发密钥、测试用上传令牌和临时公网隧道地址已从交接副本中移除。含这些参数的历史包保留原清单和校验值并标记 `evidence_only`。若要重新部署，请从 `apps/` 的可复用源码打包，由验证或部署脚本生成本轮配置。`evidence/` 内历史地址只供排障复盘。

[包内容清单](包内容.json)可用于核对来源和文件数量，[文件校验值](SHA256SUMS)可用于检查传输后是否完整。

此发布副本已脱敏现场设备标识、网络名称与电脑个人路径。
