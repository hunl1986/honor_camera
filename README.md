# honor_camera（荣耀智能摄像机 Home Assistant 集成）

基于荣耀智能摄像机官方 App（Danale OEM，包名 `com.huawei.ipc_honor`）协议复刻的 Home Assistant 自定义集成。

## 功能

- **华为 CAS 账号登录**：手机号 + 密码；受信任设备约 3 秒免短信直接完成，触发二次验证时自动走短信验证码一步；也支持粘贴接入凭据（`access_token` / `access_key` / `secret_key` / `user_id`）作为免短信兜底。
- **大拿云 token 自动续期**：`RefreshAccessToken` 轮换制，拿到 token 后无需再次登录。
- **设备与消息轮询**：`MyAllDeviceList`（设备列表）、`GetDevMsgList`（告警消息），60 秒轮询。
- **实体平台**：
  - 摄像机（camera）：优先使用选项中填写的 `rtsp_url` / `bridge_url` / `snapshot_url`；未填写时后台自建 EUC 私有隧道，两层 AES-CBC 解密、PKCS7 填充剥离、按 ts/seq 重组为 HEVC NAL，再由 ffmpeg 解出快照。
  - 在线状态、移动侦测（binary_sensor）。
  - 最近告警时间（sensor）。

## 目录结构

```
custom_components/honor_camera/   集成代码
APK分析与取流闭环报告.md           APK 拆解与取流协议分析报告
```

## 安装

1. 将 `custom_components/honor_camera` 整个目录复制到 Home Assistant 配置目录下的 `custom_components/`。
2. 重启 Home Assistant。
3. 在「设置 → 设备与服务 → 添加集成」中搜索「荣耀智能摄像机」，按提示登录或粘贴凭据。

## 依赖

- `requests>=2.20`
- 快照解码需要系统中可用的 `ffmpeg`

## 版本

见 `custom_components/honor_camera/manifest.json`。

## 说明

本项目为个人逆向研究用途，接口与私有协议可能随官方 App 更新而变化；请勿用于商业用途。