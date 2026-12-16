ARG NODE_IMAGE="node:24"
ARG NGINX_IMAGE="nginx:1.31.9"


FROM ${NODE_IMAGE} AS occhab-node-modules

WORKDIR /sources/GeoNature/contrib/gn_module_occhab/frontend

COPY ./contrib/gn_module_occhab/frontend/package.json .
COPY ./contrib/gn_module_occhab/frontend/package-lock.json .

RUN --mount=type=cache,target=/root/.npm \
  npm ci --omit=peer

FROM ${NODE_IMAGE} AS source-light

WORKDIR /build/

COPY ./frontend/package.json .
COPY ./frontend/package-lock.json .
RUN --mount=type=cache,target=/root/.npm \
  npm ci --omit=dev

COPY ./frontend/angular.json .
COPY ./frontend/tsconfig.json .
COPY ./frontend/external_modules external_modules
COPY ./frontend/src src


FROM source-light AS source

WORKDIR /build/external_modules/occtax
COPY ./contrib/occtax/frontend/ .

WORKDIR /build/external_modules/occhab
COPY ./contrib/gn_module_occhab/frontend/ .
COPY --from=occhab-node-modules /sources/GeoNature/contrib/gn_module_occhab/frontend/node_modules node_modules

WORKDIR /build/external_modules/validation
COPY ./contrib/gn_module_validation/frontend/ .


FROM source-light AS build-light

WORKDIR /build/
RUN npm run build


FROM source AS build

WORKDIR /build/
RUN npm run build


FROM nginx:1.31.10 AS prod-base

ENV NGINX_PORT=80
ENV NGINX_HOST=localhost

ENV GEONATURE_FRONTEND_PREFIX=/

ENV ASSETS_DIRECTORY=/usr/share/nginx/html/assets
COPY ./frontend/docker/19-compat-nginx-location.envsh /docker-entrypoint.d/
COPY ./frontend/docker/50-set-api-endpoint.sh /docker-entrypoint.d/

COPY ./frontend/docker/nginx.conf /etc/nginx/templates/default.conf.template

EXPOSE 80


FROM prod-base AS prod-light

COPY --from=build-light /build/dist /usr/share/nginx/html


FROM prod-base AS prod

COPY --from=build /build/dist /usr/share/nginx/html

FROM ${NODE_IMAGE} AS dev

# Sources are expected to be mounted at /sources (GeoNature in /sources/GeoNature,
# external modules in /sources/<module>), only node_modules are provided by the image.
WORKDIR /sources/GeoNature/frontend

COPY ./frontend/package.json .
COPY ./frontend/package-lock.json .

RUN --mount=type=cache,target=/root/.npm \
  CYPRESS_INSTALL_BINARY=0 npm ci

COPY ./frontend/tsconfig.json .
COPY ./frontend/angular.json .

COPY --from=occhab-node-modules /sources/GeoNature/contrib/gn_module_occhab/frontend/node_modules /sources/GeoNature/contrib/gn_module_occhab/frontend/node_modules

RUN mkdir external_modules \
  && ln -s /sources/GeoNature/contrib/occtax/frontend external_modules/occtax \
  && ln -s /sources/GeoNature/contrib/gn_module_occhab/frontend external_modules/occhab \
  && ln -s /sources/GeoNature/contrib/gn_module_validation/frontend external_modules/validation

# Retro-compatibility with the former /dist layout (mounts such as
# ./frontend/src:/dist/geonature/src, or derived images adding modules in /dist).
RUN mkdir /dist \
  && ln -s /sources/GeoNature/frontend /dist/geonature \
  && ln -s /sources/GeoNature/contrib/occtax/frontend /dist/occtax \
  && ln -s /sources/GeoNature/contrib/gn_module_occhab/frontend /dist/gn_module_occhab \
  && ln -s /sources/GeoNature/contrib/gn_module_validation/frontend /dist/gn_module_validation

# Anonymous volumes, populated from the image, so that node_modules and
# external_modules symlinks are not hidden when mounting the sources on /sources.
# Derived images may add symlinks in external_modules (requires BuildKit).
VOLUME [ \
  "/sources/GeoNature/frontend/node_modules", \
  "/sources/GeoNature/frontend/external_modules", \
  "/sources/GeoNature/contrib/gn_module_occhab/frontend/node_modules" \
]

ENV ASSETS_DIRECTORY=/sources/GeoNature/frontend/src/assets
RUN mkdir /docker-entrypoint.d/
COPY ./frontend/docker/19-compat-nginx-location.envsh /docker-entrypoint.d/
COPY ./frontend/docker/50-set-api-endpoint.sh /docker-entrypoint.d/
COPY ./frontend/docker/entrypoint-dev.sh /docker-entrypoint.sh

ENV GEONATURE_FRONTEND_PREFIX=/

ENTRYPOINT [ "/docker-entrypoint.sh" ]

CMD ["/bin/sh", "-c", "npm run start -- --host 0.0.0.0 --serve-path \"${GEONATURE_FRONTEND_PREFIX}\""]

EXPOSE 4200
