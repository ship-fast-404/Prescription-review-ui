"""Brings the reviewers' folders on disk in line with the database. Safe to run at any time.

    .venv/bin/python manage.py sync_output

  * A submitted file that still has an earlier file name is renamed to the current one.
  * Reviewer folders that are still directly in output/ are moved into the site folder.
  * A document in progress whose saved text is not on disk gets its intermediate file (and .bak).
  * A submitted document without review_info.json gets one.
The content of finished work is never changed. Anything that needs a person to look is listed, not touched.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from review.models import Document
from review.services import output, site, workflow


class Command(BaseCommand):
    help = "Writes missing intermediate files and review_info.json files into the output folders."

    def handle(self, *args, **options):
        written, infos, renamed, problems = 0, 0, 0, []

        for target in output.document_folders():              # submitted files that still have an earlier name
            try:
                renamed += output.adopt_previous_name(target)
            except OSError as exc:
                problems.append(f"{target}: the submitted file could not be renamed ({exc.strerror or exc})")
        if renamed:
            self.stdout.write(f"{renamed} submitted file(s) renamed to {settings.ANNOTATED_FILE_NAME}.")

        if not site.name():                                   # only an installation from before the site name
            if get_user_model().objects.exists():             # a brand-new installation gets it at the first start
                self.stdout.write("This installation has no site name yet. The administrator is asked for it at sign-in.")
            for line in problems:
                self.stderr.write(f"Needs a look: {line}")
            return
        moved = site.relocate()
        if moved["moved"]:
            self.stdout.write(f"{moved['moved']} document folder(s) moved into output/{site.name()}/.")
        problems += moved["problems"]

        open_docs = Document.objects.filter(status=Document.Status.IN_PROGRESS, draft__revision__gt=0)
        for doc in open_docs.select_related("owner", "draft"):
            try:
                target = output.target_dir(doc.owner, doc.doc_id)
                work = output.working_file(target)
                if work.is_file() and work.read_bytes() == doc.draft.text.encode("utf-8"):
                    continue
                output.save_working(target, bytes(doc.model_bytes), doc.model_text, doc.draft.text)
                written += 1
            except (output.OutputError, OSError) as exc:
                problems.append(f"{doc.doc_id} (in progress, {doc.owner.get_username()}): {exc}")

        done = Document.objects.filter(status=Document.Status.SUBMITTED)
        for doc in done.select_related("owner", "draft", "review"):
            try:
                target = output.target_dir(doc.owner, doc.doc_id)
                if not output.is_finished(target):
                    problems.append(f"{doc.doc_id} (submitted by {doc.owner.get_username()}): "
                                    f"{output.final_file(target)} is missing")
                    continue
                if output.info_file(target).is_file():
                    continue
                saves = doc.draft.revision if hasattr(doc, "draft") else 0
                info = workflow.review_info(doc, doc.owner, doc.review.changed, saves, doc.submitted_at)
                output.write_info(target, info)
                infos += 1
            except (output.OutputError, OSError) as exc:
                problems.append(f"{doc.doc_id} (submitted by {doc.owner.get_username()}): {exc}")

        if written or infos:
            self.stdout.write(f"Output folders brought up to date: {written} intermediate file(s), "
                              f"{infos} review_info.json file(s) written.")
        for line in problems:
            self.stderr.write(f"Needs a look: {line}")
