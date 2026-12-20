# Build llama.cpp (for AI summaries) once, for any x86-64 CPU with AVX2
# rather than for the build machine's CPU.
FROM python:3.12-slim AS llama
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake \
 && rm -rf /var/lib/apt/lists/*
RUN CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_OPENMP=ON -DLLAVA_BUILD=OFF" \
    pip wheel --no-cache-dir --no-deps -w /wheels llama-cpp-python==0.3.38

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PUID=99 \
    PGID=100 \
    HOME=/tmp \
    FORWARDED_ALLOW_IPS="127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg gosu tzdata ca-certificates libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
COPY --from=llama /wheels /tmp/wheels
RUN pip install --no-cache-dir /tmp/wheels/*.whl -r requirements.txt \
 && rm -rf /tmp/wheels

COPY app ./app
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8765
VOLUME /data

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)" || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765", "--proxy-headers"]
