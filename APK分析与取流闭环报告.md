# 荣耀智能摄像机 APK 分析与 HA 取流闭环报告

> 重做日期：2026-12-24。本轮重新盘点集成代码、重新解包 APK、在雷电模拟器（Android 14 / x86_64，App 与 HMS Core 已装）内实测打开与实时预览，对照静态静态反编译线索得出本报告。
> 标注约定：【实测】= 本轮在模拟器/网络上直接观测到；【静态】= 从 APK/dex/so 字符串与符号得到；【推断】= 据证据推导；【待复核】= 尚未抓到直接证据。

---

## 1. 现有集成现状（重新盘点）

目录：`custom_components/honor_camera/`

| 文件 | 已实现 | 说明 |
|---|---|---|
| `caslogin.py` / `api.py` | 华为 CAS 登录 → 大拿 `ProduceAccessToken` / `RefreshAccessToken`（轮换续期） | 账号链路已复刻并可用 |
| `coordinator.py` | 轮询云端 REST：`MyAllDeviceList`（设备列表）、`GetDevMsgList`（告警消息） | 60s 轮询 |
| `binary_sensor.py` | 在线状态、移动侦测（按告警消息时间窗） | 设备侧状态实体 |
| `sensor.py` | 最近告警时间 | 时间戳实体 |
| `camera.py` | **无内置取流实现**；仅读取手填的 `bridge_url / rtsp_url / snapshot_url` | 实时视频实体当前无法独立出流 |
| `config_flow.py` | 账密登录 / 粘贴凭据两条路径；选项里可填桥接/快照/RTSP 地址 | — |

**缺口**：camera 实体没有任何向设备/云端取实时视频的逻辑，也没有取快照之外的帧获取通道。

---

## 2. APK 基本信息【静态 / 实测】

- 包名：`com.huawei.ipc_honor`；版本 `1.0.0.182`（versionCode 20082）；minSdk 21 / targetSdk 28。
- ABI：**仅 `armeabi`（32 位 ARM）**，无 x86/x86_64 库；模拟器靠 houdini 翻译层运行（实测可起流）。
- 启动页：`com.hw.danale.camera.account.view.SplashActivity`
- 主界面：`com.hw.danale.camera.main.MainActivity`
- 实时预览：`video.LiveVideoActivity` / `video.LiveVideoFragment`
- SDK 归属：大拿 Danale OEM，Java 层包名 `com.danale.sdk.*`，原生会话 `com.danale.video.jni.DanaDevSession`，音频 DSP `com.sinowave.ddp.*`。
- 同机另装大拿原版 `com.danale.video` 5.9.67（arm64-v8a），可作对照。

---

## 3. 原生库清单（`lib/armeabi/`）【静态】

| so 文件 | 作用 | 关键导出 / 线索 |
|---|---|---|
| `libdanale_sdk_device.so` | 设备连接、信令、状态、本地搜索 | `native_setServerIp / setSakSsk / setDdpSuite / setUserInfo / setRelayInfo / setMode`；`native_registerVideoDataCallback / AudioData / Conn / ExtendData`；`native_startLocalSearch`；内含 **relay 中继连接** `danaeucconnbyrelay`（RelayInit / EchoTest / 加密 RPC） |
| `libDanaleEucVideo.so` | EUC 视频会话（核心） | `DanaDevSession`：`nativeConnect / nativeMsLiveConnect`、`nativeStartLiveVideoByRtsp`、`nativeStartLiveVideoByRaw`、`nativeGetMrl`、`nativeStopLiveVideo`；**内置 RTSP 服务端**：`DanaStartRtspService / LaunchRtspService / RTSP_Handle_Options/Describe/Setup/Play/Teardown/Pause`、`RtspSenderInit/Send/Destroy`、`PackRTPFuAonRTSP`；另含对讲、PTZ、录像 |
| `libdecoder.so` | FFmpeg 封装（解复用 + 解码） | 同时含 `ff_rtsp_demuxer / ff_hls_demuxer` 与对应 muxer；`avformat_open_input / av_find_stream_info` |
| `libwebrtc_apms.so` | WebRTC 音频前处理 | AEC / NS / AGC（`webrtc::AudioProcessing`），非视频 WebRTC 传输 |
| `libDanaleAirLink.so` | 配网（私有 UDP 通道） | `danarudp_client/server_*` |
| `libDanalePush.so` | 推送 / 中继端口分配 | `danasrvport_*relayport*` |
| `libfisheye.so` / `libzbarjni.so` / `libiconv.so` | 鱼眼矫正 / 二维码 / 编码 | — |

要点：**视频通道是大拿私有 EUC 隧道；SDK 在 App 内部另带了一个标准 RTSP 服务端用于喂给内部播放器，但当前设备是否启用取决于策略（见第 5 节实测）。**

---

## 4. 云端域名与接口【静态】

### 4.1 域名

| 域名 | 用途 |
|---|---|
| `app-api-22.ictun.com` | 业务 REST（集成 `const.API_BASE` 已用） |
| `app-conn-policy.ictun.com` | 连接策略 / 中继策略下发 |
| `video-policy.ictun.com` | 视频策略（码率 / 流类型 / 起流方式） |
| `video-cms.ictun.com` | 视频 CMS / 云回放（实时预览时未连接，见实测） |
| `app-blob.ictun.com` | 对象存储（告警快照/缩略图） |
| `cn-pay.ictun.com` | 支付 |
| `g.danale.net` | H5 订单 / 反馈页 |

### 4.2 云端命令（SDK `platform/request` 类，节选与取流相关）

- 设备/账号：`UserDeviceList / MyAllDeviceList`、`GetDevMsgList`、`GetDeviceOnlineInfo(Ino)`、`GetDeviceServers`、`CheckDeviceStreamType`。
- 取流/地址：`GetWatchUrl`、`GetWebPlayUrl`、`GetDemoVideoAddress`。
- 云存储凭证：`GetCloudSecurityTokens`、`GetMsgSecurityTokens`。
- 云回放：`CommonDeviceRecordRequest`、`GetAllDeviceRecordRequest`、`GetObjectsListRequest` 等。

### 4.3 设备侧命令（SDK `device/service/cmd`，节选）

`CreateConn / CloseConn / CloseAllConn`、`StartVideo / StopVideo / SetVideo / GetVideoQuality`、`GetScreenShot / DecodeSnap / GetPspImage`、`GetConnectionInfo / GetSecKey`、`PtzCtrl`、`StartTalkBack / StopAudio`、`PlayRecord / RecordList` 等。

> 设备侧命令走的是 EUC 隧道内私有 RPC，不是云端 REST。

---

## 5. 实时画面链路（模拟器实测对照）【实测】

### 5.1 启动与页面流程

1. 冷启动 `SplashActivity` → HMS 静默登录（`hwid.silentSignIn`）→ 进入 `MainActivity`。
2. **首页设备卡片即直接出实时预览**（无需二次点进）；点卡片进入 `LiveVideoActivity` 全屏预览，画面带时间戳与实时码率（实测约 68 KB/s，红外夜视黑白画面）。
3. 预览页按钮：清晰度切换（流畅）、截图、录像、对讲、云台、全屏；下方为智能侦测与推送开关。

### 5.2 网络连接实测（预览全程）

App 进程（PID 实测 3557 / 2546）对外连接：

| 连接 | 性质 | 归属【实测】 |
|---|---|---|
| TCP `120.226.41.81:8434`（两条） | **EUC 私有隧道（媒体 + 信令）** | 中国移动长沙 AS56047，大拿接入/中继服务器 |
| UDP 本机 64102 / 41608 | 局域网本地设备搜索扫描口 | 不对外 |
| 443 / 5223 等 | 云端 REST、HMS 推送 / 统计 | 华为云北京 ECS 等 |

- **未观察到任何对外的 RTSP / RTMP / HLS / ONVIF 端口**；App 进程**没有任何 TCP LISTEN 本地端口**（`ss -tlnp` 无记录）。
- 结论：当前这台设备的实时预览走 **ByRaw 模式**——EUC 隧道收到私有封装视频帧 → `VideoDispatcher` → `OnVideoDataCallback` 裸帧回调 → `libdecoder.so` 解码上屏；内置 RTSP 服务端**当前未启用**。【实测 + 静态印证】

### 5.3 native 起流方式（`DanaDevSession`）【静态】

- `nativeStartLiveVideoByRaw`：裸帧直喂解码器（当前实测路径）。
- `nativeStartLiveVideoByRtsp` + `nativeGetMrl`：由 native 会话内部返回一个 MRL（媒体地址），走内置 RTSP 服务端出 RTP。**启用条件与返回的本地地址/端口需反编译 `LiveVideoFragment` / `video-policy` 响应确认【待复核】。**

---

## 6. 关键判断：为什么现有云端集成拿不到实时视频

1. **实时视频封闭在闭源 native EUC 隧道内**：鉴权协商、私有报文封装、视频帧打包/解码都在 `libdanale_sdk_device.so` / `libDanaleEucVideo.so` / `libdecoder.so` 内，Python 侧无法独立建连、解包与解码。
2. **云端 REST 不下发可直接拉取的标准流媒体地址**：此前实测 `GetWatchUrl → 100037（device not support live）`、`GetWebPlayUrl → 80005（Unsupported Cmd）`；本轮静态/动态未见与之矛盾的证据；`video-cms` 仅服务云回放，实时预览阶段未连接。【历史实测 + 本轮印证，接口返回值待复核】
3. **App 内置 RTSP 服务端是“内部播放器取流”用途**：MRL 由 `nativeGetMrl` 在会话内动态产生；即便启用，也只在 App 进程内部可达，外部 HA 不能假定可直接拉取。【推断，待复核】
4. 局域网内未扫到 RTSP/ONVIF 端口（历史实测全 /24 段 554/8554/32100/34567 关闭）；告警快照存在对象存储私有桶，当前租户无下发临时凭证接口（`GetCloudSecurityTokens → 80005`，历史实测）。

---

## 7. HA 集成闭环可选路线

### 路线 A：纯协议复刻——HA 内 Python 直连 EUC 隧道（不中转）

**目标**：不经过常开安卓机/盒子，在集成内复刻 EUC 通道，直接向设备/中继取流并转成 HA 可播的流。

分步（需逐步逆向，当前均缺直接证据）：
1. 可达性验证：设备公网入口（TCP/UDP/DTLS 端口）、中继策略域名解析与端口是否可达。
2. 抓 EUC 信令/媒体报文：会话建立、设备鉴权（账号/设备密钥/`ddp_suite`/relay 协商）、加密套件。
3. 解私有封装：识别 H264/H265 帧边界与打包格式，还原成可解码帧。
4. 在集成内出流：解码帧 → 经 HA camera 实体（MJPEG/ffmpeg 子进程）出流。

**障碍**：闭源 .so、私有协议、尚未抓包；工作量大，需多轮逆向。历史记录显示用户已明确拒绝中转转码网关、倾向此路线。

### 路线 B：模拟器内 App 出一路本地流（桥接）

**目标**：本机模拟器常驻 App，把解码后画面（或启用内置 RTSP 服务端）转成本机 MJPEG/RTSP 服务，HA 拉流。

- 可能子路径：hook 视频帧回调 / 读取本地画面；或触发 ByRtsp 模式拿到 `nativeGetMrl` 本地地址后转发。
- **障碍**：属于此前已否决的“中转转码网关”变体（载体由常开手机/盒子变为本机模拟器）；是否可接受模拟器常驻需用户确认。内置 RTSP 能否直接被外部拉取尚待复核。

### 路线 C：兜底实体（不出实时视频）

保留现有云端能力：设备在线、移动侦测、最近告警时间；camera 实体如实标注“云端不下发流地址”，仅保留手填 `bridge_url / snapshot_url` 兜底，不伪造视频帧。

---

## 8. 集成代码现状与落地差距

| 能力 | 云端 REST 集成现状 | 取流相关 |
|---|---|---|
| 账号登录 / token 续期 | ✅ 已复刻（`ProduceAccessToken` / `RefreshAccessToken` 轮换） | — |
| 设备列表 / 在线状态 | ✅ `MyAllDeviceList` | 设备对象里是否带取流服务器/设备凭证，待拉一次真实响应核对字段 |
| 告警消息 / 移动侦测 | ✅ `GetDevMsgList` | — |
| 设备服务器 / 取流地址 | ❌ 未实现 `GetDeviceServers / GetWatchUrl / GetWebPlayUrl / CheckDeviceStreamType` | 阶段 1 先把这几个只读接口调通，确认云端确实不下发流地址 |
| 隧道建连 / 视频帧 / 解码 | ❌ 未实现，且在闭源 native 层 | 路线 A 核心逆向目标 |
| 快照 | ❌ 私有桶 403，无临时凭证 | 暂只能用用户手填 `snapshot_url` |

> 本轮仅修正了 `camera.py` 顶部说明与 `stream_note` 文案（旧注释把解码器写成 libvlc，实测为 FFmpeg `libdecoder.so`）；**未新增任何取流代码**——在隧道协议未逆向前，集成侧无法独立出实时视频。

## 8.5 阶段 1 静态逆向补充（jadx 全量反编译，2026-12-24 二轮）

> 本轮用便携 JDK21 + jadx 1.5.2 对 APK 做了全量反编译（`tools/jadx_full/`），固化云端取流接口的路由、入参/出参与凭证来源。**以下均为静态结论，尚未用有效登录态实测复核**。

### 8.5.1 域名与 DNS 机制

- APK `assets/conf/client_id_type.conf` 里的 `app-api / app-policy / app-blob` 是泛化模板（`-huawei.ictun.com`），当前公网不做普通 DNS 解析；真实业务地址由 **DNS 入口** `app-http-dns-huawei.ictun.com/query`（cmd=`QueryA`，V3BaseRequest，body.domain_name=[app-api, app-policy, app-blob]）下发。
- 实测公网解析：`app-api-22.ictun.com` → 117.78.24.38/40（主业务 REST，集成现有 `API_BASE`）；`app-http-dns-huawei.ictun.com` → 117.78.24.41/34/40；`video-policy.ictun.com` → 120.24.227.229；`video-cms / app-blob / app-conn-policy` 等模板域名不解析。
- SDK `PlatformHost.VIDEO_CMS` 只是逻辑名，`DnsManager.parseSucceed` 把它映射到主业务 API（`getAppApiAddr`），**并非独立的 video-cms 域名**；云回放与实时预览靠 path 区分。

### 8.5.2 取流/设备接口路由与字段（jadx 反编译）

| cmd | path | 入参 body | 出参 body 项 |
|---|---|---|---|
| `GetDeviceServers` | `/apiv5/dana_cloud_service` | `device_ids[]` | `device_id, path, port, server`（设备接入/中继服务器） |
| `CheckDeviceStreamType` | `/apiv5/dana_cloud_service` | `device_ids[]` | `device_id, is_stream`（是否走云端转推流） |
| `GetWebPlayUrl` | `/apiv5/dana_cloud_service` | `object_id` | `object_id, param, path, port, server`（**云回放**录像对象服务器，非实时） |
| `GetWatchUrl` | `/v5/device` | `device_id, url_type[]` | `pull_url, watch_type`；`watch_type`：19=RTMP、20=FLV、21=HLS |
| `GetDeviceOnlineInfo` | `/v5/device` | `device_ids[]` | `device_id, online` |

- 设备列表 `MyAllDeviceList` 响应项：`channel_num, class_code, device_cmd, device_feature, device_id, get_type, hub_id, ipaddr, is_like, like_name, location, offline_time, online, owner_like_name, owner_name, share_type, sn, sup_netset` —— **不含** server/relay/sak/ssk。
- `ProduceAccessToken` 响应项：`access_key, access_token, ddp_cipher_suite(int), is_perfect, is_terminal, phone_code, secret_key, set_terminal_device_id, trd_cloud_token, user_id, user_name, user_type`。注意 SDK 字段名是 **`ddp_cipher_suite`**（加密套件编号），集成历史字段 `ddp_suite` 已做兼容读取。

### 8.5.3 native 会话凭证来源链（`SdkManager.setUser`）

- Java 层喂给 native（`libdanale_sdk_device.so`）的输入：`userId, userName, access_token, AuthType.TOKEN, access_key, secret_key, ddp_cipher_suite`；另有策略 DNS 解析得到的 `conn_policy IP / video_policy IP`（`setServerIP`）。
- `setRelayInfo(server, port)` 在 Java 层**无业务调用方**：中继地址由 native 内部经策略/DNS 或设备侧 `GetConnectionInfo` 协商，待阶段 2 抓包确认。
- 明文登录态只存在于进程内存（`UserCache.mAuthor`），入库前经 `SecurityHelper` AES/GCM 加密、AES 密钥被 AndroidKeyStore RSA 包裹（私钥不可导出）；无 SP 明文备份。**离线解 db 不可行**，运行时明文只能 hook 解密函数或读内存取得。

### 8.5.4 集成落地（本轮）

- `api.py` 已补齐 `get_device_servers / check_stream_type / get_watch_url / get_online_info / get_web_play_url` 骨架，`_danale` 支持 `host/path`；`const.py` 固化域名与接口路由常量。**均未实测调通**，返回结构以云端实际为准。

### 8.5.5 实时画面 Java 层链路（jadx 反编译，供阶段 2/3 复刻）

起流与上屏调用链（App → SDK → native → 回调）：

1. `DevicePlayHelper.playDevice(ctx, Category, deviceId, channels[], ...)`：按 `deviceId-Category` 建/取 `RawDataProcessor`，并向 `SdkManager.cbDispatcher().videoDispatcher()` 注册 `OnVideoDataCallback`。
2. 起流命令：`CommandImpl.startVideo(CmdDeviceInfo, StartVideoRequest)` → `RxHelper.call(StartVideo, ...)`。
   - `CmdDeviceInfo`：`device_id, device_type, live_type, device_name, device_pass, connectWay`；设备密钥（ak/sk）已在 SDK 初始化时由 `SdkManager.setUser` 喂给全局 native，会话按 `device_id` 找设备。
   - `StartVideoRequest`：`ch_no, client_type, video_quality, vstrm`。`client_type`：1=安卓/2=iOS/10=WEB 等；`live_type`：0=NORMAL、1=MSLIVE（对应 `nativeMsLiveConnect`）。
3. native 隧道收帧 → `OnVideoDataCallback.onRecieve(deviceId, MsgType, AvData)` → `RawDataProcessor` → `DistributeController` → `DecoderHelper`（`libdecoder.so` FFmpeg）→ `OnDecodedDataCallback` → `DanalePlayer.onFigureOutFrame(...)` 上屏（TextureView/OpenGL）。
4. 帧结构 `AvData`：`ch_no, data(byte[]), data_code, data_type, key_frame, seq, total_seq, size, time_stamp, type`。
   - `data_type`：1=音频、2=视频、3=图片、4=扩展、5=DANA。
   - `data_code` 视频：1=H264、2=MPEG、3=MJPEG、4=H265、5=海思 H265、6=MJPEG_DIFT；音频：101=G711A、102=ULAW、103=G711U、104=PCM、105=ADPCM、112=AAC；200=JPG。
5. 隧道建连、鉴权协商、私有报文封装均在闭源 `libdanale_sdk_device.so / libDanaleEucVideo.so` 内；Java 层会话包装类未被 jadx 完整反编译（本轮 8 个反编译错误之一），阶段 2 需结合抓包与 so 符号/字符串继续逆向。

### 8.6 阶段 2 静态 so 逆向（符号 + 字符串，capstone 已就位待反汇编）

> 工具：pyelftools 0.33 解析 ELF/符号表，capstone 5.0.7 可做 ARM 反汇编；串提取产物 `tools/euc_strings.txt`、`tools/sdk_device_strings.txt`、符号表 `tools/sdk_device_syms.txt`。

**核心 so**：`libdanale_sdk_device.so`（4.6 MB，会话/命令/鉴权，内嵌 OpenSSL EVP + sqlcipher）、`libDanaleEucVideo.so`（1.0 MB，EUC 打洞 + 会话 + 内置 RTSP 服务端）、`libdecoder.so`（9.5 MB，FFmpeg/FAAC 解码）。

**连接方式与打洞优先级**（EUC 符号）：`danaeucconnadvlocal / p2p / relay / upnp / localauto`；对应反馈 `info_feedback_local/p2p/relay/upnp`、查询 `query_localinfo/p2pinfo/relayinfo/upnpinfo`。`danaconngetconnhelp` 日志字段：`device_id, device_ver, p2p_serv:port, relay_serv:port, nat_type, local_ip:port, outside_ip, upnp_status, upnp_ipaddr:port, local_rip:port`。

**中继（relay）建连流程**（`danaeucconnbyrelay` 串）：
1. `RelayConnect`：TCP 连 `relay_serv:port`（实测 120.226.41.81:8434）。
2. 编码 `RelayInit` RpcRequest + `rpbHeader`，发送；`encode RelayInit RpcRequest failed / encode rpbHeader failed`。
3. echotest（超时/select/recv 判定），收 `RelayInit` RpcResponse；`RelayInit_RpcResponse_decode failed`。
4. 另有 `danarudp`（可靠 UDP）传输类型与 `DANARUDP_TYPE_*`。

**序列化与命令族**：protobuf 风格 `RpcRequest/RpcResponse`（Encode/Decode 成对），已见命令族：`RelayInit`、`DevEucHb`（心跳）、`SearchNVR`、`SearchApp`；应答 `DefaultSendAck`、`SendCtpAck`（`writev`）。

**加密**：OpenSSL `EVP_*` 套件；`setDdpSuite` → `get_ddp_client_cipher / danaconn_get_ddp_client_cipher` 选 DDP 加密套件；PSK key callback、peer key decode；so 内带一整套 TLS cipher 名（RSA/DHE-RSA/AES-GCM/Camellia/RC4/3DES 等），需反汇编确认隧道到底走裸 TLS 还是私有 PSK 封装。

**会话池与帧**：`conn_pool_init/conn/get_conn/query_conn/read/send/replace`、`getvideoblks`（取视频块）、`video_cmd_exe / video_data_send / packet_create / pool_read`；收帧回调到 Java `OnVideoDataCallback(AvData)`（结构见 8.5.5）。

**内置 RTSP 服务端（ByRtsp 路径）**：`DanaStartRtspService / DanaExitRtspService`，SDP `m=video 0 RTP/AVP 96`、`a=rtpmap:96 H264/90000`、`a=control:rtsp://%s:%d/%s/video`；音频 `pcma/8000、dvi4/8000、g726-40/32/24/16`。这是 `nativeStartLiveVideoByRtsp` 把隧道帧转本机 RTP 推出；ByRaw 路径则直接回调裸帧，不经此服务端。

**待反汇编确认（阶段 2-B，需抓包对照）**：`rpbHeader` 与 RpcRequest 的字节布局/魔数/版本/字段偏移；RelayInit 报文里 device_id/密钥/鉴权字段位置；会话命令（StartVideo 等）封装头与命令码；帧块 `getvideoblks` 的分块/拼接与时间戳/关键帧标记。

### 8.7 模拟器内明文缓存提取（sdk_cache2.db，2026-12-24 实测）

root 读取 App 数据目录，`cache/SDK_CACHE/d41d8cd98f00b204e9800998ecf8427e_danavideo_db_base_20200224.db`（native 会话拓扑缓存，未加密）明文内容：

- `srvinfo_base`（设备连接拓扑）：
  - `user_id = 703cbbd739cdff5ac6fb9134d4fede99`（32 hex，**明文**）
  - `device_id = a41e4d261215e38845a312b04a73a28c`（32 hex，**明文**，与缩略图文件/VIDEO_CONFIG 一致）
  - `device_ver = 0.1.2`；`nat_type = 5`；`avalible = 1`
  - P2P：`p2p_avalible=0, p2p_srv=49.4.89.206:443`
  - 中继：`relay_avalible=0, relay_srv1=relay_srv2=120.226.41.109:8434`（中继集群，早前抓包见 120.226.41.81:8434，同段）
  - 局域网/UPnP：`local_avalible=0, local_ip=0.0.0.0`；`upnp_avalible=0`
- `conn_result`：`p2pstatus=0, upnpstatus=1, relaystatus=1`（按 BSSID 记录各通道可用性与过期时间）。
- `nat_base`：`nat_type=5, outside_ip=223.73.96.75`（手机/模拟器公网出口）。
- `shared_prefs`：`app_did=31327ea15c2d384182c8e2d`；`push_token`（HMS Push）；`cookie.xml`/`abc.xml` 为 RSA 包裹的 AES key（与 SecurityHelper 机制一致）；**无明文 access_token / access_key / secret_key**。
- `sdk_cache1.db` 非 SQLite（头 `5c781dfa…`，高熵加密/压缩，无可读串）；`firm_wave` 库内 device_id 为 base64 密文。

> 结论：文件系统层能拿到 user_id、device_id 与 P2P/中继拓扑，但云端 REST 鉴权所需的 access_token/access_key/secret_key 仍只在进程内存，未落地明文文件。

## 9. 工具链与受阻说明（本轮记录）

- 反编译：便携 JDK21（`tools/jdk/`）+ jadx 1.5.2（瘦包 + `tools/lib/` 依赖 jar），已对 APK 做**全量 Java 反编译**（产物 `tools/jadx_full/`，8 个类反编译失败，含 native 会话包装类）。
- 运行时取登录态（受阻）：电脑侧 frida 17.32.2 已装，frida-server 17.32.2 已推到模拟器 `/data/local/tmp/frida-server`（PID 5334，root 运行），attach PID 3557 成功（arch=ia32/32 位，320 模块，2.2 GB 可读范围）。
  - **frida 17 剥离了内置 Java 桥**：脚本全局无 `Java`，无法直接枚举 ART 对象/hook `SecurityHelper.decryptAES`；降级 frida 16.7.19 需重装 Python 包，当前会话安装授权未被响应。
  - 内存可读但读取 API 位置变化：`Memory.readByteArray` 已移除，改在指针原型上（`p.readByteArray/readUtf8String/readCString/readU32/readPointer` 等可用）；`Memory.scanSync` 可扫键名。
  - 实测内存扫描：`access_token` ASCII 命中 0，`access_key/secret_key` 各 4、`user_id` 31；命中点均为 SQL 语句/字段名常量（如 `secret_key=?,password=?,... WHERE accountName='<base64密文>'`），明文 token 只以 Java String 对象形式存在，无 Java 桥无法遍历 ART 对象树取值。
  - 可行路径仍为：① 账密走集成 caslogin 拿登录态；② 授权降级 frida 16.7.19（自带 Java 桥）hook 解密/登录回调抠明文。
- App 为 armeabi 32 位，模拟器靠 houdini 翻译层运行；frida x86_64 可 attach 并读 32 位地址空间，但 native 翻译堆与 ART 对象遍历的可行性受限。
- 离线解 `danale.db` 已确认不可行：AES key 被 AndroidKeyStore RSA 包裹、私钥不可导出；明文登录态仅在进程内存，无 SP/日志明文备份。

### 8.8 阶段 1 实测复核（2026-12-24，账号登录成功）

> 用账号经集成 `caslogin → ProduceAccessToken` 跑通登录，登录态存 `tools/login_state.json`（脚本 `tools/debug_login.py`）。

**登录态**：`user_id=703cbbd739cdff5ac6fb9134d4fede99`（与 8.7 缓存库一致）；`access_token / access_key / secret_key` 已取得；`ddp_cipher_suite` 云端未下发（空）；`app_did=721AD149-BA00-41F8-83E5-3662C7E5D523`。密码直登成功，未触发短信/图形验证。

**设备列表 `MyAllDeviceList`**：1 台
- `device_id=a41e4d261215e38845a312b04a73a28c`，`online=1`，`get_type=1`，`product_code=113G52`，`ipaddr=120.230.223.231`，`like_name=客厅`，`share_type=0`。
- `device_feature=8193,4113,4114,4121,4112,8200,8201,4149,4150,4138,4196…4202`（能力位，待解析）。

**取流/设备接口实测返回**：

| cmd | 返回 | 结论 |
|---|---|---|
| `GetDeviceOnlineInfo` | `{device_id, online=1, offline_time=0}` | 在线，接口正常 |
| `GetDeviceServers` | `{server=198.11.168.174, port=8081, path=/apiv3/dana_cloud_service}` | 云服务（消息/回放），**非实时隧道 relay** |
| `CheckDeviceStreamType` | `is_stream=0` | **不走云端转推流**，走 EUC 私有隧道 |
| `GetWatchUrl` | `100037 The device is not support live` | **不下发** RTMP/FLV/HLS 标准拉流地址 |

**结论（实测证实）**：该设备实时画面不经过任何标准流媒体地址，`GetWatchUrl/CheckStreamType` 均不走云端转推；实时流只能经 EUC 私有隧道（relay `120.226.41.109:8434`，见 8.7）由 native 建连取帧。路线 A 阶段 2/3 必须复刻该隧道。

### 8.9 EUC 隧道抓包与协议逆向（2026-12-24，模拟器实测）

> 抓包：`tcpdump -i wlan0 port 8434`，杀 App 重进预览触发完整建连。pcap：`tools/relay_live.pcap`（在连隧道）、`tools/handshake.pcap`（建连+握手）。

**连接拓扑【实测】**：
- 直连 TCP 中继 `120.226.41.109:8434`（另一次分到 `120.226.41.81:8434`，同段 relay 集群）；App 侧两个连接（主视频 + 辅/命令）。端口 8434 = hex `0x20F2`。
- 无 TLS（首字节非 0x16/0x17）；**RPC 报文为明文 protobuf，外层带 4 字节大端总长度前缀**。

**RPC 外层结构【实测，已逐字段解码】**：
- `f1` varint=2；`f2` string=`"0.1.2"`（版本）；`f3` string=方法名；`f5` varint=1；`f10` len=鉴权/参数嵌套 blob；`f11` varint=序号；`f13` varint=0/1；`f25` varint=12。
- 方法名（明文）：`RelayInit`（建连）、`EchoTest`（NAT/连通性探测）、`GetAlarm`、`DevEucHb`（设备心跳）、`GetFlip`、`StartVideo`、`GetBaseinfo`。

**RelayInit 请求 `f10` 嵌套【实测】**：
- `f1` varint=5；`f4` len=32 = **user_id**（`703cbbd7…fede99`）；`f5` len=53 = **access_key**；`f8` len=32 = **device_id**（`a41e4d26…a28c`）；`f22` len=32（首字节 0x29、余 0，flags/能力位图，非密钥）。
- 未在明文 RPC 见到 secret_key；鉴权签名/派生在 native 内部（`native_setSakSsk(ak,sk)` 喂入）。
- RelayInit 响应 `f10.f1` = relay 分配的会话凭证串（形如 `DzyfHx7TZPo=:aaaa…`）。

**下行视频帧封装【实测，帧头 16~24 字节】**：
- `40 00 LL LL`（0x40 标志 + 大端帧长）；`02 04 01 00` 常量；`[8:12]` 序号/时间戳；`[12:16]` 标志位（`00000000` 或 `02000200`）；`[16:20]` 常量 `66 00 00 00`；`[20:24]` 负载类型/偏移。
- 负载熵 ≈7.99/byte（高熵），整流内 H264 起始码 `00000001` 几乎为 0 → **负载经加密或压缩**，密钥/算法待 so 反汇编确认（候选 AES-CFB / Twofish，见 8.6）。
- 裸高熵段为 TCP MSS 分片延续，需按 `4000 LLLL` 前缀在流内重组。

**原生回调侧【静态】**：native 解封装后上抛 `AvData`（`ch_no / data / data_code / data_type / key_frame / seq / time_stamp / size`）；`data_type`：1 音频/2 视频/3 图片/4 扩展；`data_code`：1 H264 / 2 MPEG / 3 MJPEG / 4 H265 …。

**加密体系【静态 so 符号/串，已定位】**：
- RPC body：`dana_rpcBody_v1_decrypt` / `v2_decrypt`，按 `encryptflag` 选算法；套件 `libdana_aes_cfb_encrypt/decrypt`（AES-CFB）与 `dana_twofish_encrypt/decrypt`（Twofish）；日志含 `key is not matched`、`session_key overflow`、`username_encrypted`、`userpass_encrypted`。
- 视频 AV 数据：`danavideo_decrypt_av_data` / `danacloud_decrypt_av_data`（`key isnot match`、`onekey`、`encrypt_flag`）；EUC 帧密钥经 `danavideo_get_encrypt_eucframe_key` 取。
- 帧写侧：`DanaWriteData ... needencrypt_len/padinglen/encryptdatalen`；解码侧 `handle_danavideorecv_data → danavideo_decrypt_av_data`。
- 内置 `libdecoder.so` 为 FFmpeg（含 HEVC/H264 解码），native 内另起 RTSP server（`DanaStartRtspService`，OPTIONS/DESCRIBE/SETUP/PLAY），Java 经 `nativeGetMrl` 取本地 MRL。

**动态 hook 受限【实测】**：模拟器为 x86_64 + houdini 翻译层（`libhoudini.so`），ARM so 经翻译执行；frida 17.32.2 `enumerateModules` 枚举不到 EucVideo/decoder 等 ARM so，无法按导出符号 hook `libdana_aes_cfb_decrypt` 等（同前述 frida 无 Java 桥的限制）。动态取明文帧/密钥在 houdini 下不可行；需 arm64 真机或换原生 ARM 模拟器 hook，否则只能静态反汇编。

**密钥输入链【静态 jadx】**：`SdkManager.setUser(userId, userName, userToken, authType, ak, sk, ddp)` → `DeviceManager.native_setSakSsk(ak, sk)` + `native_setUserInfo(userId, userName, userToken, authType)`。即喂给 native 的材料 = `access_key(ak) / secret_key(sk) / access_token(userToken) / userId`；`ddp_suite` 由 `native_setDdpSuite(int)` 设定。RelayInit 明文 blob 只用 userId/ak/device_id，secret_key 与 access_token 不进入明文报文，签名/会话密钥派生在 native 内完成。

**已定位内部函数（`libDanaleEucVideo.so`，dynsym）【静态反汇编】**：

| 地址 | 符号 | 作用（据串/调用） |
|---|---|---|
| `0x4d614` | `danaconn_with_relay` | RelayInit 握手主体（988B），组装/解析握手报文、写全局上下文 |
| `0x64eb0` | `danavideogetmsinfo_handle` | 媒体服务器信息/连接句柄处理 |
| `0x64944` | `DanaSecKeySet` | 安全密钥写入上下文（576B） |
| `0x64b84` | `DanaSecKeyGet` | 安全密钥读取（812B） |
| `0x6bafc` | `dana_enckey_v1_set` | 加密密钥 v1 存全局（经 `x67_F247` 拷贝/派生） |
| `0x6bb44` | `dana_enckey_v2_set` | 加密密钥 v2 存全局（拷 8 字节） |
| `0x71968` / `0x71a2c` | `libdana_aes_cfb_encrypt/decrypt` | AES-CFB 薄封装 → 底层 `aes_cfb_encrypt/decrypt` |
| `0x75a00` / `0x75a90` | `dana_twofish_encrypt/decrypt` | Twofish 薄封装 |
| `0x8b5d4` | `danavideostartconn_with_relay` | 视频通道 relay 起连 |

**反汇编卡点【静态】**：`DanaSecKeySet` / `dana_enckey_*` / 握手函数内部大量调用符号被混淆成 `_________danale_x1_F3 / x69_F7 / x9_F20 / x42_F1 / x7_F9 / x67_F247 / x91_F5` 一类的内部例程；BL 直调稀疏、关键逻辑走全局函数指针表。纯静态逐条手反汇编无法可靠追踪密钥材料从 ak/sk/token 到 session_key 的派生路径，也无法确定 IV/nonce 来源与填充规则。**在拿到动态 hook 或反编译级反汇编结果前，不能据此写出可解密的 Python 复刻。**

**帧头字节布局【实测自 relay_live.pcap，下行媒体帧】**：以 `40000298 02040100 1f7b7815 00000000 66000000 50020000 <负载>` 为例：
- `[0:2]=40 00`；`[2:4]=LL LL` 大端帧长（=整帧字节数）；`[4:8]=02 04 01 00` 常量；`[8:12]` 序号/时间戳；`[12:16]=00000000` 标志；`[16:20]=66000000` 常量（0x66）；`[20:24]` 负载类型/偏移；其后为加密/压缩负载。
- 整流 467092 字节，H264 起始码 `00000001` 仅 1 次、`000001` 仅 2 次；字节熵 7.986/byte（近随机），单字节 0x67/0x65 计数落在随机分布区间 → 判定**负载为密文**，非明文 H264/H265。

### 8.10 Ghidra headless 自动反编译还原结果（2026-12-24）

> 环境：Ghidra 12.2 + JDK 25（Temurin）headless，全量自动分析；对象 `libDanaleEucVideo.so`（1.01MB）与 `libdanale_sdk_device.so`（4.50MB，11892 函数）；反编译关键函数 238 个，伪代码/调用图落盘 `tools/ghidra_out_euc/`（EucVideo，51 函数）与 `tools/ghidra_out_sdk/`（sdk_device，238 函数）。地址以 Ghidra 识别为准，前节 8.9 部分反汇编地址存在偏移，本节为准。

**① AV 媒体负载解密【已还原，`danacloud_decrypt_av_data @ 0xad6d4`】**
- 输入帧：前 10 字节为帧头，负载从偏移 +10 起；帧内 `+5` = encryptflag，`+6` = 密文长度。
- `encryptflag == 0`：不加密，直接 memcpy 负载。
- `encryptflag == 1`：**Twofish 解密**（块长 16B），`dana_twofish_decrypt(in+10, out, 密文长度, 0x10, ctx+0x568)`；外层循环逐 16B 块调块例程 `x61_F10`，**无 IV、无块间反馈寄存器 → 判定 ECB 模式**；密钥编排取 32B → **Twofish-256**（见下条派生链）。解密后 `dana_pkcs5unpadding` 去 PKCS5/PKCS7 填充，剩余未加密尾部（总长-10-密文长度）后拷。
- 其他取值：`encryptflag Unknown`，丢弃。
- Twofish 密钥槽 = 上下文 `+0x568`；另一路（ctx+0x548 非 0）为直通拷贝通道（图片/未加密分支）。
- **帧头 → AvData 字段映射（已还原部分）**：负载帧基址 `param_2[1]`；加密分支取 帧头`+5`=encryptflag、`+6`=密文长度、`+0xf`=AvData[1]、`+1`=AvData[4]；直通分支取 帧头`+0xe`=AvData[0]、`+0xf`=AvData[1]、`+4`=AvData[2]、`+5`=AvData[4]。负载正文均从帧头 `+10` 起（直通分支整段拷贝）。剩余 ch_no/data_code/data_type/key_frame/seq/ts 字段偏移待对照 StartVideo 响应与 AvData Java bean 补齐。

**② RPC body 解密【已还原，`dana_rpcMethod_v1_decrypt @ 0xef284` / `v2_decrypt @ 0xf0e34`】**
- 三个 encryptflag 分支（ctx+0x127）：`0`=不解密；`1/2`=占位返回 1；`6`=ddp_server_cipher（password=session_sk+16B 固定盐）；`8`=password 固定 0x40（16B 盐 + 32B 内部常量）；`0x29`=ddp_client_cipher（password=security_key(param_3)，无附加盐）。
- 密钥派生：**PBKDF2-HMAC-SHA256，迭代 1 次，派生 0x30=48 字节**；salt=8B（由 ctx+0xe、+0x126 两个 4B 大端字拼成）；flag6 尾部 16B 固定盐常量 `0xd38030e5 / 0x2246d4ee / 0xe2a2aa6d / 0xaf6c7a45`。
- **48B 派生输出精确切分【已闭环，栈相邻缓冲连续写入】**：`[0:16]` = AES-128 key；`[16:32]` = AES-CBC IV；`[32:48]` = HMAC-SHA256 key(16B)。（flag 0x29 同理：key=派生缓冲前 16B、IV=次 16B、HMAC key=后 16B。）
- 完整性：**HMAC-SHA256**，key=派生后 16B，输入=RPC 头各字段按序拼接（param_1+1 串、+0x15 串、+若干 4B 大端字、+0x45 串、+0x2c 定长段、+0x146 段、+0x16a 段、+0x4a1 段，总长 +0x20）；32B 摘要 `memcmp(ctx+0x158 / 0x151, 签名, 0x20)`，不匹配报 `signature failed / key is not matched`。
- 分组：**AES-128-CBC**（`libdana_aes_cbc_decrypt(in, len, out, outlen, key, 16, iv, 16)`），去 PKCS5 填充；`code_msg` 段先 `dana_base64_decode` 再 AES-CBC 二次解密。解密后首字节(+0x14) <0x11 才去填充，否则判 key not matched。v1/v2 仅派生材料长度/偏移不同，算法一致。

**③ 会话密钥与材料入栈【已还原】**
- `native_setSakSsk`：ak 字符串 dup 存全局 `DAT_00491c18`，sk 存 `DAT_00491c1c`（纯保存，无派生）。
- `native_setUserInfo`：user_info（0xb8 字节）拷全局 `0x4b0e2c`，经 `x35_F2` 处理。
- 会话 sec key：`GetSecKey_call`(cmd 0x48) / `SetSecKey_call`(cmd 0x49) 经 `DeviceUtil.executeCmd` 下发 **512B(0x200) + 128B** sec key / enc_method，写入 native 上下文（含上述 Twofish 密钥槽 0x568）。
- **会话节点结构（`danavideoconn_pool_conn` @0xd3a08，节点 malloc 0x10c0）**：节点 +0x2e4 由 `danagetconninfo(handle)` 返回的 **0x1e0(480B) conninfo 块**整体拷贝；`get_ddp_client_cipher` 从节点 +0x2e4 取 cipher 串、+0x359 取 cipher 类型。视频连接按 local/upnp/p2p/relay 顺序建立，relay 路径 `danaeucconnadvrelay`。
- **【关键闭环】会话 security_key 由 RelayInit 响应下发**（`danaeucconnadvrelay` @0xb7734）：收到 method=RelayInit、rpcType=2 的响应后，`x66_F33` 解码响应体，标志字节非 0 时取其后 ≤0x30(48B) 字符串作 **security_key**（日志 `security_key:%s`）；EchoTest 成功后建 0x220 节点，security_key 拷到节点偏移 0，+0x74 拷 16B 对端材料，+0x1e0 拷 deviceId。RPC decrypt flag 0x29（ddp_client_cipher）的 PBKDF2 password 即此 security_key。抓包 RelayInit 响应 f10 内嵌 `0a1d <29B>` 即该字符串（`DzfyHx7TZP=:` + 占位 `a`×16）。GetSecKey(0x48)/SetSecKey(0x49) 是另一路设备密钥交换（512B+128B），与本会话 security_key 区分。
- **EchoTest 握手往返（`FUN_000b7094` @0xb7094，danaconnhandshake）**：RelayInit 之后发起 EchoTest，请求带本地随机数（`x59_F1` 随机，存节点 +0x60/+0x68）；EchoTest 响应解码后把对端随机数/标志写节点 +0x5c/+0x6c/+0x70/+0x198/+0x19c。节点 0x220 布局：偏移 0=security_key(≤48B)、+0x74=16B 对端材料、+0x1d4=cipher 套件号、+0x1e0=deviceId。EchoTest 段 RPC 解密 `v1_decrypt(hdr, 0, param_1)`：param_2(session_sk)=空、param_3=节点自身(security_key)。
- **Twofish 槽 ctx+0x568 写入点（已定位）**：全量指令扫描 77.7 万条后，0x568 唯一写入指令在 `danacloudinit @0xac160`（0xac1ec `str r0,[r4,#0x568]`；0xac218 `str r6,[r4,#0x548]` 直通通道；0xac208 `strne r1,[r4,#0x550]`）。0x568 存的是 `x61_F20` 返回的 Twofish 上下文指针（malloc 0x1108），非原始密钥。已排除：`dana_enckey_v1_set`(0x11cfac，全局串 `x84_V1`) / `dana_enckey_v2_set`(0x11cfec，全局 8B `x84_V2`) 为另一路全局槽，非 0x568。
- **Twofish 原始密钥派生链（静态已还原，离线未命中）**：
  1. `x71_F1(&DAT_0042e63c, 0x100, out)`：把 .rodata 常量块（VMA 0x42e63c，256B）经一个 MD5 状态机处理——`x62_F2` 装 MD5 标准 IV（A=0x67452301,B=0xefcdab89,C=0x98badcfe,D=0x10325476），`x62_F3` 分块 update，`x62_F1` final 出 16B 摘要，`%02x` 展开为 32 字符 hex 串。
  2. `x61_F20(hex_str, 32)`：memcpy 32B 到上下文 +0x10a0；`x61_F22` 一次性初始化 Twofish 表，`x61_F21`(@0xfcb3c) 密钥编排：从 +0x10a3 取 **4 组 × 8B = 32B 密钥**，生成 0x28=40 个轮密钥 → **Twofish-256（32B 密钥）**。`param_2==0` 时回退硬编码串 `"SnortHas2FishEncryptionRoutines!"`（32B，位于 0x3f0ab4）。
- **离线验证状态（未闭环，2026-12-24 穷尽枚举）**：纯 JS Twofish 库（npm `twofish@1.0.1`，官方向量自测通过）对 `frame0_cipher.bin`(896B=56×16) 做两轮枚举：
  - 静态派生链：MD5(rodata 0x42e63c 取 16/32/48/64/128/200/256B) 的 hex ASCII 32B / raw16、+0x10a3 偏 3 取段、fallback 硬编码串，密钥长 16/24/32B，共 51 组；
  - 登录/握手材料：access_key/secret_key/access_token/user_id/user_name/app_did/sid/hwid 及 RelayInit 响应 `security_key` 串两段（`DzyfHx7TZPo=:aaaa…`），原文/hex/MD5/SHA256 派生，共 133 组。
  - 结果：全部首块高熵、无 H265 NAL 起始码（`00000001`/`0000000001`）。另对 relay_live.pcap 全量 **498 帧** 扫描：原始负载与 48B 尾部字节熵 ≈7.78/8，无任何起始码，尾部同为高熵（非明文尾部），即整体加密、无明文帧。
  - 推断：静态派生链还原的是默认/初始化路径，**运行时 0x10a0 密钥槽被会话/设备下发材料覆盖**，或媒体负载另走 AES-CFB；现有 pcap 未捕获 512B sec key（GetSecKey/SetSecKey 命令不在此隧道流）。静态到边界，需动态 hook 取运行时 twofish 上下文原始密钥/子密钥核对。
- **内部 AvData 头 10B（区别于隧道线格式 24B）**：`decrypt_av_data` 内 `in+10` 起为密文，内部结构头 10B（+5=encryptflag、+6=密文长度）；24B 是隧道下行线格式（见 8.9 ⑤节）。

**④ 套件底数【符号/反编译】**：内嵌 OpenSSL，AES key128/192/256 与 ECB/CBC/CFB/CTR/GCM/OFB/OCB/SIV/XTS 齐全；业务媒体负载走 **Twofish**，业务 RPC body 走 **AES-128-CBC**。

**⑤ 媒体帧线格式【relay_live.pcap / handshake.pcap 抓包实证，243 个视频帧统计一致】**
- 帧前缀 `40 00`（媒体帧标志；其余前缀的下行包为 RPC 响应/加密控制帧，按 4B 大端长度前缀另算）。
- 帧头 24B 布局：
  | 偏移 | 长度 | 字段 | 取值/说明 |
  |---|---|---|---|
  | 0:2 | 2 | 标志 | `40 00` |
  | 2:4 | 2 | 大端 u16 | 整帧长度（含 24B 头，实测与包长自洽） |
  | 4 | 1 | data_type | `02`=VIDEO（DataType：1 音频/2 视频/3 图片/4 扩展/5 dana） |
  | 5 | 1 | data_code | `04`=**H265**（DataCode：1 H264/2 MPEG/3 MJPEG/4 H265/5 H265_HISI/200 JPG） |
  | 6:8 | 2 | 常量 | `01 00` |
  | 8:12 | 4 | seq/时间戳 | 高字节递增、低字节重复 |
  | 12:16 | 4 | 标志位 | `00000000` |
  | 16:20 | 4 | 常量 | `66 00 00 00` |
  | 20:24 | 4 | 小端 u32 | 密文长度（= 负载长 − 未加密尾部，243/243 匹配） |
  | 24: | — | 负载 | 密文 + 尾部未加密数据；多数帧尾部 48B |
- **编码类型已确认：H265**（data_code=4，243 帧全部一致）；`StartVideoResponse` 仅回 fps，**不下发 SPS/PPS/分辨率** → VPS/SPS/PPS 内嵌在首关键帧 NAL 内，解码器按标准 H265 裸 NAL 解析。
- 协议外壳：RPC 帧 = 4B 大端长度 + protobuf（f1=version、f2=版本串、f3=method、f5、f10=body、f11=请求 id、f13、f25=encryptflag）；5B 心跳帧 `00000005 2e`。
- 握手观测：上行 RelayInit 明文带 user_id(32B)/access_key(53B)/device_id(32B)；RelayInit 响应 f10 内嵌 29B 字符串；EchoTest 上行 32B 随机、下行回显；GetAlarm/DevEucHb/StartVideo 的 f10 为高熵密文。

**待解（阶段 2 收尾，仍在混淆例程 `x61_F10 / x35_F2 / executeCmd` / video conn 建立函数内）**：① ~~sec key 取段/二次派生~~ 已定位 0x568 写入点与 MD5(rodata)→hex 派生链（见 8.10），但离线未命中，MD5 输入边界/编码待动态核对；② ~~Twofish 密钥长度~~ 已定为 **Twofish-256（32B）**，ECB 已定；③ 会话 session_sk/security_key 的取值与握手协商链（RPC HMAC 校验输入字段 → native 上下文偏移映射）；④ 剩余 AvData 字段 ch_no/key_frame/total_seq 偏移（对出流非阻塞，解码器只消费 data 负载）。

### 8.11 C 路线实测：RelayInit 组包校正并连通（2026-12-24，模拟器实时抓包）

**做法**：设备内 `/system/bin/tcpdump -i wlan0 -w relay_new.pcap port 8434`，force-stop 重启 App 触发全新隧道（syn=1，relay `120.226.41.109:8434`），按五元组重组报文（避免多隧道聚合错位），逐字段对照骨架 `tools/tunnel_client.py`。

**完整建连 RPC 序列（OUT 客户端→relay / IN relay→客户端）**：

| 序 | OUT method | f5 | f13 | f25 | f10 长度 | IN 响应 |
|---|---|---|---|---|---|---|
| 1 | RelayInit | 1 | 0 | 12 | 160（明文） | f5=2, f7=0, f9="", f10.pb.f1=security_key, f25=12 |
| 2 | EchoTest | 1 | 1 | 12 | 96（密文，6×16B） | 先回 f5=1 echo(f1="EchoTest")，再回 f5=2 |
| 3 | StartVideo | 1 | 1 | 12 | 16（密文，1×16B） | f5=2, f25=0, f10=16B 密文 |
| 4 | GetAlarm / DevEucHb | 1 | 1 | 12 | 16/48 密文 | 周期心跳 |
| 5 | 之后 IN 连续 AV 帧（total=1112，`40 00` 前缀） |

**RelayInit 请求 f10 body（160B，字节级与骨架生成 EQUAL）**：

| pb field | wt | 取值 |
|---|---|---|
| f1 | varint | 5 |
| f4 | string(32) | user_id `703cbbd739cdff5ac6fb9134d4fede99` |
| f5 | string(53) | access_key（当前会话有效，前缀 `g132322e31.`，后缀随会话轮换） |
| f8 | string(32) | device_id `a41e4d261215e38845a312b04a73a28c` |
| **f22** | string(32) | `0x29` + 31×`0x00`（套件/占位，**是嵌套 string，不是裸 varint**） |

**RPC header**：f1=2, f2="0.1.2", f3=method, f5=方向(1 请求/2 响应), f10=body, f11=请求 id(回声), f13=0/1, f25=12。

**解除 RST 的两个根因（已修正骨架）**：
1. **帧长度前缀少 4B**：真实前缀 = body 长度 **+4**（前缀自身 4B 计入总帧长）。实测 body=194 → 前缀 `0xc6`=198；心跳 body=1(0x2e) → 前缀 `0x05`=5。骨架 `pack_frame` 原写 `len(body)`，少 4 导致 relay 按错误帧长解析后 RST。已改为 `len(body)+4`（`euc_protocol.pack_frame`）。
2. **f22 标签丢失**：骨架原写裸 `20 29` + 32 零；真实为 `b2 01 20`（f22 string, 32B）+ `29` + 31 零。已改为 `encode_field(22, b"\x29" + b"\x00"*31)`（`tunnel_client.build_relayinit_body`）。

**连通结果**：校正后 Python 客户端分别连 `.109` 与 `.81:8434`，TCP 建连后发 RelayInit，**两侧均正常返回响应、不再 RST**，并从响应 f10.pb.f1 取得 security_key（形如 `Dz0BFe+YpQ0=:aaaaaaaaaaaaaaaa`，前 8B 为 base64 随机串 + 冒号 + 16×`0x61` 填充，≤0x30=48B）。RelayInit 握手阶段闭环。

**仍未闭环（出流剩余卡点）**：
- EchoTest / StartVideo / GetAlarm 的 f10 为 AES-CBC 密文；请求明文 pb 字段号在 native 序列化（`StartVideoRequest` 字段：`ch_no/client_type/video_quality/vstrm`，Java 层无 pb 编号）。RPC 解密分支按 encryptflag 走 6/8/0x29 三态（`dana_rpcMethod_v1_decrypt` @0xef284），但报文 f25=12 与结构体偏移 `0x127/0x121` 的映射、salt(8B=header 两个 4B 大端字)/IV/password 取值尚未对齐；需在原生 ARM 环境 hook `libdana_aes_cbc_encrypt/decrypt`、`dana_rpcMethod_v1/v2_decrypt` 取运行时明文与密钥材料。
- 媒体帧 Twofish-256/ECB 运行时密钥槽（0x10a0）实际内容仍未取得；离线枚举已穷尽未命中。
- 复现脚本：`tools/dump_relayinit_new.py`（握手往返解码）、`tools/diff_relayinit.py`（逐字段表）、`tools/compare_body.py`/`compare_frame.py`（字节级 diff）、`tools/list_rpc_seq.py`（RPC 序列）、`tools/dump_echo_start.py`（EchoTest/StartVideo 报文）、`tools/test_relayinit.py`（连通自测）。

### 8.12 静态追溯：连接结构体 / RPC 解密偏移表 / EUC 媒体解密分支（2026-12-24，二轮 Ghidra）

对 `libDanaleEucVideo.so` 扩表反编译握手/会话线程与 AV 解密函数（产物 `tools/ghidra_out_euc2/`：`decomp/` 7 个目标函数、`sweep/` 3 个被调函数、`calls.txt` 调用边）。本轮把「报文字段 ↔ 结构体偏移」在**解密消费侧**与**媒体解密侧**钉死；出站 header/body 编码侧仍为未导出桩。

**连接结构体（`danaconn_with_relay` @0x5d614，`calloc(1,0x6f0)`）字段布局**：

| 偏移 | 内容 | 长度/说明 |
|---|---|---|
| +0x07 | userName / user_id | 0x3b，RelayInit body f4 |
| +0x16 | access_key | 0x3b，RelayInit body f5 |
| +0x6a2 | device_id | 0x30，RelayInit body f8 |
| +0x1f8 | security_key | 0x30，RelayInit 响应 f10.pb.f1 回填 |
| +0x608/+0x60c | 主 relay IP / 端口 | in_addr / u16 |
| +0x614/+0x61c | 备 relay IP / 端口 | 主站失败时回退 |

**握手调用链**：
- RelayInit（`FUN_000597dc`）：`x66_F16` 组 body → `x64_F1` 组 header → `x9_F15` 发送；响应 `x66_F33` decode，security_key 拷到 +0x1f8。
- EchoTest（`FUN_00058d40`）：`x66_F14` 组 EchoTest body → `x64_F1` 组 header；响应 `x66_F31` decode 后回写连接对象 +0x74(flag)/+0x78/+0x7c/+0x80/+0x84/+0x88。
- 会话线程（`FUN_0009a8fc`）：read `0x9bf58`、write `0x9b184`、hb `0x9bcb0`、flow `0x9af68`。

**RPC 解密消费侧偏移表（`dana_rpcMethod_v1_decrypt` @0xef284，param_1=RPC header 结构体）**：

| 结构体偏移 | 含义 |
|---|---|
| +0x127 | encryptflag，switch 分支 0/1/2/6/8/0x29 |
| +0x128 | has session_ak（bool，分支 6/8 用） |
| +0x505 | has timestamp（bool） |
| +0x144 | has nonce（bool） |
| +0x156 | has signature（bool）；+0x157 = sig.size（必须 0x20=32）；+0x158 = sig[32] |
| +0x168 | has ciphertext（bool） |
| +0x0e / +0x126 | salt：两个 4B 大端字拼成 8B |

密钥派生：PBKDF2-HMAC-SHA256（iter=1, dkLen=48）→ `[0:16]` AES-128 key、`[16:32]` IV、`[32:48]` HMAC key；HMAC-SHA256 32B 先校验签名，再 AES-128-CBC+PKCS5 解 body；`code_msg` 段先 base64 再做一次 CBC。三态 password：6=session_sk+16B 固定盐、8=固定 0x40 口令、0x29=security_key。

**read 线程帧分流（`0x9bf58`）**：帧头首字节 `>>5` 判类型——0=RPC 命令、1=音频、3=图片、4=视频；RPC 经 `x64_F2` parse header → `x58_F1` decrypt body → 按 method 分流（`DevEucHb` 心跳、`DevEucProbe` 探针、`ByeBye` 断连、`P2pConn` 忽略、其它响应入命令队列）。

**EUC relay 通道 AV 解密（`FUN_0009aa70`，24B 头）**：

AvData 结构体偏移 ↔ 帧头：

| AvData 偏移 | 帧头位置 | 字段 |
|---|---|---|
| +0x00 | head[4] | data_type |
| +0x01 | head[5] | data_code |
| +0x02 | head[6] | 保留 |
| +0x03 | head[7] | 保留 |
| +0x04 | head[8:12] | seq/ts |
| +0x08 | head[0xc:0xe] | u16 |
| +0x0a | head[0xe:0x10] | u16 |
| +0x0c | head[0x10:0x14] | encryptflag |
| +0x10 | head[0x14:0x18] | 密文长度 |

encryptflag 分支：**0**=明文直接拷贝；**1**=Twofish 解密，密钥槽 **+0xdb4**，负载 head+0x18；**100**=onekey，head+0x18 起 0x20=32B 密钥材料，`snprintf(buf,"%s%s",连接标识,材料)` → `x71_F1` → `x61_F20` 派生密钥，负载 head+0x38，解密后 `x61_F11` 释放密钥。

**Twofish 密钥槽派生链（`FUN_0009a860`）**：RelayInit 取得的 security_key 经 `x71_F1` 处理 → `x61_F20` 展开，写入连接对象 **+0xdb4**；未开 onekey 时改建 seq_creater。即 EUC 通道 Twofish 密钥由 security_key 派生，输入在 RelayInit 已明文拿到，派生函数 `x71_F1`/`x61_F20` 仍是待复刻黑盒。

**两套 AV 解密并行**：SDK `danacloud_decrypt_av_data` @0xad6d4 是旧云通道（密钥槽 0x568、10B 头、flag 0/1）；EucVideo `0x9aa70` 是 EUC relay 通道（槽 0xdb4、24B 头、flag 0/1/100）。`relay_new.pcap` 走后者。

**本轮仍未读出**：
- `x64_F1`(header encode)/`x64_F2`(header parse)、`x66_F16`/`x66_F14`(body encode) 为 PLT 桩；SDK 侧无同名导出符号，疑为 strip 内部 FUN，其「报文 pb 字段号 → 结构体偏移」写入点尚未定位。
- `x71_F1`/`x61_F20`（security_key → 0xdb4 Twofish 槽）函数体待反编译；`StartVideoRequest` 明文 pb 字段号仍缺。
- 卡点本质未变：离线枚举已穷尽未命中，需原生 ARM 环境 hook 取运行时密钥/明文，方能闭环出流。

### 8.13 运行时 hook 取证（emulated realm，2026-12-24 三轮；推翻/修正旧假设）

**环境突破（推翻 8.10 / 第 9 节"frida 枚举不到 ARM so、hook 受限"结论）**：LDPlayer 为 x86_64 + houdini 翻译层，frida 17.32.2 旧结论根因是默认 `realm='native'` 漏掉翻译层；attach 传 `realm='emulated'` 后可枚举到 50 个 ARM32 so 并 **inline hook** 其导出函数。实测最小隔离 hook 稳定命中、进程不崩。无需原生 ARM 模拟器（本机/云主机均无 KVM）。

**当前实时预览实际走 SDK 旧云通道**（`danacloud_decrypt_av_data` 槽 0x568 一线），不是 EUC relay 通道（`libDanaleEucVideo.so` 需进云回放才加载，本轮 maps 未映射）。

**运行时实测的两条密钥链**：

1. **PBKDF2-HMAC-SHA256 派生（SDK 媒体链，dkLen=32，非旧 RPC 的 48）**
   - password：security_key 轮换两条 base64 串，例 `Dz0VZGXJFjA=:zQEnh5dESCe8si4i`（len `0x1d`=29）；另一条 `Dz0VZ48JFn s=:H1XqudJSGtJ8v2E5`。
   - salt：**device_id 的 32 个 hex ASCII 字符**（`a41e4d261215e38845a312b04a73a28c`），saltlen=32。
   - iter=1，dkLen=**32**：`dk[0:16]`=AES key，`dk[16:32]`=IV（无 HMAC key）。
   - B 串派生固定值：key=`e0a6e8f99cda8bf646ef1c2054fd4fb2`，iv=`dcfbd573a69a78aaa955f5a5d122cc38`。

2. **两层 AES-128-CBC（实时视频块，非 Twofish）**
   - 一层：固定派生 key/iv 解 `0x30`=48B 会话包；输出 `out[0:16]`=二层 key，`out[16:32]`=二层 iv（尾部 `0x10` PKCS7 填充）。
   - 二层：一层派生 key/iv 解媒体块（密文 `0x160`~`0x410` 不等）；**视频块明文以 NAL 起始码 `00 00 00 01` 开头**。
   - 例：一层 out=`2494554c0974a16228af92c06f99f251 7956b86e9f0f7522b70c36a8fa25815a` → 二层 key=`2494554c…f251`、iv=`7956b86e…815a`，二层出 `00000001 0201d000…`。

**Twofish 归属（修正）**：`dana_twofish_decrypt` 本轮只命中信令 protobuf（解出 relay 地址列表 `120.226.41.81:8434[2]` 重复 4 次），**不是媒体通道**。旧"媒体=Twofish-256/ECB"仅对应 EUC relay 通道（槽 0xdb4）；SDK 旧云通道媒体走上述两层 CBC。两套 AV 解密并行的结论不变。

**二层块头模式（15 块：9 视频 + 6 非视频）**：
- 视频块头：`00 00 00 01 | 02 01 d0 00 | xx | 7f 48 10 | b4 b9 2f/e0 …`（+0~7、+9~11 固定，+8 随帧变化）。
- 非视频块：高熵头（音频 / 信令 / 索引块）。
- 注意：~~该头是大拿媒体封装，标准 H264/H265 NAL header 位置与剥除规则尚未对齐~~ **（已被 8.13.3 推翻：实为标准 HEVC 裸 NAL，无私有头；当时缺 SPS/PPS 是因只抓到 P 帧分片）**。

**本轮 hook 取证产物**：`tools/hook_dump2/3/4/5.jsonl`（明文/key/iv/帧头）、探针与运行器 `tools/probe_realm.js`、`tools/run_emulated.py`、`tools/probe_exports.js`、`tools/min_hook.js`、`tools/hook_dump5.js`、分析脚本 `tools/analyze_dump5.py` / `analyze_dump6.py`。

**仍未闭环（本轮未完成）**：
- 二层 out 缓冲区 hook 实测只安全读到 256B（块长达 0x410），完整帧明文 / SPS / PPS 尚未落盘；编码 H264/H265 终判、私有头→标准 NAL 剥除规则待定。
- EUC relay 通道 Twofish 槽 0xdb4 与 `x71_F1`/`x61_F20` 派生函数：需进云回放加载 `libDanaleEucVideo.so` 后再 hook。
- RPC v1 分支 6/8/0x29 的 password/salt 与报文字段映射、EchoTest/StartVideo 明文 pb 字段号仍缺。

**8.13.1 完整帧取证（dump7，修复长度解析后）**：
- 修复 `r1.toInt()` 取不到长度的问题（改用 `parseInt(toString(),16)`）后，二层块可完整读出（n=464/768/800/816/1024…）。
- **PBKDF2 根密钥派生已离线复现逐字节一致**（`tools/verify_derive.py`）：`PBKDF2-HMAC-SHA256(pw=security_key, salt=device_id 32hex ASCII, iter=1, dkLen=32)` → key/iv 与 hook 实测固定值 `e0a6…d12 / dcfb…c38` 完全相同。
- 二层视频块头（5 块样本，均为 P 帧分片，未见 SPS/PPS/IDR）：`00 00 00 01 | 02 01 d0 00 | xx | 7f 48 3a d0 b6 cf e8 …`；帧内除偏移 0 外无第二个 startcode。`danacloud_decrypt_av_data` 两条分支头偏移不同（旧通道 10B 头：[0]=type、[1:5]、[5]=encryptflag、[6]=密文长、data=+10；新通道：[0xe]=type、[0xf]=code、data=整段），当前二层 out 与最终 AvData 头之间仍隔一层解析，剥头规则待对照关键帧样本终判。
- 样本全为 P 帧分片，缺流起始 SPS/PPS/IDR，ffprobe 无法出图；需断开重连预览、在流起始阶段挂 hook 抓关键帧。
- 产物：`tools/hook_dump7.jsonl`、`dump7_video_full/strip8/strip12.h264`、`analyze_dump7.py`、`scan_dump7.py`、`verify_derive.py`。

**8.13.2 重连抓流起始（dump8，19 个视频块）**：断开重连预览后重抓，19 个视频块头全部为同一模式 `00 00 00 01 | 02 01 d0 00 | xx | 7f 48 3a d0 b6 …`，帧内除偏移 0 外**无第二个 startcode**，也未出现 SPS(0x67)/PPS(0x68)/IDR(0x65) 头。结论：~~当前 hook 到的二层 CBC 输出仍是大拿片内封装/分片，不是标准 H264/H265 NAL 流~~ **（已被 8.13.3 推翻：二层 CBC 输出即标准 HEVC 裸 NAL；本批 19 块全是 TRAIL_R 分片，故未见参数集/IDR）**。
- Java 侧数据流（`RawDataProcessor` → `DistributeController.sendVideoData` → `DecoderHelper` → `Decoder.consumeNalUnitsFromDirectBuffer`）：最终 NAL 来自 native 回填的 `AvData.data`；二层 CBC 输出距此仍隔一层 native 分片/组装。
- 下一步取最终 NAL 的入口：hook `libdecoder.so` 内 `consumeNalUnits*` native 实现（ARM32 导出符号，emulated realm 可挂），在 decoder 边界截最终 NAL，对照剥大拿片内头、终判编码。
- 产物：`tools/hook_dump8.jsonl`、`dump8_video_full/strip8/strip12.h264`、`analyze_dump8.py`。

**8.13.3 decoder 边界 hook 取证：标准 HEVC 裸流闭环出图（2026-12-24 四轮；推翻 8.13.1/8.13.2"片内封装/私有头"判断）**

- **Java→native 数据流（实测命中）**：`Decoder.consumeNalUnitsFromDirectBuffer(ByteBuffer, numBytes, PTS, isKeyframe)` → `avcodec_send_packet` → `ff_h2645_packet_split`。Hook 点：`libdecoder.so`（运行时基址 0x4a00000）三个 ARM32 导出符号；emulated realm 可挂。`consume` 的 r2 是 jobject 引用（非裸指针，emulated realm 无 Java 桥不能解 DirectBufferAddress），裸数据入口取在 `ff_h2645_packet_split(r0=H2645Packet*, r1=buf, r2=size)`。
- **编码终判：HEVC / H.265 Main，1920×1080**。关键帧大包内 NAL 序列（`00 00 00 01` 起头，偏移 4/5 为 HEVC NAL 头）：
  - `type 32 VPS`（27B）、`type 33 SPS`（38B）、`type 34 PPS`（11B）、`type 39 PREFIX_SEI`（13B）、`type 19 IDR_W_RADL`（46653B）；
  - 小包全为 `type 1 TRAIL_R`（非 IDR 分片），`02 01` 即 HEVC NAL 头（forbidden=0, nal_ref_idc=0, type=1）。
- **关键结论（推翻旧假设）**：二层 AES-CBC 解密输出**就是标准 HEVC 裸 NAL 流，没有额外大拿私有片内头**。8.13.1/8.13.2 观察到的 `02 01 d0 00 xx 7f 48 …` 是 HEVC `slice_segment_header` 起始字节（非私有头）；当时"仍是片内封装、需下游剥头"的判断不成立。此前 ffprobe 缺 SPS/PPS 无法出图，根因只是**只抓到 TRAIL_R 分片，未抓到打包 VPS/SPS/PPS/IDR 的关键帧大包**。
- **出图验证**：首个完整大包（46742B，VPS+SPS+PPS+SEI+IDR）写 `tools/dec_stream/idr_first.h265`，ffprobe 识别 `codec_name=hevc profile=Main width=1920 height=1080`；`ffmpeg -frames:v 1` 解出 `tools/dec_stream/idr_first.png`（客厅红外黑白画面，时间戳 17:42:21，与 App 预览一致）。同流多个关键帧大包（46667/46500/47741B）均可解。
- **大包/小包关系**：一个关键帧被打进一个大包（多 NAL 打包：VPS/SPS/PPS/SEI/IDR）；后续小包为 TRAIL_R 分片，按 PTS 顺序拼接即可成连续流。`keyframe=1` 的 consume 包约 0xb37c~0xc06a（46~49KB），普通包约 0x34b~0xa96。
- **集成复刻要点（SDK 旧云通道）**：TCP relay 建连 → RelayInit/RPC 解密 → 两层 AES-128-CBC 解媒体块 → 直接得到标准 HEVC NAL 裸流，可直接喂 HA camera 实体（H265），**无需二次剥头/分片重组**；按大包（含参数集+IDR）+后续小包顺序喂流即可。
- 产物：`tools/run_emulated.py`、`tools/hook_dec_rec.py`、`tools/probe_decoder.js`、`tools/hook_dec_probe.js`、`tools/hook_dec_dump.js`、`tools/analyze_dec.py / analyze_dec2.py / analyze_dec3.py`、`tools/hook_dec_rec.jsonl`、`tools/dec_stream/`（`idr_first.h265`、`all_idr.h265`、`idr_first.png`）。
- **未闭环**：① EUC relay 通道（`libDanaleEucVideo.so`，Twofish 槽 0xdb4，`x71_F1`/`x61_F20`）仍未取证，需进云回放加载该 so；② 实时预览当前实测走 SDK 旧云通道，集成复刻前需确认 HA 客户端实际建连后走哪条通道；③ 音频块（高熵非视频块）编码与帧头未单独拆分。

**8.13.4 SDK 旧云通道线帧头 + 两层 CBC 离线复现（2026-12-24 五轮；已落地 `euc.py`）**

- **出队帧头（hook `x1_F7` @0x36ebe6c，60 帧样本）**，对照 native AvData 结构（`onMediaDataRecieved`：+0 type/+1 code/+2 ch/+3 kf/+4 ts/+8 totseq/+0a seq/+0c size/+10 data）：

  | 偏移 | 字段 | 实测 |
  |---|---|---|
  | 0x00 / 0x01 | 标志 | 固定 `40 00` |
  | 0x02:03 | 帧总长 | 大端 u16 |
  | 0x04 | data_type | 视频=02 |
  | 0x05 | data_code | H265=04 |
  | 0x06 | ch_no | 01 |
  | 0x07 | key_frame | 00/01 |
  | 0x08 | time_stamp | 小端 u32 |
  | 0x0c | total_seq | 小端 u16 |
  | 0x0e | seq | 小端 u16（同 ts 下 1/2/3 分片号） |
  | 0x10 | flag | 固定 `0x66` |
  | 0x14 | dlen | 小端 u32 |
  | 0x18 | 载荷（密文） | — |

  5B 帧 `00 00 00 05 2e` 为心跳；个别 83B 帧为明文 protobuf 信令（"0.1.2"、"DevEucHb"）。

- **两层 AES-128-CBC（离线复现 OK，`tools/verify_layers.py` / `tools/verify_euc.py`）**：
  - PBKDF2-HMAC-SHA256(password=security_key, salt=device_id 32hex ASCII, iter=1, dkLen=32) → 固定 key[0:16]/iv[16:32]（一层会话包用）；
  - 一层会话包（48B，PKCS7 填充）解出 out[0:16]=二层 key、out[16:32]=二层 iv；**逐块轮换**，每个二层媒体块前配一个一层会话包（非全局一次）；
  - 二层媒体块 **无 PKCS7 填充**，raw CBC 解出；视频分片明文以 `00 00 00 01` 起头（`02 01 d0 00 xx 7f 48…`），偶数块为音频/其它数据（非 NAL 起头，按 code/起头码过滤）。dump8 二层 20 块中 10 块命中视频 NAL。
- **代码落地**：`euc.py` 新增 `derive_media_keys / decrypt_session_packet / decrypt_media_block`、`AvFrame`（含 `is_video`）、`parse_av_frame`（按上述偏移）、`recv_av_frame`、`iter_av_frames`（一层轮换 L2 key/iv → 二层解密 → 产出 HEVC 分片）；`py_compile` 通过，离线样本复现 NAL 起头一致。
- **仍未闭环（端到端自建连出流的最后缺口）**：EchoTest / StartVideo 的 RPC 加密握手（上行 f10 密文的明文 pb 字段号、password/salt/IV 映射）；在此之前 `iter_av_frames` 不被会话流程触发。

**8.13.5 RPC 握手帧概览 + 运行时 hook 取证（2026-12-24 六轮）**

- **`relay_new.pcap` 双向帧序列（`tools/dump_rpc_overview.py`）**：
  - 上行：`RelayInit(f10=160) → EchoTest(f10=96,6×16) → StartVideo(f10=16,1×16) → GetAlarm(f10=16) → StopVideo(f10=16)`；周期心跳 `DevEucHb(f10=48)`；其余媒体块按 `40 00` 前缀剥离。
  - 下行：`RelayInit 响应(f10=31) → EchoTest 响应(f10=16) → StartVideo 响应(f10=16) → GetAlarm 响应(f10=32) → StopVideo 响应(f10=16)`；心跳下行 `DevEucHb(f10=128/160)`。
  - 上行 `f25=12`、下行 `f25=0`；`f5` 上行=1/下行=2。RelayInit 响应 `f10.pb.f1` 即 **security_key**（形如 `Dzz/tMOYqWI=:aaaaaaaaaaaaaaaa`：8B base64 随机串 + 冒号 + 16×0x61）。
- **RPC 运行时 hook（`tools/hook_rpc_full.js`，emulated realm，SDK 基址 0x3600000）**：
  - **spawn 已打通**（`tools/run_spawn2.py`）：`dev.spawn(PKG) → dev.resume → sleep 3 待 houdini 初始化 → attach(realm="emulated")`；挂起状态直接 attach emulated 会断连（`ProtocolError: connection is closed`），resume 后再 attach 可稳定命中。
  - **实测导出地址偏移**（`tools/probe_addr.js`，enumerateExports 校准，functions.csv 段地址需 −0x10000）：`dana_pbkdf2_hmac_sha256` off=0xdad54、`dana_data2hmacsha256` 0x25a89c、`libdana_aes_cbc_encrypt` 0x10e640、`libdana_aes_cbc_decrypt` 0x10e6f4、`v1_decrypt` 0xdf284、`v2_decrypt` 0xe0e34；JNI 命令入口 `StartVideo_call` 0x97f2d、`StopVideo_call` 0x91241、`GetAlarm_call` 0x916cd、`GetFlip_call` 0x91c75、`GetConnectionInfo_call` 0x98059、`CreateConn_call` 0x9a7a5。
  - **v1_decrypt hdr 布局**（入参 `header, session_sk, security_key`）：`+0x00` u32=2、`+0x04` 版本串 `0.1.2`、`+0x15` method 字符串、`+0x50` 附近长度+密文、`+0x158` 32B 签名、`+0x157` 签名长度；salt1=`+0xe`、salt2=`+0x126`（均大端 u32）；0x29 分支 `password=security_key`、PBKDF2 dkLen=48→key[0:16]/IV[16:32]/HMAC[32:48]，HMAC 拼接顺序见反编译 113 行 533-617。
  - **本次会话命令加密标志**：命中的 `StartVideo / EchoTest / GetAlarm / GetFlip` 下行报文 `flag=0`（no need decrypt）、salt/签名全 0，未进 0x29 分支；仅 `DevEucHb` 心跳 flag 非 0、salt2 非 0、160B 密文。全部 pbkdf2 命中均为媒体链（pwlen=29、saltlen=32、**dklen=32**，password=security_key 整串、salt=device_id 32hex），与 euc.py 一致；**RPC 0x29 分支 dkLen=48 的派生/HMAC/上行加密本次未在运行时命中**。
  - **环境卡点**：上行 EchoTest/StartVideo 加密函数无独立导出（内联在命令发送路径）；本次会话进入全屏预览复用首页已建流，`StartVideo_call` 未再次触发；内层派生/加密在翻译层部分 stub 不可 attach。上行明文 pb 字段号、salt 两 u32 的 pb 映射、HMAC 签名拼接仍未取到；离线用 security_key/access_key/secret_key/user_id/device_id 作 password、零/空 salt 枚举 StartVideo 16B 密文未得合法 pb（`tools/verify_rpc.py`）。
- **下一步取证方向（闭环 RPC 上行）**：① 冷启动前置 hook（spawn 挂起后尽快 attach，或在 splash 停留期内挂载），确保 StartVideo_call 首次触发即被抓；② hook 命令入口入参 + 内部 `libdana_aes_cbc_encrypt / dana_pbkdf2_hmac_sha256(dkLen48) / dana_data2hmacsha256`，抓 StartVideo 上行明文 pb、password、salt8、key/iv/hmac、签名；③ 对齐 header `+0xe/+0x126/+0x158` 的 pb 字段号与 HMAC 拼接顺序后，在 euc.py 补上行组包加密。

**8.13.6 命令链加密真身：标准 Twofish-256/ECB（2026-12-24 七轮，推翻"AES-CBC 上行"假设）**

- **命令链定位（`tools/hook_cmd.js` 冷启动 hook，emulated realm，SDK 基址 0x3600000）**：
  - 命令真实实现 `danavideo_cmd_exe` → `cmd_exe_timeout`（syms 0xa9ab0）；`pool_get_ddp_client_cipher`（syms 0xccfc8）只从连接池按 `user_id+device_id` 取 cipher 对象与 16B 密钥串，不做加密。
  - 命令内层加密经 `dana_twofish_encrypt`（syms 0xef2a4），**不是** `libdana_aes_cbc/cfb`、`AES_set_encrypt_key`、底层 `aes_cbc/cfb`（这些本轮冷启动 0 命中）。
  - 实测参数顺序（反编译注释写反）：r0=明文 in、r1=密文 out（进函数为 0，onLeave 写密文）、r2=长度、r3=块长 16、r4=crypto context；**ECB 分组**：len=16/48/96 块独立、无 IV 链。
- **静态确认标准 Twofish 结构（Ghidra 反编译，syms 偏移）**：
  - `x61_F6`（0xfe094）分组循环 → `x61_F4`（0xfcf34，块核心）/`x61_F5`（0xfdc2c，16 轮加解密）；`x61_F21`（0xfcb3c）密钥调度。
  - F5：4×32 位字 A/B/C/D，**16 轮**（`<0x10`），每轮 S 盒查找（ctx+0x800/0x804）+ PHT 加法（`F0+F1*2`）+ 1-bit 旋转（`>>31 | <<1`）+ 轮密钥 XOR；输入/输出再与 ctx+0x10d4 轮密钥 XOR。F21：ctx+0x10a0 读 32B 原始密钥 ASCII，生成 **40 字轮密钥**（Twofish-256）+ 4×256 S 盒。
- **运行时明文/密文/密钥样本（`tools/cmd_samples3.json`，`parse_cmd3.py`）**：
  - StartVideo（命令码 0x1b）内层 16B 明文 `08 01 10 01 20 2d 30 00 08 08 08 08 08 08 08 08`（pb：f1=1,f2=1,f4=0x2d=45,f8=8，尾 8B PKCS7 0x08）；EchoTest 类内层 `08 01 0e 0e…`（0x0e 填充）。
  - **rawkey 每条消息随机**：ctx+0x10a0 读出 32 字符 hex ASCII（如 `f158f779e651f188c9d23df6d0978937`），22 条样本 22 个不同值；即内层 Twofish 用一次性临时密钥，临时密钥本身需由外层长期密钥包封后随外壳 pb 上行（外壳 f10 高熵 32B 段候选）。
  - cipher 串（`pool_get_cipher` 返回，ctx+0x2e4）形如 `Dz1E+ajC8sE=:aaaaaaPmaaaaaaaa`：左 13 字符 base64（解 9B）+ `:` + 右 16B ASCII；与 rawkey 的派生关系待解。
- **未闭环**：① 标准 Twofish-256 纯 Python 复刻（q0/q1/MDS/RS/密钥调度）尚未落地；② 随机 rawkey 由哪段长期密钥、用何算法/字段包封上行，服务端如何还原；③ 外层 pb 外壳与内层 f10 的字段号映射。离线 AES-ECB 枚举（cipher 串两段/secret_key/access_key/user_id/device_id/ks 头 16·24·32）对 StartVideo 16B 单块**全部未命中**，印证内层是 Twofish 而非 AES。

**8.13.7 命令内层 Twofish 已离线复刻命中（2026-12-24 八轮）**

- **算法/密钥实测**（`tools/hook_combined.js` 同会话配对，`parse_combined.py`；离线 `tools/verify_twofish.py` 用 oxifish Rust 绑定）：
  - 标准 **Twofish-256 / ECB**，块 16B，PKCS7 填充；密钥 = 32 字符 hex ASCII 串**本身**（不 hex decode），直接作为 32B 密钥材料。
  - 离线对 22 条样本（16B/48B 全块、96B 首块）首块加密比对**全部命中**；16B `08011001202d3000…`(StartVideo)、48B 心跳/告警、96B EchoTest 外壳明文均复现一致。
  - 调用链：`F20`(0xfc968，建 Twofish context，默认常量密钥 `"SnortHas2FishEncryptionRoutines!"`，实际入参覆盖) → `F21`(密钥调度 40 轮子密钥) → `F4/F5`(16 轮) → `dana_twofish_encrypt`。运行时槽位 +0x10a0=32B 密钥、+0x1000=轮密钥、+0x800=S 盒。
  - 外壳 pb 不含独立 rawkey 字段：f1=2、f2="0.1.2"、f3=method、f5=1、f10=内层密文、f11=req_id；tf 加密产出的 ct 即随后上行帧 f10（同会话 seq 配对一致）。
- **仍未闭环（命令上行最后缺口）**：① 每条命令的 Twofish 密钥（F20 入参，32hex，成对复用）由会话材料派生还是下行响应下发，F20 两个调用者（`x9_F20` 0xf72f8、`dana_rpcMethod_v1_decrypt` 0xef5b4）之上的密钥来源待追；② StartVideo/EchoTest 内层 pb 完整字段号（ch_no/client_type/video_quality/vstrm 映射）；③ 上行外壳组包与加密顺序在 euc.py 落地。媒体链（两层 AES-CBC）与本命令链（Twofish）派生材料勿混用。

**8.13.8 命令 Twofish 密钥来源排除取证（2026-12-24 九轮，`tools/hook_preview.js` / `hook_bt.jsonl` / `analyze_v1dec.py` / `enum3.py`）**

- hook `x61_F20` 实测：命令密钥为 **32hex ASCII 本身**（32B），上下行成对复用，随会话/通道/命令批次轮换（同会话抓到 75 个唯一值）。
- **已排除的来源**（对本会话全部 75 个密钥离线枚举，均不命中）：
  - **不在下行 RPC 明文**：`v1_decrypt` 出参仅含 security_key 串、`"0.1.2"` 版本号与二进制会话参数（端口/时间戳/会话 u32），无 32hex 命令密钥；
  - **不由本地凭证派生**：user_id / secret_key / access_key / device_id / user_name / security_key / hwid / hwidn / sid 等，做 MD5 / SHA1 / SHA256 / PBKDF2(iter=1, dkLen=16/32/48) / 双轮 MD5，单值、两两拼接、大小写、base64 左段字节全部试过，不命中；
  - **全局密钥槽未写入**：`enckey_v1_set`(0x10cfac) / `enckey_v2_set`(0x10cfec) 在本会话未被调用；`dana_rpcMethod_v1_decrypt` 全为 AES-CBC+PBKDF2+HMAC，不含 Twofish。
- **静态线索**：`x71_F1`=内存 MD5→16B→32hex；命令 Twofish 调用经混淆跳转表（LR=0xf7310，大函数 0xf72f8，ARM32 pc 相对 + 基址间接跳转），需继续反汇编该跳转表定位密钥写入点。
- **下行读取受限**：下行帧未命中 libc 的 read/recv/recvfrom/recvmsg/readv（SDK 自有 socket 封装）；下一步需 hook SDK 内部收帧/解密函数，才能取到完整下行命令协商报文（GetSecKey/SetSecKey 512B+128B sec key）。
- 本轮代码侧落地：`api.euc_tunnel` 已透传 `secret_key` 作为预留会话材料；`euc.py` docstring 记录上述排除清单；EchoTest/StartVideo 仍抛 `EucStreamNotReady`，不伪造画面。

**8.13.9 Python 自建连 RelayInit 连通自测（2026-12-24，`tools/debug_relayinit.py` / `verify_relayinit.py` / `parse_pcap_seq.py`）**

- 冷启动 hook SDK 自身 PLT import 桩（read/recv/recvfrom/recvmsg/write/send/sendto/sendmsg）抓到真实建连报文：relay 通道上行方法 `RelayInit`（P2P 直连通道另发 `P2pInit`，带本机局域网 IP）；RelayInit body 字段与历史 pcap 一致（f1=5/f4=uid32/f5=令牌53/f8=device_id32/f22=0x29+31×0），外壳 f1=2/f2="0.1.2"/f5=1/f11/f13=0/f25=12。
- **f7=2 根因已定位（实测对照）**：RelayInit body f5 收的是 **`access_token`（访问令牌，ProduceAccessToken 下发的 53B `g132322e31.xxx`）**，不是 `access_key`（续期键，RefreshAccessToken 用）。代码一度误传 access_key → 两个 relay 均响应 `f5=2, f7=2, f9="", f10=空`；同一会话把 f5 换成 access_token 后，`.81` / `.109:8434` 均 **`f7=0`** 并下发 `f10.pb.f1=security_key`（如 `Dz1m6nfTaBI=:aaaaaaaaaaaaaaaa`）。`euc_tunnel` 已改为传 `self.access_token`，集成侧 `verify_relayinit.py` 两 relay 自测通过。
- 注：早期记录把 f5 标注为 access_key（见 8.11 字段表）系误判，以本节为准；token 轮换制，重连前 `ensure_token()` 需保证 access_token 未过期。

**8.13.10 命令链 Twofish 密钥派生 + 纯 Python 复刻 + StartVideo 组包闭环（2026-12-24 十轮）**

- **命令密钥公式（离线 22 条样本全命中，`tools/rederive_keys.py` / `verify_cmd_key.py`）**：每条命令的内层 Twofish 密钥 = `MD5_hex(method 短名 + str(外壳 f11 请求序号) + "DaNalEsZ")`，得到 32hex；**32hex ASCII 串本身直接作 32B 密钥材料**（不 hex decode）。算法 **Twofish-256 / CBC，IV=16 字节全零，PKCS7**（早期记录"ECB"有误；单块场景 CBC 零 IV 与 ECB 等价，多块才暴露差异）。
- **内层 pb 对齐（pcap 三帧解出）**：
  - StartVideo（命令码 0x1b）：f1=ch_no、f2=client_type（PHONE_ANDROID=1/PHONE_IOS=2/PHONE_WP=3/PAD_ANDROID=4/…/WEB=10/TV=11）、f4=video_quality、f6=vstrm；实测明文 `08 01 10 01 20 <quality> 30 00`（高清 0x3c=60、流畅 0x2d=45），尾 PKCS7 0x08×8；`Java_..._StartVideo_call`(@0xa7f2c) 反编译确认入参 ch_no/client_type/video_quality/vstrm → executeCmd(0x1b)，响应仅回 fps。
  - EchoTest：f1=device_id(32B)、f16=user_id(32B)、f12=100、f13=0、f14=100、f15=6；f10/f11 为两个本地 u32（生成规则待 hook 组包函数）。
- **纯 Python Twofish 移植（`twofish.py`，HA requirements=[] 不能硬依赖 Rust wheel oxifish）**：标准 JS 参考实现移植；调试修正 MDS 槽位、f32/sbox 选轮换、S 盒前后半累积、k3/k2 层 lB 选轮换。KAT：全零密钥 16B 零输入 CBC 零 IV 命中标准值 `57ff739d4dc92c1bd7fc01700cc8216f`；StartVideo 单块加密逐字节复现历史 f10 `ce534f26ac80169a0f8fecb0b38471cc`。
- **代码落地（`euc.py`）**：`derive_cmd_key / encrypt_cmd / decrypt_cmd / _send_cmd / start_video`；`verify_euc_cmd.py` 纯 Python 解 pcap 三帧通过。RelayInit 真实连通自测通过（两个 relay 均 f7=0 下发 security_key）。
- **端到端实测（`tools/verify_euc_live.py`）**：RelayInit 后若跳过 EchoTest 直接发 StartVideo，relay **先推一条服务端发起的 EchoTest**（inner f1="EchoTest"、f22=1、f1=0，f5=1），客户端未回应则连接被关闭。即 **EchoTest 是服务端先推、客户端必须回应的握手**，不能跳过。
- **仍未闭环**：① EchoTest 上行 f10/f11 两个本地 u32 生成规则（RelayInit 响应未下发，离线两样本为变值）；② EchoTest 多块（96B）链接模式离线样本第二块起与标准 CBC 对不上，需实时首包定 CFB/OFB/CBC/ECB 重置 IV，勿凭离线噪声下结论；③ camera 实体尚未接 EucTunnel 出流；④ EUC 通道媒体解密分支（Twofish 槽 0xdb4）未复刻，`iter_av_frames` 当前是 SDK 旧云通道两层 AES-CBC。

**8.13.11 媒体线帧头偏移校正 + L2 会话包轮换方向（2026-12-25 十一轮；离线 raw_stream.bin 242 帧逐字节核对）**

- **帧头实测（整帧含 4B 长度前缀，纠正此前 dlen 偏移/端序误判）**：off0=0x40、off1=0x00、off2:3=大端 u16 总长；off4=data_type(2=VIDEO)、off5=data_code(4=H265)、off6=ch_no、off7=key_frame；off8:12=ts u32 LE；off12:14=totseq u16 LE、off14:16=seq u16 LE；off16:18=flag u16(0x66)；off18:20=保留 0；**off20:22=dlen u16 LE**（媒体块字节数，≈1040；此前误读 off20:24 u32 / 大端，导致 CBC 块长报错与错位）；off24=载荷 = 48B 会话包(PKCS7，末 16B=0x10) + dlen 媒体块。
- **L2 会话包派生（frida hook 9/9 全匹配验证）**：每个媒体帧内联 48B 会话包，一层 L1 解出后前 16B=L2 key、次 16B=L2 iv（PKCS7 末 16B=0x10），紧随媒体块用该 L2 解；逐帧轮换，不复用首片 L2。L1=PBKDF2(security_key, device_id)，key=dk[:16]/iv=dk[16:32]，hook 实测 L1/L2 全匹配；媒体块 AES-128-CBC 无填充，给定 L2 首块明文 hook 匹配。
- **端到端复测（2026-12-25，`verify_euc_stream.py`）**：RelayInit f7=0 正常下发 security_key；命令握手 + 媒体帧接收正常（无心跳约 5.9s/235 帧后被 relay 断连）。**心跳卡点已定位并修复**：
  - 心跳内层 f3 = user_name **原文 bytes**（此前误做二次 hex ASCII，15B 误传 30B）。
  - **DevEucHb 为 fire-and-forget**：服务端不回独立响应帧，`euc_heartbeat()` 只上行、不 `recv_frame()` 等应答；此前等待不存在的响应导致连接被 relay 关闭（一发即 `relay closed`）。修正后周期 2s 上行，25s/1020 帧稳定不断、心跳 15 次全被接受。
- **本轮 hook 解密链复核（`hook_av_decrypt.js` → `hook_av_full.jsonl`）**：attach `libdana_aes_cbc_decrypt`/`libdana_aes_cfb_decrypt`/`dana_twofish_decrypt`/`danacloud_decrypt_av_data`，连续抓 9 对 48B 会话包 + 1040B 媒体块。结论：App 实时媒体走 **AES-CBC**（非 Twofish）；L1 PBKDF2、会话包 CBC 解密、L2 key/iv 取段对 9/9 全部匹配；媒体块给定 L2 首块明文匹配。
- **仍未闭环（卡点，勿再离线猜密钥派生）**：Python 直连 relay 首片(seq1)可解出 VPS/SPS NAL（`00 00 00 01 40 01 0c 01`），续接片(seq>1)解出随机垃圾。算法链已 hook 验证通过，剩余疑点在网络帧媒体头/密文切分偏移，或续接片会话包与媒体块配对顺序；需反编译 SDK 收帧层函数（AvData 组装前）或 hook 收帧缓冲，定位每片密文在帧内的真实偏移。注意 hook 抓的是 App SDK 旧云通道（媒体块长 352/304/96/1040 交织），Python 直连 EUC relay 通道全 1040。

## 9.14 媒体链闭环结论（2026-12-25，路线 A 出流）

- **命令握手已闭环**：RelayInit → EchoTest → StartVideo → DevEucHb 心跳，Python 自建连可完整跑通。
- **媒体链密钥派生在线逐字节证实**：`dk=PBKDF2-HMAC-SHA256(password=security_key, salt=device_id 32hex ASCII, iter=1, dkLen=32)`；一层 key=dk[:16]、iv=dk[16:32]（会话恒定）；一层解 48B 会话包（CBC+PKCS7），二层 key=明文前 16、iv=明文次 16（逐片轮换）。hook 760 对样本 L1/L2 配对 100% 匹配。
- **最终根因（此前误判"媒体块无填充"）**：二层媒体块 AES-CBC 解密后**必须剥 PKCS7 填充**。844 个块全部带合法尾填充（末字节 1..16，16 占多数）；此前 `unpad=False` 使每片末尾混入 0x01/0x02/…/0x10，破坏 HEVC 语法（slice 头/PPS 错位，ffmpeg 报 PPS id out of range、cu_qp_delta 超范围）。剥填充后离线明文重组、Python 自建连两条路径均解出 1920×1080 完整红外黑白客厅画面。
- **重组规则**：同 `ts` 下 `seq=1..totseq` 按序拼接；`totseq<=1` 单片即完整 NAL；续接片是压缩视频中间字节，**不能**用"明文前 4B=00000001"判定单块成败。编码 H265；参数集 VPS/SPS/PPS/SEI 内嵌首个 IDR 大包，后续 TRAIL_R 分片按 PTS 续接。
- **静态定位**：两层 AES 调用者 `danavideo_decrypt_av_data` = sdk_device FUN_000e0894（Ghidra CSV 地址 = 运行时偏移 +0x10000，运行时偏移 0xd0894，hook 用 base+0xd0894）；会话包 frame+0x18(48B)，媒体块 frame+0x48，长度 frame+0x14；0x66 分支两层 AES，0x65/100/1 为 Twofish，0 透传。
- **代码落地**：`euc.py` 已按上述链实现 `derive_media_keys/decrypt_session_packet/decrypt_media_block(unpad=True，失败兜底 raw)/parse_av_frame/iter_av_frames/iter_nals/AvReassembler`；`camera.py` 新增后台 `_EucLiveSession`（lazy 建隧道、维护自参数集/IDR 起的帧缓冲、周期心跳、ffmpeg 出 JPEG 快照）作为自建 EUC 兜底，用户配置的 rtsp/bridge/snapshot 优先。编译通过，真实 HA 运行态待实测。
- **端到端验证**：`tools/verify_e2e.py`（心跳线程 + iter_nals 落 h265 + ffmpeg 出图）成功；产物 `tools/dec_stream/e2e.png`、`tools/dec_stream/reasm_full/all.png`。

## 10. 待复核 / 下一步清单
- [x] **阶段 1**：登录态已取得，云端取流接口已实测复核（见 8.8）；标准流不下发已证实（`is_stream=0`、`100037`）。
- [x] **阶段 2**：隧道拓扑 / RPC 明文 protobuf 外壳 / 鉴权字段 / 24B 帧头已抓通（见 8.9）；Ghidra 反编译还原算法体系（见 8.10）：AV=Twofish-256/ECB+PKCS5、RPC=PBKDF2-HMAC-SHA256(iter=1,48B)→key/IV/HMAC-key + HMAC-SHA256 + AES-128-CBC+PKCS5；编码 **H265**（243/498 帧一致）；48B 派生切分、Twofish 块模式/长度已闭环。
- [~] **阶段 2 收尾**：① ~~Twofish/AES 密钥取段~~ 静态链已定位（MD5(rodata)→32hex ASCII 槽 0x10a0），但离线枚举未命中，**运行时实际密钥待动态取证**；② 帧头→AvData 剩余 ch_no/key_frame/total_seq 偏移（非阻塞，解码器只消费 data 负载）；③ SPS/PPS 内嵌首关键帧 NAL（StartVideo 响应仅回 fps）。
- [~] **阶段 3**：协议脚手架 `tools/euc_protocol.py` 就位（RPC pb 封/解包、PBKDF2/AES-CBC/HMAC、媒体帧解析、Twofish 适配器留口）；离线枚举器 `tools/enum_twofish2.js`、`enum_seckey.js`。**未完成**：TCP 建连（relay 地址待定位）、RelayInit 组包上线、真实运行时密钥接入 → NAL 解出 → camera 实体接流。密钥材料未取得前不先写出流代码。

**当前卡点与可行推进方向（2026-12-24，离线枚举穷尽后）**：
- 静态算法/填充/派生主线已闭环（8.10）；离线对 498 帧 + 184 组候选密钥穷尽枚举，均无 NAL 起始码，证实**缺运行时实际密钥材料**（0x10a0 槽被会话/设备下发材料覆盖，或媒体负载另走 AES-CFB）；512B sec key 未在现有隧道 pcap 捕获。
- 模拟器侧动态 hook 仍受限：x86_64 + houdini 翻译层，frida 17.32.2 `enumerateModules` 枚举不到翻译执行的 ARM so，且无 Java 桥；`nativeDebug(false)`、`logDataStream=false`、`OnDebugListener.onDebug` 空实现，Java 层没有现成的密钥/明文帧观察口。
- 剩余可推进的两条路（择一）：
  1. **arm64 真机或原生 ARM 模拟器跑 frida**（最直接，补齐密钥字节）：hook `dana_twofish_decrypt / danacloud_decrypt_av_data / x61_F20(写 0x10a0 槽) / libdana_aes_cbc_decrypt / executeCmd / SetSecKey`，直接 dump 运行时密钥槽、子密钥、IV/随机数与明文 AvData，核对密钥切分与 Twofish 模式；同时抓 GetSecKey/SetSecKey 响应拿 512B sec key；
  2. **继续静态深挖**：在 Ghidra 工程内回溯 `x61_F20` 是否被会话流程二次调用、`executeCmd` 内 sec key 取材偏移；成本高，现有证据已指向运行时覆盖，边际收益低。
- relay 地址来源（已定位）：`danavideo_query_relayinfo`(@0xd8ff0) 从本地 SQLite 表 `srvinfo_base` 按 `user_id+device_id` 查 `relay_srv1/relay_port1/relay_srv2/relay_port2/relay_avalible`；该表由云端接口下发后缓存（native sqlite，与 danale.db 同库，AndroidKeyStore 加密离线不可解）。`GetDeviceServers` 不下发 8434 relay；待查写入 `srvinfo_base` 的云端命令（疑 `DanaleDnsAnalysis` / 设备配置下发）。pcap 实测 relay：`120.226.41.81:8434`（备选 109）。
- ~~真实连通自测（`tools/tunnel_client.py`）：TCP 可连 8434，发 RelayInit 后被 RST（WinError 10054）。~~ **已解决（见 8.11）**：根因为帧长度前缀少 4B + f22 标签丢失；校正后 `.109/.81` 均返回 RelayInit 响应并取得 security_key。剩余未闭环：EchoTest/StartVideo 密文的密钥派生与明文 pb 映射、媒体 Twofish 运行时密钥。
- 在运行时密钥材料落地前，camera 实体保持现状：仅消费用户手填的 `rtsp_url/bridge_url/snapshot_url`，无地址时如实返回空、不伪造画面。
- [ ] 复核 `video-policy / app-conn-policy` DNS `/query` 下发结果（策略 IP）、ByRtsp 启用条件与 `nativeGetMrl` 返回的本地 MRL 端口。
- [ ] （路线 B，已否决为默认）验证模拟器内 App 是否可导出一路本机可访问的流（MJPEG/RTSP）。

## 附：本轮产物

- 解包目录：`tools/apk_extract/`（含 `lib/armeabi/` 十个 so）
- jadx 全量 Java 反编译：`tools/jadx_full/`；单类 `tools/jadx_out/`
- dex 字符串提取：`tools/classes.txt`、`tools/classes2.txt`（提取脚本 `tools/extract_dex_strings.js`）
- so 逆向：`tools/sdk_device_syms.txt`（符号表）、`tools/sdk_device_strings.txt`、`tools/euc_strings.txt`；脚本 `tools/elf_symbols.py`、`tools/elf_funcs.py`、`tools/so_strings.py`
- frida 探测脚本：`tools/probe*.js`、`tools/scan_keys.js`、`tools/dump_hits.js`、`tools/dump_str.js`；运行器 `tools/run_js.py`
- 实测截图：`tools/shot_launch.png`（闪屏）、`tools/shot_2.png`（首页卡片实时预览）、`tools/shot_preview.png`（全屏预览）
- 日志：`tools/logcat_full.txt`
- 登录态（可复用，token 轮换后需重登）：`tools/login_state.json`；调试脚本 `tools/debug_login.py`（账号 CAS→ProduceAccessToken→拉全部接口）
- 隧道抓包：`tools/relay_live.pcap`（在连隧道）、`tools/handshake.pcap`（建连+RelayInit 握手）
- 协议分析脚本：`tools/analyze_pcap.py` / `analyze_pcap2.py`（流/熵/帧头）、`analyze_handshake.py`、`decode_pb.py`（protobuf 字段解码）、`dump_relayinit.py` / `dump_in.py`；反汇编 `tools/disasm.py`、`elf_crypto.py`、`elf_sym2.py`、`plt_map.py`
- 阶段 3 复刻/枚举脚本：`tools/euc_protocol.py`（RPC/密钥派生/帧解析骨架）、`tools/tunnel_client.py`（EUC 隧道客户端：connect/RelayInit 组包/收发/RPC 解密留口）、`decode_relayinit.py`（双向握手 pb 解码）、`scan_in_rpc.py`/`scan_in_len.py`（IN 响应分离/长度统计）、`scan_nal.py`（全帧起始码/熵扫描）、`derive_twofish_key.py`（MD5(rodata) 派生候选）、`enum_twofish2.js`/`enum_seckey.js`（Twofish 离线枚举）、`twofish_key_candidates.json`
- Ghidra headless 反编译产物：`tools/ghidra_out_euc/`（libDanaleEucVideo.so，51 函数）、`tools/ghidra_out_sdk/`（libdanale_sdk_device.so，238 函数；`decomp/` 伪代码、`xref/` 调用图、`summary.txt`、`key_funcs.csv`）；脚本 `tools/toolchain/ghidra_dumpanalysis.java`（GhidraScript）
