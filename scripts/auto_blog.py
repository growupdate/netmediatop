from datetime import datetime, timezone
import json
import os
import re
import sys
from urllib.parse import urlsplit
import gspread
from openai import BadRequestError, OpenAI
from pydantic import BaseModel, ConfigDict, ValidationError

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
  sys.path.insert(0, SCRIPT_DIR)

import image_generator as img_gen

BLOG_CONTENT_DIR = os.path.join(PROJECT_ROOT, "src", "content", "blog")
ASTRO_IMG_DIR = os.path.join(PROJECT_ROOT, "src", "assets", "images", "blog")
PUBLIC_BLOG_DIR = os.path.join(PROJECT_ROOT, "public", "blog")
LLMS_TXT_PATH = os.path.join(PROJECT_ROOT, "public", "llms.txt")

GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
SHEET_ID = os.environ.get("SHEET_ID")
GOOGLE_CREDS_JSON = os.environ.get("GOOGLE_SHEETS_CREDENTIALS")
BLOG_RUN_MODE = os.environ.get("BLOG_RUN_MODE", "publish").strip().lower()
ARTICLE_MIN_WORDS = 1500
ARTICLE_MAX_WORDS = 2000


class GeneratedArticle(BaseModel):
  model_config = ConfigDict(extra="forbid")

  title: str
  slug: str
  description: str
  tags: list[str]
  keywords: list[str]
  markdown_body: str


SERVICE_LINKS = {
    "jasa pembuatan website": "/services/jasa-pembuatan-website",
    "jasa seo": "/services/jasa-seo",
    "jasa iklan google ads": "/services/jasa-iklan-google-ads",
    "jasa iklan facebook": "/services/jasa-iklan-facebook",
    "jasa konten sosmed": "/services/jasa-konten-sosmed",
    "penulis artikel": "/services/penulis-artikel",
    "studi kasus": "/studi-kasus",
}


def normalize_category(value: str) -> str:
  category = str(value or "").strip().lower()
  return "jasa seo" if category == "seo" else category


def connect_sheets():
  if not GOOGLE_CREDS_JSON or not SHEET_ID:
    raise ValueError(
        "Environment variable GOOGLE_SHEETS_CREDENTIALS atau SHEET_ID belum"
        " diatur."
    )
  creds_dict = json.loads(GOOGLE_CREDS_JSON)
  client = gspread.service_account_from_dict(creds_dict)
  sheet = client.open_by_key(SHEET_ID)
  return (
      sheet.worksheet("Master_Topik"),
      sheet.worksheet("Published_Index"),
      sheet.worksheet("bank_pengalaman"),
  )


def normalize_sheet_id(value) -> str:
  """Normalize IDs that gspread may return as either strings or numbers."""
  normalized = str(value or "").strip()
  if normalized.endswith(".0") and normalized[:-2].isdigit():
    normalized = normalized[:-2]
  return normalized


def get_experience_record(experience_rows: list[dict], selected_id) -> dict:
  wanted_id = normalize_sheet_id(selected_id)
  for row in experience_rows:
    if normalize_sheet_id(row.get("id_exp")) == wanted_id and wanted_id:
      return row
  raise ValueError(
      f"id_exp_terpilih '{selected_id}' tidak ditemukan di tab bank_pengalaman."
  )


def split_urls(value) -> list[str]:
  return [
      url.strip()
      for url in re.split(r"[\r\n,;]+", str(value or ""))
      if url.strip()
  ]


def get_cluster_internal_links(
    published_sheet, category: str, supplied_urls: str = ""
) -> str:
  records = published_sheet.get_all_records()
  cat_clean = normalize_category(category)
  related = [
      f"- [{r.get('judul')}](/blog/{r.get('slug_url')})"
      for r in records
      if str(r.get("cluster_kategori", "")).strip().lower() == cat_clean
      and r.get("slug_url")
  ]
  service_url = SERVICE_LINKS.get(cat_clean, "/services")
  links_text = f"- Halaman Layanan Utama: [{category.title()}]({service_url})\n"
  supplied = [f"- {url}" for url in split_urls(supplied_urls)]
  links_text += "\n".join(supplied + related[-5:])
  return links_text


def generate_article_with_groq(row_data: dict, internal_links: str) -> dict:
  if not GROQ_API_KEY:
    raise ValueError("Environment variable GROQ_API_KEY belum diatur.")

  client = OpenAI(
      api_key=GROQ_API_KEY,
      base_url="https://api.groq.com/openai/v1",
  )
  keyword = str(row_data.get("target_keyword", "")).strip()
  category = normalize_category(row_data.get("cluster_kategori", "jasa seo"))
  lsi = row_data.get("lsi_keywords", "")
  paa = row_data.get("paa_questions", "")
  angle = row_data.get("unique_angle", "")
  search_intent = row_data.get("search_intent", "")
  audience = row_data.get("target_audience", "")
  location = row_data.get("lokasi_fokus", "")
  outline = row_data.get("outline", "")
  pain_point = row_data.get("pain_point", "")
  solution = row_data.get("solusi_yang_ditawarkan", "")
  experience = row_data.get("experience_text", "")
  geo_data = row_data.get("data_fakta_geo", "")
  source_summary = row_data.get("ringkasan_sumber", "")
  references = row_data.get("sumber_referensi_url", "")
  external_links = row_data.get("external_link_urls", "")
  cta = row_data.get("cta", "")

  system_instruction = """
Kamu adalah Senior SEO Content Strategist dan Praktisi Digital Marketing di NetMediaTop.
Tugasmu menulis artikel blog bahasa Indonesia yang memenuhi standar SEO, AEO (Answer Engine Optimization), GEO (Generative Engine Optimization), dan E-E-A-T.

ATURAN STRUKTUR DAN KUALITAS:
1. TEMPLATE SUDAH MENAMPILKAN JUDUL SEBAGAI H1. Jangan tulis ulang judul, jangan buat heading H1 (`#`) di `markdown_body`; mulai langsung dengan paragraf pembuka.
2. Jawaban AEO: paragraf pertama maksimal 50 kata, langsung menjawab target keyword, dan menebalkan jawaban inti.
3. Heading: susun 8-9 bagian utama sebagai H2, termasuk FAQ. Gunakan H3 hanya untuk subbagian. Buat "Studi Kasus" dan "Indikator Evaluasi dan Pengukuran Hasil" sebagai dua H2 terpisah.
4. Gunakan kolom `outline` di Google Sheet sebagai urutan dan kerangka utama. Kembangkan setiap poin menjadi pembahasan yang berguna; jangan mengganti sudut bahasan yang ditentukan. Jika outline terlalu ringkas, tambahkan subbagian dan langkah praktis yang relevan, bukan fakta atau klaim kasus baru. Alokasikan sekitar 190-230 kata untuk setiap H2 non-FAQ, 40-50 kata untuk pembuka, 50-70 kata per jawaban FAQ, serta 80-120 kata untuk penutup. Anggaran ini membantu mencapai panjang tanpa pengulangan.
5. PLACEHOLDER GAMBAR (WAJIB PERSIS): letakkan `{{hero}}` tepat setelah paragraf pembuka; `{{slot1}}`, `{{slot2}}`, dan `{{slot3}}` masing-masing setelah bagian H2 utama; letakkan `{{cta}}` di bagian CTA menjelang penutup.
6. Tabel dan GEO: buat 4 tabel Markdown dengan informasi yang berbeda, misalnya prioritas audit, rencana konten, dashboard metrik, dan perbandingan pilihan. Jangan membuat angka, harga, target, atau simulasi anggaran yang tidak ada di data. Jika data angka tidak tersedia, gunakan tabel kualitatif dan jelaskan keterbatasannya. Setiap fakta/angka harus berasal dari data riset atau ringkasan sumber dalam input.
7. E-E-A-T: buat studi kasus berdasarkan data pengalaman yang diberikan. Jangan mengarang hasil, klaim, angka, klien, atau pengalaman. Sebut angka studi kasus hanya di bagian ini; bagian audit lain menjelaskan proses secara konseptual tanpa mengulang angka yang sama.
8. FAQ: jawab PAA yang relevan di satu H2 FAQ. Tulis pertanyaan eksplisit dan jawaban langsung 2-3 kalimat sepanjang sekitar 40-55 kata; jangan mengulang jawaban yang sudah dibahas panjang di atas.
9. Internal link: gunakan hanya URL dari daftar internal. Sisipkan 2-3 tautan di bagian tengah dan satu tautan ke halaman layanan di CTA penutup. Selalu gunakan anchor text yang deskriptif dalam format Markdown `[teks](URL)`; jangan tampilkan URL telanjang. Jangan menautkan semua URL di satu paragraf.
10. Tempatkan setiap tautan internal dan eksternal di dalam paragraf yang membahas topik yang sama, tepat setelah klaim atau konsep yang relevan. Jangan membuat bagian "Referensi", "Link internal tambahan", daftar tautan, atau paragraf yang hanya berisi tautan. Jangan gunakan tautan yang tidak relevan dengan kalimat di sekitarnya. Jika tidak ada konteks yang cocok untuk tautan eksternal, jangan memaksakannya.
11. External link: gunakan hanya URL yang tersedia, selalu dengan anchor text deskriptif. Jangan mengaku telah membuka URL dan jangan mengarang isi sumber.
12. CTA: gunakan arahan CTA dari input dan tautkan frasa layanan ke halaman layanan utama yang tersedia.
13. Panjang `markdown_body` 1500-2000 kata. Targetkan 1700-1800 kata agar aman melewati batas minimum. Kembangkan setiap bagian outline dengan konteks, langkah, contoh tanpa angka rekaan, risiko, atau kriteria keputusan. Hindari pengulangan dan rincian yang tidak membantu pembaca.
14. Dilarang menggunakan klise pembuka seperti "Di era digital saat ini..." atau "Tidak dapat dipungkiri...".
15. Output HARUS berupa satu objek JSON valid dengan tepat enam field berikut:
   `title` (string), `slug` (string), `description` (string), `tags` (array of strings),
   `keywords` (array of strings), dan `markdown_body` (string). Semua field wajib diisi.
   Jangan membungkus JSON dengan Markdown dan jangan menghilangkan isi `markdown_body`.
"""

  user_prompt = f"""
Buat artikel lengkap 1500-2000 kata (target sekitar 1700-1800) pada field markdown_body berdasarkan data riset berikut:
- Target Keyword: {keyword}
- Kategori Cluster: {category}
- Search Intent: {search_intent}
- Target Audiens: {audience}
- Lokasi Fokus: {location}
- LSI Keywords: {lsi}
- Pertanyaan Pengguna (PAA): {paa}
- Sudut Pandang Unik (Unique Angle): {angle}
- Outline yang disarankan: {outline}
- Pain point pembaca: {pain_point}
- Solusi yang ditawarkan: {solution}
- Data Pengalaman Nyata (dari bank_pengalaman; gunakan apa adanya dan jangan mengarang): {experience}
- Data Fakta & Angka Valid (GEO): {geo_data}
- Ringkasan Sumber yang sudah diverifikasi: {source_summary}
- URL Sumber Referensi (jangan mengklaim sudah membuka atau memeriksa URL; jangan mengarang isi sumber): {references}
- Tautan Eksternal yang boleh digunakan: {external_links}
- CTA yang diminta: {cta}
- Daftar Internal Link Tersedia:
{internal_links}

Kembalikan artikel lengkap dalam JSON sesuai enam field wajib: title, slug, description,
tags, keywords, markdown_body. Isi markdown_body dengan artikel lengkap, bukan ringkasan.
Outline adalah kerangka utama: pertahankan urutan dan kembangkan semua poinnya. Pastikan setiap H2 non-FAQ memiliki pembahasan cukup mendalam (sekitar 190-230 kata), dengan subbagian H3 bila diperlukan. Bila masih kurang panjang, tambahkan langkah penerapan, pertimbangan, risiko, atau contoh kualitatif yang relevan pada beberapa bagian; jangan menambah fakta, angka, harga, atau hasil yang tidak tersedia.
Pastikan body tidak diawali judul artikel atau heading H1. Sebelum mengembalikan JSON,
periksa bahwa metrik studi kasus hanya muncul satu kali, link memakai anchor text,
setiap link berada di paragraf relevan (bukan daftar link/referensi di bagian akhir),
dan struktur heading/tabel mengikuti aturan.
"""

  messages = [
      {"role": "system", "content": system_instruction},
      {"role": "user", "content": user_prompt},
  ]
  max_attempts = 3
  for attempt in range(max_attempts):
    try:
      response = client.chat.completions.create(
          model=GROQ_MODEL,
          messages=messages,
          max_completion_tokens=8192,
          response_format={
              "type": "json_schema",
              "json_schema": {
                  "name": "generated_article",
                  "strict": True,
                  "schema": GeneratedArticle.model_json_schema(),
              },
          },
      )
    except BadRequestError as exc:
      detail = exc.body if exc.body is not None else str(exc)
      raise RuntimeError(f"Groq menolak request artikel (HTTP 400): {detail}") from exc

    content = response.choices[0].message.content
    if not content:
      raise ValueError("Groq tidak mengembalikan konten artikel.")
    try:
      article = GeneratedArticle.model_validate(json.loads(content)).model_dump()
    except json.JSONDecodeError as exc:
      raise ValueError("Groq mengembalikan JSON artikel yang tidak valid.") from exc
    except ValidationError as exc:
      fields = [
          ".".join(str(part) for part in error["loc"])
          for error in exc.errors()
      ]
      raise ValueError(
          "JSON artikel dari Groq tidak sesuai skema; field bermasalah: "
          + ", ".join(fields)
      ) from exc

    word_count = len(article["markdown_body"].split())
    if ARTICLE_MIN_WORDS <= word_count <= ARTICLE_MAX_WORDS:
      try:
        validate_article(article, internal_links)
      except ValueError as exc:
        if attempt < max_attempts - 1:
          messages.extend([
              {"role": "assistant", "content": content},
              {
                  "role": "user",
                  "content": (
                      "Perbaiki artikel agar lolos validasi berikut: "
                      f"{exc} Pertahankan fakta dan data sumber; jangan "
                      "menambahkan klaim baru. Kembalikan JSON lengkap."
                  ),
              },
          ])
          continue
        raise
      return article
    if attempt < max_attempts - 1:
      shortfall = max(0, ARTICLE_MIN_WORDS - word_count)
      length_feedback = (
          f"Artikel tadi {word_count} kata, melebihi batas {ARTICLE_MAX_WORDS}. "
          f"Tulis ulang menjadi 1700-1800 kata, hapus pengulangan dan pertahankan "
          "fakta serta placeholder."
          if word_count > ARTICLE_MAX_WORDS
          else (
              f"Artikel tadi hanya {word_count} kata, masih kurang setidaknya "
              f"{shortfall} kata dari batas minimum. Tulis ulang seluruh artikel "
              "dalam JSON lengkap dengan target 1700-1800 kata. Perluas isi "
              "setiap H2 non-FAQ menjadi sekitar 190-230 kata dan FAQ menjadi "
              "50-70 kata per jawaban. Tambahkan langkah, pertimbangan, risiko, "
              "dan contoh kualitatif yang relevan dari outline; jangan mengulang "
              "poin, jangan mengarang angka atau fakta, dan pertahankan semua "
              "placeholder serta tautan yang valid."
          )
      )
      messages.extend([
          {"role": "assistant", "content": content},
          {
              "role": "user",
              "content": length_feedback + " Kembalikan objek JSON lengkap sesuai skema.",
          },
      ])
  raise ValueError(
      f"Panjang artikel di luar target setelah {max_attempts} percobaan ({word_count} kata). "
      f"Target {ARTICLE_MIN_WORDS}-{ARTICLE_MAX_WORDS} kata."
  )


def normalize_internal_url(url: str) -> str | None:
  parsed = urlsplit(url.strip())
  if parsed.netloc and parsed.netloc.lower() not in {
      "netmediatop.com", "www.netmediatop.com"
  }:
    return None
  if parsed.netloc or url.startswith("/"):
    return parsed.path.rstrip("/") or "/"
  return None


def validate_article(article_data: dict, internal_links: str = ""):
  body = article_data.get("markdown_body", "")
  word_count = len(body.split())
  if word_count < ARTICLE_MIN_WORDS or word_count > ARTICLE_MAX_WORDS:
    raise ValueError(
        f"Panjang artikel di luar target ({word_count} kata). "
        f"Target {ARTICLE_MIN_WORDS}-{ARTICLE_MAX_WORDS} kata."
    )
  headings = re.findall(r"(?m)^##\s+(.+?)\s*$", body)
  if re.search(r"(?m)^#\s+", body):
    raise ValueError("Struktur gagal: markdown_body tidak boleh berisi H1 karena template sudah membuat H1.")
  first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
  first_line = re.sub(r"[*_`~]", "", first_line).strip()
  title = str(article_data.get("title", "")).strip().casefold()
  if first_line.lstrip("# ").strip().casefold() == title:
    raise ValueError("Struktur gagal: judul artikel terduplikasi di awal markdown_body.")
  if not 8 <= len(headings) <= 9:
    raise ValueError(
        f"Struktur gagal: ditemukan {len(headings)} H2; target 8-9 bagian utama."
    )
  heading_text = " ".join(headings).casefold()
  if "studi kasus" not in heading_text:
    raise ValueError("Struktur gagal: tidak ditemukan H2 Studi Kasus.")
  if "indikator evaluasi" not in heading_text:
    raise ValueError("Struktur gagal: Indikator Evaluasi harus menjadi H2 tersendiri.")
  if not any("faq" in heading.casefold() for heading in headings):
    raise ValueError("Struktur gagal: tidak ditemukan H2 FAQ.")

  table_separators = re.findall(
      r"(?m)^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*$",
      body,
  )
  if len(table_separators) < 3:
    raise ValueError("Validasi GEO gagal: minimal 3 tabel Markdown yang valid diperlukan.")
  required_placeholders = ["{{hero}}", "{{slot1}}", "{{slot2}}", "{{slot3}}", "{{cta}}"]
  missing_placeholders = [token for token in required_placeholders if token not in body]
  if missing_placeholders:
    raise ValueError(
        "Validasi gambar gagal: Placeholder tidak ditemukan: "
        + ", ".join(missing_placeholders)
    )

  raw_body = re.sub(r"\[[^\]]+\]\([^)]+\)", "", body)
  if re.search(r"https?://\S+", raw_body):
    raise ValueError(
        "Internal linking gagal: ditemukan URL telanjang; gunakan anchor text Markdown."
    )
  available_urls = set(re.findall(r"\]\(([^)]+)\)", internal_links))
  available_urls.update(
      re.findall(r"(?m)^-\s+(https?://\S+|/\S+)\s*$", internal_links)
  )
  available_paths = {
      path for path in (normalize_internal_url(url) for url in available_urls) if path
  }
  article_links = re.findall(r"\[([^\]]+)\]\(([^)]+)\)", body)
  if re.search(
      r"(?im)^#{2,3}\s*(referensi|sumber|link internal tambahan|tautan tambahan)\b|"
      r"(?im)^\s*\*{0,2}(referensi(?: eksternal)?|link internal tambahan|tautan tambahan)"
      r"\*{0,2}\s*:?\s*(?:$|\[|https?://)",
      body,
  ):
    raise ValueError(
        "Penempatan tautan gagal: jangan menambahkan daftar referensi/link di akhir; "
        "tautkan sumber di paragraf yang relevan."
    )
  article_internal_paths = {
      path for path in (normalize_internal_url(url) for _, url in article_links) if path
  }
  if any(path not in available_paths for path in article_internal_paths):
    raise ValueError(
        "Internal linking gagal: artikel memakai tautan internal "
        "di luar daftar yang diberikan."
    )
  service_match = re.search(
      r"Halaman Layanan Utama:\s*\[[^\]]+\]\(([^)]+)\)", internal_links
  )
  service_path = normalize_internal_url(service_match.group(1)) if service_match else None
  if service_path and service_path not in article_internal_paths:
    raise ValueError(
        "Internal linking gagal: tautkan halaman layanan utama secara natural di CTA."
    )
  minimum_links = min(2, len(available_paths))
  if len(article_internal_paths) < minimum_links:
    raise ValueError(
        f"Internal linking gagal: hanya {len(article_internal_paths)} tautan internal unik; "
      f"minimal {minimum_links} dari daftar yang tersedia (termasuk halaman layanan)."
    )
  if len(article_internal_paths) > 4:
    raise ValueError(
        "Internal linking gagal: gunakan maksimal 4 tautan internal unik."
    )
  forbidden_phrases = [
      "di era digital saat ini",
      "dalam dunia yang terus berkembang",
      "tidak dapat dipungkiri bahwa",
  ]
  body_lower = body.lower()
  for phrase in forbidden_phrases:
    if phrase in body_lower:
      raise ValueError(
          f"Validasi Kualitas gagal: Ditemukan frasa klise AI '{phrase}'."
      )


def build_astro_post_and_images(
    article_data: dict, category: str, pub_date: str
) -> tuple[str, str]:
  clean_slug = re.sub(
      r"[^a-z0-9]+", "-", article_data["slug"].lower()
  ).strip("-")
  md_filename = f"{clean_slug}.md"
  md_filepath = os.path.join(BLOG_CONTENT_DIR, md_filename)

  safe_title = article_data["title"].replace('"', '\\"')
  safe_desc = article_data["description"].replace('"', '\\"')
  tags_json = json.dumps(article_data["tags"], ensure_ascii=False)
  keywords_json = json.dumps(article_data["keywords"], ensure_ascii=False)

  frontmatter = f"""---
title: "{safe_title}"
pubDate: "{pub_date}"
publishedAt: "{datetime.now(timezone.utc).isoformat(timespec='seconds')}"
description: "{safe_desc}"
author: "Tri Pudjo-NetMediaTop"
image: "{{{{fitur}}}}"
category: "{category}"
tags: {tags_json}
keywords: {keywords_json}
---

"""
  os.makedirs(BLOG_CONTENT_DIR, exist_ok=True)
  with open(md_filepath, "w", encoding="utf-8", newline="\n") as f:
    f.write(frontmatter + article_data["markdown_body"].strip() + "\n")

  print(f"[ImageGen] Memindai placeholder gambar pada {md_filename}...")
  rows = img_gen.scan_markdown_for_rows(md_filepath)

  os.makedirs(img_gen.GENERATED_DIR, exist_ok=True)
  for r in rows:
    ph = img_gen.normalize_placeholder(r.get("placeholder", ""))
    fname = img_gen.slugify_webp(r.get("nama_file", ""))
    out_local = os.path.join(img_gen.GENERATED_DIR, fname)
    img_gen.generate_card(
        out_path=out_local,
        placeholder=ph,
        badge=r.get("badge", ""),
        judul=r.get("judul", ""),
        deskripsi=r.get("deskripsi", ""),
        bg_hex="#ffffff",
        text_hex="#090d16",
        nama_file=fname,
        style_seed_offset=0,
    )

  logs = img_gen.upload_and_replace_placeholders(
      md_path=md_filepath,
      astro_img_dir=ASTRO_IMG_DIR,
      public_blog_dir=PUBLIC_BLOG_DIR,
      rows=rows,
  )
  print(f"[ImageGen] Berhasil memasang {len(logs)} gambar WebP ke Astro.")
  return clean_slug, md_filepath


def update_llms_txt(title: str, slug: str, description: str):
  if not os.path.exists(LLMS_TXT_PATH):
    return
  with open(LLMS_TXT_PATH, "r", encoding="utf-8") as f:
    content = f.read()

  entry = f"- [{title}](https://netmediatop.com{slug}): {description}\n"
  if slug not in content:
    with open(LLMS_TXT_PATH, "w", encoding="utf-8", newline="\n") as f:
      f.write(content.rstrip() + "\n" + entry)
    print("[GEO] public/llms.txt diperbarui.")


def main():
  print("=== Memulai Pipeline Auto-Blog NetMediaTop ===")
  master_sheet, published_sheet, experience_sheet = connect_sheets()
  all_rows = master_sheet.get_all_records()
  experience_rows = experience_sheet.get_all_records()

  target_row_idx = None
  target_data = None
  today_str = datetime.now().strftime("%Y-%m-%d")

  for idx, row in enumerate(all_rows, start=2):
    status = str(row.get("status", "")).strip().lower()
    exp_id = normalize_sheet_id(row.get("id_exp_terpilih"))
    sched_date = str(row.get("publish_date", "")).strip()
    eligible_status = "draft" if BLOG_RUN_MODE == "test" else "ready"

    if status == eligible_status and exp_id:
      if not sched_date or sched_date <= today_str:
        target_row_idx = idx
        target_data = row
        break

  if not target_data:
    print(
        f"Tidak ada topik berstatus '{eligible_status}' yang memenuhi syarat "
        "hari ini. Selesai."
    )
    return

  experience_record = get_experience_record(
      experience_rows, target_data.get("id_exp_terpilih")
  )
  experience_parts = [
      str(experience_record.get("studi_kasus_singkat", "")).strip(),
      str(experience_record.get("hasil_metrik", "")).strip(),
  ]
  target_data["experience_text"] = "\n".join(part for part in experience_parts if part)
  if not target_data["experience_text"]:
    raise ValueError(
        f"Data pengalaman id_exp '{target_data.get('id_exp_terpilih')}' "
        "tidak memiliki studi_kasus_singkat atau hasil_metrik."
    )

  keyword = target_data.get("target_keyword")
  category = normalize_category(target_data.get("cluster_kategori", "jasa seo"))
  pub_date = str(target_data.get("publish_date") or today_str).strip()

  print(f"[1/4] Memproses topik: '{keyword}' (Kategori: {category})")
  internal_links = get_cluster_internal_links(
      published_sheet, category, target_data.get("internal_link_urls", "")
  )

  print("[2/4] Menghasilkan artikel via Groq API...")
  article_data = generate_article_with_groq(target_data, internal_links)
  print("[3/4] Menyimpan artikel dan membuat gambar...")
  slug, _ = build_astro_post_and_images(article_data, category, pub_date)
  update_llms_txt(
      article_data["title"],
      f"/blog/{slug}",
      article_data["description"],
  )
  print(f"[4/4] Artikel '{article_data['title']}' berhasil dibuat.")


if __name__ == "__main__":
  main()
