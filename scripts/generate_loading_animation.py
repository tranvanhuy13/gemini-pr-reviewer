"""Smooth the supplied running sprite into a transparent APNG (Pillow required).

Run from any directory: python scripts/generate_loading_animation.py
Pillow is a development dependency only; the bot serves the committed asset.
"""

from pathlib import Path

from PIL import Image, ImageFilter, ImageSequence

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets" / "source" / "03-run-left.gif"
OUTPUT = ROOT / "assets" / "gwen-loading.png"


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
            smooth = frame.convert("RGBA").convert("RGBa")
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
