# Standalone render engine for Intelligent Video Composer.
# Python 3.12 + FFmpeg + headless Chromium + Node 22 + pinned faster-whisper (small.en pre-baked).
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

# Install system dependencies: FFmpeg, Chromium, fonts, and Node.js 22 LTS.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      gnupg \
      ffmpeg \
      chromium \
      fonts-liberation \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Print installed runtime versions in the build log.
RUN python3 --version \
    && node --version \
    && chromium --version \
    && ffmpeg -version | head -n 3

# Install pinned Python libraries matching the proven engine versions.
RUN pip install --no-cache-dir \
      faster-whisper==1.2.1 \
      ctranslate2==4.7.1 \
      av==17.0.0 \
      numpy==2.4.2 \
      pillow==12.1.0

# Pre-download faster-whisper small.en into /opt/asr and verify offline WAV decode + transcribe.
RUN python3 -c "from faster_whisper.utils import download_model; download_model('small.en', output_dir='/opt/asr/faster-whisper-small.en')" \
    && python3 -c "import wave, numpy as np; from faster_whisper import WhisperModel; w=wave.open('/tmp/t.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(np.zeros(16000,dtype=np.int16).tobytes()); w.close(); m=WhisperModel('/opt/asr/faster-whisper-small.en', device='cpu', compute_type='int8', local_files_only=True); list(m.transcribe('/tmp/t.wav', language='en')[0]); print('ASR_OFFLINE_TRANSCRIBE_OK')" \
    && rm -f /tmp/t.wav

WORKDIR /opt/composer_template
COPY compose.py cloud_entry.py capture.mjs scene.html template_config.json /opt/composer_template/
COPY fonts/ /opt/composer_template/fonts/

ENV CHROME=/usr/bin/chromium \
    CHROME_EXTRA_FLAGS="--no-sandbox --disable-gpu --disable-dev-shm-usage" \
    COMPOSER_ASR_MODEL=/opt/asr/faster-whisper-small.en \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["python3", "-B", "/opt/composer_template/cloud_entry.py"]
