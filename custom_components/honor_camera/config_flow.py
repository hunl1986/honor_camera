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
from .const import (
    CONF_STREAM_MODE,
    DEFAULT_STREAM_MODE,
    DOMAIN,
    MODE_CLOUD,
    MODE_EUC,
    MODE_LABELS,
    resolve_stream_mode,
)
from .entity import camera_name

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
    """按设备选择实时画面取流方式：云端转推流 / EUC 私有隧道。

    先列出账号下全部设备（单台也列出），选项标注当前方式与云端转推支持
    情况；勾选要修改的设备后再选目标方式。切换后集成重载，选中的相机实体
    按所选方式取流，未勾选设备保持原方式。云端转推流仅在设备
    ``CheckDeviceStreamType is_stream=1`` 时可用；不支持的设备不提供云端选项，
    后端也会拦截，不会切到不可用的云端方式。
    """

    def __init__(self, config_entry) -> None:
        self._entry = config_entry
        self._selected: list[str] = []
        # device_id -> 是否支持云端转推（is_stream=1）；查询失败为空表，视为未知。
        self._stream_cap: dict[str, bool] = {}

    def _devices(self) -> dict[str, dict]:
        coordinator = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        if coordinator is None:
            return {}
        return dict(coordinator.data.devices or {})

    def _client(self):
        coordinator = self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)
        return getattr(coordinator, "client", None)

    async def _load_stream_cap(self, device_ids: list[str]) -> None:
        """查询各设备云端转推能力；网络/接口异常时留空，不阻断选择流程。"""
        self._stream_cap = {}
        client = self._client()
        if client is None or not device_ids:
            return
        try:
            rows = await self.hass.async_add_executor_job(
                client.check_stream_type, device_ids
            )
            for row in rows:
                did = row.get("device_id")
                if did:
                    self._stream_cap[did] = bool(row.get("is_stream"))
        except Exception:  # noqa: BLE001
            self._stream_cap = {}

    async def async_step_init(self, user_input=None):
        devices = self._devices()
        if not devices:
            # 暂无可配置设备：不改动既有选项，直接结束。
            return self.async_create_entry(title="", data=dict(self._entry.options))
        await self._load_stream_cap(list(devices.keys()))
        return await self.async_step_select_devices(None)

    async def async_step_select_devices(self, user_input=None):
        devices = self._devices()
        if user_input is not None:
            self._selected = list(user_input.get("device_ids") or [])
            if not self._selected:
                return self.async_show_form(
                    step_id="select_devices",
                    data_schema=self._device_schema(devices),
                    errors={"base": "no_device"},
                )
            return await self.async_step_choose_mode(None)

        return self.async_show_form(
            step_id="select_devices",
            data_schema=self._device_schema(devices),
            description_placeholders={"count": str(len(devices))},
        )

    def _device_schema(self, devices: dict[str, dict]) -> vol.Schema:
        options: dict[str, str] = {}
        for did, dev in devices.items():
            mode = resolve_stream_mode(self._entry.options, did)
            cap = self._stream_cap.get(did)
            if cap is True:
                cap_label = "云端转推：支持"
            elif cap is False:
                cap_label = "云端转推：不支持"
            else:
                cap_label = "云端转推：未知"
            options[did] = f"{camera_name(did, dev)}（当前：{MODE_LABELS[mode]}｜{cap_label}）"
        return vol.Schema(
            {vol.Required("device_ids", default=list(options)): cv.multi_select(options)}
        )

    def _selected_devices(self, devices: dict[str, dict]) -> list[str]:
        return [did for did in self._selected if did in devices]

    def _mode_schema(self, cloud_available: bool) -> vol.Schema:
        choices: dict[str, str] = {MODE_EUC: MODE_LABELS[MODE_EUC]}
        if cloud_available:
            choices[MODE_CLOUD] = MODE_LABELS[MODE_CLOUD]
        return vol.Schema(
            {vol.Required(CONF_STREAM_MODE, default=DEFAULT_STREAM_MODE): vol.In(choices)}
        )

    async def async_step_choose_mode(self, user_input=None):
        devices = self._devices()
        sel = self._selected_devices(devices)
        names = [camera_name(did, devices[did]) for did in sel]
        unsupported = [
            camera_name(did, devices[did])
            for did in sel
            if self._stream_cap.get(did) is False
        ]
        # 选中设备中只要有一台未明确不支持（支持或未知），就保留云端选项；
        # 全部明确不支持时只提供 EUC 私有隧道。
        cloud_available = any(self._stream_cap.get(did) is not False for did in sel)

        if user_input is not None:
            mode = user_input[CONF_STREAM_MODE]
            if mode == MODE_CLOUD and unsupported:
                return self.async_show_form(
                    step_id="choose_mode",
                    data_schema=self._mode_schema(cloud_available),
                    description_placeholders={
                        "devices": "、".join(names),
                        "unsupported": "、".join(unsupported),
                    },
                    errors={"base": "cloud_unsupported"},
                )
            raw = self._entry.options.get(CONF_STREAM_MODE)
            current = raw if isinstance(raw, dict) else {}
            merged = dict(current)
            for did in sel:
                merged[did] = mode
            return self.async_create_entry(
                title="", data={CONF_STREAM_MODE: merged}
            )

        return self.async_show_form(
            step_id="choose_mode",
            data_schema=self._mode_schema(cloud_available),
            description_placeholders={
                "devices": "、".join(names),
                "unsupported": "、".join(unsupported),
            },
        )
