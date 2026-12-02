# Install — Xiaozhi Pi Client

A thin voice client for the Raspberry Pi 3B that connects to
**xiaozhi.me** (cloud; default LLM is Qwen real-time, free for personal
accounts). How it works: I2S mic → Opus 16 kHz → server → Opus 24 kHz
→ I2S speaker. All AI (STT, LLM, TTS) runs on the server; the Pi is
just a microphone and a speaker.

## 0. Free up CPU and RAM first

The assistant shares the Pi with everything else on it. Stop other
CPU-heavy services (media servers, screen mirroring, dashboards) while
the assistant is running, and start them again afterwards.

## 1. Check the I2S audio card

```bash
arecord -l
```

The I2S card (googlevoicehat / snd_rpi_googlevoicehat_soundcard)
should be listed. If it is not, check the overlay in
`/boot/firmware/config.txt` (`dtparam=i2s=on`, `dtparam=audio=off`,
`dtoverlay=googlevoicehat-soundcard`) and reboot.

```bash
aplay -l
```

## 2. Test mic + speaker (quick, no Python)

Record 3 seconds, then play it back:

```bash
arecord -r 16000 -f S16_LE -c 1 -d 3 /tmp/test-mic.wav
```

```bash
aplay /tmp/test-mic.wav
```

If you hear your own voice from the speaker, the mic and speaker
wiring is correct. If it is silent, check the mic/speaker wiring and
the ALSA volume (`alsamixer`).

## 3. Install system packages

```bash
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip libportaudio2 libopus0 alsa-utils
```

- `libportaudio2` — for `sounddevice` (audio I/O).
- `libopus0` — for `opuslib` (Opus encode/decode).
- `alsa-utils` — `arecord`/`aplay` for testing audio.

## 4. Get the client files onto the Pi

```bash
git clone https://github.com/kaagibran/xiaozhi-pi-client.git ~/xiaozhi-pi-client
```

Or copy `xiaozhi_pi_client.py` and `requirements.txt` over with `scp`,
SFTP or a USB drive, and put them in `~/xiaozhi-pi-client/`.

## 5. Create a venv + install Python dependencies

```bash
python3 -m venv --system-site-packages ~/xiaozhi-pi-client/venv
```

`--system-site-packages` lets the venv reuse `gpiozero` (button
support), which already ships with Raspberry Pi OS.

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && pip install --upgrade pip && pip install -r requirements.txt
```

## 6. (Optional) Porcupine wake word

Without this, the client still works — the trigger is the GPIO button
or Enter. For hands-free use, register free at Picovoice Console
(https://console.picovoice.ai), create an **AccessKey**, and save it:

```bash
printf '%s\n' 'PORCUPINE_ACCESS_KEY=PASTE_KEY_HERE' > ~/xiaozhi-pi-client/.env
```

Replace `PASTE_KEY_HERE` with your AccessKey. Default wake word:
`jarvis`. Change it in `.env` if you like
(`PORCUPINE_KEYWORD=porcupine`). Built-in keywords include `jarvis`,
`porcupine`, `computer`, `alexa`, `hey google`, `ok google`,
`bumblebee`, `terminator`, and others.

Physical button (optional): wire a push-button between **GPIO17** and
**GND** (no extra resistor; the internal pull-up is enabled). Press =
start talking / cancel the reply. Change the pin in `.env`
(`BUTTON_GPIO=27`).

## 7. Test audio through the client

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py --list-devices
```

Make sure input/output devices (the I2S card) are listed. Then test
record + playback:

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py --test-audio
```

Speak for 3 seconds; the client shows the mic level (RMS) and then
plays your recording back. RMS below 50 means the mic is nearly silent
(check wiring/volume).

## 8. Run the client + pairing

```bash
cd ~/xiaozhi-pi-client && source venv/bin/activate && python3 xiaozhi_pi_client.py
```

On first run, the client shows a **6-digit pairing code**:

1. Open https://xiaozhi.me and sign in.
2. Open Console → Add Device.
3. Enter the 6-digit code.
4. The client continues automatically (nothing else to press).

After pairing, credentials are stored in `data/credentials.json` (no
need to pair again). Say `jarvis` (or press the button / Enter) and
talk. Press the button/Enter while the assistant is answering to
interrupt (barge-in). Stop with `Ctrl+C`.

## 9. (Optional) Auto-start with systemd

Create the service file (replace `pi` with your Pi username if it is
different):

```bash
printf '%s\n' '[Unit]' 'Description=Xiaozhi Pi Client (voice assistant)' 'After=network-online.target' 'Wants=network-online.target' '' '[Service]' 'Type=simple' 'User=pi' 'WorkingDirectory=/home/pi/xiaozhi-pi-client' 'EnvironmentFile=-/home/pi/xiaozhi-pi-client/.env' 'ExecStart=/home/pi/xiaozhi-pi-client/venv/bin/python /home/pi/xiaozhi-pi-client/xiaozhi_pi_client.py' 'Restart=on-failure' 'RestartSec=5' '' '[Install]' 'WantedBy=multi-user.target' | sudo tee /etc/systemd/system/xiaozhi-pi.service > /dev/null
```

Enable + start:

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now xiaozhi-pi.service
```

Check status and logs:

```bash
sudo systemctl status xiaozhi-pi.service
```

```bash
sudo journalctl -u xiaozhi-pi.service -f
```

Note: when the service runs without a TTY, the Enter trigger is
automatically disabled (wake word / button still work). Do the first
pairing manually (step 8), not through the service, so the code is
visible.

## Troubleshooting

- **No audio devices / `arecord -l` is empty** — the I2S overlay is
  not active. Check `/boot/firmware/config.txt` for
  `dtoverlay=googlevoicehat-soundcard` and `dtparam=audio=off`, then
  reboot.
- **`sounddevice` error / `PortAudio` not found** — install
  `sudo apt install -y libportaudio2`, then repeat step 5.
- **`opuslib` error / `libopus` not found** — install
  `sudo apt install -y libopus0`, then repeat step 5.
- **Mic silent (low RMS)** — check the INMP441 wiring (VDD must be
  3.3 V, never 5 V); check `alsamixer` (select the I2S card, raise
  capture volume).
- **Pairing code not accepted** — make sure the code matches exactly
  (6 digits) and the device is not already registered to another
  account. If the code has expired, restart the client for a new one.
- **Client keeps disconnecting / reconnecting** — check the Pi's
  internet connection and `ping api.tenclass.net`. The xiaozhi.me
  server can be slow to respond (check-version can take ~15 seconds;
  that is normal).
- **Assistant audio stutters** — the Pi 3B is busy. Stop other
  CPU-heavy services while the assistant runs.
- **Button does nothing** — make sure `gpiozero` is installed and your
  user can access GPIO. Check with `groups` (it should include
  `gpio`); if not: `sudo usermod -a -G gpio,audio $USER`, then log out
  and back in (or reboot).
- **Want a different LLM (Qwen → DeepSeek)** — no client change needed.
  Switch it in the xiaozhi.me console (per-device model settings).
- **Want to unpair / re-register** — delete the credentials and run
  again:

```bash
rm ~/xiaozhi-pi-client/data/credentials.json
```
