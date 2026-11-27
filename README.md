# Rx Verbatim Review

A small web application for checking a model's transcription of handwritten prescriptions.

A reviewer sees the page next to the **model's verbatim**, corrects a copy of that text and submits it.
The corrected text is saved as a separate file, the **annotated verbatim**: the ground truth. The model's
text is never changed.

- Runs on one computer (`127.0.0.1`). No internet is needed after the first start.
- Django 5.2 and SQLite. Nothing else to install.
- One document, one reviewer. Documents are handed out one at a time, on request.
- Every change is saved by itself. Each reviewer has their own output folder.

## Start

Needs Python 3.10 or newer and `bash`. Made and tested on Linux.

```bash
git clone https://github.com/ship-fast-404/Prescription-review-ui.git
cd Prescription-review-ui
bash run.sh              # then open http://127.0.0.1:8000/
```

The first start downloads Django. The first visit asks for a **site name** and the **administrator** account.

To try it with 12 fictional documents:

```bash
python3 tools/make_sample_data.py
```

## Use

| Who | Screen | What it is for |
|---|---|---|
| Administrator | Load data | Scan a folder and load its documents |
| Administrator | Reviewers | Create reviewer accounts |
| Administrator | Progress | See who did how much; **Reset** a skipped document so another reviewer gets it |
| Administrator | Settings | Switch the skip limit on or off and set its number |
| Reviewer | Dashboard | Get the next document; reopen skipped ones |
| Reviewer | Review | Correct the text; **Skip** or **Submit** |

## Data

Everything that is not code is in `RxReviewData/`, which is created at the first start.

```
RxReviewData/
├── input/<id>/                          one image (.jpg, .jpeg, .png) and one .txt file per document
└── output/<site>/<reviewer>/<id>/
    ├── model_verbatim.txt               unchanged copy of the model's text
    ├── annotated_submitted_verbatim.txt the reviewer's corrected text
    └── review_info.json                 who and when; no document text
```

`RxReviewData/` can hold patient documents. It is git-ignored: never commit it or copy it to another computer.

## Tests

```bash
.venv/bin/python manage.py test          # 112 tests
```

## More

- [Reference](docs/REFERENCE.md): every rule, the settings, several installations, where the code is.
- [Architecture in brief](docs/Rx_Verbatim_Review_Updated_Technical_Architecture.pdf): 8 pages, with pictures.
- [Data flow animation](docs/Rx_Verbatim_Review_Data_Flow.webm): 4 minutes, no sound. Download it to watch.

The documents in the pictures and the animation are fictional.
