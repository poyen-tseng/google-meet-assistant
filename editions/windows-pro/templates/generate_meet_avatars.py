#!/usr/bin/env python3
"""Generate the 5 standardized 512x512 RGB PNG wordmark avatars for OpenBot Meet agents.

Usage (Windows PowerShell):
    $env:PYTHONIOENCODING = 'utf-8'
    python generate_meet_avatars.py --out ./generated_avatars
"""

import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

FONT_ZH = r"C:\Windows\Fonts\msjhbd.ttc"   # Microsoft JhengHei Bold
FONT_EN = r"C:\Windows\Fonts\segoeuib.ttf" # Segoe UI Bold

SPECS = [
    ("avatar_maint.png",                 "#166534", [("維護", FONT_ZH, 190)]),
    ("avatar_assistant.png",             "#166534", [("助手", FONT_ZH, 190)]),
    ("avatar_word.png",                  "#166534", [("Word", FONT_EN, 168)]),
    ("avatar_line_send_wordmark.png",    "#166534", [("LINE", FONT_EN, 132), ("傳送", FONT_ZH, 148)]),
    ("avatar_line_control_wordmark.png", "#6B307E", [("LINE", FONT_EN, 132), ("控制", FONT_ZH, 148)]),
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate OpenBot Google Meet assistant avatars.")
    parser.add_argument("--out", default="./generated_avatars", help="Output directory for PNG avatars.")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    for filename, bg, lines in SPECS:
        img = Image.new("RGB", (512, 512), bg)
        draw = ImageDraw.Draw(img)
        rendered = []
        for text, font_path, size in lines:
            font = ImageFont.truetype(font_path, size)
            bbox = draw.textbbox((0, 0), text, font=font)
            rendered.append((text, font, bbox))

        gap = 28 if len(rendered) > 1 else 0
        total_h = sum(b[3] - b[1] for _, _, b in rendered) + gap * (len(rendered) - 1)
        y = (512 - total_h) // 2

        for text, font, bbox in rendered:
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            x = (512 - w) // 2 - bbox[0]
            draw.text((x, y - bbox[1]), text, fill="#FFFFFF", font=font)
            y += h + gap

        target = out_dir / filename
        img.save(target, optimize=True)
        print(f"generated {target}")


if __name__ == "__main__":
    main()
