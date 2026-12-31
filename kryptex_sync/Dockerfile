FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 DISPLAY=:0 HOME=/data
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium chromium-driver python3 python3-selenium python3-aiohttp \
    xvfb x11vnc novnc websockify openbox nginx ca-certificates fonts-dejavu-core tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -u 1000 -m app
COPY . /opt/kryptex/
RUN chmod +x /opt/kryptex/run.sh
CMD ["/opt/kryptex/run.sh"]
