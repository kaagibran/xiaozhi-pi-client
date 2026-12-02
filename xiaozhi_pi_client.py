#!/usr/bin/env python3
"""
xiaozhi_pi_client.py — Minimal Xiaozhi voice client for Raspberry Pi 3B.

Connects to the official xiaozhi.me cloud (default LLM: Qwen real-time,
free for personal accounts) and does exactly what the ESP32 firmware does:

  * wake word (Porcupine) — or a GPIO button / Enter key — to start listening
  * stream mic audio as 16 kHz Opus to the server
  * play back the server's 24 kHz Opus TTS audio on the speaker

Nothing else: no local STT / TTS / LLM, no MCP tools, no GUI, no camera.
The server does all the AI; this client is just a microphone + speaker.

Protocol references (verified from source, Dec 2026):
  * Official firmware OTA flow:  https://github.com/78/xiaozhi-esp32
    (main/ota.cc and docs/ota.md — v1 activation, headers, body format)
  * Pi client (OTA + WebSocket): https://github.com/PiSugar/whisplay-xiaozhi
  * Python client library:       https://github.com/Eric0308/xiaozhi-client

Audio hardware: INMP441 mic + MAX98357A amp on the googlevoicehat-soundcard
overlay (I2S). The card records at 48 kHz natively; this client asks ALSA
for 16 kHz (the plug layer resamples) and falls back to 48 kHz with a
software decimation if the card refuses. Playback is 24 kHz (ALSA plug
resamples to the card rate), with a 48 kHz upsample fallback.

Identity / pairing (official OTA v1, for devices with NO provisioned
hardware serial — a Pi has no ESP32 eFuse key, so v1 is the correct path):
  * POST https://api.tenclass.net/xiaozhi/ota/ with Device-Id (MAC) and
    Client-Id (persisted UUID). If the device is not bound yet the server
    returns an activation.code; the user enters that code in the
    xiaozhi.me console, then this client polls POST .../ota/activate
    (body {}) until the server answers 200, and re-queries OTA to get the
    WebSocket URL + token. Credentials are saved to data/credentials.json.

Run:
  python3 xiaozhi_pi_client.py            # normal run (pairs on first use)
  python3 xiaozhi_pi_client.py --test-audio
  python3 xiaozhi_pi_client.py --list-devices

Config is read from environment variables and from a .env file next to
this script (KEY=VALUE lines). See INSTALL.md.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import queue
import signal
import ssl
import sys
import threading
import time
import uuid
from pathlib import Path

import numpy as np

# ---------------------------------------------------------------------------
# Optional third-party imports — each is checked at startup with a clear
# error message if it is missing, so the user knows exactly what to install.
# ---------------------------------------------------------------------------
try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

try:
    import websockets
    from websockets.exceptions import ConnectionClosed, InvalidStatus
except ImportError:  # pragma: no cover
    websockets = None
    ConnectionClosed = Exception  # type: ignore
    InvalidStatus = Exception  # type: ignore

try:
    import opuslib
except ImportError:  # pragma: no cover
    opuslib = None

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover
    sd = None

try:
    import pvporcupine
except ImportError:  # pragma: no cover
    pvporcupine = None

try:
    from gpiozero import Button as GpioButton
except ImportError:  # pragma: no cover
    GpioButton = None

log = logging.getLogger("xiaozhi-pi")

SCRIPT_DIR = Path(__file__).resolve().parent


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ (never overrides existing vars)."""
    try:
        text = path.read_text()
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


# Load .env BEFORE reading config from os.environ, so .env values apply.
_load_dotenv(SCRIPT_DIR / ".env")

# ---------------------------------------------------------------------------
# Configuration (env vars / .env file). Defaults fit the retzpi setup.
# ---------------------------------------------------------------------------
APP_NAME = os.environ.get("XIAOZHI_APP_NAME", "xiaozhi-pi-client")
APP_VERSION = os.environ.get("XIAOZHI_APP_VERSION", "1.0.0")
BOARD_TYPE = "raspberrypi"
OTA_URL = os.environ.get("XIAOZHI_OTA_URL", "https://api.tenclass.net/xiaozhi/ota/")

IN_SAMPLE_RATE = 16000          # mic -> server (Opus)
OUT_SAMPLE_RATE = 24000         # server TTS -> speaker (Opus)
FRAME_MS = 60                   # Opus frame duration
IN_FRAME_SAMPLES = IN_SAMPLE_RATE * FRAME_MS // 1000    # 960
OUT_FRAME_SAMPLES = OUT_SAMPLE_RATE * FRAME_MS // 1000  # 1440
PORCUPINE_FRAME = 512           # Porcupine wants 512 samples @ 16 kHz
MAX_LISTEN_SEC = float(os.environ.get("XIAOZHI_MAX_LISTEN_SEC", "30"))
WAKE_COOLDOWN_SEC = 1.0         # ignore wake word briefly after TTS ends

PORCUPINE_KEY = os.environ.get("PORCUPINE_ACCESS_KEY", "").strip()
PORCUPINE_KEYWORD = os.environ.get("PORCUPINE_KEYWORD", "jarvis").strip()
PORCUPINE_SENSITIVITY = float(os.environ.get("PORCUPINE_SENSITIVITY", "0.5"))
BUTTON_GPIO = os.environ.get("BUTTON_GPIO", "17").strip()
MIC_DEVICE = os.environ.get("MIC_DEVICE") or None
SPEAKER_DEVICE = os.environ.get("SPEAKER_DEVICE") or None
SSL_VERIFY = os.environ.get("XIAOZHI_SSL_VERIFY", "0").strip() not in ("0", "false", "no")

DATA_DIR = Path(os.environ.get("XIAOZHI_DATA_DIR", "")) or (SCRIPT_DIR / "data")
STATE_FILE = DATA_DIR / "state.json"
CREDS_FILE = DATA_DIR / "credentials.json"


# ---------------------------------------------------------------------------
# Device identity + persistent state
# ---------------------------------------------------------------------------
def _get_mac() -> str | None:
    """Hardware MAC, lowercase with colons (e.g. b8:27:eb:xx:xx:xx)."""
    for iface in ("wlan0", "eth0"):
        try:
            mac = Path(f"/sys/class/net/{iface}/address").read_text().strip().lower()
            if mac and mac != "00:00:00:00:00:00":
                return mac
        except OSError:
            pass
    return None


def _load_or_create_state() -> dict:
    """state.json holds device_id (MAC) and client_id (UUID), stable forever."""
    try:
        state = json.loads(STATE_FILE.read_text())
        if state.get("device_id") and state.get("client_id"):
            return state
    except (OSError, ValueError):
        pass
    mac = _get_mac()
    if mac:
        device_id = mac
    else:  # no readable MAC: make a stable locally-administered one
        device_id = "02:" + ":".join(
            f"{b:02x}" for b in uuid.uuid4().bytes[:5]
        )
    state = {"device_id": device_id, "client_id": str(uuid.uuid4())}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))
    return state


def _local_ip() -> str:
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _script_sha256() -> str:
    """SHA-256 of this script, sent as application.elf_sha256 (OTA field)."""
    try:
        return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    except OSError:
        return "0" * 64


# ---------------------------------------------------------------------------
# OTA — pairing with xiaozhi.me (official v1 activation flow)
# ---------------------------------------------------------------------------
class Ota:
    """Minimal OTA client: check_version + v1 activate, nothing else."""

    def __init__(self, state: dict):
        self.device_id = state["device_id"]
        self.client_id = state["client_id"]
        self.ota_url = OTA_URL.rstrip("/") + "/"

    def _headers(self) -> dict:
        # Per docs/ota.md: Activation-Version 1 = no provisioned serial.
        return {
            "Device-Id": self.device_id,
            "Client-Id": self.client_id,
            "Content-Type": "application/json",
            "User-Agent": f"{BOARD_TYPE}/{APP_NAME}-{APP_VERSION}",
            "Accept-Language": "zh-CN",
            "Activation-Version": "1",
        }

    def check_version(self) -> dict:
        """POST OTA; returns parsed activation + websocket info (may be empty)."""
        body = {
            "version": 2,
            "language": "zh-CN",
            "mac_address": self.device_id,
            "uuid": self.client_id,
            "application": {
                "name": APP_NAME,
                "version": APP_VERSION,
                "elf_sha256": _script_sha256(),
            },
            "board": {
                "type": BOARD_TYPE,
                "name": APP_NAME,
                "ip": _local_ip(),
                "mac": self.device_id,
            },
            "protocol": {"features": {"mcp": False}},
        }
        resp = requests.post(self.ota_url, headers=self._headers(),
                             json=body, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        out: dict = {"activation_code": None, "activation_message": None,
                     "ws_url": None, "ws_token": None}
        activation = data.get("activation")
        if isinstance(activation, dict):
            out["activation_code"] = activation.get("code")
            out["activation_message"] = activation.get("message")
        websocket = data.get("websocket")
        if isinstance(websocket, dict):
            out["ws_url"] = websocket.get("url")
            out["ws_token"] = websocket.get("token")
        return out

    def activate(self) -> str:
        """Poll binding state (v1: empty body, no HMAC proof).

        Returns "ok" (bound), "pending" (user has not entered the code yet),
        or "error" (server/network problem).
        """
        try:
            resp = requests.post(self.ota_url + "activate",
                                 headers=self._headers(), json={},
                                 timeout=45)
        except requests.RequestException as exc:
            log.warning("activate request failed: %s", exc)
            return "error"
        if resp.status_code == 200:
            return "ok"
        if resp.status_code == 202:
            return "pending"
        log.warning("activate returned %s: %s", resp.status_code, resp.text[:200])
        return "error"


def load_credentials() -> dict | None:
    try:
        creds = json.loads(CREDS_FILE.read_text())
        if creds.get("ws_url"):
            return creds
    except (OSError, ValueError):
        pass
    return None


def save_credentials(ws_url: str, ws_token: str | None) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CREDS_FILE.write_text(json.dumps(
        {"ws_url": ws_url, "ws_token": ws_token}, indent=2))


def clear_credentials() -> None:
    try:
        CREDS_FILE.unlink()
    except OSError:
        pass


def ensure_paired(ota: Ota, stop_event: threading.Event | None = None) -> tuple[str, str | None]:
    """Return (ws_url, ws_token), running the pairing flow on first use.

    stop_event (a threading.Event) lets Ctrl+C / SIGTERM abort the
    activation polling promptly instead of waiting out the 10 minutes.
    """
    creds = load_credentials()
    if creds:
        log.info("using saved credentials (%s)", CREDS_FILE)
        return creds["ws_url"], creds.get("ws_token")

    info = ota.check_version()
    if info.get("activation_code"):
        code = info["activation_code"]
        print("\n" + "=" * 58)
        print("  PERANGKAT INI BELUM TERDAFTAR DI xiaozhi.me")
        print("=" * 58)
        print(f"  KODE PAIRING:  {code}")
        print()
        print("  1. Buka https://xiaozhi.me di HP/laptop, login.")
        print("  2. Buka Console -> Add Device / Tambah Perangkat.")
        print(f"  3. Masukkan kode di atas: {code}")
        print("  4. Client ini lanjut otomatis setelah kode dimasukkan.")
        print("=" * 58 + "\n")
        if info.get("activation_message"):
            log.info("server message: %s", info["activation_message"])
        deadline = time.monotonic() + 600  # 10 minutes to enter the code
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise _Stopped("pairing interrupted")
            time.sleep(2)
            result = ota.activate()
            if result == "ok":
                log.info("activation complete, fetching websocket config...")
                break
            if result == "error":
                raise RuntimeError("activation failed (server error)")
            # pending: keep waiting
        else:
            raise RuntimeError("activation timed out after 10 minutes; run again")
        info = ota.check_version()

    ws_url, ws_token = info.get("ws_url"), info.get("ws_token")
    if not ws_url:
        raise RuntimeError(
            "OTA did not return a websocket URL — the device may not be "
            "bound yet. Enter the pairing code at xiaozhi.me and run again.")
    save_credentials(ws_url, ws_token)
    log.info("paired, credentials saved to %s", CREDS_FILE)
    return ws_url, ws_token


# ---------------------------------------------------------------------------
# Audio I/O — sounddevice (PortAudio/ALSA) + Opus
# ---------------------------------------------------------------------------
class AudioIO:
    """Mic capture (16 kHz) + speaker playback (24 kHz) via sounddevice.

    The I2S card records at 48 kHz natively; we first ask ALSA for 16 kHz
    (the plug layer resamples) and fall back to 48 kHz + software
    decimation (divide by 3) if the card refuses. Same idea for playback:
    24 kHz first, 48 kHz + upsample (repeat x2) as fallback.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop,
                 mic_device=None, speaker_device=None):
        self.loop = loop
        self.mic_device = mic_device
        self.speaker_device = speaker_device
        self.in_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.out_queue: queue.Queue[bytes] = queue.Queue()
        self._out_buf = bytearray()
        self._in_decimate = False
        self._out_upsample = False
        self._in_stream = None
        self._out_stream = None

    # -- input ------------------------------------------------------------
    def _in_callback(self, indata, frames, time_info, status):
        if status:
            log.debug("mic status: %s", status)
        pcm = bytes(indata)
        if self._in_decimate:
            arr = np.frombuffer(pcm, dtype=np.int16)
            # 48 kHz -> 16 kHz: 3-tap boxcar average then take every 3rd sample
            arr = arr[: len(arr) // 3 * 3].reshape(-1, 3).mean(axis=1).astype(np.int16)
            pcm = arr.tobytes()
        # Hand the 512-sample (16 kHz) chunk to the event loop thread-safely.
        self.loop.call_soon_threadsafe(self.in_queue.put_nowait, pcm)

    # -- output -----------------------------------------------------------
    def _out_callback(self, outdata, frames, time_info, status):
        if status:
            log.debug("speaker status: %s", status)
        # Drain decoded PCM (24 kHz) into the buffer.
        while True:
            try:
                self._out_buf += self.out_queue.get_nowait()
            except queue.Empty:
                break
        need_samples = frames // 2 if self._out_upsample else frames
        need_bytes = need_samples * 2
        if len(self._out_buf) >= need_bytes:
            raw = bytes(self._out_buf[:need_bytes])
            del self._out_buf[:need_bytes]
        else:
            raw = bytes(self._out_buf) + b"\x00" * (need_bytes - len(self._out_buf))
            del self._out_buf[:]
        arr = np.frombuffer(raw, dtype=np.int16)
        if self._out_upsample:
            arr = np.repeat(arr, 2)
        out = np.zeros(frames, dtype=np.int16)
        n = min(len(arr), frames)
        out[:n] = arr[:n]
        outdata[:, 0] = out

    def start(self) -> None:
        if sd is None:
            raise RuntimeError(
                "sounddevice is not installed (pip install sounddevice) "
                "or libportaudio2 is missing (sudo apt install libportaudio2)")
        # Input: 16 kHz first, 48 kHz + decimation as fallback.
        last_err = None
        for rate, blocksize, decimate in ((16000, 512, False), (48000, 1536, True)):
            try:
                self._in_stream = sd.InputStream(
                    samplerate=rate, channels=1, dtype="int16",
                    blocksize=blocksize, device=self.mic_device,
                    callback=self._in_callback)
                self._in_stream.start()
                self._in_decimate = decimate
                log.info("mic open: %d Hz%s", rate,
                         " (software decimate to 16 kHz)" if decimate else "")
                break
            except Exception as exc:  # noqa: BLE001 - try next rate
                last_err = exc
                log.warning("mic at %d Hz failed: %s", rate, exc)
        else:
            raise RuntimeError(f"could not open microphone: {last_err}")
        # Output: 24 kHz first, 48 kHz + upsample as fallback.
        for rate, blocksize, upsample in ((24000, 1440, False), (48000, 2880, True)):
            try:
                self._out_stream = sd.OutputStream(
                    samplerate=rate, channels=1, dtype="int16",
                    blocksize=blocksize, device=self.speaker_device,
                    callback=self._out_callback)
                self._out_stream.start()
                self._out_upsample = upsample
                log.info("speaker open: %d Hz%s", rate,
                         " (software upsample from 24 kHz)" if upsample else "")
                break
            except Exception as exc:  # noqa: BLE001 - try next rate
                last_err = exc
                log.warning("speaker at %d Hz failed: %s", rate, exc)
        else:
            raise RuntimeError(f"could not open speaker: {last_err}")

    def stop(self) -> None:
        for stream in (self._in_stream, self._out_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self._in_stream = self._out_stream = None

    def clear_playback(self) -> None:
        """Drop all queued / buffered playback audio (barge-in)."""
        while True:
            try:
                self.out_queue.get_nowait()
            except queue.Empty:
                break
        self._out_buf.clear()


# ---------------------------------------------------------------------------
# Wake-word + trigger sources
# ---------------------------------------------------------------------------
class Triggers:
    """Porcupine wake word, GPIO button, and Enter key — all feed one event.

    Any source can start a listen session; the same event aborts TTS
    (barge-in) or ends an active listen session. Sources that are not
    available are skipped silently (logged once).
    """

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.wake_event = asyncio.Event()
        self.porcupine = None
        self._button = None
        self._stdin_thread: threading.Thread | None = None

    def _fire(self) -> None:
        self.loop.call_soon_threadsafe(self.wake_event.set)

    def start(self) -> None:
        # 1) Porcupine wake word (needs a free Picovoice AccessKey).
        if PORCUPINE_KEY and pvporcupine is not None:
            try:
                self.porcupine = pvporcupine.create(
                    access_key=PORCUPINE_KEY,
                    keywords=[PORCUPINE_KEYWORD],
                    sensitivities=[PORCUPINE_SENSITIVITY])
                log.info("wake word: Porcupine '%s' (sens %.2f)",
                         PORCUPINE_KEYWORD, PORCUPINE_SENSITIVITY)
            except Exception as exc:  # noqa: BLE001
                log.warning("Porcupine init failed (%s); wake word disabled", exc)
                self.porcupine = None
        elif PORCUPINE_KEY and pvporcupine is None:
            log.warning("PORCUPINE_ACCESS_KEY is set but pvporcupine is not "
                        "installed; wake word disabled")
        else:
            log.info("no Porcupine key set; wake word disabled "
                     "(set PORCUPINE_ACCESS_KEY to enable)")
        # 2) GPIO button (press = talk / abort). Needs gpiozero + a backend.
        if BUTTON_GPIO and GpioButton is not None:
            try:
                self._button = GpioButton(int(BUTTON_GPIO), pull_up=True,
                                          bounce_time=0.1)
                self._button.when_pressed = self._fire
                log.info("button: GPIO%s to GND (press to talk / abort)", BUTTON_GPIO)
            except Exception as exc:  # noqa: BLE001
                log.warning("GPIO button on pin %s failed (%s); disabled",
                            BUTTON_GPIO, exc)
                self._button = None
        elif BUTTON_GPIO:
            log.info("gpiozero not available; GPIO button disabled")
        # 3) Enter key in the terminal (always available when run by hand;
        #    skipped automatically under systemd, where stdin is not a TTY).
        if sys.stdin.isatty():
            self._stdin_thread = threading.Thread(
                target=self._stdin_loop, daemon=True)
            self._stdin_thread.start()
            log.info("trigger: press Enter in this terminal to talk / abort")

    def _stdin_loop(self) -> None:
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                return
            if not line:  # EOF (stdin closed) — stop watching
                return
            self._fire()

    def stop(self) -> None:
        if self.porcupine is not None:
            try:
                self.porcupine.delete()
            except Exception:
                pass
            self.porcupine = None
        if self._button is not None:
            try:
                self._button.close()
            except Exception:
                pass
            self._button = None


# ---------------------------------------------------------------------------
# The client — WebSocket session + state machine
# ---------------------------------------------------------------------------
class XiaoZhiClient:
    """One persistent client: audio task + trigger task + reconnect loop."""

    def __init__(self, state: dict):
        self.state_id = state
        self.ota = Ota(state)
        self.loop = asyncio.get_running_loop()
        self.audio = AudioIO(self.loop, MIC_DEVICE, SPEAKER_DEVICE)
        self.triggers = Triggers(self.loop)
        self.ws = None
        self.session_id: str | None = None
        self.state = "idle"  # idle | listening | speaking
        self.listen_started = 0.0
        self._wake_blocked_until = 0.0
        self._pcm_buf = bytearray()
        self._stop = asyncio.Event()
        self._stop_threading = threading.Event()  # lets blocking calls abort
        if opuslib is None:
            raise RuntimeError("opuslib is not installed (pip install opuslib) "
                               "or libopus is missing (sudo apt install libopus0)")
        self.encoder = opuslib.Encoder(IN_SAMPLE_RATE, 1, opuslib.APPLICATION_VOIP)
        self.decoder = opuslib.Decoder(OUT_SAMPLE_RATE, 1)

    # -- WebSocket ---------------------------------------------------------
    async def _connect(self, ws_url: str, ws_token: str | None) -> None:
        headers = {
            "Authorization": f"Bearer {ws_token}" if ws_token else "Bearer ",
            "Protocol-Version": "1",
            "Device-Id": self.state_id["device_id"],
            "Client-Id": self.state_id["client_id"],
        }
        ssl_ctx = None
        if ws_url.startswith("wss://") and not SSL_VERIFY:
            # Matches py-xiaozhi / whisplay (self-signed-friendly).
            ssl_ctx = ssl._create_unverified_context()
        log.info("connecting to %s", ws_url)
        try:
            self.ws = await websockets.connect(
                ws_url, additional_headers=headers, ssl=ssl_ctx,
                ping_interval=20, ping_timeout=20, close_timeout=10,
                max_size=10 * 1024 * 1024, compression=None)
        except InvalidStatus as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (401, 403):
                raise _AuthFailure(f"server rejected credentials (HTTP {status})")
            raise
        await self.ws.send(json.dumps({
            "type": "hello", "version": 1, "transport": "websocket",
            "features": {"mcp": False},
            "audio_params": {"format": "opus", "sample_rate": IN_SAMPLE_RATE,
                             "channels": 1, "frame_duration": FRAME_MS},
        }))
        try:
            msg = await asyncio.wait_for(self.ws.recv(), timeout=10)
        except asyncio.TimeoutError:
            await self._close_ws()
            raise ConnectionError("server did not answer hello")
        if not isinstance(msg, str):
            await self._close_ws()
            raise ConnectionError("server hello was not JSON")
        data = json.loads(msg)
        if data.get("type") != "hello":
            await self._close_ws()
            raise ConnectionError(f"unexpected hello reply: {data}")
        self.session_id = data.get("session_id")
        log.info("connected, session_id=%s", self.session_id)

    async def _close_ws(self) -> None:
        ws, self.ws = self.ws, None
        self.state = "idle"
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _send_json(self, obj: dict) -> None:
        if self.ws is not None:
            try:
                await self.ws.send(json.dumps(obj))
            except Exception as exc:  # noqa: BLE001
                log.debug("send failed: %s", exc)

    async def _send_listen_start(self) -> None:
        await self._send_json({"session_id": self.session_id, "type": "listen",
                               "state": "start", "mode": "auto"})

    async def _send_listen_stop(self) -> None:
        await self._send_json({"session_id": self.session_id, "type": "listen",
                               "state": "stop"})

    async def _send_abort(self) -> None:
        await self._send_json({"session_id": self.session_id, "type": "abort"})

    # -- receive loop -------------------------------------------------------
    async def _recv_loop(self) -> None:
        ws = self.ws
        assert ws is not None
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    await self._on_tts_audio(message)
                else:
                    await self._handle_json(message)
        except ConnectionClosed as exc:
            log.warning("websocket closed: %s", exc)
        except Exception as exc:  # noqa: BLE001
            log.warning("receive error: %s", exc)
        finally:
            self.state = "idle"
            await self._close_ws()

    async def _on_tts_audio(self, opus_data: bytes) -> None:
        try:
            pcm = self.decoder.decode(opus_data, OUT_FRAME_SAMPLES)
        except Exception:
            self.decoder = opuslib.Decoder(OUT_SAMPLE_RATE, 1)
            return
        if pcm:
            self.audio.out_queue.put(pcm)

    async def _handle_json(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except ValueError:
            log.debug("invalid JSON: %s", raw[:200])
            return
        msg_type = data.get("type")
        if msg_type == "hello":
            self.session_id = data.get("session_id", self.session_id)
        elif msg_type == "stt":
            log.info("kamu: %s", data.get("text", ""))
        elif msg_type == "listen":
            if data.get("state") == "stop" and self.state == "listening":
                self.state = "idle"
                self._pcm_buf.clear()
                log.info("server berhenti mendengarkan (VAD)")
        elif msg_type == "llm":
            text = data.get("text") or data.get("emotion") or ""
            if text:
                log.info("llm: %s", text)
        elif msg_type == "tts":
            tts_state = data.get("state")
            if tts_state == "start":
                self.state = "speaking"
                self._pcm_buf.clear()
                self.decoder = opuslib.Decoder(OUT_SAMPLE_RATE, 1)
                self.audio.clear_playback()
                log.info("asisten menjawab...")
            elif tts_state == "sentence_start":
                if data.get("text"):
                    log.info("asisten: %s", data["text"])
            elif tts_state == "stop":
                self.state = "idle"
                self._wake_blocked_until = time.monotonic() + WAKE_COOLDOWN_SEC
                log.info("selesai menjawab")
        elif msg_type == "goodbye":
            log.info("server mengakhiri sesi (goodbye)")
            await self._close_ws()
        elif msg_type in ("mcp", "iot"):
            log.debug("ignored %s message (not implemented)", msg_type)
        else:
            log.debug("unhandled message type: %s", msg_type)

    # -- audio input loop ----------------------------------------------------
    async def _audio_loop(self) -> None:
        """Route mic frames: Porcupine when idle, Opus when listening."""
        while not self._stop.is_set():
            try:
                chunk = await asyncio.wait_for(self.audio.in_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            if self.state == "idle":
                porcupine = self.triggers.porcupine
                if porcupine is not None and time.monotonic() >= self._wake_blocked_until:
                    pcm = np.frombuffer(chunk, dtype=np.int16)
                    try:
                        idx = porcupine.process(pcm)
                    except Exception:
                        idx = -1
                    if idx >= 0:
                        log.info("wake word terdeteksi: %s", PORCUPINE_KEYWORD)
                        self.triggers.wake_event.set()
            elif self.state == "listening":
                self._pcm_buf += chunk
                while len(self._pcm_buf) >= IN_FRAME_SAMPLES * 2:
                    frame = bytes(self._pcm_buf[: IN_FRAME_SAMPLES * 2])
                    del self._pcm_buf[: IN_FRAME_SAMPLES * 2]
                    try:
                        opus = self.encoder.encode(frame, IN_FRAME_SAMPLES)
                    except Exception:
                        continue
                    if opus and self.ws is not None:
                        try:
                            await self.ws.send(opus)
                        except Exception:
                            pass
                if time.monotonic() - self.listen_started > MAX_LISTEN_SEC:
                    log.info("batas mendengarkan %ds tercapai", int(MAX_LISTEN_SEC))
                    await self._send_listen_stop()
                    self.state = "idle"
                    self._pcm_buf.clear()
            # state == "speaking": discard mic frames (avoid echo false-triggers)

    # -- trigger loop ---------------------------------------------------------
    async def _trigger_loop(self) -> None:
        while not self._stop.is_set():
            await self.triggers.wake_event.wait()
            self.triggers.wake_event.clear()
            if self._stop.is_set():
                return
            if self.state == "speaking":
                await self._send_abort()
                self.audio.clear_playback()
                self.state = "idle"
                self._wake_blocked_until = time.monotonic() + WAKE_COOLDOWN_SEC
                log.info("TTS dibatalkan (barge-in)")
            elif self.state == "listening":
                await self._send_listen_stop()
                self.state = "idle"
                self._pcm_buf.clear()
                log.info("mendengarkan dihentikan")
            else:  # idle
                if self.ws is None:
                    log.warning("belum terhubung ke server, abaikan")
                    continue
                self.state = "listening"
                self.listen_started = time.monotonic()
                self._pcm_buf.clear()
                self._wake_blocked_until = time.monotonic() + WAKE_COOLDOWN_SEC
                await self._send_listen_start()
                log.info("mendengarkan... bicara sekarang")

    # -- main run loop (with reconnect) ---------------------------------------
    async def run(self) -> None:
        audio_task = None
        trigger_task = None
        self.audio.start()
        self.triggers.start()
        audio_task = asyncio.create_task(self._audio_loop())
        trigger_task = asyncio.create_task(self._trigger_loop())
        log.info("siap. Ucapkan '%s'%s%s.",
                 PORCUPINE_KEYWORD,
                 " / tekan tombol" if self.triggers._button is not None else "",
                 " / tekan Enter" if sys.stdin.isatty() else "")
        try:
            while not self._stop.is_set():
                try:
                    ws_url, ws_token = await asyncio.to_thread(
                        ensure_paired, self.ota, self._stop_threading)
                    await self._connect(ws_url, ws_token)
                    await self._recv_loop()
                except _Stopped:
                    break
                except _AuthFailure as exc:
                    log.warning("%s; clearing saved credentials, re-pairing...", exc)
                    clear_credentials()
                    await asyncio.sleep(2)
                    continue
                except (asyncio.CancelledError, KeyboardInterrupt):
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("connection failed/lost: %s", exc)
                if self._stop.is_set():
                    break
                log.info("reconnect dalam 3 detik...")
                await asyncio.sleep(3)
        finally:
            self._stop.set()
            self._stop_threading.set()
            self.triggers.wake_event.set()  # unblock trigger loop
            for task in (audio_task, trigger_task):
                if task is None:
                    continue
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await self._close_ws()
            self.triggers.stop()
            self.audio.stop()

    def request_stop(self) -> None:
        self._stop.set()
        self._stop_threading.set()
        self.triggers.wake_event.set()


class _AuthFailure(Exception):
    pass


class _Stopped(Exception):
    """Raised when a blocking operation is interrupted by a stop request."""
    pass


# ---------------------------------------------------------------------------
# Utility modes: --list-devices / --test-audio
# ---------------------------------------------------------------------------
def list_devices() -> int:
    if sd is None:
        print("sounddevice belum terinstall (pip install sounddevice).")
        return 1
    print("Perangkat audio (PortAudio):")
    print(sd.query_devices())
    print("\nDefault input :", sd.query_devices(kind="input")["name"])
    print("Default output:", sd.query_devices(kind="output")["name"])
    return 0


def test_audio() -> int:
    """Record 3 s from the mic, print the level, play it back."""
    if sd is None:
        print("sounddevice belum terinstall (pip install sounddevice).")
        return 1
    print("Merekam 3 detik dari mic... bicara sekarang.")
    try:
        rec = sd.rec(int(3 * IN_SAMPLE_RATE), samplerate=IN_SAMPLE_RATE,
                     channels=1, dtype="int16")
        sd.wait()
    except Exception as exc:  # noqa: BLE001
        print(f"GAGAL merekam: {exc}")
        print("Cek 'arecord -l' dan pastikan kartu I2S (googlevoicehat) ada.")
        return 1
    rms = float(np.sqrt(np.mean(rec.astype(np.float32) ** 2)))
    peak = int(np.max(np.abs(rec))) if rec.size else 0
    print(f"Level mic: RMS={rms:.0f}  peak={peak}  (0 = sunyi, >1000 = bagus)")
    if rms < 50:
        print("PERINGATAN: mic hampir sunyi — cek kabel mic / volume ALSA.")
    print("Memutar kembali hasil rekaman...")
    sd.play(rec, samplerate=IN_SAMPLE_RATE)
    sd.wait()
    print("Selesai. Kalau suaramu terdengar dari speaker, audio OK.")
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def _check_deps() -> None:
    missing = []
    if requests is None:
        missing.append("requests (pip install requests)")
    if websockets is None:
        missing.append("websockets (pip install websockets)")
    if opuslib is None:
        missing.append("opuslib (pip install opuslib) + libopus0 (sudo apt install libopus0)")
    if sd is None:
        missing.append("sounddevice (pip install sounddevice) + libportaudio2 (sudo apt install libportaudio2)")
    if missing:
        print("Dependensi belum lengkap:")
        for item in missing:
            print("  - " + item)
        print("Jalankan: pip install -r requirements.txt  (di dalam venv)")
        sys.exit(1)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Minimal Xiaozhi voice client for Raspberry Pi -> xiaozhi.me")
    parser.add_argument("--test-audio", action="store_true",
                        help="record 3 s from the mic and play it back, then exit")
    parser.add_argument("--list-devices", action="store_true",
                        help="list PortAudio input/output devices, then exit")
    parser.add_argument("--version", action="store_true",
                        help="print version and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")

    if args.version:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    if args.list_devices:
        return list_devices()
    if args.test_audio:
        return test_audio()

    _check_deps()
    state = _load_or_create_state()
    log.info("device_id=%s client_id=%s", state["device_id"], state["client_id"])

    client: XiaoZhiClient | None = None

    async def _runner() -> None:
        nonlocal client
        client = XiaoZhiClient(state)
        await client.run()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _on_signal(*_a) -> None:
        if client is not None:
            client.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _on_signal)
        except NotImplementedError:
            pass
    try:
        loop.run_until_complete(_runner())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()
    log.info("berhenti.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
