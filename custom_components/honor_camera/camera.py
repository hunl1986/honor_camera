"""camera 实体。

实时画面链路（2026-12-25 闭环）：
  * 实时流封闭在大拿闭源 EUC 私有隧道内（TCP 中继），无对外 RTSP/RTMP/HLS 端口，
    云端 REST 也不下发可直接拉取的标准流媒体地址（GetWatchUrl → 100037）。
  * 协议复刻已闭环：RelayInit → EchoTest → StartVideo → DevEucHb 心跳，媒体帧经
    两层 AES-CBC（PBKDF2-HMAC-SHA256 派生一层 key/iv，每片会话包解二层 key/iv），
    二层块剥离 PKCS7 填充后按 ts/seq 重组为完整 HEVC NAL。
  * 本实体通过 ``EucTunnel`` 在后台 executor 线程自建隧道、消费 ``iter_nals()`` 产出
    的 HEVC 裸帧；快照（``async_camera_image``）用 ffmpeg 把最近可解码片段解成 JPEG。
  * 仍优先使用用户在「选项」里配置的 rtsp/bridge/snapshot 地址；自建会话仅作兜底，
    任何握手/解码失败都如实返回 None，不伪造画面。
"""

from __future__ import annotations

import inspect
import logging
import os
import subprocess
import tempfile
import threading
import time

import requests

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HonorCoordinator, alarm_timestamp
from .entity import HonorDeviceEntity
from .euc import EucError

_LOGGER = logging.getLogger(__name__)

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15"

# HEVC NAL 类型
_VPS, _SPS, _PPS, _IDR_W = 32, 33, 34, 19


def _nal_type(nal: bytes) -> int:
    """返回 HEVC NAL 类型；非标准起始码返回 -1。"""
    if len(nal) >= 6 and nal[:4] == b"\x00\x00\x00\x01":
        return (nal[4] >> 1) & 0x3F
    if len(nal) >= 5 and nal[:3] == b"\x00\x00\x01":
        return (nal[3] >> 1) & 0x3F
    return -1


def _find_ffmpeg() -> str | None:
    """定位可用的 ffmpeg 可执行文件。"""
    for candidate in ("ffmpeg", r"C:\ffmpeg\bin\ffmpeg.exe"):
        try:
            r = subprocess.run([candidate, "-version"], capture_output=True,
                               timeout=5)
            if r.returncode == 0:
                return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _make_stream_source() -> object:
    """HA 2025.x 起 `Camera.stream_source` 改成协程（`async_get_stream_source` 会 await），

    旧版仍是同步方法。这里按基类实际形态生成对应签名，两个版本都能正常出流。
    """
    if inspect.iscoroutinefunction(getattr(Camera, "stream_source", None)):

        async def stream_source(self) -> str | None:  # noqa: ANN001
            return self._rtsp or None

        return stream_source

    def stream_source(self) -> str | None:  # noqa: ANN001
        return self._rtsp or None

    return stream_source


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    try:
        coordinator: HonorCoordinator = hass.data[DOMAIN][entry.entry_id]
    except (KeyError, AttributeError):
        _LOGGER.error("camera 平台未找到协调器数据，无法注册视频实体")
        return

    known: set[str] = set()

    @callback
    def _add_new_entities() -> None:
        """首次 + 之后轮询发现新摄像机时，自动补出对应设备。"""
        try:
            new_entities = []
            for device_id, dev in (coordinator.data.devices or {}).items():
                if device_id in known:
                    continue
                known.add(device_id)
                new_entities.append(HonorCameraEntity(coordinator, entry, device_id, dev))
            if new_entities:
                async_add_entities(new_entities)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("camera 实体注册失败")

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))


class _EucLiveSession:
    """后台持有一条 EUC 隧道，持续收 HEVC NAL 并维护最近可解码片段。

    全部网络/解码异常在内部吞掉并记录日志；对外只暴露最新 JPEG 或 None，
    绝不向实体泄露未捕获的隧道错误。
    """

    MAX_QUEUED = 64

    def __init__(self, coordinator: HonorCoordinator, device_id: str) -> None:
        self._coordinator = coordinator
        self._device_id = device_id
        self._lock = threading.Lock()
        self._frames: list[bytes] = []
        self._tunnel = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False
        self._last_error: str | None = None
        self._last_attempt = 0.0

    # ------------------------------------------------------------- 生命周期
    def ensure_start(self) -> None:
        """在 executor 线程内 lazy 建连 + 握手；冷却期内不重复尝试。"""
        if self._stop.is_set():
            return
        if self._started:
            return
        now = time.time()
        if now - self._last_attempt < 8.0:
            return
        self._last_attempt = now
        try:
            tunnel = self._coordinator.client.euc_tunnel(self._device_id)
            tunnel.connect()
            tunnel.relayinit()
            tunnel.echotest()
            tunnel.start_video(video_quality=tunnel.QUALITY_HD)
            tunnel.sock.settimeout(0.5)
            self._tunnel = tunnel
            self._thread = threading.Thread(
                target=self._run, name=f"honor-euc-{self._device_id[-6:]}", daemon=True)
            self._thread.start()
            self._started = True
            self._last_error = None
        except EucError as err:
            self._last_error = f"{type(err).__name__}: {err}"
            _LOGGER.debug("EUC 隧道未就绪：%s", self._last_error)
            self._close_tunnel()
        except Exception as err:  # noqa: BLE001
            self._last_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("EUC 隧道启动异常：%s", self._last_error)
            self._close_tunnel()

    def _run(self) -> None:
        tunnel = self._tunnel
        if tunnel is None:
            return
        last_hb = time.time()
        try:
            for nal in tunnel.iter_nals():
                if self._stop.is_set():
                    break
                self._push(nal)
                now = time.time()
                if now - last_hb >= 2.0:
                    try:
                        tunnel.euc_heartbeat()
                    except EucError:
                        pass
                    last_hb = now
        except EucError as err:
            self._last_error = f"{type(err).__name__}: {err}"
        except Exception as err:  # noqa: BLE001
            self._last_error = f"{type(err).__name__}: {err}"
        finally:
            self._close_tunnel()

    def _push(self, nal: bytes) -> None:
        t = _nal_type(nal)
        with self._lock:
            # 参数集 / 关键帧作为新片段起点，丢掉旧参考帧残差
            if t in (_VPS, _SPS, _PPS, _IDR_W):
                self._frames = []
            self._frames.append(nal)
            if len(self._frames) > self.MAX_QUEUED:
                self._frames = self._frames[-self.MAX_QUEUED:]

    def latest_jpeg(self, ffmpeg: str | None) -> bytes | None:
        """把缓冲片段交给 ffmpeg 解出最新一帧 JPEG。"""
        with self._lock:
            h265 = b"".join(self._frames)
        if not h265 or ffmpeg is None:
            return None
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".h265", delete=False) as fh:
                tmp = fh.name
                fh.write(h265)
            r = subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-f", "hevc", "-i", tmp,
                 "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                capture_output=True, timeout=10,
            )
            if r.returncode == 0 and r.stdout[:2] == b"\xff\xd8":
                return r.stdout
            self._last_error = (r.stderr or b"").decode("utf-8", "replace")[-120:]
            return None
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def close(self) -> None:
        self._stop.set()
        self._close_tunnel()

    def _close_tunnel(self) -> None:
        if self._tunnel is not None:
            try:
                self._tunnel.close()
            except EucError:
                pass
            self._tunnel = None
        self._started = False

    @property
    def last_error(self) -> str | None:
        return self._last_error


class HonorCameraEntity(HonorDeviceEntity, Camera):
    """一台摄像机 = 一个 camera 实体，同时是该设备的门户实体。"""

    _attr_name = None  # 主实体：名称直接取设备名（客厅）

    stream_source = _make_stream_source()

    def __init__(
        self, coordinator: HonorCoordinator, entry: ConfigEntry, device_id: str, dev: dict
    ) -> None:
        HonorDeviceEntity.__init__(self, coordinator, device_id, dev)
        Camera.__init__(self)
        self._entry = entry
        self._attr_unique_id = f"{device_id}_camera"
        self._session = _EucLiveSession(coordinator, device_id)
        # ffmpeg 路径惰性探测：避免在实体构造（事件循环）里同步跑子进程
        self._ffmpeg: str | None = None
        self._ffmpeg_checked = False
        self._attr_supported_features = (
            CameraEntityFeature.STREAM if self._rtsp else CameraEntityFeature(0)
        )

    def _get_ffmpeg(self) -> str | None:
        if not self._ffmpeg_checked:
            self._ffmpeg = _find_ffmpeg()
            self._ffmpeg_checked = True
        return self._ffmpeg

    # ------------------------------------------------------------- 基本信息
    @property
    def _bridge(self) -> str:
        """桥接取流地址：厂商 SDK（手机/模拟器里的 App）转发出来的 rtsp:// 或 http://。"""
        return (self._entry.options.get("bridge_url") or "").strip()

    @property
    def _snapshot(self) -> str:
        return (self._entry.options.get("snapshot_url") or "").strip()

    @property
    def _rtsp(self) -> str:
        if self._bridge.lower().startswith("rtsp://"):
            return self._bridge
        return (self._entry.options.get("rtsp_url") or "").strip()

    @property
    def extra_state_attributes(self) -> dict:
        attrs = super().extra_state_attributes
        alarms = (self.coordinator.data.alarms or {}).get(self._device_id, [])
        last = alarms[0] if alarms else {}
        last_ts = alarm_timestamp(last) if last else None
        attrs.update(
            {
                "channel_num": self._current.get("channel_num"),
                "alarm_count": len(alarms),
                "last_alarm": last_ts.isoformat() if last_ts else None,
                "last_alarm_snapshot_path": last.get("att_path")
                or last.get("save_path"),
                "bridge_url": self._bridge or None,
                "snapshot_url": self._snapshot or None,
                "stream_note": (
                    "已配置桥接地址，画面由厂商 SDK 转发" if self._bridge
                    else "客户端自建 EUC 隧道取流：两层 AES-CBC 解密 + PKCS7 剥离 + "
                    "ts/seq 重组为 HEVC；快照由 ffmpeg 解码最新帧。"
                ),
            }
        )
        if self._session.last_error:
            attrs["stream_last_error"] = self._session.last_error
        return attrs

    # --------------------------------------------------------------- 取流
    def _fetch_jpeg(self, url: str) -> bytes | None:
        """从 http 快照 / MJPEG 流里取一帧 JPEG。"""
        try:
            r = requests.get(url, timeout=12, stream=True, headers={"User-Agent": UA})
            if r.status_code != 200:
                return None
            buf = b""
            for chunk in r.iter_content(8192):
                buf += chunk
                start = buf.find(b"\xff\xd8")
                if start >= 0:
                    end = buf.find(b"\xff\xd9", start)
                    if end > 0:
                        return buf[start : end + 2]
                if len(buf) > 3_000_000:
                    break
            return None
        except requests.RequestException:
            return None

    def _render_latest_jpeg(self) -> bytes | None:
        """executor 线程内：探测 ffmpeg 并解码最新帧 JPEG。

        ffmpeg 探测（subprocess）必须在 executor 线程执行，不能在事件循环里同步调用。
        """
        return self._session.latest_jpeg(self._get_ffmpeg())

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        # 1. 用户配置的 http 快照 / MJPEG 桥接优先
        url = self._snapshot
        if not url and self._bridge.lower().startswith("http"):
            url = self._bridge
        if url:
            return await self.hass.async_add_executor_job(self._fetch_jpeg, url)

        # 2. 自建 EUC 隧道兜底：lazy 启动后台会话，取最新帧 JPEG
        await self.hass.async_add_executor_job(self._session.ensure_start)
        return await self.hass.async_add_executor_job(self._render_latest_jpeg)

    async def async_will_remove_from_hass(self) -> None:
        """实体卸载时关闭后台隧道会话。"""
        await self.hass.async_add_executor_job(self._session.close)
        await super().async_will_remove_from_hass()
