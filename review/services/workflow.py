"""The reviewer's work: get a document, save the draft, skip, resume, submit.

Rules
  * A document has at most one owner, and keeps that owner. Logging out changes nothing.
  * A reviewer has at most one current document. Documents they skipped stay theirs.
  * A document is handed out only when the reviewer asks for the next one: never by looking at a page,
    and never by Skip or Submit on their own.
  * A draft save must name the revision it started from; an older tab cannot overwrite newer text.
  * Every save also goes to the reviewer's folder on disk, as the intermediate file with its .bak.
    The database stays the authority: when the disk refuses, the text is still saved here.
  * Submitting marks the document SUBMITTED and finishes the output folder, together or not at all.
  * The administrator can reset a skipped document: it goes back to the pool for another reviewer, and
    the reviewer it was taken from is never handed it again.
"""
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from ..models import Document, DocumentReset, Draft, Event, Installation, Review
from . import output

log = logging.getLogger("review")
S = Document.Status


class WorkflowError(Exception):
    """Something the reviewer should be told, in plain words."""


class NotYours(WorkflowError):
    def __init__(self):
        super().__init__("This document is not assigned to you.")


class AlreadySubmitted(WorkflowError):
    def __init__(self):
        super().__init__("This document has already been submitted.")


class Conflict(WorkflowError):
    """The text was saved from somewhere else in the meantime."""
    def __init__(self, revision):
        super().__init__("This document was saved from another tab or window. Reload the page to see the newer text.")
        self.revision = revision


class SkipLimit(WorkflowError):
    def __init__(self, n):
        super().__init__(f"You already have {n} skipped document{'' if n == 1 else 's'}, which is the limit. "
                         "Finish one of them before skipping another.")


class NothingElse(WorkflowError):
    def __init__(self):
        super().__init__("There is no other document to move to: this is the only one left for you.")


class NotSkipped(WorkflowError):
    def __init__(self):
        super().__init__("Only a skipped document can be reset. The reviewer can skip it; then it can be reset here.")


SKIP_LIMIT_MAX = 999


def skip_limit():
    """How many skipped documents a reviewer may hold at one time, or None when there is no limit.
    The administrator switches the limit on and off, and sets the number, on the Settings screen."""
    row = Installation.objects.values_list("skip_limit_on", "skip_limit").first()
    return row[1] if row and row[0] else None


def set_skip_limit(admin, on: bool, number=None) -> None:
    """Switches the skip limit on or off. The number is kept while the limit is off."""
    values = {"skip_limit_on": bool(on)}
    if number is not None:
        number = int(number)
        if not 1 <= number <= SKIP_LIMIT_MAX:
            raise WorkflowError(f"The limit must be a number from 1 to {SKIP_LIMIT_MAX}.")
        values["skip_limit"] = number
    if Installation.objects.update(**values) != 1:
        raise WorkflowError("This installation has no site name yet.")
    limit = skip_limit()
    Event.objects.create(user=admin, action="skip-limit", detail="off" if limit is None else f"on, {limit}")
    log.info("skip-limit by=%s value=%s", admin.get_username(), "off" if limit is None else limit)


def normalise(text: str) -> str:
    """Browsers send CR LF; the stored and written text uses LF only."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _current(user):
    return Document.objects.filter(owner=user, status=S.IN_PROGRESS, skipped_at__isnull=True).first()


def peek_current(user):
    """The reviewer's current document, or None. Looking never hands out a document."""
    return _current(user)


def available_for(user):
    """Unassigned documents this reviewer may be given: all but those that were reset away from them."""
    return Document.objects.filter(status=S.UNASSIGNED).exclude(resets__reviewer=user)


def skipped_documents(user):
    return Document.objects.filter(owner=user, status=S.IN_PROGRESS, skipped_at__isnull=False).order_by("skipped_at", "id")


def _own_open(user, doc_pk) -> Document:
    doc = Document.objects.select_related("draft").filter(pk=doc_pk).first()
    if doc is None or doc.owner_id != user.pk:
        raise NotYours()
    if doc.status != S.IN_PROGRESS:
        raise AlreadySubmitted()
    return doc


def current_document(user):
    """The reviewer's current document; when they have none, hands them the next one.

    This is the "next document" action. Use peek_current() to look without handing anything out.

    Order: the lowest unassigned ID first; when no unassigned document is left, the document they
    skipped longest ago. A document the administrator reset away from this reviewer is passed over.
    Returns None when nothing is left for this reviewer.
    """
    doc = _current(user)
    if doc is not None:
        return doc
    try:
        with transaction.atomic():
            doc = _current(user)                      # looked at again while holding the write lock
            if doc is not None:
                return doc
            now = timezone.now()
            while True:
                candidate = available_for(user).order_by("sort_key", "id").first()
                if candidate is None:
                    break
                taken = Document.objects.filter(pk=candidate.pk, status=S.UNASSIGNED, owner__isnull=True).update(
                    status=S.IN_PROGRESS, owner=user, assigned_at=now)
                if taken == 1:
                    Draft.objects.create(document=candidate, text=candidate.model_text, revision=0)
                    Event.objects.create(user=user, action="assign", doc_id=candidate.doc_id)
                    log.info("assign user=%s doc=%s", user.get_username(), candidate.doc_id)
                    return Document.objects.get(pk=candidate.pk)
            back = skipped_documents(user).first()
            if back is not None:
                Document.objects.filter(pk=back.pk).update(skipped_at=None)
                Event.objects.create(user=user, action="resume", doc_id=back.doc_id, detail="no unassigned documents left")
                return Document.objects.get(pk=back.pk)
            return None
    except IntegrityError:
        # the same reviewer asked from two tabs at once; the other request won
        return _current(user)


def _to_disk(user, doc: Document, text: str) -> str:
    """Writes the working text into the reviewer's folder. Returns "" or, in plain words, what went wrong."""
    try:
        output.save_working(output.target_dir(user, doc.doc_id), bytes(doc.model_bytes), doc.model_text, text)
        return ""
    except output.OutputError as exc:
        log.error("draft not written to disk user=%s doc=%s: %s", user.get_username(), doc.doc_id, exc)
        return str(exc)


def _save(user, doc: Document, text: str, revision, to_disk=True) -> Draft:
    """Saves the text. The returned draft carries file_problem: "" when the folder on disk has it too."""
    draft = doc.draft
    draft.file_problem = ""
    text = normalise(text)
    if text == draft.text:                  # nothing would change, so an older page does no harm
        return draft
    if revision is None or int(revision) != draft.revision:
        raise Conflict(draft.revision)
    updated = Draft.objects.filter(pk=draft.pk, revision=draft.revision).update(
        text=text, revision=draft.revision + 1, saved_at=timezone.now())
    if updated != 1:
        raise Conflict(Draft.objects.get(pk=draft.pk).revision)
    draft = Draft.objects.get(pk=draft.pk)
    # Written while the write lock is held, so two saves cannot reach the disk in the wrong order.
    draft.file_problem = _to_disk(user, doc, text) if to_disk else ""
    return draft


def save_draft(user, doc_pk, text, revision) -> Draft:
    with transaction.atomic():
        return _save(user, _own_open(user, doc_pk), text, revision)


def skip(user, doc_pk, text=None, revision=None, and_next=False) -> str:
    """Put the document aside. It stays with this reviewer, and nothing else is handed out here.

    and_next says the caller will ask for the next document straight afterwards; that makes no sense
    when this is the only document left, so it is refused then.

    Returns "" or, when the text was saved but could not be written to the folder on disk, why.
    """
    with transaction.atomic():
        doc = _own_open(user, doc_pk)
        problem = _save(user, doc, text, revision).file_problem if text is not None else ""
        if doc.skipped_at is not None:
            return problem
        others = skipped_documents(user).count()
        limit = skip_limit()
        if limit is not None and others >= limit:
            raise SkipLimit(limit)
        if and_next and others == 0 and not available_for(user).exists():
            raise NothingElse()
        Document.objects.filter(pk=doc.pk).update(skipped_at=timezone.now())
        Event.objects.create(user=user, action="skip", doc_id=doc.doc_id)
        log.info("skip user=%s doc=%s", user.get_username(), doc.doc_id)
        return problem


def resume(user, doc_pk) -> Document:
    """Make a skipped document the current one. The document that was current becomes skipped."""
    with transaction.atomic():
        doc = _own_open(user, doc_pk)
        if doc.skipped_at is None:
            return doc
        now = timezone.now()
        Document.objects.filter(owner=user, status=S.IN_PROGRESS, skipped_at__isnull=True).update(skipped_at=now)
        Document.objects.filter(pk=doc.pk).update(skipped_at=None)
        Event.objects.create(user=user, action="resume", doc_id=doc.doc_id)
        return Document.objects.get(pk=doc.pk)


def reset_document(admin, doc_pk) -> DocumentReset:
    """The administrator takes a skipped document back from its reviewer.

    The document is UNASSIGNED again, so the next reviewer who asks gets it (lowest ID first), starting
    from the model's verbatim. The reviewer it is taken from is never handed it again. Their unfinished
    files leave their output folder and are kept in set_aside/; their draft in the database is deleted.
    Only a skipped document can be reset: the one a reviewer is working on is left alone.
    """
    with transaction.atomic():
        doc = Document.objects.select_related("owner", "draft").filter(pk=doc_pk).first()
        if doc is None:
            raise WorkflowError("This document does not exist.")
        if doc.status == S.SUBMITTED:
            raise AlreadySubmitted()
        if doc.status != S.IN_PROGRESS or doc.skipped_at is None:
            raise NotSkipped()
        reviewer, now = doc.owner, timezone.now()
        saves = doc.draft.revision if hasattr(doc, "draft") else 0
        record = DocumentReset.objects.create(document=doc, reviewer=reviewer, by=admin, saves=saves)
        Draft.objects.filter(document=doc).delete()
        Document.objects.filter(pk=doc.pk).update(status=S.UNASSIGNED, owner=None, skipped_at=None, assigned_at=None)
        Event.objects.create(user=admin, action="doc-reset", doc_id=doc.doc_id, detail=f"taken back from {reviewer.get_username()}"[:300])
        try:                                            # last: nothing after it can fail but the commit
            kept = output.set_aside(reviewer, doc.doc_id, timezone.localtime(now).strftime("%Y%m%d_%H%M%S"))
        except output.OutputError as exc:
            raise WorkflowError(f"{doc.doc_id} was not reset: {exc}") from exc
        if kept:
            DocumentReset.objects.filter(pk=record.pk).update(kept_dir=kept)
            record.kept_dir = kept
    log.info("doc-reset by=%s doc=%s from=%s saves=%d", admin.get_username(), doc.doc_id, reviewer.get_username(), saves)
    return record


def _iso(moment) -> str:
    return timezone.localtime(moment).isoformat(timespec="seconds")


def review_info(doc: Document, reviewer, changed: bool, saves: int, submitted_at) -> dict:
    """The facts written to review_info.json. No document text."""
    assigned_at = doc.assigned_at or submitted_at
    skips = Event.objects.filter(user=reviewer, action="skip", doc_id=doc.doc_id, at__gte=assigned_at).count()
    return {
        "site": output.site_name(),
        "document_id": doc.doc_id,
        "reviewer": reviewer.get_username(),
        "assigned_at": _iso(assigned_at),
        "submitted_at": _iso(submitted_at),
        "seconds_from_assignment_to_submission": max(0, int((submitted_at - assigned_at).total_seconds())),
        "edited": changed,
        "saves": saves,
        "times_skipped": skips,
    }


def submit(user, doc_pk, text, revision) -> Review:
    """Finish the document: SUBMITTED in the database, and in the reviewer's folder the intermediate
    file becomes annotated_submitted_verbatim.txt, review_info.json is written and the .bak is deleted."""
    written = None
    try:
        with transaction.atomic():
            doc = _own_open(user, doc_pk)
            draft = _save(user, doc, text, revision, to_disk=False)      # finalize() writes this text itself
            now = timezone.now()
            done = Document.objects.filter(pk=doc.pk, owner=user, status=S.IN_PROGRESS).update(
                status=S.SUBMITTED, submitted_at=now, skipped_at=None)
            if done != 1:
                raise AlreadySubmitted()
            target = output.target_dir(user, doc.doc_id)
            changed = draft.text != doc.model_text
            review = Review.objects.create(document=doc, reviewer=user, annotated_text=draft.text,
                                           changed=changed, output_dir=str(target))
            Event.objects.create(user=user, action="submit", doc_id=doc.doc_id)
            info = review_info(doc, user, changed, draft.revision, now)
            output.finalize(target, bytes(doc.model_bytes), draft.text, info)       # last: nothing after it can fail but the commit
            written = target
        log.info("submit user=%s doc=%s", user.get_username(), doc.doc_id)
        return review
    except output.OutputError as exc:
        log.error("submit failed user=%s doc_pk=%s: %s", user.get_username(), doc_pk, exc)
        try:                                # the transaction was rolled back, so keep the text as a draft
            save_draft(user, doc_pk, text, revision)
            kept = " Your text is saved as a draft."
        except WorkflowError:
            kept = ""
        raise WorkflowError(f"Not submitted: {exc}{kept}") from exc
    except BaseException:
        if written is not None:             # the folder was finished but the database did not commit
            output.unfinalize(written)
        raise
