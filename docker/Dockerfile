FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends gnucobol ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/runner
COPY sample/interest_tax.cob /opt/runner/interest_tax.cob
# Compile the demo module at image-build time so the live demo never compiles it.
RUN cobc -x -free /opt/runner/interest_tax.cob -o /opt/runner/interest_tax

COPY docker/entrypoint.sh /opt/runner/entrypoint.sh
RUN chmod +x /opt/runner/entrypoint.sh

ENTRYPOINT ["/opt/runner/entrypoint.sh"]
