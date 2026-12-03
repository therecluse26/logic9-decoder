# Logic Pro 9 `documentData` layout

These notes come from reverse-engineering seven sample projects (Logic 9, 2011 to 2013).
`logic2reaper/logic9.py` is the reference reader. All integers are little-endian.

A Logic 9 project is a package folder: `<name>.logic/LgDoc/documentData`.
This layout is not the Logic X `ProjectData` layout. There are no FourCC chunks.

Status words: **verified** = checked against a screenshot (`LgDoc/windowImage.jpg`) or a bounce.
**assumed** = consistent with the data, but not checked against ground truth.

## Header

| Offset | Type | Meaning |
|---|---|---|
| `0x00` | 4 bytes | magic `23 47 c0 ab` |
| `0x0c` | u32 | pointer base. File offset = pointer − base |
| `0x8a`, `0x8e`, `0x11a` | u32 | copies of the tempo × 10000 |
| `0x1e4`, `0x1ec` | u32 | left and right locator, in ticks, bar 1 = 38400 (verified) |
| `0xe84` | 36 × u32 | list-head pointers |

## Object lists

Head `i` points to an array of object pointers. The array ends where head `i + 1` starts.
Head 34 points to the null object. An empty slot points to the null object. Head 35 is the end of the data.
A handle in an event is `list index × 4`.

| List | Content |
|---|---|
| 1 | signature sequence |
| 3 | tempo sequence |
| 11 | audio files |
| 14 | environment objects. One of them is the mixer: it holds the channel strip records |
| 20 | instruments (channel strips) |
| 23 | sequences. 0 = trash, 1 = arrange, 2 = automation, others = folders and MIDI regions |
| 28 | undo history |

Lists 4, 12, 17 and 22 hold text styles, score styles, groups and locator events (assumed).

## Events

An object starts with a u16 header size. Events follow the header as 16-byte rows.
A row with the high bit of byte 7 set continues the event before it.

First row: byte 0 = status, u16 at 2 = tick fraction / 65536, u32 at 4 = position in ticks.
One quarter note is 960 ticks. Status `0xf1` ends the list.

| Status | Event |
|---|---|
| `0x20` | region that points to a sequence (folder, take folder, MIDI region) |
| `0x24` | region that points to an audio region |
| `0x30` | signature. Row 0 byte 12 = numerator, byte 11 = log2(denominator) |
| `0x60` | tempo. Row 1 u32 at 0 = bpm × 10000 |

### Region event rows

| Row | Offset | Meaning |
|---|---|---|
| 0 | u32 at 12 | flags |
| 1 | u32 at 0 | instrument handle |
| 1 | u8 at 4 | track number, 1-based, in the sequence that holds the event (verified) |
| 1 | u32 at 12 | length in ticks with loops, if the loop flag is set. Else `0x3fffffff`, `0` or `0xf0` |
| 2 | u32 at 0 | `0x20` only: sequence handle |
| 2 | u32 at 8 | `0x24` only: index of the region in the audio file |
| 2 | u32 at 12 | `0x24` only: audio file handle |
| 3 | u8 at 0 | `0x80` on regions with Flex Time (assumed) |
| 4 | u32 at 12 | fade at the region start, in milliseconds. Linear (verified) |
| 4 | u32 at 8 | fade at the region end, in milliseconds (verified) |
| 4 | u8 at 3 | type of the end fade. `0` = linear fade-out. `5` = equal-power crossfade (verified) |
| 5+ | byte 7 = `0xaa` | flex markers. See below |

Flags: `0x1` = muted (verified). `0x10` = the region does not play (verified). `0x200` = loop (verified).
`0x10` is on an inactive take or comp in a take folder, and on each arrange region of a muted track.
Not decoded: `0x100`, `0x1000`, `0x4000`, `0x10000000`, `0x20000000`, `0x80000000`.

Loop: in `Metal song oct 5`, each of the 49 regions with `0x200` has a length in row 1. No region without `0x200` has one.
35 of them also have `0x1000`. 14 do not, and the screenshot shows their loops.
A loop ends where the next region on the track starts. The length in row 1 already includes this cut.
So the loop length is not always a whole multiple of the region length (28800 for a region of 7680 ticks).
A looped audio region with flex markers repeats its markers in each pass. The converter writes one clip for each pass.

### MIDI regions

A MIDI region is a `0x20` region that points to a sequence with no tracks. The events of that sequence are MIDI events.
Sequence header `+0x254` u32 = length of the region in ticks, without loops.
In the sequence, position 38400 is the region start (not 34560).

| Event | Rows | Layout |
|---|---|---|
| note | 2 | Row 0: byte 0 = `0x90` + channel, byte 12 = pitch, byte 11 = velocity. Row 1: u32 at 12 + u16 at 10 / 65536 = length in ticks |
| controller | 1 | byte 0 = `0xb0` + channel, byte 12 = controller number, byte 11 = value |

A played note can start some ticks before 38400 (62 ticks in `Song 1`). The converter moves it to the region start.
A note at or after the region length does not play: the region was made shorter. The converter drops it.
Not decoded: byte 15 of row 0 (`0x80` on some notes), the region parameters (transposition, quantize, velocity).
Other MIDI events (pitch bend, program change, aftertouch) are read with the controller layout (assumed: no sample has one).

Verified: the note times of `Metal song oct 5` match the drum onsets of its bounce in each section, with a constant lag of 20 ms.
The sections have tempo 130 and 155, and signatures 4/4, 15/4, 2/4 and 13/8.

### Fades

A crossfade is centred on the region end. A 20 ms crossfade starts 10 ms before the region end.
It plays 10 ms of audio from after the end of the first region, and 10 ms from before the start of the next region.
A fade-out stops at the region end. A fade-in starts at the region start.

Verified: Logic keeps each rendered fade in `Fade Files/<project>.logic-f24m.aif`.
A model with these rules reproduces that audio (error below 0.3 % for most of 70 edit points).
In the samples, all fades are 10 ms or 20 ms, and all are in take folders.

### Flex markers

Each row: u32 at 0 = sample, counted from the region start. u32 at 12 + u16 at 10 / 65536 = ticks, counted from the region position.
The audio at `sample` plays at `ticks`. Logic stretches the audio between two markers and keeps the pitch.
The last marker (bit `0x2` of byte 6) is the region end. It gives the true length of the region in the arrangement.
Other values of byte 6 (0, 1, 5, 7, 8) are not decoded. The reader uses all markers as mapping points.

Verified: with the markers applied, all 76 comp edit points in `Robot Dreams Vocals` join with no gap (20 had gaps of 2 to 40 ms before).
A clip with one marker and rate 0.616 matches the bounce with correlation 0.85 as a pitch-kept stretch (0.37 with no stretch).

## Positions

- In each sequence, position 34560 is the start of that sequence. This applies to the arrange sequence too.
- Position in the parent = folder position + inner position − 34560.
- Ticks from the project start = arrange position − 34560.
- Sequence header `+0x2f8` (i32) = start of the sequence in ticks from bar 1.
  For the arrange sequence it gives the bar number at the project start: `1 + value / ticks per bar`.
- Automation points use a different origin: 38400 is the project start (verified against a stem).
- The first tempo event is at 38400 in all samples. Tempo events use the same origin (verified with `Metal song oct 5`: 3 tempo events).
- Signature events use the same origin, but the first one is at 0. The signature at the project start is the last event at or before 38400.
  Verified: in `Metal song oct 5`, the regions start on the bar lines of the 15/4 and 13/8 sections (lengths 14400 and 6240 ticks).
- A tempo or signature event can be in the file two times. The reader drops the copy.
- The MIDI events of a MIDI region use 38400 as the region start.
- The locators in the header use a third origin: bar 1 = 38400 (verified).

Verified: each track of a converted project has the same lag against the bounce (onset correlation).
For `Robot Dreams Backtrack`, the bounce starts 9.375 s after the project start. The left locator is at 9.426 s.

## Automation

Sequence 2 (`Automation`) is a folder. It has one region event for each channel strip that has automation.
Row 1 of that event gives the instrument handle. Row 2 gives the handle of a sequence named `*Automation`.

That sequence holds one-row events with status `0xb0`:

| Offset | Meaning |
|---|---|
| u32 at 4 (+ u16 at 2) | position in ticks. 38400 is the project start |
| u32 at 8 | fader value × 2^24. Range 0 to 127 |
| u8 at 12 | 7 = volume, 10 = pan |
| u8 at 15 | `0` = node. `0x40` = a point that Logic wrote on the curve between two nodes |

Volume: 90 = 0 dB and 127 = +6 dB. dB = 40 × log10(value / 90).
Verified against the fader text in four screenshots: 65.576 = −5.5 dB, 68.272 = −4.8 dB, 70.266 = −4.3 dB, 75.291 = −3.1 dB.
Pan: 64 = centre, 0 = left, 127 = right. Screenshot: 52 shows as −12 (verified).
Events with status `0x50` and `0x51` are in the same sequences. They are not decoded (plug-in or send automation, assumed).
The automation mode of a strip (Read or Off) is not decoded. The converter applies each curve.

A ramp in Logic is two nodes. Logic also writes generated points on the ramp (`0x40`), about one for each fader step.
`Song 1` has 270 nodes and 6419 generated points. Other values of byte 15 (`0x80`, `0x20`, rare) count as nodes.
A Logic ramp is a straight line in fader value (median error of the generated points: 0.009).
A REAPER envelope is a straight line in gain. So two nodes alone give a different fade curve in REAPER.
The converter option `--automation-points` selects the points:

| Mode | Points |
|---|---|
| `fit` (default) | the nodes, plus the fewest generated points that keep the gain error below 0.02 |
| `nodes` | the nodes only |
| `all` | each point in the file |

Verified: `Steve Vox 1` with its volume curve matches the stem `VersesSteve.wav`.
The stem is never loud where the curve is below −40 dB. With a shift of one bar, it is loud there 2.7 % of the time.

## Sequence object

`+16` name (C string). Header size = `0x32e` + 60 × track count.
Track record: `+2` u16 flags (`0x10` normal, `0x18` record-armed), `+8` u32 instrument handle.
Track flag `0x100` = the mute button of the track is on (verified).
A backup screenshot of `Arms Instrumental` shows mute on for `OH1`, `OH2` and `Guitar1-1` only. Only these tracks have the flag.
Each arrange region on a muted track has region flag `0x10`. The converter keeps these regions and mutes the track.
Track flag `0x1` is not decoded (`OH1` and the empty track `Audio 33` have it).
The freeze state of a track is not decoded. The regions of a frozen track convert as usual (`Guitar1-2`, `Guitar2-1`).
Instrument 0 marks a placeholder row below an open take folder.

A take folder is a sequence with one track for each take, plus one track for the comp.
Only the regions without flag `0x10` play.

## Audio file object

| Offset | Meaning |
|---|---|
| `+4` u32 | object size (`+0` u16 wraps above `0xffff`) |
| `+16` u16, `+18` | name length, name in UTF-16LE. Absent in older saves |
| `+0x210` | tag `LFUA`. `+10` name (8-bit), `+0x8a` folder path |
| `+0x3d8` | tag `FFIA` (AIFF) or `EVAW` (WAV). `+12` u32 frames, `+20` u32 sample rate, `+24` u16 channels, `+26` u16 bits |
| `+0x452` | region records, `0x2c8` bytes each. Count = (size − `0x71a`) / `0x2c8` + 1 |

Region record: `+0x06` u64 first sample, `+0x0e` u64 file time stamp (1 hour = bar 1), `+0x16` u64 length in samples, `+0x2a` name.

## Instrument object

`+0x74` name (C string).
`+0x29e` u16 channel code. It selects the channel strip record in the mixer (verified in all 7 samples):

| Code | Strip |
|---|---|
| `1` to `0xff` | audio strip. Record type `0x40`, number = code − 1 |
| `0x100` | prelisten |
| `0x101 + inputs + n` | aux strip `n` (0-based). Record type `0x42`. `inputs` = count of type `0x41` records |
| `0x101 + inputs + aux + n` | software instrument strip `n` (0-based). Record type `0x43`. `aux` = count of type `0x42` records |
| `0x2xx`, `0x3xx` | click, master, output (not decoded) |

Software instruments: in `Metal song oct 5`, the 3 drum tracks map to `Inst 1`, `Inst 2`, `Inst 3`.
`Inst 1` has the preset `Aranea Stripped.aupreset`, and the regions of that track have the name `Aranea1`.
In `Song 1`, `Yamaha Grand Piano` maps to `Inst 2`, which has the preset `2.3s_Dark Piano Hall.pst`.
The fader, pan, output and send fields are the same as for an audio strip (assumed).

`+0x2a1` u8 MIDI channel. For an aux it is equal to `n` in all samples.

## Mixer object (channel strip records)

The mixer is the object in list 14 that has u16 `0x1234` at `+0x0a` and an offset table at `+0x84`.
`+0x00` u32 = offset of the first record. The table holds u32 offsets from the object start, and ends at a zero.

Each record has a header of `0xa8` to `0xb4` bytes (`+0` u32 header size). Blocks follow the header (sends, plug-ins).

| Offset | Meaning |
|---|---|
| `+0x04` u16 | type: `0x40` audio, `0x41` input, `0x42` aux, `0x43` instrument, `0x44` output, `0x45` bus, `0x46` master, `0x49` stereo input |
| `+0x06` u16 | number, 0-based |
| `+0x0a` u16 | `0x1234` |
| `+0x10` u32 | record size with the blocks |
| `+0x3c` | default name (`Audio 1`, `Aux 2`, `Bus 3`) |
| `+0x54` u8 | bit `0x04` = Flex Time on. It is set on each track that has flex markers (verified) |
| `+0x55` u8 | fader value, integer part |
| `+0x56` u8 | `1` = stereo. The input codes of the aux strips agree with this (see Routing codes) |
| `+0x58` u8 | bit `0x01` = solo (verified, 3 screenshots). Bit `0x04` = strip that feeds a soloed strip (assumed) |
| `+0x59` u8 | pan, 0 to 127 (verified) |
| `+0x5a` u8 | bit `0x02` = muted by the solo of a different strip (assumed). Bit `0x01` = not decoded |
| `+0x5c` u16 | output routing code (verified) |
| `+0x5e` u16 | input routing code. `0xffff` = none |
| `+0x74` u32 | fader value × 2^24 (verified) |
| `+0x7c` to header end | u32 block offsets from the record start. `0` = empty slot |

For an automated strip, the fader value is the value at the playhead.

### Routing codes

A routing code counts the hardware channels first. The 64 buses follow them.
`outputs` = count of type `0x44` records. `inputs` = count of type `0x41` records.

| Field | Bus `n` (0-based: `Bus 1` is 0) |
|---|---|
| strip output (`+0x5c`) | `outputs / 2 + n`. Codes below `outputs / 2` are output pairs (`0` = Output 1-2) |
| input of a stereo aux (`+0x5e`) | `inputs / 2 + n` |
| input of a mono aux (`+0x5e`) | `inputs + n` |
| send destination | `outputs + n` |

In a project with 20 outputs, output code 18 is `Bus 9` (verified by screenshot).
An aux gets the audio of each strip that has the bus of the aux as output or as send destination.
In all samples, each bus that a track uses has one aux with that input.

### Blocks of a record

Each block starts with u32 size, u16 type at `+4`, u16 number at `+6` and u16 `0x1234` at `+0x0a`.
Blocks of type 1 are plug-in slots. The preset name is at `+0x0e` (`#default.pst`, `Tom EQ High.pst`).
Plug-in settings are not decoded.

A send is a block of size `0x2c` and type 0:

| Offset | Meaning |
|---|---|
| `+0x06` u16 | send slot, 0-based |
| `+0x13` u8 | `1` = the send is bypassed (one screenshot, assumed) |
| `+0x14` u32 | destination routing code |
| `+0x18` u32 | send level × 2^24. Same scale as the fader: 90 = 0 dB |
| `+0x08` u8 | not decoded |

Verified by screenshot: the aux `Toms` in `Song 1` has one send to `Bus 10`. `Bus 10` is the input of the aux `TomWarm`.
The send levels come out as whole dB steps with the fader law (−7.0, −10.0, −13.0, −16.0, −17.0, −23.0 dB).
Pre or post fader is not decoded. The converter writes post-fader sends.

The aux of a send is an effect bus (reverb, delay). Its plug-in does not convert.
With no plug-in, the bus track would add a second copy of the dry audio.
So the converter mutes each bus track that gets only sends.
If a bus track also gets track outputs, the converter mutes only the send.

## Open items

- Region anchor. The reader assumes the anchor is at the region start.
- Fade curve values, and end fade types other than `0` and `5`.
- The flex mode of a track (slicing, monophonic, polyphonic). The converter always stretches.
- Whether a track can have flex markers but Flex Time off.
- Mute on a channel strip that has no arrange track (an aux, for example). Candidate: mixer record `+0x5a` bit `0x01`.
- The freeze state of a track. `Freeze Files/Dev02-Track011-*.aif` is the freeze file of strip `Audio 11`.
- Sends: pre or post fader, and byte `+0x08` of the send block. The automation mode of a strip.
- Plug-in settings (blocks of type 1 in the mixer records).
- The fader of the output and master strips (90 = 0 dB in all samples).
- The pan law of the project.
- MIDI region parameters (transposition, quantize, velocity, delay) and region flag `0x1000`.
- The instrument plug-in of a software instrument strip and its settings.
- Tempo curves. All tempo events in the samples are steps.
