# Build stage: generate the PWA icons so no binary assets live in git.
FROM python:3.12-slim AS icons
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pillow
WORKDIR /build
COPY tools/generate_icons.py ./tools/
RUN python tools/generate_icons.py static

FROM python:3.12-slim
WORKDIR /app
COPY app.py index.html ./
COPY static ./static
COPY --from=icons /build/static/*.png ./static/
COPY data ./data
ENV VOCAB_HOST=0.0.0.0 VOCAB_PORT=3110 VOCAB_DB_PATH=/data/vocab.db
EXPOSE 3110
CMD ["python","app.py"]
