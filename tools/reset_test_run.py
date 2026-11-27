"""Puts every document back in the pool so a test run can be repeated. FOR TESTING ONLY.

    .venv/bin/python tools/reset_test_run.py --yes

What it does, in this order:
  1. Copies the database and moves the output folders into RxReviewData/_previous_test_<date>_<time>/.
     Nothing is deleted: the finished run can be looked at, or put back by hand, from there.
  2. Clears every review and draft and marks every document UNASSIGNED.
Accounts and loaded documents stay. Never run this on real annotation work you want to keep in place.
"""
import datetime
import os
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "rxreview.settings")


def main():
    if "--yes" not in sys.argv:
        sys.exit(__doc__)
    import django
    django.setup()
    from django.conf import settings
    from django.db import transaction
    from review.models import Document, DocumentReset, Draft, Event, Review

    backup = Path(settings.DATA_DIR) / f"_previous_test_{datetime.datetime.now():%Y%m%d_%H%M%S}"
    (backup / "output").mkdir(parents=True)
    source = sqlite3.connect(settings.DATABASES["default"]["NAME"])
    target = sqlite3.connect(backup / "db.sqlite3")
    source.backup(target)                         # a consistent copy, even while the server is running
    target.close(); source.close()
    moved = []
    for folder in sorted(Path(settings.OUTPUT_DIR).iterdir()):
        shutil.move(str(folder), str(backup / "output" / folder.name))
        moved.append(folder.name)
    if Path(settings.SET_ASIDE_DIR).is_dir():         # unfinished files of documents the administrator reset
        shutil.move(str(settings.SET_ASIDE_DIR), str(backup / "set_aside"))

    with transaction.atomic():
        reviews = Review.objects.count()
        edited = Review.objects.filter(changed=True).count()
        open_docs = Document.objects.filter(status="IN_PROGRESS").count()
        Review.objects.all().delete()
        Draft.objects.all().delete()
        DocumentReset.objects.all().delete()          # so every document can go to any reviewer again
        total = Document.objects.update(status="UNASSIGNED", owner=None, skipped_at=None, assigned_at=None, submitted_at=None)
        Event.objects.create(action="reset", detail=f"test reset: {reviews} reviews cleared, copy in {backup.name}"[:300])

    print(f"Copy of the finished run: {backup}")
    print(f"Cleared: {reviews} submitted ({edited} with edits), {open_docs} in progress. Output folders moved: {moved or 'none'}")
    print(f"All {total} documents are unassigned again. Accounts are unchanged.")


if __name__ == "__main__":
    main()
