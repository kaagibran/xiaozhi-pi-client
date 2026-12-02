# xiaozhi-pi-client

A thin voice-assistant client for the **Raspberry Pi 3B** that connects to
[xiaozhi.me](https://xiaozhi.me). It does exactly what the ESP32 firmware
does: microphone → Opus encode → server → Opus decode → speaker. All AI
(speech-to-text, LLM, text-to-speech) runs on the server, so the Pi stays
light at **~60–100 MB of RAM**.

## Requirements

Minimum hardware:

- Raspberry Pi 3B (Raspberry Pi OS Lite, 64-bit) with a 40-pin GPIO header
- INMP441 I2S microphone (3.3 V only — never 5 V)
- MAX98357A I2S amplifier + a 4–8 Ω speaker
- microSD card (8 GB or larger) and a 5 V / 2.5 A power supply
- Optional: a push-button between GPIO17 and GND for manual triggering

## How it works

- One microphone stream (16 kHz) feeds the wake-word engine while idle
  and the Opus encoder while listening.
- One speaker stream (24 kHz) plays the server's Opus TTS output.
- Pairing uses the official OTA v1 flow: the client shows a 6-digit
  code, you enter it in the xiaozhi.me console, and the credentials are
  stored locally.

## Quick start

```bash
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip libportaudio2 libopus0 alsa-utils
python3 -m venv --system-site-packages ~/xiaozhi-pi-client/venv
cd ~/xiaozhi-pi-client && source venv/bin/activate && pip install -r requirements.txt
python3 xiaozhi_pi_client.py
```

Full guide (I2S wiring, audio tests, wake word, systemd autostart,
troubleshooting): [`INSTALL.md`](INSTALL.md).

## Pairing

On first run the client prints a **6-digit pairing code**. Open
https://xiaozhi.me, sign in, go to Console → Add Device and enter the
code. Credentials are saved to `data/credentials.json`, so pairing is a
one-time step.

## Wake word

- **Porcupine** (`jarvis`) — hands-free. Needs a free AccessKey from
  [Picovoice Console](https://console.picovoice.ai), saved in `.env` as
  `PORCUPINE_ACCESS_KEY`.
- Without a key, use the **GPIO17 button** or press **Enter** in the
  terminal.

## Files in this repo

| File | Contents |
|---|---|
| `xiaozhi_pi_client.py` | The thin client (Opus + WebSocket + wake word) |
| `requirements.txt` | Python dependencies |
| `INSTALL.md` | Installation guide and troubleshooting |
| `DESIGN.md` | Design notes, wake-word choices, verification status |

## Deliberately not included

MCP tools, a GUI, a camera, on-device STT/TTS and IoT control — none of
it is needed for an ESP32-equivalent client, so it is not shipped.
Camera-based vision is a possible separate addition.

## Notes

- xiaozhi.me's default LLM is **Qwen real-time** (free for personal
  accounts); DeepSeek can be selected in the console. Gemini is not
  available on xiaozhi.me, only via a self-hosted server.
- Stop other CPU-heavy audio services while the assistant is running;
  the Pi 3B has little headroom to spare.
- The OTA protocol and WebSocket handshake were **verified against the
  live xiaozhi.me server** (pairing + hello work). On-device I2S audio
  quality, end-to-end conversation and real RAM/CPU load depend on your
  hardware — see [`DESIGN.md`](DESIGN.md).
