# Panduan Setup File Cookies (Session Bypass Bot Playwright)

Agar Bot AI Playwright dapat melakukan *scraping* secara aman tanpa terbentur halaman login atau captcha, Anda dapat mengekspor *session cookies* dari browser Anda dan meletakkannya di folder ini.

---

### 📂 Lokasi Penempatan File Cookies:
Sistem bot akan secara otomatis mencari file cookies pada jalur prioritas berikut:
1. `config/cookies/instagram_cookies.json` (Khusus Instagram)
2. `config/cookies/shopee_cookies.json` (Khusus Shopee)
3. `cookies.json` (Di root direktori projek ini - berlaku universal)

---

### 🛠️ Cara Mengekstrak Cookies dari Browser (Chrome / Edge / Firefox):
1. Pasang ekstensi browser pengekstrak cookies, misalnya:
   - **Cookie-Editor** (Rekomendasi - Chrome Web Store / Firefox Addons)
   - **EditThisCookie**
2. Buka dan login ke akun Instagram atau Shopee Anda di browser seperti biasa.
3. Klik ikon ekstensi **Cookie-Editor** di pojok kanan atas browser.
4. Klik tombol **Export** -> pilih format **JSON**.
5. Simpan isi clipboard ke dalam file:
   - Untuk Instagram: `config/cookies/instagram_cookies.json`
   - Untuk Shopee: `config/cookies/shopee_cookies.json`
   - Atau langsung di root projek: `cookies.json`

---

### 📋 Contoh Format Isi File `cookies.json`:
```json
[
  {
    "name": "sessionid",
    "value": "123456789%3Aabcxyz...",
    "domain": ".instagram.com",
    "path": "/",
    "expires": 1789012345,
    "httpOnly": true,
    "secure": true,
    "sameSite": "Lax"
  },
  {
    "name": "ds_user_id",
    "value": "123456789",
    "domain": ".instagram.com",
    "path": "/",
    "expires": 1789012345,
    "httpOnly": false,
    "secure": true,
    "sameSite": "Lax"
  }
]
```

> **Catatan Keamanan:** File `.json` yang berisi cookies asli tidak boleh di-commit ke Git publik (`.gitignore` sudah mengabaikan file cookies).
