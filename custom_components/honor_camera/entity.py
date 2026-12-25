"""公共实体基类。

统一设备信息的来源，保证 HA 里呈现为三层结构：

    集成条目「荣耀智能摄像机（13414906510）」
        └── 设备「客厅」（= 摄像机名）  ← 一台摄像机一个设备
              ├── camera.客厅
              ├── binary_sensor.客厅_在线状态
              ├── binary_sensor.客厅_移动侦测
              └── sensor.客厅_最近告警时间

登录的手机号下有几台摄像机，就出现几个设备；点进设备才看到该机的实体。
"""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import HonorCoordinator


def camera_name(device_id: str, dev: dict) -> str:
    """摄像机显示名：优先 App 里设置的备注名（like_name）。"""
    return (
        dev.get("like_name")
        or dev.get("device_name")
        or dev.get("nick_name")
        or f"荣耀摄像机 {device_id[-4:].upper()}"
    )


def build_device_info(device_id: str, dev: dict) -> DeviceInfo:
    """一台摄像机 = 一个 HA 设备。identifiers 用 device_id，跨重启稳定。"""
    info = DeviceInfo(
        identifiers={(DOMAIN, device_id)},
        manufacturer=MANUFACTURER,
        model=dev.get("product_code") or "荣耀智能摄像机",
        name=camera_name(device_id, dev),
        serial_number=device_id,
        configuration_url="https://www.hihonor.com/cn/",
    )
    version = dev.get("soft_version") or dev.get("version") or dev.get("fw_version")
    if version:
        info["sw_version"] = str(version)
    return info


class HonorDeviceEntity(CoordinatorEntity[HonorCoordinator]):
    """所有实体共用：设备归属、可用性判定。"""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: HonorCoordinator, device_id: str, dev: dict
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._dev = dev
        self._attr_device_info = build_device_info(device_id, dev)

    @property
    def _current(self) -> dict:
        """设备最新快照（轮询会更新 like_name / online）。"""
        return (self.coordinator.data.devices or {}).get(self._device_id) or self._dev

    @property
    def available(self) -> bool:
        return super().available and self._device_id in (
            self.coordinator.data.devices or {}
        )

    @property
    def extra_state_attributes(self) -> dict:
        dev = self._current
        return {
            "device_id": self._device_id,
            "camera_name": camera_name(self._device_id, dev),
            "product_code": dev.get("product_code"),
            "ip_address": dev.get("ipaddr"),
            "online": dev.get("online"),
        }
