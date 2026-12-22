# syntax=docker/dockerfile:1
#
# TolerCAD headless image (linux/amd64): FreeCAD 1.1 + PrusaSlicer + TolerCAD,
# zero LLM, no GUI.
#
#   docker build -t tolercad .
#   docker run --rm tolercad                       # = tolercad doctor
#   docker run --rm tolercad doctor --strict --json
#   docker run --rm -v "$PWD/out:/out" --entrypoint python tolercad \
#     /opt/tolercad/examples/headless_python_pipeline.py --out-dir /out
#
# Sources (official upstream only):
#   * FreeCAD 1.1  - conda-forge `freecad` (FreeCAD's own Linux builds are made
#     from conda-forge), installed with micromamba from the mamba-org image.
#   * PrusaSlicer  - the Ubuntu archive package `prusa-slicer` (2.9.x on 26.04).
#     Prusa publishes no Linux AppImage for 2.9.x; its only official Linux
#     channel is Flathub, which does not run inside Docker.
#   * TolerCAD     - this checkout, `pip install .[headless]`.

ARG UBUNTU_VERSION=26.04
ARG MICROMAMBA_VERSION=2.0.5

FROM mambaorg/micromamba:${MICROMAMBA_VERSION} AS micromamba

FROM ubuntu:${UBUNTU_VERSION}

ARG FREECAD_VERSION=1.1.3
ARG PYTHON_VERSION=3.12

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    MAMBA_ROOT_PREFIX=/opt/micromamba \
    PATH=/opt/conda/bin:${PATH} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    QT_QPA_PLATFORM=offscreen

# PrusaSlicer CLI from the Ubuntu archive; its vendor profiles land in
# /usr/share/PrusaSlicer/profiles, where dana's slicer adapter looks. Its CLI
# needs no display (no Xvfb). libnss-wrapper: FreeCAD 1.1 segfaults at startup
# for a uid with no /etc/passwd entry (`docker run --user "$(id -u)"`); dana's
# FreeCADCmd launcher preloads nss_wrapper for exactly that case.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates prusa-slicer libnss-wrapper \
 && rm -rf /var/lib/apt/lists/* \
 && { prusa-slicer --help > /tmp/prusa-help.txt 2>&1 || true; } \
 && grep -m1 "PrusaSlicer-" /tmp/prusa-help.txt \
 && rm -f /tmp/prusa-help.txt \
 && test -f /usr/share/PrusaSlicer/profiles/PrusaResearch.ini

# FreeCAD 1.1 + the compiled scientific stack from conda-forge, in one env
# whose Python is the one TolerCAD runs on (freecadcmd shares it).
# micromamba is bind-mounted for this one step (the runtime never calls it).
# Trimmed in the same layer, so the bytes never ship: the package cache, and
# build-time-only trees no runtime code reads (C/C++ headers, static `.a`
# libraries, docs / man pages, CPython's own test suite). No shared library
# is touched, and the last line proves Part + TechDraw still import headless.
RUN --mount=type=bind,from=micromamba,source=/bin/micromamba,target=/usr/local/bin/micromamba \
    micromamba create -y -p /opt/conda --override-channels -c conda-forge \
      "python=${PYTHON_VERSION}" "freecad=${FREECAD_VERSION}" \
      pip numpy scipy shapely lxml pillow \
 && micromamba clean -a -y \
 && rm -rf "${MAMBA_ROOT_PREFIX}" \
 && rm -rf /opt/conda/include /opt/conda/share/doc /opt/conda/share/man \
           /opt/conda/share/info /opt/conda/share/gtk-doc /opt/conda/lib/python*/test \
 && find /opt/conda -name '*.a' -type f -delete \
 && freecadcmd --version \
 && freecadcmd -c "import Part, TechDraw; print('TOLERCAD_TECHDRAW_' + 'IMPORT_OK')" 2>&1 \
      | grep TOLERCAD_TECHDRAW_IMPORT_OK

# TolerCAD from this checkout. The build context is bind-mounted for this one
# step (never copied into a layer), so only the installed wheel ships.
RUN --mount=type=bind,target=/src,rw \
    python -m pip install --no-cache-dir "/src[headless]"
COPY examples/ /opt/tolercad/examples/

# Runtime: headless, real FreeCAD engine (explicit; native Linux also picks it
# whenever freecadcmd is found), runtime dirs under a writable /workspace and
# outputs in /out. Both are
# world-writable (sticky, like /tmp) so `docker run --user "$(id -u):$(id -g)"`
# works with a bind-mounted /out and a read-only input mount.
ENV DANA_HEADLESS=true \
    DANA_CAD_ENGINE=real \
    DANA_WORKSPACE=/workspace \
    HOME=/tmp
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin tolercad \
 && mkdir -p /workspace /out \
 && chmod 1777 /workspace /out
USER tolercad
WORKDIR /workspace
VOLUME ["/out"]

# Fail the build, not the first user, if FreeCAD, PrusaSlicer presets or
# profiles are broken. Runs against a throwaway workspace: folders it created
# under /workspace would belong to this uid and block any other `--user`.
RUN DANA_WORKSPACE=/tmp/tolercad-build-check tolercad doctor --strict \
 && rm -rf /tmp/tolercad-build-check \
 && test -z "$(ls -A /workspace)"

ENTRYPOINT ["tolercad"]
CMD ["doctor"]
