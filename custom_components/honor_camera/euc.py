"""大拿（Danale）EUC 私有隧道协议客户端（路线 A 纯协议复刻）。

本模块是 HA 集成内的自包含实现，不依赖 `tools/` 逆向工作区。
已在模拟器实时抓包（`tools/relay_new.pcap`）与 Python 连通自测中闭环的部分：

  * TCP 直连 relay:8434；RPC 帧 = 4B 大端长度前缀 + protobuf header；媒体帧前缀 `40 00`。
  * **帧长度前缀 = body 长度 + 4**（前缀自身 4B 计入总帧长；实测 body=194 → 前缀 0xc6=198）。
  * RelayInit 请求 f10 body 字段（字节级对齐真实报文）：
      f1 varint=5；f4 string(32)=user_id；f5 string(53)=access_token（访问令牌；
      注意：relay 鉴权收的是 access_token，不是 access_key 续期键，传错则 f7=2 拒绝）；
      f8 string(32)=device_id；f22 string(32)=0x29 + 31×0x00。
  * RelayInit 响应：f5=2、f7=0、f9=""，f10 内嵌 pb，其 f1 字符串 = security_key（≤48B，
    形如 `Dz0BFe+YpQ0=:aaaaaaaaaaaaaaaa`，前 8B base64 随机串 + 冒号 + 16×0x61 填充）。
  * 完整建连序列：RelayInit → EchoTest → StartVideo → 连续 AV 媒体帧。

命令信令链（已闭环，2026-12-24 历史 pcap 三帧决定性验证）：
  * 命令密钥 = MD5_hex(method + str(req_id) + "DaNalEsZ")，32hex ASCII 即 32B
    Twofish-256 密钥；CBC、零 IV、PKCS7；req_id 即外壳 pb f11。
  * StartVideo 内层 pb（16B）：f1=ch_no、f2=client_type、f4=video_quality、f6=vstrm。
  * EchoTest 内层 pb：f1=device_id(32B)、f16=user_id(32B)，f12=100、f13=0、
    f14=100、f15=6 为恒定参数；f10/f11 为两个本地 u32（随机/时间戳，生成规则待 hook）。

媒体链（SDK 旧云通道，已闭环出裸 HEVC，见下）；EUC 通道媒体解密分支仍待复刻。

**8.13 运行时 hook 实测修正（SDK 旧云通道，非本 EUC 通道，供对照勿混淆）**：
  * 当前 App 实时预览先走 SDK 旧云通道（`danacloud_decrypt_av_data` 槽 0x568），其媒体
    解密是 **两层 AES-128-CBC**，不是 Twofish：
      - PBKDF2-HMAC-SHA256(password=security_key, salt=device_id 32hex ASCII,
        iter=1, dkLen=32) → dk[0:16]=固定 key，dk[16:32]=固定 IV；
      - 一层 CBC 解 48B 会话包 → out[0:16]=二层 key，out[16:32]=二层 IV；
      - 二层 CBC 解媒体块，视频块明文以 NAL 起始码 `00 00 00 01` 开头。
    Twofish 在该通道只解信令 protobuf（relay 地址列表），不碰媒体。
  * EUC relay 通道（本模块目标，`libDanaleEucVideo.so`，槽 0xdb4）的媒体解密分支仍是
    Twofish（0=明文 / 1=Twofish / 100=onekey），与 SDK 旧云通道是两套并行实现。

**8.13.3 decoder 边界取证（SDK 旧云通道，标准 HEVC 裸流已闭环出图）**：
  * 在 `libdecoder.so` 边界 hook `consumeNalUnitsFromDirectBuffer → avcodec_send_packet →
    ff_h2645_packet_split` 截最终喂解码器的数据，ffmpeg 成功解码出图（客厅画面，
    1920×1080）。编码终判 **HEVC/H.265 Main**。
  * NAL 序列：关键帧大包内含 `VPS(32) → SPS(33) → PPS(34) → PREFIX_SEI(39) →
    IDR_W_RADL(19)`；后续小包全为 `TRAIL_R(1)` 分片。二层 AES-CBC 解密输出**就是
    标准 HEVC 裸 NAL，无额外私有片内头**；旧观察到的 `02 01 d0 00 …` 是 HEVC
    slice_segment_header 起始字节，不是待剥头。
  * 复刻 HA 客户端时：两层 CBC 解出的媒体块剥掉 PKCS7 填充后按顺序拼裸流即可直接喂
    camera 实体，无需二次剥头；大包（参数集+IDR）必须在前，后续 TRAIL_R 分片按 PTS 顺序续接。
  * 状态：自建连到两层 CBC 解密 + 重组已端到端闭环（2026-12-25），`iter_nals` 产出完整 HEVC。

静态已钉死的参照（8.12，供后续 hook 对齐）：
  * RPC header 结构体偏移：+0x127 encryptflag(0/1/2/6/8/0x29)、+0x157 sig.size、
    +0x158 sig[32]、salt=+0x0e 与 +0x126 两个大端 u32；RPC 链 PBKDF2(iter=1,
    dkLen=48) → key[0:16]/IV[16:32]/HMACkey[32:48]，AES-128-CBC+PKCS5，code_msg
    先 base64 再 CBC。（注意：SDK 媒体链 dkLen=32，无 HMAC key，两套勿混用。）

**8.13.4 SDK 旧云通道线帧头 + 两层 CBC 实测（F7 出队帧，离线已复现派生链）**：
  * 线帧头（小端/大端已逐字段核对，对照 native AvData 结构 +0 type/+1 code/+2 ch/
    +3 kf/+4 ts/+8 totseq/+0a seq/+0c size/+10 data）：
      off0=0x40, off1=0x00, off2:3=大端 u16 帧总长, off4=data_type, off5=data_code
      （4=H265）, off6=ch_no, off7=key_frame, off8=ts u32, offc=totseq u16,
      offe=seq u16（同一 ts 下 1/2/3 分片号）, off10=flag=0x66, off14=dlen u32,
      off18=载荷。5B 帧 `00 00 00 05 2e` 为心跳；个别 83B 帧为明文 protobuf 信令。
  * 两层 AES-128-CBC（离线复现 OK，见 tools/verify_layers.py）：
      - PBKDF2-HMAC-SHA256(password=security_key, salt=device_id 32hex ASCII, iter=1,
        dkLen=32) → 固定 key[0:16]/iv[16:32]（一层会话包用）。
      - 一层会话包（48B，PKCS7 填充）解出 out[0:16]=二层 key、out[16:32]=二层 iv；
        每个二层媒体块前配一个一层会话包（逐块派生，非全局一次）。
      - 二层媒体块 CBC 解密后 **必须剥 PKCS7 填充**（见 8.13.13 根因）；视频分片
        明文以 `00 00 00 01` 起头，音频/其它块按 data_code 过滤。
  * 命令链（EchoTest / StartVideo / DevEucHb）Twofish-256/ECB 密钥派生与 pb 组包
    已闭环，自建连可完成 RelayInit→EchoTest→StartVideo→心跳→出 HEVC。

**8.13.8 命令链 Twofish 密钥运行时取证（本轮，SDK 旧云通道信令链）**：
  * hook `x61_F20`（建 twofish context）实测：命令密钥为 32hex ASCII 本身（32B），
    上下行成对复用，随会话/通道/命令批次轮换（一次抓取 75 个唯一值）。
  * 已排除的来源路径（离线对本会话全部密钥做枚举，均不命中）：
      - 不在下行 RPC 明文：v1_decrypt 解出的 RelayInit 响应只有 security_key 串、
        "0.1.2" 版本号与二进制会话参数（端口/时间戳/会话 u32），无 32hex 命令密钥；
      - 不由 user_id / secret_key / access_key / device_id / user_name / security_key /
        hwid / hwidn / sid 等本地材料做 MD5 / SHA1 / SHA256 / PBKDF2(iter=1,
        dkLen=16/32/48) / 双轮 MD5 派生（单值、两两拼接、大小写、b64 左段均试过）；
      - `enckey_v1_set` / `enckey_v2_set` 全局密钥槽在本会话未被写入。
  * 静态：`x71_F1`=内存 MD5→16B→32hex；`dana_rpcMethod_v1_decrypt` 全为
    AES-CBC+PBKDF2+HMAC，不含 Twofish；命令 Twofish 调用经混淆跳转表（LR=0xf7310，
    大函数 0xf72f8），ARM32 pc 相对/基址间接跳转，静态还原需继续反汇编该表。
  * 下行帧未命中 libc 的 read/recv/recvfrom/recvmsg/readv（SDK 自有 socket 封装），
    后续需 hook SDK 内部收帧/解密函数才能取到完整下行命令协商报文。

端到端链路已闭环（2026-12-25）：RelayInit → EchoTest → StartVideo → 心跳 →
两层 AES-CBC + PKCS7 剥离 + ts/seq 重组为完整 HEVC NAL；握手/解码失败抛 EucError，
**不伪造视频画面**。

**8.13.13 媒体链闭环（2026-12-25，在线 hook + 离线明文重组双重验证）**：
  * L1/L2 派生链在线复核无误：dk=PBKDF2-HMAC-SHA256(sk, device_id, iter=1, 32)，
    L1 key=dk[:16]/iv=dk[16:32] 会话恒定；每个 48B 会话包一层 CBC(PKCS7) 解出
    L2 key=pt[:16]/iv=pt[16:32]，二层 CBC 解媒体块（760 对样本 L2key==L1pt0、
    L2iv==L1pt1 全量匹配）。
  * **关键修复（残差根因）**：二层媒体块 AES 后 SDK 做了 PKCS7 unpadding（静态伪代码
    0x66 分支 `dana_pkcs5unpadding`，在线 844 块全部带合法 PKCS7 尾填充，末字节 1..16）。
    此前误判「媒体块 raw CBC 无填充」而未剥填充，每片末尾混入 n 字节 0x01/0x02/…/0x10，
    破坏 HEVC 语法（slice 头/PPS 解析错位，解码器只剩 OSD 时间戳残差、大片深绿）。
    现已改为 `decrypt_media_block` unpad=True，unpad 失败兜底返回 raw。
  * 重组规则正确：同 ts 下 seq=1..tot 排序拼接，单片(tot=0)直出；续接片本就不带 NAL
    起始码，属正常压缩字节，不能用明文前 4B=00000001 判定单块成败。
  * 离线用 SDK 真实二层明文（hook 全量落盘）按 ts/seq 重组并剥填充后，ffmpeg 解码出
    1920×1080 红外黑白完整客厅沙发画面（仅个别缺片组丢帧）。
  * 静态定位：两层 AES 调用者 = sdk_device FUN_000e0894（运行时偏移 0xd0894，
    即 danavideo_decrypt_av_data）；0x66 分支两层 AES，会话包在 frame+0x18(48B)，
    媒体块在 frame+0x48，长度取自 frame+0x14。

**8.13.12 历史在线 hook 取证（旧云 SDK 通道，2026-12-25）**：
  * 关键澄清：AES 解密函数看到的是**传输级块**。续接块本就不带起始码、不是独立完整
    NAL，不能用「明文前 4B=00 00 00 01」判定单块解密成败。
  * Java/SDK 侧无拼包：RawDataProcessor→DistributeController（仅队列排序/丢帧）→
    DecoderHelper，解码器 consumeNalUnitsFromDirectBuffer 直接整块消费 AvData.data
 （AvData.size=完整帧大小）。多传输片 → 完整 AvData.data 的重组完全发生在 native so
  收帧层，当前已反编译的 ghidra_out_recv 未覆盖该原始 TCP 重组缓冲。
  * 当前 Python 复刻卡点：把每个解密传输片当作独立 NAL 落盘，seq>1 续接字节被误当新
    NAL 头解析；重组规则已在 `AvReassembler` 落地（同 ts 按 seq 拼接、单片直出）。
  * 算法链经在线配对逐字节复现（hook `libdana_aes_cbc_decrypt` 取 L1/L2 密文+key+iv，
    离线 dk 派生复算 L1pt/L2 明文与 SDK leave 输出一致）；L1 key/iv 会话恒定，
    L2 key/iv 逐片轮换，L2 iv == L1pt[16:32]，派生无误。
  * 2026-12-25 在线 AvData 回调取证：`_ZN13OnSdkCallback19onMediaDataRecievedEPKc...`
    可按名 hook（thiscall，AvData 在 r3）。实测续接片 tot=2/seq=2、size=1551、data 头
    `00000001 02 01 d0 01 69 7f 48...`（合法 NAL）。注意 size(1551) 远大于单片密文
    1040B，疑似回调前 native 已按 ts/seq 重组整帧；该回调在当前预览下调用稀疏（媒体主路径
    走未加载的 libDanaleEucVideo.so，sdk_device 这条仅偶发旁路），后续需在 EUC so 内 hook
    直喂解码器的回调拿连续片。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import socket
import struct
import time
from dataclasses import dataclass, field

try:  # HA 内置 cryptography；AES-CBC 仅在后续 RPC 解密时使用
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding as _pkcs7

    _CRYPTO_OK = True
except ImportError:  # pragma: no cover - 纯标准库环境降级
    _CRYPTO_OK = False

try:  # 纯标准库 Twofish-256（命令信令链 ECB），无第三方依赖
    try:
        from .twofish import ecb_encrypt as _tf_ecb_encrypt, ecb_decrypt as _tf_ecb_decrypt
    except ImportError:
        from twofish import ecb_encrypt as _tf_ecb_encrypt, ecb_decrypt as _tf_ecb_decrypt

    _TF_OK = True
except ImportError:  # pragma: no cover
    _TF_OK = False


class EucError(Exception):
    """EUC 隧道基础异常。"""


class EucAuthError(EucError):
    """鉴权/握手失败（被 relay RST、响应缺 security_key 等）。"""


class EucStreamNotReady(EucError):
    """媒体链未就绪：尚未取得 RelayInit 下发的 security_key，无法派生媒体密钥。"""


# -------------------------------------------------------------------------- pb 编码
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _tag(field: int, wire: int) -> bytes:
    return _varint((field << 3) | wire)


def encode_field(field: int, value: bytes | int | str) -> bytes:
    """编码单个 protobuf 字段：int→varint，str/bytes→length-delimited。"""
    if isinstance(value, int):
        return _tag(field, 0) + _varint(value)
    if isinstance(value, str):
        value = value.encode("utf-8")
    return _tag(field, 2) + _varint(len(value)) + value


def _read_varint(b: bytes, i: int) -> tuple[int, int]:
    res = shift = 0
    while True:
        x = b[i]
        i += 1
        res |= (x & 0x7F) << shift
        if not (x & 0x80):
            return res, i
        shift += 7


def decode_fields(b: bytes) -> dict[int, list[bytes | int]]:
    """极简 pb 解析：field -> [varint(int) | length-delimited(bytes)]。"""
    out: dict[int, list[bytes | int]] = {}
    i = 0
    while i < len(b):
        tag, i = _read_varint(b, i)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v, i = _read_varint(b, i)
            out.setdefault(fn, []).append(v)
        elif wt == 2:
            ln, i = _read_varint(b, i)
            out.setdefault(fn, []).append(b[i:i + ln])
            i += ln
        else:
            break
    return out


# -------------------------------------------------------------------------- 帧封装
def pack_frame(body: bytes) -> bytes:
    """RPC 帧：4B 大端长度前缀（= body 长度 + 4）+ body。"""
    return struct.pack(">I", len(body) + 4) + body


def build_rpc(method: str, body: bytes, req_id: int, f5: int = 1,
              f13: int = 1, f25: int = 12) -> bytes:
    """组装一帧 RPC 消息。

    header 字段（实测真实命令帧）：f1=version(2)、f2="0.1.2"、f3=method、
    f5=方向(1请求/2响应)、f10=body、f11=请求 id、f13=1(命令)/0(RelayInit)、
    f25=加密标志(上行12/响应0)。pb tag 超 127 走 varint 两字节（field25 tag=0xC8 01）。
    """
    head = b"".join([
        encode_field(1, 2),
        encode_field(2, "0.1.2"),
        encode_field(3, method),
        encode_field(5, f5),
        encode_field(10, body),
        encode_field(11, req_id),
        encode_field(13, f13),
        encode_field(25, f25),
    ])
    return pack_frame(head)


# ------------------------------------------------------------------ RPC 密钥派生
def derive_rpc_keys(password: bytes, salt8: bytes) -> dict[str, bytes]:
    """PBKDF2-HMAC-SHA256（iter=1, dkLen=48），切分 AES key / IV / HMAC key。

    48B 切分：[0:16]=AES-128 key，[16:32]=IV，[32:48]=HMAC-SHA256 key。
    """
    dk = hashlib.pbkdf2_hmac("sha256", password, salt8, 1, 48)
    return {"key": dk[0:16], "iv": dk[16:32], "hmac_key": dk[32:48], "dk": dk}


def hmac_sha256(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def aes_cbc_decrypt(key: bytes, iv: bytes, ct: bytes, unpad: bool = True) -> bytes:
    """AES-128-CBC 解密；媒体块默认剥离 PKCS7 填充，unpad 失败时兜底返回 raw。"""
    if not _CRYPTO_OK:
        raise EucError("cryptography 不可用，无法做 AES-CBC 解密")
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    raw = dec.update(ct) + dec.finalize()
    if not unpad:
        return raw
    try:
        unpadder = _pkcs7.PKCS7(128).unpadder()
        return unpadder.update(raw) + unpadder.finalize()
    except ValueError:
        return raw


def derive_cmd_key(method: str, req_id: int) -> bytes:
    """命令信令链 Twofish-256 密钥：MD5_hex(method + str(req_id) + "DaNalEsZ")。

    32hex ASCII 本身即 32B Twofish-256 密钥；req_id 即外壳 pb f11（请求序号）。
    已在历史 pcap 三帧（EchoTest/StartVideo/GetAlarm）上决定性验证。
    """
    return hashlib.md5(f"{method}{req_id}DaNalEsZ".encode("ascii")).hexdigest().encode("ascii")


def encrypt_cmd(method: str, req_id: int, inner_pb: bytes) -> bytes:
    """用命令密钥对内层 pb 做 Twofish-256/ECB（PKCS7）加密，返回 f10 密文。"""
    if not _TF_OK:
        raise EucError("纯 Python Twofish 不可用，无法加密命令信令")
    return _tf_ecb_encrypt(derive_cmd_key(method, req_id), inner_pb)


def decrypt_cmd(method: str, req_id: int, f10: bytes) -> bytes:
    """命令链 ECB 解密 f10 → 内层 pb（去 PKCS7）。"""
    if not _TF_OK:
        raise EucError("纯 Python Twofish 不可用，无法解密命令信令")
    return _tf_ecb_decrypt(derive_cmd_key(method, req_id), f10)


def derive_media_keys(security_key: bytes, device_id: str) -> dict[str, bytes]:
    """SDK 媒体链 PBKDF2（iter=1, dkLen=32）：固定一层 key/iv。

    salt=device_id 的 32 个 hex ASCII 字符；dk[0:16]=一层 key，dk[16:32]=一层 IV。
    """
    dk = hashlib.pbkdf2_hmac("sha256", security_key, device_id.encode("ascii"), 1, 32)
    return {"key": dk[0:16], "iv": dk[16:32], "dk": dk}


def decrypt_session_packet(l1_key: bytes, l1_iv: bytes, ct: bytes) -> dict[str, bytes]:
    """一层会话包（48B，PKCS7）→ 二层 key/iv。返回 l2_key/l2_iv/pt。"""
    pt = aes_cbc_decrypt(l1_key, l1_iv, ct, unpad=True)
    return {"l2_key": pt[0:16], "l2_iv": pt[16:32], "pt": pt}


def decrypt_media_block(l2_key: bytes, l2_iv: bytes, ct: bytes) -> bytes:
    """二层媒体块 CBC 解密并剥离 PKCS7 填充，得到 HEVC 分片/音频块明文。

    在线 hook 取证（844 块全部带合法 PKCS7 尾填充，末字节 1..16）：SDK 在二层
    AES 后做了 PKCS5 unpadding；若保留填充字节会污染每片末尾、破坏 HEVC 语法
    （slice 头/PPS 解析错位，只剩 OSD 时间戳残差）。
    """
    return aes_cbc_decrypt(l2_key, l2_iv, ct, unpad=True)


class AvReassembler:
    """按时间戳把同一帧的多个传输片拼回完整 HEVC NAL。

    线帧分片语义（离线帧头 + 在线 hook 双证）：
      * ``totseq <= 1``：单片即完整 NAL，直接吐出；
      * ``totseq > 1``：同一 ``ts`` 下 ``seq=1..totseq`` 的片按序拼接成完整 NAL；
      * 凑齐一整组后才产出，缺片丢弃该组（避免把残差当新 NAL 喂解码器）。

    非视频块（data_code != 4）直接丢弃；音频/其它通道后续按需扩展。
    """

    def __init__(self, max_gap: int = 64) -> None:
        self._pending: dict[int, list[AvFrame]] = {}
        self._max_gap = max_gap

    def push(self, fr: AvFrame) -> tuple[bytes | None, AvFrame | None]:
        """推入一帧已解密分片；返回拼好的完整 NAL 与代表帧（含 key_frame/ts）。

        未凑齐返回 ``(None, None)``。
        """
        if fr.data_code != 4 or not fr.cipher:
            return None, None
        if fr.totseq <= 1:
            return fr.cipher, fr
        group = self._pending.setdefault(fr.ts, [])
        group.append(fr)
        if len(group) < fr.totseq:
            return None, None
        group.sort(key=lambda x: x.seq)
        nal = b"".join(x.cipher for x in group)
        rep = group[0]
        del self._pending[fr.ts]
        # 兜底清理：积压过多时丢弃最旧未凑齐组，防止内存泄漏
        if len(self._pending) > self._max_gap:
            oldest = next(iter(self._pending))
            del self._pending[oldest]
        return nal, rep



# ------------------------------------------------------------------------- 媒体帧
@dataclass
class AvFrame:
    """媒体帧（SDK 旧云通道线格式，实测 data_code=4=H265；帧头见模块 docstring 8.13.4）。"""

    total_len: int
    data_type: int
    data_code: int
    ch_no: int
    key_frame: int
    ts: int
    totseq: int
    seq: int
    flag: int
    cipher_len: int
    cipher: bytes = b""
    sess: bytes = b""
    tail: bytes = b""
    raw_head: bytes = b""

    @property
    def is_video(self) -> bool:
        """视频分片：data_code=4(H265) 且密文/明文以 NAL 起始码起头。"""
        return self.data_code == 4 and self.cipher[:4] == b"\x00\x00\x00\x01"


DATA_CODE_NAME = {1: "H264", 2: "MPEG", 3: "MJPEG", 4: "H265",
                  5: "H265_HISI", 200: "JPG"}
DATA_TYPE_NAME = {1: "AUDIO", 2: "VIDEO", 3: "PIC", 4: "EXTEND", 5: "DANA"}

# 媒体帧内联会话包长度（48B，AES-CBC 解出本帧 L2 key/iv；其后为媒体块密文）。
SESSION_PACKET_LEN = 48


def parse_av_frame(d: bytes) -> AvFrame | None:
    """解析一帧 SDK 旧云通道媒体帧；非媒体帧（心跳/信令）返回 None。"""
    if len(d) < 18 or d[0] != 0x40:
        return None
    if d[2:4] == b"\x00\x05":  # 5B 心跳
        return None
    total = struct.unpack(">H", d[2:4])[0]
    dt, dc, ch, kf = d[4], d[5], d[6], d[7]
    ts = struct.unpack("<I", d[8:12])[0]
    totseq, seq = struct.unpack("<HH", d[12:16])
    flag = struct.unpack("<H", d[16:18])[0]
    ct_len = struct.unpack("<I", d[20:24])[0] if len(d) >= 24 else 0
    payload = d[24:]
    sess = payload[:SESSION_PACKET_LEN]
    blk = payload[SESSION_PACKET_LEN:SESSION_PACKET_LEN + ct_len]
    return AvFrame(
        total_len=total, data_type=dt, data_code=dc, ch_no=ch, key_frame=kf,
        ts=ts, totseq=totseq, seq=seq, flag=flag, cipher_len=ct_len,
        cipher=blk, sess=sess, tail=payload[SESSION_PACKET_LEN + ct_len:],
        raw_head=d[:24],
    )


# ------------------------------------------------------------------------- 会话
@dataclass
class RpcMessage:
    method: str = ""
    req_id: int = 0
    rpc_type: int = 0
    code: int = 0
    result: int = 0
    body: bytes = b""
    raw: bytes = b""
    fields: dict[int, list[bytes | int]] = field(default_factory=dict)


# 实测可用 relay 候选（仅可配默认，不在代码内伪造其它地址）。
DEFAULT_RELAY_HOST = "120.226.41.81"
DEFAULT_RELAY_PORT = 8434
RELAY_FALLBACK = ("120.226.41.109", 8434)


class EucTunnel:
    """EUC relay 隧道客户端（阻塞调用，请在 HA executor 中执行）。

    Parameters
    ----------
    user_id / access_token / device_id : 登录态与设备标识（RelayInit 请求用）
    session_sk : 会话 RPC 密钥（encryptflag 6 派生 password；未取得前为 b""）
    security_key : RelayInit 响应下发的会话密钥（encryptflag 0x29 派生 password）
    twofish_key : AV 媒体 Twofish-256 原始密钥（32B，注入点，未取得）
    relay : (host, port)
    """

    def __init__(self, user_id: str, access_token: str, device_id: str,
                 session_sk: bytes = b"", security_key: bytes = b"",
                 twofish_key: bytes = b"", user_name: str = "",
                 relay: tuple[str, int] = (DEFAULT_RELAY_HOST, DEFAULT_RELAY_PORT),
                 timeout: float = 10.0) -> None:
        self.user_id = user_id
        self.access_token = access_token
        self.device_id = device_id
        self.user_name = user_name
        self.session_sk = session_sk
        self.security_key = security_key
        self.twofish_key = twofish_key
        self.relay = relay
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self._buf = b""
        self._req_id = 60330
        # SDK 媒体链一层固定 key/iv（security_key 就绪后派生）；二层 key/iv 逐块轮换。
        self._media: dict[str, bytes] = {}
        self._l2_key = b""
        self._l2_iv = b""
        if security_key:
            self._media = derive_media_keys(security_key, device_id)

    # ------------------------------------------------------------ 连接管理
    def connect(self) -> None:
        self.sock = socket.create_connection(self.relay, timeout=self.timeout)
        self.sock.settimeout(self.timeout)

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None

    def __enter__(self) -> "EucTunnel":
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------ 组包
    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def build_relayinit_body(self) -> bytes:
        """RelayInit 请求 f10 body（实测字节级对齐，见模块 docstring）。"""
        return b"".join([
            encode_field(1, 5),
            encode_field(4, self.user_id),
            encode_field(5, self.access_token),
            encode_field(8, self.device_id),
            encode_field(22, b"\x29" + b"\x00" * 31),
        ])

    def send_rpc(self, method: str, body: bytes, f5: int = 1,
                 f13: int = 0, f25: int = 12) -> int:
        if not self.sock:
            raise EucError("not connected")
        rid = self._next_id()
        self.sock.sendall(build_rpc(method, body, rid, f5=f5, f13=f13, f25=f25))
        return rid

    def _send_cmd(self, method: str, inner_pb: bytes, f13: int = 1) -> int:
        """命令信令链：先取 req_id，派生命令 Twofish 密钥，加密内层 pb 后组外壳帧。"""
        if not self.sock:
            raise EucError("not connected")
        rid = self._next_id()
        f10 = encrypt_cmd(method, rid, inner_pb)
        self.sock.sendall(build_rpc(method, f10, rid, f5=1, f13=f13, f25=12))
        return rid

    # ------------------------------------------------------------ 收帧
    def _recv_exact(self, n: int) -> bytes:
        if not self.sock:
            raise EucError("not connected")
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EucError("relay closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv_frame(self) -> RpcMessage:
        header = self._recv_exact(4)
        total = struct.unpack(">I", header)[0]
        body = self._recv_exact(total - 4) if total > 4 else b""
        msg = RpcMessage(raw=body)
        msg.fields = decode_fields(body)

        def gv(fn: int):
            v = msg.fields.get(fn)
            return v[0] if v else None

        msg.method = gv(3) if isinstance(gv(3), str) else (gv(3) or b"")
        if isinstance(msg.method, bytes):
            msg.method = msg.method.decode("utf-8", "replace")
        msg.req_id = gv(11) or 0
        msg.rpc_type = gv(5) or 0
        msg.result = gv(7) or 0
        msg.code = gv(13) or 0
        f10 = gv(10)
        msg.body = f10 if isinstance(f10, bytes) else b""
        return msg

    # ------------------------------------------------------------ 握手（已闭环）
    def relayinit(self) -> bytes:
        """发送 RelayInit，解析响应并保存 security_key。

        成功返回 security_key；失败抛 EucAuthError。
        """
        body = self.build_relayinit_body()
        self.send_rpc("RelayInit", body, f13=0)
        rsp = self.recv_frame()
        if rsp.rpc_type != 2:
            raise EucAuthError(f"RelayInit 响应方向异常：f5={rsp.rpc_type}")
        if rsp.result != 0:
            raise EucAuthError(f"RelayInit 被 relay 拒绝：f7={rsp.result}（鉴权/会话态无效，未下发 security_key）")
        inner = decode_fields(rsp.body)
        f1 = inner.get(1)
        if not f1 or not isinstance(f1[0], bytes):
            raise EucAuthError("RelayInit 响应缺少 security_key（f10.pb.f1）")
        self.security_key = f1[0][:0x30]
        self._media = derive_media_keys(self.security_key, self.device_id)
        return self.security_key

    # --------------------------------------------- 后续取流（命令链已部分闭环）
    # ClientType 枚举：PHONE_ANDROID=1 / PHONE_IOS=2 / PHONE_WP=3 / PAD_ANDROID=4 …
    CLIENT_PHONE_ANDROID = 1
    # 清晰度（video_quality 实测）：0x2d=45 流畅，0x3c=60 高清。
    QUALITY_SMOOTH = 0x2D
    QUALITY_HD = 0x3C

    def echotest(self, challenge_a: int | None = None,
                 challenge_b: int | None = None) -> RpcMessage:
        """EchoTest 心跳握手（序列第 2 步）。

        命令密钥已闭环：MD5(method+req_id+"DaNalEsZ")，Twofish-256-CBC 零 IV。
        内层 pb（模拟器实时抓包对齐）：f1=device_id(32B)、f16=user_id(32B)，
        f12=100、f13=0、f14=100、f15=6 恒定；f10/f11 为两个本地 u32 nonce。
        实测服务端 EchoTest 响应仅回显 "EchoTest" 字符串，不回显这两个数，
        也未见其参与命令/媒体密钥派生，故缺省用本地随机 u32 填充。
        建连后 relay 会先推一条 f5=1 的 EchoTest 探测帧，这里先读出丢弃再回应。
        """
        # 读出 relay 先推的 EchoTest 探测帧（若有）；阻塞到首帧到来。
        try:
            probe = self.recv_frame()
            if not (probe.method == "EchoTest" and probe.rpc_type == 1):
                # 非预期帧：按响应缓存回滚，交给后续 start_video 配对。
                self._buf = probe.raw + self._buf
        except EucError:
            pass

        if challenge_a is None:
            challenge_a = int.from_bytes(os.urandom(4), "little") & 0x7FFFFFFF
        if challenge_b is None:
            challenge_b = int.from_bytes(os.urandom(4), "little") & 0x7FFFFFFF
        inner = b"".join([
            encode_field(1, self.device_id),
            encode_field(10, challenge_a),
            encode_field(11, challenge_b),
            encode_field(12, 100),
            encode_field(13, 0),
            encode_field(14, 100),
            encode_field(15, 6),
            encode_field(16, self.user_id),
        ])
        rid = self._send_cmd("EchoTest", inner)
        rsp = self.recv_frame()
        if rsp.result != 0:
            raise EucError(f"EchoTest 被拒绝：f7={rsp.result}（req_id={rid}）")
        return rsp

    def start_video(self, ch_no: int = 0, client_type: int = CLIENT_PHONE_ANDROID,
                    video_quality: int = QUALITY_HD, vstrm: int = 0) -> RpcMessage:
        """StartVideo 请求（序列第 3 步）。

        内层明文 pb（16B，尾 PKCS7 0x08×8）：
          f1=ch_no、f2=client_type、f4=video_quality、f6=vstrm；
        经命令密钥 Twofish-256-CBC 加密为 f10，外壳复用 build_rpc。
        """
        inner = b"".join([
            encode_field(1, ch_no),
            encode_field(2, client_type),
            encode_field(4, video_quality),
            encode_field(6, vstrm),
        ])
        rid = self._send_cmd("StartVideo", inner)
        rsp = self.recv_frame()
        if rsp.result != 0:
            raise EucError(f"StartVideo 被拒绝：f7={rsp.result}（req_id={rid}）")
        return rsp

    def euc_heartbeat(self) -> None:
        """DevEucHb 保活心跳（流期间约每 2s 上行一次，否则 relay 约 6s 后断连）。

        内层 pb（历史报文离线解出）：f1=本地毫秒时间戳(u32)、f2=2、
        f3=user_name 原文 bytes、f4=-1、f5=102、f22=1；外壳复用命令链 Twofish。
        实测心跳为 **fire-and-forget**：服务端不回独立响应帧，本方法只上行、
        不阻塞 recv_frame 等应答（等不存在的响应会导致连接被 relay 关闭）。
        """
        ts = int(time.time() * 1000) & 0xFFFFFFFF
        name_bytes = self.user_name.encode("utf-8") if self.user_name else b""
        inner = b"".join([
            encode_field(1, ts),
            encode_field(2, 2),
            encode_field(3, name_bytes),
            encode_field(4, (1 << 64) - 1),
            encode_field(5, 102),
            encode_field(22, 1),
        ])
        self._send_cmd("DevEucHb", inner)

    def recv_av_frame(self) -> bytes:
        """按媒体帧前缀收一帧：`40 00` + 大端 u16 总长；返回整帧原始字节。"""
        head = self._recv_exact(4)
        if head[0] != 0x40:
            # 非媒体帧（RPC 信令），按 4B 大端长度吞掉
            total = struct.unpack(">I", head)[0]
            return self._recv_exact(max(total - 4, 0))
        total = struct.unpack(">H", head[2:4])[0]
        return head + self._recv_exact(max(total - 4, 0))

    def iter_av_frames(self):
        """媒体帧接收循环：解析 → 一层会话包轮换 L2 key/iv → 二层解密 → 产出 AvFrame。

        产出的 `AvFrame.cipher` 已为二层明文（视频分片以 `00 00 00 01` 起头，
        可直接拼接为 HEVC 裸流；音频/其它块 `is_video` 为 False，按类型过滤）。
        端到端建连仍依赖 EchoTest/StartVideo 握手闭环；在此之前进入本循环前会抛
        `EucStreamNotReady`。
        """
        if not self._media:
            raise EucStreamNotReady("未取得 security_key，无法派生媒体密钥")
        l1_key = self._media["key"]
        l1_iv = self._media["iv"]
        while True:
            raw = self.recv_av_frame()
            fr = parse_av_frame(raw)
            if fr is None:
                continue
            # 每个媒体帧内联 48B 会话包，先用一层 key/iv 解出本帧二层 L2 key/iv；
            # 实测（SDK hook）每个会话包派生一个独立 L2 供紧随的媒体块使用，逐片轮换。
            if len(fr.sess) == SESSION_PACKET_LEN:
                sess = decrypt_session_packet(l1_key, l1_iv, fr.sess)
                self._l2_key, self._l2_iv = sess["l2_key"], sess["l2_iv"]
            # 二层媒体块：用当前 L2 key/iv 解密。
            if self._l2_key and fr.cipher:
                fr.cipher = decrypt_media_block(self._l2_key, self._l2_iv, fr.cipher)
            yield fr

    def iter_nals(self, meta: bool = False):
        """在 iter_av_frames 之上做传输片重组，产出完整 HEVC NAL 字节。

        重组规则见 `AvReassembler`：同 ts 的多分片按 seq 排序拼接，单片直出；
        二层块已剥离 PKCS7 填充。媒体链经在线 hook + 离线明文重组双重验证可出
        1920×1080 HEVC 画面。

        ``meta=True`` 时产出 ``(nal, key_frame, ts)`` 三元组，供上层按源帧时间戳
        做抖动缓冲/限速（对照 App DistributeController 的出队调度）；默认仍只
        产出 NAL 字节，向后兼容。
        """
        reasm = AvReassembler()
        for fr in self.iter_av_frames():
            nal, rep = reasm.push(fr)
            if nal is None:
                continue
            if meta:
                yield nal, (rep.key_frame if rep else 0), (rep.ts if rep else 0)
            else:
                yield nal
