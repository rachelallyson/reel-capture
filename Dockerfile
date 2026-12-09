FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# bake the free transcription model into the image so it's ready instantly
ARG LOCAL_WHISPER_MODEL=small
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${LOCAL_WHISPER_MODEL}', device='cpu', compute_type='int8')"
COPY app ./app
ENV PORT=8000
CMD ["sh", "-c", "pip install -q -U yt-dlp && uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
