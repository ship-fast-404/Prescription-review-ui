"""The reviewer's screens: the dashboard, the workspace, the image, autosave, skip, resume, submit."""
import datetime
import json
import mimetypes

from django.contrib import messages
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .decorators import reviewer_required, reviewer_required_json
from .models import Document, Review
from .services import workflow

S = Document.Status


SUBMITTED_ROWS = 500


def _counts(user):
    return {"submitted": Review.objects.filter(reviewer=user).count(),
            "skipped": workflow.skipped_documents(user).count(),
            "unassigned": workflow.available_for(user).count()}          # those this reviewer may be given


@reviewer_required
@require_GET
def dashboard(request):
    """The reviewer's own work at a glance. Opening this page never hands out a document."""
    user = request.user
    counts = _counts(user)
    current = workflow.peek_current(user)
    skipped = list(workflow.skipped_documents(user).select_related("draft"))
    for doc in ([current] if current else []) + skipped:
        doc.edited = doc.draft.text != doc.model_text
    midnight = timezone.make_aware(datetime.datetime.combine(timezone.localdate(), datetime.time.min))
    reviews = Review.objects.filter(reviewer=user).select_related("document")
    return render(request, "review/dashboard.html", {
        "page": "dashboard", "counts": counts, "current": current, "skipped": skipped,
        "max_skipped": workflow.skip_limit(),
        "submitted_today": reviews.filter(submitted_at__gte=midnight).count(),
        "edited": reviews.filter(changed=True).count(), "unchanged": reviews.filter(changed=False).count(),
        "reviews": reviews[:SUBMITTED_ROWS], "more": max(0, counts["submitted"] - SUBMITTED_ROWS),
        "can_take": counts["unassigned"] > 0,
    })


@reviewer_required
@require_GET
def workspace(request):
    """Shows the reviewer's current document. Opening this page never hands out a document."""
    doc = workflow.peek_current(request.user)
    if doc is None:
        return redirect("dashboard")
    skipped = list(workflow.skipped_documents(request.user))
    counts = _counts(request.user)
    draft = doc.draft
    limit = workflow.skip_limit()                       # None: no limit
    can_skip = limit is None or len(skipped) < limit
    return render(request, "review/workspace.html", {
        "page": "workspace", "counts": counts, "skipped": skipped, "max_skipped": limit,
        "doc": doc, "draft": draft, "can_skip": can_skip,
        "can_skip_next": can_skip and (bool(skipped) or counts["unassigned"] > 0),
        "image_missing": not doc.image_path.is_file(),
        "saved_at": timezone.localtime(draft.saved_at).strftime("%H:%M")})


def _open_next(request):
    """Hands the reviewer their next document and goes to it; to the dashboard when nothing is left."""
    if workflow.current_document(request.user) is None:
        messages.info(request, "No documents are left for you.")
        return redirect("dashboard")
    return redirect("workspace")


@reviewer_required
@require_POST
def next_document(request):
    """The only way a reviewer is given a document, apart from the two "... and next" buttons."""
    return _open_next(request)


@reviewer_required
@require_GET
def image(request, pk):
    """The page image, only for the reviewer who owns the document."""
    doc = Document.objects.filter(pk=pk, owner=request.user).first()
    if doc is None:
        raise Http404("No such document.")
    path = doc.image_path
    if not path.is_file():
        raise Http404("The image file is no longer where it was loaded from.")
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    response = FileResponse(open(path, "rb"), content_type=content_type)
    response["Cache-Control"] = "private, max-age=3600"
    response["Content-Disposition"] = "inline"
    return response


@reviewer_required_json
@require_POST
def save(request):
    """Autosave. The page sends the revision it started from; an older page is refused.

    The body is JSON, or an ordinary form when the browser sends the last save of a closing page.
    """
    try:
        if request.content_type == "application/json":
            data = json.loads(request.body.decode("utf-8"))
        else:
            data = request.POST
        doc_pk, text, revision = int(data["doc"]), data["text"], int(data["revision"])
        if not isinstance(text, str):
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return JsonResponse({"error": "bad_request", "message": "The save request was not understood."}, status=400)
    try:
        draft = workflow.save_draft(request.user, doc_pk, text, revision)
    except workflow.Conflict as exc:
        return JsonResponse({"error": "conflict", "message": str(exc), "revision": exc.revision}, status=409)
    except workflow.AlreadySubmitted as exc:
        return JsonResponse({"error": "submitted", "message": str(exc)}, status=409)
    except workflow.NotYours as exc:
        return JsonResponse({"error": "forbidden", "message": str(exc)}, status=403)
    return JsonResponse({"ok": True, "revision": draft.revision,
                         "saved_at": timezone.localtime(draft.saved_at).strftime("%H:%M"),
                         "on_disk": not draft.file_problem})


@reviewer_required_json
@require_GET
def state(request, pk):
    """What the server holds for this document now. The page asks when it may be showing an older copy."""
    doc = Document.objects.select_related("draft").filter(pk=pk, owner=request.user).first()
    if doc is None:
        return JsonResponse({"error": "forbidden", "message": "This document is not assigned to you."}, status=403)
    draft = doc.draft
    return JsonResponse({"status": doc.status, "revision": draft.revision, "text": draft.text,
                         "saved_at": timezone.localtime(draft.saved_at).strftime("%H:%M")})


def _posted(request):
    try:
        return int(request.POST["doc"]), request.POST.get("text"), int(request.POST.get("revision", ""))
    except (KeyError, ValueError):
        return None


@reviewer_required
@require_POST
def submit(request):
    """Submit. With then=next the next document is opened; otherwise the reviewer stops here."""
    posted = _posted(request)
    if posted is None or posted[1] is None:
        messages.error(request, "The form was incomplete. Nothing was submitted.")
        return redirect("workspace")
    doc_pk, text, revision = posted
    try:
        review = workflow.submit(request.user, doc_pk, text, revision)
    except workflow.WorkflowError as exc:
        messages.error(request, str(exc))
        return redirect("workspace")
    messages.success(request, f"{review.document.doc_id} submitted.")
    if request.POST.get("then") == "next":
        return _open_next(request)
    return redirect("dashboard")


@reviewer_required
@require_POST
def skip(request):
    """Skip. With then=next the next document is opened; otherwise nothing new is handed out."""
    posted = _posted(request)
    if posted is None:
        messages.error(request, "The form was incomplete. Nothing was changed.")
        return redirect("workspace")
    doc_pk, text, revision = posted
    and_next = request.POST.get("then") == "next"
    try:
        problem = workflow.skip(request.user, doc_pk, text, revision, and_next=and_next)
    except workflow.WorkflowError as exc:
        messages.error(request, str(exc))
        return redirect("workspace")
    if problem:
        messages.warning(request, "Your text is saved, but it could not be written to your output folder. Tell the administrator.")
    doc_id = Document.objects.filter(pk=doc_pk).values_list("doc_id", flat=True).first()
    if and_next:
        messages.info(request, f"{doc_id} put aside. It stays yours and is listed under Skipped.")
        return _open_next(request)
    messages.info(request, f"{doc_id} put aside. It stays yours. No new document was given to you.")
    return redirect("dashboard")


@reviewer_required
@require_POST
def resume(request, pk):
    try:
        workflow.resume(request.user, pk)
    except workflow.WorkflowError as exc:
        messages.error(request, str(exc))
    return redirect("workspace")

