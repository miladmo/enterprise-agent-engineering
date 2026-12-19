FROM python:3.12-slim
WORKDIR /app
COPY src /app/src
COPY evals /app/evals
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).close()"]
CMD ["python", "-m", "jch.cli", "serve", "--host", "0.0.0.0", "--port", "8080", "--db", "/data/review.sqlite", "--suite", "/app/evals/onboarding_v1.json"]
