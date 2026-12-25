"""常量定义。"""

DOMAIN = "honor_camera"
MANUFACTURER = "荣耀/华为智选 (Danale OEM)"

# ---- 华为账号 CAS（按 iOS App 内 H5 的真实参数复刻）----
CLIENT_ID = "100398835"
REDIRECT_URI = "hms://www.example.com"
# 抓包中 redirect 的 scope 带 openid 前缀，保持一致
SCOPE_WITH_OPENID = "openid https://www.huawei.com/auth/account/base.profile https://www.huawei.com/auth/account/age.range"
CAS = "https://id1.cloud.huawei.com/CAS/IDM_W/ajaxHandler"
CVERSION = "UP_CAS_6.26.4.100_blue"
# App 内 H5 用的是 90 / 90000300（网页版是 0 / 0）
REQ_CLIENT_TYPE = "90"
LOGIN_CHANNEL = "90000300"

# ---- 大拿云（Danale）----
DN_CLIENT_ID = "6794e1929d18e43fca9071326ba85628"
DN_CORE_CODE = "10002XLW"
# 主业务 REST（实测可用，见下）。APK assets/conf/client_id_type.conf 里的
# app-api/app-policy/app-blob 是泛化模板（-huawei.ictun.com 当前不做公网解析），
# 真实业务地址由 DNS 入口 /query 接口（cmd=QueryA）按 domain_name 下发 IP。
API_BASE = "https://app-api-22.ictun.com"
# DNS 解析入口（app-http-dns）：POST /query，body.domain_name=[app-api,app-policy,app-blob]
API_DNS = "https://app-http-dns-huawei.ictun.com"
APP_UA = "HuaweiVideo/1.0.185 (iPhone; iOS 26.4.2; Scale/3.00)"

# 取流/设备接口在 SDK 里的逻辑 Host（PlatformHost.VIDEO_CMS）经 DnsManager 映射到
# 上面的主业务 API，并非独立的 video-cms 域名；path 区分云回放与实时预览。
# 接口路由（jadx 反编译，字段见 api.py 对应方法）：
#   GetDeviceServers      POST /apiv5/dana_cloud_service  body.device_ids[] -> {device_id,path,port,server}
#   CheckDeviceStreamType POST /apiv5/dana_cloud_service  body.device_ids[] -> {device_id,is_stream}
#   GetWebPlayUrl         POST /apiv5/dana_cloud_service  body.object_id    -> {object_id,param,path,port,server}（云回放）
#   GetWatchUrl          POST /v5/device                 body.device_id,url_type[] -> {pull_url,watch_type}（RTMP19/FLV20/HLS21）
#   GetDeviceOnlineInfo  POST /v5/device                 body.device_ids[]  -> {device_id,online}
PATH_CLOUD_SERVICE = "/apiv5/dana_cloud_service"
PATH_DEVICE = "/v5/device"

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_CODE = "code"
CONF_TOKEN = "access_token"
CONF_ACCESS_KEY = "access_key"
CONF_SECRET_KEY = "secret_key"
CONF_DDP_SUITE = "ddp_suite"
CONF_USER_ID = "user_id"
CONF_USER_NAME = "user_name"
CONF_APP_DID = "app_did"
CONF_EXPIRE = "expire_time"
CONF_DEVICE_IDS = "device_ids"
CONF_STREAM_MODE = "stream_mode"
# 实时画面取流方式：cloud=云端转推流（CheckDeviceStreamType / GetWatchUrl 拉流），
# euc=自建大拿 EUC 私有隧道（两层 AES-CBC 解密重组 HEVC）。
MODE_CLOUD = "cloud"
MODE_EUC = "euc"
DEFAULT_STREAM_MODE = MODE_EUC

# 选项里展示给用户的方式名（与配置流 vol.In 文案保持一致）。
MODE_LABELS = {MODE_CLOUD: "云端转推流", MODE_EUC: "EUC 私有隧道"}

# options 里按设备存取流方式：{device_id: mode}；兼容升级前的全局字符串。
def resolve_stream_mode(options: dict, device_id: str) -> str:
    """取某台设备的取流方式；未单独配置时回落默认 EUC。"""
    raw = (options or {}).get(CONF_STREAM_MODE, DEFAULT_STREAM_MODE)
    if isinstance(raw, dict):
        mode = raw.get(device_id, DEFAULT_STREAM_MODE)
        return mode if mode in MODE_LABELS else DEFAULT_STREAM_MODE
    return raw if raw in MODE_LABELS else DEFAULT_STREAM_MODE


DEFAULT_SCAN_INTERVAL = 60

# ---- 默认设备身份（来自 iOS 端抓包的这台真实设备，已通过风控信任）----
# 换设备/换账号时可调用 caslogin.new_device_profile() 重新生成随机身份。
DEFAULT_PROFILE = {
    "fp": 'sNyzj7uCsZb3hfPP+svy17XVus+v3eHT6tq7iLCerM2vzPvI/87+mKOVoZajlazJ+JanxKfAjLmPvd293bqNqs2p3q6Qqc28hrLT5NPk0bSBt4BHIxNxEnRHdRIjGnwffExyRiEQbAo4VmwJPlltWGVCJFM+AMrvi/qV59uKu4ix0+qMu4zu1bKC59W3heaAGn1KLE9/T3pMckN1F3MUJhwtGXkZeV1uLm5aPwgwHSwfe0NwWm9caAI1DDkIYQU0V2RbYgVlBWUAyKKV98Xzk/fO6NWX27ve6tno1eC72+vdv4i00uXc6Yq41eHYsoez07SE4dHm0eXR4dnr2uvP/Ljg7d7s2+ra79u+2ODq2bvcuYmxh7KH4O3Vsoa1geXU4LyI4tSwy/6Y8tezxrGNvYuzhb2Pt4W9hbGFtJXxhPnF6dzj0veQ4LHEsJKnl/SWpJKllvaXppamlvTH98CH54O0gE10RnxDc0UmEndACjleago/GH4Nf0NkD2EDYw5eKUc0UjZQckNyRX1PeUtzQXYTJBQkQngVJUJ5SXFHcxQqHysfekt/TXUWJxYkFiEQOl1sUmFXNAU3UmlbOwI4VTBMeEAPa106XzoPbwxtVWA5WzsJPwtoVGUFMhd4FnYbJ2sFfhR/EnBJJkQtEV44QzFTM0IkBWoKbFYhUiRGYwxnAT1GLQFDDC1CMVZoDl00XDVRdgZkCzcPPA0qWjhAAjUGPRpqAT0FNgMkUDgKPQ41EmYAnfuWqJT2l6LF/Jr4xKWX8sX1kfbA2b3Zvoi1jenc6tju3+iB49Hh07DNr5u82KSe/pusm62d+Z36zv/O+sj+xf3P+MXxyPDX4dixh+PU4oBGfUktGyIWdg==',
    "hwid": "f6908e4d270349d38cae2eebec67e48a",
    "hwidn": "fdd2143bbe1942b299a8bc4e14d050fd",
    "sid": "2049373936f677a9b1f81975f9655d2539b2015405d0907b63d83a89bdc370e7ffd6abf94fca375b36a6",
    "idvc": "2",
    "ua": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
    "model": "iPhone (HAR)",
    "screen": "390x844",
    "created": 1797939377,
    "hwmeta": "",
    "source": "har:Stream-2026-12-22",
}
