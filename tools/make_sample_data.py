"""Creates fictional sample input so the application can be tried without any real document.

    python tools/make_sample_data.py [target folder] [number of documents]

Default target: RxReviewData/input. Each sub-folder rx_001, rx_002, ... gets one image and one .txt file.
Everything is invented: "SAMPLE CLINIC", no patient, and each page says it is a training sample.
The images are drawn with Pillow when it is installed; otherwise a plain page is written with the
standard library only. Run it with any Python 3.
"""
import os
import struct
import sys
import zlib
from pathlib import Path

LINES = [
    ["Adv:", "1 CBC", "2 LFT", "3 Urine R/M", "BP ↑ -> Tab. Amlong 5mg", "", "Tab. Augmentin 625 1-0-1", "Tab. Pan 40 1-0-0", "Tab. Dolo 650 SOS", "x 5d"],
    ["C/o fever x 3d", "cough +", "O/E: T 100.4 F", "Chest: clear", "", "Tab. Paracip 500 1-1-1 x 3d", "Syp. Ascoril 5ml 1-1-1", "Review after 3d"],
    ["K/c/o DM, HTN", "FBS 142  PPBS 210", "BP 150/90", "", "Tab. Glycomet 500 1-0-1", "Tab. Telma 40 1-0-0", "Diet + walk 30 min", "F/u 2 wks"],
    ["Pain abdomen x 2d", "No vomiting", "USG abdomen", "", "Cap. Omez 20 1-0-0 BBF", "Tab. Cyclopam 1-0-1 SOS", "Plenty of fluids"],
]
# what a model might get wrong: (right, wrong)
SLIPS = [("Amlong", "Amlang"), ("Paracip", "Paracap"), ("Glycomet", "Glycamet"), ("Cyclopam", "Cydopam"),
         ("x 5d", "x 50"), ("100.4", "100.9"), ("150/90", "150/60"), ("BBF", "BBE")]


def _png_plain(path, width=900, height=1200):
    """A light page with ruled lines, written without any library."""
    rows = []
    for y in range(height):
        ruled = y > 160 and (y - 160) % 70 < 2
        colour = (188, 196, 210) if ruled else (252, 250, 244)
        rows.append(b"\x00" + bytes(colour) * width)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))
    Path(path).write_bytes(png)


def _png_drawn(path, doc_id, lines):
    from PIL import Image, ImageDraw, ImageFont

    def font(size, bold=False):
        for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), "Arial.ttf"):
            for folder in ("/usr/share/fonts/truetype/dejavu/", ""):
                try:
                    return ImageFont.truetype(folder + name, size)
                except OSError:
                    continue
        return ImageFont.load_default()

    im = Image.new("RGB", (900, 1200), (252, 250, 244))
    d = ImageDraw.Draw(im)
    d.text((60, 50), "SAMPLE CLINIC", font=font(34, True), fill=(60, 60, 60))
    d.text((60, 96), "Outpatient Department · fictional, for trying the review application", font=font(17), fill=(110, 110, 110))
    d.line((60, 132, 840, 132), fill=(150, 150, 150), width=2)
    d.text((700, 150), doc_id, font=font(18), fill=(120, 120, 120))
    y = 200
    for line in lines:
        d.text((90, y), line, font=font(36), fill=(28, 44, 120))
        y += 78
    d.text((60, 1150), "Training sample. Not a real prescription.", font=font(15), fill=(150, 150, 150))
    im.save(path)


def main():
    here = Path(__file__).resolve().parent.parent
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else Path(os.environ.get("RXREVIEW_DATA_DIR") or here / "RxReviewData") / "input"
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    target.mkdir(parents=True, exist_ok=True)
    try:
        import PIL  # noqa: F401
        drawn = True
    except ImportError:
        drawn = False
    made = 0
    for i in range(1, count + 1):
        doc_id = f"rx_{i:03d}"
        folder = target / doc_id
        if folder.exists():
            continue
        folder.mkdir()
        lines = [f"{line}" for line in LINES[(i - 1) % len(LINES)]]
        if drawn:
            _png_drawn(folder / "page.png", doc_id, lines)
        else:
            _png_plain(folder / "page.png")
        text = "\n".join(lines) + "\n"
        right, wrong = SLIPS[(i - 1) % len(SLIPS)]
        if right in text:                                  # the "model" misreads one thing on most pages
            text = text.replace(right, wrong, 1)
        (folder / "model_output.txt").write_text(text, encoding="utf-8")
        made += 1
    print(f"{made} sample document(s) written to {target}" + ("" if drawn else " (plain images: Pillow is not installed)"))


if __name__ == "__main__":
    main()
