FROM python:3.11-slim

WORKDIR /app

RUN pip install --no-cache-dir pytest==8.3.4

COPY app/ /app/

ENV PYTHONPATH=/app
