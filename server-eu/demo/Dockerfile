FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 gcc libc6-dev linux-libc-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/server/requirements-server.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt
COPY app/ /app/
RUN useradd -u 10001 -m dictate && mkdir /data && chown dictate /data
USER dictate
ENV HOME=/data PYNPUT_BACKEND=dummy HF_HUB_DISABLE_PROGRESS_BARS=1 PYTHONUNBUFFERED=1
CMD ["sh", "-c", "python -m server download-model && exec python -m server serve --host 0.0.0.0 --port 8000 --threads 2,2"]
