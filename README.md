# K10 本地 USB 摄像头测试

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
