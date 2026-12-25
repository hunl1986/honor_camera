# 荣耀智能摄像机（honor_camera）· Home Assistant 自定义集成

> 基于荣耀 / 华为智选智能摄像机官方 App（大拿 Danale OEM，包名 `com.huawei.ipc_honor`）协议复刻的 Home Assistant 自定义集成。

通过华为 CAS 账号登录大拿云，拉取账号下的摄像机列表与告警消息；实时画面不走云端转推流，而是在后台自建大拿 EUC 私有隧道，复刻命令握手与两层媒体加密链路，重组出 HEVC 裸流，由后台常驻 ffmpeg 管道持续解码并缓存最新帧。

## 功能

- **华为 CAS 账号登录**
  - 手机号 + 密码：受信任设备约 3 秒免短信直接完成；触发二次验证时自动进入短信验证码一步。
  - 凭据兜底：粘贴 `access_token` / `access_key` / `secret_key` / `user_id`（`user_name` 可留空），用于触发风控、不想收短信的场景。
- **大拿云 token 自动续期**：`RefreshAccessToken` 轮换制，登录成功后无需再次输入账号密码。
- **设备与告警轮询**：`MyAllDeviceList`（设备列表）、`GetDevMsgList`（告警消息），默认 60 秒轮询一次。
- **实时画面（自建 EUC 隧道兜底）**
  - 选项里填了 `rtsp_url` / `bridge_url` / `snapshot_url` 时优先走桥接 / 快照地址。
  - 未填桥接地址时，集成在后台自建 EUC 私有隧道：`RelayInit → EchoTest → StartVideo → DevEucHb 心跳`，媒体帧经两层 AES-128-CBC 解密、剥离 PKCS7 填充、按时间戳 / 片序号重组为完整 HEVC NAL。调度对照大拿 App 的三级队列模型：收帧先入有界抖动缓冲队列，独立喂码线程按源帧时间戳对齐限速后写入常驻 ffmpeg 管道，stdout 解码切帧并缓存最新 JPEG，不再每次取图重开进程。
- **实体平台**
  - `camera`：摄像机实体（快照出图）。
  - `binary_sensor`：在线状态（CONNECTIVITY）、移动侦测（MOTION）。
  - `sensor`：最近告警时间（TIMESTAMP）。

## 实体说明

| 平台 | 实体 | 数据来源 |
| --- | --- | --- |
| camera | 摄像机 | 选项桥接地址优先；否则后台自建 EUC 隧道取 HEVC 快照 |
| binary_sensor | 在线状态 | 设备列表 `online` 字段 |
| binary_sensor | 移动侦测 | 最近一条告警消息，120 秒时间窗内判定为有人移动 |
| sensor | 最近告警时间 | 最近一条告警消息的 `alarm_time` |

一个账号对应一个集成条目；登录成功后在配置步骤中勾选要接入 Home Assistant 的摄像机（默认全选），被勾选的设备各成为一个实体设备，挂在该条目下。未勾选的设备不会生成实体。

## 工作原理

### 登录与云接口

1. 手机号 + 密码（或凭据）走华为 CAS 登录，换取华为 `access_token`。
2. 调大拿云 `ProduceAccessToken` 换取大拿 `access_token` / `access_key` / `secret_key` / `user_id`。
3. 后续业务接口统一带大拿 token；临近过期时由 `RefreshAccessToken` 自动续期。

### 实时取流（EUC 私有隧道）

云端不下发标准流媒体地址（`CheckDeviceStreamType is_stream=0`、`GetWatchUrl` 返回 `100037`），画面封闭在大拿 P2P / relay 私有隧道内。集成在客户端侧复刻了整条链路：

- **命令信令链**：外壳 protobuf 组包，内层 pb 用命令密钥做 Twofish-256/ECB（PKCS7）加密；命令密钥为 `MD5_hex(method + req_id + "DaNalEsZ")` 的 32hex ASCII。
- **媒体密钥派生**：`dk = PBKDF2-HMAC-SHA256(security_key, device_id 32hex ASCII, iter=1, dkLen=32)`；一层 key=`dk[:16]`、IV=`dk[16:32]`（会话恒定）。
- **媒体解密**：每个媒体帧内联 48B 会话包，一层 CBC 解出二层 key=明文前 16B、IV=明文次 16B（逐片轮换）；二层 CBC 解媒体块，**解密后剥离 PKCS7 填充**。
- **重组**：同一 `ts` 下按 `seq=1..totseq` 排序拼接成完整 NAL；单片直接吐出；非视频块按 `data_code` 丢弃。

## 安装

### 手动安装

1. 将 `custom_components/honor_camera` 整个目录复制到 Home Assistant 配置目录下的 `custom_components/`。
2. 重启 Home Assistant。
3. 在「设置 → 设备与服务 → 添加集成」中搜索「荣耀智能摄像机」，按提示登录或粘贴凭据；登录成功后在设备列表里勾选要接入的摄像机（默认全选，默认使用 EUC 私有隧道取流）。

### HACS（自定义仓库）

将本仓库添加为 HACS 自定义仓库，类型选「Integration」，搜索 `honor_camera` 安装后重启 Home Assistant。

## 配置选项

集成创建后可在「选项」中配置外部桥接地址（均可选，留空走自建隧道）：

- `bridge_url`：桥接取流地址（`rtsp://…` 或 `http://…` MJPEG）。
- `snapshot_url`：HTTP 快照地址（`http://…jpg`）。
- `rtsp_url`：RTSP 地址（与 `bridge_url` 同为 RTSP 时可留空，等同 `bridge_url`）。

## 依赖与系统要求

- Python 依赖：`requests>=2.20`（`cryptography`、纯 Python Twofish 随集成内置或由 HA 环境提供）。
- 快照解码：需要系统中可用的 `ffmpeg`（HA 需能在 `PATH` 中找到，或使用系统自带 ffmpeg）。
- Home Assistant 2025.11 及以上。

## 已知限制

- 自建隧道当前只输出 **ffmpeg 解码的 JPEG 快照**，未向 HA 暴露实时 WebRTC / RTSP 流源；抖动缓冲队列隔离网络突发、喂码线程按源时钟匀速送解码，后端不主动抽帧、每解一帧即覆盖缓存，MJPEG 流按 0.1s 间隔（约 10fps）回读最新帧出图。
- 源流为 1920×1080 HEVC；为降低小内存主机上的软解 / MJPEG 编码负载，ffmpeg 输出快照按等比缩放到 960 宽（960×540）再编码 JPEG（真机实测：全尺寸解码会掉帧并偶发秒级停顿；降分辨率后单帧约 31KB、带宽约 310KB/s，浏览器 Web 端逐帧解码与传输压力明显下降）。
- MJPEG 快照流在浏览器 Web 端逐帧解码，负担高于 HA 原生 App；同一台设备在手机 App 流畅、电脑浏览器偏卡，多为浏览器解码 / 网络路径所致，非后端供帧异常。
- 实时画面依赖设备在线、大拿 relay 可达；握手或解码失败时实体如实返回空画面，不伪造图像。
- 协议为逆向复刻，可能随官方 App / 服务端更新而失效；图形验证码风控需先在手机 App 正常登录一次后再重试。

## 实体未出现时的排查

- 确认 HA 机器的 `custom_components/honor_camera/` 目录文件完整，尤其 `camera.py`、`euc.py`、`twofish.py`；手动或 HACS 同步后**重启 Home Assistant**（不要只覆盖部分文件）。
- 在「设置 → 实体」里按 `camera.` 搜索，确认视频实体是否只是处于不可用状态而被前端隐藏。
- 查看 HA 日志中 `honor_camera` / `camera` 相关报错；`camera` 实体在后台 EUC 隧道就绪后才出快照，首次打开可能需要数秒。
- 现有旧条目无需重新登录：升级后自动纳入账号下全部已选设备；如需增减设备，删除条目后重新添加并勾选。

## 目录结构

```
custom_components/honor_camera/
├── __init__.py          # 集成入口、平台注册
├── api.py               # 大拿云 REST 客户端（登录 / 续期 / 设备 / 告警）
├── caslogin.py          # 华为 CAS 登录链路复刻
├── config_flow.py       # 配置流程（账号密码 / 凭据 / 选项）
├── coordinator.py       # 数据协调器：轮询设备与告警
├── entity.py            # 公共设备实体基类
├── camera.py            # camera 实体 + 后台 EUC 会话 / 常驻 ffmpeg 管道解码
├── binary_sensor.py     # 在线状态 / 移动侦测实体
├── sensor.py            # 最近告警时间实体
├── euc.py               # EUC 隧道：命令握手、两层 AES-CBC、帧重组
├── twofish.py           # 纯 Python Twofish-256（ECB/CBC + PKCS7）
├── const.py             # 常量与设备身份档案
├── manifest.json        # 集成清单（domain / 版本 / 依赖）
├── strings.json         # 英文 / 默认文案
├── translations/        # 中文文案
└── brand/                # 集成图标与 Logo
```

## 免责说明

本项目为个人逆向研究与 Home Assistant 自用用途，接口与私有协议版权归原厂商所有；请勿用于商业用途。使用本集成产生的账号与设备操作风险由使用者自行承担。
