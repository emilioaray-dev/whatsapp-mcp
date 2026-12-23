# WhatsApp MCP server (streamable-http) + on-demand whisper-cli (0 MiB idle RAM).
# Runs non-root (uid 10001) with readOnlyRootFilesystem: true on Kubernetes (OptiPlex x86_64).
FROM debian:bookworm-slim AS whisper-build
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
RUN git clone --depth 1 --branch v1.7.4 https://github.com/ggml-org/whisper.cpp.git . \
 && cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DBUILD_SHARED_LIBS=OFF \
 && cmake --build build --target whisper-cli -j"$(nproc)" \
 && mkdir -p /models \
 && curl -fsSL -o /models/ggml-small-q5_1.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin

FROM python:3.12-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libgomp1 ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g 10001 wa && useradd -u 10001 -g 10001 -d /app -s /usr/sbin/nologin wa
WORKDIR /app
COPY --from=whisper-build /build/build/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=whisper-build /models/ggml-small-q5_1.bin /models/ggml-small-q5_1.bin
COPY pyproject.toml ./
RUN pip install --no-cache-dir "httpx>=0.28.1" "mcp[cli]>=1.8.0,<2" "requests>=2.32.3"
COPY main.py whatsapp.py audio.py service_client.py surreal_cache.py transcribe.py scheduled_messages.py ./
USER 10001:10001
ENV MCP_TRANSPORT=streamable-http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8765 \
    WHISPER_MODEL=/models/ggml-small-q5_1.bin \
    WHISPER_THREADS=2 \
    PYTHONUNBUFFERED=1
EXPOSE 8765
ENTRYPOINT ["python", "-u", "/app/main.py"]
