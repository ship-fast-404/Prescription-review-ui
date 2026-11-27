# Rx Verbatim Review: reference

A small web application, running on one computer, in which people check and correct a model's
transcription of handwritten prescriptions.

A reviewer sees the page image next to the **model's verbatim**, corrects a copy of that text and submits
it. The corrected text is saved as a separate file, the **annotated verbatim**: the ground truth. The
model's verbatim itself is never changed.

## Start

```bash
bash run.sh            # then open http://127.0.0.1:8000/ in the browser on this computer
bash run.sh 8010       # the same on another port
```

The first start creates the Python environment and installs Django (the only dependency; this needs
internet once). After that the application needs no network at all. Stop it with Ctrl+C; nothing is lost.

On the very first visit the application asks for a **site name** and for the **administrator** account. Then:

1. **Load data**: copy the sub-folders into `RxReviewData/input/` (or paste the path of another folder on
   this computer), press **Scan**, then **Load**.
2. **Reviewers**: create one account per reviewer. More can be added at any time.
3. Each reviewer opens the same address and signs in. They land on their **Dashboard** (what they have submitted,
   their current document, what they skipped) and press **Get the next document** or **Continue** to work.
   **Progress** shows the administrator who has done how much.

To try it without real data, create 12 fictional documents first:

```bash
python3 tools/make_sample_data.py          # writes RxReviewData/input/rx_001 ... rx_012
```

## The data

```
RxReviewData/                         everything that is not code (git-ignored)
├── input/                            the folder the Load data screen offers
│   └── rx_001/                       one sub-folder per document; its name is the document's ID
│       ├── <any name>.jpg|.jpeg|.png exactly one image
│       └── <any name>.txt            exactly one text file: the model's verbatim (UTF-8)
├── output/
│   └── <site>/                       the site name of this installation, given at the first start
│       └── <reviewer>/               one folder per reviewer
│           ├── rx_001/               a submitted document; same ID as the input sub-folder
│           │   ├── model_verbatim.txt                 byte-for-byte copy of the model's verbatim
│           │   ├── annotated_submitted_verbatim.txt   the reviewer's corrected text (UTF-8, LF line ends)
│           │   └── review_info.json                   site, who, when assigned, when submitted (no document text)
│           └── rx_002/               a document still being edited, or skipped after editing
│               ├── model_verbatim.txt
│               ├── annotated_intermediate_verbatim.txt       the reviewer's text as last saved
│               └── annotated_intermediate_verbatim.txt.bak   the text of the save before that one
├── set_aside/                        unfinished files of documents the administrator reset (see Reset below)
├── db.sqlite3                        who owns what, drafts, accounts, the site name
├── secret_key.txt                    created on first start; keep it private
└── rxreview.log                      ids, user names and counts only, never document text
```

- The input files are read where they are. They are never changed and never copied again, so **keep the
  input folder in place** after loading.
- A sub-folder that does not hold exactly one image and one `.txt` file is reported as a problem and left out.
- Loading the same folder again adds nothing. The same image under another ID is refused as a duplicate.
- A sub-folder of `output/<site>/<reviewer>/` is **finished when it holds `annotated_submitted_verbatim.txt`**; the number of
  those is that reviewer's number of submitted documents. Sub-folders with
  `annotated_intermediate_verbatim.txt` are unfinished work.
- A sub-folder appears with the reviewer's first saved change. Every save replaces the intermediate file and
  keeps the save before it as `.bak`. On submit the intermediate file is renamed to
  `annotated_submitted_verbatim.txt`, the `.bak` is deleted and `review_info.json` is written.
- **The file name says where a document stands:** `annotated_intermediate_verbatim.txt` is in progress,
  `annotated_submitted_verbatim.txt` is submitted and final. A folder never holds both. Folders written when
  the submitted file was still called `annotated_verbatim.txt` are renamed at the next start.
- `review_info.json` holds: `site`, `document_id`, `reviewer`, `assigned_at`, `submitted_at` (local time with
  offset), `seconds_from_assignment_to_submission` (elapsed time, not time spent typing), `edited`, `saves`,
  `times_skipped`, and the SHA-256 of the two text files.
- To put the data somewhere else, set `RXREVIEW_DATA_DIR=/path/to/folder` before starting.

## Several installations

Each installation runs alone on its own computer, with its own administrator and reviewers. Installations
do not talk to each other, and the accounts of one do not exist on another.

- **Install the code only.** Copy the application folder without `RxReviewData/` and `.venv/`, then run
  `bash run.sh`. `RxReviewData/` holds the accounts, the secret key and the documents of one installation
  and must never be copied to another.
- **Every installation gets a site name** at its first start, for example `Clinic-North`. It is the first
  folder of the output (`output/<site>/<reviewer>/<id>/`) and is written into `review_info.json`. Two
  installations can both have a `Reviewer1`; the site name keeps their output apart, so the `output/`
  folders of all installations can be copied into one place.
- **Give every installation a different site name.** An installation cannot check this, because it does not
  know the others. The person who hands out the installations decides the names.
- **The site name is fixed** once given. It cannot be changed in the application.
- **Hand out different documents to each installation.** Nothing stops two installations from loading the
  same document; each would then review it.
- An installation that was set up before the site name existed asks its administrator for one at the next
  sign-in. Reviewers cannot work until it is given. The existing folders `output/<reviewer>/` are then moved
  to `output/<site>/<reviewer>/`; their content is not changed, so a `review_info.json` written earlier has
  no `site` entry.
- A forgotten administrator password is reset on that computer:
  `.venv/bin/python manage.py changepassword <user name>`.

## The rules the application keeps

| Rule | How |
|---|---|
| One document, one reviewer | A document is handed out to the first reviewer who needs one and stays theirs. Nobody else can open, save or submit it. |
| Documents are handed out on demand | No batches and no manual assignment. A reviewer gets the lowest unassigned ID, and only when they ask for the next document: with **Get the next document** on the Dashboard, **Skip and next** or **Submit and next**. Opening a page never hands one out. |
| Work waits for its reviewer | The text is saved about 1.5 seconds after typing stops, and before logging out, reloading or closing the tab. Logging out never gives a document away. |
| Every save is also on disk | Each save goes to the database and to `annotated_intermediate_verbatim.txt` in the reviewer's folder. The database is the authority: if the folder cannot be written, the text is still saved, the editor says “Saved, but not in the output folder”, and the next start writes it. |
| Skip | **Skip** puts the current document aside and stops there: no new document is given out. **Skip and next** also opens the next one. Skipped documents stay with their reviewer and can be reopened at any time; when no unassigned document is left, “next” brings back the one skipped longest ago. |
| Submitted is final | **Submit** finishes the output folder, locks the document and stops there; **Submit and next** also opens the next document. The database change and the files happen together or not at all. |
| Nothing is overwritten | A folder that holds a submitted document, or another document, is never written into. An older browser tab cannot overwrite newer text. |
| The administrator does not assign or edit | The administrator loads data, creates accounts and watches progress. |
| The skip limit is the administrator's choice | There is no limit on skipped documents until the administrator sets one. On **Settings** the administrator switches the limit on or off and gives the number (1 to 999) of skipped documents a reviewer may hold at one time. A change applies at once. Turning the limit on, or lowering it, takes no document away: a reviewer who holds more keeps them and cannot skip another until they are below the limit. |
| Reset: a skipped document goes to another reviewer | On **Progress**, under *Documents in progress*, every skipped document has a **Reset** button. The document becomes unassigned, the next reviewer who asks for a document gets it (lowest ID first) and starts from the model's verbatim, and the reviewer it was taken from is never given it again. Their unfinished files are moved from their output folder to `set_aside/<reviewer>/<id>_<time>/`; nothing is deleted. The document a reviewer is working on cannot be reset (they skip it first), and neither can a submitted one. If every reviewer has had it taken back, Progress says so; create another reviewer account. |

## Where the code is

```
run.sh                      start script
manage.py, rxreview/        Django project: settings.py (all settings), urls.py
review/
├── models.py               Document, Draft, Review, Event, Installation (the site name), DocumentReset
├── services/
│   ├── loader.py           scanning a folder and registering documents
│   ├── workflow.py         hand out, save, skip, resume, submit, reset
│   ├── output.py           the files in output/<site>/<reviewer>/<id>/
│   └── site.py             the site name of this installation
├── management/commands/
│   └── sync_output.py      writes missing files, moves and renames folders of earlier versions; run.sh runs it at every start
├── views_auth.py           first-start setup, site name, login
├── views_review.py         reviewer dashboard, workspace and autosave
├── views_manage.py         administrator screens: load data, progress, reviewers, settings
├── decorators.py           who may open what
├── forms.py                account forms, login lock
├── templates/              the pages
├── static/review/          app.css, workspace.js (autosave and image viewer)
└── tests/                  112 tests
tools/make_sample_data.py   fictional sample input
```

## Tests

```bash
.venv/bin/python manage.py test
```

112 tests: the first start and the site name, reset of a skipped document, the skip limit, loading, hand-out order, two or more reviewers asking at the same instant (real threads),
draft conflicts, the intermediate file and its `.bak`, submit and its files, `review_info.json`, skip and
resume, access rules for every screen, and the administrator's pages.

## Settings

All in `rxreview/settings.py`. The ones most likely to be changed:

| Setting | Default | Meaning |
|---|---|---|
| `IMAGE_EXTENSIONS` | .jpg .jpeg .png | what counts as the image |
| `MODEL_FILE_NAME`, `ANNOTATED_FILE_NAME` | model_verbatim.txt, annotated_submitted_verbatim.txt | names of the two text files of a submitted document |
| `INTERMEDIATE_FILE_NAME`, `BACKUP_SUFFIX` | annotated_intermediate_verbatim.txt, .bak | the reviewer's text before submit, and the save before the last one |
| `INFO_FILE_NAME` | review_info.json | written at submit |
| `LOGIN_MAX_FAILURES`, `LOGIN_LOCK_SECONDS` | 5, 300 | wrong passwords before a user name is locked, and for how long |
| `SESSION_COOKIE_AGE` | 12 hours | how long a login lasts |

## Things to know

- **This computer only.** The server listens on `127.0.0.1`. Reviewers use the browser on the same computer,
  one after another or in separate browser profiles. It is not set up to be reached from other computers.
- **Back up `RxReviewData/`.** It holds the database and the output. Copy the whole folder while the
  application is stopped.
- **Passwords** are stored hashed. The administrator can set a new password for a reviewer but cannot read one.
- **Signing in.** The case of the user name does not matter (`reviewer1` is `Reviewer1`); the password is exact. A wrong password says how many tries are left before the user name is locked. A new password set by the administrator ends the lock at once.
- **Changing your own password** (link at the top right) needs the current password. The page always says at the top whether the password was changed or not. The only rule for a new password is 8 characters or more. If a change is refused, the page says why (wrong current password, the two new passwords differ, or too short), and the current password keeps working.
- **Two accounts in one browser.** A browser holds one sign-in at a time, shared by all its tabs. To use two accounts at once, use a private window or a second browser.
- **The log** (`rxreview.log`) records password changes, refused changes and wrong sign-ins by user name. It never holds a password.
- **The data folder is sensitive.** It can hold patient documents. It is git-ignored; keep it out of
  cloud-synchronised folders.
- `/admin/` is Django's own administration site: a read-only view of every table, for looking things up.
