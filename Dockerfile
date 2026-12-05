FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    LOG_LEVEL=INFO

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg fonts-dejavu-core libmagic1 libgl1 libglib2.0-0 \
        ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
    && deno --version

WORKDIR /app

COPY requirements.txt requirements-clipsai.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

# Uncomment to bake the full ClipsAI engine into the image (large).
# ARG INSTALL_CLIPSAI=false
# RUN if [ "$INSTALL_CLIPSAI" = "true" ]; then pip install -r requirements-clipsai.txt; fi

COPY . .
RUN pip install --no-deps -e .

VOLUME ["/app/data", "/app/work"]
ENTRYPOINT ["python", "-m", "autoclip"]
CMD ["run"]
