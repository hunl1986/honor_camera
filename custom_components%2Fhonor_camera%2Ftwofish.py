# -*- coding: utf-8 -*-
"""纯 Python Twofish-256（ECB / CBC 块加解密 + PKCS7），无第三方依赖。
移植自标准 JS 实现（P0/P1/MDS/f32/fe32/密钥调度）。命令信令链使用 ECB 模式。
"""
import struct

MASK = 0xFFFFFFFF

P0 = [
    0xA9, 0x67, 0xB3, 0xE8, 0x04, 0xFD, 0xA3, 0x76, 0x9A, 0x92, 0x80, 0x78,
    0xE4, 0xDD, 0xD1, 0x38, 0x0D, 0xC6, 0x35, 0x98, 0x18, 0xF7, 0xEC, 0x6C,
    0x43, 0x75, 0x37, 0x26, 0xFA, 0x13, 0x94, 0x48, 0xF2, 0xD0, 0x8B, 0x30,
    0x84, 0x54, 0xDF, 0x23, 0x19, 0x5B, 0x3D, 0x59, 0xF3, 0xAE, 0xA2, 0x82,
    0x63, 0x01, 0x83, 0x2E, 0xD9, 0x51, 0x9B, 0x7C, 0xA6, 0xEB, 0xA5, 0xBE,
    0x16, 0x0C, 0xE3, 0x61, 0xC0, 0x8C, 0x3A, 0xF5, 0x73, 0x2C, 0x25, 0x0B,
    0xBB, 0x4E, 0x89, 0x6B, 0x53, 0x6A, 0xB4, 0xF1, 0xE1, 0xE6, 0xBD, 0x45,
    0xE2, 0xF4, 0xB6, 0x66, 0xCC, 0x95, 0x03, 0x56, 0xD4, 0x1C, 0x1E, 0xD7,
    0xFB, 0xC3, 0x8E, 0xB5, 0xE9, 0xCF, 0xBF, 0xBA, 0xEA, 0x77, 0x39, 0xAF,
    0x33, 0xC9, 0x62, 0x71, 0x81, 0x79, 0x09, 0xAD, 0x24, 0xCD, 0xF9, 0xD8,
    0xE5, 0xC5, 0xB9, 0x4D, 0x44, 0x08, 0x86, 0xE7, 0xA1, 0x1D, 0xAA, 0xED,
    0x06, 0x70, 0xB2, 0xD2, 0x41, 0x7B, 0xA0, 0x11, 0x31, 0xC2, 0x27, 0x90,
    0x20, 0xF6, 0x60, 0xFF, 0x96, 0x5C, 0xB1, 0xAB, 0x9E, 0x9C, 0x52, 0x1B,
    0x5F, 0x93, 0x0A, 0xEF, 0x91, 0x85, 0x49, 0xEE, 0x2D, 0x4F, 0x8F, 0x3B,
    0x47, 0x87, 0x6D, 0x46, 0xD6, 0x3E, 0x69, 0x64, 0x2A, 0xCE, 0xCB, 0x2F,
    0xFC, 0x97, 0x05, 0x7A, 0xAC, 0x7F, 0xD5, 0x1A, 0x4B, 0x0E, 0xA7, 0x5A,
    0x28, 0x14, 0x3F, 0x29, 0x88, 0x3C, 0x4C, 0x02, 0xB8, 0xDA, 0xB0, 0x17,
    0x55, 0x1F, 0x8A, 0x7D, 0x57, 0xC7, 0x8D, 0x74, 0xB7, 0xC4, 0x9F, 0x72,
    0x7E, 0x15, 0x22, 0x12, 0x58, 0x07, 0x99, 0x34, 0x6E, 0x50, 0xDE, 0x68,
    0x65, 0xBC, 0xDB, 0xF8, 0xC8, 0xA8, 0x2B, 0x40, 0xDC, 0xFE, 0x32, 0xA4,
    0xCA, 0x10, 0x21, 0xF0, 0xD3, 0x5D, 0x0F, 0x00, 0x6F, 0x9D, 0x36, 0x42,
    0x4A, 0x5E, 0xC1, 0xE0,
]
P1 = [
    0x75, 0xF3, 0xC6, 0xF4, 0xDB, 0x7B, 0xFB, 0xC8, 0x4A, 0xD3, 0xE6, 0x6B,
    0x45, 0x7D, 0xE8, 0x4B, 0xD6, 0x32, 0xD8, 0xFD, 0x37, 0x71, 0xF1, 0xE1,
    0x30, 0x0F, 0xF8, 0x1B, 0x87, 0xFA, 0x06, 0x3F, 0x5E, 0xBA, 0xAE, 0x5B,
    0x8A, 0x00, 0xBC, 0x9D, 0x6D, 0xC1, 0xB1, 0x0E, 0x80, 0x5D, 0xD2, 0xD5,
    0xA0, 0x84, 0x07, 0x14, 0xB5, 0x90, 0x2C, 0xA3, 0xB2, 0x73, 0x4C, 0x54,
    0x92, 0x74, 0x36, 0x51, 0x38, 0xB0, 0xBD, 0x5A, 0xFC, 0x60, 0x62, 0x96,
    0x6C, 0x42, 0xF7, 0x10, 0x7C, 0x28, 0x27, 0x8C, 0x13, 0x95, 0x9C, 0xC7,
    0x24, 0x46, 0x3B, 0x70, 0xCA, 0xE3, 0x85, 0xCB, 0x11, 0xD0, 0x93, 0xB8,
    0xA6, 0x83, 0x20, 0xFF, 0x9F, 0x77, 0xC3, 0xCC, 0x03, 0x6F, 0x08, 0xBF,
    0x40, 0xE7, 0x2B, 0xE2, 0x79, 0x0C, 0xAA, 0x82, 0x41, 0x3A, 0xEA, 0xB9,
    0xE4, 0x9A, 0xA4, 0x97, 0x7E, 0xDA, 0x7A, 0x17, 0x66, 0x94, 0xA1, 0x1D,
    0x3D, 0xF0, 0xDE, 0xB3, 0x0B, 0x72, 0xA7, 0x1C, 0xEF, 0xD1, 0x53, 0x3E,
    0x8F, 0x33, 0x26, 0x5F, 0xEC, 0x76, 0x2A, 0x49, 0x81, 0x88, 0xEE, 0x21,
    0xC4, 0x1A, 0xEB, 0xD9, 0xC5, 0x39, 0x99, 0xCD, 0xAD, 0x31, 0x8B, 0x01,
    0x18, 0x23, 0xDD, 0x1F, 0x4E, 0x2D, 0xF9, 0x48, 0x4F, 0xF2, 0x65, 0x8E,
    0x78, 0x5C, 0x58, 0x19, 0x8D, 0xE5, 0x98, 0x57, 0x67, 0x7F, 0x05, 0x64,
    0xAF, 0x63, 0xB6, 0xFE, 0xF5, 0xB7, 0x3C, 0xA5, 0xCE, 0xE9, 0x68, 0x44,
    0xE0, 0x4D, 0x43, 0x69, 0x29, 0x2E, 0xAC, 0x15, 0x59, 0xA8, 0x0A, 0x9E,
    0x6E, 0x47, 0xDF, 0x34, 0x35, 0x6A, 0xCF, 0xDC, 0x22, 0xC9, 0xC0, 0x9B,
    0x89, 0xD4, 0xED, 0xAB, 0x12, 0xA2, 0x0D, 0x52, 0xBB, 0x02, 0x2F, 0xA9,
    0xD7, 0x61, 0x1E, 0xB4, 0x50, 0x04, 0xF6, 0xC2, 0x16, 0x25, 0x86, 0x56,
    0x55, 0x09, 0xBE, 0x91,
]
P = [P0, P1]

ROUNDS = 16
SK_STEP = 0x02020202
SK_BUMP = 0x01010101
SK_ROTL = 9
INPUT_WHITEN = 0
OUTPUT_WHITEN = 4
ROUND_SUBKEYS = 8
RS_GF_FDBK = 0x14D


def _rotl(x, n):
    return ((x << n) | (x >> (32 - n))) & MASK


def _lfsr1(x):
    return x >> 1 ^ ((0xB4) if (x & 0x01) else 0)


def _lfsr2(x):
    return x >> 2 ^ ((0xB4) if (x & 0x02) else 0) ^ ((0x5A) if (x & 0x01) else 0)


def _mxX(x):
    return x ^ _lfsr2(x)


def _mxY(x):
    return x ^ _lfsr1(x) ^ _lfsr2(x)


# MDS 表（槽位：P_00=1, P_10=0, P_20=1, P_30=0）
MDS = [[], [], [], []]
for i in range(256):
    j = P[0][i] & 0xFF
    m1a, mXa, mYa = j, _mxX(j) & 0xFF, _mxY(j) & 0xFF
    j = P[1][i] & 0xFF
    m1b, mXb, mYb = j, _mxX(j) & 0xFF, _mxY(j) & 0xFF
    MDS[0].append((m1b | mXb << 8 | mYb << 16 | mYb << 24) & MASK)
    MDS[1].append((mYa | mYa << 8 | mXa << 16 | m1a << 24) & MASK)
    MDS[2].append((mXb | mYb << 8 | m1b << 16 | mYb << 24) & MASK)
    MDS[3].append((mXa | m1a << 8 | mYa << 16 | mXa << 24) & MASK)


def _rsRem(x):
    b = (x >> 24) & 0xFF
    g2 = (b << 1 ^ (RS_GF_FDBK if (b & 0x80) else 0)) & 0xFF
    g3 = b >> 1 ^ ((RS_GF_FDBK >> 1) if (b & 0x01) else 0) ^ g2
    return (x << 8 ^ g3 << 24 ^ g2 << 16 ^ g3 << 8 ^ b) & MASK


def _rsMDSEncode(k0, k1):
    for _ in range(4):
        k1 = _rsRem(k1)
    k1 ^= k0
    for _ in range(4):
        k1 = _rsRem(k1)
    return k1


def _f32(k64cnt, x, k32):
    k0 = k32[0] if k32 else 0
    k1 = k32[1] if len(k32) > 1 else 0
    k2 = k32[2] if len(k32) > 2 else 0
    k3 = k32[3] if len(k32) > 3 else 0
    lB0 = x & 0xFF
    lB1 = (x >> 8) & 0xFF
    lB2 = (x >> 16) & 0xFF
    lB3 = (x >> 24) & 0xFF
    r = k64cnt & 3
    if r == 1:
        # P_01=0, P_11=0, P_21=1, P_31=1
        return (MDS[0][P[0][lB0] & 0xFF ^ (k0 & 0xFF)]
                ^ MDS[1][P[0][lB1] & 0xFF ^ ((k0 >> 8) & 0xFF)]
                ^ MDS[2][P[1][lB2] & 0xFF ^ ((k0 >> 16) & 0xFF)]
                ^ MDS[3][P[1][lB3] & 0xFF ^ ((k0 >> 24) & 0xFF)]) & MASK
    if r == 0:
        lB0 = P[1][lB0] & 0xFF ^ (k3 & 0xFF)
        lB1 = P[0][lB1] & 0xFF ^ ((k3 >> 8) & 0xFF)
        lB2 = P[0][lB2] & 0xFF ^ ((k3 >> 16) & 0xFF)
        lB3 = P[1][lB3] & 0xFF ^ ((k3 >> 24) & 0xFF)
    if r == 0 or r == 3:
        lB0 = P[1][lB0] & 0xFF ^ (k2 & 0xFF)
        lB1 = P[1][lB1] & 0xFF ^ ((k2 >> 8) & 0xFF)
        lB2 = P[0][lB2] & 0xFF ^ ((k2 >> 16) & 0xFF)
        lB3 = P[0][lB3] & 0xFF ^ ((k2 >> 24) & 0xFF)
    # 内层 P_02=0, P_12=1, P_22=0, P_32=1；外层 P_01=0, P_11=0, P_21=1, P_31=1
    return (MDS[0][P[0][P[0][lB0] & 0xFF ^ (k1 & 0xFF)] & 0xFF ^ (k0 & 0xFF)]
            ^ MDS[1][P[0][P[1][lB1] & 0xFF ^ ((k1 >> 8) & 0xFF)] & 0xFF ^ ((k0 >> 8) & 0xFF)]
            ^ MDS[2][P[1][P[0][lB2] & 0xFF ^ ((k1 >> 16) & 0xFF)] & 0xFF ^ ((k0 >> 16) & 0xFF)]
            ^ MDS[3][P[1][P[1][lB3] & 0xFF ^ ((k1 >> 24) & 0xFF)] & 0xFF ^ ((k0 >> 24) & 0xFF)]) & MASK


def _fe32(sbox, x, R):
    def cb(idx):
        return (x >> (8 * ((idx + R) & 3))) & 0xFF
    return (sbox[2 * cb(0)] ^ sbox[2 * cb(1) + 1]
            ^ sbox[0x200 + 2 * cb(2)] ^ sbox[0x200 + 2 * cb(3) + 1]) & MASK


class Twofish:
    def __init__(self, key: bytes):
        key = bytes(key)
        k64cnt = len(key) // 8
        k32e, k32o, sboxkey = [], [], [0, 0, 0, 0]
        off = 0
        for i in range(4):
            if off + 3 >= len(key):
                break
            k32e.append(key[off] | key[off+1] << 8 | key[off+2] << 16 | key[off+3] << 24)
            off += 4
            k32o.append(key[off] | key[off+1] << 8 | key[off+2] << 16 | key[off+3] << 24)
            off += 4
            sboxkey[3 - i] = _rsMDSEncode(k32e[i], k32o[i])
        subkeycnt = ROUND_SUBKEYS + 2 * ROUNDS
        self.subkeys = []
        for i in range(subkeycnt // 2):
            q = i * SK_STEP
            A = _f32(k64cnt, q, k32e)
            B = _f32(k64cnt, q + SK_BUMP, k32o)
            B = ((B << 8) | (B >> 24)) & MASK
            A = (A + B) & MASK
            self.subkeys.append(A)
            A = (A + B) & MASK
            self.subkeys.append(_rotl(A, SK_ROTL))
        # S 盒
        k0, k1, k2, k3 = (sboxkey + [0, 0, 0, 0])[:4]
        sbox01: list[int] = []
        sbox23: list[int] = []
        for i in range(256):
            lB0 = lB1 = lB2 = lB3 = i
            r = k64cnt & 3
            if r == 1:
                sbox01 += [MDS[0][P[0][lB0] & 0xFF ^ (k0 & 0xFF)],
                           MDS[1][P[0][lB1] & 0xFF ^ ((k0 >> 8) & 0xFF)]]
                sbox23 += [MDS[2][P[1][lB2] & 0xFF ^ ((k0 >> 16) & 0xFF)],
                           MDS[3][P[1][lB3] & 0xFF ^ ((k0 >> 24) & 0xFF)]]
            else:
                if r == 0:
                    lB0 = P[1][lB0] & 0xFF ^ (k3 & 0xFF)
                    lB1 = P[0][lB1] & 0xFF ^ ((k3 >> 8) & 0xFF)
                    lB2 = P[0][lB2] & 0xFF ^ ((k3 >> 16) & 0xFF)
                    lB3 = P[1][lB3] & 0xFF ^ ((k3 >> 24) & 0xFF)
                if r == 0 or r == 3:
                    lB0 = P[1][lB0] & 0xFF ^ (k2 & 0xFF)
                    lB1 = P[1][lB1] & 0xFF ^ ((k2 >> 8) & 0xFF)
                    lB2 = P[0][lB2] & 0xFF ^ ((k2 >> 16) & 0xFF)
                    lB3 = P[0][lB3] & 0xFF ^ ((k2 >> 24) & 0xFF)
                sbox01 += [MDS[0][P[0][P[0][lB0] & 0xFF ^ (k1 & 0xFF)] & 0xFF ^ (k0 & 0xFF)],
                           MDS[1][P[0][P[1][lB1] & 0xFF ^ ((k1 >> 8) & 0xFF)] & 0xFF ^ ((k0 >> 8) & 0xFF)]]
                sbox23 += [MDS[2][P[1][P[0][lB2] & 0xFF ^ ((k1 >> 16) & 0xFF)] & 0xFF ^ ((k0 >> 16) & 0xFF)],
                           MDS[3][P[1][P[1][lB3] & 0xFF ^ ((k1 >> 24) & 0xFF)] & 0xFF ^ ((k0 >> 24) & 0xFF)]]
        self.sbox = sbox01 + sbox23

    def _block_enc(self, blk):
        x0, x1, x2, x3 = struct.unpack("<4I", blk)
        sk = self.subkeys
        x0 ^= sk[0]; x1 ^= sk[1]; x2 ^= sk[2]; x3 ^= sk[3]
        k = ROUND_SUBKEYS
        for R in range(0, ROUNDS, 2):
            t0 = _fe32(self.sbox, x0, 0)
            t1 = _fe32(self.sbox, x1, 3)
            x2v = (x2 ^ ((t0 + t1 + sk[k]) & MASK)) & MASK
            x2 = ((x2v >> 1) | (x2v << 31)) & MASK
            k += 1
            x3 = ((x3 << 1) | (x3 >> 31)) & MASK
            x3 = (x3 ^ ((t0 + 2 * t1 + sk[k]) & MASK)) & MASK; k += 1
            t0 = _fe32(self.sbox, x2, 0)
            t1 = _fe32(self.sbox, x3, 3)
            x0v = (x0 ^ ((t0 + t1 + sk[k]) & MASK)) & MASK
            x0 = ((x0v >> 1) | (x0v << 31)) & MASK
            k += 1
            x1 = ((x1 << 1) | (x1 >> 31)) & MASK
            x1 = (x1 ^ ((t0 + 2 * t1 + sk[k]) & MASK)) & MASK; k += 1
        x2 ^= sk[4]; x3 ^= sk[5]; x0 ^= sk[6]; x1 ^= sk[7]
        return struct.pack("<4I", x2, x3, x0, x1)

    def _block_dec(self, blk):
        x2, x3, x0, x1 = struct.unpack("<4I", blk)
        sk = self.subkeys
        x2 ^= sk[4]; x3 ^= sk[5]; x0 ^= sk[6]; x1 ^= sk[7]
        k = ROUND_SUBKEYS + 2 * ROUNDS - 1
        for R in range(0, ROUNDS, 2):
            t0 = _fe32(self.sbox, x2, 0)
            t1 = _fe32(self.sbox, x3, 3)
            x1 = (x1 ^ ((t0 + 2 * t1 + sk[k]) & MASK)) & MASK; k -= 1
            x1 = ((x1 >> 1) | (x1 << 31)) & MASK
            x0 = ((x0 << 1) | (x0 >> 31)) & MASK
            x0 = (x0 ^ ((t0 + t1 + sk[k]) & MASK)) & MASK; k -= 1
            t0 = _fe32(self.sbox, x0, 0)
            t1 = _fe32(self.sbox, x1, 3)
            x3 = (x3 ^ ((t0 + 2 * t1 + sk[k]) & MASK)) & MASK; k -= 1
            x3 = ((x3 >> 1) | (x3 << 31)) & MASK
            x2 = ((x2 << 1) | (x2 >> 31)) & MASK
            x2 = (x2 ^ ((t0 + t1 + sk[k]) & MASK)) & MASK; k -= 1
        x0 ^= sk[0]; x1 ^= sk[1]; x2 ^= sk[2]; x3 ^= sk[3]
        return struct.pack("<4I", x0, x1, x2, x3)

    def encrypt_cbc(self, pt: bytes, iv: bytes = b"\x00" * 16) -> bytes:
        out = bytearray()
        prev = iv
        for i in range(0, len(pt), 16):
            blk = pt[i:i+16]
            if len(blk) < 16:
                blk = blk + b"\x00" * (16 - len(blk))
            xb = bytes(a ^ b for a, b in zip(blk, prev))
            ct = self._block_enc(xb)
            out += ct
            prev = ct
        return bytes(out)

    def decrypt_cbc(self, ct: bytes, iv: bytes = b"\x00" * 16) -> bytes:
        out = bytearray()
        prev = iv
        for i in range(0, len(ct), 16):
            blk = ct[i:i+16]
            if len(blk) < 16:
                blk = blk + b"\x00" * (16 - len(blk))
            pb = self._block_dec(blk)
            out += bytes(a ^ b for a, b in zip(pb, prev))
            prev = blk
        return bytes(out)


# ------------------------------------------------------------------ 便捷封装
def pkcs7_pad(data: bytes, block: int = 16) -> bytes:
    pad = block - (len(data) % block)
    return data + bytes([pad]) * pad


def pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return data


def cbc_encrypt(key: bytes, pt: bytes, iv: bytes = b"\x00" * 16) -> bytes:
    """Twofish-256-CBC 零 IV，PKCS7 填充；key=32B。"""
    t = Twofish(key)
    return t.encrypt_cbc(pkcs7_pad(pt), iv)


def cbc_decrypt(key: bytes, ct: bytes, iv: bytes = b"\x00" * 16,
                unpad: bool = True) -> bytes:
    t = Twofish(key)
    pt = t.decrypt_cbc(ct, iv)
    return pkcs7_unpad(pt) if unpad else pt


def ecb_encrypt(key: bytes, pt: bytes) -> bytes:
    """Twofish-256/ECB 逐块独立加密，PKCS7 填充；key=32B。"""
    t = Twofish(key)
    pad = pkcs7_pad(pt)
    return b"".join(t._block_enc(pad[i:i+16]) for i in range(0, len(pad), 16))


def ecb_decrypt(key: bytes, ct: bytes, unpad: bool = True) -> bytes:
    t = Twofish(key)
    pt = b"".join(t._block_dec(ct[i:i+16]) for i in range(0, len(ct), 16))
    return pkcs7_unpad(pt) if unpad else pt
