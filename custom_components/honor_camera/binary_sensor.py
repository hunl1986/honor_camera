"""binary_sensor 实体：在线状态、移动侦测（基于告警消息）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HonorCoordinator, alarm_timestamp
from .entity import HonorDeviceEntity

MOTION_WINDOW = timedelta(seconds=120)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: HonorCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    @callback
    def _add_new_entities() -> None:
        new_entities = []
        for device_id, dev in (coordinator.data.devices or {}).items():
            if device_id in known:
                continue
            known.add(device_id)
            new_entities.append(HonorOnlineSensor(coordinator, device_id, dev))
            new_entities.append(HonorMotionSensor(coordinator, device_id, dev))
        if new_entities:
            async_add_entities(new_entities)

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))


class HonorOnlineSensor(HonorDeviceEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "online"

    def __init__(self, coordinator, device_id, dev) -> None:
        super().__init__(coordinator, device_id, dev)
        self._attr_unique_id = f"{device_id}_online"

    @property
    def is_on(self) -> bool:
        return bool(self._current.get("online"))


class HonorMotionSensor(HonorDeviceEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.MOTION
    _attr_translation_key = "motion"

    def __init__(self, coordinator, device_id, dev) -> None:
        super().__init__(coordinator, device_id, dev)
        self._attr_unique_id = f"{device_id}_motion"

    @property
    def is_on(self) -> bool:
        alarms = (self.coordinator.data.alarms or {}).get(self._device_id) or []
        if not alarms:
            return False
        ts = alarm_timestamp(alarms[0])
        if ts is None:
            return False
        return (datetime.now(timezone.utc) - ts) < MOTION_WINDOW
