SHELL := /bin/bash

#############################################################################
# Environment variables
#############################################################################

-include geonature.local.env
-include config.mk

# defaultValues - if not defined in .env
PORT_USERSHUB ?= 5001
PORT_GN_FRONTEND ?= 4200
PORT_GN_BACKEND ?= 8000

PG_DB_NAME ?= geonature2db
PG_USER_NAME ?= gn_user
PG_USER_PASSWD ?= gn_passwd

GEONATURE_APP_NAME ?= 'DEV'

# Default venv path: config/settings.ini's venv_path, falling back to backend/venv.
# geonature.local.env (included above) or `make VENV_PATH=...` still take priority.
VENV_PATH ?= $(shell grep -E '^venv_path=' config/settings.ini 2>/dev/null | cut -d= -f2)
VENV_PATH := $(or $(VENV_PATH),backend/venv)
export VENV_PATH

WITH_SAMPLE_DATA ?= false

MODULE_DASHBOARD_TAG ?= 1.5.0
MODULE_EXPORT_TAG ?= 1.7.2
MODULE_MONITORING_TAG ?= 1.0.0

MODULE_MONITORING_DIRECTORY ?= ../gn_module_monitoring
MODULE_EXPORT_DIRECTORY ?= ../gn_module_export
MODULE_DASHBOARD_DIRECTORY ?= ../gn_module_dashboard

# CELERY
NB_CONCURRENT_WORKER_CELERY?=1

# DB
UPGRADE_DB_EXTRA?=false

GEONATURE_DEFAULT_CONFIG_FILE = config/geonature_config.toml.sample
GEONATURE_LOCAL_CONFIG_FILE = config/geonature_config.toml

GEONATURE_DEFAULT_SETTING_FILE = config/settings.ini.sample
GEONATURE_LOCAL_SETTING_FILE = config/settings.ini
GEONATURE_APP_SECRET_KEY ?= 'yoursecretkey'

SUPERGRANT_NOM_ROLE ?= "Grp_admin"
SUPERGRANT_ISGROUP ?= true

default: help

help:
	@echo "Available targets:"
	@echo "  init_config_toml       - Initialize GeoNature configuration"
	@echo "  init_settings_ini      - Initialize GeoNature settings (config/settings.ini)"
	@echo "  activate_drop_db       - Activate the drop_db options in settings.ini"
	@echo "  deactivate_drop_db     - Deactivate the drop_db options in settings.ini"
	@echo "  update_settings        - Update settings and config files"
	@echo "  install_nvm            - Install Node Version Manager (NVM)"
	@echo "  install_backend        - Install backend components"
	@echo "  install_frontend       - Install frontend components"
	@echo "  install_db             - Create and set up the database"
	@echo "  install_contrib        - Install core GeoNature modules (occtax, occhab, validation)"
	@echo "  install_extra          - Install extra GeoNature modules (monitoring, export, dashboard)"
	@echo "  install_modules        - Install core and extra GeoNature modules"
	@echo "  reset_install          - Reset installation (backend, database and modules)"
	@echo "  back                   - Start backend"
	@echo "  front                  - Start frontend"
	@echo "  celery                 - Start celery worker"
	@echo "  celery_debug           - Start celery worker with auto-restart on Python file changes"
	@echo "  db_status              - Show database status"
	@echo "  autoupgrade            - Upgrade the database"
	@echo "  completion             - Generate the GeoNature command completion file"
	@echo "  test_frontend          - Run frontend tests"
	@echo "  test_backend           - Run backend tests"
	@echo "  lint_frontend          - Lint frontend code"
	@echo "  lint_backend           - Lint backend code"
	@echo "  compile_requirements   - Compile requirements"
	@echo "  supergrant             - Apply a supergrant to a user by its nom_role. By default, applied to the group Grp_admin."
	@echo "                           Set SUPERGRANT_NOM_ROLE and SUPERGRANT_ISGROUP to override the role and whether it is a group."
	@echo "  setup-env              - Set up the dev environment (uv sync + editable modules)"
	@echo "  docker_db              - Start populated database with docker (use it for dev and test only!)"
	@echo "  docker                 - Build backend and frontend docker images"
	@echo "  docker-dev             - Build backend and frontend dev docker images"
	@echo "  docker-backend         - Build backend docker image"
	@echo "  docker-backend-dev     - Build backend dev docker image"
	@echo "  docker-frontend        - Build frontend docker image"
	@echo "  docker-frontend-nginx  - Build frontend nginx docker image"
	@echo "  docker-frontend-source - Build frontend source docker image"
	@echo "  docker-frontend-dev    - Build frontend dev docker image"
	@echo "  docker-list-images     - List the docker image names that will be built"

##############################
#### CONFIGURATION FILES ####
##############################

init_config_toml:
	cp -f $(GEONATURE_DEFAULT_CONFIG_FILE) $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i 's/SQLALCHEMY_DATABASE_URI = "postgresql:\/\/monuser:monpassachanger@localhost:5432\/mabase"/SQLALCHEMY_DATABASE_URI = "postgresql:\/\/$(PG_USER_NAME):$(PG_USER_PASSWD)@localhost:5432\/$(PG_DB_NAME)"/g' $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i "s/SECRET_KEY = 'super secret key'/SECRET_KEY = $(GEONATURE_APP_SECRET_KEY)/g" $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i "s/SECRET_KEY = $(GEONATURE_APP_SECRET_KEY)/SECRET_KEY = $(GEONATURE_APP_SECRET_KEY)\n\n\# Nom de l'application dans la page d'accueil\nappName = $(GEONATURE_APP_NAME)/g" $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i "s/URL_APPLICATION = 'http:\/\/url.com\/geonature'/URL_APPLICATION = 'http:\/\/localhost:$(PORT_GN_FRONTEND)'/g" $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i "s/API_ENDPOINT = 'http:\/\/url.com\/geonature\/api'/API_ENDPOINT = 'http:\/\/localhost:$(PORT_GN_BACKEND)'/g" $(GEONATURE_LOCAL_CONFIG_FILE)
	sed -i "s/API_TAXHUB = 'http:\/\/url.com\/taxhub\/api'/API_TAXHUB = 'http:\/\/localhost:$(PORT_TAXUB)\/api'/g" $(GEONATURE_LOCAL_CONFIG_FILE)

init_settings_ini:
	cp -f $(GEONATURE_DEFAULT_SETTING_FILE) $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/MODE=prod/MODE=dev/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/my_url=http:\/\/url.com\//my_url=http:\/\/localhost:$(PORT_GN_FRONTEND)\//g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/db_name=geonature2db/db_name=$(PG_DB_NAME)/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/user_pg=geonatadmin/user_pg=$(PG_USER_NAME)/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/user_pg_pass=monpassachanger/user_pg_pass=$(PG_USER_PASSWD)/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/install_default_dem=true/install_default_dem=false/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/add_sample_data=true/add_sample_data=$(WITH_SAMPLE_DATA)/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/install_module_validation=false/install_module_validation=true/g' $(GEONATURE_LOCAL_SETTING_FILE)
	sed -i 's/install_module_occhab=false/install_module_occhab=true/g' $(GEONATURE_LOCAL_SETTING_FILE)

deactivate_drop_db:
	sed -i 's/drop_apps_db=true/drop_apps_db=false/g' $(GEONATURE_LOCAL_SETTING_FILE)

activate_drop_db:
	sed -i 's/drop_apps_db=false/drop_apps_db=true/g' $(GEONATURE_LOCAL_SETTING_FILE)


update_settings: geonature_init_settings geonature_init_config

##############################
##### INSTALLATION ###########
##############################

install_nvm:
	cd install/ && ./00_install_nvm.sh

install_backend:
	cd install/ && ./01_install_backend.sh

install_frontend:
	cd install/ && ./05_install_frontend.sh

install_db:
	cd install/ && ./03_create_db.sh

install_contrib:
	source $(VENV_PATH)/bin/activate && geonature install-gn-module contrib/occtax --build false --upgrade-db=${UPGRADE_DB_EXTRA}
	if [ "${WITH_SAMPLE_DATA}" = true ]; then source $(VENV_PATH)/bin/activate && geonature db upgrade occtax-samples@head;fi
	source $(VENV_PATH)/bin/activate && geonature install-gn-module contrib/gn_module_occhab --build false --upgrade-db=${UPGRADE_DB_EXTRA}
	source $(VENV_PATH)/bin/activate && geonature install-gn-module contrib/gn_module_validation  --build false --upgrade-db=${UPGRADE_DB_EXTRA}

install_extra:
	cd ${MODULE_MONITORING_DIRECTORY} && git checkout ${MODULE_MONITORING_TAG}
	cd ${MODULE_EXPORT_DIRECTORY} && git checkout ${MODULE_EXPORT_TAG}
	cd ${MODULE_DASHBOARD_DIRECTORY} && git checkout ${MODULE_DASHBOARD_TAG}
	source $(VENV_PATH)/bin/activate && geonature install-gn-module "${MODULE_MONITORING_DIRECTORY}" --upgrade-db=${UPGRADE_DB_EXTRA}  --build=false
	source $(VENV_PATH)/bin/activate && geonature install-gn-module "${MODULE_EXPORT_DIRECTORY}" --upgrade-db=${UPGRADE_DB_EXTRA}  --build=false
	source $(VENV_PATH)/bin/activate && geonature install-gn-module "${MODULE_DASHBOARD_DIRECTORY}" --upgrade-db=${UPGRADE_DB_EXTRA}  --build=false

install_modules: install_contrib install_extra

reset_install: install_backend install_db install_modules

##############################
##### DEPLOYMENT #############
##############################

back:
	source $(VENV_PATH)/bin/activate && geonature dev-back --port ${PORT_GN_BACKEND}

front:
	. ${NVM_DIR}/nvm.sh; cd frontend; nvm use; npm run start -- --port ${PORT_GN_FRONTEND}

celery:
	source $(VENV_PATH)/bin/activate && celery -A geonature.celery_app:app worker -c ${NB_CONCURRENT_WORKER_CELERY}

celery_debug:
	source $(VENV_PATH)/bin/activate && watchmedo auto-restart --directory=../ --pattern='*.py' --recursive -- celery -A geonature.celery_app:app worker --loglevel=INFO

db_status:
	source $(VENV_PATH)/bin/activate && geonature db status

docker_db:
	docker run -d \
    --rm -p 5432:5432 \
    --name geonature-db \
    ghcr.io/pnx-si/geonature-db:latest

autoupgrade:
	source $(VENV_PATH)/bin/activate && geonature db autoupgrade

compile_requirements:
	uv lock
	source $(VENV_PATH)/bin/activate && cd backend && uv pip compile requirements.in -o requirements.txt

test_frontend:
	. ${NVM_DIR}/nvm.sh; cd frontend; nvm use && npm run cypress:run

test_backend:
	source $(VENV_PATH)/bin/activate && pytest

lint_frontend:
	. ${NVM_DIR}/nvm.sh; cd frontend; nvm use; npm run format

lint_backend:
	source $(VENV_PATH)/bin/activate && black .

supergrant:
	if [ "${SUPERGRANT_ISGROUP}" = true ]; then source $(VENV_PATH)/bin/activate && geonature permissions supergrant --group --nom ${SUPERGRANT_NOM_ROLE} --yes; fi
	if [ "${SUPERGRANT_ISGROUP}" = false ]; then source $(VENV_PATH)/bin/activate && geonature permissions supergrant --nom ${SUPERGRANT_NOM_ROLE} --yes; fi

completion:
	source $(VENV_PATH)/bin/activate && geonature generate-completion


##############################
##### DEVELOPMENT#############
##############################

setup-env:
	uv sync --extra tests --extra lint --extra dev
	uv pip install -e contrib/gn_module_occhab  -e contrib/gn_module_validation -e contrib/occtax
	uv pip install -e ${MODULE_MONITORING_DIRECTORY} -e ${MODULE_DASHBOARD_DIRECTORY} -e ${MODULE_EXPORT_DIRECTORY}


##############################
##### DOCKER #################
##############################

GEONATURE_IMAGE_PREFIX ?= geonature-
GEONATURE_PROD_IMAGE_PREFIX ?= $(GEONATURE_IMAGE_PREFIX)
GEONATURE_DEV_IMAGE_PREFIX ?= $(GEONATURE_IMAGE_PREFIX)
TAG ?= $(shell git describe --tags --always --dirty)
DEV_TAG ?= $(shell git describe --tags --always --dirty)-dev
ifeq ($(DEV_TAG),)
DEV_TAG := $(TAG)-dev
endif

GEONATURE_BACKEND_IMAGE ?= $(GEONATURE_PROD_IMAGE_PREFIX)backend:$(TAG)
GEONATURE_BACKEND_DEV_IMAGE ?= $(GEONATURE_DEV_IMAGE_PREFIX)backend:$(DEV_TAG)
GEONATURE_FRONTEND_IMAGE ?= $(GEONATURE_PROD_IMAGE_PREFIX)frontend:$(TAG)
GEONATURE_FRONTEND_NGINX_IMAGE ?= $(GEONATURE_FRONTEND_IMAGE)-nginx
GEONATURE_FRONTEND_SOURCE_IMAGE ?= $(GEONATURE_FRONTEND_IMAGE)-source
GEONATURE_FRONTEND_DEV_IMAGE ?= $(GEONATURE_PROD_IMAGE_PREFIX)frontend:${DEV_TAG}

docker-list-images:
	@printf "%25s: %s\n" "backend" "${GEONATURE_BACKEND_IMAGE}"
	@printf "%25s: %s\n" "backend-dev" "${GEONATURE_BACKEND_DEV_IMAGE}"
	@printf "%25s: %s\n" "frontend" "${GEONATURE_FRONTEND_IMAGE}"
	@printf "%25s: %s\n" "frontend-nginx" "${GEONATURE_FRONTEND_NGINX_IMAGE}"
	@printf "%25s: %s\n" "frontend-source" "${GEONATURE_FRONTEND_SOURCE_IMAGE}"
	@printf "%25s: %s\n" "frontend-dev" "${GEONATURE_FRONTEND_DEV_IMAGE}"

docker-backend:
	docker build -f backend/Dockerfile \
		-t ${GEONATURE_BACKEND_IMAGE} \
		--target=prod \
		.

docker-backend-dev:
	docker build -f backend/Dockerfile \
		-t ${GEONATURE_BACKEND_DEV_IMAGE} \
		--target=dev \
		.

docker-frontend:
	docker build -f frontend/Dockerfile \
		-t ${GEONATURE_FRONTEND_IMAGE} \
		--target=prod \
		.

docker-frontend-nginx:
	docker build -f frontend/Dockerfile \
		-t ${GEONATURE_FRONTEND_NGINX_IMAGE} \
		--target=prod-base \
		.

docker-frontend-source:
	docker build -f frontend/Dockerfile \
		-t ${GEONATURE_FRONTEND_SOURCE_IMAGE} \
		--target=source \
		.

docker-frontend-dev:
	docker build -f frontend/Dockerfile \
		-t ${GEONATURE_FRONTEND_DEV_IMAGE} \
		--target=dev \
		.

docker: docker-backend docker-frontend
docker-dev: docker-backend-dev docker-frontend-dev

# Add other targets in a Makefile.local file if you wish to extend the make file
-include Makefile.local
