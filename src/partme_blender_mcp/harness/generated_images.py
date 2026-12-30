"""生成图像的事务快照。读档会替换 RNA 对象，检查点只保存不可变值。"""

from __future__ import annotations

import hashlib
import zlib
from array import array
from dataclasses import dataclass

from .errors import HarnessError


@dataclass(frozen=True)
class ImageSnapshot:
    layout: tuple
    dirty: bool
    digest: bytes
    compressed: bytes


def _generated(data):
    images = {}
    for image in data.images:
        if image.is_runtime_data or image.source != "GENERATED":
            continue
        key = (image.name, image.library.filepath if image.library else None)
        if key in images or image.is_missing:
            raise ValueError("ambiguous or missing generated image")
        images[key] = image
    return images


def _layout(image):
    width, height = image.size
    channels = image.channels
    if min(width, height, channels) <= 0 or len(image.pixels) != width * height * channels:
        raise ValueError("incomplete generated image buffer")
    return (width, height, channels, image.depth, image.is_float,
            image.alpha_mode, image.colorspace_settings.name)


def _pixels(image):
    # 使用与 Blender RNA 相同的 float32，包括透明像素的颜色和 HDR 范围。
    values = array("f", [0]) * len(image.pixels)
    image.pixels.foreach_get(values)
    return values


def capture_images(data):
    snapshots = {}
    try:
        for key, image in _generated(data).items():
            layout = _layout(image)
            values = _pixels(image)
            snapshots[key] = ImageSnapshot(layout, image.is_dirty, hashlib.sha256(values).digest(),
                                           zlib.compress(values, level=1))
            del values
    except Exception as exc:
        raise HarnessError("CHECKPOINT_FAILED", "cannot capture generated image pixels") from exc
    return snapshots


def _matches(image, snapshot):
    return (image.is_dirty == snapshot.dirty
            and hashlib.sha256(_pixels(image)).digest() == snapshot.digest)


def restore_images(data, snapshots):
    images = _generated(data)
    if images.keys() != snapshots.keys() or any(
            _layout(image) != snapshots[key].layout for key, image in images.items()):
        return False
    for key, image in images.items():
        snapshot = snapshots[key]
        if _matches(image, snapshot):
            continue
        if image.library:
            return False
        if not snapshot.dirty:
            # 写像素会设置只读的 is_dirty。原图没有编辑时让 Blender 重新生成并独立核验。
            image.buffers_free()
            continue
        raw = zlib.decompress(snapshot.compressed)
        if len(raw) != len(image.pixels) * 4 or hashlib.sha256(raw).digest() != snapshot.digest:
            return False
        image.pixels.foreach_set(memoryview(raw).cast("f"))
        image.update()
        del raw
    return True


def verify_images(data, snapshots):
    """重新枚举并回读，不能用写入成功或上一次读取的缓存代替确认。"""
    try:
        images = _generated(data)
        return images.keys() == snapshots.keys() and all(
            _layout(image) == snapshots[key].layout and _matches(image, snapshots[key])
            for key, image in images.items())
    except Exception:
        return False
