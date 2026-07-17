import struct
import io
from pydub import AudioSegment

def add_wav_header(raw_pcm_data, sample_rate=8000, bits_per_sample=16, channels=1):
    """Injects a valid 44-byte RIFF/WAV header container into raw phone line bytes"""
    data_size = len(raw_pcm_data)
    file_size = data_size + 36
    byte_rate = int(sample_rate * channels * bits_per_sample / 8)
    block_align = int(channels * bits_per_sample / 8)

    header = struct.pack('<4sI4s4sIHHIIHH4sI',
        b'RIFF', file_size, b'WAVE', b'fmt ', 16, 1, channels,
        sample_rate, byte_rate, block_align, bits_per_sample, b'data', data_size
    )
    return header + raw_pcm_data

def transcode_to_exotel_pcm(high_res_wav_bytes):
    """Parses incoming high-res wav bytes and resamples strictly to Exotel specifications"""
    try:
        sound = AudioSegment.from_file(io.BytesIO(high_res_wav_bytes), format="wav")
        sound = sound.set_frame_rate(8000).set_channels(1).set_sample_width(2)
        return sound.raw_data
    except Exception as e:
        print(f"[AUDIO ERROR] Downsampling conversion failed: {e}")
        return None

def analyze_vad(audio_buffer, user_started_speaking):
    """Runs dual-state VAD checking. Returns (started_speaking, finished_speaking)"""
    # Check for speech initialization (Volume crosses above -38 dBFS)
    if not user_started_speaking and len(audio_buffer) >= 6400:
        recent_chunk = audio_buffer[-6400:]
        sound_slice = AudioSegment(data=bytes(recent_chunk), sample_width=2, frame_rate=8000, channels=1)
        if sound_slice.dBFS > -38.0:
            return True, False
            
    # Check for speech completion (Volume drops below -45 dBFS for 1.5s)
    if user_started_speaking and len(audio_buffer) >= 32000:
        tail_slice = audio_buffer[-24000:]
        tail_sound = AudioSegment(data=bytes(tail_slice), sample_width=2, frame_rate=8000, channels=1)
        if tail_sound.dBFS < -45.0:
            return True, True
            
    return user_started_speaking, False