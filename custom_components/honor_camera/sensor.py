"""sensor 实体：最近告警时间。"""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HonorCoordinator, alarm_timestamp
from .entity import HonorDeviceEntity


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
            new_entities.append(HonorLastAlarmSensor(coordinator, device_id, dev))
        if new_entities:
            async_add_entities(new_entities)

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))


class HonorLastAlarmSensor(HonorDeviceEntity, SensorEntity):
    _attr_translation_key = "last_alarm"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: HonorCoordinator, device_id: str, dev: dict) -> None:
        super().__init__(coordinator, device_id, dev)
        self._attr_unique_id = f"{device_id}_last_alarm"

    @property
    def native_value(self):
        alarms = (self.coordinator.data.alarms or {}).get(self._device_id) or []
        return alarm_timestamp(alarms[0]) if alarms else None
