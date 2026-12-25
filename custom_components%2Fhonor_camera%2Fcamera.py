"""camera 实体。

实时画面链路（2026-12-25 闭环）：
  * 实时流封闭在大拿闭源 EUC 私有隧道内（TCP 中继），无对外 RTSP/RTMP/HLS 端口，
    云端 REST 也不下发可直接拉取的标准流媒体地址（GetWatchUrl → 100037）。
  * 协议复刻已闭环：RelayInit → EchoTest → StartVideo → DevEucHb 心跳，媒体帧经
    两层 AES-CBC（PBKDF2-HMAC-SHA256 派生一层 key/iv，每片会话包解二层 key/iv），
    二层块剥离 PKCS7 填充后按 ts/seq 重组为完整 HEVC NAL。
  * 本实体通过 ``EucTunnel`` 在后台 executor 线程自建隧道、消费 ``iter_nals()`` 产出
    的 HEVC 裸帧；后台常驻一条 ffmpeg 管道持续解码并缓存最新 JPEG，快照
    （``async_camera_image``）直接回读缓存，不再每次取图重开进程或从整段 GOP 重解码。
  * 取流方式由「选项」``stream_mode`` 决定：``cloud`` 云端转推流（ffmpeg 拉取
    GetWatchUrl 下发的 pull_url）；``euc`` 自建 EUC 私有隧道（默认）。两类会话对外
    接口一致，任何握手/取流/解码失败都如实返回 None，不伪造画面。
"""

from __future__ import annotations

import inspect
import logging
import os
import queue
import subprocess
import tempfile
import threading
import time
from collections import deque

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import HonorError
from .const import (
    DOMAIN,
    MODE_CLOUD,
    MODE_EUC,
    resolve_stream_mode,
)
from .coordinator import HonorCoordinator, alarm_timestamp
from .entity import HonorDeviceEntity
from .euc import EucError

_LOGGER = logging.getLogger(__name__)

# HEVC NAL 类型
_VPS, _SPS, _PPS, _IDR_W = 32, 33, 34, 19

# 前端 MJPEG 快照流轮询间隔。源流实测约 13fps（帧间隔 50~100ms），这里取
# 0.1s（10fps）作为流畅度与事件循环/executor 负担的平衡点；后端解码侧不再主动
# 抽帧，ffmpeg 每解出一帧即覆盖缓存，前端按此间隔回读最新帧。
_FRAME_INTERVAL = 0.1

# ffmpeg 输出 MJPEG 的目标宽度（源流 1920×1080）。真机实测：1080p 全尺寸 HEVC
# 软解 + MJPEG 编码在小内存容器上是卡顿主因——解码侧掉到约 10~12fps、偶发 2~3.5s
# 停顿，单帧约 59KB（带宽约 600KB/s）。缩放到 960 宽后单帧约 31KB（约 310KB/s），
# 浏览器 Web 端逐帧解码与传输压力明显下降；高度按 16:9 等比取偶数值。
_OUTPUT_WIDTH = 960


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
    """后台持有一条 EUC 隧道，持续收 HEVC NAL，常驻 ffmpeg 管道解码并缓存最新帧。

    调度对照 App（大拿 SDK 三级队列模型，反编译自 ``DistributeController`` /
    ``DecoderHelper``）：

      * 收帧线程把整帧 NAL 放入有界队列（抖动缓冲），与解码/喂码解耦；
      * 独立喂码线程出队，按源帧 ``time_stamp`` 与墙钟差值追赶睡眠，对齐源流
        时钟匀速喂给 ffmpeg，避免网络/解码突发把成片帧灌进管道；
      * ffmpeg stdin 持续收裸 HEVC，stdout 以 MJPEG 帧序列吐出，读线程按
        SOI(FFD8)/EOI(FFD9) 切帧并原子更新最新一帧。

    全部网络/解码异常在内部吞掉并记录日志；对外只暴露最新 JPEG 或 None，
    绝不向实体泄露未捕获的隧道错误。
    """

    MAX_QUEUED = 64
    # 抖动缓冲队列容量（整帧数，源流约 13fps，18 帧 ≈ 1.3s 反压余量）
    _NAL_QUEUE_MAX = 18
    # 缓存帧视为新鲜的最长秒数；超过则回退一次性兜底解码
    _JPEG_TTL = 5.0

    def __init__(self, coordinator: HonorCoordinator, device_id: str) -> None:
        self._coordinator = coordinator
        self._device_id = device_id
        self._lock = threading.Lock()
        self._frames: list[bytes] = []
        self._latest_jpeg: bytes | None = None
        self._latest_ts = 0.0
        self._ever_decoded = False
        self._stderr_tail = ""
        self._decoder_dead = False
        self._tunnel = None
        self._thread: threading.Thread | None = None
        self._feeder: threading.Thread | None = None
        self._nal_q: "queue.Queue[tuple[bytes, int, int]]" = queue.Queue(
            maxsize=self._NAL_QUEUE_MAX)
        self._ffmpeg: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False
        self._last_error: str | None = None
        self._last_attempt = 0.0
        self._last_decoder_restart = 0.0
        self._ffmpeg_path: str | None = None
        # 诊断计数（临时定位周期性卡顿用）
        self._stat = {"enq": 0, "fed": 0, "jpeg": 0, "drop": 0}
        self._nal_ring: "deque[int]" = deque(maxlen=30)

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
            _LOGGER.warning("EUC 隧道未就绪：%s", self._last_error)
            self._close_tunnel()
        except Exception as err:  # noqa: BLE001
            self._last_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("EUC 隧道启动异常：%s", self._last_error)
            self._close_tunnel()

    def _run(self) -> None:
        tunnel = self._tunnel
        if tunnel is None:
            return
        # ffmpeg 探测放在后台线程，避免在事件循环里同步起子进程
        self._ffmpeg_path = _find_ffmpeg()
        self._start_decoder()
        self._feeder = threading.Thread(
            target=self._feed_loop, name=f"honor-feed-{self._device_id[-6:]}",
            daemon=True)
        self._feeder.start()
        threading.Thread(
            target=self._diag_loop, name=f"honor-diag-{self._device_id[-6:]}",
            daemon=True).start()
        last_hb = time.time()
        try:
            for nal, kf, ts in tunnel.iter_nals(meta=True):
                if self._stop.is_set():
                    break
                self._enqueue(nal, kf, ts)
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
            self._close_decoder()
            self._close_tunnel()

    def _enqueue(self, nal: bytes, kf: int, ts: int) -> None:
        """整帧入抖动缓冲队列；积压时对照 App dropMode 丢弃非关键帧。

        队列满：关键帧（含 VPS/SPS/PPS/IDR）到来前，队列里的残差帧已无参考意义，
        清空积压后追最新关键帧；非关键帧直接丢弃新帧，让解码流追平，避免阻塞
        收帧线程。
        """
        try:
            self._nal_q.put_nowait((nal, kf, ts))
            self._stat["enq"] += 1
        except queue.Full:
            if kf:
                with self._lock:
                    while not self._nal_q.empty():
                        self._nal_q.get_nowait()
                try:
                    self._nal_q.put_nowait((nal, kf, ts))
                    self._stat["enq"] += 1
                except queue.Full:
                    pass
            else:
                self._stat["drop"] += 1

    def _feed_loop(self) -> None:
        """喂码线程：出队 → 按源帧时间戳对齐限速 → 写入 ffmpeg stdin。

        复刻 App ``DistributeController.run`` 的出队调度：相邻帧用源 ``time_stamp``
        差值与墙钟差值比较，我们跑得比源流快时补睡差值，使喂码节奏对齐源时钟；
        时间戳回绕/跳变（差值 >2000ms）则不睡眠，避免长睡。
        """
        prev_ts = 0
        prev_wall = 0.0
        while not self._stop.is_set():
            try:
                nal, _kf, ts = self._nal_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._decoder_dead:
                self._restart_decoder()
            if prev_wall and ts >= prev_ts and (ts - prev_ts) < 2000:
                target = (ts - prev_ts) / 1000.0
                elapsed = time.time() - prev_wall
                sleep_s = target - elapsed
                if sleep_s > 0:
                    time.sleep(min(sleep_s, 0.5))
            self._push(nal)
            self._feed_decoder(nal)
            self._stat["fed"] += 1
            self._nal_ring.append(_nal_type(nal))
            prev_ts = ts
            prev_wall = time.time()

    def _diag_loop(self) -> None:
        """临时诊断：每 5s 汇总队列长度与各环节计数、最新帧年龄、近段 NAL 类型。"""
        while not self._stop.is_set():
            time.sleep(5)
            with self._lock:
                age = time.time() - self._latest_ts if self._ever_decoded else -1.0
                ring = list(self._nal_ring)
                st = dict(self._stat)
            _LOGGER.warning(
                "[diag] q=%d enq=%d fed=%d jpeg=%d drop=%d age=%.1fs nal=%s",
                self._nal_q.qsize(), st["enq"], st["fed"], st["jpeg"],
                st["drop"], age, ring,
            )

    def _restart_decoder(self) -> None:
        """解码进程崩溃后重启，并重喂最近一段 GOP 缓冲，使其尽快出帧。

        2 秒冷却：进程起不来时避免每个收帧周期反复拉起子进程。
        """
        now = time.time()
        if now - self._last_decoder_restart < 2.0:
            return
        self._last_decoder_restart = now
        self._close_decoder()
        with self._lock:
            frames = list(self._frames)
        self._start_decoder()
        for nal in frames:
            self._feed_decoder(nal)

    # ------------------------------------------------------------- 解码管道
    def _start_decoder(self) -> None:
        """启动常驻 ffmpeg：stdin 收裸 HEVC，stdout 出 MJPEG 帧流。"""
        if self._ffmpeg_path is None:
            return
        try:
            self._ffmpeg = subprocess.Popen(
                [
                    self._ffmpeg_path, "-y", "-v", "error",
                    "-f", "hevc", "-i", "-",
                    "-an", "-vf", f"scale={_OUTPUT_WIDTH}:-2",
                    "-f", "image2pipe", "-vcodec", "mjpeg",
                    "-q:v", "5", "-",
                ],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self._reader = threading.Thread(
                target=self._pump_jpeg, name=f"honor-dec-{self._device_id[-6:]}",
                daemon=True)
            self._reader.start()
            threading.Thread(
                target=self._drain_stderr, name=f"honor-err-{self._device_id[-6:]}",
                daemon=True).start()
        except OSError as err:
            self._ffmpeg = None
            self._last_error = f"ffmpeg 启动失败：{err}"

    def _drain_stderr(self) -> None:
        """后台收集 ffmpeg 最后一段报错，便于在实体属性里诊断。"""
        proc = self._ffmpeg
        if proc is None or proc.stderr is None:
            return
        try:
            data = proc.stderr.read()
            tail = data.decode("utf-8", "replace")[-200:] if data else ""
            if tail:
                self._stderr_tail = tail
        except OSError:
            pass

    def _feed_decoder(self, nal: bytes) -> None:
        proc = self._ffmpeg
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(nal)
            proc.stdin.flush()
        except (OSError, ValueError):
            # 管道已断：关闭解码进程并标记死亡，交由下一轮收帧自动重启
            self._close_decoder()
            self._decoder_dead = True

    def _pump_jpeg(self) -> None:
        """从 ffmpeg stdout 切出完整 JPEG，缓存最新一帧。"""
        proc = self._ffmpeg
        if proc is None or proc.stdout is None:
            return
        buf = bytearray()
        try:
            while not self._stop.is_set():
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        buf = bytearray()
                        break
                    end = buf.find(b"\xff\xd9", start)
                    if end < 0:
                        break
                    frame = bytes(buf[start:end + 2])
                    now = time.time()
                    with self._lock:
                        # 不主动抽帧：ffmpeg 解出的每一帧都覆盖缓存最新帧，后端
                        # 节奏跟随源流；抽帧由前端轮询间隔统一控制。
                        self._latest_jpeg = frame
                        self._latest_ts = now
                        self._ever_decoded = True
                    self._stat["jpeg"] += 1
                    del buf[:end + 2]
        except OSError:
            pass
        self._decoder_dead = True
        if self._stderr_tail:
            self._last_error = f"ffmpeg: {self._stderr_tail}"

    def _push(self, nal: bytes) -> None:
        t = _nal_type(nal)
        with self._lock:
            # 参数集 / 关键帧作为新片段起点，丢掉旧参考帧残差
            if t in (_VPS, _SPS, _PPS, _IDR_W):
                self._frames = []
            self._frames.append(nal)
            if len(self._frames) > self.MAX_QUEUED:
                self._frames = self._frames[-self.MAX_QUEUED:]

    def latest_jpeg(self) -> bytes | None:
        """返回后台已解码的最新帧；缓存为空/过期时走一次性兜底解码。"""
        with self._lock:
            jpeg = self._latest_jpeg
            fresh = self._latest_jpeg is not None and \
                time.time() - self._latest_ts <= self._JPEG_TTL
            ever = self._ever_decoded
        if jpeg is not None and fresh:
            return jpeg
        # 解码管道存活但首帧尚未产出：等待管道出帧，不反复起兜底子进程
        if self._ffmpeg is not None and not ever and not self._decoder_dead:
            return None
        return self._decode_fallback()

    def _decode_fallback(self) -> bytes | None:
        """兜底：管道尚未出帧或已断时，用缓冲片段一次性解出一帧 JPEG。"""
        with self._lock:
            h265 = b"".join(self._frames)
        if not h265 or self._ffmpeg_path is None:
            return None
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".h265", delete=False) as fh:
                tmp = fh.name
                fh.write(h265)
            r = subprocess.run(
                [self._ffmpeg_path, "-y", "-v", "error", "-f", "hevc", "-i", tmp,
                 "-frames:v", "1", "-an", "-vf", f"scale={_OUTPUT_WIDTH}:-2",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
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
        with self._lock:
            while not self._nal_q.empty():
                try:
                    self._nal_q.get_nowait()
                except queue.Empty:
                    break
        self._close_decoder()
        self._close_tunnel()

    def _close_decoder(self) -> None:
        if self._ffmpeg is not None:
            try:
                if self._ffmpeg.stdin is not None:
                    self._ffmpeg.stdin.close()
            except OSError:
                pass
            try:
                self._ffmpeg.kill()
            except OSError:
                pass
            try:
                self._ffmpeg.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                pass
            self._ffmpeg = None
        self._reader = None
        self._decoder_dead = False
        self._stderr_tail = ""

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


class _CloudPullSession:
    """云端转推流会话：ffmpeg 直接拉取云端 pull_url，stdout 出 MJPEG 缓存最新帧。

    对外接口与 ``_EucLiveSession`` 一致：``ensure_start`` / ``latest_jpeg`` /
    ``close`` / ``last_error``，便于实体按取流方式无缝替换。拉流地址由
    ``HonorClient.get_cloud_pull_url`` 取得（CheckDeviceStreamType + GetWatchUrl）。
    """

    _JPEG_TTL = 5.0

    def __init__(self, coordinator: HonorCoordinator, device_id: str) -> None:
        self._coordinator = coordinator
        self._device_id = device_id
        self._lock = threading.Lock()
        self._latest_jpeg: bytes | None = None
        self._latest_ts = 0.0
        self._ever_decoded = False
        self._stderr_tail = ""
        self._decoder_dead = False
        self._ffmpeg: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False
        self._last_error: str | None = None
        self._last_attempt = 0.0
        self._ffmpeg_path: str | None = None
        self._url: str | None = None
        self._watch_type: int | None = None

    # ------------------------------------------------------------- 生命周期
    def ensure_start(self) -> None:
        """在 executor 线程内 lazy 取拉流地址 + 起 ffmpeg；冷却期内不重复尝试。"""
        if self._stop.is_set():
            return
        now = time.time()
        # 已建连但解码进程掉线：过冷却后重启，避免反复拉起子进程。
        if self._started:
            if self._decoder_dead and now - self._last_attempt >= 5.0:
                self._close_decoder()
                self._start_decoder()
                self._last_attempt = now
            return
        if now - self._last_attempt < 8.0:
            return
        self._last_attempt = now
        try:
            self._url, self._watch_type = self._coordinator.client.get_cloud_pull_url(
                self._device_id)
            self._ffmpeg_path = _find_ffmpeg()
            self._start_decoder()
            self._started = True
            self._last_error = None
        except HonorError as err:
            self._last_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("云端转推流未就绪：%s", self._last_error)
        except Exception as err:  # noqa: BLE001
            self._last_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("云端转推流启动异常：%s", self._last_error)

    # ------------------------------------------------------------- 解码管道
    def _start_decoder(self) -> None:
        if self._ffmpeg_path is None or not self._url:
            return
        try:
            self._ffmpeg = subprocess.Popen(
                [
                    self._ffmpeg_path, "-y", "-v", "error",
                    "-rw_timeout", "10000000",
                    "-i", self._url,
                    "-an", "-vf", f"scale={_OUTPUT_WIDTH}:-2",
                    "-f", "image2pipe", "-vcodec", "mjpeg",
                    "-q:v", "5", "-",
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self._reader = threading.Thread(
                target=self._pump_jpeg, name=f"honor-cloud-{self._device_id[-6:]}",
                daemon=True)
            self._reader.start()
            threading.Thread(
                target=self._drain_stderr,
                name=f"honor-cloud-err-{self._device_id[-6:]}",
                daemon=True).start()
        except OSError as err:
            self._ffmpeg = None
            self._last_error = f"ffmpeg 启动失败：{err}"

    def _drain_stderr(self) -> None:
        proc = self._ffmpeg
        if proc is None or proc.stderr is None:
            return
        try:
            data = proc.stderr.read()
            tail = data.decode("utf-8", "replace")[-200:] if data else ""
            if tail:
                self._stderr_tail = tail
        except OSError:
            pass

    def _pump_jpeg(self) -> None:
        proc = self._ffmpeg
        if proc is None or proc.stdout is None:
            return
        buf = bytearray()
        try:
            while not self._stop.is_set():
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        buf = bytearray()
                        break
                    end = buf.find(b"\xff\xd9", start)
                    if end < 0:
                        break
                    frame = bytes(buf[start:end + 2])
                    now = time.time()
                    with self._lock:
                        self._latest_jpeg = frame
                        self._latest_ts = now
                        self._ever_decoded = True
                    del buf[:end + 2]
        except OSError:
            pass
        self._decoder_dead = True
        if self._stderr_tail:
            self._last_error = f"ffmpeg: {self._stderr_tail}"

    def latest_jpeg(self) -> bytes | None:
        with self._lock:
            jpeg = self._latest_jpeg
            fresh = self._latest_jpeg is not None and \
                time.time() - self._latest_ts <= self._JPEG_TTL
        if jpeg is not None and fresh:
            return jpeg
        return None

    def close(self) -> None:
        self._stop.set()
        self._close_decoder()

    def _close_decoder(self) -> None:
        if self._ffmpeg is not None:
            try:
                if self._ffmpeg.stdin is not None:
                    self._ffmpeg.stdin.close()
            except OSError:
                pass
            try:
                self._ffmpeg.kill()
            except OSError:
                pass
            try:
                self._ffmpeg.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                pass
            self._ffmpeg = None
        self._reader = None
        self._decoder_dead = False
        self._stderr_tail = ""

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def url(self) -> str | None:
        return self._url

    @property
    def watch_type(self) -> int | None:
        return self._watch_type


class HonorCameraEntity(HonorDeviceEntity, Camera):
    """一台摄像机 = 一个 camera 实体，同时是该设备的门户实体。"""

    _attr_name = None  # 主实体：名称直接取设备名（客厅）
    # MJPEG 快照流轮询间隔：0.1s（10fps），后端不抽帧、缓存最新帧
    _attr_frame_interval = _FRAME_INTERVAL

    stream_source = _make_stream_source()

    def __init__(
        self, coordinator: HonorCoordinator, entry: ConfigEntry, device_id: str, dev: dict
    ) -> None:
        HonorDeviceEntity.__init__(self, coordinator, device_id, dev)
        Camera.__init__(self)
        self._entry = entry
        self._attr_unique_id = f"{device_id}_camera"
        self._mode = resolve_stream_mode(entry.options, device_id)
        if self._mode == MODE_CLOUD:
            self._session: object = _CloudPullSession(coordinator, device_id)
        else:
            self._session = _EucLiveSession(coordinator, device_id)
        self._attr_supported_features = (
            CameraEntityFeature.STREAM if self._rtsp else CameraEntityFeature(0)
        )

    async def async_added_to_hass(self) -> None:
        """实体加入后即后台建会话，便于自动观测内部调度计数。"""
        await super().async_added_to_hass()
        self.hass.async_add_executor_job(self._session.ensure_start)

    # ------------------------------------------------------------- 基本信息
    @property
    def _rtsp(self) -> str:
        """仅云端转推流且拉流地址为 rtsp:// 时作为 HA stream 源。"""
        if self._mode == MODE_CLOUD and getattr(self._session, "url", None):
            url = self._session.url
            return url if url.lower().startswith("rtsp://") else ""
        return ""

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
                "stream_mode": self._mode,
                "cloud_url": getattr(self._session, "url", None),
                "watch_type": getattr(self._session, "watch_type", None),
                "stream_note": (
                    "云端转推流：ffmpeg 拉取云端 pull_url 解码出快照"
                    if self._mode == MODE_CLOUD
                    else "客户端自建 EUC 隧道取流：两层 AES-CBC 解密 + PKCS7 剥离 + "
                    "ts/seq 重组为 HEVC；后台常驻 ffmpeg 管道持续解码，快照回读最新帧。"
                ),
            }
        )
        if self._session.last_error:
            attrs["stream_last_error"] = self._session.last_error
        return attrs

    # --------------------------------------------------------------- 取流
    def _render_latest_jpeg(self) -> bytes | None:
        """executor 线程内：回读后台解码缓存的最新帧 JPEG。

        ffmpeg 探测/子进程都在后台会话线程内完成，这里只做缓存读取，不在事件
        循环里做任何阻塞调用。
        """
        return self._session.latest_jpeg()

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """按所选取流方式 lazy 启动后台会话，回读最新帧 JPEG。"""
        await self.hass.async_add_executor_job(self._session.ensure_start)
        return await self.hass.async_add_executor_job(self._render_latest_jpeg)

    async def async_will_remove_from_hass(self) -> None:
        """实体卸载时关闭后台会话。"""
        await self.hass.async_add_executor_job(self._session.close)
        await super().async_will_remove_from_hass()
