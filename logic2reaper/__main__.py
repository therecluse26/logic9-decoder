"""Command line: python -m logic2reaper <project.logic> [-o out.rpp]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import logic9, rpp
from .convert import arrange


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="logic2reaper",
        description="Convert a Logic Pro 9 project (.logic) to a REAPER project (.rpp). "
                    "Audio clips, MIDI clips, faders, pan, bus routing, sends, volume and pan automation, "
                    "tempo and signature changes. No plug-ins: a software instrument track gets its notes only.")
    ap.add_argument("project", type=Path, help="the .logic package folder")
    ap.add_argument("-o", "--output", type=Path,
                    help="output .rpp file (default: next to the .logic package)")
    ap.add_argument("--audio-root", type=Path,
                    help="folder to search for audio files (default: the folder that holds the .logic package)")
    ap.add_argument("--list", action="store_true", help="print the clips and do not write a file")
    ap.add_argument("--automation-points", choices=("fit", "nodes", "all"), default="fit",
                    help="Logic stores a ramp as two nodes plus many generated points. "
                         "fit (default): the nodes, plus the fewest points that keep Logic's fade curve. "
                         "nodes: the nodes only. all: each point in the file")
    args = ap.parse_args(argv)

    project = args.project.resolve()
    try:
        doc = logic9.load(project)
    except (OSError, logic9.FormatError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    arr = arrange(doc, args.automation_points)

    if args.list:
        for i, track in enumerate(arr.tracks, 1):
            print(f"{i:3} {track.name}")
            for m in track.midi:
                flags = "".join(("M" if m.muted else "", "L" if m.looped else ""))
                print(f"      {m.position:10.3f}s  {m.length:9.3f}s  {flags:3} {m.name}  [MIDI, {m.notes} notes]")
            for c in track.clips:
                flags = "".join(("M" if c.muted else "", "L" if c.looped else "", "F" if c.stretch or c.rate != 1 else ""))
                print(f"      {c.position:10.3f}s  {c.length:9.3f}s  {flags:3} {c.name}  [{c.file.name} @{c.offset:.3f}s]")
    else:
        package = project if project.is_dir() else project.parent.parent
        out = args.output or package.with_suffix(".rpp")
        root = args.audio_root or package.parent
        missing = rpp.write(arr, out, root)
        print(f"wrote {out}")
        if missing:
            print(f"warning: {len(missing)} audio files were not found under {root}:", file=sys.stderr)
            for name in missing[:20]:
                print(f"  {name}", file=sys.stderr)

    clips = sum(len(t.clips) for t in arr.tracks)
    print(f"{len(arr.tracks)} tracks, {clips} clips, tempo {arr.tempo[0][1]:g}, "
          f"project starts at bar {arr.start_bar}")
    print(f"skipped: {arr.skipped_takes} inactive takes, {arr.skipped_midi} empty regions")
    midi = [m for t in arr.tracks for m in t.midi]
    if midi:
        print(f"midi: {len(midi)} MIDI clips ({sum(m.notes for m in midi)} notes) on "
              f"{sum(1 for t in arr.tracks if t.midi)} tracks; put an instrument plug-in on each track to hear them")
    if arr.early_notes:
        print(f"midi: {arr.early_notes} notes start just before their region; they were moved to the region start")
    if len(arr.tempo) > 1 or arr.signatures:
        print(f"tempo: {len(arr.tempo)} tempo events, {len(arr.signatures)} signature changes")
    if arr.muted_tracks:
        print(f"muted: {len(arr.muted_tracks)} tracks had mute on in Logic: {', '.join(arr.muted_tracks)}")
    faders = sum(1 for t in arr.tracks if t.gain != 1.0)
    pans = sum(1 for t in arr.tracks if t.pan != 0.0)
    print(f"mixer: {faders} tracks with a fader level, {pans} tracks with a pan position")
    routed = sum(1 for t in arr.tracks if t.outputs)
    if routed:
        print(f"buses: {routed} tracks send their output to a bus track "
              f"({arr.added_buses} bus tracks added at the end of the track list)")
    sends = sum(len(t.sends) for t in arr.tracks)
    if sends:
        print(f"sends: {sends} sends to effect bus tracks")
    if arr.muted_returns:
        print(f"muted: {len(arr.muted_returns)} effect bus tracks, because their plug-ins do not convert: "
              f"{', '.join(arr.muted_returns)}")
    for label, curves in (("volume", [t.volume for t in arr.tracks if t.volume]),
                          ("pan", [t.pan_points for t in arr.tracks if t.pan_points])):
        if curves:
            print(f"automation: {label} curves on {len(curves)} tracks ({sum(map(len, curves))} points)")
    if arr.automation_points:
        print(f"automation: the Logic file has {arr.automation_points} points; "
              f"mode '{args.automation_points}' selects which points to keep")
    if arr.skipped_automation:
        print(f"not converted: automation of {len(arr.skipped_automation)} channel strips with no track: "
              f"{', '.join(arr.skipped_automation)}")
    if arr.soloed:
        print(f"not converted: solo was on in Logic for: {', '.join(arr.soloed)}")
    if arr.flexed:
        print(f"flex: {arr.flexed} clips have stretch markers or a play rate")
    if arr.crossfades:
        print(f"crossfades: {arr.crossfades}")
    if arr.trimmed_overlaps:
        print(f"trimmed: {arr.trimmed_overlaps} clips that overlapped the next clip on the track")
    for w in dict.fromkeys(arr.warnings):
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
