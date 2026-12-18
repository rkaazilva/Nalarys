# Nalarys (`nalarys.web.id`) — Social Media, KOL, Google Maps & Marketplace Intelligence Engine

Platform **Social Media, KOL, Google Maps & Marketplace Intelligence + Object Assessment (OA)** berbasis Python + Streamlit + FastAPI + Playwright + NLP Bahasa Indonesia untuk memantau akun brand sendiri, kompetitor, `#hashtag`, `keyword` tren, review Google Maps, serta produk marketplace lintas **10 channel** (**Instagram**, **TikTok**, **YouTube**, **Facebook**, **X/Twitter**, **Threads**, **LinkedIn**, **Shopee**, **Google Maps**, & **ONM / Media Online**) secara terisolasi per project (*Strict Zero-Dummy Policy*).

---

## Fitur yang Sudah Aktif & Berjalan

### 1. Project-First Workspace, Auto-Scheduler & Isolasi Data
- **Project Hub (`Pilih Project`):** Masuk ke workspace terpisah (misal `Maja Koffie`, `HMIF UKRI`, atau project riset tren baru) agar data antar klien/brand tidak pernah tercampur, dilengkapi panel **`Lead Web Publik`** di sidebar.
- **Alur Kerja Terstruktur:**
  - *Project Kosong:* Layar **Setup Awal Project** untuk mendaftarkan akun awal & menarik batch pertama.
  - *Project Aktif:* Header aksi **`Manage Objects`** (kelola watchlist & OA) dan **`Tarik Ulang Data`** (filter platform + pilih objek spesifik).
- **Auto-Scheduler & Snapshot Harian (`src/engine/scheduler_service.py`):** Penjadwal otomatis terintegrasi di sidebar (`WorkspaceSchedule` & `SchedulerRunLog`) lengkap dengan pengaturan interval, status eksekusi, serta trigger manual agar snapshot followers & SLA harian tetap terisi tanpa menjalankan cron manual.
- **Tampilan Bersih Profesional (Palet Nalarys):** Tema terang Warm Sand (`#FAF8F5` & `#FFFFFF`) dengan sidebar Deep Charcoal (`#303841`), aksen Teal (`#76ABAE`) & Coral-Orange (`#FF5722`), serta template grafik `plotly_white`.

### 2. Object Assessment (OA) Standar NoLimit & Ekspansi 10 Channel
- **3 Tipe Objek (`stream_type`):** `account`, `hashtag`, dan `keyword` lintas **10 platform**: `instagram`, `tiktok`, `youtube`, `facebook`, `x`, `threads`, `linkedin`, `shopee`, `gmaps`, dan `onm`.
- **Auto-Assessment Filter (`Include` / `Exclude`):** Menolak spam/noise secara otomatis sebelum masuk database berdasarkan aturan wajib (`Include`) dan kata blokir (`Exclude`) yang dipisahkan titik koma (`;`).
- **Import / Export Excel OA (`.xlsx`):** Mendukung format 9 kolom baku NoLimit (`Group`, `Stream Type`, `Social Media`, `Content`, `Include`, `Exclude`, `Timezone`, `Language`, `Note`).

### 3. Live Multi-Platform Ingestion, Session/Proxy Pool & Marketplace (Zero-Dummy)
- **Instagram (`ig_agent.py`):** Dual-tab scanning dengan pertahanan post pinned, filter rentang tanggal (WIB), auto load-more komentar beserta permalink `/c/<id>/`, snapshot profil, views Reels, hashtag `/explore/tags/`, dan keyword search.
- **TikTok (`tiktok_agent.py`):** Ekstraksi JSON terstruktur + deteksi aman login/CAPTCHA tanpa bypass anti-bot.
- **YouTube (`youtube_agent.py`):** Ekstraksi `ytInitialData` (channel, `#hashtag`, search), metadata video, dan komentar riil via Innertube `/youtubei/v1/next`.
- **ONM (`onm_agent.py`):** Google News RSS beserta filter tanggal (`after:/before:`) & aturan `Include` / `Exclude` OA.
- **Facebook (`fb_agent.py`), X/Twitter (`x_agent.py`), Threads (`threads_agent.py`), & LinkedIn (`linkedin_agent.py`):** Agen live Playwright dengan parser DOM/JSON, deteksi halaman login/authwall/rate-limit secara aman, serta integrasi ke OA & cron.
- **Marketplace Trends — Shopee (`shopee_agent.py` & `marketplace_trends.py`):** Penarikan produk & ulasan Shopee (`keyword`/toko) beserta agregasi **Marketplace Trends** (produk terlaris, harga median/rata-rata, rating, terjual, & friksi/keluhan pembeli).
- **Google Maps Review Agent (`gmaps_agent.py`):** Penarikan ulasan pelanggan, bintang rating (`1–5`), & balasan pemilik tempat di Google Maps untuk analisis sentimen & komparasi kafe/UMKM lokal sekitar.
- **Session & Proxy Pool (`session_pool.py`):** Rotasi round-robin cookie sesi & proxy opsional (`PROXY_URL`, `PROXY_URLS`, `SESSION_POOL_DIR`) dengan mekanisme cooldown saat kena rate-limit/block, serta tombol login interaktif per channel di sidebar.

### 4. Global Filter Lintas Tab, KOL Quality, NLP Sarkasme & White-Label Report
- **Global Filter Bar:** Satu panel filter di atas tab yang mengontrol **`Overview`**, **`Stream Preview`**, **`Marketplace Trends`**, dan **`AI Assistant & Report`** sekaligus.
- **Perhitungan Anti-Nyampur & Analis Sosmed:**
  - Mode `Benchmark` memisahkan seri **Brand Sendiri vs Kompetitor** pada KPI, grafik tren harian, dan donat sentimen side-by-side.
  - Metrik kompetitif: **Share of Engagement (`SOE %`)**, **Share of Voice (`SOV %`)**, **Post/Minggu**, **Admin Response Rate (%)**, **Median Engagement**, dan **`Avg ER (%)`** (`N/A` jika snapshot followers belum ada).
  - **Kualitas Audiens & Deteksi Fake Engagement (KOL) (`kol_quality.py`):** Mengaudit keaslian followers, rasio follower/following, indikasi *bought likes*, serta pola komentar organik vs *engagement pod* / grup arisan (`N/A` jika sampel/snapshot belum cukup).
  - **Sentimen Dua Sudut Pandang (POV), Sarkasme & Evaluasi Akurasi (`classifiers.py`, `sentiment_eval.py`):** Mode Standar vs **POV Peluang Bisnis**, **Kamus Custom per Project**, **Kunci Koreksi Sentimen Manual**, deteksi sarkasme/negasi Indonesia + mode LLM konteks opsional (*fallback* otomatis ke lokal), serta panel **Evaluasi Akurasi Sentimen vs Koreksi Manual** di `Stream Preview`.
  - **Widget Insight & Eksekutif:** Peta Content Pillar (6 pilar + Adu Pillar vs Kompetitor), Formula CTA/Durasi Video/Platform, Inbox Peluang & Keluhan Belum Dibalas + SLA Admin, Superfans & Irisan Audiens, Kata Kunci Dominan, Heatmap Jam x Hari (WIB), dan Konten Breakout.
  - **White-Label Client Deck (`.pptx` & `.pdf`) (`report_exporter.py`):** Export laporan klien kustom (logo agensi, warna utama/aksen, nama klien, footer) melengkapi export `.md` & `.csv`.
  - **Weekly WhatsApp Digest & Alert Krisis/Viral (`digest_alerts.py`):** Ringkasan mingguan singkat ramah UMKM (*3 bahasan pelanggan, review Google Maps, alert konten kompetitor >3x median, & 1 saran aksi*) siap kirim via `wa.me` maupun webhook/Telegram opsional.

### 5. Web Kampanye Publik `Nalarys`: Audit Akun & Social MBTI DNA (`nalarys.web.id`)
- **Standalone FastAPI App (`src/public_web/`) — Alur 3 Layar Terpisah:**
  1. **Layar 1 (Landing Hook):** Halaman pembuka bersih dengan headline hook, CTA **"Analisis Akun Sekarang"**, dan kartu animasi ringkas.
  2. **Layar 2 (Input & Loading Bernarasi `#EFE8DD`):** Pemilih Instagram/TikTok + teater loading beranimasi (*radar orbit, progress meter 10-blok, narasi proses analitik real-time*) yang terhubung ke `/api/scan/async` + `/api/scan/status/{job_id}` melalui **Bounded Worker Queue (`ScanQueueManager`)**, *single-flight coalescing*, cache DB 24 jam, dan rate-limit per IP.
  3. **Layar 3 (Hasil Analisis `#EEF4F4`):** Kartu **Social MBTI DNA** (16 arketipe) + download **Kartu IG Story (`1080×1920` PNG)**, **Health Score (`0–100`)**, **ER vs Tier Benchmark**, Best Time (WIB), 6 Content Pillar, Top 3 Posts, Skor Bio, 3 Pro Locked Teasers, dan **Modal Lead Capture** $\rightarrow$ `public_leads` + redirect WhatsApp otomatis.

---

## Struktur Direktori Utama

```text
SAINGAN NOLIMIT/
├── .streamlit/config.toml           # Konfigurasi tema terang profesional SaaS
├── config/cookies/                  # Penyimpanan sesi login Playwright (dan sub-folder pool/)
├── data/benchmarks/                 # Dataset benchmark sarkasme & negasi Bahasa Indonesia (50 sampel)
├── src/
│   ├── config.py                    # Konfigurasi DB, proxy pool, queue, scheduler, & LLM opsional
│   ├── database/
│   │   ├── connection.py            # PostgreSQL pool + SQLite WAL fallback + migrasi kolom otomatis
│   │   └── models.py                # ORM (Workspace, MonitoredObject, Post, Comment, CommentAnalysis, PublicAuditCache, PublicLead, WorkspaceSchedule, SchedulerRunLog)
│   ├── domains/                     # Kamus & aturan industri (9 industri bawaan + custom user-defined)
│   ├── ingestion/
│   │   ├── oa_manager.py            # Normalizer OA 9 platform, parser/exporter Excel OA, engine Include/Exclude
│   │   ├── playwright_utils.py      # Stealth helper, proxy dict builder, & interactive browser login
│   │   ├── session_pool.py          # Pool rotasi sesi/proxy round-robin dengan cooldown rate-limit
│   │   └── agents/
│   │       ├── ig_agent.py          # Instagram Live Playwright Scraper
│   │       ├── tiktok_agent.py      # TikTok Live Playwright Scraper
│   │       ├── youtube_agent.py     # YouTube Live Scraper (ytInitialData + Innertube Comments)
│   │       ├── onm_agent.py         # Online News Media RSS Scraper (Google News + OA Filter)
│   │       ├── fb_agent.py          # Facebook Live Playwright Scraper
│   │       ├── x_agent.py           # X / Twitter Live Playwright Scraper
│   │       ├── threads_agent.py     # Threads Live Playwright Scraper
│   │       ├── linkedin_agent.py    # LinkedIn Live Playwright Scraper
│   │       ├── shopee_agent.py      # Shopee Marketplace Product & Review Scraper
│   │       └── gmaps_agent.py       # Google Maps Place & Review Playwright Scraper
│   ├── nlp/
│   │   ├── slang_dictionary.py      # Normalisasi bahasa gaul Indonesia
│   │   ├── preprocessor.py          # Pembersih teks komentar
│   │   ├── classifiers.py           # Klasifikasi sentimen (lokal sarkasme + LLM konteks opsional + fallback)
│   │   └── sentiment_eval.py        # Evaluator akurasi & confusion matrix vs koreksi manual
│   ├── engine/
│   │   ├── brand_intelligence.py    # Engine Brand Content & Identity, 6 Content Pillar, Audit Bio, Saran Konten
│   │   ├── digest_alerts.py         # Weekly WhatsApp Digest Builder & Viral/Crisis Alert Dispatcher
│   │   ├── kol_quality.py           # Engine Kualitas Audiens & Deteksi Fake Followers / Pod
│   │   ├── marketplace_trends.py    # Engine Tren Produk Marketplace & Friksi Pembeli
│   │   ├── public_persona.py        # Engine Public Viral Audit & Social MBTI DNA (16 Arketipe + Cache 24h)
│   │   ├── report_exporter.py       # Generator White-Label Client Deck (.pptx & .pdf)
│   │   ├── scheduler_service.py     # Background Auto-Scheduler UI & SchedulerRunLog
│   │   ├── social_analytics.py      # Kalkulator KPI, Benchmark, POV, Keywords, Markdown Report & AI Assistant
│   │   ├── recommender.py           # Prescriptive Decision Engine (siap diintegrasikan ke data historis)
│   │   └── forecaster.py            # Time-series Forecaster (siap diintegrasikan ke data historis)
│   ├── dashboard/
│   │   └── app.py                   # Aplikasi analis Streamlit (Project Hub, Overview, KOL, Marketplace, Scheduler, White-Label Export)
│   └── public_web/
│       ├── server.py                # Server FastAPI Web Kampanye Publik (Queue Worker, Coalescing, API Scan/Leads)
│       └── static/index.html        # Web Mobile-First Cek Audit & Social MBTI DNA + Kartu IG Story PNG
├── scripts/
│   ├── run_ingestion_cron.py        # CLI Cron Runner 10 platform (IG, TikTok, YT, FB, X, Threads, LinkedIn, Shopee, GMaps, ONM)
│   └── benchmark_sentiment.py       # Skrip benchmark akurasi sentimen & sarkasme Bahasa Indonesia
└── tests/                           # 10 active unittest/pytest suites + conftest.py isolasi DB
```

---

## Panduan Penggunaan Cepat

### 1. Menjalankan Dashboard Analis Lokal
```powershell
pip install -r requirements.txt
# Opsional di .env: DB_BACKEND=sqlite (langsung SQLite tanpa tunggu timeout PostgreSQL)
python -m streamlit run src/dashboard/app.py --server.port 8501
```
Akses di browser: `http://localhost:8501`.

### 2. Menjalankan Web Kampanye Publik (Audit & Social MBTI DNA)
```powershell
# Opsional di .env: PUBLIC_WHATSAPP_NUMBER=6281234567890, PROXY_URLS=..., PUBLIC_SCAN_WORKERS=4
python -m uvicorn src.public_web.server:app --host 0.0.0.0 --port 8000
```
Akses di browser/HP: `http://localhost:8000`. Lead yang masuk otomatis muncul di sidebar dashboard analis (`Lead Web Publik`).

### 3. Menjalankan Penarikan Terjadwal & Benchmark Sentimen
```powershell
# Update semua project aktif 7 hari terakhir (atau filter --platforms)
python scripts/run_ingestion_cron.py --all --days 7
python scripts/run_ingestion_cron.py --workspace-id ws_maja_koffie --platforms instagram tiktok shopee --days 14

# Uji benchmark akurasi sentimen & sarkasme Indonesia (50 sampel)
python scripts/benchmark_sentiment.py --json --use-llm
```

### 4. Menjalankan Pengujian Otomatis
```powershell
$env:DB_BACKEND="sqlite"
$env:PYTHONPATH="$PWD;$PWD\tests"
python -u -m unittest test_playwright_stealth test_report_exporter test_kol_quality test_sentiment_sarcasm_eval test_server_concurrency_and_scheduler test_oa_channels_and_marketplace test_e2e_expansion_integration test_acceptance_r1_r6 test_challenger_regressions test_phase2_digest_and_gmaps -v
```
*(Atau jalankan `pytest` jika `pytest>=8.0.0` terinstal di environment aktif.)*

---

## Roadmap & Ide Pengembangan Berikutnya

### Sudah Dikerjakan (Selesai)
- [x] **Brand Content & Identity Report + Saran Konten Otomatis + 6 Content Pillar:** Terintegrasi penuh di [brand_intelligence.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/brand_intelligence.py), [social_analytics.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/social_analytics.py), dan tab `AI Assistant & Report`.
- [x] **Deep Overview Insights & Penarikan Selektif:** Widget SLA & Inbox Prospek/Keluhan belum dibalas, Superfans & Irisan Audiens, Formula CTA/Durasi, proteksi anti-timpa `account`, serta filter platform & objek saat penarikan.
- [x] **Mode Kampanye Publik — "Cek Audit & Social MBTI DNA":** Web FastAPI terpisah ([server.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/public_web/server.py), [public_persona.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/public_persona.py)) dengan 16 arketipe MBTI, Story PNG `1080×1920`, Pro Locked Teasers, dan Lead Capture $\rightarrow$ WhatsApp.
- [x] **R1 — Export White-Label Client Deck (`.pptx` & `.pdf`):** Generator slide & PDF berkustomisasi branding/logo klien ([report_exporter.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/report_exporter.py)) di tab `AI Assistant & Report`.
- [x] **R2 — Deteksi Fake Engagement & Kualitas Audiens KOL:** Evaluasi keaslian followers & risiko pod komentar ([kol_quality.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/kol_quality.py)) di `Overview` & deck export.
- [x] **R3 — Evaluasi Akurasi Sentimen & AI Konteks Sarkasme:** Panel akurasi vs koreksi manual ([sentiment_eval.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/nlp/sentiment_eval.py)), mode LLM konteks opsional + fallback lokal ([classifiers.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/nlp/classifiers.py)), dan benchmark 50 sampel (`100%` akurasi).
- [x] **R4 — Pool Sesi/Proxy, Queue Worker & Auto-Scheduler UI:** `ScanQueueManager` + single-flight coalescing di [server.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/public_web/server.py), rotasi [session_pool.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/ingestion/session_pool.py), dan [scheduler_service.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/scheduler_service.py) di sidebar.
- [x] **R5–R6 — Ekspansi 9 Channel OA & Tren Produk Marketplace (Shopee):** Agen Facebook, X, Threads, LinkedIn, & Shopee terintegrasi ke [oa_manager.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/ingestion/oa_manager.py), [run_ingestion_cron.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/scripts/run_ingestion_cron.py), dan tab **`Marketplace Trends`** ([marketplace_trends.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/marketplace_trends.py)).
- [x] **Fase 2 UMKM-Ready — Weekly WhatsApp Digest, Alert Krisis/Viral & Agen Google Maps:** Pembuat digest mingguan siap WhatsApp + webhook/Telegram opsional ([digest_alerts.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/digest_alerts.py)) terpasang di `AI Assistant & Report` + [scheduler_service.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/scheduler_service.py), serta agen review pelanggan Google Maps ([gmaps_agent.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/ingestion/agents/gmaps_agent.py)) terhubung ke 10 channel OA & `Overview`.

- [x] **Rebranding ke `Nalarys` (`nalarys.web.id`) & Web Publik 3 Layar:** Pembaruan identitas merek dari `Saingan NoLimit` ke **Nalarys** dengan palet resmi (`#EFE8DD`, `#76ABAE`, `#303841`, `#FF5722`), font `Bricolage Grotesque` + `DM Sans`, alur 3 layar terpisah (*Landing Hook -> Loading Theater Bernarasi -> Hasil Analisis*) di [index.html](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/public_web/static/index.html), watermark IG Story PNG, default white-label `.pptx`/`.pdf` ([report_exporter.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/report_exporter.py)), sender digest ([digest_alerts.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/digest_alerts.py)), serta tema dashboard [app.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/dashboard/app.py).

---

### Timeline Batasan & Peluncuran (Feature Freeze -> Promosi Publik)
Agar pengembangan tidak terus melebar sebelum ketemu pasar asli, sistem saat ini memasuki **Feature Freeze** sampai target validasi terpenuhi:
1. **Fase 0 — Persiapan Demo & Rebranding (Selesai UI/Brand, Tinggal Deploy):** Rebranding ke **`Nalarys` (`nalarys.web.id`)** sudah diterapkan. Sisa langkah operasional sebelum rilis: set `PUBLIC_WHATSAPP_NUMBER` + cookie IG/TikTok aktif, sambungkan domain `nalarys.web.id`, dan siapkan 1 contoh deck/digest nyata.
2. **Fase 1 — Promosi Publik & Validasi Batch 1 (Minggu 1–2):** **0% fitur baru** (hanya perbaikan bug bila ditemukan user). Sebar web **Social MBTI DNA (`nalarys.web.id`)** ke publik & outreach 20–30 UMKM kafe/brand/kreator. Target gerbang lulus: **30+ scan akun asli, 5+ prospek WA, 1–3 klien berbayar pertama**.
3. **Fase 2.5 — Optimasi Retensi Berbasis Order Masuk (Minggu 3–4):** Hanya kerjakan perbaikan yang diminta klien berbayar pertama (misal perluasan `cookies/pool` jika scan >50/hari, kustomisasi format digest).
4. **Fase 3 — Skala SaaS (Setelah >= 5–10 Klien Retainer Aktif):** Baru kerjakan portal login klien (`view-only`), PostgreSQL produksi permanen, payment gateway, dan item "Parkir" (*Visual Estetika Thumbnail*, *Boosted Post Detection*, *Forecaster XGBoost*, ekspansi Tokopedia/TikTok Shop).

### Prioritas Berikutnya (Dibuka Setelah Lulus Gerbang Validasi Fase 1)
1. **Lengkapi Demo Kit & Konfigurasi Live (`Maja Koffie` + Google Maps):** Tarik data nyata lengkap dengan cookies aktif sebagai portofolio jualan serta atur `PUBLIC_WHATSAPP_NUMBER` untuk deployment `nalarys.web.id`.
3. **Analisis Visual Estetika Feed (`thumbnail_url`), Deteksi `Boosted Post`, & UI Status Pool:** Dikerjakan setelah ada minimal 5 klien retainer aktif.
4. **Client View Portal (Multi-Tenant Auth, Kuota & Billing) + Forecaster ([recommender.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/recommender.py), [forecaster.py](file:///c:/Users/rakaz/OneDrive/Dokumen/PROJEK/SAINGAN%20NOLIMIT/src/engine/forecaster.py)):** Dikerjakan di Fase 3.

---

## Strategi Pasar, Peta Kompetitor & Catatan Bisnis (Target: UMKM & Bisnis Menengah)

Catatan hasil riset kompetitor lokal & global sebagai kompas pengembangan produk dan strategi penjualan:

### 1. Positioning & Nilai Jual Unik (Wajib Dipertahankan Saat Rebranding)
- **Segmen Sasaran:** **Bisnis kecil–menengah (UMKM, kafe, F&B, brand lokal, & kreator menengah)** yang butuh arahan praktis dan laporan beres terima dengan biaya terjangkau — segmen yang tersisih oleh tool enterprise.
- **3 Pilar Nilai Jual Inti:**
  1. **Akuisisi Viral Organik (`Web Publik Social MBTI DNA`):** Pintu masuk gratis berupa kartu kepribadian brand berbasis data riil + Story Card PNG untuk mengonversi pengunjung menjadi prospek WhatsApp.
  2. **Actionable Strategist (Bukan Sekadar Grafik Monitoring):** Langsung menjawab *"pelanggan ngomongin apa & besok harus ngapain?"* lewat Google Maps/sosmed digest, Peta 6 Content Pillar vs Kompetitor, Audit Bio, Inbox Prospek/Keluhan & SLA Admin, serta **Sentimen POV Peluang Bisnis**.
  3. **Strict Zero-Dummy Policy:** Transparan berbasis data riil (`N/A` atau status jelas bila data belum ada, tidak pernah mengarang angka).

### 2. Ringkasan Peta Kompetitor
- **Indonesia:** *NoLimit Dashboard* (7 channel + validasi manusia, Starter ~Rp 1,5 jt–7,5 jt/bln), *Matamaya* (scheduler + auto `.pptx`/`.xlsx`), *Dataxet:Sonar* (360° enterprise + NLP slang), *Kazee / Ripple10 Ivosights* (krisis & korporasi, Ripple10 ~Rp 18,5 jt/bln), *Analisa.io* (IG/TikTok cepat, Free–\$69/bln), dan *Kalodata* (GMV TikTok Shop/affiliate, ~\$17.90–\$99.90/bln).
- **Global:** *Socialinsider* (white-label PPTX/PDF, ~\$99+/bln), *Rival IQ* (alert post viral + deteksi iklan, ~\$239+/bln), *Brand24* (listening + anomaly alert, ~\$199–\$599+/bln), *Metricool* (UI ramah UMKM + scheduler, Free–\$53/bln), *HypeAuditor* (Audience Quality Score / anti-fake KOL), *Sprout Social* (enterprise all-in-one, \$199–\$399+/seat/bln).

### 3. Model Monetisasi Bertahap
1. **Tahap 1 — Productized Service (Tercepat cuan):** Funnel Web Social MBTI DNA Gratis $\rightarrow$ jual **Paket Audit & Deck Laporan White-Label (`.pptx`/`.pdf`)** sekali bayar atau **Retainer Weekly WhatsApp Digest + Pantau Kompetitor** bulanan untuk UMKM/kafe.
2. **Tahap 2 — Retensi Otomatis:** Jadwal tarik harian (`Auto-Scheduler`) + Review Google Maps + **Weekly Digest & Alert Krisis/Viral via WhatsApp/Telegram**.
3. **Tahap 3 — SaaS Self-Serve UMKM:** Buka akses **Client Portal** (login terpisah *view-only*, PostgreSQL permanen, kuota objek per paket, & payment gateway).
