"""纯标准库的 PNG 生成与校验工具。

验收场景需要真实可解码、字节确定、彼此内容不同的扫描样件；运行环境没有
Pillow，因此用 ``zlib + struct`` 生成最小合法 RGB PNG，并提供分块/解压级
校验，用于识别模拟损坏文件。
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from typing import Any

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def _seed_bytes(seed: str) -> bytes:
    return hashlib.sha256(f"image-vault::{seed}".encode("utf-8")).digest()


def make_png(seed: str, width: int = 192, height: int = 144) -> bytes:
    """根据种子生成一张确定性的、带区块标记的 RGB PNG。

    不同种子 => 不同字节与哈希；图案包含底色、色带、棋盘格和种子定位的
    标记块，便于在浏览器里肉眼区分「原遗迹原件 / 同名异源图 / 补件」。
    """
    seed_hash = _seed_bytes(seed)
    base = (seed_hash[0] % 180 + 40, seed_hash[1] % 150 + 60, seed_hash[2] % 180 + 40)
    accent = ((base[0] + 120) % 256, (base[1] + 90) % 256, (base[2] + 140) % 256)

    cells_x, cells_y = 12, 9
    cell_w, cell_h = width // cells_x, height // cells_y
    marker_x = seed_hash[3] % cells_x
    marker_y = seed_hash[4] % cells_y

    rows: list[bytes] = []
    for y in range(height):
        row = bytearray([0])  # PNG 行滤波器：None
        band = (y // max(1, height // 6)) % 2
        for x in range(width):
            cx, cy = x // cell_w, y // cell_h
            color = base
            # 横向色带
            if band:
                color = tuple(int(c * 0.82) for c in base)
            # 棋盘格
            if (cx + cy) % 2 == 0:
                color = tuple(min(255, c + 18) for c in color)
            # 种子定位的标记块（每格内再留边）
            if cx == marker_x and cy == marker_y:
                inner_x = x - cx * cell_w
                inner_y = y - cy * cell_h
                if 2 <= inner_x < cell_w - 2 and 2 <= inner_y < cell_h - 2:
                    color = accent
            # 顶部标题条（用对比色画一条实带）
            if y < 10:
                color = (24, 44, 38)
            row.extend(bytes(color))
        rows.append(bytes(row))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(b"".join(rows), level=9))
        + _chunk(b"IEND", b"")
    )


def validate_png(data: bytes | bytearray) -> dict[str, Any]:
    """校验 PNG 字节是否完整可解码。

    返回 ``{ok, kind, width, height, error}``；损坏/截断/伪装文件返回
    ``ok=False`` 与可读原因，绝不抛异常。
    """
    data = bytes(data)
    if len(data) < 8:
        return {"ok": False, "kind": None, "width": None, "height": None,
                "error": "文件过短，不是有效图像"}
    if data[:8] != PNG_SIGNATURE:
        head = data[:16]
        return {"ok": False, "kind": None, "width": None, "height": None,
                "error": f"缺少 PNG 签名（文件头 {head!r}），疑似损坏或伪装文件"}

    pos = 8
    width = height = None
    bit_depth = color_type = None
    idat = bytearray()
    saw_iend = False
    try:
        while pos + 8 <= len(data):
            (length,) = struct.unpack(">I", data[pos:pos + 4])
            tag = data[pos + 4:pos + 8]
            chunk_start = pos
            chunk_data_start = pos + 8
            chunk_data_end = chunk_data_start + length
            crc_end = chunk_data_end + 4
            if crc_end > len(data):
                return {"ok": False, "kind": "png", "width": width, "height": height,
                        "error": f"PNG 分块 {tag.decode('ascii', 'replace')} 被截断"}
            chunk_data = data[chunk_data_start:chunk_data_end]
            (stored_crc,) = struct.unpack(">I", data[chunk_data_end:crc_end])
            actual_crc = zlib.crc32(tag + chunk_data) & 0xFFFFFFFF
            if stored_crc != actual_crc:
                return {"ok": False, "kind": "png", "width": width, "height": height,
                        "error": f"PNG 分块 {tag.decode('ascii', 'replace')} CRC 校验失败，文件已损坏"}
            if tag == b"IHDR":
                if length != 13:
                    return {"ok": False, "kind": "png", "width": None, "height": None,
                            "error": "IHDR 长度非法"}
                width, height, bit_depth, color_type, _comp, _filt, _inter = struct.unpack(
                    ">IIBBBBB", chunk_data)
                if bit_depth != 8 or color_type not in (2, 6):
                    return {"ok": False, "kind": "png", "width": width, "height": height,
                            "error": f"不支持的 PNG 位深/颜色类型 depth={bit_depth} color={color_type}"}
            elif tag == b"IDAT":
                idat.extend(chunk_data)
            elif tag == b"IEND":
                saw_iend = True
                pos = crc_end
                break
            pos = crc_end
        if not saw_iend:
            return {"ok": False, "kind": "png", "width": width, "height": height,
                    "error": "缺少 IEND 结束块，图像数据不完整"}
        if width is None or height is None:
            return {"ok": False, "kind": "png", "width": None, "height": None,
                    "error": "缺少 IHDR 头块"}
        raw = zlib.decompress(bytes(idat))
        channels = 4 if color_type == 6 else 3
        expected = height * (1 + width * channels)
        if len(raw) != expected:
            return {"ok": False, "kind": "png", "width": width, "height": height,
                    "error": f"解压后像素长度 {len(raw)} 与声明尺寸应为 {expected} 不一致"}
        return {"ok": True, "kind": "png", "width": width, "height": height, "error": None}
    except (struct.error, zlib.error) as exc:  # 损坏的 IDAT 流等
        return {"ok": False, "kind": "png", "width": width, "height": height,
                "error": f"PNG 解码失败：{exc}"}
