"""数据协调器：轮询设备列表与告警消息。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import HonorAuthError, HonorClient, HonorError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass
class HonorData:
    """一次轮询的结果。"""

    devices: dict[str, dict] = field(default_factory=dict)
    alarms: dict[str, list[dict]] = field(default_factory=dict)


class HonorCoordinator(DataUpdateCoordinator[HonorData]):
    """所有实体共享一个协调器，避免重复打接口。"""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: HonorClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}-{entry.data.get('username')}",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.entry = entry
        self.client = client

    async def _async_update_data(self) -> HonorData:
        try:
            data, new_state = await self.hass.async_add_executor_job(self._fetch)
        except HonorAuthError as err:
            raise UpdateFailed(f"登录态失效，需要重新登录：{err}") from err
        except HonorError as err:
            raise UpdateFailed(str(err)) from err
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"未知错误：{err}") from err
        # token 可能被续期过，写回 entry（必须在事件循环里调用）
        if new_state.get("access_token") != self.entry.data.get("access_token"):
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, **new_state}
            )
        return data

    def _fetch(self) -> tuple[HonorData, dict]:
        data = HonorData()
        selected = set(self.entry.data.get("device_ids") or [])
        for dev in self.client.get_devices():
            did = dev.get("device_id")
            if not did:
                continue
            # 配置流里用户勾选过的设备才纳入；老条目无 device_ids 视为全部
            if selected and did not in selected:
                continue
            data.devices[did] = dev
            try:
                data.alarms[did] = self.client.get_messages(did, 5)
            except HonorError as err:
                _LOGGER.debug("设备 %s 告警查询失败：%s", did, err)
                data.alarms[did] = []
        return data, self.client.dump_state()


def alarm_timestamp(msg: dict) -> datetime | None:
    """告警消息时间：alarm_time 为毫秒时间戳或字符串。"""
    raw = msg.get("alarm_time") or msg.get("msg_time")
    try:
        ts = int(raw)
    except (TypeError, ValueError):
        return None
    if ts > 10**12:
        ts = ts / 1000
    return datetime.fromtimestamp(ts, tz=timezone.utc)
