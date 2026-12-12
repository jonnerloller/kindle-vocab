FROM python:3.12-slim
WORKDIR /app
COPY app.py index.html ./
COPY static ./static
COPY data ./data
ENV PORT=3110 DB_PATH=/data/vocab.db
EXPOSE 3110
CMD ["python","app.py"]
