"""The site name of this installation.

Each installation runs alone on its own computer, with its own administrator, and knows nothing of the
others. The site name is asked once, at the first start, and after that it is fixed: it is the first
folder of every output path (output/<site>/<reviewer>/<id>/) and it is written into review_info.json.
It is the name that keeps the output of two installations apart when it is collected in one place, so
the person who hands out the installations gives each one a different name.
"""
import logging
import re
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction

from ..models import Event, Installation, Review
from . import output

log = logging.getLogger("review")
SITE_RULE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
SITE_HELP = ("2 to 40 letters, digits, - or _. Different for every installation: it becomes the folder "
             "output/<site name>/. It cannot be changed later.")


class SiteError(Exception):
    """The site name cannot be set, in plain words."""


def name() -> str:
    return output.site_name()


def check(value: str) -> str:
    """The name, cleaned, or SiteError saying what is wrong with it."""
    value = (value or "").strip()
    if not SITE_RULE.match(value):
        raise SiteError("Use 2 to 40 letters, digits, - or _, starting with a letter or a digit.")
    taken = [p.name for p in output.earlier_reviewer_dirs() if p.name.lower() == value.lower()]
    if taken:
        raise SiteError(f"'{taken[0]}' is already the name of a reviewer's output folder. Choose another name.")
    return value


def set_name(value: str, user=None) -> dict:
    """Gives this installation its site name, once. Output folders from before are moved under it."""
    value = check(value)
    try:
        with transaction.atomic():
            if Installation.objects.exists():
                raise SiteError(f"This installation already has the site name '{name()}'. It cannot be changed.")
            Installation.objects.create(pk=1, site_name=value)
            Event.objects.create(user=user, action="site-name", detail=value)
    except IntegrityError as exc:
        raise SiteError("This installation already has a site name. It cannot be changed.") from exc
    log.info("site-name set=%s by=%s", value, user.get_username() if user else "-")
    return relocate()


def relocate() -> dict:
    """Moves output folders of the earlier layout under the site folder and corrects the stored paths.
    Does nothing when there are none. Safe to run again."""
    moved, problems = output.move_into_site()
    paths = 0
    for review in Review.objects.select_related("reviewer", "document"):
        target = output.target_dir(review.reviewer, review.document.doc_id)
        if review.output_dir != str(target) and Path(target).is_dir():
            Review.objects.filter(pk=review.pk).update(output_dir=str(target))
            paths += 1
    if moved or problems:
        log.info("site-relocate moved=%d paths=%d problems=%d", moved, paths, len(problems))
    return {"moved": moved, "paths": paths, "problems": problems}
