"""Physical print layouts. Card sizes describe the entire blank before folding."""
FORMATS = {
    "bookmark": {"label": "Original bookmark", "width_mm": 92.5, "height_mm": 245, "folded": False, "blank": "92.5 × 245 mm", "face": "92.5 × 245 mm"},
    "card-3x5": {"label": "3 × 5 flat card", "width_mm": 76.2, "height_mm": 127, "folded": False, "blank": "3 × 5 inches", "face": "3 × 5 inches"},
    "card-4x6": {"label": "4 × 6 flat card", "width_mm": 101.6, "height_mm": 152.4, "folded": False, "blank": "4 × 6 inches", "face": "4 × 6 inches"},
    "tent-3x5": {"label": "3 × 5 folded table tent", "width_mm": 76.2, "height_mm": 127, "folded": True, "blank": "3 × 5 inches", "face": "3 × 2½ inches"},
    "tent-4x6": {"label": "4 × 6 folded table tent", "width_mm": 101.6, "height_mm": 152.4, "folded": True, "blank": "4 × 6 inches", "face": "4 × 3 inches"},
}
PAPERS = {"letter": "US Letter · cutout sheet", "a4": "A4 · cutout sheet", "card": "Actual card size · precut stock"}
CONTENTS = {"ideas": "QR code + photo ideas", "qr": "QR code only"}
DEFAULTS = {"format": "bookmark", "paper": "letter", "content": "ideas", "guides": "on", "preview": "sheet"}
CHOICES = {"format": FORMATS, "paper": PAPERS, "content": CONTENTS, "guides": ("on", "off"), "preview": ("sheet", "folded")}


def options_from(values, defaults=None):
    options = dict(DEFAULTS)
    if defaults:
        options.update({key: value for key, value in defaults.items() if key in CHOICES and isinstance(value, str) and value in CHOICES[key]})
    for key in CHOICES:
        if key in values:
            value = values[key]
            if value not in CHOICES[key]:
                raise ValueError("Choose a valid print format, paper, content, guide, and preview option.")
            options[key] = value
    if not FORMATS[options["format"]]["folded"]:
        options["preview"] = "sheet"
    return options


def print_plan(options):
    spec = FORMATS[options["format"]]
    actual_stock = options["paper"] == "card"
    landscape = options["format"].endswith("4x6") and not actual_stock
    if actual_stock:
        page_width, page_height = spec["width_mm"], spec["height_mm"]
        columns, rows = 1, 1
        page_name = "stock-bookmark" if options["format"] == "bookmark" else "stock-4x6" if options["format"].endswith("4x6") else "stock-3x5"
    else:
        page_width, page_height = (215.9, 279.4) if options["paper"] == "letter" else (210, 297)
        if landscape:
            page_width, page_height = page_height, page_width
        # 1/4-inch page safety margin and 5 mm between cutout cards.
        columns = int((page_width - 12.7 + 5) // (spec["width_mm"] + 5))
        rows = int((page_height - 12.7 + 5) // (spec["height_mm"] + 5))
        page_name = f"{options['paper']}-{'landscape' if landscape else 'portrait'}"
    capacity = columns * rows
    if capacity < 1:
        raise ValueError("The selected cards do not fit on this paper.")
    if actual_stock and not spec["folded"] and options["content"] == "ideas":
        pages = [["qr"], ["ideas"]]
    else:
        pages = [["qr" if spec["folded"] or options["content"] == "qr" or index % 2 == 0 else "ideas" for index in range(capacity)]]
    return {"spec": spec, "pages": pages, "columns": columns, "rows": rows, "capacity": capacity,
            "page_name": page_name, "page_width_mm": page_width, "page_height_mm": page_height,
            "orientation": "Landscape" if landscape else "Portrait", "actual_stock": actual_stock}
