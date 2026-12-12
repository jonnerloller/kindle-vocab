FROM python:3.12-slim
WORKDIR /app
COPY app.py index.html ./
COPY static ./static
COPY data ./data
ENV VOCAB_HOST=0.0.0.0 VOCAB_PORT=3110 VOCAB_DB_PATH=/data/vocab.db
EXPOSE 3110
CMD ["python","app.py"]
