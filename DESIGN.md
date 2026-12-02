# Desain — Xiaozhi Pi Client (ringan buat Pi 3B)

## Kenapa ini ringan

Client ini cuma melakukan persis apa yang dilakukan firmware ESP32:
tangkap audio mic → encode Opus → kirim ke server → terima Opus →
decode → mainkan ke speaker. Semua AI (STT, LLM, TTS) ada di server.

Perkiraan pemakaian RAM (Pi 3B, 1 GB, ~400 MB kosong):

| Komponen | Perkiraan |
|---|---|
| Python interpreter | ~15–20 MB |
| numpy + sounddevice + PortAudio | ~25–35 MB |
| websockets + requests | ~10 MB |
| opuslib + libopus | ~3 MB |
| Porcupine (wake word, kalau aktif) | ~5–10 MB |
| Buffer audio + antrean | ~3–5 MB |
| **Total** | **~60–100 MB** |

Itu muat longgar di ~400 MB yang tersisa (CasaOS + AdGuard + uxplay +
SMB sudah jalan). Bandingkan dengan py-xiaozhi (framework lengkap):
300–500 MB lebih, karena ada GUI Qt, MCP server, dan wake word
Sherpa-ONNX. Client ini ~5x lebih ringan karena tidak membawa semua itu.

CPU juga kecil: encode/decode Opus 60 ms dan Porcupine masing-masing
~1–2 ms per frame di Cortex-A53; total beban CPU saat idle (menunggu
wake word) hanya beberapa persen.

## Pilihan wake word

Prioritas trigger (yang tersedia akan dipakai, sisanya dilewati):

1. **Porcupine** (`pvporcupine`, kata `jarvis`) — utama, hands-free.
   Dipilih karena paling ringan di kelasnya: library native kecil yang
   dibundel buat Cortex-A53 (Pi 3B), CPU ~1–2%, tanpa model besar yang
   didownload. Syaratnya cuma AccessKey gratis dari Picovoice Console
   (daftar sekali, gratis buat personal). Tanpa key, sumber ini
   nonaktif dan client tetap jalan.
2. **Tombol GPIO** (default GPIO17 ke GND) — cadangan fisik, tanpa
   akun/key/model. Tekan = mulai bicara; tekan saat asisten menjawab =
   batalkan (barge-in). Cocok buat ngetes dan buat yang tidak mau daftar
   Picovoice.
3. **Tombol Enter** di terminal — selalu tersedia saat dijalankan manual
   lewat SSH; otomatis nonaktif kalau jalan sebagai systemd service
   (stdin bukan TTY).

Yang sengaja **tidak** dipakai: Sherpa-ONNX dan openWakeWord (keduanya
menarik model neural network yang berat buat Pi 3B 1 GB, dan itulah yang
membuat py-xiaozhi terasa berat). Porcupine cukup buat satu kata bangun.

## Arsitektur singkat

- **Satu stream mic yang jalan terus.** Satu `sounddevice` InputStream
  16 kHz memberi makan Porcupine (saat idle) dan Opus encoder (saat
  mendengarkan). Tidak ada dua proses yang rebutan mic, dan tidak ada
  jeda start/stop saat wake word terdeteksi.
- **Satu stream speaker yang jalan terus.** OutputStream 24 kHz menarik
  PCM dari antrean; kalau kosong, mengeluarkan sunyi. Tidak ada jeda
  saat TTS mulai.
- **Resampling.** Kartu I2S (googlevoicehat) native 48 kHz. Client minta
  16 kHz ke ALSA (plug layer me-resample otomatis); kalau ditolak,
  buka 48 kHz dan decimate ÷3 di software. Playback minta 24 kHz,
  fallback 48 kHz + upsample ×2. Jadi tetap jalan walau plug layer
  tidak tersedia.
- **State machine:** idle → listening → speaking → idle. Server yang
  menentukan akhir bicara (VAD, mode `auto`); client juga punya batas
  30 detik dan tombol/Enter buat menghentikan manual. Wake word dijeda
  1 detik setelah TTS selesai supaya ekor suara speaker tidak memicu
  false wake.
- **Pairing (OTA v1).** Pi tidak punya serial number / kunci HMAC
  hardware seperti ESP32 (eFuse), jadi dipakai jalur v1 resmi: header
  `Activation-Version: 1`, body aktivasi `{}`. Server cuma mengecek
  apakah kode sudah dimasukkan di console. Kredensial (URL + token
  WebSocket) disimpan di `data/credentials.json`; kalau server menolak
  kredensial (401/403), file itu dihapus dan pairing diulang otomatis.
- **Reconnect.** Kalau koneksi putus, client coba lagi tiap 3 detik
  dengan kredensial tersimpan (tanpa pairing ulang).

## Yang sengaja tidak ada

MCP tools, GUI, kamera, STT/TTS lokal, dan kontrol IoT — semuanya tidak
dibutuhkan buat tugas setara ESP32, jadi tidak dibawa. Kalau nanti
dibutuhkan, itu fitur terpisah, bukan bagian client tipis ini.

## Yang sudah diverifikasi (tanpa Pi, 2 Des 2026)

- **Protokol OTA** — dibaca dari firmware resmi (`main/ota.cc`,
  `docs/ota.md`) dan client Pi `whisplay-xiaozhi`, lalu **diuji langsung
  ke server**: `POST https://api.tenclass.net/xiaozhi/ota/` mengembalikan
  HTTP 200 + `activation.code` (6 digit) + `websocket.url` +
  `websocket.token`. `POST .../ota/activate` (v1, body `{}`) mengembalikan
  HTTP 202 `{"message":"Device activation timeout"}` (menunggu kode
  dimasukkan) — persis seperti dokumentasi.
- **WebSocket + hello** — diuji langsung: `wss://api.tenclass.net/xiaozhi/v1/`
  menerima koneksi dan menjawab hello dengan `session_id`, plus
  `audio_params` `{format: opus, sample_rate: 24000, ...}` — ini
  mengonfirmasi TTS server memang Opus 24 kHz (jadi decoder 24 kHz
  sudah benar).
- **Timeout server lambat** — check-version butuh ~15 detik dan activate
  ~28 detik (long-poll). Timeout client sudah disesuaikan (30 dtk /
  45 dtk); ini normal, bukan error.
- **Paket Python** — dicek di PyPI: `websockets 15.0.1`, `numpy 2.2.6`
  punya wheel `aarch64` buat Python 3.13 (Trixie); `sounddevice`,
  `opuslib`, `requests` pure-Python; `pvporcupine 4.0.3` membundel
  library `raspberry-pi/cortex-a53-aarch64` (cocok buat Pi 3B 64-bit).
- **Syntax** — `python3 -m py_compile` lolos; `--version` dan `--help`
  jalan.

## Yang belum bisa diverifikasi (butuh hardware + akun asli)

- **Audio I2S di Pi 3B sungguhan** — apakah `sounddevice` berhasil buka
  mic 16 kHz (atau fallback 48 kHz + decimate) di kartu googlevoicehat,
  dan apakah suara yang direkam bersih. Diuji lewat `--test-audio` dan
  `arecord`/`aplay` di langkah install.
- **Kualitas Porcupine di mic INMP441** — apakah `jarvis` terdeteksi
  andal di ruangan (jarak, noise). Kalau sering false positive / tidak
  terdeteksi, naikkan/turunkan `PORCUPINE_SENSITIVITY` atau ganti kata.
- **Percakapan end-to-end** — pairing penuh (butuh akun xiaozhi.me dan
  memasukkan kode), lalu tanya-jawab suara sampai TTS selesai. Bagian
  ini tidak bisa diuji tanpa akun; hello + session sudah terbukti jalan.
- **Beban RAM/CPU nyata di retzpi** — angka di atas estimasi. Ukur
  dengan `top`/`free` saat client jalan berdampingan dengan CasaOS +
  AdGuard + uxplay.
- **Tombol GPIO** — belum diuji di hardware; pastikan pin tidak bentrok
  dengan I2S (GPIO18/19/20/21 dipakai audio; default tombol GPIO17
  aman).
- **Service systemd** — file service belum diuji jalan di Pi (butuh
  `systemctl` di hardware asli).
