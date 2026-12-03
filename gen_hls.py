#!/usr/bin/env python3
"""BMKG -> HLS live stream di branch 'live' (TIDAK RESMI).
Jendela 60 menit + artefak QA untuk eas.tools:
last-alert.mp3, last-voice.mp3, last-header.txt.
"""
import asyncio, json, math, os, shutil, struct, subprocess, tempfile, time, wave
import xml.etree.ElementTree as ET
import requests
import edge_tts

SR = 48000; SEG = 6; WINDOW = 600; VOICE = "id-ID-GadisNeural"
LIVE = "live"
UA = {"User-Agent": "bmkg-hls-bot/1.0 (unofficial hobby relay)"}

def silence_bytes():
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
         "-t", str(SEG), "-c:a", "aac", "-b:a", "8k", "-f", "mpegts", "pipe:1"],
        capture_output=True).stdout

def tone(freq, secs, amp=0.5):
    step = 2 * math.pi * freq / SR
    return b"".join(struct.pack("<h", int(amp * 32767 * math.sin(i * step)))
                    for i in range(int(secs * SR)))

def afsk(data, amp=0.6):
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
    return f"ZCZC-CIV-{eee}-000000+{tttt}-{jhhmm}-BMKGID01-".encode()

def tts_pcm(text):
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        mp3 = f.name
    asyncio.run(edge_tts.Communicate(text, VOICE).save(mp3))
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", mp3,
                        "-f", "s16le", "-ar", str(SR), "-ac", "1", "pipe:1"],
                       capture_output=True)
    os.unlink(mp3)
    return p.stdout

def pcm_to_mp3(pcm, out):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(SR),
                    "-ac", "1", "-i", "pipe:0", "-c:a", "libmp3lame", "-b:a", "64k", out],
                   input=pcm, check=True)

def build_alert(voice_pcm, eee, minutes=30):
    h = afsk(same_header(eee, minutes)); e = afsk(b"NNNN")
    gap = b"\x00\x00" * SR
    return b"".join([h, gap, h, gap, h, gap, tone(1050, 8), b"\x00\x00" * (SR // 2),
                     voice_pcm, gap, e, gap, e, gap, e])

def fetch_new(seen, first):
    items = []
    try:
        g = requests.get("https://data.bmkg.go.id/DataMKG/TEWS/autogempa.json",
                         headers=UA, timeout=20).json()["Infogempa"]["gempa"]
        mag = g.get("Magnitude") or g.get("Magnitudo") or "?"
        tgl = g.get("Tanggal", ""); jam = g.get("Jam", ""); coord = g.get("Coordinates", "")
        wilayah = g.get("Wilayah", ""); dalam = g.get("Kedalaman", ""); pot = g.get("Potensi", "")
        if not tgl:
            raise ValueError("feed gempa tanpa Tanggal: " + str(list(g.keys())))
        key = "g:" + tgl + jam + coord + mag
        eee = "TSW" if ("tsunami" in pot.lower() and "tidak" not in pot.lower()) else "EQW"
        text = (f"Peringatan gempa, siaran tidak resmi berbasis data B M K G. "
                f"Magnitudo {mag}, {tgl} pukul {jam} Waktu Indonesia Barat. "
                f"Pusat gempa di {wilayah}, kedalaman {dalam}. {pot}")
        if key not in seen:
            seen.add(key)
            if not first:
                items.append((text, eee, 30, {"headline": f"Gempa M {mag} — {wilayah}",
                                              "areas": [wilayah], "kind": "gempa"}))
    except Exception as ex:
        print("gempa:", ex, flush=True)
    try:
        r = requests.get("https://www.bmkg.go.id/alerts/nowcast/id", headers=UA, timeout=20)
        root = ET.fromstring(r.content)
        loc = lambda t: t.split('}')[-1]
        alerts = [root] if loc(root.tag) == "alert" else [a for a in root.iter() if loc(a.tag) == "alert"]
        groups = {}
        for a in alerts:
            def ft(node, name):
                for c in node.iter():
                    if loc(c.tag) == name and c.text: return c.text.strip()
                return ""
            ident = ft(a, "identifier") or ft(a, "sent") + ft(a, "headline")
            infos = [c for c in a.iter() if loc(c.tag) == "info"] or [a]
            for info in infos:
                event = ft(info, "event").lower()
                head, desc, ins = ft(info, "headline"), ft(info, "description"), ft(info, "instruction")
                areas = [c.text.strip() for c in info.iter()
                         if loc(c.tag) == "areaDesc" and c.text]
                eee = "TSW" if "tsunami" in event + desc.lower() else ("EQW" if "gempa" in event else "SVR")
                g = groups.setdefault(ident, {"head": head, "desc": desc, "ins": ins,
                                              "areas": [], "eee": eee})
                g["areas"].extend(areas)
                if eee == "TSW": g["eee"] = "TSW"
                elif eee == "EQW" and g["eee"] != "TSW": g["eee"] = "EQW"
        for ident, g in groups.items():
            key = "c:" + ident
            if key in seen: continue
            seen.add(key)
            if first: continue
            areas = list(dict.fromkeys(g["areas"]))
            shown = areas[:12]; extra = len(areas) - len(shown)
            wil = ", ".join(shown) + (f", dan {extra} wilayah lain" if extra > 0 else "")
            text = (f"Peringatan dini cuaca, siaran tidak resmi berbasis data B M K G. "
                    f"{g['head']}. Wilayah terdampak: {wil}. {g['desc']} {g['ins']}")
            text = " ".join(text.split())[:900]
            items.append((text, g["eee"], 60, {"headline": g["head"] or "Peringatan dini cuaca",
                                               "areas": areas, "kind": "cap"}))
    except Exception as ex:
        print("cap:", ex, flush=True)
    return items

def main():
    os.makedirs(LIVE, exist_ok=True)
    sp = os.path.join(LIVE, "state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {"total": 0, "last": time.time(), "segs": []}
    seenp = os.path.join(LIVE, "seen.json")
    first = not os.path.exists(seenp)
    seen = set(json.load(open(seenp))) if not first else set()
    metap = os.path.join(LIVE, "meta.json")
    meta = json.load(open(metap)) if os.path.exists(metap) else None
    items = fetch_new(seen, first)

    sil = silence_bytes()
    names = []
    elapsed = max(1, min(WINDOW, int((time.time() - state["last"]) / SEG)))
    for i in range(elapsed):
        n = f"s{state['total'] + i:08d}.ts"
        open(os.path.join(LIVE, n), "wb").write(sil)
        names.append(n)
    state["total"] += elapsed

    for text, eee, mins, m in items:
        voice = tts_pcm(text)
        pcm = build_alert(voice, eee, mins)
        hdr = same_header(eee, mins).decode()
        open(os.path.join(LIVE, "last-header.txt"), "w").write(hdr + "\n")
        pcm_to_mp3(voice, os.path.join(LIVE, "last-voice.mp3"))
        pcm_to_mp3(pcm, os.path.join(LIVE, "last-alert.mp3"))
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            wav = f.name
        with wave.open(wav, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", wav, "-c:a", "aac", "-b:a", "32k",
                        "-f", "hls", "-hls_time", str(SEG), "-hls_list_size", "0",
                        "-hls_segment_filename", os.path.join(LIVE, "tmp_%03d.ts"),
                        os.path.join(LIVE, "tmp.m3u8")], check=True)
        os.unlink(wav)
        k = sum(1 for line in open(os.path.join(LIVE, "tmp.m3u8")) if line.startswith("tmp_"))
        for j in range(k):
            n = f"s{state['total'] + j:08d}.ts"
            os.rename(os.path.join(LIVE, f"tmp_{j:03d}.ts"), os.path.join(LIVE, n))
            names.append(n)
        state["total"] += k
        os.remove(os.path.join(LIVE, "tmp.m3u8"))
        meta = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "eee": eee, "text": text, "header": hdr, **m}
        print("ALERT:", eee, text[:70], flush=True)

    segs = (state["segs"] + names)[-WINDOW:]
    for old in state["segs"]:
        if old not in segs:
            p = os.path.join(LIVE, old)
            if os.path.exists(p): os.remove(p)
    state["segs"] = segs; state["last"] = time.time()
    first_seq = state["total"] - len(segs)
    with open(os.path.join(LIVE, "stream.m3u8"), "w") as f:
        f.write("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:%d\n#EXT-X-MEDIA-SEQUENCE:%d\n" % (SEG, first_seq))
        for n in segs:
            f.write("#EXTINF:%d.0,\n%s\n" % (SEG, n))
    json.dump(state, open(sp, "w"))
    json.dump(sorted(seen), open(seenp, "w"))
    if meta: json.dump(meta, open(metap, "w"), ensure_ascii=False)
    shutil.copy("player.html", os.path.join(LIVE, "player.html"))
    print("segmen baru:", len(names), "| window:", len(segs), flush=True)

if __name__ == "__main__":
    main()
