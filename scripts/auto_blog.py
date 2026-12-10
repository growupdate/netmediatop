from datetime import datetime, timezone
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

import gspread
from openai import APIStatusError, BadRequestError, OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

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
GROQ_PLANNER_MODEL = os.environ.get("GROQ_PLANNER_MODEL", GROQ_MODEL)
GROQ_AUDITOR_MODEL = os.environ.get("GROQ_AUDITOR_MODEL", GROQ_MODEL)

SHEET_ID = os.environ.get("SHEET_ID")
GOOGLE_CREDS_JSON = os.environ.get("GOOGLE_SHEETS_CREDENTIALS")
BLOG_RUN_MODE = os.environ.get("BLOG_RUN_MODE", "publish").strip().lower()

ARTICLE_MIN_WORDS = 750
ARTICLE_MAX_WORDS = 1350
MIN_KPI_THRESHOLD = 85

SERVICE_LINKS = {
    "jasa pembuatan website": "/services/jasa-pembuatan-website",
    "jasa seo": "/services/jasa-seo",
    "jasa iklan google ads": "/services/jasa-iklan-google-ads",
    "jasa iklan facebook": "/services/jasa-iklan-facebook",
    "jasa konten sosmed": "/services/jasa-konten-sosmed",
    "penulis artikel": "/services/penulis-artikel",
    "studi kasus": "/studi-kasus",
}


# =====================================================================
# 1. SKEMA PYDANTIC MULTI-AGEN (STRICT SCHEMA COMPATIBLE DENGAN GROQ)
# =====================================================================


class SemanticTriple(BaseModel):
  model_config = ConfigDict(extra="forbid")

  subject: str = Field(description="Entitas subjek utama")
  predicate: str = Field(description="Relasi atau kata kerja penghubung")
  object: str = Field(description="Entitas objek atau dampak terukur")


class OntologyBlueprint(BaseModel):
  model_config = ConfigDict(extra="forbid")

  central_entity: str = Field(description="Entitas utama topik artikel")
  target_entities: list[str] = Field(
      description="Daftar 8-12 entitas teknis dan semantik wajib dalam silo"
  )
  semantic_triples: list[SemanticTriple] = Field(
      description="Minimal 5 relasi Subjek-Predikat-Objek untuk mengunci Knowledge Graph"
  )
  aeo_opening_answer: str = Field(
      description="Draf jawaban langsung 40-50 kata untuk paragraf pertama artikel"
  )
  geo_table_ideas: list[str] = Field(
      description="Ide topik untuk 4 tabel Markdown berbeda berbasis data atau komparasi"
  )


class GeneratedArticle(BaseModel):
  model_config = ConfigDict(extra="forbid")

  title: str = Field(description="Judul artikel H1 yang dioptimasi CTR dan intent")
  slug: str = Field(description="Slug URL lowercase dipisah tanda hubung")
  description: str = Field(description="Meta description 140-155 karakter")
  tags: list[str] = Field(description="3-5 tag kategori relevan")
  keywords: list[str] = Field(description="5-8 kata kunci utama dan LSI")
  markdown_body: str = Field(description="Isi lengkap artikel Markdown 750-1350 kata")


class SectionExpansion(BaseModel):
  model_config = ConfigDict(extra="forbid")

  heading: str = Field(description="Teks H2 yang sudah ada dan akan diperluas")
  content: str = Field(description="Paragraf tambahan untuk bagian H2 tersebut")


class ArticleExpansion(BaseModel):
  model_config = ConfigDict(extra="forbid")

  expansions: list[SectionExpansion]


class KPIAuditResult(BaseModel):
  model_config = ConfigDict(extra="forbid")

  seo_score: int = Field(
      description="Skor 0-100: kesesuaian search intent, struktur H2-H3, dan semantic triples"
  )
  aeo_score: int = Field(
      description="Skor 0-100: paragraf pembuka <=50 kata dan jawaban FAQ 40-55 kata langsung ke inti"
  )
  geo_score: int = Field(
      description="Skor 0-100: keberadaan 4 tabel berbeda, kepadatan fakta, dan nol angka fiktif"
  )
  eeat_score: int = Field(
      description="Skor 0-100: fidelitas studi kasus nyata, sudut pandang praktisi, dan nol klise AI"
  )
  kg_entity_coverage_percent: int = Field(
      description="Persentase 0-100 entitas wajib dan semantic triples yang muncul alami di artikel"
  )
  passed: bool = Field(
      description="True HANYA JIKA semua skor KPI >= 85 dan kg_entity_coverage_percent >= 85"
  )
  revision_instructions: list[str] = Field(
      description="Daftar instruksi perbaikan spesifik per bagian jika passed bernilai False"
  )


# =====================================================================
# 2. KONEKSI & UTILITAS GROQ API + GOOGLE SHEETS
# =====================================================================


def normalize_category(value: str) -> str:
  category = str(value or "").strip().lower()
  return "jasa seo" if category == "seo" else category


def get_groq_client() -> OpenAI:
  if not GROQ_API_KEY:
    raise ValueError("Environment variable GROQ_API_KEY belum diatur.")
  return OpenAI(
      api_key=GROQ_API_KEY,
      base_url="https://api.groq.com/openai/v1",
  )


def groq_chat_completion(client: OpenAI, **request_kwargs):
  """Ulangi permintaan setelah jeda yang diminta Groq saat terkena HTTP 429."""
  max_rate_limit_retries = 3
  for retry_index in range(max_rate_limit_retries + 1):
    try:
      return client.chat.completions.create(**request_kwargs)
    except APIStatusError as exc:
      if exc.status_code != 429 or retry_index >= max_rate_limit_retries:
        raise

      retry_after = None
      response_headers = getattr(getattr(exc, "response", None), "headers", {})
      for header_name in ("retry-after", "Retry-After"):
        if response_headers.get(header_name):
          try:
            retry_after = float(response_headers[header_name])
          except (TypeError, ValueError):
            retry_after = None
          break

      if retry_after is None:
        match = re.search(r"try again in\s+([\d.]+)\s*s", str(exc), flags=re.IGNORECASE)
        retry_after = float(match.group(1)) if match else 10 * (retry_index + 1)

      wait_seconds = min(65, max(1, retry_after + 1))
      print(
          f"   -> [Groq 429] Batas token tercapai; menunggu {wait_seconds:.0f} detik "
          f"sebelum retry {retry_index + 1}/{max_rate_limit_retries}."
      )
      time.sleep(wait_seconds)


def connect_sheets():
  if not GOOGLE_CREDS_JSON or not SHEET_ID:
    raise ValueError(
        "Environment variable GOOGLE_SHEETS_CREDENTIALS atau SHEET_ID belum diatur."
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
      if normalize_category(r.get("cluster_kategori", "")) == cat_clean
      and r.get("slug_url")
  ]
  service_url = SERVICE_LINKS.get(cat_clean, "/services")
  links_text = f"- Halaman Layanan Utama: [{category.title()}]({service_url})\n"
  supplied = [f"- {url}" for url in split_urls(supplied_urls)]
  links_text += "\n".join(supplied + related[-5:])
  return links_text


def update_sheet_kpis_and_status(
    master_sheet,
    row_idx: int,
    audit: KPIAuditResult,
    slug: str,
    new_status: str,
):
  """Memperbarui kolom status dan skor KPI di Master_Topik berdasarkan nama header."""
  headers = [h.strip().lower() for h in master_sheet.row_values(1)]
  notes_text = "PASSED" if audit.passed else " | ".join(audit.revision_instructions)

  updates_map = {
      "status": new_status,
      "slug_url": slug,
      "kpi_seo": audit.seo_score,
      "kpi_aeo": audit.aeo_score,
      "kpi_geo": audit.geo_score,
      "kpi_eeat": audit.eeat_score,
      "kpi_kg": audit.kg_entity_coverage_percent,
      "catatan": notes_text[:500],
  }

  cells_to_update = []
  for col_name, val in updates_map.items():
    if col_name in headers:
      col_idx = headers.index(col_name) + 1
      cells_to_update.append(gspread.Cell(row=row_idx, col=col_idx, value=val))

  if cells_to_update:
    master_sheet.update_cells(cells_to_update)
    print(f"[GSheet] Berhasil memperbarui {len(cells_to_update)} kolom KPI & status di baris {row_idx}.")
  else:
    print("[GSheet] Info: Tambahkan kolom kpi_seo, kpi_aeo, kpi_geo, kpi_eeat, kpi_kg, dan catatan di Master_Topik untuk logging otomatis.")


# =====================================================================
# 3. AGEN 1: ONTOLOGY, KNOWLEDGE GRAPH & AEO/GEO STRATEGIST
# =====================================================================


def agent_1_build_ontology_blueprint(
    client: OpenAI, row_data: dict
) -> OntologyBlueprint:
  keyword = str(row_data.get("target_keyword", "")).strip()
  category = normalize_category(row_data.get("cluster_kategori", "jasa seo"))
  lsi = row_data.get("lsi_keywords", "")
  outline = row_data.get("outline", "")
  existing_entities = row_data.get("target_entities", "")
  existing_triples = row_data.get("semantic_triples", "")

  system_msg = (
      "Kamu adalah Semantic SEO & Knowledge Graph Architect. "
      "Petakan entitas inti, relasi Subjek-Predikat-Objek, jawaban pembuka AEO, "
      "dan konsep tabel perbandingan GEO dalam JSON terstruktur."
  )
  user_msg = f"""
  Petakan Ontologi dan Knowledge Graph untuk artikel berikut:
  - Target Keyword: {keyword}
  - Silo Kategori: {category}
  - LSI Keywords: {lsi}
  - Outline Awal: {outline}
  - Entitas Existing dari Sheet (jika ada): {existing_entities}
  - Triples Existing dari Sheet (jika ada): {existing_triples}

  Tugas:
  1. Tentukan Central Entity dan 8-12 Target Entities teknis yang membangun Topical Authority di silo '{category}'.
  2. Susun minimal 5 Semantic Triples (Subject -> Predicate -> Object) yang faktual dan logis.
  3. Rancang 'aeo_opening_answer' sepanjang 40-50 kata yang menjawab langsung '{keyword}' tanpa basa-basi.
  4. Rancang 4 konsep tabel perbandingan/audit berbeda untuk optimasi sitasi AI (GEO).
  """

  try:
    response = groq_chat_completion(
        client,
        model=GROQ_PLANNER_MODEL,
        messages=[
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
        temperature=0.2,
        max_completion_tokens=2048,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "ontology_blueprint",
                "strict": True,
                "schema": OntologyBlueprint.model_json_schema(),
            },
        },
    )
  except BadRequestError as exc:
    detail = exc.body if exc.body is not None else str(exc)
    raise RuntimeError(f"Groq menolak request Agen 1 Ontology (HTTP 400): {detail}") from exc

  content = response.choices[0].message.content
  if not content:
    raise ValueError("Agen 1 (Ontology) gagal mengembalikan respons.")
  return OntologyBlueprint.model_validate(json.loads(content))


# =====================================================================
# 4. AGEN 2 & AGEN 4: SEMANTIC WRITER + ADVERSARIAL KPI AUDITOR LOOP
# =====================================================================


def generate_and_audit_article(
    client: OpenAI,
    row_data: dict,
    internal_links: str,
    ontology: OntologyBlueprint,
) -> tuple[dict, KPIAuditResult]:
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

  triples_formatted = "\n".join(
      f"- [{t.subject}] -> {t.predicate} -> [{t.object}]"
      for t in ontology.semantic_triples
  )

  writer_system_instruction = """
Kamu adalah Senior SEO Content Strategist dan Praktisi Digital Marketing di NetMediaTop.
Tugasmu menulis artikel blog bahasa Indonesia yang memenuhi standar SEO, AEO (Answer Engine Optimization), GEO (Generative Engine Optimization), E-E-A-T, serta Ontologi Knowledge Graph.

ATURAN STRUKTUR DAN KPI:
1. TEMPLATE SUDAH MENAMPILKAN JUDUL SEBAGAI H1. Jangan tulis ulang judul, jangan buat heading H1 (`#`) di `markdown_body`; mulai langsung dengan paragraf pembuka.
2. Jawaban AEO: paragraf pertama maksimal 50 kata (ideal 40-50 kata), langsung menjawab target keyword, dan menebalkan jawaban inti.
3. Heading: susun 8-9 bagian utama sebagai H2 (`##`), termasuk H2 "Studi Kasus", H2 "Indikator Evaluasi dan Pengukuran Hasil", dan H2 "FAQ". Gunakan H3 (`###`) hanya untuk subbagian. Alokasikan sekitar 100-120 kata per H2 non-FAQ, 30-40 kata untuk pembuka, 30-40 kata per jawaban FAQ, serta 50-60 kata untuk penutup.
4. PLACEHOLDER GAMBAR (WAJIB PERSIS): letakkan `{{hero}}` tepat setelah paragraf pembuka; `{{slot1}}`, `{{slot2}}`, dan `{{slot3}}` masing-masing setelah bagian H2 utama yang berbeda; letakkan `{{cta}}` di bagian CTA menjelang penutup.
5. ONTOLOGI & KNOWLEDGE GRAPH: gunakan seluruh entitas target dan relasi Subjek-Predikat-Objek secara alami dan eksplisit dalam kalimat.
6. Tabel dan GEO: buat 4 tabel Markdown dengan informasi yang berbeda (misalnya prioritas audit, rencana konten, indikator evaluasi, dan perbandingan pilihan). Jangan membuat angka, harga, target, atau simulasi anggaran yang tidak ada di data. Jika data angka tidak tersedia, gunakan tabel kualitatif.
7. E-E-A-T: buat studi kasus murni berdasarkan data pengalaman yang diberikan. Jangan mengarang hasil, klaim, angka, atau klien. Sebut angka studi kasus HANYA di bagian H2 Studi Kasus; jangan ulangi angka tersebut di bagian lain.
8. FAQ: jawab PAA yang relevan di satu H2 FAQ. Tulis pertanyaan eksplisit (H3) dan jawaban langsung 2-3 kalimat sepanjang 40-55 kata.
9. Internal link: gunakan HANYA URL dari daftar internal yang tersedia. Sisipkan 2-3 tautan klaster di bagian tengah dan 1 tautan ke halaman layanan utama di CTA penutup menggunakan anchor text deskriptif `[teks](URL)`. Jangan membuat bagian "Referensi" atau daftar tautan di akhir artikel.
10. Panjang `markdown_body` wajib 750-1350 kata (targetkan 900-1100 kata).
11. Dilarang menggunakan klise pembuka seperti "Di era digital saat ini...", "Dalam dunia yang terus berkembang...", "Tidak dapat dipungkiri bahwa...", atau "Kesimpulannya,".
12. Output HARUS berupa satu objek JSON valid dengan enam field wajib: `title`, `slug`, `description`, `tags`, `keywords`, dan `markdown_body`.
"""

  user_prompt = f"""
Buat artikel lengkap 750-1350 kata (target sekitar 900-1100 kata) pada field `markdown_body` berdasarkan spesifikasi berikut:

[IDENTITAS & INTENT]
- Target Keyword: {keyword}
- Kategori Cluster: {category}
- Search Intent: {search_intent}
- Target Audiens: {audience}
- Lokasi Fokus: {location}
- Sudut Pandang Unik (Unique Angle): {angle}
- Pain Point Pembaca: {pain_point}
- Solusi yang Ditawarkan: {solution}

[ONTOLOGI & KNOWLEDGE GRAPH]
- Central Entity: {ontology.central_entity}
- Target Entities Wajib: {", ".join(ontology.target_entities)}
- Semantic Triples Wajib:
{triples_formatted}

[STRUKTUR AEO & GEO]
- Referensi Pembuka AEO (40-50 kata): {ontology.aeo_opening_answer}
- Outline Utama: {outline}
- LSI Keywords: {lsi}
- Pertanyaan Pengguna (PAA) untuk H2 FAQ: {paa}
- Rekomendasi Topik 4 Tabel GEO: {", ".join(ontology.geo_table_ideas)}
- Data Fakta & Angka Valid (GEO): {geo_data}
- Ringkasan Sumber Terverifikasi: {source_summary}

[E-E-A-T & TAUTAN]
- Data Pengalaman Nyata (dari bank_pengalaman; gunakan apa adanya di H2 Studi Kasus): {experience}
- URL Sumber Referensi (jangan mengarang isi sumber): {references}
- Tautan Eksternal yang Boleh Digunakan: {external_links}
- Arahan CTA: {cta}
- Daftar Internal Link Silo Tersedia:
{internal_links}

Kembalikan artikel lengkap dalam JSON sesuai enam field wajib: title, slug, description, tags, keywords, markdown_body.
"""

  retry_instructions = []
  max_attempts = 3
  last_article = None
  last_audit = None

  for attempt in range(1, max_attempts + 1):
    messages = [
        {"role": "system", "content": writer_system_instruction},
        {
            "role": "user",
            "content": user_prompt
            + ("\n\n" + "\n\n".join(retry_instructions) if retry_instructions else ""),
        },
    ]
    print(f"   -> [Agen 2: Writer] Menyusun draf via Groq (Percobaan {attempt}/{max_attempts})...")
    try:
      response = groq_chat_completion(
          client,
          model=GROQ_MODEL,
          messages=messages,
          max_completion_tokens=3200,
          temperature=0.35,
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
    except APIStatusError as exc:
      if exc.status_code == 413:
        raise RuntimeError(
            "Request penulisan artikel melewati batas token per menit Groq. "
            "Batas output sudah dipangkas; ringkas data pada baris Sheet atau "
            "gunakan tier Groq dengan limit TPM lebih tinggi."
        ) from exc
      raise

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

    last_article = article

    # Lapis 1: Validasi Deterministik Python (Panjang kata, AEO opening, H2, Tabel, Link, Placeholder)
    try:
      validate_article_deterministic(article, internal_links)
    except ValueError as det_err:
      print(f"   -> [Validator Teknis] Gagal: {det_err}")
      current_word_count = len(article["markdown_body"].split())
      if current_word_count < ARTICLE_MIN_WORDS:
        print("   -> [Writer] Menambah isi pada H2 yang sudah ada...")
        article = expand_short_article(
            client=client,
            article_data=article,
            experience=experience,
            geo_data=geo_data,
            source_summary=source_summary,
            outline=outline,
        )
        last_article = article
        try:
          validate_article_deterministic(article, internal_links)
        except ValueError as expansion_err:
          if "Panjang artikel di luar target" in str(expansion_err):
            raise ValueError(
                "Artikel masih di bawah target setelah dua ekspansi terarah: "
                f"{expansion_err}"
            ) from expansion_err
          print(f"   -> [Validator Teknis] Setelah ekspansi: {expansion_err}")
          if attempt < max_attempts:
            retry_instructions.append(
                f"Perbaiki validasi teknis ini tanpa mengurangi panjang artikel: {expansion_err} "
                "Pertahankan isi, fakta, tautan, dan placeholder gambar. Kembalikan JSON lengkap."
            )
            continue
          raise
        print(
            "   -> [Validator Teknis] Lolos setelah ekspansi "
            f"({len(article['markdown_body'].split())} kata)."
        )
      else:
        if attempt < max_attempts:
          retry_instructions.append(
              f"Perbaiki artikel agar lolos validasi teknis berikut: {det_err} "
              "Pertahankan fakta sumber, semua placeholder gambar ({{hero}}, {{slot1}}, "
              "{{slot2}}, {{slot3}}, {{cta}}), dan kembalikan JSON lengkap sesuai skema."
          )
          continue
        raise

    # Lapis 2: Audit KPI & Adversarial Critic oleh Agen 4
    print("   -> [Agen 4: KPI Critic] Mengaudit standar SEO, AEO, GEO, E-E-A-T, dan KG...")
    audit = agent_4_audit_kpi(client, article, ontology, experience)
    last_audit = audit
    print(
        f"      Skor KPI -> SEO:{audit.seo_score} | AEO:{audit.aeo_score} | "
        f"GEO:{audit.geo_score} | EEAT:{audit.eeat_score} | KG:{audit.kg_entity_coverage_percent}%"
    )

    is_all_above_threshold = (
        audit.passed
        and audit.seo_score >= MIN_KPI_THRESHOLD
        and audit.aeo_score >= MIN_KPI_THRESHOLD
        and audit.geo_score >= MIN_KPI_THRESHOLD
        and audit.eeat_score >= MIN_KPI_THRESHOLD
        and audit.kg_entity_coverage_percent >= MIN_KPI_THRESHOLD
    )

    if is_all_above_threshold:
      return article, audit

    if attempt < max_attempts:
      feedback_list = "\n".join(f"- {item}" for item in audit.revision_instructions)
      print("   -> [Self-Correction Loop] Memicu revisi otomatis berdasarkan catatan auditor...")
      retry_instructions.append(
          "REVISI KUALITAS KPI (Skor belum mencapai target 85 di semua metrik):\n"
          f"{feedback_list}\n"
          "Perbaiki HANYA kelemahan yang disebutkan di atas tanpa merusak struktur heading, "
          "rentang kata (750-1350 kata), placeholder gambar, atau aturan internal link. "
          "Kembalikan objek JSON lengkap sesuai skema."
      )

  return last_article, last_audit


def agent_4_audit_kpi(
    client: OpenAI,
    article: dict,
    ontology: OntologyBlueprint,
    experience_source: str,
) -> KPIAuditResult:
  system_msg = (
      "Kamu adalah Senior Content Strategist & Google Quality Rater. "
      "Audit artikel secara objektif berdasarkan 5 pilar KPI: SEO, AEO, GEO, E-E-A-T, "
      "dan cakupan entitas Knowledge Graph."
  )
  audit_prompt = f"""
  Audit artikel berikut berdasarkan 5 pilar KPI ketat:
  1. SEO (0-100): Intent terjawab di awal, struktur 8-9 H2 logis, semantic triples ({[t.model_dump() for t in ontology.semantic_triples]}) tertanam alami.
  2. AEO (0-100): Paragraf pertama <= 50 kata langsung menjawab inti, dan setiap jawaban FAQ 40-55 kata tanpa basa-basi.
  3. GEO (0-100): Terdapat 4 tabel Markdown berbeda yang padat informasi, serta tidak ada angka statistik/harga fiktif di luar data input.
  4. E-E-A-T (0-100): Bagian Studi Kasus setia pada data pengalaman asli ('{experience_source}'), angka studi kasus tidak diulang di luar bagian Studi Kasus, dan bebas frasa klise AI.
  5. KG Coverage (0-100%): Persentase kemunculan entitas wajib: {ontology.target_entities}.

  Set `passed` = True HANYA JIKA seluruh skor >= 85 dan `kg_entity_coverage_percent` >= 85.
  Jika False, tuliskan daftar perbaikan spesifik pada `revision_instructions`.

  Judul: {article['title']}
  Isi Artikel:
  {article['markdown_body']}
  """

  try:
    response = groq_chat_completion(
        client,
        model=GROQ_AUDITOR_MODEL,
        messages=[
            {"role": "system", "content": system_msg},
            {"role": "user", "content": audit_prompt},
        ],
        temperature=0.1,
        max_completion_tokens=2048,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "kpi_audit_result",
                "strict": True,
                "schema": KPIAuditResult.model_json_schema(),
            },
        },
    )
  except BadRequestError as exc:
    detail = exc.body if exc.body is not None else str(exc)
    raise RuntimeError(f"Groq menolak request Agen 4 Auditor (HTTP 400): {detail}") from exc

  content = response.choices[0].message.content
  if not content:
    raise ValueError("Agen 4 (KPI Auditor) gagal mengembalikan respons.")
  return KPIAuditResult.model_validate(json.loads(content))


# =====================================================================
# 5. AGEN 3: INJEKSI TECHNICAL SCHEMA JSON-LD (KNOWLEDGE GRAPH + FAQ)
# =====================================================================


def agent_3_generate_json_ld(
    client: OpenAI,
    article: dict,
    ontology: OntologyBlueprint,
    category: str,
    pub_date: str,
) -> str:
  system_msg = (
      "Kamu adalah Technical SEO Engineer. Hasilkan HANYA objek JSON valid untuk "
      "Schema.org (@context dan @graph) tanpa blok Markdown atau tag script."
  )
  schema_prompt = f"""
  Buat objek JSON Schema.org valid untuk artikel berikut:
  - Headline: {article['title']}
  - Description: {article['description']}
  - URL: https://netmediatop.com/blog/{article['slug']}
  - DatePublished: {pub_date}
  - Author: Tri Pudjo (Organization: NetMediaTop, https://netmediatop.com)
  - Central Entity: {ontology.central_entity}
  - Mentions Entities: {ontology.target_entities[:6]}
  - Kategori Layanan: {category}

  Aturan ketat:
  1. Gunakan `@graph` yang memuat `BlogPosting` dan `FAQPage` (ekstrak pertanyaan dan jawaban dari bagian H2 FAQ di artikel).
  2. Gunakan properti `about` dan `mentions` pada `BlogPosting` untuk mengikat entitas Knowledge Graph. JANGAN mengarang URL Wikidata jika tidak yakin.
  3. Kembalikan HANYA objek JSON murni yang valid.

  Isi Artikel untuk ekstraksi FAQ:
  {article['markdown_body']}
  """

  try:
    response = groq_chat_completion(
        client,
        model=GROQ_PLANNER_MODEL,
        messages=[
            {"role": "system", "content": system_msg},
            {"role": "user", "content": schema_prompt},
        ],
        temperature=0.0,
        max_completion_tokens=2048,
        response_format={"type": "json_object"},
    )
  except BadRequestError as exc:
    detail = exc.body if exc.body is not None else str(exc)
    raise RuntimeError(f"Groq menolak request Agen 3 JSON-LD (HTTP 400): {detail}") from exc

  raw_json = (response.choices[0].message.content or "").strip()
  parsed = json.loads(raw_json)
  formatted_json = json.dumps(parsed, ensure_ascii=False, indent=2)
  return f'\n\n<script type="application/ld+json">\n{formatted_json}\n</script>\n'


# =====================================================================
# 6. VALIDATOR DETERMINISTIK PYTHON
# =====================================================================


def normalize_internal_url(url: str) -> str | None:
  parsed = urlsplit(url.strip())
  if parsed.netloc and parsed.netloc.lower() not in {
      "netmediatop.com",
      "www.netmediatop.com",
  }:
    return None
  if parsed.netloc or url.startswith("/"):
    return parsed.path.rstrip("/") or "/"
  return None


def validate_article_deterministic(article_data: dict, internal_links: str = ""):
  body = article_data.get("markdown_body", "")
  word_count = len(body.split())
  if word_count < ARTICLE_MIN_WORDS or word_count > ARTICLE_MAX_WORDS:
    raise ValueError(
        f"Panjang artikel di luar target ({word_count} kata). "
        f"Target {ARTICLE_MIN_WORDS}-{ARTICLE_MAX_WORDS} kata."
    )

  if re.search(r"(?m)^#\s+", body):
    raise ValueError("Struktur gagal: markdown_body tidak boleh berisi H1 (`#`) karena template sudah membuat H1.")

  paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
  if paragraphs:
    first_para_clean = re.sub(r"[*_`~]", "", paragraphs[0])
    first_para_words = len(first_para_clean.split())
    if first_para_words > 58:
      raise ValueError(
          f"Validasi AEO gagal: Paragraf pertama terlalu panjang ({first_para_words} kata); "
          "maksimal 50 kata untuk Featured Snippet."
      )

  headings = re.findall(r"(?m)^##\s+(.+?)\s*$", body)
  first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
  first_line = re.sub(r"[*_`~]", "", first_line).strip()
  title = str(article_data.get("title", "")).strip().casefold()
  if first_line.lstrip("# ").strip().casefold() == title:
    raise ValueError("Struktur gagal: judul artikel terduplikasi di awal markdown_body.")

  if not 8 <= len(headings) <= 9:
    raise ValueError(
        f"Struktur gagal: ditemukan {len(headings)} H2; target wajib 8-9 bagian utama."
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
  plain_link_labels = re.sub(r"[*_`]", "", body)

  if re.search(
      r"(?im)^(?:#{2,3}\s*(?:referensi|sumber|link internal tambahan|tautan tambahan)\b|"
      r"\s*(?:referensi(?: eksternal)?|link internal tambahan|tautan tambahan)"
      r"\s*:?\s*(?:$|\[|https?://))",
      plain_link_labels,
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
        "Internal linking gagal: artikel memakai tautan internal di luar silo yang diberikan."
    )

  service_match = re.search(
      r"Halaman Layanan Utama:\s*\[[^\]]+\]\(([^)]+)\)", internal_links
  )
  service_path = normalize_internal_url(service_match.group(1)) if service_match else None
  if service_path and service_path not in article_internal_paths:
    raise ValueError(
        "Internal linking gagal: wajib menautkan halaman layanan utama secara natural di CTA."
    )

  minimum_links = min(2, len(available_paths))
  if len(article_internal_paths) < minimum_links:
    raise ValueError(
        f"Internal linking gagal: hanya {len(article_internal_paths)} tautan internal unik; "
        f"minimal {minimum_links} dari daftar silo."
    )
  if len(article_internal_paths) > 4:
    raise ValueError(
        "Internal linking gagal: gunakan maksimal 4 tautan internal unik."
    )

  forbidden_phrases = [
      "di era digital saat ini",
      "dalam dunia yang terus berkembang",
      "tidak dapat dipungkiri bahwa",
      "kesimpulannya,",
  ]
  body_lower = body.lower()
  for phrase in forbidden_phrases:
    if phrase in body_lower:
      raise ValueError(
          f"Validasi Kualitas gagal: Ditemukan frasa klise AI '{phrase}'."
      )


def expand_short_article(
    client: OpenAI,
    article_data: dict,
    experience: str,
    geo_data: str,
    source_summary: str,
    outline: str,
) -> dict:
  """Tambahkan isi ke H2 yang ada tanpa meminta model menulis ulang artikel."""
  article = dict(article_data)

  for expansion_attempt in range(1, 3):
    body = article["markdown_body"]
    word_count = len(body.split())
    if word_count >= ARTICLE_MIN_WORDS:
      break
    if word_count > ARTICLE_MAX_WORDS:
      raise ValueError(
          f"Ekspansi artikel melewati batas ({word_count} kata; maksimal "
          f"{ARTICLE_MAX_WORDS})."
      )

    headings = re.findall(r"(?m)^##\s+(.+?)\s*$", body)
    candidates = [
        heading for heading in headings
        if not any(term in heading.casefold() for term in ("faq", "studi kasus", "indikator evaluasi"))
    ]
    if len(candidates) < 3:
      candidates = [heading for heading in headings if "faq" not in heading.casefold()]
    selected_headings = candidates[:3]
    if not selected_headings:
      raise ValueError("Tidak ada bagian H2 yang dapat diperluas dengan aman.")

    words_to_add = min(
        700,
        max(250, ARTICLE_MIN_WORDS - word_count + 150),
    )
    prompt = f"""Draf artikel berjumlah {word_count} kata dan harus mencapai minimal
{ARTICLE_MIN_WORDS} kata. Buat tepat tiga tambahan untuk memperluas draf sekitar
{words_to_add} kata total. Bagi tambahan secara merata pada tiga H2 yang diizinkan.

Aturan:
- Kembalikan JSON sesuai skema: expansions berisi objek heading dan content.
- Nilai heading harus persis salah satu dari daftar ini: {json.dumps(selected_headings, ensure_ascii=False)}.
- Isi content hanya paragraf tambahan, tanpa mengulang judul heading.
- Jangan menulis ulang, meringkas, atau menghapus draf yang ada.
- Jangan membuat angka, hasil studi kasus, sumber, janji hasil, atau klaim faktual baru.
- Pertahankan fokus outline dan target pembaca. Tambahkan langkah praktis, kriteria keputusan,
  penjelasan sebab-akibat, dan contoh kualitatif yang tidak mengada-ada.
- Jangan menambahkan H1/H2, URL, tautan, atau placeholder gambar baru.

Data fakta yang tersedia:
- Pengalaman nyata: {experience}
- Fakta GEO: {geo_data}
- Ringkasan sumber: {source_summary}
- Outline: {outline}

Draf saat ini:
{body}
"""
    try:
      response = groq_chat_completion(
          client,
          model=GROQ_MODEL,
          messages=[
              {
                  "role": "system",
                  "content": "Kamu editor yang hanya menambahkan paragraf akurat ke bagian artikel yang ditentukan.",
              },
              {"role": "user", "content": prompt},
          ],
          max_completion_tokens=1800,
          temperature=0.25,
          response_format={
              "type": "json_schema",
              "json_schema": {
                  "name": "article_expansion",
                  "strict": True,
                  "schema": ArticleExpansion.model_json_schema(),
              },
          },
      )
    except APIStatusError as exc:
      if exc.status_code == 413:
        raise RuntimeError(
            "Request ekspansi artikel melewati batas TPM Groq. Ringkas data fakta "
            "atau gunakan limit TPM yang lebih tinggi."
        ) from exc
      raise

    content = response.choices[0].message.content
    if not content:
      raise ValueError("Groq tidak mengembalikan paragraf ekspansi artikel.")
    try:
      expansion = ArticleExpansion.model_validate(json.loads(content))
    except (json.JSONDecodeError, ValidationError) as exc:
      raise ValueError("JSON ekspansi artikel dari Groq tidak valid.") from exc

    heading_positions = {}
    matches = list(re.finditer(r"(?m)^##\s+(.+?)\s*$", body))
    for index, match in enumerate(matches):
      heading_positions[match.group(1).strip()] = (
          matches[index + 1].start() if index + 1 < len(matches) else len(body)
      )

    insertions = []
    seen_headings = set()
    for section in expansion.expansions:
      heading = section.heading.strip()
      if heading not in selected_headings or heading not in heading_positions:
        raise ValueError(f"Ekspansi memakai H2 yang tidak diizinkan: '{heading}'.")
      if heading in seen_headings:
        raise ValueError(f"Ekspansi mengulang H2 '{heading}'.")
      extra_content = section.content.strip()
      if not extra_content or re.search(r"(?m)^#{1,2}\s+", extra_content):
        raise ValueError(f"Konten ekspansi untuk H2 '{heading}' tidak valid.")
      seen_headings.add(heading)
      insertions.append((heading_positions[heading], extra_content))

    if len(insertions) != 3:
      raise ValueError("Groq harus mengembalikan tambahan untuk tiga bagian H2.")
    addition_budget = min(
        ARTICLE_MAX_WORDS - word_count,
        words_to_add + 120,
    )
    remaining_budget = addition_budget
    remaining_sections = len(insertions)
    bounded_insertions = []
    for position, extra_content in insertions:
      section_budget = (remaining_budget + remaining_sections - 1) // remaining_sections
      sentences = re.split(r"(?<=[.!?])\s+", extra_content)
      accepted_sentences = []
      accepted_words = 0
      for sentence in sentences:
        sentence_words = sentence.split()
        if accepted_words + len(sentence_words) <= section_budget:
          accepted_sentences.append(sentence)
          accepted_words += len(sentence_words)
          continue
        if not accepted_sentences and section_budget:
          accepted_sentences.append(" ".join(sentence_words[:section_budget]))
          accepted_words = section_budget
        break
      bounded_content = " ".join(accepted_sentences).strip()
      if bounded_content:
        bounded_insertions.append((position, bounded_content))
      remaining_budget -= accepted_words
      remaining_sections -= 1

    for position, extra_content in sorted(bounded_insertions, reverse=True):
      body = body[:position].rstrip() + "\n\n" + extra_content + "\n\n" + body[position:].lstrip()
    article["markdown_body"] = body

  return article


# =====================================================================
# 7. BUILD FILE ASTRO, GAMBAR WEBP & UPDATE LLMS.TXT
# =====================================================================


def build_astro_post_and_images(
    article_data: dict,
    category: str,
    pub_date: str,
    json_ld_script: str,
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
  full_content = (
      frontmatter
      + article_data["markdown_body"].strip()
      + json_ld_script
  )
  with open(md_filepath, "w", encoding="utf-8", newline="\n") as f:
    f.write(full_content)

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


# =====================================================================
# 8. ORKESTRATOR UTAMA
# =====================================================================


def main():
  print("=== Memulai Pipeline Agentic Content Factory NetMediaTop (Groq API) ===")
  print(f"[Konfigurasi] Target panjang artikel: {ARTICLE_MIN_WORDS}-{ARTICLE_MAX_WORDS} kata.")
  groq_client = get_groq_client()
  master_sheet, published_sheet, experience_sheet = connect_sheets()
  all_rows = master_sheet.get_all_records()
  experience_rows = experience_sheet.get_all_records()

  target_row_idx = None
  target_data = None
  today_str = datetime.now().strftime("%Y-%m-%d")
  eligible_status = "draft" if BLOG_RUN_MODE == "test" else "ready"

  for idx, row in enumerate(all_rows, start=2):
    status = str(row.get("status", "")).strip().lower()
    exp_id = normalize_sheet_id(row.get("id_exp_terpilih"))
    sched_date = str(row.get("publish_date", "")).strip()

    if status == eligible_status and exp_id:
      if not sched_date or sched_date <= today_str:
        target_row_idx = idx
        target_data = row
        break

  if not target_data or target_row_idx is None:
    print(
        f"Tidak ada topik berstatus '{eligible_status}' yang memenuhi syarat hari ini. Selesai."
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

  print(f"[1/5] Memproses topik baris {target_row_idx}: '{keyword}' (Silo: {category})")
  internal_links = get_cluster_internal_links(
      published_sheet, category, target_data.get("internal_link_urls", "")
  )

  print("[2/5] Agen 1: Memetakan Ontologi, Knowledge Graph & Blueprint AEO/GEO...")
  ontology = agent_1_build_ontology_blueprint(groq_client, target_data)

  print("[3/5] Agen 2 & 4: Menulis artikel & menjalankan KPI Audit Loop...")
  article_data, audit_result = generate_and_audit_article(
      groq_client, target_data, internal_links, ontology
  )

  print("[4/5] Agen 3: Menghasilkan Technical Schema JSON-LD...")
  json_ld_script = agent_3_generate_json_ld(
      groq_client, article_data, ontology, category, pub_date
  )

  print("[5/5] Membangun file Astro Markdown, Gambar WebP, & Update Metadata...")
  slug, _ = build_astro_post_and_images(
      article_data, category, pub_date, json_ld_script
  )
  update_llms_txt(
      article_data["title"],
      f"/blog/{slug}",
      article_data["description"],
  )

  if not audit_result.passed:
    final_status = "review_kpi"
  elif BLOG_RUN_MODE == "test":
    final_status = "reviewed_test"
  else:
    final_status = "published"

  update_sheet_kpis_and_status(
      master_sheet=master_sheet,
      row_idx=target_row_idx,
      audit=audit_result,
      slug=slug,
      new_status=final_status,
  )

  print(
      f"=== Selesai! Artikel '{article_data['title']}' tersimpan "
      f"(Status GSheet: {final_status}) ==="
  )


if __name__ == "__main__":
  main()
