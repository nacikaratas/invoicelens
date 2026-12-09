# invoicelens

[![CI](https://github.com/nacikaratas/invoicelens/actions/workflows/ci.yml/badge.svg)](https://github.com/nacikaratas/invoicelens/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-15-000000?logo=nextdotjs)
![mypy](https://img.shields.io/badge/mypy-strict-2A6DB2)
![Tests](https://img.shields.io/badge/tests-103%20passing-3fb950)
![License](https://img.shields.io/badge/license-MIT-blue)

**Turns invoices (UBL e-Fatura XML, PDF, or a photo) into validated, structured data, and lets a human fix only what a checksum or an arithmetic rule says is suspicious.**

Extraction is the easy half. The hard half is knowing *when not to trust it*: a vision model that misreads one digit of a tax number still reports 95% confidence. invoicelens checks every result against rules a model cannot talk its way around (VKN/TCKN checksums, line and total arithmetic, a vendor master), caps the confidence of every field those rules implicate, and routes anything doubtful to a review screen that shows *where on the original document* each value came from.

![Reviewing a photographed invoice: the misread VKN fails its checksum, the smudged total has 55% confidence](docs/screenshots/01-review-photo.png)

| | |
|---|---|
| ![Evidence highlighted on the image](docs/screenshots/02-evidence-highlight.png) | ![Corrected and ready to approve](docs/screenshots/03-corrected-ready-to-approve.png) |
| Focus a field and its box lights up on the original | Fix the VKN: the error clears and approval unlocks |
| ![Totals that do not add up](docs/screenshots/04-arithmetic-mismatch.png) | ![Right VKN, wrong company](docs/screenshots/05-vendor-name-mismatch.png) |
| 8 500 + 1 700 is 10 200, not 10 500 (a UBL file, so confidence 100% and still wrong) | The VKN belongs to a known vendor with a different name (pg_trgm similarity) |

More: [straight-through approval](docs/screenshots/06-straight-through-approved.png) · [audit trail + stats](docs/screenshots/07-audit-trail.png) · [Swagger UI](docs/screenshots/08-swagger-ui.png)

## Features

- **Three input paths, one result shape.** UBL 2.1 / UBL-TR XML (deterministic parser, hardened against XXE and entity bombs with `defusedxml`), PDF with a text layer (rule-based extractor, Turkish and English labels), PNG/JPEG photos (any OpenAI-compatible vision model).
- **Deterministic validation** ([ADR 0001](docs/adr/0001-validation-overrules-model-confidence.md)): VKN (10 digit) and TCKN (11 digit) checksums, `qty x price = line total`, `sum(lines) = net`, per-rate VAT recomputation, `net + VAT = gross`, Turkish KDV rate set, date and currency sanity.
- **Effective confidence.** A failed rule caps the confidence of the fields it implicates (0.30 error / 0.70 warning). Below 85% or any error means a human looks; otherwise the invoice is approved straight-through.
- **Human-in-the-loop review console.** Per-field confidence bars, the original document next to the form, bounding-box highlighting on photos and text highlighting on PDF/UBL, inline corrections that re-validate, approve (blocked while errors remain) and reject.
- **Review queue built for several reviewers.** Least-confident-first, leases with `FOR UPDATE SKIP LOCKED`, optimistic locking ([ADR 0003](docs/adr/0003-review-leases-and-optimistic-locking.md)).
- **Vendor master check.** Right VKN but a different company name is flagged using `pg_trgm` `similarity()`.
- **Database-enforced integrity**: an approved invoice must add up (`CHECK`), one live invoice per (seller, number) (partial unique index), approved/rejected rows are frozen and the audit trail is append-only (triggers). See [docs/database.md](docs/database.md).
- **Provider-independent LLM layer.** Gemini (free), Groq (free) or Ollama (local) through the OpenAI-compatible API. No key needed to try it ([see below](#running-without-an-api-key)).
- **Idempotent uploads.** Same bytes return the same invoice; the same invoice in a different file returns `409 duplicate_invoice` with the existing id.

## Architecture

```mermaid
flowchart LR
    subgraph interface [Interface]
        UI[Next.js review console]
        API[FastAPI HTTP API]
    end
    subgraph application [Application]
        SVC[InvoiceService<br/>ingest · correct · approve · reject · claim]
        PIPE[ExtractionPipeline<br/>routes by file type]
    end
    subgraph domain [Domain: pure, no I/O]
        FLD[Field map + provenance]
        VAL[Validation rules<br/>VKN checksum · arithmetic]
        POL[Confidence policy]
    end
    subgraph infra [Infrastructure]
        UBL[UBL parser<br/>defusedxml]
        TXT[PDF text + rule extractor]
        LLM[OpenAI-compatible vision<br/>or offline replay]
        PG[(PostgreSQL 16<br/>constraints · triggers · SKIP LOCKED)]
    end
    UI --> API --> SVC
    SVC --> PIPE
    PIPE --> UBL & TXT & LLM
    SVC --> VAL --> POL
    SVC --> PG
    PIPE -. produces .-> FLD
```

Dependencies point inward: the domain imports nothing from the other layers, the application depends on ports (`Protocol`s), adapters are wired in one composition root.

```mermaid
sequenceDiagram
    participant U as Uploader
    participant S as InvoiceService
    participant X as Extractor
    participant D as Domain rules
    participant DB as PostgreSQL
    participant R as Reviewer
    U->>S: file (PDF / photo / UBL)
    S->>X: extract(bytes, mime)
    X-->>S: fields + model confidence + boxes
    S->>D: validate, cap confidence
    alt no errors and all fields >= 85%
        S->>DB: INSERT approved (system)
    else doubtful
        S->>DB: INSERT needs_review
        R->>DB: claim_next (SKIP LOCKED lease)
        R->>S: corrections (version n)
        S->>D: re-validate
        R->>S: approve (blocked while errors remain)
        S->>DB: UPDATE ... WHERE version = n + audit event
    end
```

## Tech stack

Python 3.11 · FastAPI · Pydantic v2 · psycopg 3 (raw SQL, no ORM) · PostgreSQL 16 (`pg_trgm`, partial indexes, triggers, `SKIP LOCKED`) · defusedxml · pypdf · httpx · Next.js 15 / React 19 / TypeScript strict · pytest + Testcontainers · ruff + mypy `--strict` · Docker Compose · GitHub Actions.

## Quick start

```bash
git clone https://github.com/nacikaratas/invoicelens && cd invoicelens
docker compose up --build
```

| Service | URL |
|---|---|
| Review console | http://localhost:3002 |
| API + Swagger | http://localhost:8000/docs |
| PostgreSQL | `localhost:5433` (`postgres`/`postgres`, db `invoicelens`) |

The stack starts with five sample invoices already loaded (a clean UBL, a UBL with a wrong total, a clean PDF, a PDF with the wrong vendor name, and a "photo" with a misread VKN and a smudged total). Open the console, press **Claim next to review**, and work the queue.

### Running without an API key

The default `EXTRACTOR=offline` needs no key and reads UBL XML and PDFs with a text layer for real. For photos it **replays recorded responses for the bundled sample photo only** (`invoicelens/samples/recordings.json`, matched by SHA-256). That recording is hand-authored to behave like a vision model on a poor photo (one misread digit, a low-confidence smudged total); it demonstrates the review flow and is **not** a model benchmark. Any other photo gets a clear error.

To read arbitrary PDFs and photos, point it at any OpenAI-compatible vision endpoint:

```bash
cp .env.example .env     # then edit
# Gemini (free tier): LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai  LLM_MODEL=gemini-2.0-flash
# Groq (free tier):   LLM_BASE_URL=https://api.groq.com/openai/v1
# Ollama (local):     LLM_BASE_URL=http://host.docker.internal:11434/v1  LLM_MODEL=llama3.2-vision
EXTRACTOR=openai LLM_API_KEY=... docker compose up --build
```

The model's output is treated as untrusted input: unknown field paths are dropped, confidences clamped, impossible boxes ignored, and every value goes through the same validation rules as any other source.

## API examples

```bash
# upload (type is sniffed from the bytes, not the Content-Type header)
curl -F file=@api/invoicelens/samples/invoice-ubl-bad-totals.xml localhost:8000/invoices

# the queue, least confident first
curl 'localhost:8000/invoices?status=needs_review'

# lease the next invoice for a reviewer
curl -X POST localhost:8000/review/claim -H 'content-type: application/json' -d '{"reviewer":"ayse"}'

# correct a field (optimistic lock on version), then approve
curl -X PATCH localhost:8000/invoices/$ID -H 'content-type: application/json' \
  -d '{"version":2,"reviewer":"ayse","corrections":{"gross_total":"10200.00"}}'
curl -X POST localhost:8000/invoices/$ID/approve -H 'content-type: application/json' -d '{"version":3,"reviewer":"ayse"}'

curl localhost:8000/invoices/$ID/events     # audit trail
curl localhost:8000/stats                   # straight-through rate, corrections
```

Errors are explicit: `415 unsupported_document`, `422 extraction_failed`, `422 invalid_transition` (e.g. approving with validation errors), `409 version_conflict`, `409 duplicate_invoice`.

## Tests

```bash
cd api
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -m "not integration"      # 80 unit tests, no Docker
pytest -m integration            # 23 tests on real PostgreSQL 16 via Testcontainers (needs Docker)
ruff check . && ruff format --check . && mypy invoicelens tests
```

**103 tests.** Worth calling out:

- every single-digit misread of a VKN is rejected by the checksum (exhaustive: 10 positions x 9 digits);
- XXE and "billion laughs" XML are refused;
- LLM output hardening (unknown paths, out-of-range confidence, boxes outside the image);
- real-PostgreSQL tests for the `CHECK`, the freeze and append-only triggers, the duplicate index, **20 threads racing for 12 invoices (each gets exactly one)**, **8 concurrent editors of one version (exactly one wins)**, and the queue's `EXPLAIN` using the partial index;
- the full HTTP flow end-to-end on the bundled samples: upload, reject approval with errors, correct, stale-version conflict, approve, audit trail.

## Project structure

```
api/invoicelens/
  domain/          fields · taxid (VKN/TCKN) · parsing · invoice · validation · review (pure, no I/O)
  application/     ports · pipeline (routing) · service (use cases)
  infrastructure/  ubl · heuristic (PDF text) · pdf_text · llm (OpenAI-compatible + replay) · pg · migrate
  interface/       api (FastAPI) · schemas
  samples/         bundled invoices + recorded photo extraction
api/tests/         unit + Testcontainers integration + HTTP e2e
api/tools/         make_samples.py (regenerates the samples)
db/migrations/     versioned SQL
web/               Next.js review console + Playwright screenshot script
docs/              database.md · adr/ · explain-queries.txt · screenshots/
```

## Engineering decisions

- [ADR 0001: Deterministic validation overrules model confidence](docs/adr/0001-validation-overrules-model-confidence.md)
- [ADR 0002: A flat map of field paths with provenance](docs/adr/0002-flat-field-map-with-provenance.md)
- [ADR 0003: Review leases with SKIP LOCKED, plus optimistic locking](docs/adr/0003-review-leases-and-optimistic-locking.md)
- [Database design, indexes and measured `EXPLAIN` plans](docs/database.md)

Measured, not claimed: on 200 000 invoices the review-queue query takes 0.15 ms with the partial index and 18.7 ms without; the partial index is 56 kB against 8.5 MB for the primary key.

## Limitations and roadmap

- **No accuracy benchmark yet.** The offline photo path is a replayed fixture. A real evaluation needs a labelled invoice set run through a real model; that is the first roadmap item.
- Scanned (image-only) PDFs are refused with an explanation; rasterising pages to feed the vision model is next.
- No authentication: the reviewer name is a plain field. Put it behind your SSO before real use.
- Multi-currency totals, withholding tax (tevkifat) and e-Arsiv PDF/A-3 embedded XML are out of scope.
- Roadmap: labelled evaluation set + per-field accuracy report, PDF rasterising, VKN verification against the GIB lookup, webhooks on approval, export to the Ledgerline double-entry API ([ledger-core](https://github.com/nacikaratas/ledger-core)).

## Live demo (free tiers)

Frontend on Vercel, API on Render or Koyeb, database on Neon (free, supports `pg_trgm`):

1. Neon: create a project, copy the connection string.
2. Render/Koyeb: new web service from this repo, Dockerfile `api/Dockerfile` with the repository root as build context, env `DATABASE_URL=<neon string>`, `CORS_ORIGINS=https://<your-vercel-app>`, `DEMO_SEED=true`. Migrations run on start.
3. Vercel: import the repo, root directory `web`, env `NEXT_PUBLIC_API_URL=https://<your-api-host>`.

## License

MIT

---

## 🇹🇷 Türkçe Özet

**invoicelens**, faturaları (UBL e-Fatura XML, PDF veya fotoğraf) okuyup yapılandırılmış veriye çevirir; asıl değeri ise *neye güvenilmemesi gerektiğini* bilmesidir. Bir görüntü modeli VKN'nin tek bir hanesini yanlış okusa bile %95 "eminim" diyebilir. Bu yüzden her sonuç, modelin kandıramayacağı kurallardan geçer: VKN/TCKN sağlama toplamı, satır ve toplam aritmetiği, KDV hesabı, tedarikçi listesi (pg_trgm benzerliği). Kuralı bozan alanların güven skoru düşürülür ve fatura, orijinal belge üzerinde değerin nerede okunduğunu gösteren bir inceleme ekranına düşer.

- **Veritabanı garantileri:** onaylı fatura toplamları tutmak zorunda (`CHECK`), aynı satıcı + fatura no için tek canlı kayıt (kısmi unique index), onaylanan kayıtlar değişmez (trigger), denetim izi sadece eklenir.
- **Çoklu inceleyici:** `FOR UPDATE SKIP LOCKED` ile kiralama + iyimser kilit. 20 inceleyici 12 faturaya aynı anda saldırınca her fatura tam bir kişiye gider.
- **Ölçüm:** 200 bin faturada inceleme kuyruğu sorgusu kısmi index ile 0,15 ms, indexsiz 18,7 ms.
- **Anahtarsız deneme:** `docker compose up --build`. UBL ve PDF gerçekten okunur; fotoğraf için yalnızca paketle gelen örnek fotoğrafın kayıtlı yanıtı oynatılır (model başarısı ölçümü değildir, README'de açıkça yazıyor). Gerçek fotoğraflar için Gemini/Groq/Ollama anahtarı verilir.
- **Test:** 103 test (80 birim + 23 gerçek PostgreSQL entegrasyon).
