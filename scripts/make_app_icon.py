"""Draw the application's existing film-frame symbol as a Windows icon."""
from pathlib import Path
from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((8, 8, 248, 248), radius=48, fill="#202923")
draw.rounded_rectangle((62, 54, 194, 202), radius=8, outline="#c8d2b9", width=11)
draw.line((93, 56, 93, 200), fill="#c8d2b9", width=9)
draw.line((163, 56, 163, 200), fill="#c8d2b9", width=9)
for y in (91, 128, 165):
    draw.line((65, y, 92, y), fill="#c8d2b9", width=8)
    draw.line((164, y, 191, y), fill="#c8d2b9", width=8)
draw.polygon([(114, 102), (114, 153), (148, 128)], fill="#c8d2b9")
image.save(root / "desktop" / "yingyi.ico", sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
