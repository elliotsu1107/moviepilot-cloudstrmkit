#!/usr/bin/env python3
"""生成 CloudStrmKit 插件图标（assets/icon.png）。

设计：渐变圆角方砖 + 白色播放三角 + 右下角 302 重定向徽标。
用 Pillow 以 4 倍超采样绘制后缩放，保证小尺寸边缘干净。

用法：python3 scripts/make-icon.py [输出路径]
依赖：Pillow（仅开发期使用，不进入插件运行依赖）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
SS = 4  # 超采样倍数
CANVAS = SIZE * SS
RADIUS = 116 * SS
GRADIENT_FROM = (14, 165, 233)   # 天蓝
GRADIENT_TO = (79, 70, 229)      # 靛蓝


def _lerp(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    """按比例混合两个颜色。"""
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))  # type: ignore[return-value]


def _diag_gradient(size: int) -> Image.Image:
    """生成对角线性渐变（小图逐像素生成后放大，避免旋转裁切黑角）。"""
    n = 96
    small = Image.new("RGB", (n, n))
    px = small.load()
    for y in range(n):
        for x in range(n):
            px[x, y] = _lerp(GRADIENT_FROM, GRADIENT_TO, (x + y) / (2 * (n - 1)))
    return small.resize((size, size), Image.BICUBIC)


def _rounded_mask(size: int, radius: int) -> Image.Image:
    """圆角矩形蒙版。"""
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def _shape_mask(size: int, draw_fn, blur: int = 0) -> Image.Image:
    """按绘制函数生成蒙版；blur > 0 时用模糊+阈值把尖角磨圆。"""
    mask = Image.new("L", (size, size), 0)
    draw_fn(ImageDraw.Draw(mask))
    if blur:
        mask = mask.filter(ImageFilter.GaussianBlur(blur))
        mask = mask.point(lambda v: 255 if v > 120 else 0)
    return mask


def _play_triangle(cx: int, cy: int, half_w: int, half_h: int, blur: int) -> Image.Image:
    """播放三角（圆角）。"""
    def fn(draw: ImageDraw.ImageDraw) -> None:
        draw.polygon(
            [(cx - half_w, cy - half_h), (cx - half_w, cy + half_h), (cx + half_w, cy)],
            fill=255,
        )

    return _shape_mask(CANVAS, fn, blur)


def _arrow_up_right(x0: int, y0: int, x1: int, y1: int, width: int) -> Image.Image:
    """↗ 箭头蒙版（302 重定向）。"""
    mask = Image.new("L", (CANVAS, CANVAS), 0)
    draw = ImageDraw.Draw(mask)
    draw.line([(x0, y0), (x1, y1)], fill=255, width=width)
    angle = math.atan2(y1 - y0, x1 - x0)
    for delta in (math.radians(140), math.radians(-140)):
        xe = x1 + width * 1.7 * math.cos(angle + delta)
        ye = y1 + width * 1.7 * math.sin(angle + delta)
        draw.line([(x1, y1), (xe, ye)], fill=255, width=width)
    return mask


def build() -> Image.Image:
    """绘制并返回 512x512 图标。"""
    gradient = _diag_gradient(CANVAS)
    base = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    base.paste(gradient, (0, 0), _rounded_mask(CANVAS, RADIUS))

    # 白色播放三角
    triangle = _play_triangle(258 * SS, 250 * SS, 100 * SS, 124 * SS, 11 * SS)
    white = Image.new("RGBA", (CANVAS, CANVAS), (255, 255, 255, 255))
    base.paste(white, (0, 0), triangle)

    # 右下角重定向徽标：白圆 + 渐变箭头
    bx, by, br = 392 * SS, 394 * SS, 86 * SS
    badge = _shape_mask(CANVAS, lambda d: d.ellipse([bx - br, by - br, bx + br, by + br], fill=255))
    base.paste(white, (0, 0), badge)
    arrow = _arrow_up_right(bx - 34 * SS, by + 34 * SS, bx + 34 * SS, by - 34 * SS, 23 * SS)
    base.paste(gradient, (0, 0), arrow)

    return base.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "assets" / "icon.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    build().save(out)
    print(f"已生成：{out}")


if __name__ == "__main__":
    main()
