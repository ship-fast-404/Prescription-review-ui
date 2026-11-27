"""Loading: what counts as a document, what is left out, and that nothing is loaded twice."""
from django.test import TestCase

from review.models import Document
from review.services import loader

from .base import DataFolderMixin, make_doc, png


class LoaderTests(DataFolderMixin, TestCase):
    def test_valid_subfolders_become_unassigned_documents(self):
        result = self.load_docs(3)
        self.assertEqual(len(result.new), 3)
        self.assertEqual(Document.objects.count(), 3)
        self.assertEqual(set(Document.objects.values_list("status", flat=True)), {"UNASSIGNED"})
        doc = Document.objects.get(doc_id="rx_001")
        self.assertEqual(bytes(doc.model_bytes), b"Tab. Amlang 5mg\n1-0-1\n")
        self.assertEqual(doc.image_name, "page.png")
        self.assertEqual(doc.text_name, "model.txt")
        self.assertIsNone(doc.owner)

    def test_loading_the_same_folder_twice_adds_nothing(self):
        self.load_docs(3)
        again = loader.load(str(self.input_dir))
        self.assertEqual(len(again.new), 0)
        self.assertEqual(again.count(loader.LOADED), 3)
        self.assertEqual(Document.objects.count(), 3)

    def test_file_names_do_not_matter_only_types(self):
        make_doc(self.input_dir, "a", image_name="IMG_0001.JPG", text_name="whatever.TXT", seed=1)
        (self.input_dir / "a" / "IMG_0001.JPG").write_bytes(b"\xff\xd8\xff\xe0" + b"jpeg-ish")
        make_doc(self.input_dir, "b", image_name="scan.jpeg", text_name="out.txt", seed=2)
        (self.input_dir / "b" / "scan.jpeg").write_bytes(b"\xff\xd8\xff\xe1" + b"other")
        result = loader.load(str(self.input_dir))
        self.assertEqual(len(result.new), 2, [e.note for e in result.entries])

    def test_problem_subfolders_are_reported_and_left_out(self):
        make_doc(self.input_dir, "good", seed=1)
        (self.input_dir / "no_image").mkdir()
        (self.input_dir / "no_image" / "m.txt").write_text("x")
        (self.input_dir / "no_text").mkdir()
        (self.input_dir / "no_text" / "p.png").write_bytes(png(2))
        two = make_doc(self.input_dir, "two_images", seed=3)
        (two / "second.jpg").write_bytes(b"\xff\xd8\xff")
        two_t = make_doc(self.input_dir, "two_texts", seed=4)
        (two_t / "second.txt").write_text("y")
        fake = make_doc(self.input_dir, "fake_image", seed=5)
        (fake / "page.png").write_bytes(b"this is not an image")
        make_doc(self.input_dir, "not_utf8", text=b"\xff\xfe\x00bad", seed=6)
        (self.input_dir / "empty").mkdir()

        result = loader.load(str(self.input_dir))
        notes = {e.doc_id: e.note for e in result.problems}
        self.assertEqual([e.doc_id for e in result.new], ["good"])
        self.assertEqual(Document.objects.count(), 1)
        self.assertIn("no image", notes["no_image"])
        self.assertIn("no .txt", notes["no_text"])
        self.assertIn("2 images", notes["two_images"])
        self.assertIn("2 .txt", notes["two_texts"])
        self.assertIn("not a readable", notes["fake_image"])
        self.assertIn("not UTF-8", notes["not_utf8"])
        self.assertIn("no image", notes["empty"])
        self.assertIn("no .txt", notes["empty"])

    def test_hidden_and_other_files_are_ignored(self):
        sub = make_doc(self.input_dir, "rx_001", seed=1)
        (sub / ".DS_Store").write_bytes(b"x")
        (sub / "Thumbs.db").write_bytes(b"x")
        (sub / "structured_output.json").write_text("{}")
        (self.input_dir / "notes.txt").write_text("loose file")
        (self.input_dir / ".hidden").mkdir()
        result = loader.load(str(self.input_dir))
        self.assertEqual(len(result.new), 1)
        self.assertEqual(result.loose_files, 1)
        self.assertEqual(len(result.entries), 1)

    def test_same_id_with_other_content_is_a_conflict(self):
        self.load_docs(1)
        (self.input_dir / "rx_001" / "model.txt").write_text("changed afterwards")
        result = loader.load(str(self.input_dir))
        self.assertEqual(len(result.new), 0)
        self.assertIn("already loaded", result.problems[0].note)
        self.assertEqual(bytes(Document.objects.get().model_bytes), b"Tab. Amlang 5mg\n1-0-1\n")

    def test_same_image_under_another_id_is_a_duplicate(self):
        make_doc(self.input_dir, "rx_001", seed=9)
        make_doc(self.input_dir, "rx_copy", seed=9)
        result = loader.load(str(self.input_dir))
        self.assertEqual([e.doc_id for e in result.new], ["rx_001"])
        self.assertIn("same image as rx_001", result.problems[0].note)
        other = self.tmp / "second"
        make_doc(other, "rx_again", seed=9)
        result = loader.load(str(other))
        self.assertEqual(len(result.new), 0)
        self.assertIn("same image as rx_001", result.problems[0].note)

    def test_ids_are_ordered_naturally(self):
        for i, name in enumerate(["rx_10", "rx_2", "rx_1"]):
            make_doc(self.input_dir, name, seed=i)
        loader.load(str(self.input_dir))
        self.assertEqual(list(Document.objects.values_list("doc_id", flat=True)), ["rx_1", "rx_2", "rx_10"])

    def test_model_bytes_are_kept_exactly_and_text_is_normalised(self):
        raw = "﻿Tab. A\r\nTab. B\r\n".encode("utf-8")
        make_doc(self.input_dir, "rx_001", text=raw, seed=1)
        loader.load(str(self.input_dir))
        doc = Document.objects.get()
        self.assertEqual(bytes(doc.model_bytes), raw)
        self.assertEqual(doc.model_text, "Tab. A\nTab. B\n")

    def test_empty_model_text_is_loaded_with_a_note(self):
        make_doc(self.input_dir, "rx_001", text="", seed=1)
        result = loader.load(str(self.input_dir))
        self.assertEqual(len(result.new), 1)
        self.assertIn("empty", result.entries[0].note)

    def test_unusable_folders_give_a_plain_error(self):
        self.assertTrue(loader.scan("").error)
        self.assertTrue(loader.scan("relative/path").error)
        self.assertIn("does not exist", loader.scan(str(self.tmp / "nope")).error)
        a_file = self.tmp / "file.txt"
        a_file.write_text("x")
        self.assertIn("not a folder", loader.scan(str(a_file)).error)
        self.assertIn("output folder", loader.scan(str(self.output_root)).error)
        self.assertIn("No sub-folders", loader.scan(str(self.input_dir)).error)
        self.assertEqual(Document.objects.count(), 0)

    def test_scan_changes_nothing(self):
        make_doc(self.input_dir, "rx_001", seed=1)
        result = loader.scan(str(self.input_dir))
        self.assertEqual(len(result.new), 1)
        self.assertEqual(Document.objects.count(), 0)
