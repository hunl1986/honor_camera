"""荣耀智能摄像机云端客户端。

登录链路（与 iOS App 内 H5 一致，见 caslogin.py）：
    手机号 + 密码 → 短信验证码 → 信任浏览器 → 华为 access_token
    → 大拿云 ProduceAccessToken → 大拿 access_token
    → MyAllDeviceList 设备列表 / GetDevMsgList 告警消息
    → RefreshAccessToken 用 access_key 续期（轮换制，旧 token 立即失效）

视频说明见 camera.py。
"""

from __future__ import annotations

import json
import time
import uuid

import requests

from .caslogin import AuthFailed, CaptchaRequired, CasError, CasLogin
from .const import (
    API_BASE,
    APP_UA,
    DEFAULT_PROFILE,
    DN_CLIENT_ID,
    DN_CORE_CODE,
    PATH_CLOUD_SERVICE,
    PATH_DEVICE,
)


class HonorError(Exception):
    """基础异常。"""


class HonorAuthError(HonorError):
    """账号密码 / 验证码错误。"""


class HonorCaptchaRequired(HonorError):
    """触发了图形验证码。"""


class HonorSmsRequired(HonorAuthError):
    """需要二次短信验证（正常流程）。"""

    def __init__(self, message: str, masked: str) -> None:
        super().__init__(message)
        self.masked = masked


class HonorApiError(HonorError):
    """云端接口返回错误。"""


class HonorClient:
    """一个账号对应一个实例。所有方法均为阻塞调用，请在 executor 中执行。"""

    def __init__(self, username: str = "", password: str = "") -> None:
        self.username = username
        self.password = password

        self.profile: dict | None = None
        self._cas: CasLogin | None = None

        self.access_token = ""
        self.access_key = ""
        self.secret_key = ""
        self.ddp_suite = ""
        self.user_id = ""
        self.user_name = ""
        self.app_did = ""
        self.expire_time = 0
        self.device_ids: list[str] = []

    # ------------------------------------------------------------------ 状态
    def load_state(self, data: dict) -> None:
        self.access_token = data.get("access_token") or ""
        self.access_key = data.get("access_key") or ""
        self.secret_key = data.get("secret_key") or ""
        self.ddp_suite = data.get("ddp_suite") or ""
        self.user_id = data.get("user_id") or ""
        self.user_name = data.get("user_name") or ""
        self.app_did = data.get("app_did") or ""
        self.expire_time = int(data.get("expire_time") or 0)
        self.device_ids = list(data.get("device_ids") or [])
        self.username = data.get("username") or self.username
        prof = data.get("profile")
        if isinstance(prof, dict) and prof.get("fp"):
            self.profile = prof

    def dump_state(self) -> dict:
        out = {
            "username": self.username,
            "access_token": self.access_token,
            "access_key": self.access_key,
            "secret_key": self.secret_key,
            "ddp_suite": self.ddp_suite,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "app_did": self.app_did,
            "expire_time": self.expire_time,
            "device_ids": self.device_ids,
        }
        if self.profile:
            out["profile"] = self.profile
        return out

    # ------------------------------------------------------- 第 1 步：密码
    def login_start(self, username: str, password: str) -> str:
        """提交账号密码。返回脱敏手机号；若服务端要求短信则抛 HonorSmsRequired。"""
        self.username, self.password = username, password
        if not self.profile:
            # 默认使用已通过风控的那台设备身份，保证「手机号+密码」一次登录成功
            self.profile = json.loads(json.dumps(DEFAULT_PROFILE))
        cas = CasLogin(self.profile)
        self._cas = cas
        try:
            masked = cas.start(username, password)
        except CaptchaRequired as err:
            raise HonorCaptchaRequired(str(err)) from err
        except AuthFailed as err:
            raise HonorAuthError(str(err)) from err
        except CasError as err:
            raise HonorApiError(str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise HonorApiError(f"登录请求异常：{err}") from err

        if masked:
            raise HonorSmsRequired("需要短信验证码", masked)

        # 该设备已被信任：CAS 会把回调指到账号中心，需再申请一张本 App 的 ticket
        try:
            hw_token = cas.silent_login()
        except Exception as err:  # noqa: BLE001
            raise HonorApiError(f"换取华为 token 失败：{err}") from err
        self._produce_token(hw_token, getattr(cas, "expires_in", 3600))
        return ""

    # ------------------------------------------------------- 第 2 步：验证码
    def login_verify(self, code: str) -> None:
        """提交短信验证码，信任浏览器并换取华为 + 大拿 token。"""
        if not self._cas:
            raise HonorAuthError("登录会话已失效，请重新输入账号密码")
        try:
            hw_token = self._cas.verify(code)
        except AuthFailed as err:
            raise HonorAuthError(str(err)) from err
        except CaptchaRequired as err:
            raise HonorCaptchaRequired(str(err)) from err
        except CasError as err:
            raise HonorApiError(str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise HonorApiError(f"验证码校验异常：{err}") from err
        self._produce_token(hw_token, getattr(self._cas, "expires_in", 3600))

    # ------------------------------------------------------------ 大拿 token
    def _produce_token(self, hw_token: str, expires_in: int) -> None:
        did = self.app_did or str(uuid.uuid4()).upper()
        body = {
            "app_lang": "ZH-CN",
            "third_token_or_code": hw_token,
            "third_expires_in": expires_in,
            "third_nick_name": self.username,
            "account_type": 7,
            "app_core": 1,
            "client_type": 1,
            "third_mode": 3,
            "terminal_check": 0,
            "terminal_device_name": "iPhone",
            "phone_code": "86",
            "location": ",",
            "terminal_device_type": "iPhone iOS26.4.2",
            "core_code": DN_CORE_CODE,
            "client_id": DN_CLIENT_ID,
            "app_did": did,
            "terminal_device_id": did,
            "push_id": "APN213",
            "third_refresh_token": "",
        }
        js = self._danale("/v5/oauth", "ProduceAccessToken", body, 17002, token="")
        data = js.get("body") or {}
        if not data.get("access_token"):
            raise HonorApiError(f"大拿 token 换取失败：{js}")
        self.access_token = data["access_token"]
        self.access_key = data.get("access_key", "")
        self.secret_key = data.get("secret_key", "")
        # SDK 响应字段为 ddp_cipher_suite（int 加密套件编号）；兼容历史 ddp_suite。
        self.ddp_suite = str(
            data.get("ddp_cipher_suite", data.get("ddp_suite", ""))
        )
        self.user_id = data.get("user_id", "")
        self.user_name = data.get("user_name", "")
        self.app_did = did
        self.expire_time = int(data.get("expire_time") or 0)

    # ------------------------------------------------------------- 续期
    def refresh(self) -> None:
        """用 access_key 续期（轮换制：旧 token 立即失效）。"""
        if not (self.access_key and self.user_id):
            raise HonorAuthError("缺少 access_key，需要重新登录")
        js = self._danale(
            "/v5/user",
            "RefreshAccessToken",
            {
                "client_id": DN_CLIENT_ID,
                "core_code": DN_CORE_CODE,
                "access_key": self.access_key,
                "user_id": self.user_id,
            },
            18001,
        )
        data = js.get("body") or {}
        if not data.get("access_token"):
            raise HonorAuthError(f"token 续期失败：{js}")
        self.access_token = data["access_token"]
        self.expire_time = int(data.get("expire_time") or 0)
        # 轮换制下若服务端回传了新的接入凭证，一并回存，避免下次续期仍用旧键
        if data.get("access_key"):
            self.access_key = data["access_key"]
        if data.get("secret_key"):
            self.secret_key = data["secret_key"]
        if data.get("user_id"):
            self.user_id = data["user_id"]
        if data.get("user_name") is not None:
            self.user_name = data["user_name"]
        suite = data.get("ddp_cipher_suite", data.get("ddp_suite"))
        if suite is not None:
            self.ddp_suite = str(suite)

    def ensure_token(self) -> None:
        if not self.access_token:
            raise HonorAuthError("未登录")
        if self.expire_time and self.expire_time - time.time() * 1000 < 24 * 3600 * 1000:
            self.refresh()

    # --------------------------------------------------------- 业务接口
    def _danale(
        self,
        path: str,
        cmd: str,
        body: dict,
        request_id: int,
        token: str | None = None,
        host: str = API_BASE,
    ) -> dict:
        payload = {
            "core_code": DN_CORE_CODE,
            "dana_time": int(time.time()),
            "client_id": DN_CLIENT_ID,
            "app_core": 1,
            "request_id": request_id,
            "app_type": 1,
            "cmd": cmd,
            "app_did": self.app_did or "00000000-0000-0000-0000-000000000000",
            "body": body,
            "page": 1,
            "page_size": 65536,
        }
        try:
            r = requests.post(
                host + path,
                params={
                    "token": self.access_token if token is None else token,
                    "client_id": DN_CLIENT_ID,
                    "core_code": DN_CORE_CODE,
                },
                json=payload,
                headers={"User-Agent": APP_UA, "Content-Type": "application/json"},
                timeout=25,
            )
            js = r.json()
        except (requests.RequestException, ValueError) as err:
            raise HonorApiError(f"{cmd} 请求失败：{err}") from err
        if js.get("code") != 0:
            raise HonorApiError(f"{cmd} 返回 {js.get('code')} {js.get('code_msg')}")
        return js

    def get_devices(self) -> list[dict]:
        self.ensure_token()
        js = self._danale(
            "/v5/device",
            "MyAllDeviceList",
            {
                "client_id": DN_CLIENT_ID,
                "size": 100,
                "phone_code": "86",
                "offset": 0,
                "core_code": DN_CORE_CODE,
            },
            3001,
        )
        return js.get("body") or []

    def get_messages(self, device_id: str, limit: int = 5) -> list[dict]:
        self.ensure_token()
        js = self._danale(
            "/v5/msg",
            "GetDevMsgList",
            {
                "client_id": DN_CLIENT_ID,
                "core_code": DN_CORE_CODE,
                "device_id": device_id,
                "total_num": limit,
                "end_time": int(time.time() * 1000),
                "phone_code": "86",
            },
            6001,
        )
        return js.get("body") or []

    # ------------------------------------- 取流 / 设备服务器（已用有效登录态实测）
    # 实测：该设备云端不下发标准流媒体 —— CheckDeviceStreamType is_stream=0、
    # GetWatchUrl 返回 100037 "The device is not support live"；GetDeviceServers
    # 只给到云消息/回放服务 198.11.168.174:8081（非实时隧道 relay）。实时画面只能走
    # 大拿 EUC 私有隧道（8434），详见《APK分析与取流闭环报告.md》8.8/8.9。

    def get_device_servers(self, device_ids: list[str]) -> list[dict]:
        """取设备接入/中继服务器。响应项：device_id / path / port / server。"""
        self.ensure_token()
        js = self._danale(
            PATH_CLOUD_SERVICE,
            "GetDeviceServers",
            {"device_ids": list(device_ids)},
            7001,
        )
        return js.get("body") or []

    def check_stream_type(self, device_ids: list[str]) -> list[dict]:
        """判断设备是否走云端转推流。响应项：device_id / is_stream。"""
        self.ensure_token()
        js = self._danale(
            PATH_CLOUD_SERVICE,
            "CheckDeviceStreamType",
            {"device_ids": list(device_ids)},
            7002,
        )
        return js.get("body") or []

    def get_watch_url(
        self, device_id: str, url_types: tuple[int, ...] = (19, 20, 21)
    ) -> list[dict]:
        """取实时观看拉流地址。url_type/watch_type：19=RTMP、20=FLV、21=HLS。

        响应项：pull_url / watch_type；若云端不下发（设备走 EUC 私有隧道），
        body 通常为空或返回不支持错误。
        """
        self.ensure_token()
        js = self._danale(
            PATH_DEVICE,
            "GetWatchUrl",
            {"device_id": device_id, "url_type": list(url_types)},
            8001,
        )
        return js.get("body") or []

    def get_online_info(self, device_ids: list[str]) -> list[dict]:
        """取设备在线状态。响应项：device_id / online。"""
        self.ensure_token()
        js = self._danale(
            PATH_DEVICE,
            "GetDeviceOnlineInfo",
            {"device_ids": list(device_ids)},
            8002,
        )
        return js.get("body") or []

    def get_cloud_pull_url(self, device_id: str) -> tuple[str, int | None]:
        """云端转推流：先判断设备是否支持云端转推，再取可拉流地址。

        返回 ``(pull_url, watch_type)``；设备未开启转推或不下发地址时抛 HonorError。
        ``watch_type``：19=RTMP、20=FLV、21=HLS。
        """
        self.ensure_token()
        stream = self.check_stream_type([device_id])
        info = next(
            (x for x in stream if x.get("device_id") == device_id),
            stream[0] if stream else {},
        )
        if not info.get("is_stream"):
            raise HonorError("设备未开启云端转推流（is_stream=0），请改用 EUC 私有隧道")
        rows = self.get_watch_url(device_id)
        for row in rows:
            url = row.get("pull_url") or ""
            if url:
                return url, row.get("watch_type")
        raise HonorError("云端未下发可拉取的流地址（GetWatchUrl 返回空）")

    def euc_tunnel(self, device_id: str, relay: tuple[str, int] | None = None) -> "EucTunnel":
        """构造 EUC 私有隧道客户端（仅组装凭证，不主动建连）。

        已闭环：RelayInit 握手、命令链 Twofish-256/ECB 密钥派生与 StartVideo
        组包、媒体链两层 AES-CBC + PKCS7 剥离 + ts/seq 重组。调用方在
        executor 内自行 connect() + relayinit()，未就绪步骤会抛 EucError，
        不会伪造画面。
        """
        from .euc import EucTunnel

        return EucTunnel(
            user_id=self.user_id,
            access_token=self.access_token,
            device_id=device_id,
            session_sk=self.secret_key.encode("ascii") if self.secret_key else b"",
            user_name=self.user_name,
            relay=relay or ("120.226.41.81", 8434),
        )

    def get_web_play_url(self, object_id: str) -> list[dict]:
        """云回放录像对象播放服务器（非实时预览）。

        响应项：object_id / param / path / port / server。
        """
        self.ensure_token()
        js = self._danale(
            PATH_CLOUD_SERVICE,
            "GetWebPlayUrl",
            {"object_id": object_id},
            7003,
        )
        return js.get("body") or []
