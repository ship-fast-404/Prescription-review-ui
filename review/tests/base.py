"""Shared test helpers: a temporary data folder and tiny fictional input documents."""
import shutil
import struct
import tempfile
import zlib
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings

User = get_user_model()
PASSWORD = "correct-horse-battery"


def png(seed: int = 0) -> bytes:
    """A valid 1x1 PNG whose content depends on the seed, so every document has a different image."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    pixel = bytes([seed % 256, (seed // 256) % 256, 77])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + pixel)) + chunk(b"IEND", b""))


def make_doc(folder: Path, doc_id: str, text="Tab. Amlang 5mg\n1-0-1\n", seed=None, image_name="page.png", text_name="model.txt"):
    sub = folder / doc_id
    sub.mkdir(parents=True)
    (sub / image_name).write_bytes(png(abs(hash(doc_id)) % 60000 if seed is None else seed))
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    (sub / text_name).write_bytes(data)
    return sub


class DataFolderMixin:
    """Gives every test its own input/ and output/ folders, and an installation named SITE.

    output_root is output/; output_dir is output/<site>/, the folder that holds the reviewers' folders.
    A test class that needs an installation without a site name sets SITE = "".
    """
    SITE = "test-site"

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="rxreview-test-"))
        self.input_dir = self.tmp / "input"
        self.output_root = self.tmp / "output"
        self.output_dir = self.output_root / (self.SITE or "no-site-yet")
        self.input_dir.mkdir()
        self.output_root.mkdir()
        self._override = override_settings(DATA_DIR=self.tmp, INPUT_DIR=self.input_dir, OUTPUT_DIR=self.output_root,
                                           SET_ASIDE_DIR=self.tmp / "set_aside")
        self._override.enable()
        cache.clear()
        if self.SITE:
            from review.models import Installation
            Installation.objects.create(pk=1, site_name=self.SITE)

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def reviewer(self, name):
        return User.objects.create_user(username=name, password=PASSWORD)

    def admin(self, name="admin"):
        return User.objects.create_superuser(username=name, password=PASSWORD)

    def load_docs(self, n, text="Tab. Amlang 5mg\n1-0-1\n"):
        from review.services import loader
        for i in range(1, n + 1):
            make_doc(self.input_dir, f"rx_{i:03d}", text=text, seed=i)
        result = loader.load(str(self.input_dir))
        assert not result.error, result.error
        return result
