# OmniPDF Studio

Full-spectrum local PDF editing software and multi-layer watermark removal suite built with Python, PyMuPDF, pikepdf (QPDF), OpenCV, RapidOCR, and Flask.

## Features

### Start Menu & Studio Workspace
- **Start Menu & Persistent Recent Projects**: Opens to a CapCut-inspired project hub showing your previous PDF files with pre-rendered cover thumbnails, page counts, timestamps, search, rename, and delete, alongside a prominent **Upload PDF** dropzone, Blank Document, and Demo samples.
- **Icon Rail & Bottom Pages Timeline**: Clean left tool rail (`Watermark`, `Text`, `Draw`, `Media`, `Layers`, `Tools`), unobtrusive center preview canvas (hover or toggle **Show Boxes**), contextual right **Details** panel, and a bottom horizontal **Pages Timeline** strip.
- **Fast Caching & Single-Roundtrip Edits**: In-memory LRU page/render caching, persistent thumbnail pre-rendering, immutable revision caching, and combined edit responses keep edits, page switching, and Undo/Redo fast.

### Multi-Layer Watermark Removal
- **Auto Watermark Scanner**: Detects and categorizes Optional Content Group (OCG) watermark layers, Form XObject overlays (`/Do`), Watermark/Stamp annotations, diagonal/faint/repeated text, repeated image XObjects, and rasterized/scanned pages.
- **Structural Content-Stream Removal (`pikepdf`)**: Surgically removes watermark annotations, strips OCG `BDC...EMC` blocks and catalog references, removes Form/Image XObject `/Do` calls, and filters rotated/transparent/faint text & vector operators without destroying underlying document text or graphics.
- **Scanned / Baked-In Watermark Cleaner (`OpenCV`)**: Removes semi-transparent colored stamps or light gray watermarks on scanned pages while preserving crisp text, plus interactive freehand **Brush Inpaint** (`cv2.inpaint`) for stubborn baked-in logos.

### Edit Every Element Inside a PDF
- **Text**: Double-click any text span on the page or edit in the Inspector — modify wording, font family, size, color, bold/italic, rotation angle, position, or insert new text anywhere.
- **Images**: Move, resize, rotate, flip, adjust opacity/brightness/contrast, convert to grayscale, replace in place, extract at native resolution, delete, or insert new images.
- **Vector Graphics & Drawings**: Select, move, resize, recolor stroke/fill, change stroke width/opacity, delete existing vector paths, or draw rectangles, circles, arrows, freehand ink strokes, highlights, and permanent redaction boxes.
- **Interactive Forms & Annotations**: Edit text/checkbox form widgets, add/update/delete sticky notes and highlights, or flatten forms and annotations into static page content.
- **Pages, OCR & Low-Level PDF**: Reorder, rotate, crop, duplicate, delete, insert blank pages, merge PDFs, extract pages, edit PDF metadata, run offline OCR (`RapidOCR`) to make scanned PDFs searchable or editable, and inspect/edit raw PDF content streams.
- **Full Undo / Redo**: Every edit creates a session snapshot (`Ctrl+Z` / `Ctrl+Y`).

## Running Locally

```powershell
# Launch desktop app window (Edge/Chrome app mode)
.\start.bat

# Or via Python virtual environment
.\.venv\Scripts\python.exe run.py
```

Open `http://127.0.0.1:5055` (or pass a PDF path: `python run.py path\to\file.pdf`).

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
