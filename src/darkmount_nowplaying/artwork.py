"""Album art for the dock: a 70x70 RGB565 square drawn above the track title."""
import io
import struct
import urllib.parse
import urllib.request

ART_SIZE = 70
NOTE_BG = (0, 0, 0)
NOTE_FG = (0xDC, 0x4D, 0x00)  # the dock's default accent orange


def fetch(url):
    """Raw image bytes for an MPRIS mpris:artUrl (http(s) or file://)."""
    if url.startswith("file://"):
        with open(urllib.parse.unquote(urllib.parse.urlparse(url).path), "rb") as f:
            return f.read()
    if url.startswith(("http://", "https://")):
        req = urllib.request.Request(url, headers={"User-Agent": "darkmount-nowplaying"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read(5 * 1024 * 1024)
    raise ValueError(f"unsupported art URL: {url}")


def note_icon():
    """A beamed double note, drawn at 4x and downscaled for smooth edges."""
    from PIL import Image, ImageDraw
    s = ART_SIZE * 4
    u = s / 70  # design grid is 70x70
    img = Image.new("RGB", (s, s), NOTE_BG)
    d = ImageDraw.Draw(img)
    for cx in (22, 48):
        d.ellipse([(cx - 8) * u, 44 * u, (cx + 8) * u, 56 * u], fill=NOTE_FG)
    for x in (30, 56):
        d.rectangle([(x - 3.5) * u, 16 * u, x * u, 50 * u], fill=NOTE_FG)
    d.polygon([(26.5 * u, 14 * u), (56 * u, 10 * u), (56 * u, 18 * u), (26.5 * u, 22 * u)], fill=NOTE_FG)
    return img.resize((ART_SIZE, ART_SIZE), Image.LANCZOS)


def to_rgb565(img):
    return b"".join(struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3))
                    for r, g, b in img.convert("RGB").getdata())


def render(raw):
    """Centre-crop and scale a cover to ART_SIZE; a note icon when raw is None."""
    from PIL import Image
    if raw is None:
        return to_rgb565(note_icon())
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side)).resize((ART_SIZE, ART_SIZE), Image.LANCZOS)
    return to_rgb565(img)
