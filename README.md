# 荣耀智能摄像机（honor_camera）· Home Assistant 自定义集成

> 基于荣耀 / 华为智选智能摄像机（大拿 Danale OEM）官方 App 协议复刻的 Home Assistant 自定义集成。
> 通过华为 CAS 账号登录大拿云，拉取账号下的摄像机列表与告警消息；实时画面在后台自建隧道或拉取云端转推流，由常驻 ffmpeg 管道持续解码并缓存最新快照。

## 功能概览

- **华为 CAS 账号登录**
  - 手机号 + 密码：受信任设备约 3 秒免短信直接完成；触发二次验证时自动进入短信验证码一步。
  - 凭据兜底：粘贴 `access_token` / `access_key` / `secret_key` / `user_id`（`user_name` 可留空），用于触发风控、不方便收短信的场景。
- **大拿云 token 自动续期**：`RefreshAccessToken` 轮换制，登录成功后无需再次输入账号密码。
- **设备与告警轮询**：`MyAllDeviceList`（设备列表）、`GetDevMsgList`（告警消息），默认 60 秒轮询一次。
- **实时画面（两种取流方式，可在选项中切换）**
  - **EUC 私有隧道（`euc`，默认）**：后台自建大拿 EUC 私有隧道，复刻命令握手与两层媒体加密链路，重组出 HEVC 裸流后由常驻 ffmpeg 管道解码出快照。
  - **云端转推流（`cloud`）**：设备在云端开启转推时，拉取 `GetWatchUrl` 下发的 `pull_url`（RTMP / FLV / HLS），ffmpeg 直接拉流解码出快照。

## 实体

一个账号对应一个集成条目；登录成功后在配置步骤中勾选要接入的摄像机（默认全选），被勾选的设备各成为一个设备，挂在该条目下。未勾选的设备不会生成实体。

| 平台 | 实体 | 设备类 | 数据来源 |
| --- | --- | --- | --- |
| `camera` | 摄像机 | 主实体 | 按选项取流方式：云端转推流拉流，或自建 EUC 隧道取 HEVC 快照 |
| `binary_sensor` | 在线状态 | CONNECTIVITY | 设备列表 `online` 字段 |
| `binary_sensor` | 移动侦测 | MOTION | 最近一条告警消息，120 秒时间窗内判定为有人移动 |
| `sensor` | 最近告警时间 | TIMESTAMP | 最近一条告警消息的 `alarm_time` |

## 安装

### 手动安装

1. 将 `custom_components/honor_camera` 整个目录复制到 Home Assistant 配置目录下的 `custom_components/`。
2. 重启 Home Assistant。
3. 在「设置 → 设备与服务 → 添加集成」中搜索「荣耀智能摄像机」，按提示登录或粘贴凭据；登录成功后在设备列表里勾选要接入的摄像机。

### HACS（自定义仓库）

将本仓库添加为 HACS 自定义仓库，类型选「Integration」，搜索 `honor_camera` 安装后重启 Home Assistant。

## 配置选项

集成创建后可在「选项」中按设备切换实时画面取流方式（`stream_mode`，按设备分别保存）：

1. **选择摄像机**：列出账号下全部摄像机（单台也会列出），每项标注「设备名（当前：取流方式｜云端转推：支持/不支持/未知）」，勾选需要更改的设备。
2. **选择取流方式**：将上一步选中的设备切换为下列方式之一；未勾选的设备保持原方式不变。未开启云端转推流的设备不提供云端选项，后端也会拦截，不会切到不可用的云端方式。

- `euc` EUC 私有隧道（默认）：客户端自建隧道，两层 AES-CBC 解密重组 HEVC，不依赖云端转推能力。
- `cloud` 云端转推流：ffmpeg 拉取云端 `GetWatchUrl` 下发的流地址；需设备在云端开启转推（`CheckDeviceStreamType is_stream=1`），否则实体属性会提示「设备未开启云端转推流」。

保存后集成自动重载，选中设备的相机实体按所选方式取流。

## 工作原理

### 登录与云接口

1. 手机号 + 密码（或凭据）走华为 CAS 登录，换取华为 `access_token`。
2. 调大拿云 `ProduceAccessToken` 换取大拿 `access_token` / `access_key` / `secret_key` / `user_id`。
3. 后续业务接口统一带大拿 token；临近过期时由 `RefreshAccessToken` 自动续期。

### 云端转推流（cloud）

设备在云端开启转推（`is_stream=1`）时，`GetWatchUrl` 下发 `pull_url`（19=RTMP、20=FLV、21=HLS），ffmpeg 直接拉流解码。若设备未开启转推，接口返回不支持错误，集成如实报错、不伪造画面。

### EUC 私有隧道（euc，默认）

画面封闭在大拿 P2P / relay 私有隧道内，集成在客户端侧复刻了整条链路：

- **握手序列**：`RelayInit → EchoTest → StartVideo → DevEucHb 心跳`（流期间约每 2 秒上行一次心跳保活）。
- **命令信令链**：外壳 protobuf 组包，内层 pb 用命令密钥做 Twofish-256/ECB（PKCS7）加密；命令密钥为 `MD5_hex(method + req_id + "DaNalEsZ")` 的 32hex ASCII。
- **媒体密钥派生**：`dk = PBKDF2-HMAC-SHA256(security_key, device_id 32hex ASCII, iter=1, dkLen=32)`；一层 key=`dk[:16]`、IV=`dk[16:32]`（会话恒定）。
- **媒体解密**：每个媒体帧内联 48B 会话包，一层 CBC 解出二层 key=明文前 16B、IV=明文次 16B（逐片轮换）；二层 CBC 解媒体块，**解密后剥离 PKCS7 填充**。
- **重组**：同一 `ts` 下按 `seq=1..totseq` 排序拼接成完整 NAL；单片直接吐出；非视频块按 `data_code` 丢弃。
- **调度**：对照大拿 App 的三级队列模型——收帧先入有界抖动缓冲队列，独立喂码线程按源帧时间戳对齐限速后写入常驻 ffmpeg 管道，stdout 解码切帧并缓存最新 JPEG，不再每次取图重开进程；积压时丢弃非关键帧保关键帧。

## 依赖与系统要求

- Python 依赖：`requests>=2.20`；`cryptography` 由 HA 环境提供；Twofish-256 为集成内置纯 Python 实现，无第三方依赖。
- 快照解码：需要系统中可用的 `ffmpeg`（HA 需能在 `PATH` 中找到，或使用系统自带 ffmpeg）。
- Home Assistant 2025.11 及以上。

## 已知限制

- 两种取流方式当前都只输出 **ffmpeg 解码的 JPEG 快照**，未向 HA 暴露实时 WebRTC / RTSP 连续流源；后端不主动抽帧、每解一帧即覆盖缓存，MJPEG 流按 0.1s 间隔（约 10fps）回读最新帧出图。
- 源流为 1920×1080 HEVC；为降低小内存主机上的软解 / MJPEG 编码负载，ffmpeg 输出快照按等比缩放到 960 宽（960×540）再编码 JPEG（真机实测：全尺寸解码会掉帧并偶发秒级停顿；降分辨率后单帧约 31KB、带宽约 310KB/s，浏览器 Web 端逐帧解码与传输压力明显下降）。
- 首帧受设备 GOP 关键帧间隔限制，冷启动后可能需要数秒才出画面，属正常现象。
- MJPEG 快照流在浏览器 Web 端逐帧解码，负担高于 HA 原生 App；同一台设备在手机 App 流畅、电脑浏览器偏卡，多为浏览器解码 / 网络路径所致，非后端供帧异常。
- 实时画面依赖设备在线：EUC 模式还需大拿 relay 可达，云端转推流模式还需设备支持转推；握手或解码失败时实体如实返回空画面，不伪造图像。
- 协议为逆向复刻，可能随官方 App / 服务端更新而失效；图形验证码风控需先在手机 App 正常登录一次后再重试。

## 实体未出现时的排查

- 确认 HA 机器的 `custom_components/honor_camera/` 目录文件完整，尤其 `camera.py`、`euc.py`、`twofish.py`；手动或 HACS 同步后**重启 Home Assistant**（不要只覆盖部分文件）。
- 在「设置 → 实体」里按 `camera.` 搜索，确认视频实体是否只是处于不可用状态而被前端隐藏。
- 查看 HA 日志中 `honor_camera` / `camera` 相关报错；`camera` 实体在后台隧道就绪后才出快照，首次打开可能需要数秒。
- 相机实体属性里可查看当前取流方式（`stream_mode`）、云端拉流地址（`cloud_url`）、流类型（`watch_type`）与最近一次错误（`stream_last_error`）。
- 现有旧条目无需重新登录：升级后自动纳入账号下全部已选设备；如需增减设备，删除条目后重新添加并勾选。

## 目录结构

```
custom_components/honor_camera/
├── __init__.py          # 集成入口、平台注册
├── api.py               # 大拿云 REST 客户端（登录 / 续期 / 设备 / 告警 / 云端拉流地址）
├── caslogin.py          # 华为 CAS 登录链路复刻
├── config_flow.py       # 配置流程（账号密码 / 凭据 / 设备选择 / 取流方式选项）
├── coordinator.py       # 数据协调器：轮询设备与告警
├── entity.py            # 公共设备实体基类
├── camera.py            # camera 实体 + EUC / 云端两类后台会话、常驻 ffmpeg 管道解码
├── binary_sensor.py     # 在线状态 / 移动侦测实体
├── sensor.py            # 最近告警时间实体
├── euc.py               # EUC 隧道：命令握手、两层 AES-CBC、帧重组
├── twofish.py           # 纯 Python Twofish-256（ECB + PKCS7）
├── const.py             # 常量与设备身份档案
├── manifest.json        # 集成清单（domain / 版本 / 依赖）
├── strings.json         # 默认文案
├── translations/        # 中文文案（zh-Hans.json / zh-CN.json）
└── brand/               # 集成图标与 Logo
```

## 免责说明

本项目为个人逆向研究与 Home Assistant 自用用途，接口与私有协议版权归原厂商所有；请勿用于商业用途。使用本集成产生的账号与设备操作风险由使用者自行承担。
