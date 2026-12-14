# Catalogue Extraction

Extracts structured artwork metadata from scanned exhibition catalogue PDFs, using OCR and a local LLM via Ollama. There are two notebooks, for two kinds of catalogue:

| The catalogue is… | Notebook | Output |
|---|---|---|
| captions and works lists set apart from running text (a modern exhibition catalogue) | `catalogue-ocr-llm-extraction.ipynb` | a CSV in the project's three data models (Item in Exhibition, Artist, Exhibition) |
| a numbered list of entries, with illustrations whose captions repeat an entry's number (a 19th-century illustrated catalogue) | `illustrated-list-catalogue-linking.ipynb` | a CSV of the entries, the cut-out illustrations, and the link between each picture and its entry |

## Captions and works lists: `catalogue-ocr-llm-extraction.ipynb`

It is self-documenting: open it, follow the setup table in the first cell, edit the **Parameters** cell (PDF path, artist, exhibition details), and *Run All*.

- **Output:** `<pdf name>-artworks.csv`, with the same columns as `scripts/extract_artworks.py` (the regex pipeline in `../catalogue-ocr.ipynb`), checked with `scripts/validate_csv.py`. There is also a QuickStatements CSV.
- **Review:** rows that need a human check are marked `[?]` in `notes`, with the reason and PDF page, and are listed at the end of the run. The optional review app (below) shows each entry next to its page for correcting.
- **How it reads the catalogue:** the OCR's positions and type sizes pick out the blocks of small type on each page (captions and list entries). The LLM sees one block at a time, so an entry's values can only come from its own block, and entries are never merged across pages.
- **Traceability:** every block of OCR text sent to the LLM and every raw reply are saved in `<pdf name>-llm-log.json`, and `<pdf name>-regions.csv` gives the page position and text of the block each row came from.
- **Resumable:** OCR output and finished blocks are reused, so an interrupted run can be restarted.
- **Solo or group shows:** for a solo show, give the artist's name and QID. For a group show, leave them blank, and each entry's artist is matched on Wikidata.
- **Must be run from inside this repository**, because it imports the data-model columns and validator from `scripts/`.

Requirements: Tesseract with the catalogue's language data, poppler (`pdftoppm`), Ollama with `qwen2.5:14b` (about 10 GB of GPU memory; `qwen2.5:7b` on smaller machines), and `pip install beautifulsoup4 lxml`. `aspell` is optional and only used for the OCR quality score.

It can also be run headless with [papermill](https://papermill.readthedocs.io/):

```bash
papermill catalogue-ocr-llm-extraction.ipynb my-catalogue-run.ipynb \
  -p catalogue_pdf /path/to/my-catalogue.pdf \
  -p artist_name "" -p artist_qid "" \
  -p exhibition_title "…" -p exhibition_location "…" -p exhibition_start 2001 -p exhibition_end 2001
```

## Numbered lists with illustrations: `illustrated-list-catalogue-linking.ipynb`

For a book printed as a numbered list of entries, with illustrations whose captions repeat an entry's number. It was built on the *Illustrirter Katalog der Internationalen Kunstausstellung* (Munich 1883). It is not tied to the project's data models: its output is the list itself and the pictures.

- **Output:** `entries.csv` (catalogue number, artist, town, title, owner, PDF page and printed page, position, the entry as the OCR has it), `pictures.csv` (each illustration with its caption and the `entry_id` it belongs to), `crops/` (the cut-out illustrations) and `linked.html` (each picture beside its entry, for checking by eye).
- **No OCR is run on the pages.** The text comes from the OCR the catalogue already has: the text embedded in its PDF (for example a library's own OCR) or a Tesseract hOCR file. Tesseract is used only on small caption cut-outs that the existing OCR missed.
- **Mostly rules, little model.** Entries, catalogue numbers, captions and links are found by rules. A layout detector (PP-DocLayoutV3) locates the pictures. The local LLM is needed only to split an entry into its fields, and with `split_by_pattern = True` only for entries that do not fit the printed pattern "Surname, Forename, Town. Title. Owner".
- **Linking:** a caption and an entry are compared on catalogue number, surname, title, year and printed page, and linked when at least two agree. The `link` column says which, and starts with `[?]` when the link needs a look.
- **Index or gazetteer-style books** (entries that start with a headword, not a number) would need the entry-start rule and the field pattern rewritten. See the first cell of the notebook.

Requirements: poppler (`pdftoppm`, `pdftotext`), Tesseract with the catalogue's language data, Ollama with `qwen2.5:7b`, and `pip install -r requirements-pictures.txt`.

Parameters can be kept in a YAML file and the notebook run from the command line:

```bash
papermill illustrated-list-catalogue-linking.ipynb my-catalogue-run.ipynb -f my-catalogue.yml
```

```yaml
# my-catalogue.yml
catalogue_pdf: "/path/to/my-catalogue.pdf"   # with its OCR text embedded
pages: "18-293"                              # the pages that hold the list
split_by_pattern: true
```

To check the results in a browser, run `python review_entries_app.py path/to/output-folder`. Its *Entries* tab shows each entry boxed on its page, the entry's fields for correcting, and the illustration linked to it, if there is one. Its *Illustrations* tab goes through the cut-outs one by one, each beside the entry it was linked to, so that the link can be confirmed, moved to another entry or removed. Every save is written to `entries-reviewed.csv` and `pictures-reviewed.csv` (which gains a `link_checked` column) in the output folder, and the app opens those again next time. The notebook's own `entries.csv` and `pictures.csv` are left alone, because running the notebook again rewrites them. `--share` also prints a temporary public link that anyone who has it can open; set `REVIEW_APP_PASSWORD` to require a login (user `demo`).

## Review app: `review_app.py`

For the results of `catalogue-ocr-llm-extraction.ipynb`.

A browser app (Gradio) for checking a run's results against the scans. The left pane shows the catalogue page, with each extracted value boxed where it was found. The right pane shows the entry in a form, grouped by where each value came from: the catalogue page (OCR + LLM), Wikidata, or the notebook's parameters. Entries can be edited, added and deleted, and the corrected CSV (`<pdf name>-artworks-reviewed.csv`) downloaded. Nothing is re-run: the app only reads the notebook's output folder (the CSV, the hOCR and the page images in `pages/`). Page images that aren't there are rendered from the PDF, if given.

Needs `pip install gradio pandas pillow`. Start it either:

- **from the notebook:** set `open_review_app = True` in the parameters, or run section 11. The app appears below the cell.
- **from the command line:**

  ```bash
  python review_app.py path/to/my-catalogue-output --pdf path/to/my-catalogue.pdf
  python review_app.py path/to/my-catalogue-output --pdf … --share    # also a public link, valid 72 h
  ```

`--share` (or `share=True` in the notebook) prints a temporary public link that **anyone who has it can open, scan pages included**. Set `REVIEW_APP_PASSWORD` to require a login (user `demo`). With no output folder, the app opens the Baldessari demo (`demo/baldessari-sprengel-artworks.csv`), which needs the June OCR files in `~/projects/datasets/stray_TIB/`, so it only runs on the machine that has them.

## Background: the June 2026 experiments

Three approaches were compared on the Baldessari catalogue (Sprengel Museum, 1999). Their method notes and outputs are in `../scan-2/`.

| Plan | Approach | Notebook |
|---|---|---|
| A | Tesseract ALTO XML, entries found from the layout geometry, then LLM extraction | none (outputs only) |
| B | Tesseract hOCR text, then LLM segmentation and extraction (in the experiment: overlapping text chunks) | `notebook_plan_b.ipynb` |
| C | Page images straight to a vision-language model, no OCR | `notebook_plan_c.ipynb` |

**Plan B was chosen.** It keeps the OCR text as an inspectable intermediate step, so failures can be traced, and it needs far less compute than Plan C. `catalogue-ocr-llm-extraction.ipynb` is the cleaned-up, general-purpose version of Plan B; it now gives the LLM one block of small type at a time in place of overlapping chunks, which stopped values from one page ending up in an entry on another. The two experiment notebooks are kept as a record.
