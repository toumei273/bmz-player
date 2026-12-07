"""Compose two timing-compatible BMS charts into a native BMZ 14K chart."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import json
from math import gcd
from pathlib import Path
import re
import shutil
import tempfile
import wave


ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
CHART_SUFFIXES = {".bms", ".bme", ".bml"}
NOTE_COLUMNS = "12345689"
BGA_CHANNELS = {"04", "06", "07", "0A"}
TEXT_HEADERS = {
    "TITLE", "SUBTITLE", "ARTIST", "SUBARTIST", "GENRE", "PLAYLEVEL",
    "RANK", "DEFEXRANK", "TOTAL", "DIFFICULTY", "COMMENT",
}
IMAGE_HEADERS = {"STAGEFILE", "BANNER", "BACKBMP"}
AUDIO_SUFFIXES = (".wav", ".ogg", ".mp3", ".flac")
DATA_LINE = re.compile(r"#([0-9]{3})([0-9A-Za-z]{2})\s*:\s*(.*)")
NUMBER = re.compile(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
TOKEN = re.compile(r"[a-zA-Z0-9]{2}")
MAX_ROW_SLOTS = 65_536
READ_IN_US = 500_000


class MixError(ValueError):
    """An input chart cannot be mixed without changing its interpretation."""


@dataclass(frozen=True)
class MixResult:
    output_path: Path
    switch_measures: tuple[int, ...]
    switch_times_ms: tuple[int, ...]
    grace_end_times_ms: tuple[int, ...]
    assets_path: Path


@dataclass(frozen=True)
class Event:
    position: Fraction
    channel: str
    value: int

    @property
    def measure(self) -> int:
        return int(self.position)


@dataclass
class Chart:
    path: Path
    mode: int
    headers: dict[str, str] = field(default_factory=dict)
    wav: dict[int, str] = field(default_factory=dict)
    bmp: dict[int, str] = field(default_factory=dict)
    lengths: dict[int, Fraction] = field(default_factory=dict)
    data: list[Event] = field(default_factory=list)
    bpm: Fraction = Fraction(0)
    volwav: int = 100
    tempo: dict[tuple[Fraction, str], Fraction] = field(default_factory=dict)
    lnobj: int | None = None
    lnmode: int | None = None
    holds: dict[Event, Event] = field(default_factory=dict)


def read_text(path: Path) -> str:
    data = path.read_bytes()
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp932")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise MixError(f"{path}: expected UTF-8, UTF-16 with BOM, or Windows-31J")


def object_id(token: str, base: int) -> int:
    if not TOKEN.fullmatch(token):
        raise MixError(f"invalid object ID {token!r}")
    token = token.upper() if base == 36 else token
    return ALPHABET.index(token[0]) * base + ALPHABET.index(token[1])


def number(value: str) -> Fraction:
    if len(value) > 48 or not NUMBER.fullmatch(value):
        raise MixError(f"invalid positive number {value!r}")
    parsed = Fraction(value)
    if not Fraction(1, 1_000_000_000) <= parsed <= 1_000_000_000:
        raise MixError(f"number out of range {value!r}")
    return parsed


def note_channel(channel: str) -> bool:
    return channel[0] in "123456DE" and channel[1] in NOTE_COLUMNS


def lane_of(channel: str) -> tuple[bool, str]:
    return channel[0] in "246E", channel[1]


def header(line: str) -> tuple[str, str]:
    match = re.fullmatch(r"#([^\s:]+)(?:\s*[:\s]\s*(.*))?", line)
    if not match:
        raise MixError(f"malformed directive {line!r}")
    return match.group(1), match.group(2) or ""


def parse_chart(path: Path, mode: int) -> Chart:
    if path.suffix.lower() not in CHART_SUFFIXES:
        raise MixError(f"{path}: expected a local BMS, BME, or BML chart")
    encoded_lines = read_text(path).splitlines()
    base = 36
    for line_no, line in enumerate(encoded_lines, 1):
        if re.match(r"^\s*#BASE(?:[\s:]|$)", line, flags=re.I):
            _, argument = header(line.strip())
            if argument not in {"36", "62"}:
                raise MixError(f"{path}:{line_no}: unsupported #BASE {argument!r}")
            base = int(argument)
    chart = Chart(path, mode)
    objects: list[Event] = []
    bpm_definitions: dict[int, Fraction] = {}
    stop_definitions: dict[int, Fraction] = {}
    for line_no, raw_line in enumerate(encoded_lines, 1):
        line = raw_line.strip()
        if not line.startswith("#"):
            continue
        try:
            match = DATA_LINE.fullmatch(line)
            if match:
                measure, channel, payload = match.groups()
                measure = int(measure)
                channel = channel.upper()
                if channel == "02":
                    length = number(payload)
                    if not Fraction(1, 1_000_000) <= length <= 256:
                        raise MixError("measure length outside the supported range")
                    if length != 1:
                        chart.lengths[measure] = length
                    else:
                        chart.lengths.pop(measure, None)
                    continue
                if channel not in {"01", "03", "08", "09"} | BGA_CHANNELS and not note_channel(channel):
                    raise MixError(f"unsupported channel {channel}")
                if not payload or len(payload) % 2 or len(payload) > 2 * MAX_ROW_SLOTS:
                    raise MixError(f"invalid object row on channel {channel}")
                count = len(payload) // 2
                for index in range(count):
                    token = payload[2 * index:2 * index + 2]
                    if token == "00":
                        continue
                    if channel == "03":
                        if not re.fullmatch(r"[0-9a-fA-F]{2}", token):
                            raise MixError(f"invalid channel 03 BPM {token!r}")
                        value = int(token, 16)
                    else:
                        value = object_id(token, base)
                    objects.append(Event(measure + Fraction(index, count), channel, value))
                continue
            name, value = header(line)
            command = name.upper()
            if command in TEXT_HEADERS | IMAGE_HEADERS | {"PREVIEW"}:
                chart.headers[command] = value
            elif command == "BPM":
                chart.bpm = number(value)
            elif command == "VOLWAV":
                if not re.fullmatch(r"[0-9]{1,3}", value) or int(value) > 255:
                    raise MixError(f"invalid #VOLWAV {value!r}")
                chart.volwav = int(value)
            elif command == "LNOBJ":
                chart.lnobj = object_id(value, base)
                if chart.lnobj == 0:
                    raise MixError("#LNOBJ cannot be 00")
            elif command == "LNMODE":
                if value not in {"1", "2", "3", "4"}:
                    raise MixError(f"unsupported #LNMODE {value!r}")
                chart.lnmode = int(value)
            elif command == "LNTYPE":
                if value != "1":
                    raise MixError(f"unsupported #LNTYPE {value!r}")
            elif command == "PLAYER":
                if value not in ({"1"} if mode == 7 else {"1", "3"}):
                    raise MixError(f"#PLAYER {value!r} does not match the requested {mode}K chart")
            elif command == "BASE":
                continue
            else:
                definition = re.fullmatch(r"(WAV|BMP|BPM|STOP)([a-zA-Z0-9]{2})", name, re.I | re.ASCII)
                if not definition:
                    raise MixError(f"unsupported directive #{name}")
                prefix, token = definition.groups()
                key = object_id(token, base)
                prefix = prefix.upper()
                if prefix in {"WAV", "BMP"}:
                    if not value:
                        raise MixError(f"missing resource path for #{name}")
                    (chart.wav if prefix == "WAV" else chart.bmp)[key] = value
                else:
                    if not key:
                        raise MixError(f"#{name} cannot define object 00")
                    parsed = number(value)
                    if prefix == "STOP" and parsed.denominator != 1:
                        raise MixError("STOP duration must be an integer")
                    (bpm_definitions if prefix == "BPM" else stop_definitions)[key] = parsed
        except MixError as error:
            raise MixError(f"{path}:{line_no}: {error}") from error
    if not chart.bpm:
        raise MixError(f"{path}: missing initial #BPM")

    used = set()
    lanes = set()
    for event in objects:
        key = event.position, event.channel
        if event.channel != "01" and key in used:
            raise MixError(f"{path}: duplicate channel {event.channel} event at measure {event.position}")
        if event.channel != "01":
            used.add(key)
        if event.channel in {"03", "08", "09"}:
            if event.channel == "03":
                value = Fraction(event.value)
            else:
                definitions = bpm_definitions if event.channel == "08" else stop_definitions
                if event.value not in definitions:
                    raise MixError(f"{path}: undefined timing object at measure {event.position}")
                value = definitions[event.value]
            key = event.position, "09" if event.channel == "09" else "08"
            other = chart.tempo.get(key)
            if other is not None and other != value:
                raise MixError(f"{path}: conflicting BPM changes at measure {event.position}")
            chart.tempo[key] = value
            continue
        chart.data.append(event)
        if note_channel(event.channel):
            lane = lane_of(event.channel)
            if mode == 7 and lane[0]:
                raise MixError(f"{path}: 7K input contains a P2 lane at measure {event.position}")
            if event.channel[0] in "1256":
                lanes.add(lane)

    upper = any(column in "89" for _, column in lanes)
    if not upper or (mode == 14 and not any(side for side, _ in lanes)):
        raise MixError(f"{path}: playable channels do not identify a {mode}K chart")
    analyze_holds(chart)
    return chart


def analyze_holds(chart: Chart) -> None:
    visible: dict[tuple[bool, str], list[Event]] = defaultdict(list)
    long_rows: dict[tuple[bool, str], list[Event]] = defaultdict(list)
    for event in sorted(chart.data, key=lambda event: event.position):
        if event.channel[0] in "12":
            visible[lane_of(event.channel)].append(event)
        elif event.channel[0] in "56":
            long_rows[lane_of(event.channel)].append(event)
    for lane in visible.keys() | long_rows.keys():
        onscreen = visible.get(lane, [])
        endpoints = long_rows.get(lane, [])
        if len(endpoints) % 2:
            raise MixError(f"{chart.path}: unmatched long-channel object at {endpoints[-1].position}")
        markers = []
        pending = None
        for event in onscreen:
            if event.value == chart.lnobj:
                if pending is None:
                    raise MixError(f"{chart.path}: unmatched LNOBJ at {event.position}")
                markers.append((pending, event))
                pending = None
            else:
                pending = event
        index = 0
        for first, end in zip(endpoints[::2], endpoints[1::2]):
            while index < len(onscreen) and onscreen[index].position < first.position:
                index += 1
            if index < len(onscreen) and onscreen[index].position <= end.position:
                raise MixError(f"{chart.path}: visible object overlaps a long-channel hold at {onscreen[index].position}")
            if any(start.position < first.position <= tail.position for start, tail in markers):
                raise MixError(f"{chart.path}: overlapping long note types at measure {first.position}")
            chart.holds[first] = end
        chart.holds.update(markers)


def chart_times(chart: Chart, query: set[Fraction]) -> dict[Fraction, int]:
    """Map measure positions to chart-origin microseconds, before stops at that position."""
    scale = 3_840_000_000  # BMZ measure ticks times its chart import scale.
    starts = [0]
    for measure in range(int(max(query)) + 1):
        starts.append(starts[-1] + int(scale * chart.lengths.get(measure, 1) + Fraction(1, 2)))

    def point_tick(position: Fraction) -> int:
        measure = int(position)
        return starts[measure] + int((starts[measure + 1] - starts[measure]) * (position - measure))

    events = sorted(chart.tempo.items())
    elapsed = 0
    tick = 0
    bpm = chart.bpm
    index = 0
    times = {}
    for query_position in sorted(query):
        while index < len(events) and events[index][0][0] < query_position:
            (position, channel), value = events[index]
            point = point_tick(position)
            elapsed += int(Fraction((point - tick) * 240_000_000, scale) / bpm + Fraction(1, 2))
            tick = point
            if channel == "08":
                bpm = value
            else:
                elapsed += int(value * 240_000_000 / (192 * bpm) + Fraction(1, 2))
            index += 1
        at_query = Fraction((point_tick(query_position) - tick) * 240_000_000, scale) / bpm
        times[query_position] = elapsed + int(at_query + Fraction(1, 2))
    return times


def locate_resource(chart: Chart, raw: str, audio: bool) -> Path:
    raw = raw.replace("\\", "/")
    path = Path(raw)
    if path.is_absolute() or path.drive or ":" in raw:
        raise MixError(f"{chart.path}: expected a relative asset path, got {raw!r}")
    path = chart.path.parent / path
    candidates = [path]
    if audio:
        candidates.extend(path.with_suffix(ext) for ext in AUDIO_SUFFIXES if ext != path.suffix.lower())
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
        try:
            matches = [item for item in candidate.parent.iterdir()
                       if item.name.casefold() == candidate.name.casefold() and item.is_file()]
        except FileNotFoundError:
            continue
        if len(matches) == 1:
            return matches[0].resolve()
        if len(matches) > 1:
            raise MixError(f"{chart.path}: ambiguous asset {raw!r}")
    raise MixError(f"{chart.path}: missing asset {raw!r}")


class Assets:
    def __init__(self, directory: Path, relative: str):
        self.directory = directory
        self.relative = relative
        self.copied: dict[Path, str] = {}

    def add(self, source: Path) -> str:
        if source not in self.copied:
            suffix = source.suffix.lower()
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
                raise MixError(f"unsupported asset extension: {source.name}")
            name = f"{len(self.copied) + 1:04d}{suffix}"
            shutil.copyfile(source, self.directory / name)
            self.copied[source] = f"{self.relative}/{name}"
        return self.copied[source]

    def silence(self) -> str:
        target = self.directory / "silent.wav"
        with wave.open(str(target), "wb") as audio:
            audio.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
            audio.writeframes(b"\0\0" * 44)
        return f"{self.relative}/{target.name}"


def write_rows(rows: dict[tuple[int, str], list[tuple[Fraction, str]]]) -> list[str]:
    lines = []
    for (measure, channel), entries in sorted(rows.items()):
        # Channel 01 permits simultaneous layers. Preserve each layer count
        # without allocating an LCM grid across unrelated sound subdivisions.
        if channel == "01":
            groups: dict[tuple[int, int], list[tuple[Fraction, str]]] = defaultdict(list)
            layers: dict[Fraction, int] = defaultdict(int)
            for position, token in sorted(entries, key=lambda item: item[0]):
                groups[position.denominator, layers[position]].append((position, token))
                layers[position] += 1
        else:
            size = 1
            for position, _ in entries:
                denominator = position.denominator
                size = size // gcd(size, denominator) * denominator
                if size > MAX_ROW_SLOTS:
                    break
            groups = {(size, 0): entries}
        for (size, _), group in sorted(groups.items()):
            if size > MAX_ROW_SLOTS:
                raise MixError(f"measure {measure:03} channel {channel} needs {size} subdivisions")
            slots = ["00"] * size
            for position, token in group:
                slot = int(position * size)
                if slots[slot] != "00":
                    raise MixError(f"duplicate output channel {channel} at {measure + position}")
                slots[slot] = token
            lines.append(f"#{measure:03}{channel}:{''.join(slots)}")
    return lines


def compose(
    sp_path: str | Path,
    dp_path: str | Path,
    output_path: str | Path,
    switches,
    *,
    start: int = 7,
    grace: int | float | Fraction = 2,
) -> MixResult:
    """Emit a mixed chart with a grace window and 500 ms of note read-in.

    Switch and grace-end times exclude the player's lead-in.
    """
    switches = tuple(switches)
    if (type(start) is not int or start not in {7, 14}
            or type(grace) not in {int, float, Fraction} or grace not in (0.5, 1, 2)):
        raise MixError("start must be 7 or 14 and grace must be 0.5, 1, or 2")
    grace = Fraction(grace)
    if not switches or any(type(value) is not int or not 1 <= value <= 999 for value in switches):
        raise MixError("supply one or more BMS measure numbers from 001 to 999")
    if any(right < left + grace for left, right in zip(switches, switches[1:])):
        raise MixError("switches must be in increasing order with no overlapping grace windows")
    sp = parse_chart(Path(sp_path).resolve(), 7)
    dp = parse_chart(Path(dp_path).resolve(), 14)
    output = Path(output_path).resolve()
    if output.suffix.lower() not in CHART_SUFFIXES or output in {sp.path, dp.path}:
        raise MixError("choose a separate .bms, .bme, or .bml output path")
    if sp.bpm != dp.bpm:
        raise MixError(f"initial BPM differs: 7K {sp.bpm}, 14K {dp.bpm}")
    if sp.volwav != dp.volwav:
        raise MixError(f"#VOLWAV differs: 7K {sp.volwav}, 14K {dp.volwav}")
    for measure in sorted(sp.lengths.keys() | dp.lengths.keys()):
        if sp.lengths.get(measure, 1) != dp.lengths.get(measure, 1):
            raise MixError(f"measure length differs at {measure:03}")
    for position, channel in sorted(sp.tempo.keys() | dp.tempo.keys()):
        if sp.tempo.get((position, channel)) != dp.tempo.get((position, channel)):
            raise MixError(f"{'BPM' if channel == '08' else 'STOP'} timing differs at measure {position}")
    if sp.holds and dp.holds and sp.lnmode != dp.lnmode:
        raise MixError("the two charts use different #LNMODE settings")

    if any(measure > max(event.position for event in chart.data) for chart in (sp, dp) for measure in switches):
        raise MixError("each switch must occur within both charts")

    grace_ends = tuple(measure + grace for measure in switches)
    positions = {event.position for chart in (sp, dp) for event in chart.data}
    positions.update(Fraction(measure) for measure in switches + grace_ends)
    times = chart_times(sp, positions)

    def state(position: Fraction) -> tuple[int, bool, int]:
        segment = bisect_right(switches, position)
        mode = start if segment % 2 == 0 else 21 - start
        playable = segment == 0 or times[position] >= times[grace_ends[segment - 1]] + READ_IN_US
        return mode, playable, segment

    selected: list[tuple[Chart, Event]] = []
    for chart in (sp, dp):
        downgraded = set()
        tails = {end: first for first, end in chart.holds.items()}
        for first, end in chart.holds.items():
            before = state(first.position)
            after = state(end.position)
            if before != after or before[0] != chart.mode or not before[1]:
                downgraded.update((first, end))
        for event in chart.data:
            channel = event.channel
            if channel in BGA_CHANNELS:
                if chart is sp:
                    selected.append((chart, event))
                continue
            active, playable, _ = state(event.position)
            if active != chart.mode:
                continue
            if channel == "01" or (playable and event not in downgraded):
                selected.append((chart, event))
            elif channel[0] in "1256":
                head = tails.get(event)
                if head is None or (channel[0] in "56" and event.value != head.value):
                    selected.append((chart, Event(event.position, "01", event.value)))

    if not any(event.channel[0] in "1256" for _, event in selected):
        raise MixError("the mix has no playable notes after applying the grace windows")

    start_times = tuple((times[measure] + 500) // 1000 for measure in switches)
    end_times = tuple((times[measure] + 500) // 1000 for measure in grace_ends)
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = "mix_" + hashlib.sha256(output.name.encode("utf-8")).hexdigest()[:10] + "_"
    asset_directory = Path(tempfile.mkdtemp(prefix=prefix, dir=output.parent))
    try:
        assets = Assets(asset_directory, asset_directory.name)
        rendered = render_chart(sp, dp, selected, assets)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="\n",
                                         dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(rendered)
                stream.close()
                temporary.replace(output)
            finally:
                stream.close()
                temporary.unlink(missing_ok=True)
    except BaseException:
        shutil.rmtree(asset_directory)
        raise
    return MixResult(output, switches, start_times, end_times, asset_directory)


def render_chart(sp: Chart, dp: Chart, selected: list[tuple[Chart, Event]], assets: Assets) -> str:
    def marker(chart: Chart, event: Event) -> bool:
        return event.channel[0] in "12" and event.value == chart.lnobj

    def is_sound(chart: Chart, event: Event) -> bool:
        return (event.channel == "01" or event.channel[0] in "123456") and not marker(chart, event)

    sound_keys = sorted({(chart.mode, event.value) for chart, event in selected if is_sound(chart, event)})
    sound_ids: dict[tuple[int, int], int] = {}
    sound_sources: dict[tuple[int, Path], int] = {}
    for mode, key in sound_keys:
        chart = sp if mode == 7 else dp
        if key not in chart.wav:
            raise MixError(f"{chart.path}: undefined WAV object {key}")
        audio = locate_resource(chart, chart.wav[key], audio=True)
        # Share matching IDs between charts. Different IDs can intentionally
        # name the same sample so that their playback can overlap.
        sound_ids[mode, key] = sound_sources.setdefault((key, audio), len(sound_sources) + 1)

    lanes = {lane_of(event.channel) for _, event in selected if note_channel(event.channel)}
    needs_mode_note = not (any(side for side, _ in lanes) and any(column in "89" for _, column in lanes))
    bga_keys = sorted({event.value for _, event in selected if event.channel in BGA_CHANNELS})
    has_lnobj = any(marker(chart, event) for chart, event in selected)
    bpm_values = sorted({value for (_, channel), value in sp.tempo.items() if channel == "08"})
    stop_values = sorted({value for (_, channel), value in sp.tempo.items() if channel == "09"})
    mine_values = [event.value for _, event in selected if event.channel[0] in "DE"]
    maximum = max(len(sound_sources) + needs_mode_note + has_lnobj, len(bga_keys),
                  len(bpm_values), len(stop_values), max(mine_values, default=0))
    base = 36 if maximum < 36 ** 2 else 62
    if maximum >= base ** 2:
        raise MixError("the combined chart exceeds the BMS object ID capacity")

    def code(value: int) -> str:
        return ALPHABET[value // base] + ALPHABET[value % base]

    def decimal(value: Fraction) -> str:
        # JSON emits the shortest round-trip decimal for a double, as used by BMZ.
        return json.dumps(float(value))

    marker_key = base ** 2 - 1
    silent_key = len(sound_sources) + 1
    bga_ids = {key: number for number, key in enumerate(bga_keys, 1)}
    bpm_ids = {value: number for number, value in enumerate(bpm_values, 1)}
    stop_ids = {value: number for number, value in enumerate(stop_values, 1)}
    lines = ["#PLAYER 3", f"#BPM {decimal(sp.bpm)}"]
    if sp.volwav != 100:
        lines.append(f"#VOLWAV {sp.volwav}")
    if base == 62:
        lines.insert(0, "#BASE 62")
    lines.extend(f"#{key} {value}" for key, value in sp.headers.items() if key in TEXT_HEADERS and key != "TITLE")
    lines.append(f"#TITLE {sp.headers.get('TITLE', sp.path.stem)} [7K/14K]")
    for header_name in sorted(IMAGE_HEADERS | {"PREVIEW"}):
        if value := sp.headers.get(header_name):
            path = locate_resource(sp, value, audio=header_name == "PREVIEW")
            lines.append(f"#{header_name} {assets.add(path)}")
    lnmode = sp.lnmode if sp.holds else dp.lnmode
    if lnmode is not None:
        lines.append(f"#LNMODE {lnmode}")
    if has_lnobj:
        lines.append(f"#LNOBJ {code(marker_key)}")
    for (_, audio), mapped in sound_sources.items():
        lines.append(f"#WAV{code(mapped)} {assets.add(audio)}")
    if needs_mode_note:
        lines.append(f"#WAV{code(silent_key)} {assets.silence()}")
    for chart in (sp, dp):
        if chart.wav.get(0) and any(source is chart and event.channel[0] in "DE" for source, event in selected):
            raise MixError(f"{chart.path}: audible mine sample #WAV00 is unsupported")
    for key in ([0] if 0 in sp.bmp else []) + bga_keys:
        if key not in sp.bmp:
            raise MixError(f"{sp.path}: undefined BMP object {key}")
        bitmap = locate_resource(sp, sp.bmp[key], audio=False)
        lines.append(f"#BMP{code(bga_ids.get(key, 0))} {assets.add(bitmap)}")
    lines.extend(f"#BPM{code(key)} {decimal(value)}" for value, key in bpm_ids.items())
    lines.extend(f"#STOP{code(key)} {int(value)}" for value, key in stop_ids.items())
    lines.extend(f"#{measure:03}02:{decimal(length)}" for measure, length in sorted(sp.lengths.items()))

    rows: dict[tuple[int, str], list[tuple[Fraction, str]]] = defaultdict(list)

    def add(position: Fraction, channel: str, key: int) -> None:
        measure = int(position)
        rows[measure, channel].append((position - measure, code(key)))

    for (position, channel), value in sp.tempo.items():
        ids = bpm_ids if channel == "08" else stop_ids
        add(position, channel, ids[value])
    for chart, event in selected:
        if marker(chart, event):
            key = marker_key
        elif event.channel in BGA_CHANNELS:
            key = bga_ids[event.value]
        elif event.channel[0] in "DE":
            key = event.value
        else:
            key = sound_ids[chart.mode, event.value]
        add(event.position, event.channel, key)
    # BMZ infers K14 from its lane objects. A silent invisible P2 key
    # guarantees the mode even if the selected DP measures have few notes.
    if needs_mode_note:
        add(Fraction(0), "48", silent_key)
    return "\n".join(lines + [""] + write_rows(rows)) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sp", help="7K BMS/BME/BML")
    parser.add_argument("dp", help="14K BMS/BME/BML")
    parser.add_argument("output", help="output BMS path")
    parser.add_argument("--switch", type=int, required=True, action="append", help="BMS measure number, repeatable")
    parser.add_argument("--start", type=int, choices=(7, 14), default=7)
    parser.add_argument("--grace", type=float, choices=(0.5, 1, 2), default=2)
    args = parser.parse_args()
    try:
        result = compose(args.sp, args.dp, args.output, args.switch, start=args.start, grace=args.grace)
    except (MixError, OSError) as error:
        parser.error(str(error))
    print(json.dumps({
        "output_path": str(result.output_path),
        "assets_path": str(result.assets_path),
        "switch_measures": result.switch_measures,
        "switch_times_ms": result.switch_times_ms,
        "grace_end_times_ms": result.grace_end_times_ms,
    }, ensure_ascii=True))


if __name__ == "__main__":
    main()
