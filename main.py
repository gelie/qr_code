import os
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated

import segno
import uvicorn
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageDraw, ImageFont, ImageOps

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates("templates")

# Config
CODES_DIR = Path("./static/codes")
CODES_DIR.mkdir(parents=True, exist_ok=True)

QR_SCALE = 8
QR_DARK = "#000000"
QR_LIGHT = "#d8f0ff"  # default light blue background
QR_BORDER = 4
LOGO_SCALE_RATIO = 0.20
LOGO_BORDER_RATIO = 0.06

HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)


def normalize_color(value: str | None, default: str = QR_LIGHT) -> str:
    """Return a safe '#rrggbb' colour, falling back to the default when invalid."""
    if not value:
        return default
    value = value.strip()
    if not HEX_COLOR_RE.match(value):
        return default
    value = value.lower()
    if len(value) == 4:  # expand shorthand #abc -> #aabbcc
        value = "#" + "".join(char * 2 for char in value[1:])
    return value


def hex_to_rgba(color: str) -> tuple[int, int, int, int]:
    red, green, blue = (int(color.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    return red, green, blue, 255


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def paste_logo(
    qr_img: Image.Image, image_bytes: bytes, light_rgba: tuple[int, int, int, int]
) -> Image.Image:
    """Paste a user-supplied picture into the center of the QR code."""
    logo = Image.open(BytesIO(image_bytes))
    logo = ImageOps.exif_transpose(logo).convert("RGBA")

    qr_w, qr_h = qr_img.size
    target_logo_w = int(qr_w * LOGO_SCALE_RATIO)
    logo_ratio = logo.width / logo.height
    target_logo_h = int(target_logo_w / logo_ratio)
    logo = logo.resize((target_logo_w, target_logo_h), Image.LANCZOS)

    # Add padding (use same light-blue for padding background)
    pad = int(min(logo.size) * LOGO_BORDER_RATIO)
    padded_w = logo.width + pad * 2
    padded_h = logo.height + pad * 2
    padded = Image.new("RGBA", (padded_w, padded_h), light_rgba)

    # Paste logo into padded area
    padded.paste(logo, (pad, pad), logo)

    # Rounded white inner plate for contrast (optional)
    radius = int(min(padded.size) * 0.06)
    mask = Image.new("L", padded.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle([0, 0, padded_w - 1, padded_h - 1], radius=radius, fill=255)
    rounded_bg = Image.new("RGBA", padded.size, (255, 255, 255, 255))
    rounded_bg.putalpha(mask)
    padded = Image.alpha_composite(rounded_bg, padded)

    # Paste padded logo into center
    pos = ((qr_w - padded_w) // 2, (qr_h - padded_h) // 2)
    combined = qr_img.copy()
    combined.paste(padded, pos, padded)

    # Optional subtle border around logo area
    border_color = (0, 0, 0, 64)
    draw = ImageDraw.Draw(combined)
    bb = [pos[0] - 2, pos[1] - 2, pos[0] + padded_w + 2, pos[1] + padded_h + 2]
    draw.rounded_rectangle(bb, radius=radius + 2, outline=border_color, width=1)

    return combined


def wrap_title(
    draw: ImageDraw.ImageDraw, title: str, font, max_width: int
) -> list[str]:
    """Greedily wrap the title so it fits within max_width."""
    lines: list[str] = []
    current = ""
    for word in title.split():
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def append_title(
    qr_img: Image.Image, title: str, light_rgba: tuple[int, int, int, int]
) -> Image.Image:
    """Grow the canvas below the QR code and draw a centered title."""
    font_size = max(20, int(qr_img.width * 0.045))
    font = load_font(font_size)
    scratch = ImageDraw.Draw(qr_img)

    max_text_width = int(qr_img.width * 0.90)
    lines = wrap_title(scratch, title, font, max_text_width)

    sample = scratch.textbbox((0, 0), "Ag", font=font)
    line_height = sample[3] - sample[1]
    line_gap = int(font_size * 0.35)

    pad_top = int(qr_img.width * 0.03)
    pad_bottom = int(qr_img.width * 0.05)
    text_block_h = line_height * len(lines) + line_gap * (len(lines) - 1)

    canvas = Image.new(
        "RGBA",
        (qr_img.width, qr_img.height + pad_top + text_block_h + pad_bottom),
        light_rgba,
    )
    canvas.paste(qr_img, (0, 0))

    draw = ImageDraw.Draw(canvas)
    y = qr_img.height + pad_top
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        x = (canvas.width - (bbox[2] - bbox[0])) // 2 - bbox[0]
        draw.text((x, y), line, font=font, fill=QR_DARK)
        y += line_height + line_gap

    return canvas


async def generate_code(
    url: str,
    image_bytes: bytes | None = None,
    title: str | None = None,
    background: str | None = None,
) -> str:
    """Build the QR code and save it to static/codes with a timestamped name."""
    light = normalize_color(background)
    light_rgba = hex_to_rgba(light)

    qr = segno.make_qr(url, error="h")
    buf = BytesIO()
    qr.save(
        buf, kind="png", scale=QR_SCALE, dark=QR_DARK, light=light, border=QR_BORDER
    )
    buf.seek(0)
    qr_img = Image.open(buf).convert("RGBA")

    if image_bytes:
        qr_img = paste_logo(qr_img, image_bytes, light_rgba)

    if title and title.strip():
        qr_img = append_title(qr_img, title.strip(), light_rgba)

    timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"qr_{timestamp}.png"
    qr_img.save(CODES_DIR / filename)
    return filename


@app.get("/")
async def home(request: Request):
    return templates.TemplateResponse(
        request=request, name="index.html", context={"default_background": QR_LIGHT}
    )


@app.post("/")
async def submit_link(
    request: Request,
    url: Annotated[str, Form()],
    title: Annotated[str, Form()] = "",
    background: Annotated[str, Form()] = "",
    photo: Annotated[UploadFile | None, File()] = None,
):
    image_bytes = None
    if photo is not None and photo.filename:
        image_bytes = await photo.read()

    filename = await generate_code(
        url, image_bytes=image_bytes, title=title, background=background
    )
    response = templates.TemplateResponse(
        request=request, name="qr.html", context={"filename": filename}
    )
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


if __name__ == "__main__":
    uvicorn.run(app="main:app", host="0.0.0.0", port=8000, reload=True)
