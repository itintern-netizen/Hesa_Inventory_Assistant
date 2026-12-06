"""Builds clips/demo.mp4 from the three clips. Run from clips/work (cwd). Originals are only read."""
import json, subprocess, textwrap, sys

S = "/tmp/claude-1000/s/370015578782/scratchpad/"
FF = open(S + "ff_path.txt").read().strip()
FP = open(S + "fp_path.txt").read().strip()
D = json.load(open("durations.json"))
YEL, CHAR = "0xF9BD17", "0x313131"
BOLD = r"C\:/Windows/Fonts/segoeuib.ttf"
REG = r"C\:/Windows/Fonts/segoeui.ttf"
SYM = r"C\:/Windows/Fonts/seguisym.ttf"
VENC = ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-r", "30", "-fps_mode", "cfr"]
AENC = ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]
_n = [0]


def run(args):
    r = subprocess.run([FF, "-v", "error", "-y"] + args, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-1500:])
        sys.exit("ffmpeg failed")


def dur(p):
    return float(subprocess.check_output([FP, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p]).decode().strip())


def tf(text):
    """write a text file for drawtext, return its relative path"""
    _n[0] += 1
    p = f"txt/t{_n[0]}.txt"
    open(p, "w", encoding="utf-8", newline="\n").write(text)
    return p


def dt(text, x, y, size, color="white", font=BOLD, enable=None, spacing=14, alpha=None):
    c = color if alpha is None else f"{color}@{alpha}"
    e = f":enable='{enable}'" if enable else ""
    return (f"drawtext=fontfile='{font}':textfile={tf(text)}:x={x}:y={y}:fontsize={size}:fontcolor={c}:line_spacing={spacing}{e}")


def wrap(t, w):
    return "\n".join(textwrap.wrap(t, w))


def card_filters(kind, title="", body="", footer="", hero=None):
    """drawtext chain for a 1920x1080 card on the charcoal background"""
    f = [f"drawbox=x=0:y=0:w=28:h=1080:color={YEL}:t=fill"]
    if kind == "problem":
        f += [dt(title, 140, 120, 60, YEL), dt(hero, 140, 190, 330, YEL), dt(wrap(body, 52), 140, 700, 54)]
    elif kind == "plain":
        f += [dt(title, 140, 170, 96, YEL), dt(wrap(body, 40), 140, 360, 64, spacing=20)]
    elif kind == "close":
        f += [dt(title, 140, 300, 210, YEL), dt(body, 140, 620, 68)]
    if footer:
        f.append(dt(footer, 140, 960, 36, alpha=0.7, font=REG))
    return ",".join(f)


def card_inputs(secs):
    return ["-f", "lavfi", "-t", str(secs), "-i", f"color=c={CHAR}:s=1920x1080:r=30"]


# ------------------------------------------------------------------ 1. opening: 4 cards x 2.5 s + narration
cards = [
    ("problem", "THE PROBLEM", "Home warehouse out of stock? Staff take about 5 minutes to find another. The sale is often lost.", "Today: a phone call", "5 min"),
    ("plain", "THE IDEA", "Ask by voice, in your own language. Hear options with distance, price and delivery time.", "Gemini Live", None),
    ("plain", "HOW IT WORKS", "A supervisor agent and four specialist agents: identify the product, check stock, check policy, book after a spoken yes.", "LangGraph, MS SQL Server, FastAPI", None),
    ("plain", "TRUST", "Every figure comes from the database, not an AI guess. Every action is logged. No booking without a spoken yes.", "SQL, Dashboard", None),
]
parts = []
for i, (k, t, b, ft, h) in enumerate(cards):
    parts.append(f"[{i}:v]{card_filters(k, t, b, ft, h)},fade=t=in:st=0:d=0.2,fade=t=out:st=2.3:d=0.2[c{i}]")
fc = ";".join(parts) + ";[c0][c1][c2][c3]concat=n=4:v=1:a=0[v];[4:a]adelay=200:all=1,apad,atrim=0:10,aformat=channel_layouts=stereo,aresample=44100[a]"
args = []
for _ in range(4):
    args += card_inputs(2.5)
args += ["-i", "tts/open.wav", "-filter_complex", fc, "-map", "[v]", "-map", "[a]"] + VENC + AENC + ["-t", "10", "seg/01_open.mp4"]
run(args)
print("opening", dur("seg/01_open.mp4"))

# ------------------------------------------------------------------ 2. the real call, untouched
label = "Real call, background noise\nleft in, unedited"
fc = ("[0:v]scale=486:1080:flags=lanczos,setsar=1[v];[1:v][v]overlay=x=(W-w)/2:y=0:shortest=1,"
      + dt(label, 40, 960, 30, font=REG, spacing=8) + "[o]")
run(["-i", "../Field_off.mp4", "-f", "lavfi", "-i", f"color=c={CHAR}:s=1920x1080:r=30", "-filter_complex", fc,
     "-map", "[o]", "-map", "0:a"] + VENC + ["-c:a", "copy", "seg/02_call.mp4"])
print("call", dur("seg/02_call.mp4"))

# ------------------------------------------------------------------ helpers for app clips (captions in a bar below the app)
BAR = f"drawbox=x=0:y=930:w=1920:h=150:color={CHAR}:t=fill,drawbox=x=0:y=930:w=1920:h=6:color={YEL}:t=fill"


def caption(text, a, b):
    return dt(text, "(w-text_w)/2", 972, 54, enable=f"between(t,{a:.2f},{b:.2f})")


def narr_mix(items, total, first_idx, extra=""):
    """items: [(wavname, start_s)] -> filter text producing [a]; wavs are inputs first_idx.."""
    p, labs = [], []
    for j, (_, st) in enumerate(items):
        p.append(f"[{first_idx + j}:a]adelay={int(st * 1000)}:all=1[n{j}]")
        labs.append(f"[n{j}]")
    return ";".join(p) + f";{''.join(labs)}amix=inputs={len(items)}:normalize=0:duration=longest,apad,atrim=0:{total:.2f},aformat=channel_layouts=stereo,aresample=44100[a]"


# ------------------------------------------------------------------ 3. manager clip (18.03 s, 1x, no cuts)
mdur = dur("../Manager.mp4")
mcap = [("Manager page for GJ-Dahod", 0, 1.0), ("Orders ready for delivery", 1.0, 3.4), ("Dispatch asks for a confirmation", 3.4, 5.0),
        ("Order #2 is dispatched", 5.0, 9.5), ("Proforma invoice, opened from the order", 9.5, 12.8),
        ("Mark delivered asks for a confirmation", 12.8, 15.5), ("Order #2 is now delivered", 15.5, mdur)]
mn = [("m1", 0.3), ("m2", 4.1), ("m3", 9.6), ("m4", 13.0)]
for (n, st), nxt in zip(mn, mn[1:] + [("end", mdur)]):
    assert st + D[n] <= nxt[1] + 0.05, f"{n} overlaps"
fc = (f"color=c={CHAR}:s=1920x1080:r=30:d={mdur:.2f}[bg];[0:v]scale=-2:930:flags=lanczos,setsar=1[v];[bg][v]overlay=x=(W-w)/2:y=0:shortest=1,"
      + BAR + "," + ",".join(caption(*c) for c in mcap) + "[o];"
      + narr_mix(mn, mdur, 1).replace("[a]", "[nn]") + f";[0:a]volume=0.15,aformat=channel_layouts=stereo,aresample=44100[oa];[nn][oa]amix=inputs=2:normalize=0:duration=first[a]")
args = ["-i", "../Manager.mp4"]
for n, _ in mn:
    args += ["-i", f"tts/{n}.wav"]
run(args + ["-filter_complex", fc, "-map", "[o]", "-map", "[a]"] + VENC + AENC + ["-t", f"{mdur:.2f}", "seg/03_manager.mp4"])
print("manager", dur("seg/03_manager.mp4"))

# ------------------------------------------------------------------ 4. head office clip: freeze on still pages, 1.25x on the long pilot scroll
hsrc = [(0, 3.5, "h1", "All GJ and MP warehouses in one view"),
        (3.5, 7.0, "h2", "Order #5: 150 pieces, Rs 19,495.00, pending approval"),
        (7.0, 10.5, "h3", "Suggested transfers between warehouses, with distance"),
        (10.5, dur("../Head_ofice.mp4"), "h4", "Pilot page: real calls and orders, CSV download")]
SPEED = 1.25
segs, caps, starts, t = [], [], [], 0.0
for i, (a, b, ln, cap) in enumerate(hsrc):
    need = (b - a) if i < 3 else (b - a) / SPEED
    d = max(need, D[ln] + 0.4)
    if i < 3:
        v = f"[0:v]trim={a}:{b},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={d - (b - a):.2f},trim=0:{d:.2f},setpts=PTS-STARTPTS[s{i}]"
    else:
        v = f"[0:v]trim={a}:{b},setpts=(PTS-STARTPTS)/{SPEED},trim=0:{d:.2f},setpts=PTS-STARTPTS[s{i}]"
    segs.append(v)
    caps.append(caption(cap, t, t + d))
    starts.append((ln, t + 0.15))
    t += d
hdur = t
fc = (";".join(segs) + ";[s0][s1][s2][s3]concat=n=4:v=1:a=0,scale=-2:930:flags=lanczos,setsar=1[v];"
      f"color=c={CHAR}:s=1920x1080:r=30:d={hdur:.2f}[bg];[bg][v]overlay=x=(W-w)/2:y=0:shortest=1," + BAR + "," + ",".join(caps) + "[o];"
      + narr_mix(starts, hdur, 1))
args = ["-i", "../Head_ofice.mp4"]
for n, _ in starts:
    args += ["-i", f"tts/{n}.wav"]
run(args + ["-filter_complex", fc, "-map", "[o]", "-map", "[a]"] + VENC + AENC + ["-t", f"{hdur:.2f}", "seg/04_head.mp4"])
print("head", dur("seg/04_head.mp4"))

# ------------------------------------------------------------------ 5. requirements card
rows = [("Stock lookup to a confirmed order", "Spoken yes, then order #5 booked", True),
        ("Noisy voice recognition", "Noisy place mode on; Hindi and English recognised", True),
        ("Multi-warehouse routing", "GJ-Dahod order supplied from MP-Khargone-Kasrawad", True),
        ("Field pilot with real officers", "Next step", False)]
rdur = round(D["req"] + 0.9, 2)
f = [f"drawbox=x=0:y=0:w=28:h=1080:color={YEL}:t=fill", dt("REQUIREMENTS", 140, 90, 96, YEL)]
for i, (lab, ev, ok) in enumerate(rows):
    y = 290 + i * 170
    f.append(f"drawbox=x=140:y={y + 6}:w=72:h=72:color={YEL}:t=5")
    if ok:
        f.append(dt("✓", 150, y - 4, 76, YEL, font=SYM))
    f += [dt(lab, 260, y - 6, 58), dt(ev, 260, y + 66, 36, YEL if not ok else "white", font=REG, alpha=None if not ok else 0.75)]
fc = (f"[0:v]{','.join(f)},fade=t=in:st=0:d=0.2,fade=t=out:st={rdur - 0.2:.2f}:d=0.2[v];"
      f"[1:a]adelay=400:all=1,apad,atrim=0:{rdur},aformat=channel_layouts=stereo,aresample=44100[a]")
run(card_inputs(rdur) + ["-i", "tts/req.wav", "-filter_complex", fc, "-map", "[v]", "-map", "[a]"] + VENC + AENC + ["-t", str(rdur), "seg/05_req.mp4"])
print("req", dur("seg/05_req.mp4"))

# ------------------------------------------------------------------ 6. closing card
cdur = round(D["close"] + 0.7, 2)
f = card_filters("close", "HESA STOCK", "Ask by voice. Nothing books without a yes.", "Gemini Live, LangGraph, MS SQL Server, FastAPI")
fc = (f"[0:v]{f},fade=t=in:st=0:d=0.2,fade=t=out:st={cdur - 0.3:.2f}:d=0.3[v];"
      f"[1:a]adelay=300:all=1,apad,atrim=0:{cdur},aformat=channel_layouts=stereo,aresample=44100[a]")
run(card_inputs(cdur) + ["-i", "tts/close.wav", "-filter_complex", fc, "-map", "[v]", "-map", "[a]"] + VENC + AENC + ["-t", str(cdur), "seg/06_close.mp4"])
print("close", dur("seg/06_close.mp4"))

# ------------------------------------------------------------------ concat (stream copy: the real call's audio is never re-encoded)
names = ["01_open", "02_call", "03_manager", "04_head", "05_req", "06_close"]
open("concat.txt", "w", newline="\n").write("".join(f"file 'seg/{n}.mp4'\n" for n in names))
run(["-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "-movflags", "+faststart", "../demo.mp4"])
print("TOTAL", dur("../demo.mp4"))
