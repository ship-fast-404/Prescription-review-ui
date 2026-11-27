"""What the database stores.

Document   one sub-folder of the input: an image and the model's verbatim. It has at most one owner.
Draft      the reviewer's text while they are editing. One per document.
Review     the submitted, final text. One per document.
Event      a small log of who did what, without any document text.
Installation   the site name of this installation and its settings (the skip limit). At most one row.
DocumentReset  the administrator took a skipped document back from a reviewer; they never get it again.

Users are Django's own. An administrator is a user with ``is_staff``; everyone else is a reviewer.
"""
import re

from django.conf import settings
from django.db import models
from django.db.models import Q


def natural_key(text: str) -> str:
    """Sort key that puts rx_2 before rx_10: every run of digits is zero-padded."""
    return re.sub(r"\d+", lambda m: m.group().zfill(12), text.lower())


class Document(models.Model):
    class Status(models.TextChoices):
        UNASSIGNED = "UNASSIGNED", "Unassigned"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        SUBMITTED = "SUBMITTED", "Submitted"

    doc_id = models.CharField(max_length=200, unique=True, help_text="Name of the input sub-folder.")
    sort_key = models.CharField(max_length=400, db_index=True, editable=False)

    # where the files are (they are read in place and never changed)
    source_dir = models.CharField(max_length=1000)
    image_name = models.CharField(max_length=255)
    text_name = models.CharField(max_length=255)
    image_sha256 = models.CharField(max_length=64, db_index=True)
    text_sha256 = models.CharField(max_length=64)

    # the exact bytes of the model's verbatim at load time: the output copy is written from these
    model_bytes = models.BinaryField()
    model_text = models.TextField(help_text="model_bytes decoded, for display and as the editor's starting text.")

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UNASSIGNED, db_index=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                              related_name="documents")
    skipped_at = models.DateTimeField(null=True, blank=True, help_text="Set while the owner has put it aside.")

    loaded_at = models.DateTimeField(auto_now_add=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["sort_key", "id"]
        constraints = [
            # a reviewer works on one document at a time; the others they hold are "skipped"
            models.UniqueConstraint(fields=["owner"], name="one_current_document_per_reviewer",
                                    condition=Q(status="IN_PROGRESS", skipped_at__isnull=True)),
            # an unassigned document has no owner, any other document has one
            models.CheckConstraint(name="owner_matches_status",
                                   condition=(Q(status="UNASSIGNED", owner__isnull=True)
                                              | (~Q(status="UNASSIGNED") & Q(owner__isnull=False)))),
            models.CheckConstraint(name="only_in_progress_can_be_skipped",
                                   condition=Q(skipped_at__isnull=True) | Q(status="IN_PROGRESS")),
        ]

    def save(self, *args, **kwargs):
        self.sort_key = natural_key(self.doc_id)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.doc_id

    @property
    def image_path(self):
        from pathlib import Path
        return Path(self.source_dir) / self.image_name

    @property
    def is_skipped(self):
        return self.status == self.Status.IN_PROGRESS and self.skipped_at is not None


class Draft(models.Model):
    document = models.OneToOneField(Document, on_delete=models.CASCADE, related_name="draft")
    text = models.TextField(blank=True)
    revision = models.PositiveIntegerField(default=0, help_text="Goes up by one with every save.")
    saved_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"draft of {self.document_id} (rev {self.revision})"


class Review(models.Model):
    document = models.OneToOneField(Document, on_delete=models.PROTECT, related_name="review")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reviews")
    annotated_text = models.TextField(blank=True)
    changed = models.BooleanField(default=False, help_text="True when the annotated text differs from the model's.")
    output_dir = models.CharField(max_length=1000, help_text="Folder the two files were written to.")
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at"]

    def __str__(self):
        return f"review of {self.document_id}"


class Event(models.Model):
    """Who did what and when. Never holds document text."""
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=40, db_index=True)
    doc_id = models.CharField(max_length=200, blank=True)
    detail = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.action} {self.doc_id}"


class Installation(models.Model):
    """The site name of this installation: one row, written once at the first start.

    Every installation runs alone on its own computer and knows nothing of the others. The site name
    is what tells their output apart when it is collected: output/<site>/<reviewer>/<id>/.
    """
    site_name = models.CharField(max_length=40)
    set_at = models.DateTimeField(auto_now_add=True)
    # Set by the administrator on the Settings screen. Off: a reviewer may skip any number of documents.
    skip_limit_on = models.BooleanField(default=False)
    skip_limit = models.PositiveIntegerField(default=5, help_text="Skipped documents a reviewer may hold at one time, when the limit is on.")

    class Meta:
        constraints = [models.CheckConstraint(name="one_installation_row", condition=Q(id=1))]

    def __str__(self):
        return self.site_name


class DocumentReset(models.Model):
    """The administrator took a skipped document back from a reviewer and put it in the pool again.

    The row is also the rule: this reviewer is never handed this document again.
    """
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="resets")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="document_resets")
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(auto_now_add=True)
    saves = models.PositiveIntegerField(default=0, help_text="How many times the reviewer had saved a change.")
    kept_dir = models.CharField(max_length=1000, blank=True, help_text="Where the reviewer's unfinished files were put.")

    class Meta:
        ordering = ["at", "id"]
        constraints = [models.UniqueConstraint(fields=["document", "reviewer"], name="one_reset_per_document_and_reviewer")]

    def __str__(self):
        return f"reset of {self.document_id} from {self.reviewer_id}"
