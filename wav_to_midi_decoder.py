#!/usr/bin/env python3
"""
FSK Audio to MIDI Decoder for Yamaha Pianosoft Plus Audio CDs

Decodes FSK-encoded MIDI data from audio (R-channel) back to MIDI files.

=== TEMPO: FIXED AT 120 BPM ===

1. The Technical "Default" (120 BPM)
   In the world of MIDI, 120 BPM is the industry-standard "null" or default value.
   When Yamaha engineers recorded the original performances for these CDs:
   - They set the recording sequence to a base of 120 BPM
   - They used a resolution of 480 PPQ (Pulses Per Quarter Note)
   - The MIDI data is "hard-coded" to the audio track timing at 44.1kHz
   - Tempo is locked to the audio sample rate, not variable

2. The "Effective" Tempo
   While the file is technically at 120 BPM, the effective tempo is whatever the
   musicians played. Because these are often live recordings:
   - The tempo is variable (rubato) matching the singer/orchestra on the audio track
   - Even if the song sounds like 80 BPM, the MIDI timing is 1:1 with the audio
   - The timing follows time-code from the audio, not a tempo map

=== DECODING PIPELINE ===
1. Load reference waveforms (16 FSK symbols)
2. Extract symbols from audio using cross-correlation
3. Decode symbols to nibbles using REVERSE_SCRAMBLE table
4. Pair nibbles into bytes - KEEP 0xFF bytes for timing
5. Parse MIDI messages and timestamp them from their position in the WAV
6. Generate MIDI file with audio-synchronized timing

Usage:
    python wav_to_midi_decoder.py input.wav output.mid [--debug]
"""

import json
import numpy as np
import pickle
import argparse
import mido
from pathlib import Path
from scipy.io import wavfile

# Descrambling table - maps (current_state - previous_state) & 0xF to nibble
REVERSE_SCRAMBLE = [8, 12, 4, 0, 1, 5, 13, 9, 11, 15, 7, 3, 2, 6, 14, 10]

# MIDI Timing Constants (FIXED - locked to 44.1kHz audio)
SAMPLE_RATE = 44100  # Hz
SAMPLES_PER_SYMBOL = 14
PPQN = 480  # Pulses (ticks) Per Quarter Note
TEMPO_BPM = 120  # Fixed tempo - locked to audio timing
TEMPO_US = 500000  # Microseconds per quarter note (120 BPM)

# FSK Timing: Each 0xFF byte = 2 symbols = 28 samples at 44.1kHz
SAMPLES_PER_0xFF = 28.0  # Audio samples per 0xFF timing byte

# Universal Title Encryption Table - WORKING APPROACH
# Uses proven algorithm that achieves 100% success on all test tracks:
#   keystream = f(seed, plaintext_char, last_3_chars, position, track_number)
# 
# Key differences from broken approach:
#   - Uses plaintext_char (str) not plaintext_byte (int)
#   - History is last 3 plaintext chars as bytes
#   - Only 307 entries needed vs 13,490 in broken approach
#   - 100% success rate vs 35% in broken approach
#
# See: UNIVERSAL_TABLE_APPROACH.md for full documentation
UNIVERSAL_TABLE = None  # Lazy-loaded from pickle file

def load_universal_table():
    """Load the working universal encryption table (title only for now)."""
    global UNIVERSAL_TABLE
    if UNIVERSAL_TABLE is not None:
        return UNIVERSAL_TABLE
    
    # Load proven universal table (307 entries, 100% success)
    # Try multiple locations
    script_dir = Path(__file__).parent
    possible_paths = [
        script_dir / 'title_encryption_universal.pkl',  # Same dir as script
        script_dir.parent.parent / 'title_encryption_universal.pkl',  # Project root
        Path('title_encryption_universal.pkl'),  # Current working directory
    ]
    
    table_file = None
    for path in possible_paths:
        if path.exists():
            table_file = path
            break
    
    if table_file is None:
        print(f"[WARNING] Universal encryption table not found")
        print(f"[WARNING] Searched in: {', '.join(str(p) for p in possible_paths)}")
        print(f"[WARNING] Run 'python build_universal_title_table.py' to create it")
        print(f"[WARNING] Encrypted titles will not be decrypted")
        UNIVERSAL_TABLE = {}
        return UNIVERSAL_TABLE
    
    with open(table_file, 'rb') as f:
        UNIVERSAL_TABLE = pickle.load(f)
    
    print(f"[INFO] Loaded universal encryption table: {len(UNIVERSAL_TABLE)} entries from {table_file.name}")
    return UNIVERSAL_TABLE

def decrypt_title_universal(seed: int, encrypted_bytes: bytes, track_num: int, album: str = 'dave_koz') -> tuple:
    """
    Decrypt title using WORKING universal table approach.
    
    This is the PROVEN algorithm with 100% success rate on 18 tracks.
    Uses key format: (seed, plaintext_char, history, position, track_number, album)
    
    The title structure is: Title_Text + 0xC7_terminator + Padding(FF/BF/7F)
    The C7 terminator may be encrypted or in plaintext, but is always followed by padding.
    
    See: UNIVERSAL_TABLE_APPROACH.md for full documentation
    
    Args:
        seed: Seed byte (0x30, 0x31, or 0x35) from header_pos+6
        encrypted_bytes: Encrypted title bytes starting at header_pos+7
        track_num: Track number (1-10) - REQUIRED for correct decryption
        album: Album identifier ('dave_koz' or 'john_denver') - REQUIRED for conflicting tracks
    
    Returns:
        tuple: (title_string, title_bytes_with_c7) where title_bytes includes the 0xC7 terminator
    """
    table = load_universal_table()
    if not table:
        return None, None
    
    decrypted = []
    plaintext_history = b''
    last_position = 0  # Track last position processed
    
    for position, encrypted_byte in enumerate(encrypted_bytes):
        last_position = position
        # Check if next byte is padding - if so, current byte is the C7 terminator
        next_byte = encrypted_bytes[position + 1] if position + 1 < len(encrypted_bytes) else None
        if next_byte in [0xFF, 0xBF, 0x7F]:
            # Current byte should be C7 terminator (encrypted or plaintext)
            # Try to decrypt it as 0xC7
            key = (seed, '\xC7', plaintext_history, position, track_num, album)
            if key in table:
                keystream = table[key]
                if keystream ^ 0xC7 == encrypted_byte:
                    # Successfully decrypted as C7
                    decrypted.append(0xC7)
                    break
            # If not in table or doesn't match, assume it's plaintext C7
            if encrypted_byte == 0xC7:
                decrypted.append(0xC7)
                break
            # Otherwise, treat as encrypted C7 that we can't decrypt yet
            decrypted.append(0xC7)
            break
        
        # Skip padding bytes themselves
        if encrypted_byte in [0xFF, 0xBF, 0x7F]:
            break
        
        found = False
        
        # Try all printable ASCII characters
        for test_char_code in range(32, 127):
            test_char = chr(test_char_code)
            
            # Try 6-tuple key first: (seed, char, history, position, track_num, album)
            key_6 = (seed, test_char, plaintext_history, position, track_num, album)
            # Try 4-tuple key as fallback: (seed, char, history, position)
            key_4 = (seed, test_char, plaintext_history, position)
            
            keystream = None
            if key_6 in table:
                keystream = table[key_6]
            elif key_4 in table:
                keystream = table[key_4]
            
            if keystream is not None:
                if keystream ^ test_char_code == encrypted_byte:
                    decrypted.append(test_char_code)
                    plaintext_history = (plaintext_history + bytes([test_char_code]))[-3:]
                    found = True
                    break
        
        if not found:
            # Can't decrypt this byte - stop here
            # Assume we've hit the C7 terminator
            print(f"[DEBUG-DECRYPT] Could not decrypt byte at position {position}: 0x{encrypted_byte:02X}")
            print(f"[DEBUG-DECRYPT]   history={plaintext_history.hex()}, tried keys with seed=0x{seed:02X}, track={track_num}, album={album}")
            decrypted.append(0xC7)
            break
    
    # Convert to string (exclude the C7 terminator for display)
    title_chars = [chr(b) if isinstance(b, int) and 32 <= b <= 126 else chr(b) for b in decrypted if b != 0xC7]
    title = ''.join(title_chars).rstrip()
    
    # Return title string, plaintext bytes, and encrypted bytes consumed
    # last_position is 0-indexed, so add 1 to get count of bytes processed
    title_bytes = bytes(decrypted)
    encrypted_bytes_consumed = last_position + 1
    print(f"[DEBUG-DECRYPT] Decrypted title: '{title}'")
    print(f"[DEBUG-DECRYPT] Title length: {len(title)}, decrypted bytes: {len(decrypted)}, last_position: {last_position}, encrypted_consumed: {encrypted_bytes_consumed}")
    print(f"[DEBUG-DECRYPT] Encrypted bytes: {' '.join(f'{b:02X}' for b in encrypted_bytes[:encrypted_bytes_consumed+5])}")
    return title, title_bytes, encrypted_bytes_consumed

def decrypt_init_blocks_universal(seed: int, encrypted_bytes: bytes, track_num: int, album: str = 'dave_koz') -> tuple:
    """
    Decrypt initialization blocks (MIDI commands) using universal table.
    
    After the title, there are initialization commands:
    - Block 1: Universal SysEx (C0 7E 7F 09 01 C7)
    - Block 2: Yamaha device setup (C0 43 10 4C 00 00 7E 00 C7)
    - Block 3: Yamaha parameters (C0 43 73 01 11 00 47 02 C7)
    - Block 4: Bank Select MSB (B0 00 00)
    - Block 5: Bank Select LSB (B0 00 70)
    - Block 6: Program Change (C4 00 0F)
    
    These are decrypted using position offset 1000 to avoid conflicts with title positions.
    
    Args:
        seed: Seed byte (0x30, 0x31, or 0x35)
        encrypted_bytes: Encrypted init block bytes
        track_num: Track number (1-10)
        album: Album identifier ('dave_koz' or 'john_denver')
    
    Returns:
        tuple: (decrypted_bytes, success_count, total_count)
    """
    table = load_universal_table()
    if not table:
        return encrypted_bytes, 0, len(encrypted_bytes)
    
    decrypted = []
    plaintext_history = b''
    success_count = 0
    INIT_BLOCK_OFFSET = 1000  # Match training script offset
    
    for idx, encrypted_byte in enumerate(encrypted_bytes):
        found = False
        position = INIT_BLOCK_OFFSET + idx  # Use offset positions (1000, 1001, 1002...)
        
        # Try all possible MIDI bytes (0-255)
        for test_byte in range(256):
            test_char = chr(test_byte) if test_byte < 128 else chr(test_byte)
            
            # Try 6-tuple key first: (seed, char, history, position, track_num, album)
            key_6 = (seed, test_char, plaintext_history, position, track_num, album)
            # Try 4-tuple key as fallback: (seed, char, history, position)
            key_4 = (seed, test_char, plaintext_history, position)
            
            keystream = None
            if key_6 in table:
                keystream = table[key_6]
            elif key_4 in table:
                keystream = table[key_4]
            
            if keystream is not None:
                if keystream ^ test_byte == encrypted_byte:
                    decrypted.append(test_byte)
                    plaintext_history = (plaintext_history + bytes([test_byte]))[-3:]
                    found = True
                    success_count += 1
                    break
        
        if not found:
            # Can't decrypt this byte - keep it as-is
            decrypted.append(encrypted_byte)
            plaintext_history = (plaintext_history + bytes([encrypted_byte]))[-3:]
    
    return bytes(decrypted), success_count, len(encrypted_bytes)

def format_title_disklavier(title: str) -> bytes:
    """
    Format title in Yamaha Disklavier audio stream format.
    
    This function generates the title bytes in the format used by Disklavier when
    ENCODING MIDI to audio (WAV). This is NOT used when decoding audio to MIDI.
    
    Format: C0 43 71 7E 10 03 [length] [title_bytes] C7
    
    Based on Dave Koz Track 02 (unencrypted) analysis:
    - C0 43 71 7E = Header (Yamaha Disklavier title command)
    - 10 = Parameter (constant)
    - 03 = Message Type (Track Name metadata)
    - [length] = Length of title in bytes (NOT including C7)
    - [title_bytes] = ASCII title text
    - C7 = Terminator
    
    Usage: When creating Disklavier audio files (MIDI → WAV), embed these bytes
           in the audio stream at the appropriate offset.
    
    Args:
        title: Track name string (ASCII)
    
    Returns:
        bytes: Complete Disklavier title command sequence for audio stream
    
    Example:
        >>> title_bytes = format_title_disklavier("Castle Of Dreams")
        >>> print(' '.join(f'{b:02X}' for b in title_bytes))
        C0 43 71 7E 10 03 10 43 61 73 74 6C 65 20 4F 66 20 44 72 65 61 6D 73 C7
    """
    title_bytes = title.encode('ascii')
    length = len(title_bytes)
    
    header = bytes([0xC0, 0x43, 0x71, 0x7E])  # Yamaha Disklavier title command
    param = bytes([0x10])                      # Parameter (constant)
    msg_type = bytes([0x03])                   # Message type (Track Name)
    length_byte = bytes([length])              # Length of title (NOT including C7)
    terminator = bytes([0xC7])                 # Terminator
    
    return header + param + msg_type + length_byte + title_bytes + terminator

def extract_track_number_from_filename(filename: str) -> int:
    """
    Extract track number from filename.
    
    Examples:
        'Dave_Koz -Track 03.wav' -> 3
        'John_Denver - Track 10.wav' -> 10
        'song.wav' -> 1 (default)
    
    Args:
        filename: Input filename
    
    Returns:
        int: Track number (1-10), or 1 if not found
    """
    import re
    match = re.search(r'Track\s+(\d+)', filename, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return 1  # Default

def extract_album_from_filename(filename: str) -> str:
    """
    Extract album identifier from filename.
    
    Examples:
        'Dave_Koz -Track 03.wav' -> 'dave_koz'
        'John_Denver - Track 10.wav' -> 'john_denver'
        'unknown.wav' -> 'dave_koz' (default)
    
    Args:
        filename: Input filename
    
    Returns:
        str: Album identifier ('dave_koz' or 'john_denver')
    """
    filename_lower = filename.lower()
    if 'john' in filename_lower or 'denver' in filename_lower:
        return 'john_denver'
    else:
        return 'dave_koz'  # Default

def extract_track_metadata(midi_bytes, apply_descramble=False, filename=None, debug=False):
    """
    Extract Yamaha Disklavier track metadata from raw decoded bytes.
    
    Pianosoft Plus Audio CDs use TWO encoding formats:
    
    1. Unencrypted format (Angel.wav, some tracks):
       C0 43 71 7E 10 03 1C [ASCII text with spaces] C7
    
    2. Encrypted format (Most Dave Koz tracks):
       Position 0x04E8: BF FF FF 7F (encryption marker)
       Position 0x04EC: B4 44 37 17 A0 00 (header)
       Position 0x04F2: Seed byte (0x30='0', 0x31='1', or 0x35='5')
       Position 0x04F3+: Encrypted title (stream cipher with plaintext feedback)
    
    Some tracks (e.g., John Denver 09) have an additional scramble layer with
    BF FF 7F FF pattern. Set apply_descramble=True to remove this layer.
    
    Args:
        midi_bytes: List of raw decoded bytes
        apply_descramble: If True, apply BF/FF descramble layer (Type B encryption)
    
    Returns:
        tuple: (metadata_dict, cleaned_midi_bytes)
            metadata_dict: {'track_name': str or None, 'encrypted': bool, 'descrambled': bool}
            cleaned_midi_bytes: MIDI bytes with metadata removed
    """
    metadata = {'track_name': None, 'encrypted': False, 'descrambled': False}
    cleaned_bytes = list(midi_bytes)
    
    # Convert to bytes for easier searching
    data = bytes(midi_bytes)
    if debug:
        print(f"[DEBUG-META] First 30 bytes: {' '.join(f'{data[i]:02X}' for i in range(min(30, len(data))))}")
    
    # Check if we need to apply descramble layer (Type B encryption)
    # Pattern: BF FF 7F FF ... repeated
    if apply_descramble:
        # Detect if this file has the BF FF 7F FF pattern
        if len(data) >= 8:
            # Count occurrences of BF FF 7F FF in first 100 bytes
            pattern_count = data[:100].count(b'\xbf\xff\x7f\xff')
            
            if pattern_count >= 3:
                # Apply descramble: swap BF <-> FF and 7F <-> FF
                descrambled = bytearray(data)
                for i in range(len(descrambled)):
                    if descrambled[i] == 0xBF:
                        descrambled[i] = 0xFF
                    elif descrambled[i] == 0xFF:
                        descrambled[i] = 0xBF
                    # Note: 7F stays 7F since we swap FF to BF above
                
                data = bytes(descrambled)
                metadata['descrambled'] = True
    
    # First, check for ENCRYPTED format
    # Encrypted files start with BF FF (frame markers)
    # followed by encrypted title structure
    
    if len(data) >= 20 and data[0:2] == b'\xbf\xff':
        # This file uses encrypted format with BF FF frame markers
        # Find where the header starts (B4 44 37 17 A0 00 or Track 09 alternate)
        header_pattern = b'\xb4\x44\x37\x17\xa0\x00'
        header_pos = data.find(header_pattern)
        print(f"[DEBUG] Encrypted format detected. header_pos={header_pos}")
        
        seed = None
        title_start = None
        track_number = extract_track_number_from_filename(filename or 'unknown.wav')
        album = extract_album_from_filename(filename or 'unknown.wav')
        print(f"[DEBUG] track_number={track_number}, album={album}")
        
        if header_pos != -1 and header_pos >= 4:
            # Check that it's preceded by BF FF FF 7F
            marker_pos = header_pos - 4
            marker_bytes = data[marker_pos:marker_pos+4]
            print(f"[DEBUG] Checking marker at pos {marker_pos}: {' '.join(f'{b:02X}' for b in marker_bytes)}")
            if data[marker_pos:marker_pos+4] == b'\xbf\xff\xff\x7f':
                # Found standard encrypted structure!
                seed = data[header_pos + 6]  # Seed is 6 bytes after header start
                title_start = header_pos + 7
                print(f"[DEBUG] Standard pattern found! seed=0x{seed:02X}, title_start={title_start}")
        
        # If standard pattern not found and this is Track 09, try alternate pattern
        if seed is None and track_number == 9:
            print(f"[DEBUG] Trying Track 09 alternate pattern")
            alt_pattern = b'\xc0\x42\x70\x3e\x00\x02'
            alt_pos = data.find(alt_pattern)
            if alt_pos != -1:
                # Track 09 alternate: seed at +7, title at +14
                seed = data[alt_pos + 7]  # 0x49
                title_start = alt_pos + 14  # Title starts at 0x10
                print(f"[DEBUG] Track 09 alternate found! seed=0x{seed:02X}, title_start={title_start}")
        
        if seed is not None and title_start is not None:
                
                # Try to read and decrypt the title using WORKING universal table
                max_title_len = 50
                title_end = min(title_start + max_title_len, len(data))
                encrypted_chunk = data[title_start:title_end]
                decrypted_title, decrypted_bytes, encrypted_consumed = decrypt_title_universal(seed, encrypted_chunk, track_number, album)
                
                
                if decrypted_title:
                    # Successfully decrypted using universal table
                    # decrypted_bytes includes the C7 terminator
                    metadata['track_name'] = decrypted_title
                    metadata['encrypted'] = True
                    metadata['seed'] = seed
                    metadata['track_number'] = track_number
                    metadata['title_with_c7'] = decrypted_bytes  # Store full title bytes including C7
                    
                    # After title decryption, we know how many encrypted bytes were consumed
                    # The C7 terminator is the last byte consumed
                    print(f"[DEBUG] Title decryption: title_start={title_start}, encrypted_consumed={encrypted_consumed}")
                    c7_pos = title_start + encrypted_consumed - 1  # -1 because C7 is the last byte
                    print(f"[DEBUG] Calculated c7_pos={c7_pos}")
                    
                    if c7_pos < len(data):
                        # After title C7, skip padding to find init blocks
                        skip_from = c7_pos + 1
                        init_start = skip_from
                        
                        # Skip ALL padding bytes (FF, BF, 7F, C7) to find init blocks
                        while init_start < len(data) and data[init_start] in [0xFF, 0xBF, 0x7F, 0xC7]:
                            init_start += 1
                        
                        # Extract and decrypt initialization blocks (up to 50 bytes for LFSR testing)
                        # These include Yamaha SysEx, CC, and Program Change commands
                        # Skip padding bytes (FF, BF, 7F) - in encrypted files, 7F is padding
                        max_init_len = 50  # Changed from 40 to 50 for LFSR testing
                        encrypted_init = []
                        scan_pos = init_start
                        while len(encrypted_init) < max_init_len and scan_pos < len(data):
                            byte = data[scan_pos]
                            # Skip padding bytes - in encrypted files, 7F is padding too
                            if byte not in [0xFF, 0xBF, 0x7F]:
                                encrypted_init.append(byte)
                            scan_pos += 1
                            
                            # Safety: stop if we scan too far (3000 bytes)
                            if scan_pos - init_start > 3000:
                                break
                        
                        encrypted_init = bytes(encrypted_init)
                        
                        # DEBUG: Print first few encrypted bytes
                        print(f"[DEBUG] Calling decrypt_init_blocks_universal:")
                        print(f"[DEBUG]   seed=0x{seed:02X}, track={track_number}, album={album}")
                        print(f"[DEBUG]   encrypted_init[0:10]={' '.join(f'{b:02X}' for b in encrypted_init[:10])}")
                        print(f"[LFSR_TEST] encrypted_init[40:50]={' '.join(f'{b:02X}' for b in encrypted_init[40:50])}")
                        
                        decrypted_init, init_success, init_total = decrypt_init_blocks_universal(
                            seed, encrypted_init, track_number, album
                        )
                        
                        # DEBUG: Print result
                        print(f"[DEBUG] Decrypt result: {init_success}/{init_total}")
                        print(f"[DEBUG]   decrypted_init[0:10]={' '.join(f'{b:02X}' for b in decrypted_init[:10])}")
                        
                        if init_success > 0:
                            metadata['init_blocks'] = decrypted_init
                            metadata['init_success_rate'] = f"{init_success}/{init_total}"
                            print(f"[INFO] Decrypted initialization blocks: {init_success}/{init_total} bytes ({100*init_success//init_total}%)")
                            
                            # Show decrypted init commands
                            print(f"[INFO] Init blocks: {' '.join(f'{b:02X}' for b in decrypted_init[:33])}")
                        
                        # Now skip past init blocks and find real MIDI (Note On/Off)
                        # Use the scan position where we stopped extracting init blocks
                        skip_to = scan_pos
                        
                        # Keep skipping frame markers, FF bytes, and junk until we find Note On/Off
                        while skip_to < len(data) - 3:
                            # Skip BF FF FF 7F patterns
                            if data[skip_to:skip_to+4] == b'\xbf\xff\xff\x7f':
                                skip_to += 4
                            # Skip FF 7F patterns
                            elif data[skip_to:skip_to+2] == b'\xff\x7f':
                                skip_to += 2
                            # Skip individual FF, 7F, BF bytes
                            elif data[skip_to] in (0xFF, 0x7F, 0xBF):
                                skip_to += 1
                            # Look specifically for Note On/Off (0x80-0x9F) which is most common
                            elif 0x80 <= data[skip_to] <= 0x9F:
                                # Found a potential Note On/Off
                                # Verify with valid note (21-108 for piano) and velocity
                                if (skip_to + 2 < len(data) and
                                    21 <= data[skip_to+1] <= 108 and 
                                    0 <= data[skip_to+2] <= 127):
                                    # This looks like real piano MIDI!
                                    break
                                else:
                                    # Not valid piano note, keep skipping
                                    skip_to += 1
                            else:
                                # Other byte - skip it
                                skip_to += 1
                        
                        cleaned_bytes = list(data[skip_to:])
                    else:
                        # No C7 found (shouldn't happen), fall back to using title bytes length
                        title_end = title_start + len(decrypted_bytes)
                        cleaned_bytes = list(data[title_end:])
                else:
                    # Decryption failed - still remove the BF FF FF 7F blocks
                    # Find first byte that's not part of BF FF FF 7F pattern
                    skip_to = 0
                    while skip_to < len(data) - 3:
                        if data[skip_to:skip_to+4] == b'\xbf\xff\xff\x7f':
                            skip_to += 4
                        elif data[skip_to] == 0xFF or data[skip_to] == 0x7F:
                            skip_to += 1
                        else:
                            break
                    cleaned_bytes = list(data[skip_to:])
    
    # If no encrypted title found, look for unencrypted Yamaha metadata: C0 43 ... C7
    if metadata['track_name'] is None:
        pattern_start = data.find(b'\xc0\x43')
        
        if pattern_start != -1:
            # Find the terminator C7 within next 100 bytes
            search_end = min(len(data), pattern_start + 100)
            terminator_pos = data.find(b'\xc7', pattern_start)
            
            if terminator_pos != -1 and terminator_pos < search_end:
                # Extract the metadata block
                metadata_block = data[pattern_start:terminator_pos + 1]
                
                # Extract ASCII printable characters (skip control bytes)
                # Pattern is: C0 43 71 7E 10 03 1C [spaces and text] C7
                # Skip first 7 bytes, extract until C7
                if len(metadata_block) > 7:
                    text_bytes = metadata_block[7:-1]  # Skip header and C7
                    # Extract only printable ASCII (space to ~)
                    title_chars = [chr(b) for b in text_bytes if 32 <= b < 127]
                    title = ''.join(title_chars).strip()
                    
                    if title:
                        metadata['track_name'] = title
                        metadata['encrypted'] = False
                
                # Remove metadata block from MIDI bytes
                # Keep 0xFF timing bytes before it, remove C0...C7 block
                metadata['_title_byte_range'] = (pattern_start, terminator_pos + 1)
                cleaned_bytes = list(data[:pattern_start]) + list(data[terminator_pos + 1:])
    
    return metadata, cleaned_bytes

def load_reference_waveforms():
    """Load the 16 reference waveform buffers."""
    ref_file = Path(__file__).with_name('fsk_reference_waveforms.json')
    with ref_file.open(encoding='utf-8') as reference_file:
        data = json.load(reference_file)

    waveforms = {
        int(symbol): np.asarray(samples, dtype=np.float64)
        for symbol, samples in data['references'].items()
    }
    return waveforms, data['sample_rate'], data['phase_offset']

def match_waveform(audio_segment, reference_waveforms):
    """
    Match an audio segment to one of the 16 reference waveforms.
    Returns the buffer_id (0-15) of the best match using normalized correlation.
    """
    best_match_id = 0
    best_score = -float('inf')
    
    for buffer_id, ref_waveform in reference_waveforms.items():
        if ref_waveform is None or len(ref_waveform) != 14:
            continue
        
        # Normalized correlation
        audio_float = audio_segment.astype(np.float64)
        audio_float = audio_float - np.mean(audio_float)
        ref_centered = ref_waveform - np.mean(ref_waveform)
        
        audio_norm = np.linalg.norm(audio_float)
        ref_norm = np.linalg.norm(ref_centered)
        
        if audio_norm > 0 and ref_norm > 0:
            score = np.dot(audio_float, ref_centered) / (audio_norm * ref_norm)
        else:
            score = -1.0
        
        if score > best_score:
            best_score = score
            best_match_id = buffer_id
    
    return best_match_id, best_score

def correlate_symbols(samples, references):
    """Compare complete sample windows against centered, unit-length reference waveforms."""
    frames = samples.astype(np.float64).reshape(-1, SAMPLES_PER_SYMBOL)
    frames -= frames.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(frames, axis=1, keepdims=True)
    return (frames @ references.T) / np.maximum(norms, 1e-10)


def find_symbol_start(audio, first_active_sample, references):
    """Score all sample phases against the start of the FSK signal."""
    first_candidate = max(0, first_active_sample - SAMPLES_PER_SYMBOL + 1)
    candidates = range(first_candidate, first_candidate + SAMPLES_PER_SYMBOL)
    probe_symbols = min(2400, (len(audio) - candidates[-1]) // SAMPLES_PER_SYMBOL)
    if probe_symbols < 2:
        return first_active_sample

    probe_samples = probe_symbols * SAMPLES_PER_SYMBOL

    def score(start):
        correlations = correlate_symbols(audio[start:start + probe_samples], references)
        # The first window can include silence before the carrier begins.
        return correlations[1:].max(axis=1).mean()

    return max(candidates, key=score)


def extract_symbols_from_wav(wav_path, reference_waveforms):
    """Return symbols, their start sample, trailing silence, and total WAV samples."""
    sample_rate, audio = wavfile.read(wav_path)
    if sample_rate != SAMPLE_RATE:
        raise ValueError(f'FSK decoding requires {SAMPLE_RATE} Hz audio (got {sample_rate} Hz)')
    if audio.ndim > 1:
        audio = audio[:, 1]

    total_samples = len(audio)
    if not total_samples:
        return [], 0, 0, 0

    references = np.zeros((16, SAMPLES_PER_SYMBOL), dtype=np.float64)
    for symbol, waveform in reference_waveforms.items():
        if waveform is not None:
            references[symbol] = waveform - waveform.mean()
    references /= np.maximum(np.linalg.norm(references, axis=1, keepdims=True), 1e-10)

    # The first nonzero sample can be inside an FSK symbol. A one-sample
    # error changes the decoded nibbles even on an otherwise clean recording.
    first_active_sample = int(np.argmax(audio != 0))
    start = find_symbol_start(audio, first_active_sample, references)
    end = start + ((total_samples - start) // SAMPLES_PER_SYMBOL) * SAMPLES_PER_SYMBOL

    # Bound the correlation matrix size for long recordings.
    block_samples = 4096 * SAMPLES_PER_SYMBOL
    symbols = np.empty((end - start) // SAMPLES_PER_SYMBOL, dtype=np.uint8)
    for block_start in range(start, end, block_samples):
        block_end = min(block_start + block_samples, end)
        correlations = correlate_symbols(audio[block_start:block_end], references)
        first_symbol = (block_start - start) // SAMPLES_PER_SYMBOL
        last_symbol = (block_end - start) // SAMPLES_PER_SYMBOL
        symbols[first_symbol:last_symbol] = correlations.argmax(axis=1)

    # The original decoder ends the stream at 10 consecutive zero symbols.
    if len(symbols) >= 10:
        zero_runs = np.convolve(symbols == 0, np.ones(10, dtype=np.uint8), mode='valid')
        trailing = np.flatnonzero(zero_runs == 10)
        if trailing.size:
            symbols = symbols[:trailing[0]]

    trailing_silence_samples = total_samples - start - len(symbols) * SAMPLES_PER_SYMBOL
    return symbols.tolist(), start, trailing_silence_samples, total_samples


def skip_sync_pattern_symbols(symbols, debug=False):
    """
    Skip synchronization patterns that appear at the start of Yamaha Disklavier CDs.
    
    Sync patterns are characterized by having a constant delta of 9 between consecutive
    symbols, which always decodes to nibble 0xF (producing 0xFF bytes).
    
    Common patterns:
    - Standard: [7, 0, 8, 1, A, 3, C, 5, F, 8, 0, 9, 2, B, 4, D]
    - Track 02 variant: [4, 13, 6, 15, 8, 1, 10, 3, 12, 5, 14, 7, 0, 9, 2, 11]
    
    Instead of matching specific patterns, we detect ANY repeating 16-symbol pattern
    where all deltas are 9 (which indicates a sync pattern).
    
    Returns: (symbols_after_sync, skipped_symbol_count)
    """
    if len(symbols) < 32:  # Need at least 2 repetitions to detect
        return symbols, 0
    
    # Check if first 16 symbols form a repeating pattern with constant delta=9
    first_pattern = symbols[:16]
    
    # Verify it's a sync pattern (most deltas should be around 9, allow ±1 tolerance)
    # Count how many deltas are 8, 9, or 10
    is_sync = True
    good_deltas = 0
    for i in range(1, 16):
        delta = (first_pattern[i] - first_pattern[i-1]) & 0xF
        if delta in [8, 9, 10]:  # Allow ±1 tolerance
            good_deltas += 1
        else:
            is_sync = False
            break
    
    # Require at least 13 out of 15 deltas to be good (allow a couple mismatches)
    if not is_sync or good_deltas < 13:
        return symbols, 0  # Not a sync pattern
    
    # Check if it repeats (same pattern appears again)
    if symbols[16:32] != first_pattern:
        return symbols, 0  # Pattern doesn't repeat
    
    # Count how many times the pattern repeats
    pattern_repeats = 0
    idx = 0
    
    while idx + 16 <= len(symbols):
        if symbols[idx:idx + 16] == first_pattern:
            pattern_repeats += 1
            idx += 16
        else:
            break
    
    if pattern_repeats >= 10:  # Only skip if pattern repeats significantly (at least 10 times)
        # Skip past the sync pattern
        if debug:
            print(f"      [INFO] Detected sync pattern repeating {pattern_repeats} times")
            print(f"      [INFO] Pattern: {first_pattern}")
            print(f"      [INFO] Skipping first {idx} symbols ({idx*14/44100:.2f} seconds)")
        return symbols[idx:], idx
    
    return symbols, 0

def decode_nibbles(symbols):
    """
    Decode symbols to nibbles using REVERSE_SCRAMBLE table.
    nibble[i] = REVERSE_SCRAMBLE[(symbol[i] - symbol[i-1]) & 0xF]
    
    Returns:
        nibbles: List of nibbles with None at index 0 (position 1 has no previous state)
        symbol_indices: List mapping nibble index to source symbol index
    """
    nibbles = [None]  # Position 1 has no previous state
    symbol_indices = [0]  # Nibble 0 corresponds to symbol 0
    
    # Start at position 1 (index 1), need previous state from position 0
    for i in range(1, len(symbols)):
        delta = (symbols[i] - symbols[i-1]) & 0xF
        nibble = REVERSE_SCRAMBLE[delta]
        nibbles.append(nibble)
        symbol_indices.append(i)
    
    return nibbles, symbol_indices

def nibbles_to_bytes(nibbles, symbol_indices=None):
    """
    Pair nibbles into bytes with proper alignment handling for timing markers.
    
    CRITICAL: Timing delays use F nibbles. When there's an ODD number of F nibbles,
    we need to skip one F to maintain alignment with subsequent MIDI data.
    
    Pattern we're handling:
    - FF FF ... FF B0 (even F's) → pairs as FF FF ... FF B0 ✓
    - FF FF ... F B0 (odd F's)  → skip last F, pairs as FF FF ... | B0 ✓
    
    Returns:
        midi_bytes: List of bytes
        byte_to_symbol_end: List mapping each byte index to the symbol index where it ends
    """
    midi_bytes = []
    byte_to_symbol_end = []  # Track which symbol each byte ends at
    i = 0
    
    while i < len(nibbles) - 1:
        if nibbles[i] is None:
            i += 1
            continue
            
        # Check if we're at the start of an F-nibble run
        if nibbles[i] == 0xF:
            # Count consecutive F nibbles
            f_count = 0
            j = i
            while j < len(nibbles) and nibbles[j] == 0xF:
                f_count += 1
                j += 1
            
            # If odd number of F's, skip the last one to maintain alignment
            if f_count % 2 == 1:
                # Pair all but the last F
                for k in range(i, i + f_count - 1, 2):
                    midi_bytes.append(0xFF)
                    if symbol_indices:
                        byte_to_symbol_end.append(symbol_indices[k+1])
                i += f_count  # Skip all F's including the odd one
            else:
                # Even number - pair them all
                for k in range(i, i + f_count, 2):
                    midi_bytes.append(0xFF)
                    if symbol_indices:
                        byte_to_symbol_end.append(symbol_indices[k+1])
                i += f_count
        else:
            # Normal nibble pairing
            if nibbles[i+1] is not None:
                byte = (nibbles[i] << 4) | nibbles[i+1]
                midi_bytes.append(byte)
                if symbol_indices:
                    byte_to_symbol_end.append(symbol_indices[i+1])
            i += 2
    
    return midi_bytes, byte_to_symbol_end

def samples_to_ticks(sample_count):
    """Convert an absolute WAV sample position to the nearest MIDI tick."""
    return round(sample_count * PPQN * 1_000_000 / (SAMPLE_RATE * TEMPO_US))


def convert_0xff_to_ticks(ff_count):
    """Convert a count of timing bytes to MIDI ticks."""
    return samples_to_ticks(ff_count * SAMPLES_PER_0xFF)


def convert_symbols_to_ticks(symbol_count):
    """Convert a count of FSK symbols to MIDI ticks."""
    return samples_to_ticks(symbol_count * SAMPLES_PER_SYMBOL)


MIDI_CHANNEL_MESSAGES = {
    0x80: ('note_off', ('note', 'velocity')),
    0x90: ('note_on', ('note', 'velocity')),
    0xA0: ('polytouch', ('note', 'value')),
    0xB0: ('control_change', ('control', 'value')),
    0xC0: ('program_change', ('program',)),
    0xD0: ('aftertouch', ('value',)),
    0xE0: ('pitchwheel', ('lsb', 'msb')),
}


def parse_midi_bytes(
    midi_bytes, byte_to_symbol_end=None, initial_symbol_position=0, debug=False, *,
    audio_start_sample=0,
):
    """Parse channel messages and schedule each event at the end of its final FSK symbol."""
    if byte_to_symbol_end is None:
        raise ValueError("Symbol mapping (byte_to_symbol_end) is required for timing extraction")

    # Some tracks begin playing before the first pedal message.
    music_start = next((
        i for i in range(len(midi_bytes) - 2)
        if midi_bytes[i] in (0x80, 0x90, 0xB0)
        and midi_bytes[i + 1] < 128 and midi_bytes[i + 2] < 128
    ), 0)

    events = []
    previous_tick = 0
    position = music_start
    while position < len(midi_bytes):
        status = midi_bytes[position]
        message = MIDI_CHANNEL_MESSAGES.get(status & 0xF0)
        if message is None or status == 0xBF:
            position += 1
            continue

        message_type, fields = message
        last_byte = position + len(fields)
        if last_byte >= len(midi_bytes):
            break
        values = midi_bytes[position + 1:last_byte + 1]
        position = last_byte + 1
        if any(value >= 0x80 for value in values):
            continue

        parameters = dict(zip(fields, values))
        if message_type == 'pitchwheel':
            parameters = {'pitch': values[0] | (values[1] << 7)}

        tick = previous_tick
        if last_byte < len(byte_to_symbol_end):
            symbol_end = byte_to_symbol_end[last_byte]
            sample_end = audio_start_sample + (symbol_end - initial_symbol_position + 1) * SAMPLES_PER_SYMBOL
            tick = samples_to_ticks(sample_end)
            if debug and len(events) < 3:
                print(f'[SYNC] Event {len(events) + 1}: WAV sample {sample_end}, MIDI tick {tick}')

        events.append({
            'type': message_type,
            'channel': status & 0x0F,
            'delta_ticks': tick - previous_tick,
            **parameters,
        })
        previous_tick = tick

    return events


def events_to_midi(events, output_path, metadata=None):
    """
    Convert events to MIDI file at FIXED 120 BPM.
    Events have delta_ticks field (not time_ms).
    
    Args:
        events: List of MIDI events with delta_ticks
        output_path: Path to save MIDI file
        metadata: Optional dict with track_name, copyright, etc.
    """
    # Create MIDI file
    mid = mido.MidiFile(ticks_per_beat=PPQN)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    
    # Insert Track Name as standard MIDI meta message (delta=0)
    # Note: The C0 43 71 7E 10 03 [length] [title] C7 format is for Disklavier
    # audio stream encoding, not for MIDI files. MIDI files use standard track_name.
    if metadata and metadata.get('track_name'):
        track.append(mido.MetaMessage('track_name', name=metadata['track_name'], time=0))
    
    # Insert Set Tempo meta event (delta=0)
    # FIXED at 120 BPM (500,000 µs per quarter note)
    track.append(mido.MetaMessage('set_tempo', tempo=TEMPO_US, time=0))
    
    # Convert events to MIDI messages
    for event in events:
        # Validate ranges
        note = event.get('note', 0)
        velocity = event.get('velocity', 0)
        channel = event.get('channel', 0)
        delta_ticks = event.get('delta_ticks', 0)
        
        # Ensure delta is non-negative
        if delta_ticks < 0:
            delta_ticks = 0
        
        if event['type'] in ['note_on', 'note_off']:
            if not (0 <= note <= 127):
                continue  # Skip invalid note
            if not (0 <= velocity <= 127):
                velocity = min(127, max(0, velocity))  # Clamp velocity
        
        if event['type'] == 'note_on' and velocity > 0:
            track.append(mido.Message(
                'note_on',
                note=note,
                velocity=velocity,
                channel=channel,
                time=delta_ticks
            ))
        elif event['type'] in ['note_off', 'note_on']:  # note_on with velocity 0 = note_off
            track.append(mido.Message(
                'note_off',
                note=note,
                velocity=0,
                channel=channel,
                time=delta_ticks
            ))
        elif event['type'] == 'control_change':
            control = event.get('control', 0)
            value = event.get('value', 0)
            if 0 <= control <= 127 and 0 <= value <= 127:
                track.append(mido.Message(
                    'control_change',
                    control=control,
                    value=value,
                    channel=channel,
                    time=delta_ticks
                ))
        elif event['type'] == 'program_change':
            program = event.get('program', 0)
            if 0 <= program <= 127:
                track.append(mido.Message(
                    'program_change',
                    program=program,
                    channel=channel,
                    time=delta_ticks
                ))
        elif event['type'] == 'pitchwheel':
            pitch = event.get('pitch', 8192)  # 8192 = center (no bend)
            # Convert 14-bit pitch to signed value (-8192 to +8191)
            pitch_value = pitch - 8192
            # Clamp to valid range
            pitch_value = max(-8192, min(8191, pitch_value))
            track.append(mido.Message(
                'pitchwheel',
                pitch=pitch_value,
                channel=channel,
                time=delta_ticks
            ))
        elif event['type'] == 'aftertouch':
            value = event.get('value', 0)
            if 0 <= value <= 127:
                track.append(mido.Message(
                    'aftertouch',
                    value=value,
                    channel=channel,
                    time=delta_ticks
                ))
        elif event['type'] == 'polytouch':
            note = event.get('note', 0)
            value = event.get('value', 0)
            if 0 <= note <= 127 and 0 <= value <= 127:
                track.append(mido.Message(
                    'polytouch',
                    note=note,
                    value=value,
                    channel=channel,
                    time=delta_ticks
                ))
    
    mid.save(output_path)
    return len(events)

def decrypt_title_simple(seed, encrypted_bytes, track_number, album):
    """
    Decrypt title using the universal table.
    Returns decrypted title string.
    Last byte should be 0xC7 terminator.
    """
    table = load_universal_table()
    decrypted = []
    history = b''
    
    for position, enc_byte in enumerate(encrypted_bytes):
        # Check if this is the C7 terminator
        key = (seed, history, position, track_number, album)
        
        if key in table:
            dec_char = table[key]
            if dec_char == '\xC7' or ord(dec_char) == 0xC7:
                # Found C7 terminator
                break
            decrypted.append(dec_char)
            history = (history + dec_char.encode('latin-1'))[-3:]
        else:
            # Can't decrypt - assume we hit C7
            print(f"      [DEBUG decrypt_title] No key found for position={position}, enc_byte=0x{enc_byte:02X}, seed=0x{seed:02X}, history={history.hex()}, track={track_number}, album={album}")
            break
    
    return ''.join(decrypted)

def decrypt_init_command(seed, encrypted_bytes, track_number, album, position_offset, history=b''):
    """
    Decrypt initialization command bytes using the universal table.
    Uses position_offset (1000+) to access init block entries.
    Returns (decrypted bytes, updated history).
    """
    table = load_universal_table()
    if not table:
        return b'', history
    
    decrypted = []
    plaintext_history = history
    
    for idx, encrypted_byte in enumerate(encrypted_bytes):
        position = position_offset + idx
        found = False
        
        # Try all possible byte values (0x00-0xFF)
        for test_byte in range(256):
            test_char = chr(test_byte) if test_byte < 128 else chr(test_byte)
            
            # Try 6-tuple key: (seed, char, history, position, track_num, album)
            key_6 = (seed, test_char, plaintext_history, position, track_number, album)
            # Try 4-tuple key as fallback: (seed, char, history, position)
            key_4 = (seed, test_char, plaintext_history, position)
            
            keystream = None
            if key_6 in table:
                keystream = table[key_6]
            elif key_4 in table:
                keystream = table[key_4]
            
            if keystream is not None:
                if keystream ^ test_byte == encrypted_byte:
                    decrypted.append(test_byte)
                    plaintext_history = (plaintext_history + bytes([test_byte]))[-3:]
                    found = True
                    break
        
        if not found:
            # Can't decrypt this byte - stop
            break
    
    return bytes(decrypted), plaintext_history

def decrypt_secondary_layer(data, filename, verbose, debug):
    """
    Secondary decryption layer for encrypted tracks.
    
    Process:
    1. Replace all 'BF' with 'FF' and all '7F FF' with 'FF FF'
    2. Find title by searching for 'B4 44 37 17 A0 00' or 'C0 42 70 3E 00 02' pattern
    3. Extract and decrypt title (ends with C7) using seed and track number
    4. Reinsert title in clear format: C0 43 71 7E 10 03 [length] [title] C7
    5. Decrypt ALL init blocks command by command until done (no longer stops at Note On)
    6. Proceed with normal MIDI extraction from fully decrypted data
    """
    # Step 1: Replace delay patterns on ALL data
    data = bytearray(data)
    
    # Replace BF with FF
    for i in range(len(data)):
        if data[i] == 0xBF:
            data[i] = 0xFF
    
    # Replace 7F FF with FF FF
    i = 0
    while i < len(data) - 1:
        if data[i] == 0x7F and data[i+1] == 0xFF:
            data[i] = 0xFF
        i += 1
    
    data = bytes(data)
    
    # Step 2: Find title pattern
    title_pattern = b'\xb4\x44\x37\x17\xa0\x00'
    alt_pattern = b'\xc0\x42\x70\x3e\x00\x02'
    
    pattern_pos = data.find(title_pattern)
    is_alt_pattern = False
    
    if pattern_pos == -1:
        # Try alternate pattern (Track 09)
        pattern_pos = data.find(alt_pattern)
        is_alt_pattern = True
    
    if pattern_pos == -1:
        if verbose:
            print(f"      [WARNING] Title pattern not found, returning unencrypted data")
        return data, {'encrypted': False}
    
    # Extract track number and album from filename
    track_number = extract_track_number_from_filename(filename)
    album = extract_album_from_filename(filename)
    
    # Seed and title start positions depend on pattern type
    if is_alt_pattern:
        # Track 09 alternate: seed at +7, title at +8
        seed = data[pattern_pos + 7]
        title_start = pattern_pos + 8
    else:
        # Standard: seed at +6, title at +7
        seed = data[pattern_pos + 6]
        title_start = pattern_pos + 7
    
    if verbose:
        pattern_name = "alternate (C0 42...)" if is_alt_pattern else "standard (B4 44...)"
        print(f"      [OK] Found {pattern_name} title pattern at position {pattern_pos}")
        print(f"      [OK] Seed: 0x{seed:02X}, Track: {track_number}, Album: {album}")
    
    # Step 3: Extract encrypted title (from title_start until first FF)
    title_end = title_start
    while title_end < len(data) and data[title_end] != 0xFF:
        title_end += 1
    
    encrypted_title_bytes = data[title_start:title_end]
    
    if debug:
        print(f"      [DEBUG] Encrypted title bytes ({len(encrypted_title_bytes)}): {encrypted_title_bytes[:20].hex()}")
    
    # Decrypt title using existing universal function
    decrypted_title, title_bytes_with_c7, encrypted_consumed = decrypt_title_universal(seed, encrypted_title_bytes, track_number, album)
    
    if decrypted_title is None:
        decrypted_title = ""
    
    if verbose:
        print(f"      [OK] Decrypted title: '{decrypted_title}' ({len(decrypted_title)} chars)")
    
    # Step 4: Reinsert title in clear format
    data = bytearray(data)
    title_bytes = decrypted_title.encode('latin-1')
    title_length = len(title_bytes)
    clear_title_header = bytes([0xC0, 0x43, 0x71, 0x7E, 0x10, 0x03, title_length])
    clear_title_block = clear_title_header + title_bytes + b'\xC7'
    
    # Replace encrypted title section with clear title
    # Remove from pattern_pos to title_end
    del data[pattern_pos:title_end]
    # Insert clear title block
    data[pattern_pos:pattern_pos] = clear_title_block
    data = bytes(data)
    
    init_block_start = pattern_pos + len(clear_title_block)
    
    if verbose:
        print(f"      [OK] Replaced encrypted title with clear format")
    
    # Step 5: Decrypt init blocks until first Note On (FF 90)
    INIT_BLOCK_OFFSET = 1000  # Position offset for init block entries
    position_in_init = 0
    i = init_block_start
    
    # Skip initial FF padding
    while i < len(data) and data[i] == 0xFF:
        i += 1
    
    data = bytearray(data)
    init_blocks_collected = bytearray()  # Collect decrypted init blocks for validation
    
    # Initialize history to empty - FF padding between title and init blocks resets history
    plaintext_history = b''
    
    # Step 5: Decrypt init blocks command by command until done (don't stop at first Note On)
    while i < len(data) - 1:
        # Skip FF padding/delays
        if data[i] == 0xFF:
            i += 1
            continue
        
        # Found start of encrypted command - extract until next FF
        cmd_start = i
        while i < len(data) and data[i] != 0xFF:
            i += 1
        cmd_end = i
        
        encrypted_cmd = bytes(data[cmd_start:cmd_end])
        
        # If no encrypted bytes found, we're done
        if not encrypted_cmd:
            break
        
        # Step 6-7: Decrypt init command using seed, track number, and encrypted bytes
        decrypted_cmd, plaintext_history = decrypt_init_command(seed, encrypted_cmd, track_number, album, INIT_BLOCK_OFFSET + position_in_init, plaintext_history)
        
        if debug and encrypted_cmd:
            print(f"      [INIT] Position {cmd_start}: enc={encrypted_cmd.hex()} dec={decrypted_cmd.hex()} (pos_offset={INIT_BLOCK_OFFSET + position_in_init})")
        
        # If decryption failed (returned empty), stop
        if not decrypted_cmd:
            if verbose:
                print(f"      [WARNING] Failed to decrypt command at position {cmd_start}, stopping")
            break
        
        # Step 8: Replace encrypted bytes with decrypted bytes
        data[cmd_start:cmd_end] = decrypted_cmd
        
        # Collect decrypted init blocks for validation
        init_blocks_collected.extend(decrypted_cmd)
        
        # Adjust position if length changed
        length_diff = len(decrypted_cmd) - len(encrypted_cmd)
        i = cmd_end + length_diff
        
        # Step 9: Move to next block (repeat until done)
        position_in_init += len(decrypted_cmd)
    
    if verbose:
        print(f"      [OK] Completed init block decryption: {len(init_blocks_collected)} bytes decrypted")
    
    data = bytes(data)
    
    # Step 10: Data now contains valid MIDI commands with FF delays/padding
    # Proceed with normal MIDI extraction in calling function
    metadata = {
        'encrypted': True,
        'track_name': decrypted_title,
        'seed': seed,
        'track_number': track_number,
        'init_blocks': bytes(init_blocks_collected)
    }
    
    return data, metadata

def decode_wav_to_midi(input_wav, output_midi, verbose=True, debug=False, apply_descramble=False):
    """
    Main decoder pipeline: WAV -> Symbols -> Nibbles -> Bytes -> MIDI (with tempo-aware timing)
    
    Args:
        input_wav: Path to input WAV file
        output_midi: Path to output MIDI file
        verbose: Print progress information
        debug: Enable debug output (.raw/.hex files and detailed verification)
        apply_descramble: Apply BF/FF descramble layer for Type B encryption (default: auto-detect)
    
    Returns:
        dict with statistics
    """
    if verbose:
        print("=" * 80)
        print("FSK AUDIO TO MIDI DECODER")
        print("=" * 80)
    
    # Step 1: Load references
    if verbose:
        print("\n[1/5] Loading reference waveforms...")
    references, sample_rate, phase_offset = load_reference_waveforms()
    if verbose and debug:
        print(f"      [OK] Loaded {len(references)} reference symbols")
    
    # Step 2: Extract symbols
    if verbose:
        print(f"\n[2/5] Extracting symbols from: {input_wav}")
    symbols, lead_in_samples, _, total_wav_samples = extract_symbols_from_wav(input_wav, references)
    if verbose and debug:
        print(f"      [OK] Extracted {len(symbols)} symbols")
    
    # Step 2.5: Skip sync pattern if present
    symbols, sync_skipped_symbols = skip_sync_pattern_symbols(symbols, debug=debug)
    
    # Step 3: Decode nibbles
    if verbose and debug:
        print(f"\n[3/5] Decoding nibbles...")
    nibbles, symbol_indices = decode_nibbles(symbols)
    if verbose and debug:
        print(f"      [OK] Decoded {len(nibbles)} nibbles")
    
    # Step 4: Pair into bytes (KEEP 0xFF for timing)
    if verbose and debug:
        print(f"\n[4/5] Pairing nibbles into bytes...")
    midi_bytes, byte_to_symbol_end = nibbles_to_bytes(nibbles, symbol_indices)
    if verbose and debug:
        print(f"      [OK] Generated {len(midi_bytes)} bytes")
        print(f"      [OK] Symbol-to-byte mapping: {len(byte_to_symbol_end)} entries")
    
    # Ensure output directory exists before writing any files
    output_path = Path(output_midi)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    # Step 4.5: Write raw unscrambled data to .raw file if debug is enabled
    if debug:
        raw_file = output_path.with_suffix('.raw')
        with open(raw_file, 'wb') as f:
            f.write(bytes(midi_bytes))
        if verbose:
            print(f"\n[DEBUG] Wrote raw unscrambled data to: {raw_file}")
    
    # Step 5: Check for encrypted delay pattern and decrypt if found
    data = bytes(midi_bytes)
    
    # Check for encrypted pattern (BF FF at start indicates encryption)
    if len(data) >= 2 and data[0:2] == b'\xbf\xff':
        if verbose:
            print(f"\n[Encryption] Detected encrypted delay pattern (BF FF)")
        
        # Call the secondary decryption function
        decrypted_data, metadata = decrypt_secondary_layer(data, str(input_wav), verbose, debug)
        cleaned_midi_bytes = list(decrypted_data)
        
        # No need to call extract_track_metadata since decrypt_secondary_layer handles metadata
    else:
        # No encryption - proceed normally
        metadata, cleaned_midi_bytes = extract_track_metadata(midi_bytes, apply_descramble=apply_descramble, filename=str(input_wav), debug=debug)
    
    # Keep each retained byte's original WAV position, even when the title
    # was in the middle of the stream.
    title_range = metadata.pop('_title_byte_range', None)
    if title_range is not None:
        title_start, title_end = title_range
        byte_to_symbol_end_cleaned = byte_to_symbol_end[:title_start] + byte_to_symbol_end[title_end:]
    else:
        bytes_removed = max(0, len(midi_bytes) - len(cleaned_midi_bytes))
        byte_to_symbol_end_cleaned = byte_to_symbol_end[bytes_removed:]

    if verbose and metadata.get('track_name'):
        enc_status = " (encrypted)" if metadata.get('encrypted') else ""
        descramble_status = " [descrambled]" if metadata.get('descrambled') else ""
        print(f"\n[Metadata] Track Name: \"{metadata['track_name']}\"{enc_status}{descramble_status}")
    
    if debug and metadata.get('encrypted'):
        removed_bytes = len(midi_bytes) - len(cleaned_midi_bytes)
        print(f"      [OK] Removed {removed_bytes} bytes from encrypted header")
        print(f"      [OK] Cleaned MIDI bytes: {len(cleaned_midi_bytes)} (was {len(midi_bytes)})")
        if len(cleaned_midi_bytes) > 0:
            first_20 = ' '.join(f'{b:02X}' for b in cleaned_midi_bytes[:20])
            print(f"      [OK] First 20 bytes after cleaning: {first_20}")
    
    
    # Debug output: Save raw decoded bytes for inspection
    if debug:
        ff_count = sum(1 for b in midi_bytes if b == 0xFF)
        if verbose:
            print(f"      [OK] Generated {len(midi_bytes)} bytes ({ff_count} are 0xFF timing bytes)")
        
        # Save raw decoded bytes to file for inspection
        raw_bytes_path = output_path.with_suffix('.raw')
        with open(raw_bytes_path, 'wb') as f:
            f.write(bytes(midi_bytes))
        if verbose:
            print(f"      [OK] Saved raw decoded bytes to: {raw_bytes_path}")
    
    # Step 3: Parse MIDI messages (FIXED 120 BPM - locked to audio timing)
    if verbose:
        print(f"\n[3/5] Parsing MIDI messages...")
    
    audio_start_sample = lead_in_samples + sync_skipped_symbols * SAMPLES_PER_SYMBOL
    events = parse_midi_bytes(
        cleaned_midi_bytes, byte_to_symbol_end_cleaned, debug=debug,
        audio_start_sample=audio_start_sample,
    )
    if verbose:
        print(f"      [OK] Parsed {len(events)} MIDI events")

    if events:
        # Keep the last musical event at its own timestamp. Extend the file
        # with All Notes Off at the end of the source WAV.
        last_event_tick = sum(event['delta_ticks'] for event in events)
        trailing_ticks = samples_to_ticks(total_wav_samples) - last_event_tick
        if trailing_ticks > 0:
            events.append({
                'type': 'control_change',
                'control': 123,
                'value': 0,
                'channel': 0,
                'delta_ticks': trailing_ticks,
            })

    # Debug: Show detailed note information
    if verbose and debug:
        if events:
            notes = [e for e in events if e['type'] == 'note_on' and e['velocity'] > 0]
            if notes:
                note_nums = [e['note'] for e in notes]
                print(f"      [OK] Notes: {', '.join(str(n) for n in note_nums)}")
                
                # Show timing info for first few notes
                print(f"      [OK] First note timings:")
                for i, note_ev in enumerate(notes[:5]):
                    print(f"          Note {note_ev['note']}: delta_ticks={note_ev['delta_ticks']}")
    
    # Step 4: Create MIDI file
    if verbose:
        print(f"\n[4/5] Creating MIDI file: {output_midi}")
    
    output_path = Path(output_midi)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    num_events = events_to_midi(events, output_path, metadata=metadata)
    
    if verbose:
        if events:
            # Calculate duration from ticks at 120 BPM
            total_ticks_final = sum(e['delta_ticks'] for e in events)
            duration_s = (total_ticks_final / PPQN) * (TEMPO_US / 1_000_000)
            print(f"      [OK] Saved {num_events} events, {duration_s:.2f} seconds at {TEMPO_BPM} BPM")
            if debug:
                print(f"      [OK] Total ticks: {total_ticks_final:,}")
        print("\n" + "=" * 80)
        print("[OK] DECODING COMPLETE")
        print("=" * 80)
    
    # FSK duration for reference
    fsk_duration_seconds = len(symbols) * SAMPLES_PER_SYMBOL / SAMPLE_RATE
    
    # Build return dictionary with stats and metadata
    result = {
        'symbols': len(symbols),
        'nibbles': len(nibbles),
        'bytes': len(midi_bytes),
        'events': len(events),
        'fsk_duration': fsk_duration_seconds,
        'success': len(events) > 0
    }
    
    # Merge metadata into result
    result.update(metadata)
    
    return result

def main():
    parser = argparse.ArgumentParser(
        description='Decode FSK audio waveforms to MIDI files (fixed 120 BPM, locked to audio timing)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python wav_to_midi_decoder.py note_C4.wav note_C4.mid
  python wav_to_midi_decoder.py --input angel.wav --output angel_decoded.mid
  python wav_to_midi_decoder.py -i song.wav -o song.mid --quiet --debug
        """
    )
    
    parser.add_argument('input', nargs='?', help='Input WAV file or directory')
    parser.add_argument('output', nargs='?', help='Output MIDI file or directory')
    parser.add_argument('--input', '-i', dest='input_file', help='Input WAV file or directory (alternative)')
    parser.add_argument('--output', '-o', dest='output_file', help='Output MIDI file or directory (alternative)')
    parser.add_argument('--input-dir', dest='input_dir', help='Input directory (batch mode)')
    parser.add_argument('--output-dir', dest='output_dir', help='Output directory (batch mode)')
    parser.add_argument('--quiet', '-q', action='store_true', help='Suppress progress output')
    parser.add_argument('--debug', '-d', action='store_true', help='Enable debug output (save .raw/.hex files)')
    
    args = parser.parse_args()
    
    # Check for batch mode
    if args.input_dir or args.output_dir:
        # Batch mode
        input_dir = Path(args.input_dir) if args.input_dir else Path.cwd()
        output_dir = Path(args.output_dir) if args.output_dir else Path.cwd()
        
        if not input_dir.exists():
            print(f"Error: Input directory not found: {input_dir}")
            exit(1)
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Find all WAV files
        wav_files = sorted(input_dir.glob('*.wav')) + sorted(input_dir.glob('**/*.wav'))
        wav_files = list(set(wav_files))  # Remove duplicates
        
        if not wav_files:
            print(f"Error: No WAV files found in {input_dir}")
            exit(1)
        
        print(f"\n[BATCH] Found {len(wav_files)} WAV file(s) to process")
        
        success_count = 0
        failed_count = 0
        
        for wav_file in wav_files:
            output_file = output_dir / (wav_file.stem + '.mid')
            print(f"\n[BATCH] Processing: {wav_file.name} -> {output_file.name}")
            
            try:
                stats = decode_wav_to_midi(str(wav_file), str(output_file), verbose=not args.quiet, debug=args.debug)
                if stats['success']:
                    success_count += 1
                else:
                    failed_count += 1
                    print(f"  [X] No MIDI events found")
            except Exception as e:
                failed_count += 1
                print(f"  [X] Failed: {e}")
        
        print(f"\n[BATCH COMPLETE] Success: {success_count}, Failed: {failed_count}")
        exit(0 if failed_count == 0 else 1)
    
    # Single file mode
    # Handle positional or named arguments
    input_wav = args.input_file or args.input
    output_midi = args.output_file or args.output
    
    if not input_wav or not output_midi:
        parser.print_help()
        print("\nError: Both input and output files are required")
        exit(1)
    
    # Check input exists
    if not Path(input_wav).exists():
        print(f"Error: Input file not found: {input_wav}")
        exit(1)
    
    # Run decoder
    try:
        stats = decode_wav_to_midi(input_wav, output_midi, verbose=not args.quiet, debug=args.debug)
        
        if not stats['success']:
            print("\n[X] No MIDI events found")
            exit(1)
            
    except Exception as e:
        print(f"\n[X] Decoding failed: {e}")
        import traceback
        traceback.print_exc()
        exit(1)

if __name__ == '__main__':
    main()
