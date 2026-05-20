import os
from io import BytesIO
from typing import Annotated

import segno
import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageDraw

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates("templates")


async def generate_code(url: str):
    # qr_code = segno.make_qr(f"MY {url} DATA").svg_data_uri(scale=10)
    # return qr_code

    # Config
    data = url  # "https://www.parliament.gov.za/project-event-details/4431"
    logo_path = "./static/logo.png"
    output_path = "./static/qr_code.png"
    await clear_file()
    qr_scale = 8
    logo_scale_ratio = 0.20
    logo_border_ratio = 0.06
    qr_dark = "#000000"
    qr_light = "#d8f0ff"  # light blue background (adjust as desired)

    # Generate QR with light-blue background
    qr = segno.make_qr(data, error="h")
    buf = BytesIO()
    qr.save(buf, kind="png", scale=qr_scale, dark=qr_dark, light=qr_light, border=4)
    buf.seek(0)
    qr_img = Image.open(buf).convert("RGBA")

    # Load and prepare logo
    logo = Image.open(logo_path).convert("RGBA")
    qr_w, qr_h = qr_img.size
    target_logo_w = int(qr_w * logo_scale_ratio)
    logo_ratio = logo.width / logo.height
    target_logo_h = int(target_logo_w / logo_ratio)
    logo = logo.resize((target_logo_w, target_logo_h), Image.LANCZOS)

    # Add padding (use same light-blue for padding background)
    pad = int(min(logo.size) * logo_border_ratio)
    padded_w = logo.width + pad * 2
    padded_h = logo.height + pad * 2
    padded = Image.new(
        "RGBA",
        (padded_w, padded_h),
        tuple(int(qr_light.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)) + (255,),
    )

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

    combined.save(output_path)
    # return


async def clear_file():
    output_file = "./static/qr_code.png"
    if os.path.exists(output_file):
        os.remove(output_file)


@app.get("clearfile")
async def clearfile():
    await clear_file()


@app.get("/")
async def home(request: Request):
    await clear_file()
    return templates.TemplateResponse(request=request, name="index.html")


@app.post("/")
async def submit_link(request: Request, url: Annotated[str, Form()]):
    await clear_file()
    await generate_code(url)
    response = templates.TemplateResponse(request=request, name="qr.html")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


if __name__ == "__main__":
    uvicorn.run(app="main:app", host="0.0.0.0", port=8000, reload=True)
