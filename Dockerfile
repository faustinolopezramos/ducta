# syntax=docker/dockerfile:1

# The image of the package this repository builds:
#
#   docker build --target cli -t ducta:latest .   # `ducta`: engine + CLI
#
# The web app and its API (the server image) are built from the ducta-server repository.

# Base image for the Python stages. continuumio/miniconda3 stopped at 26.7; this is
# its successor. Debian 13 underneath: JDK 21 (Spark 3.5 and 4 both run on it).
ARG CONDA_IMAGE=anaconda/miniconda:26.9.4

# ==============================================================================
# Stage: pybuild — conda, a compiler and Poetry: what the stages below build with.
# build-essential is a safety net for arm64: a handful of transitive deps may still
# ship only as sdists for aarch64 and need a compiler. It never reaches an image.
# ==============================================================================
FROM ${CONDA_IMAGE} AS pybuild

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends build-essential && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# ==============================================================================
# Stage: wheels — build the wheel once, and the constraints from poetry.lock.
# Poetry lives in its own environment here, never in an image's.
# ==============================================================================
FROM pybuild AS wheels

RUN conda create -y -n build -c conda-forge --override-channels python=3.12 && conda clean -ya
ENV PATH=/opt/miniconda3/envs/build/bin:$PATH
RUN pip install "poetry>=1.8,<3.0" poetry-plugin-export

WORKDIR /build
COPY pyproject.toml poetry.lock README.md LICENSE ./
COPY src ./src

# Real (non-editable) wheels; the versions pinned in poetry.lock as constraints, so
# the images get exactly what was resolved — no ad-hoc resolution at deploy time.
# `poetry export -o` does not create the folder: make it first.
RUN mkdir -p /dist \
 && poetry export --extras "spark mlops" --without-hashes -o /dist/constraints.txt \
 && poetry build -f wheel -o /dist

# ==============================================================================
# Stage: env-cli — the image's Python environment, installed at the
# path the image runs it from (/opt/miniconda3/envs/ducta). pip writes that absolute
# path into every command it installs (`#!/opt/.../envs/ducta/bin/python`), so an
# environment must never be built under one path and copied to another.
# ==============================================================================
FROM pybuild AS env-cli

RUN conda create -y -n ducta -c conda-forge --override-channels python=3.12 && conda clean -ya
ENV PATH=/opt/miniconda3/envs/ducta/bin:$PATH
COPY --from=wheels /dist /dist
RUN pip install --no-cache-dir -c /dist/constraints.txt \
      "$(ls /dist/ducta-[0-9]*.whl)[spark,mlops]"

# ==============================================================================
# Stage: base — the JRE and a non-root user. No build
# tools, no dev dependencies, no source tree, no Node.
# ==============================================================================
FROM ${CONDA_IMAGE} AS base

# JAVA_HOME points at a stable, architecture-independent symlink created below.
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    JAVA_HOME=/opt/java \
    PATH=/opt/miniconda3/envs/ducta/bin:$PATH \
    PYTHONUNBUFFERED=1

# Install the headless JRE and expose it at a fixed path regardless of arch.
# The Debian package installs to /usr/lib/jvm/java-21-openjdk-<arch> (amd64 or
# arm64); we resolve that real directory from the `java` binary and symlink it
# to /opt/java (= JAVA_HOME). This is what lets PySpark start on both x86-64 and
# Apple-Silicon/arm64 hosts without editing the Dockerfile per platform.
RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends openjdk-21-jre-headless && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* && \
    ln -sfn "$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")" /opt/java && \
    "$JAVA_HOME/bin/java" -version

RUN useradd --create-home --uid 1000 --shell /bin/bash ducta
WORKDIR /ducta
RUN mkdir -p /ducta/data && chown -R ducta:ducta /ducta

# ==============================================================================
# Image: cli — `ducta` (engine + CLI). Mount a project and run it:
#   docker run --rm -v "$PWD:/ducta/project" -w /ducta/project ducta start -p <pipeline>
# ==============================================================================
FROM base AS cli

COPY --from=env-cli /opt/miniconda3/envs/ducta /opt/miniconda3/envs/ducta
USER ducta
EXPOSE 4040
ENTRYPOINT ["ducta"]
CMD ["--help"]

# ==============================================================================
# Stage: dev — a batteries-included contributor environment (miniconda).
#
# This is what a collaborator uses to work on Ducta WITHOUT installing Python,
# Java, Spark or anything else on their machine: every dependency is already in
# the conda env and the package is installed editable from the source tree.
#   docker build --target dev -t ducta-dev .
#   docker run --rm -it -v "$PWD:/workspace" ducta-dev pytest
# ==============================================================================
FROM ${CONDA_IMAGE} AS dev

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    JAVA_HOME=/opt/java \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# JRE (for the Spark paths) + a compiler (arm64 sdists) + git, resolved to a
# stable, architecture-independent JAVA_HOME just like the base stage.
RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends \
        build-essential openjdk-21-jre-headless git && \
    apt-get clean && rm -rf /var/lib/apt/lists/* && \
    ln -sfn "$(dirname "$(dirname "$(readlink -f "$(command -v java)")")")" /opt/java

# One conda env for the project; Poetry installs straight into it (no nested
# virtualenv) so `python`, `pytest` and `ducta` all resolve without activation.
RUN conda create -y -n ducta -c conda-forge --override-channels python=3.12 && conda clean -ya
ENV PATH=/opt/miniconda3/envs/ducta/bin:$PATH
RUN pip install --no-cache-dir "poetry>=1.8,<3.0" && poetry config virtualenvs.create false

WORKDIR /workspace
# Deps first (cached across code changes), then the engine installs editable.
# Tests come from the bind-mount (./tests), so they are not copied here (and
# .dockerignore keeps them out of the build context).
COPY pyproject.toml poetry.lock README.md LICENSE ./
COPY src ./src
RUN poetry install --with dev --extras "spark mlops"

EXPOSE 4040
CMD ["bash"]
