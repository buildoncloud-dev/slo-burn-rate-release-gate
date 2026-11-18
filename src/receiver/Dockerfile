FROM python:3.12.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY receiver.py .

RUN mkdir -p /data && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && chown -R 10001:10001 /data
USER 10001

EXPOSE 8081
CMD ["python", "receiver.py"]
