"""Regenerate scalable Windows artwork from mark.svg."""

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

root = Path(__file__).parent
renderer = QSvgRenderer(str(root / "mark.svg"))
sizes = [16, 24, 32, 48, 64, 128, 256]
header = struct.pack("<HHH", 0, 1, len(sizes))
data = b""
for n in sizes:
    image = QImage(n, n, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    image.save(buf, "PNG")
    frame = bytes(buf.data())
    header += struct.pack(
        "<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(frame), 6 + 16 * len(sizes) + len(data)
    )
    data += frame
(root / "vault.ico").write_bytes(header + data)
