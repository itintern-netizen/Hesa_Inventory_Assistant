import subprocess, json, os, sys
FF=open("/tmp/claude-1000/s/370015578782/scratchpad/ff_path.txt").read().strip()
FP=open("/tmp/claude-1000/s/370015578782/scratchpad/fp_path.txt").read().strip()
LINES={
 "open":"Stock runs out, and waiting costs the sale. So officers just ask by voice. Every figure comes from the database, and nothing books without a yes.",
 "m1":"Orders ready for delivery show on the manager page.",
 "m2":"The manager dispatches one, after a confirmation.",
 "m3":"The manager opens the invoice,",
 "m4":"and marks the order delivered.",
 "h1":"Head office sees every Gujarat and Madhya Pradesh warehouse.",
 "h2":"Here is the order from the call, waiting for approval.",
 "h3":"Suggested transfers show the distance. Nothing moves until someone approves.",
 "h4":"The pilot page counts the real calls and orders, and offers a CSV download.",
 "req":"Three requirements are shown in the footage. The field pilot with real officers is the next step.",
 "close":"Hesa Stock. Ask by voice. Nothing books without a yes.",
}
def win(p): return subprocess.check_output(["wslpath","-w",p]).decode().strip()
def dur(p): return float(subprocess.check_output([FP,"-v","error","-show_entries","format=duration","-of","csv=p=0",p]).decode().strip())
def synth(name,rate):
    open(f"txt/{name}.txt","w",encoding="utf-8").write(LINES[name])
    subprocess.check_call(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",win("tts.ps1"),"-TextFile",win(f"txt/{name}.txt"),"-Out",win(f"tts/{name}_raw.wav"),"-Rate",str(rate)])
# pitch down ~5% with tempo fixed, bass boost ~110 Hz, gentle compressor
BASE="aresample=48000,asetrate=45600,aresample=48000,atempo=1.0526316,equalizer=f=110:t=q:w=0.9:g=5,acompressor=threshold=0.125:ratio=2.5:attack=15:release=250"
def fx(name,extra=""):
    chain=BASE+(","+extra if extra else "")+",loudnorm=I=-16:TP=-1.5:LRA=7"
    subprocess.check_call([FF,"-v","error","-y","-i",f"tts/{name}_raw.wav","-af",chain,"-ar","44100","-ac","1",f"tts/{name}.wav"])
out={}
for n in LINES:
    rate=0
    synth(n,rate); fx(n); d=dur(f"tts/{n}.wav")
    if n=="open":
        # must finish by 9.5 s incl. 0.2 s lead-in -> speech <= 9.2 s; tempo up to 1.15 only if needed
        for rate in (0,1,2):
            synth(n,rate); fx(n); d=dur(f"tts/{n}.wav")
            if d<=9.2*1.15: break
        tempo=max(1.0,d/9.2)
        if tempo>1.0:
            fx(n,f"atempo={tempo:.4f}"); d=dur(f"tts/{n}.wav")
        out["open_rate"]=rate; out["open_tempo"]=round(tempo,3)
    out[n]=round(d,2)
print(json.dumps(out,indent=1))
json.dump(out,open("durations.json","w"))
