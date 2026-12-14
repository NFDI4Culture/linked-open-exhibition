#!/usr/bin/env python3
"""Review app for the output of illustrated-list-catalogue-linking.ipynb.

Entries tab: the catalogue page with the entry boxed, the entry's fields for correcting, the entry as the OCR has it,
and the illustration linked to it, if any.
Illustrations tab: each cut-out with its caption, next to the entry it was linked to, for checking the link: confirm it,
link the illustration to another entry, or to none.
Every save is written straight to entries-reviewed.csv and pictures-reviewed.csv in the output folder, and the app
opens those again next time. The notebook's own entries.csv and pictures.csv are left as they are, because running the
notebook again rewrites them.

    python review_entries_app.py path/to/output-folder
    python review_entries_app.py path/to/output-folder --share      # also a temporary public link

It reads entries.csv, pictures.csv, crops/ and pages/ from the folder and runs nothing again.
Set REVIEW_APP_PASSWORD to require a login (user "demo"). Needs: pip install gradio pandas pillow
"""
import argparse
import os
from pathlib import Path

import gradio as gr
import pandas as pd
from PIL import Image

# Form layout: rows of (column, label, width)
FORM = [[("catalogue_no", "Cat. no.", 1), ("artist", "Artist", 3), ("town", "Town", 2)],
        [("title", "Title", 1)],
        [("owner", "Owner", 1)],
        [("notes", "Review notes", 1)]]
FIELDS = [f for row in FORM for f, _, _ in row]
COLORS = {"entry": "#c2410c", "illustration": "#2563eb"}
FILTERS = ["All entries", "With a note to check", "With an illustration"]
PICTURE_FILTERS = ["All illustrations", "To check: [?] or not linked", "Not checked yet"]
DISPLAY_WIDTH = 1000
OUT = None


def label(row):
    marks = (" [?]" if row["notes"] else "") + (" [illustration]" if row["picture_file"] else "")
    return f"{row['catalogue_no'] or '—'} · {row['artist'][:35]} · {row['title'][:45]} · p.{row['page']}{marks}"


def subset(df, which):
    if which == FILTERS[1]:
        df = df[df["notes"] != ""]
    elif which == FILTERS[2]:
        df = df[df["picture_file"] != ""]
    return [(label(r), i) for i, r in df.iterrows()]


def page_view(page, entry=None, pictures=None):
    """A page, scaled, with an entry and/or illustrations on it boxed."""
    path = OUT / "pages" / f"page-{int(page):04d}.png"
    if not path.exists():
        return None
    im = Image.open(path).convert("RGB")
    scale = min(1.0, DISPLAY_WIDTH / im.width)
    im = im.resize((round(im.width * scale), round(im.height * scale)))
    box = lambda r, pad: (round(int(r["x0"]) * scale) - pad, round(int(r["y0"]) * scale) - pad,
                          round(int(r["x1"]) * scale) + pad, round(int(r["y1"]) * scale) + pad)
    boxes = [(box(entry, 4), "entry")] if entry is not None else []
    if pictures is not None:
        boxes += [(box(p, 0), "illustration") for _, p in pictures.iterrows() if p["page"] == str(page)]
    return im, boxes


def read(name):
    """The reviewed copy of entries or pictures if there is one, else the notebook's own file."""
    reviewed = OUT / f"{name}-reviewed.csv"
    frame = pd.read_csv(reviewed if reviewed.exists() else OUT / f"{name}.csv", dtype=str, keep_default_na=False)
    if name == "pictures" and "link_checked" not in frame.columns:
        frame["link_checked"] = ""
    return frame


def write(frame, name):
    """Saves to <name>-reviewed.csv in the output folder (written whole, then swapped in, so it is never half-written)."""
    target = OUT / f"{name}-reviewed.csv"
    part = target.with_suffix(".part")
    frame.to_csv(part, index=False)
    part.replace(target)
    return gr.update(value=str(target))


def show(df, pics, i):
    row = df.loc[int(i)]
    pictures = pics[pics["entry_id"] == row["entry_id"]]
    where = f"PDF page {row['page']}" + (f" · printed page {row['printed_page']}" if row.get("printed_page") else "")
    where += f" · {row['section']}" if row.get("section") else ""
    if len(pictures):
        linked = "\n\n".join(f"**Caption** (PDF page {p['page']}): {p['caption_text'] or '—'}  \n<small>{p['link']}"
                             + (f" · link checked: {p['link_checked']}" if p["link_checked"] else " · link not checked yet") + "</small>"
                             for _, p in pictures.iterrows())
    else:
        linked = "*No illustration is linked to this entry.*"
    crops = [str(OUT / p["crop_file"]) for _, p in pictures.iterrows() if (OUT / p["crop_file"]).exists()]
    how = {"pattern": "split by the printed pattern", "llm": "split by the local LLM"}.get(row.get("split_by", ""), "")
    return [page_view(row["page"], row, pictures), where, row["raw_text"], how, crops, linked] + [row[f] for f in FIELDS]


def save(df, i, which, count, *values):
    i = int(i)
    df = read("entries")                      # the file as it is now, so another reviewer's saves are kept
    for field, value in zip(FIELDS, values):
        df.at[i, field] = "" if value is None else str(value)
    count += 1
    status = f"Saved entry {df.at[i, 'catalogue_no'] or df.at[i, 'entry_id']} to entries-reviewed.csv · {count} saved in this session"
    return [df, count, gr.update(choices=subset(df, which), value=i), status, write(df, "entries")]


# ── Illustrations: checking the link ─────────────────────────────────────────
def picture_label(p):
    mark = (" [checked]" if p["link_checked"] else " [not linked]" if not p["entry_id"] else " [?]" if p["link"].startswith("[?]") else "")
    return f"p.{p['page']} · {p['caption_text'][:60] or '(no caption read)'}{mark}"


def picture_subset(pics, which):
    if which == PICTURE_FILTERS[1]:
        pics = pics[(pics["link_checked"] == "") & ((pics["entry_id"] == "") | pics["link"].str.startswith("[?]"))]
    elif which == PICTURE_FILTERS[2]:
        pics = pics[pics["link_checked"] == ""]
    return [(picture_label(p), k) for k, p in pics.iterrows()]


def show_picture(df, pics, k):
    if k is None:
        return [None, "*Nothing left in this list.*", None, "", None]
    p = pics.loc[int(k)]
    crop = str(OUT / p["crop_file"]) if (OUT / p["crop_file"]).exists() else None
    caption = (f"**Caption:** {p['caption_text'] or '— (none read)'}  \n<small>PDF page {p['page']} · {p['link']}"
               + (f" · **checked: {p['link_checked']}**" if p["link_checked"] else " · not checked yet") + "</small>")
    match = df.index[df["entry_id"] == p["entry_id"]] if p["entry_id"] else []
    if len(match):
        e = df.loc[match[0]]
        entry = (f"**Linked entry:** {e['catalogue_no'] or '—'} · {e['artist']}" + (f", {e['town']}" if e["town"] else "")
                 + f" · *{e['title']}*  \n<small>PDF page {e['page']}"
                 + (f" · printed page {e['printed_page']}" if e.get("printed_page") else "") + f" · as the OCR has it: {e['raw_text']}</small>")
        return [crop, caption, page_view(e["page"], e), entry, int(match[0])]
    return [crop, caption, page_view(p["page"], None, pics.loc[[int(k)]]),
            "**Not linked to an entry.** The illustration's own page is shown. Pick the entry in the list below, then *Link to this entry*.", None]


def set_link(df, pics, k, which, count, action, entry_i=None):
    """action: 'correct' keeps the link, 'entry' links to entry_i, 'none' removes it. Keeps picture_file in entries in step."""
    if k is None or (action == "entry" and entry_i is None):
        return [df, pics, count, gr.update(), "Pick an entry in the list first.", gr.update(), gr.update()]
    k, pics, entry_id = int(k), read("pictures"), (df.at[int(entry_i), "entry_id"] if action == "entry" else "")
    df = read("entries")                      # the files as they are now, so another reviewer's saves are kept
    if action == "correct":
        pics.at[k, "link_checked"] = "correct"
    elif action == "entry":
        pics.at[k, "entry_id"], pics.at[k, "link_checked"] = entry_id, "linked in review"
    else:
        pics.at[k, "entry_id"], pics.at[k, "link_checked"] = "", "no entry (set in review)"
    files = pics[pics["entry_id"] != ""].groupby("entry_id")["crop_file"].agg("; ".join)
    df["picture_file"] = df["entry_id"].map(files).fillna("")
    count += 1
    shown = [i for _, i in picture_subset(pics, which)]
    status = (f"{pics.at[k, 'picture_id']}: {pics.at[k, 'link_checked']} · {(pics['link_checked'] != '').sum()} of {len(pics)} illustrations checked"
              " · saved to pictures-reviewed.csv")
    return [df, pics, count, gr.update(choices=picture_subset(pics, which), value=k if k in shown else (shown[0] if shown else None)),
            status, write(pics, "pictures"), write(df, "entries")]


def picture_step(pics, k, which, delta):
    shown = [i for _, i in picture_subset(pics, which)]
    if not shown:
        return None
    at = shown.index(int(k)) if k is not None and int(k) in shown else 0
    return shown[max(0, min(len(shown) - 1, at + delta))]


def picture_refilter(pics, which):
    shown = picture_subset(pics, which)
    return gr.update(choices=shown, value=shown[0][1] if shown else None)


def step(df, i, which, delta):
    shown = [k for _, k in subset(df, which)]
    if not shown:
        return i
    at = shown.index(int(i)) if int(i) in shown else 0
    return shown[max(0, min(len(shown) - 1, at + delta))]


def refilter(df, which):
    shown = subset(df, which)
    return gr.update(choices=shown, value=shown[0][1] if shown else None)


CSS = """
.gradio-container {max-width: 100% !important}
.fld {padding: 0 !important; min-width: 70px !important}
.fld textarea, .fld input {padding: 3px 7px !important; font-size: 0.9em !important; min-height: 0 !important}
.form-row {gap: 6px !important; margin-bottom: 2px !important}
"""


def build_app():
    df0, pics0 = read("entries"), read("pictures")
    existing = lambda name: str(OUT / f"{name}-reviewed.csv") if (OUT / f"{name}-reviewed.csv").exists() else None
    with gr.Blocks(title="Catalogue entries review") as demo:
        data, pics, count = gr.State(df0), gr.State(pics0), gr.State(0)
        gr.Markdown(f"### Catalogue review: *{OUT.name}* · {len(df0)} entries, {len(pics0)} illustrations "
                    f"({(pics0['entry_id'] != '').sum()} linked to an entry)")
        with gr.Tab("Entries"):
            gr.Markdown("<small>The entry is boxed in orange on the page, its illustration in blue. Type in the list to search. "
                        "Edit, then <b>Save entry</b>: it is written to entries-reviewed.csv in the output folder. [?] = has a note to check.</small>")
            with gr.Row(equal_height=True):
                prev_btn = gr.Button("◀", scale=0, min_width=50)
                picker = gr.Dropdown(choices=subset(df0, FILTERS[0]), value=0, show_label=False, scale=6, container=False)
                next_btn = gr.Button("▶", scale=0, min_width=50)
                which = gr.Radio(FILTERS, value=FILTERS[0], show_label=False, scale=3, container=False)
                save_btn = gr.Button("Save entry", variant="primary", scale=1)
                download = gr.DownloadButton("Download entries CSV", value=existing("entries"), scale=1)
            status = gr.Markdown()
            with gr.Row():
                with gr.Column(scale=3):
                    page = gr.AnnotatedImage(show_label=False, color_map=COLORS, show_legend=False, height=850)
                with gr.Column(scale=2):
                    where = gr.Markdown()
                    boxes = {}
                    for row in FORM:
                        with gr.Row(elem_classes=["form-row"]):
                            for field, lab, width in row:
                                boxes[field] = gr.Textbox(label=lab, lines=1, max_lines=4, scale=width, min_width=70, elem_classes=["fld"])
                    raw = gr.Textbox(label="The entry as the OCR has it (not editable)", interactive=False, lines=2, max_lines=6, elem_classes=["fld"])
                    how = gr.Markdown()
                    crops = gr.Gallery(label="Illustration linked to this entry", columns=1, height=380, object_fit="contain")
                    linked = gr.Markdown()
        with gr.Tab("Illustrations: check the links"):
            gr.Markdown("<small>Left: the illustration and its caption. Right: the entry it is linked to, boxed on its page. "
                        "Confirm the link, or pick the right entry (type to search) and link to it. Each choice is saved to pictures-reviewed.csv. "
                        "[?] = the link needs a look.</small>")
            with gr.Row(equal_height=True):
                p_prev = gr.Button("◀", scale=0, min_width=50)
                first = picture_subset(pics0, PICTURE_FILTERS[0])
                p_picker = gr.Dropdown(choices=first, value=first[0][1] if first else None, show_label=False, scale=6, container=False)
                p_next = gr.Button("▶", scale=0, min_width=50)
                p_which = gr.Radio(PICTURE_FILTERS, value=PICTURE_FILTERS[0], show_label=False, scale=4, container=False)
                p_download = gr.DownloadButton("Download illustrations CSV", value=existing("pictures"), scale=1)
            p_status = gr.Markdown()
            with gr.Row():
                with gr.Column(scale=2):
                    p_crop = gr.Image(show_label=False, height=520, interactive=False)
                    p_caption = gr.Markdown()
                    with gr.Row():
                        ok_btn = gr.Button("✓ Link is correct", variant="primary")
                        none_btn = gr.Button("✕ No entry for this illustration", variant="stop")
                    with gr.Row(equal_height=True):
                        p_entry = gr.Dropdown(choices=subset(df0, FILTERS[0]), value=None, label="Another entry (type a number, name or title)", scale=4)
                        link_btn = gr.Button("Link to this entry", scale=1)
                with gr.Column(scale=3):
                    p_entry_text = gr.Markdown()
                    p_page = gr.AnnotatedImage(show_label=False, color_map=COLORS, show_legend=False, height=780)

        form = [boxes[f] for f in FIELDS]
        view = [page, where, raw, how, crops, linked] + form
        picker.change(show, [data, pics, picker], view)
        prev_btn.click(lambda d, i, w: step(d, i, w, -1), [data, picker, which], picker)
        next_btn.click(lambda d, i, w: step(d, i, w, 1), [data, picker, which], picker)
        which.change(refilter, [data, which], picker)
        save_btn.click(save, [data, picker, which, count] + form, [data, count, picker, status, download])
        demo.load(show, [data, pics, picker], view)

        p_view = [p_crop, p_caption, p_page, p_entry_text, p_entry]
        p_picker.change(show_picture, [data, pics, p_picker], p_view)
        p_prev.click(lambda p, k, w: picture_step(p, k, w, -1), [pics, p_picker, p_which], p_picker)
        p_next.click(lambda p, k, w: picture_step(p, k, w, 1), [pics, p_picker, p_which], p_picker)
        p_which.change(picture_refilter, [pics, p_which], p_picker)
        done = [data, pics, count, p_picker, p_status, p_download, download]
        refresh = dict(fn=show_picture, inputs=[data, pics, p_picker], outputs=p_view)
        ok_btn.click(lambda d, p, k, w, c: set_link(d, p, k, w, c, "correct"), [data, pics, p_picker, p_which, count], done).then(**refresh)
        none_btn.click(lambda d, p, k, w, c: set_link(d, p, k, w, c, "none"), [data, pics, p_picker, p_which, count], done).then(**refresh)
        link_btn.click(lambda d, p, k, w, c, e: set_link(d, p, k, w, c, "entry", e), [data, pics, p_picker, p_which, count, p_entry], done).then(**refresh)
        demo.load(show_picture, [data, pics, p_picker], p_view)
    return demo


def launch(output_dir, share=False, **kwargs):
    global OUT
    OUT = Path(output_dir).expanduser().resolve()
    for name in ("entries.csv", "pictures.csv"):
        if not (OUT / name).exists():
            raise FileNotFoundError(f"{name} not found in {OUT}: run illustrated-list-catalogue-linking.ipynb first")
    password = os.environ.get("REVIEW_APP_PASSWORD")
    return build_app().launch(share=share, auth=("demo", password) if password else None, css=CSS,
                              allowed_paths=[str(OUT)], **kwargs)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Review the output of illustrated-list-catalogue-linking.ipynb")
    ap.add_argument("output_dir", help="the notebook's output folder (entries.csv, pictures.csv, crops/, pages/)")
    ap.add_argument("--share", action="store_true", help="also create a temporary public link")
    args = ap.parse_args()
    launch(args.output_dir, share=args.share)
