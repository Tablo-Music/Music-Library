"""Writes setting/<song>.txt for every song that does not have one yet.

The app reads those files to know which tracks people play. It numbers the
tracks of a song in the same way as this script, so keep the two in step.
"""

import re
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FOLDER = "setting"
HEADER = """\
# {title}
#
# Change [off] to [play] for every part that people should play.
#   [play] = people can play it
#   [off]  = only heard in the background
#   [mute] = not heard at all
#
# You can also correct a name, for example "Alto Sax". The app picks the
# instrument from it. Keep the numbers.

"""
LINE = re.compile(r"^\s*(\d+)\.\s*(.*?)\s*\[(\w+)\]")
FAMILIES = [
    "Piano", "Bells", "Organ", "Guitar", "Bass", "Strings", "Ensemble", "Brass",
    "Reed", "Flute", "Synth lead", "Synth pad", "Synth effects", "World",
    "Percussion", "Sound effects",
]
SAXES = {64: "Soprano sax", 65: "Alto sax", 66: "Tenor sax", 67: "Baritone sax"}
DRUMS = {*range(35, 60), 69, 70, 82} - {58}


class Unreadable(Exception):
    pass


def midi_tracks(data):
    if data[:4] != b"MThd":
        raise Unreadable("not a MIDI file")
    header, _, count, _ = struct.unpack(">IHHH", data[4:14])
    position = 8 + header
    programs = {}
    names = []
    for _ in range(count):
        while data[position:position + 4] not in (b"MTrk", b""):
            position += 8 + struct.unpack(">I", data[position + 4:position + 8])[0]
        if position + 8 > len(data):
            break
        size = struct.unpack(">I", data[position + 4:position + 8])[0]
        position += 8
        chunk = data[position:position + size]
        position += size
        names += _midi_track(chunk, programs)
    return names


def _midi_track(chunk, programs):
    at = 0
    status = 0
    name = None
    held = {}
    parts = {}  # channel -> [program, notes]

    def length():
        nonlocal at
        value = 0
        for _ in range(4):
            byte = chunk[at]
            at += 1
            value = value << 7 | byte & 0x7F
            if byte < 0x80:
                break
        return value

    while at < len(chunk):
        length()
        if at >= len(chunk):
            break
        if chunk[at] >= 0x80:
            status = chunk[at]
            at += 1
        if status == 0xFF:
            kind = chunk[at]
            at += 1
            size = length()
            if kind == 0x2F:
                break
            if kind == 0x03 and name is None:
                name = chunk[at:at + size].decode("utf-8", "replace").strip()
            at += size
            status = 0
        elif status in (0xF0, 0xF7):
            at += length()
            status = 0
        elif status == 0:
            raise Unreadable("damaged MIDI event")
        else:
            kind, channel = status & 0xF0, status & 0x0F
            if kind in (0xC0, 0xD0):
                if kind == 0xC0:
                    programs[channel] = chunk[at] & 0x7F
                at += 1
                continue
            if at + 2 > len(chunk):
                break
            key, velocity = chunk[at], chunk[at + 1]
            at += 2
            if kind == 0x90 and velocity > 0:
                held[channel, key] = held.get((channel, key), 0) + 1
            elif kind in (0x80, 0x90) and held.get((channel, key), 0) > 0:
                held[channel, key] -= 1
                part = parts.setdefault(channel, [programs.get(channel, 0), 0])
                if channel != 9 or key in DRUMS:
                    part[1] += 1

    heard = [(ch, program) for ch, (program, notes) in parts.items() if notes]
    if len(heard) == 1 and name:
        return [name]
    return [
        "Drums" if ch == 9 else SAXES.get(program, FAMILIES[program // 8])
        for ch, program in heard
    ]


def musicxml_tracks(data):
    root = ET.fromstring(data)
    if root.tag != "score-partwise":
        raise Unreadable("not a partwise MusicXML score")
    titles = {
        part.get("id"): (part.findtext("part-name") or "").strip()
        for part in root.iterfind("part-list/score-part")
    }
    return [
        titles.get(part.get("id")) or f"Part {i}"
        for i, part in enumerate(root.iterfind("part"), 1)
        if any(
            note.find("grace") is None
            and note.find("duration") is not None
            and (note.find("pitch") is not None or note.find("unpitched") is not None)
            for note in part.iter("note")
        )
    ]


def without_voices(names):
    """Leaves out "Guitar (2)" after "Guitar". It is played along with it."""
    result = []
    for name in names:
        voice = re.fullmatch(r"(.*) \(\d+\)", name, re.DOTALL)
        if not (voice and result and result[-1] == voice[1]):
            result.append(name)
    return result


def tracks_of(song):
    data = song.read_bytes()
    midi = song.suffix.lower() in (".mid", ".midi")
    names = without_voices(midi_tracks(data) if midi else musicxml_tracks(data))
    if not names:
        raise Unreadable("no notes")
    # Square brackets would look like a setting.
    return [" ".join(re.sub(r"[\[\]]", " ", name).split()) for name in names]


def update(root):
    for song in sorted(root.rglob("*")):
        path = song.relative_to(root)
        if path.parts[0].startswith(".") or path.parts[0] == FOLDER:
            continue
        if song.suffix.lower() not in (".mid", ".midi", ".musicxml", ".xml"):
            continue
        try:
            names = tracks_of(song)
        except (Unreadable, ET.ParseError, IndexError, struct.error) as error:
            print(f"::warning::{path}: {error}")
            continue
        target = root / FOLDER / path.with_suffix(".txt")
        roles = {}
        if target.exists():
            lines = map(LINE.match, target.read_text("utf-8-sig").splitlines())
            old = [line for line in lines if line]
            if len(old) == len(names):
                continue
            # Other tracks than before: keep what still has the same name.
            roles = {line[2]: line[3] for line in old}
        target.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(
            f"{i}. {name} [{roles.get(name, 'off')}]\n"
            for i, name in enumerate(names, 1)
        )
        target.write_text(HEADER.format(title=path.stem) + body, "utf-8", newline="\n")
        print(f"Wrote {target.relative_to(root)}")


if __name__ == "__main__":
    update(Path(sys.argv[1] if len(sys.argv) > 1 else "."))
