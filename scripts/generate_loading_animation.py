"""Smooth the supplied running sprite into a transparent APNG (Pillow required).

Run from any directory: python scripts/generate_loading_animation.py
Pillow is a development dependency only; the bot serves the committed asset.
"""

from collections import deque
from pathlib import Path

from PIL import Image, ImageFilter, ImageSequence

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets" / "source" / "03-run-left.gif"
OUTPUT = ROOT / "assets" / "gwen-loading.png"


def repair_sprite(frame):
    """Bridge one-pixel breaks and discard detached specks of at most 6 pixels."""
    rgba = frame.convert("RGBA")
    width, height = rgba.size
    original = rgba.getchannel("A")
    # Closing joins narrow breaks before removing disconnected export debris.
    closed = original.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
    mask = closed.load()
    visited = set()
    for y in range(height):
        for x in range(width):
            if not mask[x, y] or (x, y) in visited:
                continue
            component = [(x, y)]
            visited.add((x, y))
            queue = deque(component)
            while queue:
                px, py = queue.popleft()
                for ny in range(max(0, py - 1), min(height, py + 2)):
                    for nx in range(max(0, px - 1), min(width, px + 2)):
                        if mask[nx, ny] and (nx, ny) not in visited:
                            visited.add((nx, ny))
                            component.append((nx, ny))
                            queue.append((nx, ny))
            if len(component) <= 6:
                for px, py in component:
                    mask[px, py] = 0

    # Extend nearby source colors into repaired gaps, never transparent black.
    pixels = rgba.load()
    alpha = original.load()
    for y in range(height):
        for x in range(width):
            if mask[x, y] and not alpha[x, y]:
                nearby = [
                    rgba.getpixel((nx, ny))[:3]
                    for ny in range(max(0, y - 1), min(height, y + 2))
                    for nx in range(max(0, x - 1), min(width, x + 2))
                    if alpha[nx, ny]
                ]
                if nearby:
                    pixels[x, y] = tuple(round(sum(c) / len(c)) for c in zip(*nearby)) + (255,)
                else:
                    mask[x, y] = 0
    rgba.putalpha(closed)
    return rgba


def generate():
    frames = []
    durations = []
    with Image.open(SOURCE) as source:
        loop = source.info.get("loop", 0)
        size = (source.width * 2, source.height * 2)
        for frame in ImageSequence.Iterator(source):
            durations.append(frame.info["duration"])
            # Pillow coalesces GIF disposal/partial frames during iteration.
            # Premultiplied alpha prevents dark fringes around transparent edges.
            smooth = repair_sprite(frame).convert("RGBa")
            smooth = smooth.resize(size, Image.Resampling.LANCZOS)
            smooth = smooth.filter(ImageFilter.GaussianBlur(radius=0.5))
            frames.append(smooth.convert("RGBA"))

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        OUTPUT, format="PNG", save_all=True, append_images=frames[1:],
        duration=durations, loop=loop, disposal=0, blend=0, optimize=True,
    )
    print(f"Generated {OUTPUT.name}: {OUTPUT.stat().st_size} bytes, "
          f"{len(frames)} frames, {sum(durations)} ms")


if __name__ == "__main__":
    generate()
