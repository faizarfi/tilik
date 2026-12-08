# Dokumentasi Deployment TILIK-SPKRT 2027 (Vercel + TiDB Cloud)

Panduan ini menjelaskan cara menayangkan **TILIK-SPKRT 2027** secara gratis **tanpa kartu kredit/debit** menggunakan **Vercel** (menjalankan aplikasi Flask + Jinja2) dan **TiDB Cloud Starter** (basis data MySQL-compatible).

---

## Ringkasan Arsitektur

- **Vercel (Hobby Free):** Mendeteksi aplikasi Flask (`app.py` dengan variabel `app`) secara otomatis tanpa perlu rewrite di `vercel.json`. Seluruh rute `/tilik/*` serta aset statis dilayani otomatis melalui HTTPS.
- **TiDB Cloud Starter (Free):** Menyimpan seluruh 23 tabel MySQL (`users`, `nks`, `sampels`, `log_status`, `field_reports`, dll.) dengan koneksi TLS/SSL otomatis (sertifikat CA ditangani oleh paket `certifi` di `tilik_bp/extensions.py`).

---

## Prasyarat

1. Repositori GitHub `https://github.com/faizarfi/tilik.git` (branch `main`) sudah memuat `vercel.json`, `api/index.py`, dan `requirements.txt` terbaru.
2. Cluster **TiDB Cloud Starter** sudah aktif dan database `tilik_spkrt` sudah berisi seluruh 23 tabel.
3. Akun gratis [Vercel](https://vercel.com) (login menggunakan akun GitHub).

---

## Tahap 1: Database TiDB Cloud (Ringkasan)

Jika database TiDB Cloud belum dibuat:

1. Masuk ke [TiDB Cloud](https://tidbcloud.com) -> **Create Resource** -> pilih plan **Starter (Free)**, provider **AWS**, region **Singapore (`ap-southeast-1`)**.
2. Buka cluster -> klik **Connect** -> **Generate Password** -> simpan `Host`, `Port (4000)`, `Username`, dan `Password`.
3. Buka **SQL Editor** dan buat database:
   ```sql
   CREATE DATABASE IF NOT EXISTS tilik_spkrt
     CHARACTER SET utf8mb4
     COLLATE utf8mb4_unicode_ci;
   ```
4. Impor skema dan data awal (23 tabel) ke database `tilik_spkrt`.

Format `TILIK_DATABASE_URI` untuk TiDB Cloud:
```text
mysql+pymysql://<USER_TIDB>:<PASSWORD_TIDB>@<HOST_TIDB>:4000/tilik_spkrt?charset=utf8mb4
```
*(Aplikasi sudah mendeteksi host `*.tidbcloud.com` secara otomatis dan memasang sertifikat SSL lewat `certifi`, baik di Vercel maupun di Render/Linux/Windows.)*

---

## Tahap 2: Deploy di Vercel (Gratis, Tanpa Kartu)

### 2.1 Import Repositori GitHub
1. Buka [https://vercel.com](https://vercel.com), lalu klik **Continue with GitHub**.
2. Di halaman dashboard, klik tombol **Add New...** -> **Project**.
3. Pada daftar **Import Git Repository**, cari **`faizarfi/tilik`** lalu klik **Import**.

### 2.2 Konfigurasi Project
Pada halaman **Configure Project**:
- **Project Name:** isi misalnya `tilik-spkrt` *(akan menghasilkan URL `https://tilik-spkrt.vercel.app`)*.
- **Framework Preset:** biarkan **Other**.
- **Root Directory:** biarkan `./`.
- **Build and Output Settings:** tidak perlu diubah (kosongkan/default).

### 2.3 Tambahkan Environment Variables
Klik bagian **Environment Variables**, lalu masukkan seluruh variabel berikut satu per satu:

| Name (Key) | Value |
| :--- | :--- |
| `APP_ENV` | `production` |
| `FLASK_DEBUG` | `false` |
| `SECRET_KEY` | *(string acak minimal 32 karakter, misalnya hasil `python -c "import secrets; print(secrets.token_hex(32))"`)* |
| `SESSION_COOKIE_SECURE` | `true` |
| `TILIK_STORAGE_DIR` | `/tmp/tilik_storage_private` |
| `TILIK_DATABASE_URI` | `mysql+pymysql://<USER_TIDB>:<PASSWORD_TIDB>@<HOST_TIDB>:4000/tilik_spkrt?charset=utf8mb4` |
| `WEBENTRY_ENABLED` | `false` |

> **Catatan keamanan:** Jika `<PASSWORD_TIDB>` memiliki karakter khusus seperti `@`, `#`, `/`, `?`, atau `:`, lakukan URL-encode sebelum ditempel (contoh `@` menjadi `%40`). Jangan pernah menaruh `TILIK_DATABASE_URI` atau `SECRET_KEY` asli ke dalam file yang di-commit ke GitHub.

### 2.4 Klik Deploy
1. Klik tombol hitam **Deploy**.
2. Tunggu proses instalasi paket Python dan build selesai (sekitar 1 sampai 2 menit).
3. Jika berhasil, Vercel akan menampilkan pratinjau dan alamat domain `https://<nama-project>.vercel.app`.

---

## Tahap 3: Verifikasi Setelah Live

1. Buka **`https://<nama-project>.vercel.app/tilik`**. Pastikan otomatis diarahkan ke halaman login `/tilik/login`.
2. Masuk menggunakan akun Admin dari database TiDB Cloud, lalu periksa:
   - Dashboard dan daftar 40 NKS / 1.201 sampel tampil normal.
   - Menu **Monitoring** dan ekspor **PDF** (`xhtml2pdf`) dapat diunduh.
   - Halaman **Laporan Kegiatan** dapat menyimpan foto (kompresi otomatis di browser ke 50 sampai 100 KB sehingga selalu aman di bawah batas request Vercel 4,5 MB).
3. Cek di DevTools browser -> **Application** -> **Cookies** bahwa cookie `session` berstatus `HttpOnly`, `Secure`, dan `SameSite=Lax`.

---

## Pembaruan Aplikasi

Setiap kali ada perubahan kode lokal:

```powershell
git add .
git commit -m "Ringkasan perubahan"
git push origin main
```

Vercel otomatis melakukan build dan deploy ulang begitu ada push baru ke branch `main`.

---

## Batasan Vercel Hobby (Free Tier) yang Perlu Diketahui

1. **Penyimpanan Lampiran Sementara (`/tmp`):** Filesystem fungsi serverless Vercel bersifat read-only kecuali `/tmp`. File yang diunggah ke `TILIK_STORAGE_DIR=/tmp/tilik_storage_private` (foto kegiatan, tanda tangan, bukti PDF batch & insiden) dapat terhapus ketika instance serverless didaur ulang. Untuk arsip lampiran permanen jangka panjang, simpan file ke Object Storage eksternal (misalnya Cloudflare R2 atau Supabase Storage).
2. **Batas Ukuran Body Request (4,5 MB):** Vercel membatasi payload HTTP maksimal 4,5 MB per request. Karena TILIK-SPKRT sudah memiliki kompresi gambar otomatis di browser ke 50 sampai 100 KB sebelum dikirim, unggahan 2 foto + tanda tangan tetap jauh di bawah batas ini.
3. **Batas Waktu Eksekusi Function:** Paket Hobby memiliki timeout fungsi serverless (default 10 detik, dapat dinaikkan hingga 60 detik di **Project Settings -> Functions -> Function Max Duration**). Disarankan menaikkan durasi maksimal ke **30 atau 60 detik** agar pembuatan PDF laporan besar tidak terpotong.

---

## Troubleshooting Vercel + TiDB

| Pesan Error / Gejala | Penyebab | Solusi |
| :--- | :--- | :--- |
| `RuntimeError: SECRET_KEY wajib diisi dengan nilai acak yang kuat` | `SECRET_KEY` belum diisi di Environment Variables Vercel atau masih teks placeholder. | Isi `SECRET_KEY` dengan string acak 64 karakter hex, lalu klik **Redeploy**. |
| `Connections using insecure transport are prohibited` | Koneksi TiDB tidak memakai SSL atau paket `certifi` belum terpasang. | Pastikan `certifi>=2024.0` ada di `requirements.txt` dan host memakai domain `*.tidbcloud.com`. |
| `Access denied for user` | Username tanpa prefix cluster TiDB atau password salah/belum di-URL-encode. | Salin ulang username lengkap (contoh `3HJymnLAa1MqVSj.root`) dan password terbaru dari TiDB Cloud. |
| `OSError: [Errno 30] Read-only file system` | Aplikasi mencoba menulis file ke folder proyek di `/var/task`. | Pastikan `TILIK_STORAGE_DIR=/tmp/tilik_storage_private` (kode terbaru juga otomatis fallback ke `/tmp` saat `VERCEL=1`). |
| `504 FUNCTION_INVOCATION_TIMEOUT` saat unduh PDF | Render PDF memakan waktu melebihi 10 detik default Vercel. | Buka **Project Settings -> Functions -> Function Max Duration**, naikkan ke **60s**, lalu **Redeploy**. |

---

## Opsi Alternatif: Render Web Service (Bila Memakai Kartu Verifikasi)

Jika suatu saat ingin pindah ke Render:
- **Build Command:** `pip install --upgrade pip && pip install -r requirements.txt gunicorn`
- **Start Command:** `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 120`
- **Environment Variables:** sama dengan tabel Vercel di atas (`TILIK_STORAGE_DIR` boleh dikosongkan agar memakai `./storage_private`), tambah `PYTHON_VERSION=3.12.10`.
