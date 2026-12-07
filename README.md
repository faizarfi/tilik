# TILIK-SPKRT 2027 (Flask Blueprint)

**TILIK-SPKRT 2027** (Tracking Informasi & Lintas Kuesioner Survei Pengeluaran dan Konsumsi Rumah Tangga) adalah aplikasi web berbasis Python Flask untuk pelacakan pergerakan dokumen fisik kuesioner, pengendalian mutu pengolahan, dan dokumentasi lapangan SPKRT 2027 di lingkungan BPS Kabupaten Karanganyar.

Aplikasi ini dirancang sebagai Flask Blueprint (`tilik_bp` dengan prefix `/tilik`) sehingga dapat berjalan mandiri maupun dipasang ke aplikasi Flask lain (seperti portal SPEKTRA) tanpa mengganggu konfigurasi autentikasi atau sesi aplikasi induk. Skema basis datanya kompatibel penuh dengan database MySQL/MariaDB TILIK versi Laravel, termasuk verifikasi hash kata sandi `$2y$` (bcrypt).

---

## Fitur Utama

### Pelacakan Posisi & Penggantian Sampel
- **Alur posisi 4 tahap:** Mencatat perpindahan kuesioner dari Responden, PPL, PML, hingga Pengolahan lengkap dengan riwayat petugas pelapor dan stempel waktu (`LogStatus`).
- **Kepemilikan NKS & pembatasan peran:** Membatasi akses dan pelaporan berdasarkan penugasan NKS aktif untuk masing-masing peran (Admin, Supervisor, PJ SPKRT, PML, PML-Operator, Operator Pengolahan, dan PPL).
- **Penggantian sampel FPPS:** Menonaktifkan sampel lama dan membuat sampel pengganti dalam satu transaksi terkunci (`SELECT ... FOR UPDATE`) agar tidak terjadi duplikasi penggantian.

### Pengendalian Mutu & Sinkronisasi Webentry
- **Monitoring progres & dokumen tertahan:** Menampilkan ringkasan capaian per kecamatan, PPL, PML, dan Operator, serta menandai sampel yang tertahan melewati ambang waktu.
- **Kelengkapan batch dokumen:** Mencatat status kelengkapan map batch per bulan (`BL-1`, `BL-2`, `BL-3`) beserta bukti foto yang otomatis dikonversi ke PDF.
- **Resume masalah & konfirmasi Warning:** Mendukung pelaporan masalah entri atau lapangan, konfirmasi lapangan oleh PML dengan indikator ketepatan 1 hari kerja, serta aturan penyelesaian Warning yang dikunci khusus bagi Admin.
- **Impor CSV Webentry:** Memperbarui status `clean`/`error`, jumlah warning, dan tanggal error sampel dari file CSV hasil ekspor Excel (mendukung pemisah koma `,` maupun titik koma `;` serta format tanggal `YYYY-MM-DD`, `DD/MM/YYYY`, dan `DD-MM-YYYY`).

### Forum Diskusi, Laporan Kegiatan, & Laporan Insiden
- **Forum lintas petugas & pegangan resmi:** Memisahkan diskusi yang belum divalidasi dari jawaban yang sudah divalidasi Admin, PJ SPKRT, atau Supervisor sebagai pegangan bersama.
- **Laporan kegiatan lapangan siap cetak:** Menyertakan tabel urutan kegiatan, tanda tangan digital, kompresi foto bukti otomatis ke kisaran 50 sampai 100 KB (di browser dan di server melalui Pillow), serta ekspor PDF berformat BPS Kabupaten Karanganyar (`xhtml2pdf`).
- **Laporan insiden dokumen:** Mencatat kejadian khusus (kerusakan, keterlambatan, atau kendala dokumen), melampirkan bukti PDF, dan mengirim notifikasi ke Admin, PJ SPKRT, serta Supervisor.

### Privasi Data & Keamanan
- **Tanpa data pribadi responden:** Memblokir input yang mengandung pola NIK, nomor telepon, nama responden, atau kolom terlarang pada formulir teks dan impor CSV Webentry.
- **Penyimpanan lampiran privat:** Foto bukti, tanda tangan, dan PDF lampiran disimpan di `storage_private/` (dilindungi `.htaccess` dan disajikan hanya melalui endpoint terautentikasi).
- **Pengamanan sesi & autentikasi:** Menggunakan proteksi CSRF (`Flask-WTF`), `bcrypt` untuk kata sandi, pembatas percobaan login (HTTP 429 setelah 8 gagal per akun/IP dalam 15 menit), validasi pengalihan URL internal, flag cookie `HttpOnly` dan `SameSite=Lax`, serta penegakan `SECRET_KEY` kuat di mode produksi.

---

## Peran Pengguna

| Peran | Cakupan Akses Utama |
| :--- | :--- |
| **Admin** | Akses penuh seluruh NKS, manajemen user/NKS/sampel/penugasan, penggantian FPPS, impor CSV Webentry, validasi forum, penyelesaian Warning, dan audit log. |
| **Supervisor** | Pemantauan global seluruh NKS, validasi forum diskusi, serta pemantauan laporan kegiatan dan insiden. |
| **PJ SPKRT** | Pemantauan global seluruh NKS, validasi forum, dan penanganan status laporan insiden. |
| **PML** | Pelaporan posisi pada NKS binaan, konfirmasi lapangan resume masalah, pemantauan PPL binaan, dan laporan kegiatan. Akun berstatus *PML-Operator* juga memiliki hak entri pengolahan pada NKS terkait. |
| **Operator** | Pelaporan posisi masuk pengolahan, pembaruan kelengkapan batch, pencatatan resume masalah, dan pemantauan wilayah penugasan. |
| **PPL** | Pelaporan posisi dokumen pada NKS penugasan, pengiriman laporan kegiatan lapangan, forum diskusi, dan pelaporan insiden. |

---

## Teknologi yang Digunakan

- **Backend:** Python 3.10+ (diuji pada Python 3.12), Flask 3, SQLAlchemy 2.0, PyMySQL
- **Keamanan & Sesi:** Flask-Login, Flask-WTF (CSRF), bcrypt, cryptography
- **Pemrosesan Media & Dokumen:** Pillow (sanitasi & kompresi gambar), xhtml2pdf (pembuatan PDF)
- **Basis Data:** MySQL / MariaDB (UTF8MB4)
- **Antarmuka:** Jinja2 Templates dengan aset CSS/JS terkompilasi dan tata letak responsif untuk perangkat seluler

---

## Struktur Direktori

```text
tilikflask/
├── app.py                     # Entrypoint standalone Flask (create_app)
├── requirements.txt           # Daftar dependensi Python
├── .env.example               # Contoh konfigurasi variabel lingkungan
├── storage_private/           # Penyimpanan privat foto, tanda tangan, dan bukti PDF
│   └── .htaccess              # Menolak akses HTTP langsung ke folder lampiran
└── tilik_bp/
    ├── __init__.py            # Inisialisasi blueprint, context processor, dan error handler
    ├── blueprint.py           # Definisi Blueprint "tilik" (url_prefix="/tilik")
    ├── config.py              # Pengaturan zona waktu WIB, URI database, dan direktori privat
    ├── extensions.py          # Engine SQLAlchemy, CSRF, Flask-Login, dan paginasi
    ├── models.py              # Model ORM kompatibel skema MySQL TILIK-SPKRT
    ├── security.py            # Otorisasi peran/NKS, filter privasi PII, dan validasi redirect
    ├── routes/                # Handler rute (auth, dashboard, tracking, monitoring, forum, kegiatan, admin)
    ├── services/              # Logika bisnis (dashboard, status, fpps, webentry, resume, forum, pdf)
    ├── static/                # Aset CSS, JS, dan gambar aplikasi
    └── templates/tilik/       # 51 template Jinja2 (halaman aplikasi & template cetak PDF)
```

---

## Instalasi & Menjalankan Secara Lokal

### Prasyarat
- Python 3.10 atau lebih baru
- MySQL / MariaDB (misalnya melalui XAMPP)
- Skema dan data awal database TILIK (`tilik_01_drop_create_mysql.sql` dan `tilik_02_insert_mysql.sql`)

### 1. Clone Repositori & Siapkan Virtual Environment

```powershell
git clone https://github.com/faizarfi/tilik.git
cd tilik
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Pada Linux/macOS, aktifkan environment dengan `source .venv/bin/activate`.

### 2. Siapkan Database MySQL

Buat database `tilik_spkrt` (encoding `utf8mb4_unicode_ci`) di MySQL/MariaDB, lalu impor file skema dan seed SQL (`tilik_01_drop_create_mysql.sql` dilanjutkan `tilik_02_insert_mysql.sql`).

### 3. Konfigurasi File `.env`

Salin `.env.example` menjadi `.env`, lalu sesuaikan nilainya:

```powershell
Copy-Item .env.example .env
```

Variabel lingkungan yang didukung:

| Variabel | Wajib | Keterangan |
| :--- | :--- | :--- |
| `SECRET_KEY` | Ya (produksi) | Kunci acak minimal 32 karakter untuk menandatangani cookie sesi. Wajib bukan placeholder saat `FLASK_DEBUG=false`. |
| `FLASK_DEBUG` | Tidak | Set `true` hanya saat pengembangan lokal; gunakan `false` di server produksi. |
| `PORT` | Tidak | Port server lokal (default `5000`). |
| `DB_HOST`, `DB_PORT`, `DB_DATABASE`, `DB_USERNAME`, `DB_PASSWORD` | Ya | Kredensial koneksi MySQL/MariaDB. |
| `TILIK_DATABASE_URI` | Opsional | URI SQLAlchemy lengkap; jika diisi, menimpa variabel `DB_*`. |
| `TILIK_STORAGE_DIR` | Opsional | Path absolut folder penyimpanan lampiran privat (default `./storage_private`). |
| `SESSION_COOKIE_SECURE` | Opsional | Set `true` di server HTTPS agar cookie sesi hanya dikirim lewat koneksi terenkripsi. |
| `WEBENTRY_ENABLED` | Opsional | Flag manual integrasi Webentry (`true`/`false`). Fitur juga aktif otomatis begitu ada data sampel tersinkron. |

### 4. Jalankan Aplikasi

```powershell
.\.venv\Scripts\python.exe app.py
```

Buka `http://127.0.0.1:5000/tilik` di browser, lalu masuk menggunakan akun petugas yang terdaftar di database.

---

## Integrasi ke Aplikasi Flask Induk (Blueprint)

Jika TILIK dipasang sebagai modul di dalam aplikasi Flask lain (misalnya SPEKTRA), cukup daftarkan `tilik_bp`:

```python
from flask import Flask
from tilik_bp import tilik_bp

app = Flask(__name__)
app.config["SECRET_KEY"] = "secret-key-acak-minimal-32-karakter"
app.config["TILIK_DATABASE_URI"] = "mysql+pymysql://user:pass@127.0.0.1:3306/tilik_spkrt?charset=utf8mb4"

app.register_blueprint(tilik_bp, url_prefix="/tilik")
```

Seluruh rute, template, aset statis, sesi login, dan koneksi basis data TILIK terisolasi pada prefix `/tilik`.

---

## Catatan Deployment Produksi

Sebelum menayangkan aplikasi ke server publik (PythonAnywhere, cPanel Passenger, atau VPS dengan Gunicorn + Nginx):

1. Pastikan `FLASK_DEBUG=false` dan `APP_ENV=production` di `.env`.
2. Buat `SECRET_KEY` acak baru:
   ```bash
   python -c "import secrets; print(secrets.token_hex(32))"
   ```
3. Aktifkan HTTPS dan set `SESSION_COOKIE_SECURE=true`.
4. Arahkan `TILIK_STORAGE_DIR` ke direktori disk permanen yang dapat ditulis oleh proses Python dan berada di luar folder publik web server.
5. Gunakan objek WSGI `application` yang mengimpor `app` dari `app.py` (misalnya `from app import app as application`).
