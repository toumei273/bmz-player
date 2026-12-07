from pathlib import Path
from array import array
from math import exp, pi, sin
import wave

root = Path(__file__).resolve().parents[1] / "demo"
root.mkdir(exist_ok=True)
rate = 22050
for name, freq, decay in (("pulse", 110, 8), ("low", 220, 9), ("high", 329.63, 8)):
    with wave.open(str(root / f"{name}.wav"), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        tone = array("h")
        for n in range(int(rate * 0.4)):
            t = n / rate
            env = min(1, t * 300) * exp(-t * decay) * min(1, (0.4-t) * 80)
            tone.append(int(6500 * env * (sin(2*pi*freq*t) + 0.22*sin(4*pi*freq*t))))
        wav.writeframes(tone.tobytes())

for mode in (7, 14):
    lines = [f"#PLAYER {1 if mode == 7 else 3}", "#TITLE Switch Study", "#ARTIST 7K / 14K Mix",
             "#BPM 150", "#PLAYLEVEL 2", "#RANK 2", "#TOTAL 240", "#WAV01 pulse.wav",
             "#WAV02 low.wav", "#WAV03 high.wav"]
    for m in range(12):
        lines.append(f"#{m:03}01:01010101")
        for i in range(4):
            side = "2" if mode == 14 and i % 2 else "1"
            lane = "1234589"[(m + i) % 7]
            cells = ["00"] * 4
            cells[i] = "03" if i % 2 else "02"
            lines.append(f"#{m:03}{side}{lane}:" + "".join(cells))
    (root / f"{mode}k.bme").write_text("\n".join(lines) + "\n", encoding="ascii")
