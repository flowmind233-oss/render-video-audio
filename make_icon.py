"""Buat app.ico untuk build .exe (butuh Pillow)."""
from PIL import Image, ImageDraw

im = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
d.rounded_rectangle((8, 8, 248, 248), radius=48, fill=(24, 32, 48, 255))
d.polygon([(96, 72), (96, 184), (192, 128)], fill=(255, 190, 40, 255))
for i, h in enumerate((36, 64, 92, 52)):
    x = 52 + i * 42
    d.rounded_rectangle((x, 224 - h, x + 22, 224), radius=8,
                        fill=(80, 200, 255, 255))
im.save("app.ico",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128),
               (256, 256)])
print("app.ico dibuat")
