# xiaozhi-pi-client

Klien suara tipis buat **Raspberry Pi 3B** yang nyambung ke
[xiaozhi.me](https://xiaozhi.me) — asisten suara kayak yang di video
"Tiny AI Assistant", tapi hardwarenya Pi yang sudah ada, bukan ESP32.

Cara kerja: mic → encode Opus → kirim ke server → terima Opus → speaker.
Semua AI (STT, LLM, TTS) dikerjain server; Pi cuma jadi mic + speaker.
Hasilnya ringan: **~60–100 MB RAM**, muat longgar di Pi 3B 1 GB yang
sudah jalanin CasaOS + AdGuard + SMB.

## Hardware

- Raspberry Pi 3B (Raspberry Pi OS Lite, 64-bit)
- Mic I2S **INMP441** (3.3V, jangan 5V)
- Amp I2S **MAX98357A** + speaker copotan HP
- Opsional: push-button antara GPIO17 dan GND (trigger manual)

Wiring I2S + config `/boot/firmware/config.txt` lengkap ada di
[`INSTALL.md`](INSTALL.md) langkah 1.

## Instalasi singkat

```bash
sudo systemctl stop uxplay   # asisten dan uxplay rebutan CPU/RAM
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip libportaudio2 libopus0 alsa-utils
python3 -m venv --system-site-packages ~/xiaozhi-pi-client/venv
cd ~/xiaozhi-pi-client && source venv/bin/activate && pip install -r requirements.txt
python3 xiaozhi_pi_client.py
```

Detail lengkap (tes mic/speaker, wake word, systemd auto-start,
troubleshooting): [`INSTALL.md`](INSTALL.md).

## Pairing

Saat pertama jalan, client menampilkan **kode pairing 6 digit**.
Buka https://xiaozhi.me → login → Console → Add Device → masukkan kodenya.
Kredensial tersimpan di `data/credentials.json`, jadi pairing cuma sekali.

## Wake word

- **Porcupine** (`jarvis`) — hands-free, butuh AccessKey gratis dari
  [Picovoice Console](https://console.picovoice.ai), simpan di `.env`
  sebagai `PORCUPINE_ACCESS_KEY`.
- Tanpa key, trigger-nya **tombol GPIO17** atau **Enter** di terminal.

## File di repo ini

| File | Isi |
|---|---|
| `xiaozhi_pi_client.py` | Klien tipis (Opus + WebSocket + wake word) |
| `requirements.txt` | Dependensi Python |
| `INSTALL.md` | Panduan instalasi + troubleshooting |
| `DESIGN.md` | Desain, pilihan wake word, dan yang sudah diverifikasi |

## Yang sengaja tidak ada

MCP tools, GUI, kamera, STT/TTS lokal, kontrol IoT — semuanya tidak
dibutuhkan buat tugas setara ESP32. Vision (foto → deskripsi via server)
rencana ditambah terpisah; face recognition menyusul kalau dibutuhkan.

## Catatan

- LLM default xiaozhi.me: **Qwen real-time** (gratis buat akun personal);
  DeepSeek bisa dipilih di console. Gemini tidak ada di xiaozhi.me,
  cuma lewat server self-hosted.
- Matikan uxplay selama asisten dipakai; nyalakan lagi setelah berhenti.
- Protokol OTA + WebSocket sudah **diuji langsung ke server xiaozhi.me**
  (pairing + hello jalan). Yang belum dites: audio I2S di Pi sungguhan,
  percakapan end-to-end, dan beban RAM/CPU nyata — lihat
  [`DESIGN.md`](DESIGN.md).
