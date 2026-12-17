# Worker image: R + vol2birdR + MistNet (libtorch) + the Python loop. Built only in GitHub Actions.
FROM rocker/r-ver:4.6.1

RUN apt-get update && apt-get install -y --no-install-recommends \
        libhdf5-dev libgsl-dev libproj-dev python3 python3-venv python3-pip curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN Rscript -e 'install.packages("vol2birdR"); stopifnot(requireNamespace("vol2birdR"))'

ENV MISTNET_HOME=/opt/mistnet
RUN Rscript -e 'library(vol2birdR); install_mistnet(); install_mistnet_model(); stopifnot(mistnet_exists())'

COPY . /src/worker
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir /src/worker

ENV SCRATCH_DIR=/scratch \
    HEARTBEAT_PATH=/state/heartbeat \
    PYTHONUNBUFFERED=1
ENTRYPOINT ["/opt/venv/bin/worker"]
