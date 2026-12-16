# Web master: browser GUI for the dnp3py master. Build from the repository root:
#   docker build -f docker/web/Dockerfile -t dnp3py-web .
FROM python:3.14-slim

# The version comes from git tags (hatch-vcs), and the build context has no .git.
ARG VERSION=0.0.0+docker
ENV SETUPTOOLS_SCM_PRETEND_VERSION=${VERSION} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[web]" && rm -rf /build

RUN useradd --system --uid 10001 --home-dir /data --no-create-home dnp3 \
    && mkdir /data && chown dnp3 /data
USER dnp3
WORKDIR /data
ENV DNP3_WEB_DATA=/data
VOLUME /data
EXPOSE 8080

CMD ["python", "-m", "dnp3.web"]
