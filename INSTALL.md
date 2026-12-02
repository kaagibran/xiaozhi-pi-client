# Install — Xiaozhi Pi Client (retzpi)

Client suara minimal buat Raspberry Pi 3B yang nyambung ke **xiaozhi.me**
(cloud, LLM default Qwen real-time, gratis buat akun personal). Cara kerja:
mic I2S → Opus 16 kHz → server → Opus 24 kHz → speaker I2S. Semua AI
(STT, LLM, TTS) dikerjain server; Pi cuma jadi mic + speaker.

> Semua perintah di bawah ini **satu baris** (paste-ready). Jalankan
> berurutan, satu per satu, dan cek hasilnya sebelum lanjut.

## 0. Berhentiin uxplay dulu

Asisten dan uxplay rebutan CPU/RAM. Matikan uxplay selama asisten dipakai:

```bash
sudo systemctl stop uxplay
```

Nanti kalau asisten berhenti, nyalakan lagi:

```bash
sudo systemctl start uxplay
```

## 1. Cek kartu audio I2S

```bash
arecord -l
```

Harus muncul kartu I2S (googlevoicehat / snd_rpi_googlevoicehat_soundcar).
Kalau tidak muncul, cek lagi overlay di `/boot/firmware/config.txt`
(`dtparam=i2s=on`, `dtparam=audio=off`,
`dtoverlay=googlevoicehat-soundcard`) lalu reboot.

```bash
aplay -l
```

## 2. Tes mic + speaker (cara cepat, tanpa Python)

Rekam 3 detik, lalu putar balik:

```bash
arecord -r 16000 -f S16_LE -c 1 -d 3 /tmp/test-mic.wav
```

```bash
aplay /tmp/test-mic.wav
```

Kalau suaramu terdengar dari speaker, mic + speaker I2S sudah benar.
Kalau sunyi, cek kabel mic/speaker dan volume ALSA (`alsamixer`).

## 3. Install paket sistem

```bash
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip libportaudio2 libopus0 alsa-utils
```

- `libportaudio2` — buat `sounddevice` (audio I/O).
- `libopus0` — buat `opuslib` (encode/decode Opus).
- `alsa-utils` — `arecord`/`aplay` buat ngetes audio.

## 4. Taruh file client di Pi

Download 3 file ini dari chat (`xiaozhi_pi_client.py`, `requirements.txt`,
`INSTALL.md`), lalu pindahkan ke Pi. Cara paling gampang: copy dari iPhone
ke share SMB `media`, lalu di Pi:

```bash
mkdir -p ~/xiaozhi-pi-client && cp /DATA/media/xiaozhi_pi_client.py /DATA/media/requirements.txt ~/xiaozhi-pi-client/
```

(Pindah ke `~/xiaozhi-pi-client/` sesuai tempat file mendarat kalau beda.)

## 5. Buat venv + install dependensi Python

```bash
python3 -m venv --system-site-packages ~/xiaozhi-pi-client/venv
```

`--system-site-packages` dipakai supaya `gpiozero` (tombol) yang sudah
terinstall di Raspberry Pi OS bisa dipakai dari venv.

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && pip install --upgrade pip && pip install -r requirements.txt
```

## 6. (Opsional) Wake word Porcupine

Tanpa ini, client tetap jalan — trigger-nya tombol GPIO / Enter.
Buat hands-free, daftar gratis di Picovoice Console
(https://console.picovoice.ai), buat **AccessKey**, lalu simpan:

```bash
printf '%s\n' 'PORCUPINE_ACCESS_KEY=PASTE_KEY_HERE' > ~/xiaozhi-pi-client/.env
```

Ganti `PASTE_KEY_HERE` dengan AccessKey kamu. Kata bangun default:
`jarvis`. Ganti lewat `.env` kalau mau (`PORCUPINE_KEYWORD=porcupine`).
Daftar kata yang bisa dipakai: `jarvis`, `porcupine`, `computer`,
`alexa`, `hey google`, `ok google`, `bumblebee`, `terminator`, dll.

Tombol fisik (opsional): sambungkan push-button antara **GPIO17** dan
**GND** (tanpa resistor tambahan, pull-up internal aktif). Tekan tombol =
mulai bicara / batalkan jawaban. Ganti pin lewat `.env`
(`BUTTON_GPIO=27`).

## 7. Tes audio lewat client

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py --list-devices
```

Pastikan ada perangkat input/output (kartu I2S). Lalu tes rekam + putar:

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py --test-audio
```

Bicara selama 3 detik; client menampilkan level mic (RMS) lalu memutar
rekamanmu. RMS di bawah 50 = mic hampir sunyi (cek kabel/volume).

## 8. Jalankan client + pairing

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py
```

Saat pertama jalan, client menampilkan **KODE PAIRING** (6 digit):

1. Buka https://xiaozhi.me di HP/laptop, login.
2. Buka Console → Add Device / Tambah Perangkat.
3. Masukkan kode 6 digit itu.
4. Client lanjut otomatis (tidak perlu tekan apa-apa).

Setelah ter-pair, kredensial tersimpan di `data/credentials.json`
(jadi tidak perlu pairing lagi). Ucapkan `jarvis` (atau tekan tombol /
Enter) lalu bicara. Tekan tombol/Enter saat asisten menjawab untuk
membatalkan (barge-in). Berhenti dengan `Ctrl+C`.

## 9. (Opsional) Auto-start via systemd

Buat service file (satu baris):

```bash
printf '%s\n' '[Unit]' 'Description=Xiaozhi Pi Client (voice assistant)' 'After=network-online.target' 'Wants=network-online.target' '' '[Service]' 'Type=simple' 'User=retzpi' 'WorkingDirectory=/home/retzpi/xiaozhi-pi-client' 'EnvironmentFile=-/home/retzpi/xiaozhi-pi-client/.env' 'ExecStart=/home/retzpi/xiaozhi-pi-client/venv/bin/python /home/retzpi/xiaozhi-pi-client/xiaozhi_pi_client.py' 'Restart=on-failure' 'RestartSec=5' '' '[Install]' 'WantedBy=multi-user.target' | sudo tee /etc/systemd/system/xiaozhi-pi.service > /dev/null
```

Aktifkan + jalankan:

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now xiaozhi-pi.service
```

Cek status dan log:

```bash
sudo systemctl status xiaozhi-pi.service
```

```bash
sudo journalctl -u xiaozhi-pi.service -f
```

Catatan: kalau service jalan tapi stdin bukan TTY, trigger Enter
otomatis nonaktif (wake word / tombol tetap jalan). Pairing pertama
sebaiknya dilakukan manual (langkah 8), bukan lewat service, supaya
kodenya terlihat.

## Troubleshooting

- **Tidak ada perangkat audio / `arecord -l` kosong** — overlay I2S belum
  aktif. Cek `/boot/firmware/config.txt`, pastikan ada
  `dtoverlay=googlevoicehat-soundcard` dan `dtparam=audio=off`, lalu reboot.
- **`sounddevice` error / `PortAudio` tidak ketemu** — install
  `sudo apt install -y libportaudio2`, lalu ulangi langkah 5.
- **`opuslib` error / `libopus` tidak ketemu** — install
  `sudo apt install -y libopus0`, lalu ulangi langkah 5.
- **Mic sunyi (RMS kecil)** — cek kabel INMP441 (VDD harus 3.3V, jangan
  5V), cek `alsamixer` (pilih kartu I2S, naikkan capture volume).
- **Kode pairing tidak diterima** — pastikan kode yang dimasukkan sama
  persis (6 digit), dan perangkat belum terdaftar di akun lain. Kalau
  kode sudah kedaluwarsa, restart client untuk minta kode baru.
- **Client putus-putus / reconnect terus** — cek internet Pi dan
  `ping api.tenclass.net`. Server xiaozhi.me kadang lambat merespon
  (check-version bisa ~15 detik, itu normal).
- **Suara asisten patah-patah** — Pi 3B sedang sibuk (mis. uxplay masih
  jalan). Matikan uxplay (langkah 0) dan jangan jalankan `monitor.sh`
  bersamaan.
- **Tombol tidak bereaksi** — pastikan `gpiozero` terinstall dan user
  `retzpi` bisa akses GPIO. Cek dengan `groups` (harus ada `gpio`),
  kalau belum: `sudo usermod -a -G gpio,audio retzpi` lalu logout/login
  (atau reboot).
- **Mau ganti LLM (Qwen → DeepSeek)** — tidak perlu ubah client. Ganti di
  console xiaozhi.me (pengaturan model per perangkat).
- **Mau unpair / daftar ulang** — hapus kredensial lalu jalankan lagi:

```bash
rm ~/xiaozhi-pi-client/data/credentials.json
```
