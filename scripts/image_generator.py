from functools import lru_cache
import os
import re
import shutil
from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
GENERATED_DIR = os.path.join(SCRIPT_DIR, "generated_images")

# Cache internal untuk menyimpan payload diagram/metrik per file saat scan_markdown_for_rows berjalan
_PARSED_CARD_CACHE: dict[str, dict] = {}

# Palet warna modern ber-kontras tinggi (optimal untuk keterbacaan manusia & OCR AI Vision)
PALETTE = {
    "bg_light": "#F8FAFC",
    "surface": "#FFFFFF",
    "border": "#E2E8F0",
    "text_primary": "#0F172A",
    "text_secondary": "#475569",
    "brand_primary": "#1D4ED8",
    "brand_soft": "#DBEAFE",
    "accent_emerald": "#047857",
    "accent_emerald_soft": "#D1FAE5",
    "accent_rose": "#BE123C",
    "accent_rose_soft": "#FFE4E6",
    "dark_bg": "#0F172A",
    "dark_surface": "#1E293B",
}


# =====================================================================
# 1. UTILITAS FONT LINTAS PLATFORM (WINDOWS & LINUX GITHUB ACTIONS)
# =====================================================================


@lru_cache(maxsize=16)
def load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
  candidates = (
      [
          "C:/Windows/Fonts/segoeuib.ttf",
          "C:/Windows/Fonts/arialbd.ttf",
          "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
          "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
      ]
      if bold
      else [
          "C:/Windows/Fonts/segoeui.ttf",
          "C:/Windows/Fonts/arial.ttf",
          "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
          "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
      ]
  )
  for path in candidates:
    if os.path.exists(path):
      try:
        return ImageFont.truetype(path, size=size)
      except OSError:
        continue
  try:
    return ImageFont.load_default(size=size)
  except TypeError:
    return ImageFont.load_default()


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
  clean = str(hex_color or "#FFFFFF").strip().lstrip("#")
  if len(clean) == 3:
    clean = "".join(c * 2 for c in clean)
  if len(clean) != 6:
    return (255, 255, 255)
  return tuple(int(clean[i : i + 2], 16) for i in (0, 2, 4))


def clean_markdown_text(text: str) -> str:
  text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
  text = re.sub(r"[*_`~#]+", "", text)
  text = re.sub(r"\s+", " ", text).strip()
  return text


def normalize_placeholder(placeholder: str) -> str:
  raw = str(placeholder or "").strip().lower()
  raw = raw.replace("{", "").replace("}", "").strip()
  return f"{{{{{raw}}}}}" if raw else "{{slot1}}"


def slugify_webp(filename: str) -> str:
  base = os.path.splitext(str(filename or "diagram"))[0]
  clean = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
  return f"{clean or 'visual-card'}.webp"


def wrap_text_by_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
  words = clean_markdown_text(text).split()
  if not words:
    return []

  lines: list[str] = []
  current_line = words[0]

  for word in words[1:]:
    test_line = f"{current_line} {word}"
    bbox = draw.textbbox((0, 0), test_line, font=font)
    if (bbox[2] - bbox[0]) <= max_width:
      current_line = test_line
    else:
      lines.append(current_line)
      current_line = word
      if len(lines) >= max_lines:
        break

  if len(lines) < max_lines:
    lines.append(current_line)
  elif len(lines) == max_lines and words:
    last = lines[-1]
    while len(last) > 3:
      bbox = draw.textbbox((0, 0), last + "...", font=font)
      if (bbox[2] - bbox[0]) <= max_width:
        lines[-1] = last + "..."
        break
      last = last[:-1].rstrip()

  return lines


# =====================================================================
# 2. EKSTRAKTOR DATA GEO DARI MARKDOWN (TABEL, METRIK, WORKFLOW)
# =====================================================================


def extract_frontmatter_and_body(md_text: str) -> tuple[dict, str]:
  meta = {"title": "Panduan Strategi Digital Marketing", "category": "Digital Marketing", "slug": "artikel"}
  match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", md_text, flags=re.DOTALL)
  if not match:
    return meta, md_text

  fm_raw, body = match.group(1), match.group(2)
  title_m = re.search(r'(?m)^title:\s*"?(.*?)"?\s*$', fm_raw)
  cat_m = re.search(r'(?m)^category:\s*"?(.*?)"?\s*$', fm_raw)
  if title_m:
    meta["title"] = title_m.group(1).replace('\\"', '"').strip()
  if cat_m:
    meta["category"] = cat_m.group(1).strip().title()
  return meta, body


def parse_first_markdown_table(text_block: str) -> dict | None:
  """Mengekstrak tabel Markdown menjadi struktur perbandingan 2 kolom untuk diagram VS."""
  table_lines = [
      line.strip()
      for line in text_block.splitlines()
      if "|" in line and line.strip().startswith("|")
  ]
  if len(table_lines) < 3:
    return None

  headers = [clean_markdown_text(c) for c in table_lines[0].strip("|").split("|")]
  if len(headers) < 2:
    return None

  # Jika tabel memiliki >= 3 kolom (Parameter | Opsi A | Opsi B), ambil kolom 2 & 3 sebagai VS
  if len(headers) >= 3:
    left_title = headers[1]
    right_title = headers[2]
    left_items = []
    right_items = []
    for row_line in table_lines[2:6]:
      cols = [clean_markdown_text(c) for c in row_line.strip("|").split("|")]
      if len(cols) >= 3:
        param = cols[0]
        left_items.append(f"{param}: {cols[1]}")
        right_items.append(f"{param}: {cols[2]}")
  else:
    left_title = headers[0]
    right_title = headers[1]
    left_items = []
    right_items = []
    for row_line in table_lines[2:6]:
      cols = [clean_markdown_text(c) for c in row_line.strip("|").split("|")]
      if len(cols) >= 2:
        left_items.append(cols[0])
        right_items.append(cols[1])

  if not left_items or not right_items:
    return None

  return {
      "left_title": left_title[:36],
      "right_title": right_title[:36],
      "left_items": left_items[:3],
      "right_items": right_items[:3],
  }


def extract_metrics_or_pillars(text_block: str) -> list[tuple[str, str]]:
  """Mengekstrak angka metrik nyata dari teks (tanpa mengarang), atau fallback ke 3 poin kunci."""
  clean_block = clean_markdown_text(text_block)
  # Cari pola angka bermakna (persentase, detik, skor, rentang kata, kelipatan)
  matches = re.findall(
      r"(\b\d+(?:[.,-]\d+)?\s*(?:%|detik|hari|kata|x|kali|poin)\b)",
      clean_block,
      flags=re.IGNORECASE,
  )
  metrics: list[tuple[str, str]] = []
  seen_vals = set()

  for val in matches:
    val_clean = val.strip()
    if val_clean.lower() in seen_vals:
      continue
    seen_vals.add(val_clean.lower())
    # Ambil konteks singkat di sekitar angka tersebut
    idx = clean_block.lower().find(val_clean.lower())
    snippet_start = max(0, idx - 35)
    snippet_end = min(len(clean_block), idx + len(val_clean) + 45)
    context = clean_block[snippet_start:snippet_end].strip(" ,.-;:")
    metrics.append((val_clean.upper(), context))
    if len(metrics) >= 3:
      break

  if len(metrics) >= 2:
    return metrics

  # Fallback non-halusinasi: ekstrak 3 poin bullet/kalimat utama jika bagian tersebut bersifat kualitatif
  bullets = re.findall(r"(?m)^(?:[-*]|\d+\.)\s+\*{0,2}([^:\n]+)\*{0,2}:?\s*(.*)$", text_block)
  pillars = []
  for idx, (head, desc) in enumerate(bullets[:3], start=1):
    pillars.append((f"PILAR 0{idx}", clean_markdown_text(f"{head}: {desc}")[:85]))
  return pillars


def extract_workflow_steps(text_block: str) -> list[tuple[str, str]]:
  """Mengekstrak langkah berurutan atau subjudul H3 untuk diagram alur kerja."""
  numbered = re.findall(r"(?m)^\d+\.\s+\*{0,2}([^:\n]+)\*{0,2}:?\s*(.*)$", text_block)
  steps: list[tuple[str, str]] = []
  for title, desc in numbered[:4]:
    steps.append((clean_markdown_text(title)[:40], clean_markdown_text(desc)[:95]))

  if len(steps) >= 2:
    return steps

  h3_matches = re.findall(r"(?m)^###\s+(.+)$", text_block)
  for h3 in h3_matches[:4]:
    steps.append((clean_markdown_text(h3)[:42], "Implementasi terstruktur sesuai standar KPI."))
  return steps


def scan_markdown_for_rows(md_filepath: str) -> list[dict]:
  """
  Memindai file Markdown Astro dan menghasilkan konfigurasi kartu visual
  yang kaya data GEO (perbandingan, metrik, workflow) untuk setiap placeholder.
  """
  with open(md_filepath, "r", encoding="utf-8") as f:
    md_text = f.read()

  meta, body = extract_frontmatter_and_body(md_text)
  base_slug = re.sub(
      r"[^a-z0-9]+", "-", os.path.splitext(os.path.basename(md_filepath))[0].lower()
  ).strip("-")

  # Pisahkan bagian berdasarkan H2 agar setiap slot membaca konteks H2 terdekatnya
  sections = re.split(r"(?m)^##\s+", body)
  intro_block = sections[0] if sections else ""
  h2_blocks = sections[1:] if len(sections) > 1 else []

  # Cari tabel terbaik di seluruh artikel untuk diagram perbandingan {{slot1}}
  global_table = None
  for blk in h2_blocks:
    parsed_tbl = parse_first_markdown_table(blk)
    if parsed_tbl:
      global_table = parsed_tbl
      break

  placeholders_order = ["{{hero}}", "{{slot1}}", "{{slot2}}", "{{slot3}}", "{{cta}}"]
  rows: list[dict] = []

  for ph in placeholders_order:
    if ph not in body and ph != "{{hero}}":
      continue

    # Temukan blok H2 tempat placeholder ini berada
    target_block = intro_block
    section_heading = meta["title"]
    for blk in h2_blocks:
      if ph in blk:
        lines = blk.splitlines()
        section_heading = clean_markdown_text(lines[0])
        target_block = "\n".join(lines[1:])
        break

    if ph == "{{hero}}":
      first_para = next((p.strip() for p in intro_block.split("\n\n") if p.strip() and "{{" not in p), "")
      fname = f"{base_slug}-hero.webp"
      alt_text = f"Infografis Utama: {meta['title']} - {clean_markdown_text(first_para)[:120]}"
      row = {
          "placeholder": ph,
          "card_type": "hero",
          "nama_file": fname,
          "badge": f"NETMEDIATOP • {meta['category'].upper()}",
          "judul": meta["title"],
          "deskripsi": clean_markdown_text(first_para)[:180],
          "alt_text": alt_text,
          "diagram_data": {},
      }

    elif ph == "{{slot1}}":
      tbl = parse_first_markdown_table(target_block) or global_table
      fname = f"{base_slug}-perbandingan.webp"
      if tbl:
        alt_text = (
            f"Diagram Perbandingan {tbl['left_title']} vs {tbl['right_title']}: "
            f"{'; '.join(tbl['right_items'][:2])}"
        )
        row = {
            "placeholder": ph,
            "card_type": "comparison",
            "nama_file": fname,
            "badge": "DIAGRAM PERBANDINGAN",
            "judul": f"{tbl['left_title']} vs {tbl['right_title']}",
            "deskripsi": section_heading,
            "alt_text": alt_text[:180],
            "diagram_data": tbl,
        }
      else:
        steps = extract_workflow_steps(target_block)
        fname = f"{base_slug}-kerangka-1.webp"
        row = {
            "placeholder": ph,
            "card_type": "workflow",
            "nama_file": fname,
            "badge": "KERANGKA STRATEGIS",
            "judul": section_heading,
            "deskripsi": "Struktur elemen kunci untuk optimalisasi performa.",
            "alt_text": f"Diagram Kerangka: {section_heading}",
            "diagram_data": {"steps": steps},
        }

    elif ph == "{{slot2}}":
      metrics = extract_metrics_or_pillars(target_block)
      fname = f"{base_slug}-metrik-kpi.webp"
      metric_summary = ", ".join(f"{m[0]} ({m[1][:40]})" for m in metrics[:2])
      row = {
          "placeholder": ph,
          "card_type": "metric",
          "nama_file": fname,
          "badge": "DATA & INDIKATOR KPI",
          "judul": section_heading,
          "deskripsi": "Parameter evaluasi terukur berbasis standar industri.",
          "alt_text": f"Kartu Metrik {section_heading}: {metric_summary}"[:180],
          "diagram_data": {"metrics": metrics},
      }

    elif ph == "{{slot3}}":
      steps = extract_workflow_steps(target_block)
      fname = f"{base_slug}-alur-kerja.webp"
      step_summary = " -> ".join(s[0] for s in steps[:3])
      row = {
          "placeholder": ph,
          "card_type": "workflow",
          "nama_file": fname,
          "badge": "ALUR IMPLEMENTASI",
          "judul": section_heading,
          "deskripsi": "Tahapan eksekusi sistematis dari audit hingga validasi.",
          "alt_text": f"Diagram Alur {section_heading}: {step_summary}"[:180],
          "diagram_data": {"steps": steps},
      }

    else:  # {{cta}}
      cta_clean = clean_markdown_text(re.sub(r"\{\{cta\}\}", "", target_block))[:160]
      fname = f"{base_slug}-konsultasi.webp"
      row = {
          "placeholder": ph,
          "card_type": "cta",
          "nama_file": fname,
          "badge": "KONSULTASI STRATEGIS • NETMEDIATOP.COM",
          "judul": f"Optimalkan {meta['category']} Bisnis Anda",
          "deskripsi": cta_clean or "Diskusikan kebutuhan teknis dan target konversi bisnis Anda bersama tim praktisi kami.",
          "alt_text": f"Konsultasi {meta['category']} bersama NetMediaTop",
          "diagram_data": {},
      }

    _PARSED_CARD_CACHE[fname] = row
    rows.append(row)

  return rows


# =====================================================================
# 3. RENDERER DIAGRAM & KARTU WEBP (1200x675 PX)
# =====================================================================


def _draw_header_chrome(
    draw: ImageDraw.ImageDraw,
    width: int,
    badge: str,
    title: str,
    accent_hex: str,
    dark_mode: bool = False,
) -> int:
  """Menggambar header standar (badge + judul) dan mengembalikan koordinat Y berikutnya."""
  bg_badge = PALETTE["dark_surface"] if dark_mode else PALETTE["brand_soft"]
  fg_badge = "#93C5FD" if dark_mode else accent_hex
  fg_title = "#FFFFFF" if dark_mode else PALETTE["text_primary"]

  font_badge = load_font(18, bold=True)
  font_title = load_font(34, bold=True)

  badge_text = clean_markdown_text(badge).upper()[:48]
  b_box = draw.textbbox((0, 0), badge_text, font=font_badge)
  b_w = (b_box[2] - b_box[0]) + 28
  draw.rounded_rectangle([56, 44, 56 + b_w, 82], radius=8, fill=hex_to_rgb(bg_badge))
  draw.text((70, 52), badge_text, font=font_badge, fill=hex_to_rgb(fg_badge))

  # Brand watermark kanan atas
  brand_txt = "netmediatop.com"
  br_box = draw.textbbox((0, 0), brand_txt, font=load_font(18, bold=False))
  draw.text(
      (width - 56 - (br_box[2] - br_box[0]), 52),
      brand_txt,
      font=load_font(18, bold=False),
      fill=hex_to_rgb("#94A3B8" if dark_mode else PALETTE["text_secondary"]),
  )

  title_lines = wrap_text_by_width(draw, title, font_title, max_width=width - 112, max_lines=2)
  y_cursor = 102
  for line in title_lines:
    draw.text((56, y_cursor), line, font=font_title, fill=hex_to_rgb(fg_title))
    y_cursor += 44

  return y_cursor + 12


def _render_hero_card(img: Image.Image, draw: ImageDraw.ImageDraw, badge: str, judul: str, deskripsi: str):
  w, h = img.size
  # Aksen garis atas
  draw.rectangle([0, 0, w, 10], fill=hex_to_rgb(PALETTE["brand_primary"]))
  # Kartu dalam
  draw.rounded_rectangle(
      [36, 32, w - 36, h - 32],
      radius=20,
      fill=hex_to_rgb(PALETTE["surface"]),
      outline=hex_to_rgb(PALETTE["border"]),
      width=2,
  )

  font_badge = load_font(20, bold=True)
  font_title = load_font(44, bold=True)
  font_desc = load_font(24, bold=False)

  b_txt = clean_markdown_text(badge).upper()[:45]
  b_box = draw.textbbox((0, 0), b_txt, font=font_badge)
  draw.rounded_rectangle([72, 72, 104 + (b_box[2] - b_box[0]), 114], radius=10, fill=hex_to_rgb(PALETTE["brand_soft"]))
  draw.text((88, 81), b_txt, font=font_badge, fill=hex_to_rgb(PALETTE["brand_primary"]))

  y = 145
  for line in wrap_text_by_width(draw, judul, font_title, max_width=w - 144, max_lines=3):
    draw.text((72, y), line, font=font_title, fill=hex_to_rgb(PALETTE["text_primary"]))
    y += 56

  y += 18
  draw.line([(72, y), (220, y)], fill=hex_to_rgb(PALETTE["brand_primary"]), width=5)
  y += 24

  for line in wrap_text_by_width(draw, deskripsi, font_desc, max_width=w - 144, max_lines=3):
    draw.text((72, y), line, font=font_desc, fill=hex_to_rgb(PALETTE["text_secondary"]))
    y += 34

  # Footer strip
  draw.text(
      (72, h - 82),
      "SEO • AEO • GEO • E-E-A-T Validated Framework  |  netmediatop.com",
      font=load_font(18, bold=True),
      fill=hex_to_rgb(PALETTE["brand_primary"]),
  )


def _render_comparison_card(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    badge: str,
    judul: str,
    diagram_data: dict,
):
  w, h = img.size
  y_top = _draw_header_chrome(draw, w, badge, judul, PALETTE["brand_primary"])

  left_title = diagram_data.get("left_title", "Pendekatan Konvensional")
  right_title = diagram_data.get("right_title", "Standar Teroptimasi")
  left_items = diagram_data.get("left_items", ["Struktur tidak terukur", "Kecepatan lambat"])
  right_items = diagram_data.get("right_items", ["Arsitektur SEO & AEO", "Performa tinggi"])

  card_bottom = h - 44
  col_w = (w - 156) // 2
  left_x1, left_x2 = 56, 56 + col_w
  right_x1, right_x2 = w - 56 - col_w, w - 56

  # Kolom Kiri (Konvensional / Masalah)
  draw.rounded_rectangle(
      [left_x1, y_top, left_x2, card_bottom],
      radius=16,
      fill=hex_to_rgb(PALETTE["surface"]),
      outline=hex_to_rgb("#FECDD3"),
      width=2,
  )
  draw.rounded_rectangle(
      [left_x1, y_top, left_x2, y_top + 52],
      radius=14,
      fill=hex_to_rgb(PALETTE["accent_rose_soft"]),
  )
  draw.text(
      (left_x1 + 20, y_top + 13),
      f"✕  {left_title[:32]}",
      font=load_font(21, bold=True),
      fill=hex_to_rgb(PALETTE["accent_rose"]),
  )

  # Kolom Kanan (Solusi / Standar Unggul)
  draw.rounded_rectangle(
      [right_x1, y_top, right_x2, card_bottom],
      radius=16,
      fill=hex_to_rgb(PALETTE["surface"]),
      outline=hex_to_rgb("#A7F3D0"),
      width=2,
  )
  draw.rounded_rectangle(
      [right_x1, y_top, right_x2, y_top + 52],
      radius=14,
      fill=hex_to_rgb(PALETTE["accent_emerald_soft"]),
  )
  draw.text(
      (right_x1 + 20, y_top + 13),
      f"✓  {right_title[:32]}",
      font=load_font(21, bold=True),
      fill=hex_to_rgb(PALETTE["accent_emerald"]),
  )

  # Render isi item kiri & kanan
  font_item = load_font(20, bold=False)
  for side_x, items, bullet_color in [
      (left_x1, left_items, PALETTE["accent_rose"]),
      (right_x1, right_items, PALETTE["accent_emerald"]),
  ]:
    item_y = y_top + 72
    for item in items[:3]:
      draw.ellipse([side_x + 20, item_y + 8, side_x + 30, item_y + 18], fill=hex_to_rgb(bullet_color))
      wrapped = wrap_text_by_width(draw, item, font_item, max_width=col_w - 58, max_lines=3)
      for w_line in wrapped:
        draw.text((side_x + 42, item_y), w_line, font=font_item, fill=hex_to_rgb(PALETTE["text_primary"]))
        item_y += 28
      item_y += 14

  # Lencana VS di tengah
  cx, cy = w // 2, (y_top + card_bottom) // 2 + 16
  draw.ellipse([cx - 28, cy - 28, cx + 28, cy + 28], fill=hex_to_rgb(PALETTE["dark_bg"]))
  vs_box = draw.textbbox((0, 0), "VS", font=load_font(20, bold=True))
  draw.text(
      (cx - (vs_box[2] - vs_box[0]) // 2, cy - 12),
      "VS",
      font=load_font(20, bold=True),
      fill=(255, 255, 255),
  )


def _render_metric_card(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    badge: str,
    judul: str,
    diagram_data: dict,
):
  w, h = img.size
  y_top = _draw_header_chrome(draw, w, badge, judul, PALETTE["accent_emerald"])
  metrics = diagram_data.get("metrics") or [
      ("CORE KPI", "Evaluasi terukur berbasis data aktual."),
      ("AEO READY", "Struktur jawaban langsung 40-55 kata."),
      ("GEO SIGNAL", "Entitas & relasi Knowledge Graph terkunci."),
  ]

  count = min(3, max(1, len(metrics)))
  gap = 24
  box_w = (w - 112 - gap * (count - 1)) // count
  box_bottom = h - 48

  font_big = load_font(38, bold=True)
  font_ctx = load_font(20, bold=False)

  for idx in range(count):
    val_label, ctx_label = metrics[idx]
    x1 = 56 + idx * (box_w + gap)
    x2 = x1 + box_w

    draw.rounded_rectangle(
        [x1, y_top, x2, box_bottom],
        radius=16,
        fill=hex_to_rgb(PALETTE["surface"]),
        outline=hex_to_rgb(PALETTE["border"]),
        width=2,
    )
    # Bar progres dekoratif di bagian atas kotak metrik
    draw.rounded_rectangle(
        [x1 + 24, y_top + 26, x2 - 24, y_top + 36],
        radius=5,
        fill=hex_to_rgb(PALETTE["brand_soft"]),
    )
    fill_ratio = [0.92, 0.85, 0.96][idx % 3]
    draw.rounded_rectangle(
        [x1 + 24, y_top + 26, x1 + 24 + int((box_w - 48) * fill_ratio), y_top + 36],
        radius=5,
        fill=hex_to_rgb(PALETTE["brand_primary"]),
    )

    # Nilai Metrik Utama
    val_lines = wrap_text_by_width(draw, val_label, font_big, max_width=box_w - 48, max_lines=2)
    vy = y_top + 58
    for v_line in val_lines:
      draw.text((x1 + 24, vy), v_line, font=font_big, fill=hex_to_rgb(PALETTE["brand_primary"]))
      vy += 46

    # Konteks Metrik
    cy = vy + 16
    for c_line in wrap_text_by_width(draw, ctx_label, font_ctx, max_width=box_w - 48, max_lines=5):
      draw.text((x1 + 24, cy), c_line, font=font_ctx, fill=hex_to_rgb(PALETTE["text_secondary"]))
      cy += 28


def _render_workflow_card(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    badge: str,
    judul: str,
    diagram_data: dict,
):
  w, h = img.size
  y_top = _draw_header_chrome(draw, w, badge, judul, PALETTE["brand_primary"])
  steps = diagram_data.get("steps") or [
      ("Audit Teknis", "Pemetaan masalah & baseline performa."),
      ("Optimasi Struktur", "Perbaikan arsitektur & semantik."),
      ("Validasi KPI", "Pengukuran hasil & konversi nyata."),
  ]

  count = min(4, max(2, len(steps)))
  gap = 20
  step_w = (w - 112 - gap * (count - 1)) // count
  box_bottom = h - 48

  font_num = load_font(22, bold=True)
  font_st_title = load_font(22, bold=True)
  font_st_desc = load_font(19, bold=False)

  for idx in range(count):
    st_title, st_desc = steps[idx]
    x1 = 56 + idx * (step_w + gap)
    x2 = x1 + step_w

    draw.rounded_rectangle(
        [x1, y_top, x2, box_bottom],
        radius=16,
        fill=hex_to_rgb(PALETTE["surface"]),
        outline=hex_to_rgb(PALETTE["border"]),
        width=2,
    )
    # Lingkaran Nomor Tahap
    draw.ellipse([x1 + 20, y_top + 22, x1 + 64, y_top + 66], fill=hex_to_rgb(PALETTE["brand_primary"]))
    draw.text((x1 + 31, y_top + 31), f"0{idx + 1}", font=font_num, fill=(255, 255, 255))

    # Panah penghubung antar kotak
    if idx < count - 1:
      ax = x2 + 3
      ay = (y_top + box_bottom) // 2
      draw.polygon([(ax, ay - 10), (ax + 14, ay), (ax, ay + 10)], fill=hex_to_rgb(PALETTE["brand_primary"]))

    ty = y_top + 84
    for t_line in wrap_text_by_width(draw, st_title, font_st_title, max_width=step_w - 40, max_lines=2):
      draw.text((x1 + 20, ty), t_line, font=font_st_title, fill=hex_to_rgb(PALETTE["text_primary"]))
      ty += 30

    dy = ty + 12
    for d_line in wrap_text_by_width(draw, st_desc, font_st_desc, max_width=step_w - 40, max_lines=5):
      draw.text((x1 + 20, dy), d_line, font=font_st_desc, fill=hex_to_rgb(PALETTE["text_secondary"]))
      dy += 26


def _render_cta_card(img: Image.Image, draw: ImageDraw.ImageDraw, badge: str, judul: str, deskripsi: str):
  w, h = img.size
  draw.rectangle([0, 0, w, h], fill=hex_to_rgb(PALETTE["dark_bg"]))
  y_top = _draw_header_chrome(draw, w, badge, judul, "#60A5FA", dark_mode=True)

  font_desc = load_font(24, bold=False)
  y = y_top + 12
  for line in wrap_text_by_width(draw, deskripsi, font_desc, max_width=w - 112, max_lines=3):
    draw.text((56, y), line, font=font_desc, fill=hex_to_rgb("#CBD5E1"))
    y += 36

  # Tombol visual CTA
  btn_y = h - 125
  draw.rounded_rectangle([56, btn_y, 460, btn_y + 64], radius=12, fill=hex_to_rgb(PALETTE["brand_primary"]))
  draw.text(
      (84, btn_y + 18),
      "Konsultasi Strategi via WhatsApp →",
      font=load_font(22, bold=True),
      fill=(255, 255, 255),
  )


def generate_card(
    out_path: str,
    placeholder: str = "{{slot1}}",
    badge: str = "",
    judul: str = "",
    deskripsi: str = "",
    bg_hex: str = "#F8FAFC",
    text_hex: str = "#0F172A",
    nama_file: str = "",
    style_seed_offset: int = 0,
    card_type: str = "",
    diagram_data: dict | None = None,
):
  """
  Menghasilkan kartu gambar WebP beresolusi 1200x675 px sesuai jenis konten GEO
  (hero, comparison, metric, workflow, atau cta).
  """
  os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
  ph_norm = normalize_placeholder(placeholder)
  cached = _PARSED_CARD_CACHE.get(nama_file, {})

  resolved_type = (
      card_type
      or cached.get("card_type")
      or {
          "{{hero}}": "hero",
          "{{slot1}}": "comparison",
          "{{slot2}}": "metric",
          "{{slot3}}": "workflow",
          "{{cta}}": "cta",
      }.get(ph_norm, "hero")
  )
  resolved_data = diagram_data if diagram_data is not None else cached.get("diagram_data", {})

  width, height = 1200, 675
  canvas_bg = PALETTE["dark_bg"] if resolved_type == "cta" else PALETTE["bg_light"]
  img = Image.new("RGB", (width, height), color=hex_to_rgb(canvas_bg))
  draw = ImageDraw.Draw(img)

  if resolved_type == "hero":
    _render_hero_card(img, draw, badge, judul, deskripsi)
  elif resolved_type == "comparison":
    _render_comparison_card(img, draw, badge, judul, resolved_data)
  elif resolved_type == "metric":
    _render_metric_card(img, draw, badge, judul, resolved_data)
  elif resolved_type == "workflow":
    _render_workflow_card(img, draw, badge, judul, resolved_data)
  elif resolved_type == "cta":
    _render_cta_card(img, draw, badge, judul, deskripsi)
  else:
    _render_hero_card(img, draw, badge, judul, deskripsi)

  img.save(out_path, format="WEBP", quality=86, method=6)


# =====================================================================
# 4. PENYISIPAN KE ASTRO & INJEKSI ALT-TEXT GEO
# =====================================================================


def upload_and_replace_placeholders(
    md_path: str,
    astro_img_dir: str,
    public_blog_dir: str,
    rows: list[dict],
) -> list[str]:
  """
  Menyalin file WebP ke direktori Astro (src/assets & public/blog) serta mengganti
  placeholder {{hero}}, {{slot1..3}}, {{cta}}, dan {{fitur}} dengan tag gambar ber-alt GEO.
  """
  os.makedirs(astro_img_dir, exist_ok=True)
  os.makedirs(public_blog_dir, exist_ok=True)

  with open(md_path, "r", encoding="utf-8") as f:
    content = f.read()

  logs: list[str] = []
  hero_public_url = ""

  for r in rows:
    ph = normalize_placeholder(r.get("placeholder", ""))
    fname = slugify_webp(r.get("nama_file", ""))
    src_file = os.path.join(GENERATED_DIR, fname)

    if not os.path.exists(src_file):
      continue

    dst_astro = os.path.join(astro_img_dir, fname)
    dst_public = os.path.join(public_blog_dir, fname)
    shutil.copy2(src_file, dst_astro)
    shutil.copy2(src_file, dst_public)

    public_url = f"/blog/{fname}"
    alt_clean = clean_markdown_text(r.get("alt_text") or r.get("judul") or fname).replace('"', "'")
    title_clean = clean_markdown_text(r.get("judul") or "").replace('"', "'")

    if ph == "{{hero}}":
      hero_public_url = public_url

    md_image_tag = f'![{alt_clean}]({public_url} "{title_clean}")'
    if ph in content:
      content = content.replace(ph, md_image_tag)
      logs.append(f"{ph} -> {public_url}")

  if "{{fitur}}" in content and hero_public_url:
    content = content.replace("{{fitur}}", hero_public_url)

  with open(md_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(content)

  return logs