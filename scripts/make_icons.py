#!/usr/bin/env python3
"""Generate icons for cola-memo (pure stdlib, no PIL).

Icons are written as RGBA PNGs (color type 6): fnOS App Center rejects
packages whose ICON files are not RGBA ("应用包不符合系统要求").

Design: dark navy background, a pale notepad (rounded rect with three
ruled lines) and a small yellow pencil across the bottom corner.
"""

import binascii
import os
import struct
import zlib

BG = (16, 24, 40)
PAPER = (247, 243, 234)
LINE = (180, 190, 205)
PENCIL = (250, 204, 21)
PENCIL_TIP = (220, 160, 90)


def _inside_polygon(x, y, poly):
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xinters = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xinters:
                inside = not inside
    return inside


def _png_chunk(kind, data):
    chunk = struct.pack(">I", len(data)) + kind + data
    chunk += struct.pack(">I", binascii.crc32(kind + data) & 0xFFFFFFFF)
    return chunk


def write_png(path, size):
    # Notepad: rounded-ish rect from (0.22, 0.16) to (0.78, 0.84).
    # Ruled lines at y = 0.34, 0.48, 0.62 (x from 0.30 to 0.70).
    # Pencil: diagonal bar from lower-left to upper-right of the
    # notepad's bottom edge.
    pencil = [(0.24, 0.86), (0.30, 0.80), (0.72, 0.68), (0.66, 0.74)]
    tip = [(0.24, 0.86), (0.30, 0.80), (0.34, 0.84)]
    raw = bytearray()
    for py in range(size):
        raw.append(0)  # filter: none
        for px in range(size):
            nx = (px + 0.5) / size
            ny = (py + 0.5) / size
            color = BG
            if 0.22 <= nx <= 0.78 and 0.16 <= ny <= 0.84:
                color = PAPER
                for ly in (0.34, 0.48, 0.62):
                    if abs(ny - ly) < 0.012 and 0.30 <= nx <= 0.70:
                        color = LINE
            if _inside_polygon(nx, ny, tip):
                color = PENCIL_TIP
            elif _inside_polygon(nx, ny, pencil):
                color = PENCIL
            raw.extend(color + (255,))
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", struct.pack(
        ">IIBBBBB", size, size, 8, 6, 0, 0, 0))
    png += _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=9))
    png += _png_chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(png)
    print("wrote %s (%d bytes)" % (path, len(png)))


if __name__ == "__main__":
    root = os.path.join(os.path.dirname(__file__), "..")
    write_png(os.path.join(root, "ICON.PNG"), 64)
    write_png(os.path.join(root, "ICON_256.PNG"), 256)
    ui_images = os.path.join(root, "app", "ui", "images")
    os.makedirs(ui_images, exist_ok=True)
    write_png(os.path.join(ui_images, "icon_64.png"), 64)
    write_png(os.path.join(ui_images, "icon_256.png"), 256)
    icons = os.path.join(root, "app", "static", "icons")
    os.makedirs(icons, exist_ok=True)
    write_png(os.path.join(icons, "icon-192.png"), 192)
    write_png(os.path.join(icons, "icon-512.png"), 512)
