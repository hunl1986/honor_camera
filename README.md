# 荣耀智能摄像机 · Home Assistant 自定义集成

> 当前版本：**1.6.0**
> 适用设备：可登录荣耀智能摄像机 App（大拿 Danale OEM，包名 `com.huawei.ipc_honor`）的摄像机
> 通信方式：华为 CAS 账号登录 → 大拿云 REST（设备列表 / 告警消息，60s 轮询）；实时画面支持云端转推流与自建 EUC 私有隧道两种取流方式

用荣耀摄像机 App 的**手机号和密码**登录，集成列出账号下的摄像机并由用户勾选接入；同一账号对应一个配置条目，账号下每台摄像机各成为一个设备，挂在该条目下。

## 功能

- **账号登录**
  - 手机号 + 密码：受信任设备约 3 秒免短信直接完成；触发二次验证时自动走短信验证码一步。
  - 粘贴接入凭据（`access_token` / `access_key` / `secret_key` / `user_id`）：免短信兜底；拿到 token 后由 `RefreshAccessToken` 轮换续期，之后无需再次登录。
- **设备与告警**：轮询 `MyAllDeviceList` 设备列表、`GetDevMsgList` 告警消息（60s）。
- **实体**
  - `camera`：摄像机实时画面 / 快照。
  - `binary_sensor`：在线状态、移动侦测（按告警消息时间窗判定）。
  - `sensor`：最近告警时间。
- **取流方式**（可在选项里按设备切换）
  - **EUC 私有隧道（默认）**：客户端自建大拿 EUC 隧道，两层 AES-CBC 解密、PKCS7 填充剥离、按 ts/seq 重组为 HEVC NAL，后台常驻 ffmpeg 管道持续解码并缓存最新帧。
  - **云端转推流**：设备 `CheckDeviceStreamType is_stream=1` 时，经 `GetWatchUrl` 取得 pull_url，由 ffmpeg 拉流解码出快照；不支持云端转推的设备不提供该选项。

## 安装

### 方式一：HACS（自定义仓库）

1. HACS → 集成 → 右上角 ⋮ → **自定义仓库**。
2. 填入本仓库地址，类别选择 **Integration（集成）**，添加。
3. 在 HACS 列表中找到「荣耀智能摄像机」并下载，重启 Home Assistant。

### 方式二：手动安装

1. 将 `custom_components/honor_camera` 整个目录复制到 Home Assistant 配置目录下的 `custom_components/`。
2. 重启 Home Assistant。
3. 设置 → 设备与服务 → 添加集成，搜索「荣耀智能摄像机」。

## 配置

添加集成时选择接入方式：

- **手机号 + 密码**：输入手机号、密码；若弹出短信验证码步骤，填入收到的验证码。登录成功后勾选要接入 Home Assistant 的摄像机（默认全选）。
- **接入凭据**：粘贴已取得的 `access_token` / `access_key` / `secret_key` / `user_id`（`user_name` 可留空）。

接入后在集成的「选项」里可以按摄像机切换取流方式；标注「云端转推：不支持」的设备只能使用 EUC 私有隧道。

## 依赖

- `requests>=2.20,<3.0`（HACS / HA 自动安装）。
- 快照与实时帧解码需要系统中可用的 `ffmpeg`。

## 目录结构

```
custom_components/honor_camera/   集成代码
.github/workflows/validate.yml    hassfest / HACS 校验 / Python 语法 CI
APK分析与取流闭环报告.md           APK 拆解与取流协议分析报告
```

## 说明

- 本项目为个人逆向研究用途，接口与私有协议可能随官方 App 更新而变化；请勿用于商业用途。
- 协议细节与逆向取证过程见 [APK分析与取流闭环报告.md](APK分析与取流闭环报告.md)。
