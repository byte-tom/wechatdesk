# -*- coding: utf-8 -*-
"""自研 SQLCipher-4 风格页级加解密（公开算法，独立实现）。"""

from __future__ import annotations

import hashlib
import hmac
import struct
from typing import Optional, Tuple

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PAGE_BYTES = 4096
TRAILER = 80  # 16 IV + 64 HMAC-SHA512


def _pbkdf2_sha512(secret: bytes, salt: bytes, rounds: int, out_len: int = 32) -> bytes:
    return hashlib.pbkdf2_hmac("sha512", secret, salt, rounds, dklen=out_len)


def _aes_cbc(key: bytes, iv: bytes, blob: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return dec.update(blob) + dec.finalize()


class PageCipher:
    """把加密页变成可喂给 sqlite 的明文页。"""

    def __init__(self, raw_key: bytes):
        if len(raw_key) not in (32, 48):
            raise ValueError("raw_key must be 32 or 48 bytes")
        self.raw_key = raw_key
        self.key32 = raw_key[:32]
        self.explicit_salt = raw_key[32:] if len(raw_key) == 48 else None

    @staticmethod
    def page1_salt(page1: bytes) -> bytes:
        if len(page1) < 16:
            raise ValueError("page too short")
        return page1[:16]

    def hmac_ok(self, page1: bytes) -> bool:
        """用页 1 校验候选密钥是否正确（MAC 派生仅 2 轮，可快速筛）。"""
        if len(page1) < PAGE_BYTES:
            return False
        salt = self.explicit_salt if self.explicit_salt is not None else page1[:16]
        if len(salt) != 16:
            return False
        mac_salt = bytes(b ^ 0x3A for b in salt)
        mac_key = _pbkdf2_sha512(self.key32, mac_salt, 2)
        body = page1[16 : PAGE_BYTES - TRAILER + 16]
        expect = page1[PAGE_BYTES - 64 : PAGE_BYTES]
        dig = hmac.new(mac_key, body, hashlib.sha512)
        dig.update(struct.pack("<I", 1))
        return dig.digest() == expect

    def unlock_page(self, page: bytes, page_no: int) -> bytes:
        if len(page) != PAGE_BYTES:
            raise ValueError("page must be 4096 bytes")
        iv = page[PAGE_BYTES - TRAILER : PAGE_BYTES - TRAILER + 16]
        if page_no == 1:
            cipher_blob = page[16 : PAGE_BYTES - TRAILER]
            plain = _aes_cbc(self.key32, iv, cipher_blob)
            if self.explicit_salt is not None:
                return page[:16] + plain + (b"\x00" * TRAILER)
            return b"SQLite format 3\x00" + plain + (b"\x00" * TRAILER)
        cipher_blob = page[: PAGE_BYTES - TRAILER]
        return _aes_cbc(self.key32, iv, cipher_blob) + (b"\x00" * TRAILER)

    def materialize_db(self, src_path: str, dst_path: str) -> None:
        """整库按页解密到 dst（覆盖写入）。"""
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            page_no = 1
            while True:
                chunk = src.read(PAGE_BYTES)
                if not chunk:
                    break
                if len(chunk) < PAGE_BYTES:
                    # 尾部不足一页：原样附加（异常库）
                    dst.write(chunk)
                    break
                dst.write(self.unlock_page(chunk, page_no))
                page_no += 1


def try_key_on_page1(candidate: bytes, page1: bytes) -> Optional[bytes]:
    """返回可用的规范化密钥（32 字节优先）。"""
    for form in (candidate[:32], candidate[:48] if len(candidate) >= 48 else None):
        if form is None:
            continue
        cipher = PageCipher(form)
        if cipher.hmac_ok(page1):
            # 若 48 字节也能过，但 32 字节已过，则用 32
            if len(form) == 48:
                short = PageCipher(form[:32])
                if short.hmac_ok(page1):
                    return form[:32]
            return form
    return None
