# syntax=docker/dockerfile:1.2
ARG PYTHON_IMAGE=python:3.13-slim-trixie
ARG NODE_IMAGE=node:alpine

FROM ${PYTHON_IMAGE} AS build

ENV PIP_ROOT_USER_ACTION=ignore
RUN --mount=type=cache,target=/root/.cache \
  pip install uv build && \
  uv pip install --system --upgrade pip setuptools wheel

FROM build AS build-habref
WORKDIR /build/
COPY /backend/dependencies/Habref-api-module .
RUN python -m build --wheel

FROM build AS build-nomenclature
WORKDIR /build/
COPY /backend/dependencies/Nomenclature-api-module .
RUN python -m build --wheel

FROM build AS build-refgeo
WORKDIR /build/
COPY /backend/dependencies/RefGeo .
RUN python -m build --wheel

FROM build AS build-taxhub
WORKDIR /build/
COPY /backend/dependencies/TaxHub .
RUN python -m build --wheel

FROM build AS build-usershub
WORKDIR /build/
COPY /backend/dependencies/UsersHub .
RUN python -m build --wheel

FROM build AS build-usershub-module
WORKDIR /build/
COPY /backend/dependencies/UsersHub-authentification-module .
RUN python -m build --wheel

FROM build AS build-utils
WORKDIR /build/
COPY /backend/dependencies/Utils-Flask-SQLAlchemy .
RUN python -m build --wheel

FROM build AS build-utils-geo
WORKDIR /build/
COPY /backend/dependencies/Utils-Flask-SQLAlchemy-Geo .
RUN python -m build --wheel


FROM build AS build-geonature
WORKDIR /build/
COPY /backend ./backend
COPY /pyproject.toml .
COPY /MANIFEST.in .
COPY /VERSION .
COPY /LICENSE .
COPY /README.md .
RUN python -m build --wheel


FROM build AS build-occtax
WORKDIR /build/
COPY /contrib/occtax/backend ./backend
COPY /contrib/occtax/pyproject.toml .
COPY /contrib/occtax/requirements.in .
COPY /contrib/occtax/MANIFEST.in .
COPY /contrib/occtax/VERSION .
COPY /contrib/occtax/README.rst .
RUN python -m build --wheel


FROM build AS build-occhab
WORKDIR /build/
COPY /contrib/gn_module_occhab/backend ./backend
COPY /contrib/gn_module_occhab/pyproject.toml .
COPY /contrib/gn_module_occhab/requirements.in .
COPY /contrib/gn_module_occhab/MANIFEST.in .
COPY /contrib/gn_module_occhab/VERSION .
COPY /contrib/gn_module_occhab/README.rst .
RUN python -m build --wheel


FROM build AS build-validation
WORKDIR /build/
COPY /contrib/gn_module_validation/backend ./backend
COPY /contrib/gn_module_validation/pyproject.toml .
COPY /contrib/gn_module_validation/requirements.in .
COPY /contrib/gn_module_validation/MANIFEST.in .
COPY /contrib/gn_module_validation/VERSION .
COPY /contrib/gn_module_validation/README.rst .
RUN python -m build --wheel


FROM ${NODE_IMAGE} AS node

WORKDIR /dist/
COPY /backend/static/package*.json .
RUN --mount=type=cache,target=/root/.npm \
  npm ci --omit=dev


FROM ${PYTHON_IMAGE} AS base

RUN apt-get update && \
  apt-get install -y --no-install-recommends libpq5 libexpat1 libpq-dev gcc libc6-dev libgobject-2.0-0 libpango-1.0-0 libpangoft2-1.0-0 && \
  rm -rf /var/lib/apt/lists/*

ENV PIP_ROOT_USER_ACTION=ignore
RUN --mount=type=cache,target=/root/.cache \
  pip install uv && \
  uv pip install --system  --upgrade pip setuptools wheel

WORKDIR /dist
ENV GEONATURE_STATIC_FOLDER=/dist/static/
COPY /backend/static/ ./static/
COPY --from=node /dist/node_modules/ ./static/node_modules/
ENV GEONATURE_CUSTOM_STATIC_FOLDER=/dist/custom/
RUN mkdir custom
ENV GEONATURE_MEDIA_FOLDER=/dist/media/
RUN mkdir -p media/attachments

WORKDIR /dist/geonature

COPY --chmod=755 /install/03b_populate_db.sh /populate_db.sh
COPY --chmod=755 /install/assets/docker_entrypoint.sh /entrypoint.sh
COPY /install/assets/gunicorn.conf.py .

ENV GEONATURE_CONFIG_FILE=""

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]

CMD [ "gunicorn", "geonature:create_app()", \
  "--name=geonature", \
  "--workers=2", \
  "--threads=2", \
  "--access-logfile=-", \
  "--bind=0.0.0.0:8000" \
  ]


FROM base AS dev

# Ask uv sync to create the venv here
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
# Ask uv pip to use this venv
ENV VIRTUAL_ENV=/opt/venv
# Ask uv to trust VIRTUAL_ENV
ENV UV_SYSTEM_PYTHON=false
# Discover the python from the venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /sources/GeoNature

# rw required by --editable to write .egg-info stuffs
# Siblings resolve to their local backend/dependencies/* submodule checkout via
# [tool.uv.sources] in the root pyproject.toml (uv workspace).
RUN --mount=type=cache,target=/root/.cache \
  --mount=type=bind,source=.,target=/sources/GeoNature,rw \
  uv sync --extra tests --extra lint
RUN --mount=type=cache,target=/root/.cache \
  --mount=type=bind,source=.,target=/sources/GeoNature,rw \
  uv pip install \
  -e contrib/occtax \
  -e contrib/gn_module_occhab \
  -e contrib/gn_module_validation\
  watchfiles

CMD [ "geonature", "dev-back" ]


FROM base AS wheels-light

COPY --from=build-habref /build/dist/*.whl .
COPY --from=build-nomenclature /build/dist/*.whl .
COPY --from=build-refgeo /build/dist/*.whl .
COPY --from=build-usershub /build/dist/*.whl .
COPY --from=build-usershub-module /build/dist/*.whl .
COPY --from=build-taxhub /build/dist/*.whl .
COPY --from=build-utils /build/dist/*.whl .
COPY --from=build-utils-geo /build/dist/*.whl .
COPY --from=build-geonature /build/dist/*.whl .


FROM wheels-light AS wheels

COPY --from=build-occtax /build/dist/*.whl .
COPY --from=build-occhab /build/dist/*.whl .
COPY --from=build-validation /build/dist/*.whl .


FROM wheels-light AS prod-light

WORKDIR /dist/geonature
RUN --mount=type=cache,target=/root/.cache \
  uv pip install --system *.whl
RUN rm -f *.whl


FROM wheels AS prod

WORKDIR /dist/geonature
RUN --mount=type=cache,target=/root/.cache \
  uv pip install --system *.whl
RUN pip uninstall -y uv
RUN rm -f *.whl
