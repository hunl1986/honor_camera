"""配置流程。

两条路径（都是 App 的真实链路，只是入口不同）：
  1. 手机号 + 密码 → （已被信任的设备免短信，约 3 秒直接完成）
     若华为要求二次验证，会自动弹出短信验证码步骤 → 完成即信任本机浏览器
     （账号密码不会明文落盘）
  2. 粘贴接入凭据（access_key / secret_key / user_id）→ 直接续期出 token
     （当华为侧触发图形验证码风控、或不想再收短信时的兜底方案）

两条路径拿到的大拿 token 都会用 RefreshAccessToken 自动续期，之后无需再登录。
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv

from .api import (
    HonorAuthError,
    HonorCaptchaRequired,
    HonorClient,
    HonorError,
    HonorSmsRequired,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_LOGIN = vol.Schema({vol.Required("username"): str, vol.Required("password"): str})

STEP_CREDS = vol.Schema(
    {
        vol.Required("access_token"): str,
        vol.Required("access_key"): str,
        vol.Required("secret_key"): str,
        vol.Required("user_id"): str,
        vol.Optional("user_name", default=""): str,
    }
)


class HonorCameraConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._client: HonorClient | None = None
        self._username = ""
        self._password = ""
        self._masked = ""
        self._devices: list[dict] = []
        self._selected: list[str] = []

    # ---------------------------------------------------------------- 入口
    async def async_step_user(self, user_input=None):
        return self.async_show_menu(
            step_id="user",
            menu_options=["login", "creds"],
        )

    # ------------------------------------------------------ 路径一：账号密码
    async def async_step_login(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input["username"].strip()
            self._password = user_input["password"]
            client = HonorClient()
            try:
                self._masked = await self.hass.async_add_executor_job(
                    client.login_start, self._username, self._password
                )
                self._client = client
                self._devices = await self.hass.async_add_executor_job(client.get_devices)
                if not self._devices:
                    return await self._async_create(client)
                return await self.async_step_devices()
            except HonorSmsRequired as err:
                self._client = client
                self._masked = err.masked or self._masked
                return await self.async_step_sms()
            except HonorCaptchaRequired:
                errors["base"] = "captcha"
            except HonorAuthError:
                errors["base"] = "invalid_auth"
            except HonorError as err:
                _LOGGER.warning("登录失败：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("登录异常")
                errors["base"] = "unknown"

        return self.async_show_form(step_id="login", data_schema=STEP_LOGIN, errors=errors)

    async def async_step_sms(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None and self._client is not None:
            try:
                await self.hass.async_add_executor_job(
                    self._client.login_verify, user_input["code"].strip()
                )
                self._devices = await self.hass.async_add_executor_job(
                    self._client.get_devices
                )
                if not self._devices:
                    return await self._async_create(self._client)
                return await self.async_step_devices()
            except HonorAuthError:
                errors["base"] = "invalid_code"
            except HonorError as err:
                _LOGGER.warning("验证码校验失败：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("验证码异常")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema({vol.Required("code"): str}),
            description_placeholders={"phone": self._masked or self._username},
            errors=errors,
        )

    # -------------------------------------------------- 路径二：粘贴接入凭据
    async def async_step_creds(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            client = HonorClient()
            client.access_token = user_input["access_token"].strip()
            client.access_key = user_input["access_key"].strip()
            client.secret_key = user_input["secret_key"].strip()
            client.user_id = user_input["user_id"].strip()
            client.user_name = user_input.get("user_name", "").strip()
            client.username = client.user_name or client.user_id[:8]
            try:
                await self.hass.async_add_executor_job(client.refresh)
                self._client = client
                self._devices = await self.hass.async_add_executor_job(client.get_devices)
                self._username = client.username
                if not self._devices:
                    return await self._async_create(client)
                return await self.async_step_devices()
            except HonorAuthError as err:
                _LOGGER.warning("凭据校验失败：%s", err)
                errors["base"] = "invalid_creds"
            except HonorError as err:
                _LOGGER.warning("凭据校验失败：%s", err)
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("凭据校验异常")
                errors["base"] = "unknown"

        return self.async_show_form(step_id="creds", data_schema=STEP_CREDS, errors=errors)

    # -------------------------------------------------- 路径三：勾选设备
    def _device_options(self) -> dict[str, str]:
        """设备下拉选项：device_id -> 「备注名（在线/离线）」。"""
        options: dict[str, str] = {}
        for dev in self._devices:
            did = dev.get("device_id")
            if not did:
                continue
            name = (
                dev.get("like_name")
                or dev.get("device_name")
                or f"摄像机 {did[-4:].upper()}"
            )
            online = "在线" if dev.get("online") else "离线"
            options[did] = f"{name}（{online}）"
        return options

    async def async_step_devices(self, user_input=None):
        """列出账号下的摄像机，让用户勾选要添加的设备（默认全选）。"""
        errors: dict[str, str] = {}
        options = self._device_options()
        if user_input is not None:
            selected = list(user_input.get("device_ids") or [])
            if not selected:
                errors["base"] = "no_device"
            else:
                self._selected = selected
                if self._client is not None:
                    self._client.device_ids = selected
                return await self._async_create(self._client)

        schema = vol.Schema(
            {
                vol.Required("device_ids", default=list(options)): cv.multi_select(
                    options
                )
            }
        )
        return self.async_show_form(
            step_id="devices", data_schema=schema, errors=errors
        )

    # ---------------------------------------------------------------- 收尾
    async def _async_create(self, client: HonorClient):
        await self.async_set_unique_id(
            f"honor_camera_{client.user_id or self._username}"
        )
        self._abort_if_unique_id_configured()
        # 条目名 = 账号（手机号）；该账号下的每台摄像机各成为一个设备，挂在条目下
        account = self._username or client.username or self._masked
        if "*" in account and self._masked:
            account = self._masked
        title = f"荣耀智能摄像机（{account}）"
        return self.async_create_entry(title=title, data=client.dump_state())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HonorCameraOptionsFlow(config_entry)


class HonorCameraOptionsFlow(config_entries.OptionsFlow):
    """可选：填写外部桥接取流地址（rtsp:// / http MJPEG / http 快照）。

    未填时集成在后台自建 EUC 私有隧道取流，ffmpeg 解码出快照；填了桥接地址则优先走桥接。
    """

    def __init__(self, config_entry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "bridge_url",
                        default=self._entry.options.get("bridge_url", ""),
                    ): str,
                    vol.Optional(
                        "snapshot_url",
                        default=self._entry.options.get("snapshot_url", ""),
                    ): str,
                    vol.Optional(
                        "rtsp_url",
                        default=self._entry.options.get("rtsp_url", ""),
                    ): str,
                }
            ),
        )
