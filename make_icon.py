"""生成程序图标 icon.ico（和小小办公同一个屋顶）。图形和 web/logo.svg 一致；改了一边记得改另一边。
16~24 像素的小图标去掉信号和灰格，不然会糊成一团。"""
from PIL import Image, ImageDraw

SKY, LIT, INK, GRAY = "#58a6da", "#62b4ea", "#1c1c1e", "#e5e7eb"


def draw(size: int) -> Image.Image:
    small = size <= 24
    k = max(8, 512 // size) * size / 112  # 放大画，最后缩小，边缘才平滑
    img = Image.new("RGBA", (round(112 * k),) * 2, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def box(x, y, w, h, r, fill, stroke=0, line=INK):
        """圆角框；stroke 是骑在边线上的描边宽度，和 SVG 一样。"""
        s = stroke / 2
        if stroke:
            d.rounded_rectangle([v * k for v in (x - s, y - s, x + w + s, y + h + s)], (r + s) * k, fill=line)
            x, y, w, h, r = x + s, y + s, w - stroke, h - stroke, r - s
        d.rounded_rectangle([v * k for v in (x, y, x + w, y + h)], r * k, fill=fill)

    def stroke(points, width, color):
        pts = [(x * k, y * k) for x, y in points]
        d.line(pts, fill=color, width=round(width * k), joint="curve")
        for x, y in pts:
            r = width * k / 2
            d.ellipse((x - r, y - r, x + r, y + r), fill=color)

    box(4, 4, 104, 104, 24, "#ffffff", 1.5, "#e3e5e9")
    X, Y = 10, 12
    if not small:
        for cx, cy, r, color in ((76.5, 26.9, 6.5, "#8fcaee"), (76.5, 26.1, 12, "#bae0f7")):
            d.arc([v * k for v in (cx - r - 1.4, cy - r - 1.4, cx + r + 1.4, cy + r + 1.4)], 225, 315, fill=color, width=round(2.8 * k))
    box(X + 62, Y + 16, 9, 16, 2, SKY)
    stroke([(X + 8, Y + 47), (X + 46, Y + 15), (X + 84, Y + 47)], 7, SKY)
    box(X + 18, Y + 51, 38, 23, 5, "#ffffff", 5)
    if not small:
        box(X + 22.5, Y + 55.5, 5, 14, 1.8, GRAY)
        box(X + 42, Y + 55.5, 5, 14, 1.8, GRAY)
    box(X + 29.8, Y + 55.5, 10, 14, 2.3, LIT)
    box(X + 9, Y + 77, 46, 7, 3.5, INK)
    box(X + 49.5, Y + 47, 28, 40, 9, "#ffffff")  # 手机和电脑之间留一圈白
    stroke([(X + 72, Y + 36.9), (X + 84, Y + 47)], 7, SKY)
    box(X + 55, Y + 51, 20, 30.5, 5.5, LIT, 5)
    if small:  # 小图标不留外边距，能大一点是一点
        img = img.crop([round(v * k) for v in (4, 4, 108, 108)])
    return img.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    imgs = [draw(s) for s in sizes]
    imgs[-1].save("icon.ico", sizes=[(s, s) for s in sizes], append_images=imgs[:-1])
