# OmniPDF Studio v2.0.0

Full-spectrum PDF editing software and multi-layer watermark removal suite built with Python, PyMuPDF, pikepdf (QPDF), OpenCV, RapidOCR, and Flask — redesigned in **v2.0.0** with a clean, bright, **Canva-inspired** editor UI.

## What's New in v2.0.0

- **Canva-Inspired Home & Studio UI**: Bright workspace (`#EBECF0` desk, `#FFFFFF` panels, `#18191B` object rail) with Canva's signature teal-to-violet gradient header, hero dropzone, quick-workflow chips, and Recent Projects cards.
- **Contextual Formatting Toolbar**: Selecting text, images, shapes, annotations, or form fields surfaces instant one-click formatting controls (font, size stepper, color, bold/italic, flip, grayscale, stroke/fill, delete) directly above the PDF canvas.
- **Zero-Friction Editing**: Canva-style text presets (*Add a heading*, *Add a subheading*, *Add body text*), click-to-type inline text box creation, live-tracking circular resize handles, inline header document renaming, and in-app modal dialogs (no browser `prompt()` popups).
- **Engine & Deployment Fixes**: Vector deletion/editing no longer removes overlapping text; rotated and re-cropped pages map coordinates accurately; transparent `/SMask` images keep their alpha channel across transforms; document inspection cache is immutable; and `wsgi.py` + `Procfile` + `OMNIPDF_DATA_DIR` support cloud deployment.

## Features

### Home Hub & Studio Workspace
- **Home & Persistent Recent Projects**: Project hub displaying previous PDFs with pre-rendered cover thumbnails, page counts, timestamps, search, in-app rename, and delete, alongside **Upload PDF File**, Blank Document, and Demo samples.
- **Icon Rail, Contextual Toolbar & Bottom Pages Strip**: Left tool rail (`Clean`, `Text`, `Elements`, `Uploads`, `Layers`, `Tools`), collapsible side drawer and Properties dock, floating contextual toolbar above the canvas, and a horizontal bottom **Pages** strip with `+ Add page`, `+ Merge`, and zoom controls.
- **Fast Caching & Single-Roundtrip Edits**: In-memory LRU page/render caching, persistent thumbnail pre-rendering, immutable revision caching, and combined edit responses keep edits, page switching, and Undo/Redo fast.

### Multi-Layer Watermark Removal
- **Auto Watermark Scanner**: Detects and categorizes Optional Content Group (OCG) watermark layers, Form XObject overlays (`/Do`), Watermark/Stamp annotations, diagonal/faint/repeated text, repeated image XObjects, and rasterized/scanned pages.
- **Structural Content-Stream Removal (`pikepdf`)**: Surgically removes watermark annotations, strips OCG `BDC...EMC` blocks and catalog references, removes Form/Image XObject `/Do` calls, and filters rotated/transparent/faint text & vector operators without destroying underlying document text or graphics.
- **Scanned / Baked-In Watermark Cleaner (`OpenCV`)**: Removes semi-transparent colored stamps or light gray watermarks on scanned pages while preserving crisp text, plus interactive freehand **Brush Eraser** (`cv2.inpaint`) for stubborn baked-in logos.

### Edit Every Element Inside a PDF
- **Text**: Double-click any text span on the page or use the contextual toolbar / Properties dock — modify wording, font family, size, color, bold/italic, rotation angle, position, or insert presets and new text anywhere.
- **Images**: Move, resize, rotate, flip, adjust opacity/brightness/contrast, convert to grayscale, replace in place, extract at native resolution (preserving transparency), delete, or upload new images.
- **Vector Graphics & Drawings**: Select, move, resize, recolor stroke/fill, change stroke width/opacity, delete existing vector paths, or draw rectangles, circles, arrows, freehand ink strokes, highlights, and permanent redaction boxes.
- **Interactive Forms & Annotations**: Edit text/checkbox form widgets, add/update/delete sticky notes and highlights, or flatten forms and annotations into static page content.
- **Pages, OCR & Low-Level PDF**: Reorder, rotate, crop, duplicate, delete, insert blank pages, merge PDFs, extract single pages, edit PDF metadata, run offline OCR (`RapidOCR`) to make scanned PDFs searchable or editable, and inspect/edit raw PDF content streams.
- **Full Undo / Redo**: Every edit creates a session snapshot (`Ctrl+Z` / `Ctrl+Y`).

## Running Locally

```powershell
# Launch desktop app window (Edge/Chrome app mode)
.\start.bat

# Or via Python virtual environment
.\.venv\Scripts\python.exe run.py
```

Open `http://127.0.0.1:5055` (or pass a PDF path: `python run.py path\to\file.pdf`).

## Production Deployment

Use a single worker process with threads (sessions live in-memory and `ProjectStore` writes locally) and set `OMNIPDF_DATA_DIR` to a persistent disk path if deploying on a PaaS:

```bash
gunicorn --workers 1 --threads 4 --bind 0.0.0.0:$PORT wsgi:app
```

> **Linux Containers**: `opencv-python` requires `libgl1` and `libglib2.0-0` installed in the system image, and installing `fonts-dejavu-core` enables cross-platform Unicode & scanned demo fonts.

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
