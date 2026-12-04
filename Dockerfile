FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install -e ".[kafka,mongo]"

COPY models ./models
COPY reports ./reports
COPY docs ./docs

# never run as root
RUN useradd --create-home --uid 10001 vitalwatch && chown -R vitalwatch /app
USER vitalwatch

EXPOSE 8000
ENTRYPOINT ["vitalwatch"]
CMD ["--help"]
