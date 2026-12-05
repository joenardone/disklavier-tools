# PianoSoft 16-DPSK decoder architecture

A supported PianoSoft Plus Audio CD rip stores the piano performance as **16-DPSK**, or 16-level differential phase-shift keying, in the right WAV channel. The left channel carries any speaker accompaniment. Both channels share the same 44,100 Hz sample clock. A mono rip of the data channel supplies the piano signal directly.

Yamaha's CD modulation patent describes a 6.30 kHz carrier, 3,150 symbols per second, and four bits per symbol. The phase change between successive symbols carries the nibble. Other audio/MIDI CD formats can use frequency-shift keying, where the carrier frequency carries the symbol. [Yamaha modulation patent, Fig. 5](https://patents.google.com/patent/JP2002215145A/en) · [Yamaha US patent on multiple modulations](https://patents.google.com/patent/US7348482B2/en)

```mermaid
flowchart LR
    WAV["44.1 kHz WAV"] -->|"Right channel or mono"| DPSK["Align and identify carrier phases"]
    DPSK --> Bytes["Recover nibbles and bytes"]
    Bytes --> Events["Parse and timestamp MIDI events"]
    Events --> MIDI["Type 0 MIDI"]
    WAV -->|"Left channel with a signal"| MP3["Stereo accompaniment MP3"]
```

The piano decoder reads the WAV and recovers timed MIDI events. The CD converter coordinates the two channels, writes the playback files, and assigns the shared track name. [Decoder](wav_to_midi_decoder.py) · [CD converter](pianosoft_cd.py)

## Symbol alignment and demodulation

| Parameter | Value |
| --- | --- |
| WAV sample rate | 44,100 Hz |
| Carrier frequency | 6,300 Hz |
| Symbol width | 14 samples |
| Symbol rate | 3,150 symbols per second |
| Phase states | 16, spaced 22.5° apart |
| Recovered data | 4 bits per phase transition |

The calibration file, historically named `fsk_reference_waveforms.json`, contains one 14-sample waveform for each phase state. All 16 references repeat after seven samples, so each symbol spans two cycles of the same 6.3 kHz carrier. To classify a window, the decoder centers it and compares it against centered, unit-length reference waveforms using normalized correlation. The highest-scoring reference identifies the phase state. [Waveform references](fsk_reference_waveforms.json) · [Correlation code](wav_to_midi_decoder.py)

The first nonzero sample locates the start of the carrier. Its position can fall inside a symbol, so `find_symbol_start` scores all 14 candidate sample phases near that onset. It uses up to 2,400 windows per candidate and averages the best reference score for each window, starting with the second window to avoid partial lead-in silence. The winning phase sets the 14-sample grid for the track. The decoder then matches symbols in blocks and ends the carrier stream at the first run of ten zero states. [Phase alignment and symbol extraction](wav_to_midi_decoder.py)

On the affected Yamaha rips, starting the grid at the first nonzero sample misaligned the windows with the symbol boundaries. A shifted window can contain samples from two different phase states. Scoring the candidate alignments recovered valid titles and events with the same waveform references and transition table.

## State transitions and byte framing

The encoding represents each nibble as a step around the 16 phase states. The decoder takes the difference between adjacent states modulo 16 and maps the phase step back to a nibble with the fixed `REVERSE_SCRAMBLE` lookup table.

```text
state_delta = (current_state - previous_state) & 0xF
nibble      = REVERSE_SCRAMBLE[state_delta]
```

The first state provides the initial reference for subtraction. In the sync leader, a delta of 9 decodes to `0xF`. The decoder recognizes a repeating 16-state leader near this pattern, removes qualifying repetitions from the event stream, and records the number of symbols skipped for timing. [State and sync decoding](wav_to_midi_decoder.py)

Nibble pairs are assembled high nibble first. Runs of `F` nibbles produce `0xFF` idle bytes. For an odd-length run, the last nibble is skipped so the next message begins on the correct byte boundary. Each recovered byte retains the index of the symbol on which it ends. This link to the WAV survives skipped nibbles and removal of the title block. [Nibble and byte assembly](wav_to_midi_decoder.py)

## Titles and MIDI events

The verified streams contain a Yamaha title block beginning with `C0 43` and ending with `C7`. An observed layout is `C0 43 71 7E 10 03 <length> <title text> C7`. The decoder extracts printable title text and removes the block and its matching byte-to-symbol entries. The supported CD rips documented here decode through the clear-title path. A separate legacy `BF FF` header branch uses an optional title table. [Metadata parsing](wav_to_midi_decoder.py)

The event parser finds the start of the performance and reads explicit MIDI channel messages, including notes, controls such as sustain, program changes, pressure, and pitch bend. Idle bytes occupy time in the source stream. Only parsed events become MIDI messages. [Channel message parsing](wav_to_midi_decoder.py)

## Timing and synchronization

Each event is scheduled at the end of the symbol that carries its last data byte. `first_symbol_sample` is measured from the beginning of the original WAV. `end_symbol_index` is zero-based in the stream after the sync leader.

```text
event_sample = first_symbol_sample + 14 * (skipped_sync_symbols + end_symbol_index + 1)
event_tick   = round(event_sample * 960 / 44100)
delta_ticks  = event_tick - previous_event_tick
```

The MIDI clock uses **480 pulses per quarter note at 120 BPM**, or 960 ticks per second. The fixed tempo represents elapsed time. The actual phrasing and tempo changes of the performance are preserved in the intervals between events. Rounding each absolute position before subtracting the previous tick limits quantization to half a tick, about **0.52 ms**, and avoids accumulating rounding error across a song.

The WAV lead-in and the DPSK sync leader remain part of the elapsed time. When the last event ends before the WAV, the decoder adds an All Notes Off message at the WAV end tick. The last musical event keeps its original timestamp. The accompaniment encoder keeps the same lead-in and copies the left channel to both MP3 channels. This gives the MIDI and MP3 the same time origin. [MIDI timing](wav_to_midi_decoder.py) · [Accompaniment extraction](extract_audio_lchannel.py)

## Playback files

The decoder writes one MIDI track with the title and tempo at tick zero. The CD converter uses the existing Type 0 converter to package that track for playback. The accompaniment stage writes an MP3 when the left channel has a signal. A mono DPSK source or a wholly silent left channel produces MIDI only. See [Disklavier file formats and playback](FILE_FORMATS.md) for the file layout, tags, and album artwork.
