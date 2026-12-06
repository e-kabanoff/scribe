FROM python:3.12-slim-bookworm

ARG GIGAAM_REF=e9bbf2e773eedd217c6f0d3b89b9728c41332b7d
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    SCRIBE_DATA=/data SCRIBE_MODELS=/models
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates ffmpeg git libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
    torch==2.10.0 torchaudio==2.10.0 \
    && pip install --no-cache-dir "sherpa-onnx==1.13.8" \
       "gigaam @ git+https://github.com/salute-developers/GigaAM.git@${GIGAAM_REF}"
RUN groupadd -g 10001 scribe && useradd -u 10001 -g scribe scribe \
    && install -d -o scribe -g scribe /data /models
WORKDIR /app
COPY scribe ./scribe
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "scribe.server"]
