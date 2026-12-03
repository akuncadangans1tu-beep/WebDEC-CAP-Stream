#!/usr/bin/env python3
"""BMKG -> SAME/EAS audio stream (TIDAK RESMI).
Poll data BMKG, ubah jadi suara + nada SAME, push ke Icecast sebagai MP3.
Env: ICECAST_URL (wajib), TEST_ON_START=1 (opsional, alert uji sekali saat start).
"""
import asyncio, json, math, os, queue, struct, subprocess, sys, tempfile, threading, time, wave
import xml.etree.ElementTree as ET
import requests
import edge_tts

SR = 48000
VOICE = "id-ID-GadisNeural"
CALLSIGN = "BMKGID01"  # 8 karakter, penanda stasiun tidak resmi
ICECAST_URL = os.environ.get("ICECAST_URL", "icecast://source:GANTI_SOURCE@127.0.0.1:8000/bmkg.mp3")
SEEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
UA = {"User-Agent": "bmkg-eas-bot/1.0 (unofficial hobby relay)"}
Q = queue.Queue(maxsize=8)
lock = threading.Lock()
try:
    seen = set(json.load(open(SEEN_FILE)))
except Exception:
    seen = set()

def save_seen():
    with lock:
        json.dump(list(seen)[-500:], open(SEEN_FILE, "w"))

def mark(key, payload=None):
    with lock:
        baru = key not in seen
        seen.add(key)
    if baru:
        save_seen()
        if payload is not None:
            try: Q.put_nowait(payload)
            except queue.Full: pass

def silence(secs):
    return b"\x00\x00" * int(secs * SR)

def tone(freq, secs, amp=0.5):
    step = 2 * math.pi * freq / SR
    return b"".join(struct.pack("<h", int(amp * 32767 * math.sin(i * step)))
                    for i in range(int(secs * SR)))

def afsk(data, amp=0.6):
    """SAME: 520.83 baud, LSB-first, mark 2083.3 Hz / space 1562.5 Hz, preamble 0xAB x16."""
    bit = 1.0 / 520.83
    out = bytearray(); phase = 0.0; nbit = 0
    for byte in b"\xab" * 16 + data:
        for i in range(8):
            f = 2083.3 if (byte >> i) & 1 else 1562.5
            n = round((nbit + 1) * bit * SR) - round(nbit * bit * SR)
            nbit += 1
            step = 2 * math.pi * f / SR
            for _ in range(n):
                out += struct.pack("<h", int(amp * 32767 * math.sin(phase)))
                phase += step
    return bytes(out)

def same_header(eee, minutes=30):
    g = time.gmtime()
    jhhmm = f"{g.tm_yday:03d}{g.tm_hour:02d}{g.tm_min:02d}"
    tttt = f"{(minutes // 15) * 15:04d}"
    # 000000 = "semua area": tidak ada kode FIPS untuk Indonesia
    return f"ZCZC-CIV-{eee}-000000+{tttt}-{jhhmm}-{CALLSIGN}-".encode()

def tts_pcm(text):
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        mp3 = f.name
    asyncio.run(edge_tts.Communicate(text, VOICE).save(mp3))
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", mp3,
                        "-f", "s16le", "-ar", str(SR), "-ac", "1", "pipe:1"],
                       capture_output=True)
    os.unlink(mp3)
    return p.stdout

def build_alert(text, eee, minutes=30):
    h = afsk(same_header(eee, minutes)); e = afsk(b"NNNN"); gap = silence(1.0)
    return b"".join([h, gap, h, gap, h, gap, tone(1050, 8), silence(0.5),
                     tts_pcm(text), silence(1.0), e, gap, e, gap, e])

def poll_gempa():
    first = True
    while True:
        try:
            g = requests.get("https://data.bmkg.go.id/DataMKG/TEWS/autogempa.json",
                             headers=UA, timeout=20).json()["Infogempa"]["gempa"]
            key = "g:" + g["Tanggal"] + g["Jam"] + g["Coordinates"] + g["Magnitudo"]
            if first:
                mark(key)
            else:
                pot = g.get("Potensi", "")
                eee = "TSW" if ("tsunami" in pot.lower() and "tidak" not in pot.lower()) else "EQW"
                text = (f"Peringatan gempa, siaran tidak resmi berbasis data B M K G. "
                        f"Magnitudo {g['Magnitudo']}, {g['Tanggal']} pukul {g['Jam']} Waktu Indonesia Barat. "
                        f"Pusat gempa di {g['Wilayah']}, kedalaman {g['Kedalaman']}. {pot}")
                mark(key, build_alert(text, eee, 30))
        except Exception as ex:
            print("gempa:", ex, flush=True)
        first = False
        time.sleep(20)

def poll_cap():
    first = True
    while True:
        try:
            r = requests.get("https://www.bmkg.go.id/alerts/nowcast/id", headers=UA, timeout=20)
            root = ET.fromstring(r.content)
            loc = lambda t: t.split('}')[-1]
            alerts = [root] if loc(root.tag) == "alert" else [a for a in root.iter() if loc(a.tag) == "alert"]
            for a in alerts:
                def ft(node, name):
                    for c in node.iter():
                        if loc(c.tag) == name and c.text:
                            return c.text.strip()
                    return ""
                ident = ft(a, "identifier") or ft(a, "sent") + ft(a, "headline")
                info = next((c for c in a.iter() if loc(c.tag) == "info"), a)
                event = ft(info, "event").lower()
                head, desc, ins = ft(info, "headline"), ft(info, "description"), ft(info, "instruction")
                eee = "TSW" if "tsunami" in event + desc.lower() else ("EQW" if "gempa" in event else "SVR")
                text = " ".join(("Peringatan dini, siaran tidak resmi berbasis data B M K G. " +
                                 " ".join(x for x in (head, desc, ins) if x)).split())[:700]
                key = "c:" + ident
                if first:
                    mark(key)
                else:
                    mark(key, build_alert(text, eee, 60))
        except Exception as ex:
            print("cap:", ex, flush=True)
        first = False
        time.sleep(60)

def start_ff():
    return subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-loglevel", "error",
         "-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
         "-c:a", "libmp3lame", "-b:a", "64k", "-content_type", "audio/mpeg",
         "-f", "mp3", ICECAST_URL], stdin=subprocess.PIPE)

def main():
    if "--test" in sys.argv:
        pcm = build_alert("Peringatan uji. Siaran tidak resmi berbasis data B M K G. "
                          "Gempa magnitudo 6,0 dirasakan di wilayah uji. Tidak berpotensi tsunami.", "EQW")
        with wave.open("test.wav", "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)
        print("test.wav siap.")
        return
    threading.Thread(target=poll_gempa, daemon=True).start()
    threading.Thread(target=poll_cap, daemon=True).start()
    if os.environ.get("TEST_ON_START") == "1":
        try:
            Q.put_nowait(build_alert("Peringatan uji. Siaran tidak resmi berbasis data B M K G. "
                                     "Gempa magnitudo 6,0 dirasakan di wilayah uji. "
                                     "Tidak berpotensi tsunami.", "EQW"))
        except queue.Full:
            pass
    ff = start_ff()
    chunk = silence(0.2)
    while True:
        if ff.poll() is not None:
            print("ffmpeg mati, restart...", flush=True); time.sleep(2); ff = start_ff()
        try:
            try:
                pcm = Q.get_nowait()
            except queue.Empty:
                pcm = None
            if pcm:
                ff.stdin.write(pcm)
            else:
                ff.stdin.write(chunk); time.sleep(0.2)
            ff.stdin.flush()
        except (BrokenPipeError, OSError) as ex:
            print("pipe:", ex, flush=True); time.sleep(2); ff = start_ff()

if __name__ == "__main__":
    main()
