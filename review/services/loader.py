"""Loading data: every sub-folder of the chosen folder becomes one document.

A sub-folder is valid when it holds exactly one image (.jpg, .jpeg, .png) and exactly one .txt file, whatever
they are called. The files are read where they are and never changed. Loading the same folder again adds
nothing, because the sub-folder name (the ID) and a fingerprint of each file are remembered.
"""
import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction

from ..models import Document, Event, natural_key

log = logging.getLogger("review")

IGNORED_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_ID_LENGTH = 200

NEW, LOADED, PROBLEM = "new", "already loaded", "problem"


@dataclass
class Entry:
    doc_id: str
    state: str = NEW
    note: str = ""
    image_name: str = ""
    text_name: str = ""
    image_sha256: str = ""
    text_sha256: str = ""
    model_bytes: bytes = b""
    model_text: str = ""
    source_dir: str = ""


@dataclass
class ScanResult:
    folder: str
    error: str = ""                       # the folder itself cannot be used
    entries: list = field(default_factory=list)
    loose_files: int = 0                  # files lying directly in the folder (ignored)

    def count(self, state):
        return sum(1 for e in self.entries if e.state == state)

    @property
    def new(self):
        return [e for e in self.entries if e.state == NEW]

    @property
    def problems(self):
        return [e for e in self.entries if e.state == PROBLEM]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _looks_like_image(path: Path) -> bool:
    with open(path, "rb") as f:
        head = f.read(8)
    if path.suffix.lower() == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    return head.startswith(b"\xff\xd8")


def decode_model_text(data: bytes) -> str:
    """The model's verbatim as text. Raises UnicodeDecodeError when it is not UTF-8."""
    text = data.decode("utf-8-sig")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _check_folder(folder: str):
    if not folder or not folder.strip():
        return None, "Type the path of the folder that holds the sub-folders."
    path = Path(folder.strip()).expanduser()
    if not path.is_absolute():
        return None, "Give the full path, starting from the root of the disk."
    try:
        path = path.resolve()
    except OSError as exc:
        return None, f"This path cannot be read: {exc.strerror or exc}."
    if not path.exists():
        return None, "This folder does not exist."
    if not path.is_dir():
        return None, "This is a file, not a folder."
    out = Path(settings.OUTPUT_DIR).resolve()
    if path == out or out in path.parents:
        return None, "This is the output folder. Choose the folder that holds the input sub-folders."
    return path, ""


def _read_subfolder(sub: Path) -> Entry:
    entry = Entry(doc_id=sub.name, source_dir=str(sub))
    if len(sub.name) > MAX_ID_LENGTH:
        entry.state, entry.note = PROBLEM, "the sub-folder name is longer than 200 characters"
        return entry
    try:
        files = [f for f in sub.iterdir() if f.is_file() and not f.name.startswith(".") and f.name.lower() not in IGNORED_FILES]
    except OSError as exc:
        entry.state, entry.note = PROBLEM, f"cannot be read ({exc.strerror or exc})"
        return entry
    images = sorted(f for f in files if f.suffix.lower() in settings.IMAGE_EXTENSIONS)
    texts = sorted(f for f in files if f.suffix.lower() in settings.TEXT_EXTENSIONS)
    if len(images) != 1 or len(texts) != 1:
        parts = []
        if not images:
            parts.append("no image")
        elif len(images) > 1:
            parts.append(f"{len(images)} images, expected one")
        if not texts:
            parts.append("no .txt file")
        elif len(texts) > 1:
            parts.append(f"{len(texts)} .txt files, expected one")
        entry.state, entry.note = PROBLEM, "; ".join(parts)
        return entry
    image, text = images[0], texts[0]
    entry.image_name, entry.text_name = image.name, text.name
    try:
        if image.stat().st_size == 0 or not _looks_like_image(image):
            entry.state, entry.note = PROBLEM, f"{image.name} is not a readable JPEG or PNG image"
            return entry
        if text.stat().st_size > MAX_TEXT_BYTES:
            entry.state, entry.note = PROBLEM, f"{text.name} is larger than 2 MB"
            return entry
        entry.model_bytes = text.read_bytes()
        entry.image_sha256 = sha256_file(image)
    except OSError as exc:
        entry.state, entry.note = PROBLEM, f"cannot be read ({exc.strerror or exc})"
        return entry
    try:
        entry.model_text = decode_model_text(entry.model_bytes)
    except UnicodeDecodeError:
        entry.state, entry.note = PROBLEM, f"{text.name} is not UTF-8 text"
        return entry
    if "\x00" in entry.model_text:
        entry.state, entry.note = PROBLEM, f"{text.name} is not a text file"
        return entry
    entry.text_sha256 = sha256_bytes(entry.model_bytes)
    if not entry.model_text.strip():
        entry.note = "the model's verbatim is empty"
    return entry


def scan(folder: str) -> ScanResult:
    """Look at the folder and say what loading it would do. Changes nothing."""
    path, error = _check_folder(folder)
    result = ScanResult(folder=str(path) if path else (folder or "").strip(), error=error)
    if error:
        return result
    try:
        children = sorted(path.iterdir(), key=lambda p: natural_key(p.name))
    except OSError as exc:
        result.error = f"This folder cannot be read: {exc.strerror or exc}."
        return result
    subfolders = [c for c in children if c.is_dir() and not c.name.startswith(".")]
    result.loose_files = sum(1 for c in children if c.is_file() and not c.name.startswith("."))
    if not subfolders:
        result.error = ("No sub-folders found here. Each document must be in its own sub-folder, "
                        "with one image and one .txt file.")
        return result

    result.entries = [_read_subfolder(sub) for sub in subfolders]

    known_ids = {d["doc_id"]: d for d in Document.objects.filter(doc_id__in=[e.doc_id for e in result.entries])
                 .values("doc_id", "image_sha256", "text_sha256")}
    hashes = [e.image_sha256 for e in result.entries if e.image_sha256]
    known_images = dict(Document.objects.filter(image_sha256__in=hashes).values_list("image_sha256", "doc_id"))
    seen_in_scan = {}
    for e in result.entries:
        if e.state == PROBLEM:
            continue
        known = known_ids.get(e.doc_id)
        if known:
            if known["image_sha256"] == e.image_sha256 and known["text_sha256"] == e.text_sha256:
                e.state, e.note = LOADED, ""
            else:
                e.state, e.note = PROBLEM, "a different document with this ID is already loaded"
            continue
        other = known_images.get(e.image_sha256) or seen_in_scan.get(e.image_sha256)
        if other:
            e.state, e.note = PROBLEM, f"same image as {other}: duplicate, left out"
            continue
        seen_in_scan[e.image_sha256] = e.doc_id
    return result


def load(folder: str, user=None) -> ScanResult:
    """Scan again and register every new sub-folder as an unassigned document."""
    result = scan(folder)
    if result.error:
        return result
    new = result.new
    if new:
        try:
            with transaction.atomic():
                for e in new:
                    Document.objects.create(
                        doc_id=e.doc_id, source_dir=e.source_dir, image_name=e.image_name, text_name=e.text_name,
                        image_sha256=e.image_sha256, text_sha256=e.text_sha256,
                        model_bytes=e.model_bytes, model_text=e.model_text)
                Event.objects.create(user=user, action="load", detail=f"{len(new)} new from {result.folder}"[:300])
        except IntegrityError:
            # someone else loaded the same sub-folders a moment ago: nothing was added by this call
            result.error = "These documents were loaded by someone else a moment ago. Scan again."
            return result
    log.info("load folder=%s new=%d already=%d problems=%d", result.folder, len(new), result.count(LOADED), len(result.problems))
    return result
