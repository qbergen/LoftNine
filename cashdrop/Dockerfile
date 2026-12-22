FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt requirements-audio.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-audio.txt
# Fetch the speech model now so the first drop doesn't wait for it.
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8')"
COPY app app
COPY static static
ENV CASHDROP_DATA_DIR=/data
VOLUME /data
EXPOSE 8000
# One worker only: the Instagram watcher runs inside the app process.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
