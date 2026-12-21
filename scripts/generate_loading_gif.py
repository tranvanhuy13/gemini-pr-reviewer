"""Generate the original loading GIF (development dependency: Pillow)."""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets" / "huy-reviewer-loading.gif"


def frame(index):
    image = Image.new("RGB", (360, 180), "#0b1224")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=13)
    small = ImageFont.load_default(size=10)
    angle = index / 24 * math.tau
    bob = round(math.sin(angle) * 3)
    draw.rounded_rectangle((1, 1, 358, 178), radius=18, outline="#243352", width=2)
    for x, y in [(25, 29), (135, 31), (148, 145), (34, 145), (325, 23)]:
        draw.ellipse((x, y, x + 2, y + 2), fill="#405376")
    draw.ellipse((29, 35, 154, 148), outline="#263c60", width=1)
    for trail in range(5):
        orbit = angle - trail * 0.14
        x = 91 + math.cos(orbit) * 63
        y = 91 + math.sin(orbit) * 56
        size = 4 if trail == 0 else 2
        draw.ellipse((x-size, y-size, x+size, y+size), fill="#68e4ed" if trail == 0 else "#2b718a")
    draw.rounded_rectangle((63, 66+bob, 124, 112+bob), radius=10, fill="#b7dcf3", outline="#68e4ed", width=2)
    draw.rounded_rectangle((70, 77+bob, 117, 100+bob), radius=6, fill="#142d47")
    for x in [81, 104]:
        draw.rounded_rectangle((x-3, 85+bob, x+3, 91+bob), radius=2, fill="#79f1dd")
    draw.line((94, 65+bob, 94, 56+bob), fill="#b7dcf3", width=3)
    draw.ellipse((90, 50+bob, 98, 58+bob), fill="#c69bff")
    draw.rounded_rectangle((76, 114+bob, 112, 132+bob), radius=5, fill="#4974a5")
    draw.line((70, 118+bob, 60, 128+bob), fill="#b7dcf3", width=5)
    draw.line((118, 118+bob, 130, 124+bob), fill="#b7dcf3", width=5)
    draw.rounded_rectangle((166, 39, 335, 140), radius=10, fill="#131f35", outline="#31435f")
    for x, color in [(179, "#e9a5c7"), (189, "#f1d691"), (199, "#79dbc3")]:
        draw.ellipse((x, 49, x+4, 53), fill=color)
    draw.text((180, 62), "huy reviewer", font=font, fill="#dfebff")
    widths = [108, 79, 119, 90]
    selected = (index // 6) % 4
    for line, width in enumerate(widths):
        y = 88 + line * 10
        color = "#79f1dd" if line == selected else "#385371"
        draw.rounded_rectangle((180, y, 180+width, y+3), radius=1, fill=color)
    draw.text((175, 151), "READING YOUR CODE", font=small, fill="#9db7d6")
    for dot in range(3):
        x = 281 + dot * 9
        y = 156 - round(math.sin(angle - dot * 0.65) * 2)
        draw.ellipse((x, y, x+3, y+3), fill="#c69bff")
    return image


if __name__ == "__main__":
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    frames = [frame(index) for index in range(24)]
    frames[0].save(OUTPUT, save_all=True, append_images=frames[1:], duration=100,
                   loop=0, optimize=True, disposal=2)
    print(f"Generated {OUTPUT.name}: {OUTPUT.stat().st_size} bytes, 24 frames")
