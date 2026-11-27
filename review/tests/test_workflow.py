"""The four promises: one document one reviewer, work waits, one folder per reviewer, nothing overwritten."""
import json
import threading
from pathlib import Path

from django.conf import settings
from django.db import connections
from django.test import TestCase, TransactionTestCase

from review.models import Document, DocumentReset, Draft, Event, Review
from review.services import output, workflow

from .base import DataFolderMixin


class AssignmentTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(4)

    def test_each_reviewer_gets_a_different_document_in_id_order(self):
        d1 = workflow.current_document(self.r1)
        d2 = workflow.current_document(self.r2)
        self.assertEqual((d1.doc_id, d2.doc_id), ("rx_001", "rx_002"))
        self.assertEqual(d1.owner, self.r1)
        self.assertEqual(d1.status, "IN_PROGRESS")
        self.assertEqual(d1.draft.text, d1.model_text)

    def test_asking_again_returns_the_same_document(self):
        first = workflow.current_document(self.r1)
        for _ in range(3):
            self.assertEqual(workflow.current_document(self.r1).pk, first.pk)
        self.assertEqual(Document.objects.filter(owner=self.r1).count(), 1)

    def test_the_story_r1_leaves_r2_works_r1_comes_back(self):
        d1 = workflow.current_document(self.r1)
        workflow.save_draft(self.r1, d1.pk, "Tab. Amlong 5mg\n1-0-1\n", 0)       # 10:20, R1 logs out
        d2 = workflow.current_document(self.r2)                                    # 10:30, R2 logs in
        self.assertEqual(d2.doc_id, "rx_002")
        workflow.submit(self.r2, d2.pk, d2.draft.text, 0)
        self.assertEqual(workflow.current_document(self.r2).doc_id, "rx_003")
        back = workflow.current_document(self.r1)                                  # 14:00, R1 again
        self.assertEqual(back.doc_id, "rx_001")
        self.assertEqual(back.draft.text, "Tab. Amlong 5mg\n1-0-1\n")

    def test_nothing_left_returns_none(self):
        for user in (self.r1, self.r2):
            for _ in range(2):
                doc = workflow.current_document(user)
                workflow.submit(user, doc.pk, doc.draft.text, doc.draft.revision)
        self.assertIsNone(workflow.current_document(self.r1))
        self.assertEqual(Document.objects.filter(status="SUBMITTED").count(), 4)


class DraftTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.doc = workflow.current_document(self.r1)

    def test_each_save_raises_the_revision(self):
        d = workflow.save_draft(self.r1, self.doc.pk, "one", 0)
        self.assertEqual(d.revision, 1)
        d = workflow.save_draft(self.r1, self.doc.pk, "two", 1)
        self.assertEqual((d.revision, d.text), (2, "two"))

    def test_saving_unchanged_text_changes_nothing(self):
        d = workflow.save_draft(self.r1, self.doc.pk, self.doc.model_text, 0)
        self.assertEqual(d.revision, 0)

    def test_an_older_tab_cannot_overwrite_newer_text(self):
        workflow.save_draft(self.r1, self.doc.pk, "newer text", 0)
        with self.assertRaises(workflow.Conflict) as caught:
            workflow.save_draft(self.r1, self.doc.pk, "older tab", 0)
        self.assertEqual(caught.exception.revision, 1)
        self.assertEqual(Draft.objects.get(document=self.doc).text, "newer text")

    def test_another_reviewer_cannot_save_or_submit_it(self):
        for call in (lambda: workflow.save_draft(self.r2, self.doc.pk, "hijack", 0),
                     lambda: workflow.submit(self.r2, self.doc.pk, "hijack", 0),
                     lambda: workflow.skip(self.r2, self.doc.pk),
                     lambda: workflow.resume(self.r2, self.doc.pk)):
            with self.assertRaises(workflow.NotYours):
                call()
        self.assertEqual(Draft.objects.get(document=self.doc).text, self.doc.model_text)
        self.assertEqual(Document.objects.get(pk=self.doc.pk).owner, self.r1)

    def test_an_older_tab_saving_the_same_text_is_harmless(self):
        workflow.save_draft(self.r1, self.doc.pk, "same text", 0)
        d = workflow.save_draft(self.r1, self.doc.pk, "same text", 0)        # e.g. the closing page's last save, sent twice
        self.assertEqual((d.revision, d.text), (1, "same text"))

    def test_line_endings_are_stored_as_lf(self):
        d = workflow.save_draft(self.r1, self.doc.pk, "a\r\nb\rc", 0)
        self.assertEqual(d.text, "a\nb\nc")


class SubmitTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.doc = workflow.current_document(self.r1)

    def test_submit_writes_both_files_into_the_reviewers_folder(self):
        review = workflow.submit(self.r1, self.doc.pk, "Tab. Amlong 5mg\r\n1-0-1\r\n", 0)
        folder = self.output_dir / "reviewer1" / "rx_001"
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["annotated_submitted_verbatim.txt", "model_verbatim.txt", "review_info.json"])
        source = (self.input_dir / "rx_001" / "model.txt").read_bytes()
        self.assertEqual((folder / "model_verbatim.txt").read_bytes(), source)               # byte for byte
        self.assertEqual((folder / "annotated_submitted_verbatim.txt").read_bytes(), b"Tab. Amlong 5mg\n1-0-1\n")
        self.assertEqual((self.input_dir / "rx_001" / "model.txt").read_bytes(), source)      # input untouched
        doc = Document.objects.get(pk=self.doc.pk)
        self.assertEqual(doc.status, "SUBMITTED")
        self.assertTrue(review.changed)
        self.assertEqual(review.output_dir, str(folder))
        self.assertFalse(any(p.name.startswith(".tmp") for p in (self.output_dir / "reviewer1").iterdir()))

    def test_unchanged_text_is_recorded_as_unchanged(self):
        review = workflow.submit(self.r1, self.doc.pk, self.doc.model_text, 0)
        self.assertFalse(review.changed)

    def test_a_document_cannot_be_submitted_twice(self):
        workflow.submit(self.r1, self.doc.pk, "final", 0)
        with self.assertRaises(workflow.AlreadySubmitted):
            workflow.submit(self.r1, self.doc.pk, "again", 1)
        with self.assertRaises(workflow.AlreadySubmitted):
            workflow.save_draft(self.r1, self.doc.pk, "again", 1)
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual((self.output_dir / "reviewer1" / "rx_001" / "annotated_submitted_verbatim.txt").read_text(), "final")

    def test_a_stale_tab_cannot_submit(self):
        workflow.save_draft(self.r1, self.doc.pk, "newer", 0)
        with self.assertRaises(workflow.Conflict):
            workflow.submit(self.r1, self.doc.pk, "stale", 0)
        self.assertEqual(Document.objects.get(pk=self.doc.pk).status, "IN_PROGRESS")
        folder = self.output_dir / "reviewer1" / "rx_001"
        self.assertFalse((folder / "annotated_submitted_verbatim.txt").exists())
        self.assertEqual((folder / "annotated_intermediate_verbatim.txt").read_text(), "newer")

    def test_an_existing_output_folder_is_never_overwritten(self):
        target = self.output_dir / "reviewer1" / "rx_001"
        target.mkdir(parents=True)
        (target / "annotated_submitted_verbatim.txt").write_text("someone else's work")
        with self.assertRaises(workflow.WorkflowError) as caught:
            workflow.submit(self.r1, self.doc.pk, "my text", 0)
        self.assertIn("not overwritten", str(caught.exception))
        self.assertEqual((target / "annotated_submitted_verbatim.txt").read_text(), "someone else's work")
        doc = Document.objects.get(pk=self.doc.pk)
        self.assertEqual(doc.status, "IN_PROGRESS")                      # nothing counted
        self.assertEqual(Review.objects.count(), 0)
        self.assertEqual(doc.draft.text, "my text")                      # and the text is kept as a draft

    def test_each_reviewer_writes_only_into_their_own_folder(self):
        workflow.submit(self.r1, self.doc.pk, "by r1", 0)
        d2 = workflow.current_document(self.r2)
        workflow.submit(self.r2, d2.pk, "by r2", 0)
        self.assertEqual(sorted(p.name for p in self.output_dir.iterdir()), ["reviewer1", "reviewer2"])
        self.assertEqual([p.name for p in (self.output_dir / "reviewer1").iterdir()], ["rx_001"])
        self.assertEqual([p.name for p in (self.output_dir / "reviewer2").iterdir()], ["rx_002"])
        self.assertEqual(output.count_documents(self.r1), 1)

    def test_awkward_user_names_get_a_safe_unique_folder(self):
        odd = self.reviewer("a@b.c d")
        self.assertEqual(output.reviewer_folder_name(odd), f"a_b.c_d_u{odd.pk}")
        self.assertEqual(output.reviewer_folder_name(self.r1), "reviewer1")
        dots = self.reviewer("..")
        self.assertEqual(output.reviewer_folder_name(dots), f"reviewer_u{dots.pk}")


class FilesOnDiskTests(DataFolderMixin, TestCase):
    """Every save reaches the reviewer's folder; submit turns the folder into finished work."""
    WORK, BAK, FINAL, INFO = ("annotated_intermediate_verbatim.txt", "annotated_intermediate_verbatim.txt.bak",
                              "annotated_submitted_verbatim.txt", "review_info.json")

    def setUp(self):
        super().setUp()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.doc = workflow.current_document(self.r1)
        self.folder = self.output_dir / "reviewer1" / "rx_001"

    def names(self, folder=None):
        return sorted(p.name for p in (folder or self.folder).iterdir())

    def test_nothing_is_written_before_the_first_change(self):
        self.assertFalse(self.folder.exists())
        workflow.save_draft(self.r1, self.doc.pk, self.doc.model_text, 0)          # same text: not a change
        workflow.skip(self.r1, self.doc.pk, self.doc.model_text, 0)
        self.assertFalse(self.folder.exists())

    def test_the_first_save_writes_the_intermediate_file_and_its_bak(self):
        draft = workflow.save_draft(self.r1, self.doc.pk, "first\r\nline", 0)
        self.assertEqual(draft.file_problem, "")
        self.assertEqual(self.names(), [self.WORK, self.BAK, "model_verbatim.txt"])
        self.assertEqual((self.folder / self.WORK).read_bytes(), b"first\nline")
        self.assertEqual((self.folder / self.BAK).read_text(), self.doc.model_text)        # what the editor started from
        self.assertEqual((self.folder / "model_verbatim.txt").read_bytes(), (self.input_dir / "rx_001" / "model.txt").read_bytes())

    def test_the_bak_is_always_the_save_before_the_last_one(self):
        workflow.save_draft(self.r1, self.doc.pk, "one", 0)
        workflow.save_draft(self.r1, self.doc.pk, "two", 1)
        workflow.save_draft(self.r1, self.doc.pk, "three", 2)
        self.assertEqual((self.folder / self.WORK).read_text(), "three")
        self.assertEqual((self.folder / self.BAK).read_text(), "two")
        workflow.save_draft(self.r1, self.doc.pk, "three", 0)                              # an older tab, same text
        self.assertEqual((self.folder / self.BAK).read_text(), "two")
        self.assertEqual(self.names(), [self.WORK, self.BAK, "model_verbatim.txt"])        # no temporary files left

    def test_skip_writes_the_text_and_resume_continues_from_it(self):
        workflow.skip(self.r1, self.doc.pk, "half done", 0)
        self.assertEqual((self.folder / self.WORK).read_text(), "half done")
        workflow.current_document(self.r1)                                                 # rx_002 becomes current
        doc = workflow.resume(self.r1, self.doc.pk)
        self.assertEqual(doc.draft.text, "half done")
        workflow.save_draft(self.r1, doc.pk, "all done", 1)
        self.assertEqual((self.folder / self.WORK).read_text(), "all done")
        self.assertEqual((self.folder / self.BAK).read_text(), "half done")

    def test_submit_renames_the_intermediate_file_and_deletes_the_bak(self):
        workflow.save_draft(self.r1, self.doc.pk, "one", 0)
        workflow.save_draft(self.r1, self.doc.pk, "two", 1)
        workflow.submit(self.r1, self.doc.pk, "final text\n", 2)
        self.assertEqual(self.names(), [self.FINAL, "model_verbatim.txt", self.INFO])
        self.assertEqual((self.folder / self.FINAL).read_bytes(), b"final text\n")

    def test_submit_without_any_earlier_save_also_works(self):
        workflow.submit(self.r1, self.doc.pk, self.doc.model_text, 0)
        self.assertEqual(self.names(), [self.FINAL, "model_verbatim.txt", self.INFO])
        self.assertEqual((self.folder / self.FINAL).read_text(), self.doc.model_text)

    def test_review_info_json_records_who_and_when_without_any_text(self):
        import datetime, hashlib, json
        workflow.skip(self.r1, self.doc.pk, "Tab. SECRETWORD 5mg", 0)
        workflow.resume(self.r1, self.doc.pk)
        workflow.submit(self.r1, self.doc.pk, "Tab. SECRETWORD 10mg", 1)
        raw = (self.folder / self.INFO).read_text()
        info = json.loads(raw)
        doc = Document.objects.get(pk=self.doc.pk)
        self.assertEqual(sorted(info), ["annotated_verbatim_sha256", "assigned_at", "document_id", "edited", "model_verbatim_sha256",
                                        "reviewer", "saves", "seconds_from_assignment_to_submission", "site", "submitted_at",
                                        "times_skipped"])
        self.assertEqual((info["site"], info["document_id"], info["reviewer"], info["edited"], info["saves"], info["times_skipped"]),
                         (self.SITE, "rx_001", "reviewer1", True, 2, 1))
        self.assertEqual(datetime.datetime.fromisoformat(info["assigned_at"]), doc.assigned_at.replace(microsecond=0))
        self.assertEqual(datetime.datetime.fromisoformat(info["submitted_at"]), doc.submitted_at.replace(microsecond=0))
        self.assertGreaterEqual(info["seconds_from_assignment_to_submission"], 0)
        self.assertEqual(info["annotated_verbatim_sha256"], hashlib.sha256(b"Tab. SECRETWORD 10mg").hexdigest())
        self.assertEqual(info["model_verbatim_sha256"], hashlib.sha256((self.folder / "model_verbatim.txt").read_bytes()).hexdigest())
        self.assertNotIn("SECRETWORD", raw)

    def test_only_finished_folders_are_counted(self):
        workflow.skip(self.r1, self.doc.pk, "started", 0)
        second = workflow.current_document(self.r1)
        self.assertEqual((output.count_documents(self.r1), output.count_unfinished(self.r1)), (0, 1))
        workflow.submit(self.r1, second.pk, "done", 0)
        self.assertEqual((output.count_documents(self.r1), output.count_unfinished(self.r1)), (1, 1))

    def test_reviewers_never_write_into_each_others_folders(self):
        other = workflow.current_document(self.r2)
        workflow.save_draft(self.r1, self.doc.pk, "by r1", 0)
        workflow.save_draft(self.r2, other.pk, "by r2", 0)
        self.assertEqual([p.name for p in (self.output_dir / "reviewer1").iterdir()], ["rx_001"])
        self.assertEqual([p.name for p in (self.output_dir / "reviewer2").iterdir()], ["rx_002"])
        self.assertEqual((self.output_dir / "reviewer2" / "rx_002" / self.WORK).read_text(), "by r2")

    def test_when_the_disk_refuses_the_text_is_still_saved_in_the_database(self):
        self.folder.mkdir(parents=True)
        (self.folder / self.FINAL).write_text("someone else's work")
        draft = workflow.save_draft(self.r1, self.doc.pk, "my text", 0)
        self.assertIn("not overwritten", draft.file_problem)
        self.assertEqual(Draft.objects.get(document=self.doc).text, "my text")
        self.assertEqual(self.names(), [self.FINAL])                                      # the folder was left alone
        self.assertIn("not overwritten", workflow.skip(self.r1, self.doc.pk, "my text 2", 1))

    def test_a_folder_of_another_document_is_not_written_into(self):
        self.folder.mkdir(parents=True)
        (self.folder / "model_verbatim.txt").write_text("a different prescription")
        self.assertIn("another document", workflow.save_draft(self.r1, self.doc.pk, "my text", 0).file_problem)
        with self.assertRaises(workflow.WorkflowError):
            workflow.submit(self.r1, self.doc.pk, "my text", 1)
        self.assertEqual(self.names(), ["model_verbatim.txt"])
        self.assertEqual(Document.objects.get(pk=self.doc.pk).status, "IN_PROGRESS")

    def test_a_failed_submit_leaves_the_folder_as_it_was(self):
        from unittest import mock
        workflow.save_draft(self.r1, self.doc.pk, "one", 0)
        with mock.patch.object(output, "_write_info", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(workflow.WorkflowError) as caught:
                workflow.submit(self.r1, self.doc.pk, "two", 1)
        self.assertIn("Not submitted", str(caught.exception))
        self.assertEqual(Document.objects.get(pk=self.doc.pk).status, "IN_PROGRESS")
        self.assertEqual(Review.objects.count(), 0)
        self.assertFalse((self.folder / self.FINAL).exists())
        self.assertFalse((self.folder / self.INFO).exists())
        self.assertEqual((self.folder / self.WORK).read_text(), "two")                    # the text is kept, as a draft
        self.assertEqual(Draft.objects.get(document=self.doc).text, "two")
        workflow.submit(self.r1, self.doc.pk, "two", 2)                                   # and it can be submitted afterwards
        self.assertEqual(self.names(), [self.FINAL, "model_verbatim.txt", self.INFO])

    def test_sync_output_writes_what_is_missing_and_changes_nothing_else(self):
        import io, shutil
        from django.core.management import call_command
        workflow.skip(self.r1, self.doc.pk, "in progress", 0)
        second = workflow.current_document(self.r1)
        workflow.submit(self.r1, second.pk, "finished", 0)
        done = self.output_dir / "reviewer1" / "rx_002"
        shutil.rmtree(self.folder)                                                         # as if written before this feature
        (done / self.INFO).unlink()
        out, err = io.StringIO(), io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)
        self.assertIn("1 intermediate file(s), 1 review_info.json file(s)", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual((self.folder / self.WORK).read_text(), "in progress")
        self.assertEqual(self.names(done), [self.FINAL, "model_verbatim.txt", self.INFO])
        self.assertEqual((done / self.FINAL).read_text(), "finished")
        out = io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)                               # a second run has nothing to do
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_a_submitted_file_with_the_earlier_name_is_renamed_and_stays_protected(self):
        import io
        from django.core.management import call_command
        workflow.submit(self.r1, self.doc.pk, "finished", 0)
        (self.folder / self.FINAL).rename(self.folder / "annotated_verbatim.txt")          # as an earlier version wrote it
        self.assertEqual(output.count_documents(self.r1), 1)                               # still counted as finished
        with self.assertRaises(output.OutputExists):                                       # and still never written into
            output.save_working(self.folder, bytes(self.doc.model_bytes), self.doc.model_text, "other text")
        before = (self.folder / self.INFO).read_bytes()
        out, err = io.StringIO(), io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)
        self.assertIn("1 submitted file(s) renamed to annotated_submitted_verbatim.txt", out.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.names(), [self.FINAL, "model_verbatim.txt", self.INFO])
        self.assertEqual((self.folder / self.FINAL).read_text(), "finished")
        self.assertEqual((self.folder / self.INFO).read_bytes(), before)
        out = io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)                               # a second run has nothing to do
        self.assertEqual(out.getvalue() + err.getvalue(), "")


class SkipTests(DataFolderMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")

    def test_skip_moves_on_and_the_document_stays_with_its_reviewer(self):
        self.load_docs(3)
        first = workflow.current_document(self.r1)
        workflow.skip(self.r1, first.pk, "half done", 0)
        second = workflow.current_document(self.r1)
        self.assertEqual(second.doc_id, "rx_002")
        first.refresh_from_db()
        self.assertEqual((first.owner, first.status), (self.r1, "IN_PROGRESS"))
        self.assertTrue(first.is_skipped)
        self.assertEqual(first.draft.text, "half done")
        third = workflow.current_document(self.r2)
        self.assertEqual(third.doc_id, "rx_003")                                  # never offered rx_001
        workflow.submit(self.r2, third.pk, "x", 0)
        self.assertIsNone(workflow.current_document(self.r2))                      # rx_001 still belongs to R1

    def test_skip_alone_does_not_hand_out_another_document(self):
        self.load_docs(3)
        first = workflow.current_document(self.r1)
        workflow.skip(self.r1, first.pk)
        self.assertIsNone(workflow.peek_current(self.r1))
        self.assertEqual(Document.objects.filter(owner=self.r1).count(), 1)
        self.assertEqual(Document.objects.filter(status="UNASSIGNED").count(), 2)

    def test_skipped_documents_come_back_when_the_pool_is_empty(self):
        self.load_docs(2)
        a = workflow.current_document(self.r1)
        workflow.skip(self.r1, a.pk)
        b = workflow.current_document(self.r1)
        workflow.submit(self.r1, b.pk, "done", 0)
        back = workflow.current_document(self.r1)
        self.assertEqual(back.pk, a.pk)
        self.assertFalse(back.is_skipped)

    def test_resume_swaps_the_current_document(self):
        self.load_docs(3)
        a = workflow.current_document(self.r1)
        workflow.skip(self.r1, a.pk)
        b = workflow.current_document(self.r1)
        workflow.resume(self.r1, a.pk)
        self.assertEqual(workflow.current_document(self.r1).pk, a.pk)
        b.refresh_from_db()
        self.assertTrue(b.is_skipped)
        self.assertEqual(Document.objects.filter(owner=self.r1, status="IN_PROGRESS", skipped_at__isnull=True).count(), 1)

    def test_the_only_remaining_document_cannot_be_skipped(self):
        self.load_docs(1)
        doc = workflow.current_document(self.r1)
        with self.assertRaises(workflow.NothingElse):
            workflow.skip(self.r1, doc.pk, and_next=True)            # "skip and next" has nowhere to go
        self.assertFalse(Document.objects.get(pk=doc.pk).is_skipped)
        workflow.skip(self.r1, doc.pk)                               # skipping alone is always possible
        self.assertTrue(Document.objects.get(pk=doc.pk).is_skipped)
        self.assertIsNone(workflow.peek_current(self.r1))

    def test_there_is_no_limit_on_skipped_documents_unless_the_administrator_sets_one(self):
        self.load_docs(12)
        self.assertIsNone(workflow.skip_limit())
        for _ in range(10):
            workflow.skip(self.r1, workflow.current_document(self.r1).pk)
        self.assertEqual(workflow.skipped_documents(self.r1).count(), 10)

    def test_the_administrator_can_limit_the_skipped_documents(self):
        boss = self.admin()
        limit = 3
        workflow.set_skip_limit(boss, True, limit)
        self.assertEqual(workflow.skip_limit(), limit)
        self.load_docs(limit + 3)
        for _ in range(limit):
            workflow.skip(self.r1, workflow.current_document(self.r1).pk)
        with self.assertRaises(workflow.SkipLimit):
            workflow.skip(self.r1, workflow.current_document(self.r1).pk)
        self.assertEqual(workflow.skipped_documents(self.r1).count(), limit)
        workflow.skip(self.r2, workflow.current_document(self.r2).pk)              # the limit is per reviewer
        workflow.set_skip_limit(boss, False)                                       # off again: the number is kept
        self.assertIsNone(workflow.skip_limit())
        workflow.skip(self.r1, workflow.current_document(self.r1).pk)
        self.assertEqual(workflow.skipped_documents(self.r1).count(), limit + 1)
        workflow.set_skip_limit(boss, True)                                        # lower than what they hold: nothing is taken away
        self.assertEqual(workflow.skip_limit(), limit)
        self.assertEqual(workflow.skipped_documents(self.r1).count(), limit + 1)
        for bad in (0, -1, 1000):
            with self.assertRaises(workflow.WorkflowError):
                workflow.set_skip_limit(boss, True, bad)
        self.assertEqual(workflow.skip_limit(), limit)
        self.assertEqual([e.detail for e in Event.objects.filter(action="skip-limit").order_by("id")], ["on, 3", "off", "on, 3"])

    def test_a_skipped_document_can_be_submitted(self):
        self.load_docs(2)
        a = workflow.current_document(self.r1)
        workflow.skip(self.r1, a.pk)
        workflow.submit(self.r1, a.pk, "done", 0)
        a.refresh_from_db()
        self.assertEqual((a.status, a.skipped_at), ("SUBMITTED", None))


class ResetTests(DataFolderMixin, TestCase):
    """The administrator takes a skipped document back so that another reviewer gets it."""

    def setUp(self):
        super().setUp()
        self.boss = self.admin()
        self.r1, self.r2 = self.reviewer("reviewer1"), self.reviewer("reviewer2")
        self.load_docs(3)
        self.doc = workflow.current_document(self.r1)                              # rx_001
        workflow.skip(self.r1, self.doc.pk, "R1 half done", 0)

    def test_a_reset_document_goes_to_another_reviewer_and_never_back(self):
        folder = self.output_dir / "reviewer1" / "rx_001"
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        record = workflow.reset_document(self.boss, self.doc.pk)
        self.doc.refresh_from_db()
        self.assertEqual((self.doc.status, self.doc.owner, self.doc.skipped_at, self.doc.assigned_at), ("UNASSIGNED", None, None, None))
        self.assertFalse(Draft.objects.filter(document=self.doc).exists())
        self.assertEqual((record.reviewer, record.by, record.saves), (self.r1, self.boss, 1))
        # R1's unfinished files left the output folder and are kept, unchanged
        self.assertFalse(folder.exists())
        kept = Path(record.kept_dir)
        self.assertEqual(kept.parent, self.tmp / "set_aside" / "reviewer1")
        self.assertEqual({p.name: p.read_bytes() for p in kept.iterdir()}, before)
        # R1 is passed over; R2 gets it first, because it has the lowest ID, and starts from the model's text
        self.assertEqual(workflow.current_document(self.r1).doc_id, "rx_002")
        taken = workflow.current_document(self.r2)
        self.assertEqual(taken.doc_id, "rx_001")
        self.assertEqual((taken.draft.text, taken.draft.revision), (taken.model_text, 0))
        workflow.submit(self.r2, taken.pk, "R2 final", 0)
        done = self.output_dir / "reviewer2" / "rx_001"
        self.assertEqual((done / "annotated_submitted_verbatim.txt").read_text(), "R2 final")
        self.assertEqual(json.loads((done / "review_info.json").read_text())["reviewer"], "reviewer2")
        self.assertEqual(Review.objects.get(document=self.doc).reviewer, self.r2)
        self.assertEqual(Event.objects.filter(action="doc-reset", doc_id="rx_001", user=self.boss).count(), 1)

    def test_only_a_skipped_document_can_be_reset(self):
        current = workflow.current_document(self.r1)                               # rx_002, being worked on
        with self.assertRaises(workflow.NotSkipped):
            workflow.reset_document(self.boss, current.pk)
        unassigned = Document.objects.get(doc_id="rx_003")
        with self.assertRaises(workflow.NotSkipped):
            workflow.reset_document(self.boss, unassigned.pk)
        workflow.submit(self.r1, current.pk, "final", 0)
        with self.assertRaises(workflow.AlreadySubmitted):
            workflow.reset_document(self.boss, current.pk)
        with self.assertRaises(workflow.WorkflowError):
            workflow.reset_document(self.boss, 99999)
        self.assertEqual(DocumentReset.objects.count(), 0)
        self.assertEqual((self.output_dir / "reviewer1" / "rx_002" / "annotated_submitted_verbatim.txt").read_text(), "final")

    def test_a_document_skipped_without_a_change_has_no_files_to_keep(self):
        second = workflow.current_document(self.r1)
        workflow.skip(self.r1, second.pk)
        record = workflow.reset_document(self.boss, second.pk)
        self.assertEqual((record.kept_dir, record.saves), ("", 0))
        self.assertFalse((self.tmp / "set_aside").exists())

    def test_the_first_reviewer_is_not_offered_it_even_when_nothing_else_is_left(self):
        workflow.reset_document(self.boss, self.doc.pk)
        self.assertEqual(workflow.available_for(self.r1).count(), 2)               # rx_002 and rx_003, not rx_001
        self.assertEqual(workflow.available_for(self.r2).count(), 3)
        for _ in range(2):
            d = workflow.current_document(self.r1)
            workflow.submit(self.r1, d.pk, "final", 0)
        self.assertIsNone(workflow.current_document(self.r1))                      # rx_001 is unassigned, but not for R1
        self.assertEqual(Document.objects.get(pk=self.doc.pk).status, "UNASSIGNED")
        self.assertEqual(workflow.current_document(self.r2).doc_id, "rx_001")

    def test_skip_and_next_is_refused_when_only_a_reset_document_is_left(self):
        workflow.reset_document(self.boss, self.doc.pk)
        d = workflow.current_document(self.r1)                                     # rx_002
        workflow.submit(self.r1, d.pk, "final", 0)
        last = workflow.current_document(self.r1)                                  # rx_003
        with self.assertRaises(workflow.NothingElse):
            workflow.skip(self.r1, last.pk, and_next=True)

    def test_a_document_can_be_reset_from_a_second_reviewer_too(self):
        workflow.reset_document(self.boss, self.doc.pk)
        taken = workflow.current_document(self.r2)
        workflow.skip(self.r2, taken.pk, "R2 gave up too", 0)
        workflow.reset_document(self.boss, taken.pk)
        self.assertEqual(sorted(r.reviewer.username for r in DocumentReset.objects.filter(document=self.doc)), ["reviewer1", "reviewer2"])
        self.assertNotEqual(workflow.current_document(self.r2).doc_id, "rx_001")
        r3 = self.reviewer("reviewer3")
        self.assertEqual(workflow.current_document(r3).doc_id, "rx_001")            # a new reviewer can take it

    def test_the_folders_stay_in_line_with_the_database_after_a_reset(self):
        import io
        from django.core.management import call_command
        workflow.reset_document(self.boss, self.doc.pk)
        out, err = io.StringIO(), io.StringIO()
        call_command("sync_output", stdout=out, stderr=err)
        self.assertEqual(out.getvalue() + err.getvalue(), "")
        self.assertFalse((self.output_dir / "reviewer1" / "rx_001").exists())


class ConcurrencyTests(DataFolderMixin, TransactionTestCase):
    """Real threads and a real database file: the same instant, never the same document."""

    def _run(self, jobs):
        errors, barrier = [], threading.Barrier(len(jobs))

        def wrap(job):
            try:
                barrier.wait(timeout=10)
                job()
            except Exception as exc:                 # noqa: BLE001
                errors.append(repr(exc))
            finally:
                connections.close_all()
        threads = [threading.Thread(target=wrap, args=(job,)) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errors, [])

    def test_many_reviewers_at_the_same_instant_get_different_documents(self):
        users = [self.reviewer(f"reviewer{i}") for i in range(1, 9)]
        self.load_docs(8)
        got = {}
        self._run([lambda u=u: got.__setitem__(u.username, workflow.current_document(u).doc_id) for u in users])
        self.assertEqual(len(got), 8)
        self.assertEqual(len(set(got.values())), 8, got)
        self.assertEqual(Document.objects.filter(status="IN_PROGRESS").count(), 8)

    def test_one_reviewer_in_several_tabs_gets_one_document(self):
        user = self.reviewer("reviewer1")
        self.load_docs(5)
        got = []
        self._run([lambda: got.append(workflow.current_document(user).doc_id) for _ in range(6)])
        self.assertEqual(set(got), {"rx_001"})
        self.assertEqual(Document.objects.filter(owner=user).count(), 1)

    def test_a_whole_pool_worked_through_in_parallel_has_no_duplicates(self):
        users = [self.reviewer(f"reviewer{i}") for i in range(1, 5)]
        self.load_docs(24)

        def work(user):
            while True:
                doc = workflow.current_document(user)
                if doc is None:
                    return
                workflow.submit(user, doc.pk, f"checked by {user.username}\n", doc.draft.revision)
        self._run([lambda u=u: work(u) for u in users])

        self.assertEqual(Document.objects.filter(status="SUBMITTED").count(), 24)
        self.assertEqual(Review.objects.count(), 24)
        folders = [p for d in self.output_dir.iterdir() for p in d.iterdir()]
        self.assertEqual(len(folders), 24)
        self.assertEqual(len({p.name for p in folders}), 24)                 # every document in exactly one folder
        for review in Review.objects.select_related("reviewer", "document"):
            text = (self.output_dir / review.reviewer.username / review.document.doc_id / "annotated_submitted_verbatim.txt").read_text()
            self.assertEqual(text, f"checked by {review.reviewer.username}\n")
