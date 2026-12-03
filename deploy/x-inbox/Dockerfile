# The X inbox (server.py): standard library only, so the image is just Python.
FROM python:3.12-slim
RUN useradd --system --uid 10001 inbox && mkdir /data && chown inbox /data
WORKDIR /app
COPY server.py .
USER inbox
ENV PORT=8080 X_INBOX_DB=/data/inbox.db PYTHONUNBUFFERED=1
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"
CMD ["python", "server.py"]
