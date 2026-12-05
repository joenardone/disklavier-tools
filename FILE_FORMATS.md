# Disklavier file formats and playback

The project has two conversion paths. PianoSoft CD WAV rips use a shared audio clock to recover the piano part and any speaker accompaniment. Floppy exports provide a sequence of MIDI events and delays that `fil2mid.py` converts directly. Both workflows produce Standard MIDI Files. [16-DPSK decoder architecture](DPSK_DECODER.md) · [FIL converter](fil2mid.py)

## PianoSoft CD playback files

| File | Role |
| --- | --- |
| `01 - Track Name.mid` | Type 0 Standard MIDI File containing the piano performance. |
| `01 - Track Name.mp3` | Optional speaker accompaniment, encoded from the WAV's left channel. |
| `cover.jpg` | Album-level artwork shared by the tracks in the folder. |

The MIDI and MP3 use the same `NN - Track Name` stem and sit in the same album folder. `pianosoft_cd.py` derives the track number from the input filename or an explicit override. It resolves the title from the explicit override, the filename, or the embedded PianoSoft title, in that order. It stages the generated files and checks for existing destination names before publishing. [CD converter](pianosoft_cd.py)

The MP3 uses two copies of the left channel, 44.1 kHz audio, and a default bitrate of 192 kbps. The encoder writes ID3v2.3 title, track number, and album tags, plus Xing/Info timing information for encoder delay and padding. The MIDI and MP3 use the WAV start as a common origin, so keep their lead-in when preparing playback files. [Accompaniment encoder](extract_audio_lchannel.py)

## Native floppy exports

PPFBU can export native FIL/ESEQ or standard MIDI from a compatible floppy or disk image. The native conversion path begins with the exported `.fil`, or its base64 representation `.fil.b64`. A standard MIDI export can go directly to the MIDI metadata tools. [PPFBU](https://www.kinura.net/ppfbu/) · [FIL converter](fil2mid.py)

### ESEQ header and event stream

The converter recognizes an ESEQ header by `OM-E` at offset `0x08`. It uses the following positions in that format.

| Offset | Field |
| --- | --- |
| `0x18–0x19` | Target resolution, 16-bit little-endian. |
| `0x1A–0x1B` | FIL timebase, 16-bit little-endian. |
| `0x57–0x7B` | Display title, ending at the first byte `0xF0` or higher. |
| `0x7C` | Start of the performance stream after the 124-byte header. |

In the performance stream, a delay follows one event and applies to the next. The converter reads `F3` with one delay byte or `F4` with two 7-bit delay bytes in low-to-high order. It attaches that delay to the next MIDI event. With both timing fields populated, the converter uses ESEQ delays directly as MIDI ticks. For other inputs, `--ticks-per-unit` supplies the scaling factor. The output resolution is 384 ticks per quarter note, with a default tempo of 120 BPM. [ESEQ parser and MIDI writer](fil2mid.py)

### Standard MIDI and XF Solo

Type 0 MIDI holds one track. With multi-track merging enabled, the Type 0 converter orders events by absolute tick, then recomputes the delta times for the merged track. The original resolution and event schedule carry over. [Type 0 conversion](convert_midi_type.py)

The FIL converter writes a track title when available and adds Yamaha XF Solo sequencer-specific markers, including `XF02` and XG setup markers. The XF utility adds those markers to existing Type 0 MIDI for DKC-900 Solo recognition. `embed_tags_metadata.py` reads matching UTF-8 `key=value` sidecars such as `01 - Track Name.tags.txt` and maps fields such as title, artist, album, and genre to MIDI metadata. [FIL converter](fil2mid.py) · [XF Solo utility](add_xf_solo_metadata.py) · [Tag import](embed_tags_metadata.py)

## DKC-900 album artwork

An album folder can contain its playback files and a single `cover.jpg`. The cover utility applies EXIF orientation, center-crops the image to square, and writes a **265 × 265 baseline RGB JPEG** by default. [Cover normalization](normalize_coverart.py)

The DKC-900 library records album artwork in the SQLite `.dkvsong.db` database. The patcher looks up `album.album_path`, resolves that path relative to the database directory, and checks for `cover.jpg` in the album folder. It fills a blank `album.coverart_path` with the album path plus `/cover.jpg`. It decodes URL escapes for the filesystem lookup and preserves the database's path spelling when writing the reference. The updater backs up the database and commits the changes in one transaction. [Database patcher](patch_dkvsong_coverart.py)
