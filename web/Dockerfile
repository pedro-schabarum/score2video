# One image for the API and the workers (`python -m app.worker`). Build from the repo root:
#   docker build -f web/Dockerfile -t score2video-web .
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY web ./web
RUN pip install --no-cache-dir . ./web

RUN useradd --create-home --uid 1000 s2v
USER s2v
WORKDIR /src/web
EXPOSE 8000
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
