ARG BUILD_FROM=ghcr.io/home-assistant/base-python:3.14-alpine3.24
FROM ${BUILD_FROM}

WORKDIR /opt/highflow_vpp

COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY app/ /opt/highflow_vpp/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
