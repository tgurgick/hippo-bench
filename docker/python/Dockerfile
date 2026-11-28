# Base image for builds and grading. Containers from it run with no network.
#
# The wheelhouse is one fixed set for every task, so its contents say nothing about any
# task's reference implementation. The base is pinned by digest for reproducibility.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

COPY wheelhouse.txt /tmp/wheelhouse.txt
RUN pip download --no-cache-dir --dest /wheelhouse -r /tmp/wheelhouse.txt \
    && pip install --no-cache-dir --no-index --find-links /wheelhouse pytest \
    && rm /tmp/wheelhouse.txt

# pip inside the container can only ever see the wheelhouse.
RUN printf '[global]\nno-index = true\nfind-links = /wheelhouse\ndisable-pip-version-check = true\n' > /etc/pip.conf

WORKDIR /workspace
