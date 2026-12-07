"""Launch a combined chart in an isolated instance of the native BMZ player."""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib

from mix_chart import CHART_SUFFIXES, compose


ROOT = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
INSTALL = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "BMZ Player"
PROFILE_ROOT = Path(os.environ["APPDATA"]) / "BMZ Player"
PLAYER = ROOT / "player" / "bmz-player.exe"
ARCHIVES = {".7z", ".zip", ".rar", ".lzh"}
NO_CONSOLE = subprocess.CREATE_NO_WINDOW


def seven_zip():
    executable = shutil.which("7z") or Path(os.environ["ProgramFiles"]) / "7-Zip" / "7z.exe"
    if not Path(executable).is_file():
        raise ValueError("書庫を開くには 7-Zip が必要です。展開済みの譜面も選べます。")
    return str(executable)


def archive_contents(path):
    result = subprocess.run([seven_zip(), "l", "-ba", "-slt", "-sccUTF-8", "--", path],
                            capture_output=True, encoding="utf-8", errors="replace",
                            creationflags=NO_CONSOLE, check=True)
    entries = []
    for block in re.split(r"\n\s*\n", result.stdout.strip()):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        name = fields.get("Path", "")
        rel = PureWindowsPath(name)
        if not name or rel.anchor or ".." in rel.parts or ":" in name or rel.is_reserved():
            raise ValueError(f"書庫のパスを読み込めません: {name}")
        if any(fields.get(key) for key in ("Symbolic Link", "Hard Link", "Reparse Point")):
            raise ValueError("リンクを含む書庫です。展開済みの譜面を選んでください。")
        if rel.suffix.lower() in CHART_SUFFIXES:
            entries.append(rel.as_posix())
    return sorted(entries, key=str.casefold)


def resolve_chart(value, scratch, unpacked):
    archive, delim, entry = value.partition("!/")
    if not delim:
        return Path(value)
    source = Path(archive).resolve()
    if source not in unpacked:
        members = archive_contents(source)
        if entry.replace("\\", "/") not in members:
            raise ValueError(f"書庫に譜面が見つかりません: {entry}")
        dest = scratch / f"song-{len(unpacked) + 1}"
        subprocess.run([seven_zip(), "x", "-y", "-bb0", "-bd", "-sccUTF-8", f"-o{dest}",
                        "--", source], capture_output=True, creationflags=NO_CONSOLE, check=True)
        unpacked[source] = dest, members
    dest, members = unpacked[source]
    if entry.replace("\\", "/") not in members:
        raise ValueError(f"書庫に譜面が見つかりません: {entry}")
    chart = (dest / entry).resolve()
    if not chart.is_relative_to(dest) or not chart.is_file():
        raise ValueError(f"展開した譜面が見つかりません: {entry}")
    return chart


def sections(text, remove):
    """Keep exact TOML for input bindings, skin option names and file selections."""
    keep = True
    result = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("[") and re.match(r"^\[\[?[A-Za-z_]", line):
            root = re.match(r"^\[\[?([\w-]+)", line).group(1)
            keep = root not in remove
        if keep:
            result.append(line)
    return "".join(result).rstrip() + "\n"


def isolated_profile(data, windows_audio=False):
    config = (PROFILE_ROOT / "config.toml").read_text("utf-8-sig")
    active = tomllib.loads(config)["active_profile"]
    profile = (PROFILE_ROOT / "profiles" / active / "profile.toml").read_text("utf-8-sig")
    values = tomllib.loads(profile)
    # BMZ's Lua loader checks canonical library paths. A directory junction to
    # an external skin fails that check. Materialize real library entries.
    skins = data / "skins"
    skins.mkdir(parents=True)
    def copy_asset(src, dest):
        try:
            os.link(Path(src).resolve(), dest)
        except OSError:
            shutil.copy2(src, dest)
        return dest
    for ref in values["skin"].values():
        if isinstance(ref, str) and ref.startswith("data:skins/"):
            pack = Path(ref[5:]).parts[1]
            if not (skins / pack).exists():
                shutil.copytree(PROFILE_ROOT / "skins" / pack, skins / pack, copy_function=copy_asset)
    for mode in ("play7", "play14"):
        ref = values["skin"][mode]
        path = (data / ref[5:]) if ref.startswith("data:") else (
            INSTALL / "resources" / ref[9:] if ref.startswith("resource:") else Path(ref))
        if not path.is_file():
            raise ValueError(f"使用中の {mode} スキンが見つかりません: {ref}")
    config = sections(config, {"songs", "scan", "tables", "updates", "discord", "obs"})
    if windows_audio:
        config = sections(config, {"audio"}) + """
[audio]
backend = "Wasapi"
output_mode = "Shared"
output_device = ""
sample_rate = 48000
sample_rate_mode = "Auto"
buffer_size_mode = "Auto"
buffer_size = 512
asio_driver = ""
output_channel_pair = 0
"""
    config += """
[songs]
roots = []
[scan]
follow_symlinks = false
use_everything = false
auto_rescan_on_startup = false
rescan_missing_files = false
[tables]
sources = []
auto_fetch_on_startup = false
[updates]
enabled = false
check_on_startup = false
[discord]
enabled = false
[obs]
enabled = false
"""
    profile = sections(profile, {"ir"})
    dest = data / "profiles" / active
    dest.mkdir(parents=True)
    (data / "config.toml").write_text(config, encoding="utf-8")
    (dest / "profile.toml").write_text(profile, encoding="utf-8")


def play(sp, dp, switches, start, grace, autoplay, notify=print, extra=(), keep=None, windows_audio=False):
    if not PLAYER.is_file():
        raise FileNotFoundError(f"切り替え対応プレイヤーが見つかりません: {PLAYER}")
    def run(scratch):
        notify("譜面と音源を準備しています…")
        unpacked = {}
        sources = [resolve_chart(chart, scratch, unpacked) for chart in (sp, dp)]
        mixed = compose(*sources, scratch / "mix.bme", switches, start=start, grace=grace)
        data = scratch / "data"
        isolated_profile(data, windows_audio=windows_audio)
        modes = [21 - start if i % 2 == 0 else start for i in range(len(switches))]
        schedule = [str(start)] + [f"{t}:{mode}" for t, mode in zip(mixed.switch_times_ms, modes)]
        env = dict(os.environ, BMZ_MIX_SCHEDULE=",".join(schedule),
                   BMZ_MIX_GRACE_ENDS=",".join(map(str, mixed.grace_end_times_ms)),
                   BMZ_DATA_DIR=str(data), BMZ_RESOURCE_DIR=str(INSTALL / "resources"),
                   BMZ_CACHE_DIR=str(scratch / "cache"), BMZ_LOGS_DIR=str(scratch / "logs"))
        env["PATH"] = str(INSTALL) + os.pathsep + env.get("PATH", "")
        args = [str(PLAYER), "--skip-decide", "--arrange", "off", "--arrange-2p", "off",
                "--double-option", "off"]
        if autoplay:
            args.append("-a")
        args.extend([*extra, str(mixed.output_path)])
        notify("BMZ Player でプレイ中")
        result = subprocess.run(args, cwd=scratch, env=env, creationflags=NO_CONSOLE)
        if result.returncode:
            logs = sorted((scratch / "logs").glob("*.log"))
            details = ""
            if logs:
                lines = logs[-1].read_text("utf-8", errors="replace").splitlines()
                details = "\n" + "\n".join(lines[-4:])[-1100:]
            raise RuntimeError(f"BMZ Player の終了コード {result.returncode}{details}")
    if keep:
        keep.mkdir(parents=True, exist_ok=False)
        run(keep.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="BMZ-7K14K-") as temp:
            run(Path(temp))


def open_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    win = tk.Tk()
    win.title("BMZ  7K / 14K Mix")
    win.columnconfigure(1, weight=1)
    win.minsize(660, 310)
    gap = {"padx": 8, "pady": 6}
    fields = [tk.StringVar(value=str(ROOT / "demo" / f"{m}k.bme")) for m in (7, 14)]
    switches = tk.StringVar(value="4, 8")
    first = tk.StringVar(value="7")
    grace = tk.StringVar(value="1")
    audio_choices = ("BMZ の設定", "Windows の既定出力（共有）")
    audio_output = tk.StringVar(value=audio_choices[0])
    auto = tk.BooleanVar(value=False)
    status = tk.StringVar(value="")
    messages = queue.Queue()
    busy = False

    def choose(i):
        current = Path(fields[i].get().partition("!/")[0])
        name = filedialog.askopenfilename(parent=win, title=f"{(7, 14)[i]}K 譜面を選択",
            initialdir=str(current.parent) if current.exists() and current.parent != ROOT / "demo" else None,
            filetypes=[("BMS 譜面・書庫", "*.bms *.bme *.bml *.7z *.zip *.rar *.lzh")])
        if not name:
            return
        if Path(name).suffix.lower() not in ARCHIVES:
            fields[i].set(name)
            return
        try:
            names = archive_contents(Path(name))
            if not names:
                raise ValueError("書庫に BMS・BME・BML 譜面がありません。")
        except Exception as exc:
            messagebox.showerror("書庫", str(exc), parent=win)
            return
        dialog = tk.Toplevel(win)
        dialog.title(f"{(7, 14)[i]}K 譜面を選択 — {Path(name).name}")
        dialog.transient(win)
        box = tk.Listbox(dialog, width=78, height=min(20, max(5, len(names))))
        for item in names:
            box.insert("end", item)
        box.pack(expand=True, fill="both", padx=10, pady=8)
        def accept(*_):
            if box.curselection():
                fields[i].set(f"{name}!/{names[box.curselection()[0]]}")
                dialog.destroy()
        box.bind("<Double-Button-1>", accept)
        box.bind("<Return>", accept)
        ttk.Button(dialog, text="選択", command=accept).pack(pady=6)
        box.selection_set(0)
        box.focus_set()
        dialog.grab_set()

    for i, mode in enumerate((7, 14)):
        ttk.Label(win, text=f"{mode}K 譜面").grid(row=i, column=0, sticky="w", **gap)
        ttk.Entry(win, textvariable=fields[i]).grid(row=i, column=1, sticky="ew", **gap)
        ttk.Button(win, text="参照…", command=lambda n=i: choose(n)).grid(row=i, column=2, **gap)
    for row, label, widget in [
        (2, "切り替え小節 (#000 基準)", ttk.Entry(win, textvariable=switches)),
        (3, "開始モード", ttk.Combobox(win, values=["7", "14"], textvariable=first, state="readonly", width=6)),
        (4, "切り替え猶予 (小節)", ttk.Combobox(win, values=["0.5", "1", "2"], textvariable=grace, state="readonly", width=6)),
        (5, "音声出力", ttk.Combobox(win, values=audio_choices, textvariable=audio_output, state="readonly", width=26))]:
        ttk.Label(win, text=label).grid(row=row, column=0, sticky="w", **gap)
        widget.grid(row=row, column=1, sticky="w", **gap)
    ttk.Checkbutton(win, text="オートプレイ", variable=auto).grid(row=6, column=1, sticky="w", **gap)
    ttk.Label(win, textvariable=status).grid(row=7, column=0, columnspan=2, sticky="w", **gap)

    def launch():
        nonlocal busy
        try:
            marks = [int(x.lstrip("#")) for x in re.split(r"[,、，\s]+", switches.get().strip()) if x]
            args = (fields[0].get(), fields[1].get(), marks, int(first.get()), float(grace.get()), auto.get())
            windows_audio = audio_output.get() == audio_choices[1]
        except ValueError:
            messagebox.showerror("切り替え小節", "4, 8 のように小節番号を入力してください。")
            return
        busy = True
        button.state(["disabled"])
        def worker():
            try:
                play(*args, notify=lambda text: messages.put(("status", text)), windows_audio=windows_audio)
                messages.put(("done", "プレイが終了しました。"))
            except Exception as exc:
                messages.put(("error", str(exc)))
        threading.Thread(target=worker, daemon=False).start()

    def poll():
        nonlocal busy
        while not messages.empty():
            event, text = messages.get_nowait()
            if event == "status":
                status.set(text)
            else:
                busy = False
                button.state(["!disabled"])
                status.set(text if event == "done" else "譜面または実行環境を確認してください。")
                if event == "error":
                    messagebox.showerror("7K / 14K Mix", text, parent=win)
        win.after(100, poll)
    button = ttk.Button(win, text="プレイ開始", command=launch)
    button.grid(row=7, column=2, **gap)
    win.protocol("WM_DELETE_WINDOW", lambda: win.iconify() if busy else win.destroy())
    poll()
    win.mainloop()


if __name__ == "__main__":
    if len(sys.argv) == 1:
        open_gui()
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("sp")
        parser.add_argument("dp")
        parser.add_argument("--switch", type=int, action="append", required=True)
        parser.add_argument("--start", type=int, choices=(7, 14), default=7)
        parser.add_argument("--grace", type=float, choices=(0.5, 1, 2), default=1)
        parser.add_argument("--auto", action="store_true")
        parser.add_argument("--windows-audio", action="store_true", help="use the default Windows shared audio output")
        args = parser.parse_args()
        play(args.sp, args.dp, args.switch, args.start, args.grace, args.auto, windows_audio=args.windows_audio)
