#!/usr/bin/env python3
"""
Extract L-channel audio from PianoSoft Plus Audio CD WAV files and encode to MP3.
Compatible with Yamaha DKC-900 specifications.
"""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave


def has_left_channel_signal(wav):
    """Check every left PCM sample of a stereo WAV for digital silence."""
    sample_width = wav.getsampwidth()
    frame_width = 2 * sample_width
    silent_byte = b'\x80' if sample_width == 1 else b'\x00'
    for frames in iter(lambda: wav.readframes(65536), b''):
        for offset in range(sample_width):
            if frames[offset::frame_width].strip(silent_byte):
                return True
    return False


def extract_left_channel_to_mp3(wav_path, mp3_path, 
                                 bitrate="192k",
                                 sample_rate=44100,
                                 title=None,
                                 artist=None,
                                 album=None,
                                 *, track_number=None) -> bool | None:
    """
    Extract left channel from stereo WAV and encode to MP3.
    
    DKC-900 Compatible Settings:
    - Codec: MP3 (LAME)
    - Sample rate: 44100 Hz
    - Channels: Stereo (duplicated from left)
    - Bitrate: 192 kbps CBR
    - ID3: v2.3
    
    Args:
        wav_path: Path to input stereo WAV file
        mp3_path: Path to output MP3 file
        bitrate: MP3 bitrate (default "192k")
        sample_rate: Sample rate (default 44100)
        title: ID3 title tag
        artist: ID3 artist tag
        album: ID3 album tag
        track_number: ID3 track number tag

    Returns True when an MP3 was written, None when there is no accompaniment,
    or False when the input cannot be read or encoded.
    """
    wav_path = Path(wav_path)
    mp3_path = Path(mp3_path)
    
    print(f"Processing: {wav_path.name}")
    
    try:
        with wave.open(str(wav_path), 'rb') as wav:
            channels = wav.getnchannels()
            rate = wav.getframerate()
            duration = wav.getnframes() / rate
            has_accompaniment = channels == 2 and has_left_channel_signal(wav)
    except (OSError, EOFError, wave.Error) as error:
        print(f"  ERROR: {error}")
        return False

    print(f"  Input: {channels} channels, {rate} Hz, {duration:.2f} sec")
    if channels not in (1, 2):
        print(f"  ERROR: Expected mono or stereo, got {channels} channels")
        return False
    if not has_accompaniment:
        print("  No accompaniment, skipping MP3")
        return None

    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        print("  ERROR: Install FFmpeg with libmp3lame and add it to PATH")
        return False

    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    # Stage the encoder output next to its destination so a failed run leaves
    # any existing MP3 intact. FFmpeg copies the original left samples to both
    # channels without trimming the lead-in or creating an intermediate WAV.
    with TemporaryDirectory(prefix='.pianosoft-audio-', dir=mp3_path.parent) as temp_dir:
        encoded = Path(temp_dir) / 'audio.mp3'
        ffmpeg_cmd = [
            ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
            '-i', str(wav_path),
            '-map', '0:a:0',
            '-map_metadata', '-1',
            '-af', 'pan=stereo|c0=c0|c1=c0',
            '-codec:a', 'libmp3lame',
            '-b:a', bitrate,
            '-ar', str(sample_rate),
            '-id3v2_version', '3',
            '-write_xing', '1',
        ]
        for key, value in (('title', title), ('artist', artist), ('album', album), ('track', track_number)):
            if value:
                ffmpeg_cmd.extend(['-metadata', f'{key}={value}'])
        ffmpeg_cmd.append(str(encoded))

        try:
            result = subprocess.run(ffmpeg_cmd, capture_output=True, text=True)
        except OSError as error:
            print(f"  ERROR: {error}")
            return False
        if result.returncode != 0:
            print(f"  ERROR: ffmpeg failed: {result.stderr.strip()}")
            return False
        encoded.replace(mp3_path)

    print(f"  Output: {mp3_path.name} ({mp3_path.stat().st_size / 1024:.1f} KB)")
    return True


def batch_extract_audio(input_dir, output_dir, album="PianoSoft Plus Audio CD", *, bitrate="192k"):
    """
    Extract L-channel audio from all WAV files in a directory.
    
    Args:
        input_dir: Directory containing WAV files
        output_dir: Directory for output MP3 files
        album: Album name for ID3 tags
        bitrate: MP3 bitrate for all tracks
    """
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    
    wav_files = sorted(path for path in input_dir.iterdir() if path.is_file() and path.suffix.lower() == '.wav')
    
    if not wav_files:
        print(f"No WAV files found in {input_dir}")
        return False
    
    print(f"{'='*70}")
    print(f"EXTRACTING L-CHANNEL AUDIO TO MP3 (DKC-900 COMPATIBLE)")
    print(f"{'='*70}")
    print(f"Input:  {input_dir}")
    print(f"Output: {output_dir}")
    print(f"Files:  {len(wav_files)}")
    print()
    
    converted_count = 0
    skipped_count = 0
    
    for wav_file in wav_files:
        # Extract track number and title from filename
        # Format: "01 Track01.wav" or "02 Track02.wav"
        stem = wav_file.stem
        
        # Try to extract track number
        parts = stem.split(' ', 1)
        if len(parts) == 2 and parts[0].isdigit():
            track_num = parts[0]
            title = f"Track {track_num}"
        else:
            title = stem
        
        mp3_file = output_dir / wav_file.with_suffix('.mp3').name
        
        success = extract_left_channel_to_mp3(
            wav_file,
            mp3_file,
            bitrate=bitrate,
            title=title,
            album=album
        )
        
        if success is True:
            converted_count += 1
        elif success is None:
            skipped_count += 1
        print()
    
    print(f"{'='*70}")
    print(f"COMPLETE: {converted_count}/{len(wav_files)} MP3s created, {skipped_count} without accompaniment")
    print(f"{'='*70}")
    return converted_count + skipped_count == len(wav_files)

if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(
        description="Extract L-channel audio from WAV to MP3 (DKC-900 compatible)"
    )
    parser.add_argument('input', help='Input WAV file or directory')
    parser.add_argument('output', nargs='?', help='Output MP3 file or directory')
    parser.add_argument('--bitrate', default='192k', help='MP3 bitrate (default: 192k)')
    parser.add_argument('--album', default='PianoSoft Plus Audio CD', help='Album name')
    
    args = parser.parse_args()
    
    input_path = Path(args.input)
    
    if input_path.is_dir():
        # Batch mode
        output_dir = Path(args.output) if args.output else input_path / 'audio_mp3'
        success = batch_extract_audio(input_path, output_dir, args.album, bitrate=args.bitrate)
    else:
        # Single file mode
        if not args.output:
            output_path = input_path.with_suffix('.mp3')
        else:
            output_path = Path(args.output)
        
        success = extract_left_channel_to_mp3(
            input_path,
            output_path,
            bitrate=args.bitrate,
            title=input_path.stem,
            album=args.album
        )

    sys.exit(1 if success is False else 0)
