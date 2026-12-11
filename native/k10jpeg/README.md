# K10 板端 JPEG

`k10jpeg.mpy` 是 ESP32-S3 原生模块。它接受 K10 相机驱动返回的 RGB565，使用 Espressif 的 jpge 编码为 JPEG，输出写入调用方提供的缓冲区。图像编码可以在板上执行，浏览器使用标准的 MJPEG。

## 构建与使用

需要 MicroPython v1.26.0 源码、esp32-camera v2.0.16 源码、ESP32-S3 Xtensa GCC 和 Python 的 pyelftools。编译参数 `CROSS` 是编译器及 C++ 编译器共用的可执行文件前缀（含末尾短横线）。

```sh
make -C native/k10jpeg \
  MPY_DIR=/path/to/micropython-1.26.0 \
  ESP_CAMERA_DIR=/path/to/esp32-camera-2.0.16 \
  CROSS=/path/to/bin/xtensa-esp32s3-elf-
```

构建结果是 `native/k10jpeg/k10jpeg.mpy`。在兼容的 K10 上通过串口将模块安装到 `/k10jpeg.mpy`，读回并比对 SHA-256。常驻启动程序按原流程运行，应用的 `.py` 通过 A Dev 的 Wi-Fi 更新通道部署。进入空闲 A 模式前请从其他浏览器关闭该板的视频流。

交接包附带这块 ESP32-S3 K10 已验证的 [原生模块](prebuilt/k10jpeg.mpy) 及 [SHA-256](prebuilt/SHA256SUMS)。兼容板可用 `python -m mpremote connect <串口> fs cp native/k10jpeg/prebuilt/k10jpeg.mpy :/k10jpeg.mpy` 安装；使用不同固件版本时先核对 MicroPython 原生模块 ABI。

```sh
python validate_jpeg_stream.py --host 192.168.0.254 --deploy jpeg-camera-v1 \
  --seconds 18 --output .local/jpeg-camera/development.json
```

验证工具在确认前检查分辨率、帧边界、序号连续性和板端捕获错误。改变相机尺寸或取帧接口时，可加 `--trial-only --sample-jpeg .local/jpeg-camera/frame.jpg`，先用有横竖边缘的真实场景查看样帧方向和平整度，再确认试运行。确认后，可重启按 B，并再次以相同工具测量。测量时省略 `--deploy`。浏览器打开板端 `http://<LAN>/jpeg`，单个观看端使用 `/stream`。

## 接口

`encode_into(rgb565, out, scratch, width, height, quality)` 返回 JPEG 长度。输出空间不足时返回 0。宽度为 16–320 像素且是 16 的倍数，高度为 1–320，质量为 1–100。RGB565 两字节的高字节在前，`scratch` 至少分配 `width * 16 * 3` 字节，输入、输出和工作区必须互不重叠。建议在相机初始化前分配输出和工作缓冲。相机 DMA、Wi-Fi 与原生代码驻留都需要片内资源，修改分辨率、联网模式或固件后应重复实板验收。

原生模块的适配脚本使用 Espressif v2.0.16 的 jpge 源码，该源码保留了 Rich Geldreich 的公有领域声明。模块编译依赖和相机 API 参见 [esp32-camera v2.0.16](https://github.com/espressif/esp32-camera/tree/v2.0.16)、[MicroPython 原生模块文档](https://docs.micropython.org/en/v1.26.0/develop/natmod.html)。

## K10 实板记录

以下为 r6 和 r7 的历史传输数据。JPEG 质量均为 72，单个客户端。两组均由 A 无线上传、验帧及确认。到帧间隔在电脑侧测量，取帧和编码在板端分别计时。r7 的验收只通过了传输和解码检查，随后确认像素行距需要纠正，见下方画面修复记录。

| 档位 | A 试运行收帧 | 帧率 | P95 到帧间隔 | 取帧中位 | 编码中位 | JPEG 大小中位 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 160×120 | 162 帧 / 18 秒 | 9.02 fps | 178 ms | 3.6 ms | 27.6 ms | 1.76 KiB |
| 320×240 | 61 帧 / 18 秒 | 3.35 fps | 427 ms | 44.3 ms | 107.6 ms | 8.34 KiB |

320×240 应用 `jpeg-qvga-compact-20261210-r7` 确认后，经 USB 触发与 B 按键相同的 Run 启动路径。通过 Wi-Fi 读回同一版本并连续收取 309 帧 / 90 秒，平均 3.43 fps。序号连续、0 捕获错误、0 重连。P95 到帧间隔 356 ms，最大 1,252 ms。板端取帧中位 44.4 ms，JPEG 编码中位 107.8 ms。到帧间隔用于衡量播放连续性，端到端视觉延迟仍需用同步可见动作或画面时钟测量。

兼容性测试中，最初的 `-O3` 模块在相机初始化成功后与双 Wi-Fi 接口共存失败。160×120 和 320×240 均在联网启动阶段出现原生异常，当时最大连续 DMA 块为 1,408 字节。切换到 `-Os` 后，原生代码从 7,956 字节降至 5,639 字节，两种分辨率均联网并连续收帧。320×240 在 Wi-Fi 初始分配后记录到 4,096 字节连续 DMA，视频运行中约 1.6–1.8 KiB。当前测试覆盖单相机和单客户端，音频并发与多客户端仍待验证。

原始串口和帧级测量保存在 `.local/jpeg-native-probe-20261210/`。

## 画面错位修复

该板固件在 `FRAME_QVGA` 下返回 240×320 竖屏扫描线。驱动的 `capture()` 和屏幕封装的 `camera_capture()` 均返回 153,600 字节，恰好等于 320×240 RGB565 的字节数。r7 按每行 320 像素编码，同一个场景在画面上出现四列重影。修复版用驱动输出的每行 240 像素直接编码，网页默认最多放大到两倍 CSS 尺寸。改动取帧设置后需同时核对方向和实际画面，JPEG 文件能解码和字节数正确只覆盖传输层与编码格式。

独立相机应用的默认配置为 `FRAME_QVGA`、240×320。对照原始帧、四色编码自检及无线实拍记录见 `.local/jpeg-geometry-20261210/`。

修复版 `jpeg-portrait-20261210-r9` 从 A 无线确认后，经 B 的 Run 路径重启。B 模式 20 秒连续收到 70 帧，平均 3.49 fps，零捕获错误、零重连。A 和 B 的实拍样帧均可见连续的场景边缘，原先的四列错位和横纹消失。

## 无线演示台的画质档

演示台从 A 无线部署，并在确认前核对 JPEG 尺寸及连续帧。客户浏览器通过本机 `/api/demo/mjpeg` 播放板端视频。选择分辨率后重新部署，按 B 启动已确认的配置。

| 档位 | 相机模式与实际尺寸 | JPEG 质量 | 演示台实测 |
| --- | --- | ---: | ---: |
| 流畅（默认） | `FRAME_QQVGA` 160×120 横屏 | 66 | 8.81 fps，15 秒收到 132 帧 |
| 清晰 | `FRAME_QVGA` 240×320 竖屏 | 72 | 3.27 fps，15 秒收到 50 帧 |

96×96 原始帧排列正常，两次尝试在 Wi-Fi 试运行验帧时遇到连接重置，保留为实验记录。流畅档采集阶段的原始样帧已核对扫描线排列，A 模式的实际 JPEG 在 Chrome 中持续解码，当前镜头视野偏暗。演示台验收结果和样帧保存在 `.local/jpeg-demo-20261210/`。

## USB 视频基准

使用支持数据传输的 USB 线，重启停在 A/B 菜单。测试程序在 REPL 中执行，直接通过原生 USB 串行口读二进制帧。它分别记录板端采集、JPEG 或 RGB332 转换、USB 写入和电脑到帧间隔。

```sh
python validate_usb_video.py --port /dev/cu.usbmodem2101 --seconds 12 \
  --profile link --profile 160-capture --profile 160-raw \
  --profile 160-rgb332 --profile 160-jpeg --profile 240-raw --profile 240-jpeg \
  --output .local/usb-video-baseline
```

端口按本机枚举结果选择，Windows 使用对应 COM 号。先用 `link` 检查原生链路，再按同一光照、分辨率及 CPU 时钟对比视频格式。可用 `--cpu-mhz 240` 和 `--xclk-mhz 20` 分别做单变量对照。结果目录保存逐帧数据及最后一帧，JPEG 应额外打开样帧核对方向、亮度及排列。

### 2026-12-11 实板对照

Mac 经原生 USB Serial/JTAG 实收二进制测试载荷 7.155 Mbit/s。视频在 CPU 240 MHz、相机时钟 20 MHz 下每档单独连续测 30 秒，JPEG 质量为 70。

| USB 档位 | 连续收帧数 | 平均帧率 | P95 到帧间隔 | 最大到帧间隔 |
| --- | ---: | ---: | ---: | ---: |
| 96×96 RGB565 | 748 | 24.94 fps | 45.71 ms | 130.48 ms |
| 160×120 JPEG | 628 | 20.97 fps | 63.52 ms | 130.29 ms |
| 240×176 JPEG | 391 | 13.04 fps | 150.97 ms | 177.82 ms |
| 240×320 JPEG | 281 | 9.36 fps | 173.48 ms | 201.27 ms |

160×120 JPEG 适合作为有线演示的默认档。板端编码中位 18.14 ms，USB 写入中位 1.67 ms。240×320 JPEG 的编码中位升至 69.05 ms，USB 写入中位约 3.61 ms。该尺寸的 RGB565 短测为 4.26 fps，单帧 USB 写入约 173 ms。RGB332 试验采用双像素同时转换，160×120 短测 20.59 fps，样帧可见明显色带。

四轮均按序收到全部已发送的帧，测试期间未断连。到帧间隔来自电脑接收时间。样帧已核对尺寸和排列，当前场景偏虚，文字辨识与光学延迟尚无标靶数据。逐帧记录和样帧保存在 `.local/usb-video-20261211/`。

### 演示台接入

复用 `device/usb_video_probe.py` 的取帧、编码和二进制协议，在本机 `usb_video.py` 维护单个串口会话。主机只保留最新完整帧，浏览器通过本机 MJPEG 播放。用「开始 USB 视频」进入预览，「停止」发送停止指令并恢复 A/B 菜单。主机停止续期后，板端视频脚本会释放相机。

浏览器提供 160×120、240×176 和 240×320 三个 JPEG 档。三档均使用实拍帧在 Chrome 回放验证启停和画幅。基准速度为独立 USB 实板结果，包含现场浏览器、串口启停和断线恢复的联调仍需接板复测。
