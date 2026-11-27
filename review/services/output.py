"""The reviewer's folder on disk: output/<site>/<reviewer>/<id>/.

<site> is the site name of this installation, given once at the first start. Installations do not know
each other, so two of them can both have a "Reviewer1"; the site name keeps their output apart when it
is collected in one place.

While the document is being edited (or is skipped):

    model_verbatim.txt                        the model's verbatim, byte for byte as it was loaded
    annotated_intermediate_verbatim.txt       the reviewer's text as last saved
    annotated_intermediate_verbatim.txt.bak   the text of the save before that one

After submit:

    model_verbatim.txt
    annotated_submitted_verbatim.txt          the reviewer's final text: the ground truth
    review_info.json                          who, when assigned, when submitted (no document text)

So the file name says where the document stands: "intermediate" is in progress, "submitted" is final.

Every file is written under a temporary name and renamed into place, so a file is either complete or
absent. A folder that already holds a submitted document, or another document, is never written into.
"""
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from django.conf import settings


class OutputError(Exception):
    """The output folder could not be written."""


class OutputExists(OutputError):
    """The output folder already holds finished work, or another document."""


def reviewer_folder_name(user) -> str:
    """Folder name for a reviewer: the user name, made safe for a file system."""
    name = user.get_username()
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name).lstrip(".")
    if not safe or safe != name:
        safe = f"{safe or 'reviewer'}_u{user.pk}"      # stays unique after cleaning
    return safe


def site_name() -> str:
    """The site name of this installation, or "" while the administrator has not given one."""
    from review.models import Installation
    return Installation.objects.values_list("site_name", flat=True).first() or ""


def site_dir() -> Path:
    name = site_name()
    if not name:
        raise OutputError("This installation has no site name yet. The administrator gives it at sign-in.")
    return Path(settings.OUTPUT_DIR) / name


def reviewer_dir(user) -> Path:
    return site_dir() / reviewer_folder_name(user)


def target_dir(user, doc_id: str) -> Path:
    if not doc_id or doc_id in (".", "..") or doc_id.startswith(".") or any(c in doc_id for c in "/\\\x00"):
        raise OutputError(f"'{doc_id}' cannot be used as a folder name.")
    return reviewer_dir(user) / doc_id


# ---------------------------------------------------------------------------- the files in one folder
def model_file(target: Path) -> Path:
    return target / settings.MODEL_FILE_NAME


def working_file(target: Path) -> Path:
    return target / settings.INTERMEDIATE_FILE_NAME


def backup_file(target: Path) -> Path:
    return target / (settings.INTERMEDIATE_FILE_NAME + settings.BACKUP_SUFFIX)


def final_file(target: Path) -> Path:
    return target / settings.ANNOTATED_FILE_NAME


def info_file(target: Path) -> Path:
    return target / settings.INFO_FILE_NAME


def previous_final_files(target: Path):
    """The submitted file under a name an earlier version of this application gave it."""
    return [target / name for name in settings.PREVIOUS_ANNOTATED_FILE_NAMES]


def is_finished(target: Path) -> bool:
    return final_file(target).is_file() or any(p.is_file() for p in previous_final_files(target))


def adopt_previous_name(target: Path) -> bool:
    """Gives a submitted file that still has an earlier name its current name. The content is not touched."""
    final = final_file(target)
    if final.exists():
        return False
    for old in previous_final_files(target):
        if old.is_file():
            os.rename(old, final)
            _fsync_dir(target)
            return True
    return False


# ---------------------------------------------------------------------------- folders from before the site name
def document_folders():
    """Every document folder under output/, in the current layout and in the one before the site name."""
    root = Path(settings.OUTPUT_DIR)
    for pattern in ("*/*", "*/*/*"):
        for p in sorted(root.glob(pattern)):
            if p.is_dir() and model_file(p).is_file():
                yield p


def earlier_reviewer_dirs():
    """Reviewer folders directly in output/, where they were before the site name existed.

    Such a folder is known by its content: its sub-folders are documents. A site folder's are not.
    """
    root = Path(settings.OUTPUT_DIR)
    if not root.is_dir():
        return []
    found = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if any(model_file(d).is_file() for d in folder.iterdir() if d.is_dir()):
            found.append(folder)
    return found


def move_into_site():
    """Moves the reviewer folders of the earlier layout into the site folder. Content is not touched.

    Returns (number of document folders moved, problems). A document folder whose place in the site
    folder is already taken is left where it is and reported.
    """
    site = site_dir()
    moved, problems = 0, []
    for old in earlier_reviewer_dirs():
        if old.name.lower() == site.name.lower():
            continue
        new = site / old.name
        try:
            site.mkdir(parents=True, exist_ok=True)
            for doc_folder in sorted(p for p in old.iterdir() if p.is_dir()):
                if (new / doc_folder.name).exists():
                    problems.append(f"{doc_folder} was not moved: {new / doc_folder.name} already exists")
                    continue
                new.mkdir(exist_ok=True)
                os.rename(doc_folder, new / doc_folder.name)
                moved += 1
            _fsync_dir(new)
            if not any(old.iterdir()):
                old.rmdir()
            _fsync_dir(site)
        except OSError as exc:
            problems.append(f"{old} could not be moved into {site} ({exc.strerror or exc})")
    return moved, problems


# ---------------------------------------------------------------------------- small helpers
def _atomic_write(path: Path, data: bytes) -> None:
    """The file appears complete or not at all; an existing file is replaced in one step."""
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _fsync_dir(path: Path) -> None:
    """Makes renames inside the folder durable. Not every file system supports it; that is fine."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prepare(target: Path, model_bytes: bytes) -> None:
    """The folder exists, belongs to this document, and holds no submitted work."""
    target.mkdir(parents=True, exist_ok=True)
    if is_finished(target):
        raise OutputExists(f"{target} already holds a submitted document; it was not overwritten.")
    model = model_file(target)
    if model.exists():
        if model.read_bytes() != model_bytes:
            raise OutputExists(f"{target} holds another document; it was not overwritten.")
    else:
        _atomic_write(model, model_bytes)


def _write_info(target: Path, info: dict) -> None:
    """review_info.json: the given facts plus a fingerprint of the two text files as they are on disk."""
    data = dict(info)
    data["model_verbatim_sha256"] = _sha256(model_file(target).read_bytes())
    data["annotated_verbatim_sha256"] = _sha256(final_file(target).read_bytes())
    _atomic_write(info_file(target), (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


# ---------------------------------------------------------------------------- while editing
def save_working(target: Path, model_bytes: bytes, model_text: str, text: str) -> None:
    """Writes the reviewer's text as the intermediate file and keeps the text before it as .bak.

    The very first save has no earlier save; its .bak is the text the editor started from, which is
    the model's verbatim.
    """
    try:
        _prepare(target, model_bytes)
        work, bak = working_file(target), backup_file(target)
        new = text.encode("utf-8")
        if work.exists():
            old = work.read_bytes()
            if old == new:
                return                                  # already on disk
        else:
            old = model_text.encode("utf-8")
        _atomic_write(bak, old)
        _atomic_write(work, new)
        _fsync_dir(target)
    except OutputError:
        raise
    except OSError as exc:
        raise OutputError(f"The text could not be written to {target} ({exc.strerror or exc}).") from exc


# ---------------------------------------------------------------------------- submit
def finalize(target: Path, model_bytes: bytes, text: str, info: dict) -> None:
    """Turns the folder into finished work: the intermediate file gets its final name, review_info.json
    is written and the .bak is deleted. On failure the folder is put back as it was."""
    work, final = working_file(target), final_file(target)
    renamed = False
    try:
        _prepare(target, model_bytes)
        new = text.encode("utf-8")
        if not work.exists() or work.read_bytes() != new:
            _atomic_write(work, new)
        os.rename(work, final)
        renamed = True
        _write_info(target, info)
        try:
            backup_file(target).unlink()
        except FileNotFoundError:
            pass
        _fsync_dir(target)
        _fsync_dir(target.parent)
    except OutputError:
        raise
    except OSError as exc:
        if renamed:
            unfinalize(target)
        raise OutputError(f"The output files could not be written ({exc.strerror or exc}).") from exc


def unfinalize(target: Path) -> None:
    """Undoes finalize() when the database did not record the submit."""
    try:
        if final_file(target).exists():
            os.replace(final_file(target), working_file(target))
        if info_file(target).exists():
            info_file(target).unlink()
    except OSError:
        pass


def write_info(target: Path, info: dict) -> None:
    """Writes review_info.json into a folder that is already finished (used when it is missing)."""
    try:
        _write_info(target, info)
    except OSError as exc:
        raise OutputError(f"{settings.INFO_FILE_NAME} could not be written to {target} ({exc.strerror or exc}).") from exc


# ---------------------------------------------------------------------------- reset by the administrator
def set_aside(user, doc_id: str, stamp: str) -> str:
    """Moves a reviewer's unfinished folder of one document out of the output, to
    set_aside/<reviewer>/<id>_<stamp>/. Returns the new place, or "" when the reviewer had no folder.

    Used when the administrator resets a skipped document. A submitted folder is never moved.
    """
    target = target_dir(user, doc_id)
    if not target.is_dir():
        return ""
    if is_finished(target):
        raise OutputExists(f"{target} holds a submitted document; it was not moved.")
    kept = Path(settings.SET_ASIDE_DIR) / reviewer_folder_name(user) / f"{doc_id}_{stamp}"
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        if kept.exists():
            raise OutputExists(f"{kept} already exists; nothing was moved.")
        os.rename(target, kept)
        _fsync_dir(target.parent)
        _fsync_dir(kept.parent)
    except OSError as exc:
        raise OutputError(f"The reviewer's unfinished files could not be moved out of {target} ({exc.strerror or exc}).") from exc
    return str(kept)


# ---------------------------------------------------------------------------- counting
def count_documents(user) -> int:
    """Finished sub-folders in the reviewer's output folder: those that hold the final file."""
    folder = reviewer_dir(user)
    if not folder.is_dir():
        return 0
    return sum(1 for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".") and is_finished(p))


def count_unfinished(user) -> int:
    """Sub-folders of documents the reviewer has started but not submitted."""
    folder = reviewer_dir(user)
    if not folder.is_dir():
        return 0
    return sum(1 for p in folder.iterdir()
               if p.is_dir() and not p.name.startswith(".") and not is_finished(p) and working_file(p).is_file())
