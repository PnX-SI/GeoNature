#!/usr/bin/env bash

# DESC: Usage help
# ARGS: None
# OUTS: None
function printScriptUsage() {
  cat << EOF
Usage: ./$(basename $BASH_SOURCE)[options]
     -h | --help: display this help
     -v | --verbose: display more infos
     -x | --debug: display debug script infos
     -d | --dev: use GeoNature in development mode.
EOF
  exit 0
}

# DESC: Parameter parser
# ARGS: $@ (optional): Arguments provided to the script
# OUTS: Variables indicating command-line parameters and options
function parseScriptOptions() {
  # Transform long options to short ones
  for arg in "${@}"; do
    shift
    case "${arg}" in
      "--help") set -- "${@}" "-h" ;;
      "--verbose") set -- "${@}" "-v" ;;
      "--debug") set -- "${@}" "-x" ;;
      "--dev") set -- "${@}" "-d" ;;
      "--"*) exitScript "ERROR : parameter '${arg}' invalid ! Use -h option to know more." 1 ;;
      *) set -- "${@}" "${arg}"
    esac
  done

  while getopts "hvxd" option; do
    case "${option}" in
      "h") printScriptUsage ;;
      "v") readonly VERBOSE=true ;;
      "x") readonly DEBUG=true; set -x ;;
      "d") readonly MODE="dev" ;;
      *) exitScript "ERROR : parameter invalid ! Use -h option to know more." 1 ;;
    esac
  done
}

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"
. "${SCRIPT_DIR}/utils"

parseScriptOptions "${@}"


cd "${BASE_DIR}"

url_application_prefix_path="${url_application_prefix_path:-geonature}"
url_application_prefix_path="${url_application_prefix_path#/}"
url_application_prefix_path="${url_application_prefix_path%/}"
my_url_no_trailing_slash="${my_url%/}"
if [ -n "${url_application_prefix_path}" ]; then
  URL_APPLICATION_VALUE="${my_url_no_trailing_slash}/${url_application_prefix_path}"
else
  URL_APPLICATION_VALUE="${my_url_no_trailing_slash}"
fi
API_ENDPOINT_VALUE="${URL_APPLICATION_VALUE}/api"

if [ -f config/geonature_config.toml ]; then
  echo "Utilisation du fichier de configuration GeoNature exisant"
else
  echo "Création du fichier de configuration GeoNature..."
  cp config/geonature_config.toml.sample config/geonature_config.toml
  echo "Préparation du fichier de configuration..."
  sed -i "s|^SQLALCHEMY_DATABASE_URI = .*$|SQLALCHEMY_DATABASE_URI = \"postgresql:\/\/$user_pg:$user_pg_pass@$db_host:$db_port\/$db_name?application_name=geonature\"|" config/geonature_config.toml
  sed -i "s|^URL_APPLICATION = .*$|URL_APPLICATION = '${URL_APPLICATION_VALUE}'|" config/geonature_config.toml
  sed -i "s|^API_ENDPOINT = .*$|API_ENDPOINT = '${API_ENDPOINT_VALUE}'|" config/geonature_config.toml
  sed -i "s|^SECRET_KEY = .*$|SECRET_KEY = '`openssl rand -hex 16`'|" config/geonature_config.toml
  sed -i "s|^DEFAULT_LANGUAGE = .*$|DEFAULT_LANGUAGE = '${default_language}'|" config/geonature_config.toml
  sed -i "s|^SECRET_KEY = .*$|SECRET_KEY = '`openssl rand -hex 32`'|" config/geonature_config.toml
fi

cd "${BASE_DIR}"/backend

# `pip install --user` puts uv in the user base bin dir (~/.local/bin on Debian), which
# Debian's ~/.profile only adds to PATH if it already existed at login: right after the
# first install (or in a non-login shell) `uv` is therefore not found. Add it explicitly.
USER_BIN_DIR="$(python3 -m site --user-base)/bin"
case ":${PATH}:" in
  *":${USER_BIN_DIR}:"*) ;;
  *) export PATH="${USER_BIN_DIR}:${PATH}" ;;
esac

if ! command -v uv >/dev/null 2>&1; then
  echo "Installation de uv..."
  # Debian 12+'s python3-pip refuses any install (even --user) against the system Python
  # (PEP 668) unless --break-system-packages is passed; Debian 11's older pip predates
  # PEP 668 and doesn't recognize that flag at all. Try without it first (Debian 11),
  # fall back to it on failure (Debian 12/13). --user already confines the install to the
  # current user's ~/.local, never touching system-managed dist-packages, so the flag is
  # safe here despite its scary name.
  pip install --user uv || pip install --user --break-system-packages uv
fi

# Chemin du venv géré automatiquement par uv (VENV_PATH est déjà exporté par `utils`,
# depuis settings.ini ou l'environnement).
export UV_PROJECT_ENVIRONMENT="${BASE_DIR}/${VENV_PATH}"

if [ ! -d "${UV_PROJECT_ENVIRONMENT}" ]; then
  echo "Création du virtual env…"
  # --seed installe pip/setuptools/wheel dans le venv (requis par `geonature install-gn-module`).
  uv venv --seed --python 3.13 "${UV_PROJECT_ENVIRONMENT}" || exit 1
fi

echo "Activation du virtual env..."
source "${UV_PROJECT_ENVIRONMENT}/bin/activate"

echo "Installation des dépendances Python..."
pip install --upgrade "pip>=19.3"  "wheel"  # https://www.python.org/dev/peps/pep-0440/#direct-references
if [[ "${MODE}" == "dev" || "${MODE}" == "ci" ]]; then
  echo "Installation des dépendances Python de l'environnement de DEV..."
  git submodule status | grep -E "^-" >/dev/null
  if [ $? -eq 0 ]; then
      echo "Des sous-modules non initialisés ont été trouvés."
      echo "Avez-vous lancé 'git submodule init && git submodule update' ?"
      exit 1
  fi
  # Uses the uv workspace (backend/dependencies/*) declared in the root pyproject.toml:
  # siblings are installed editable from their local submodule checkout. MODE=ci also
  # takes this path (unlike MODE=dev, everything else still runs as a prod install:
  # systemd services, frontend build) so a checkout whose submodule commits are ahead of
  # what's published on PyPI (backend/requirements.txt only ever reflects released
  # versions) can still be installed and exercised end-to-end.
  uv sync --project "${BASE_DIR}" --active --extra tests --extra lint || exit 1
else
  # Siblings resolved from PyPI per backend/requirements.txt, no workspace/local sources involved.
  # --no-sources: ignore the root pyproject.toml's `[tool.uv.sources]` (`workspace = true`),
  # whose members (backend/dependencies/*) are empty outside a dev checkout, making uv fail with
  # "references a workspace in `tool.uv.sources` ... but is not a workspace member".
  uv pip install --no-sources -e "${BASE_DIR}" -r requirements.txt || exit 1
fi

readonly BIN_VENV_DIR="${UV_PROJECT_ENVIRONMENT}/bin"
readonly ACTIVATE_FILE="${BIN_VENV_DIR}/activate"
readonly COMPLETION_FILE_NAME="geonature_completion"

# Le fichier d’autocomplétion est généré par 'geonature generate-completion' une fois la base
# de données créée et les modules installés (voir 04_install_gn_modules.sh).
echo "Modification du script 'activate' du virtual env pour sourcer le fichier d'autocomplétion de la commande GeoNature..."
if ! grep -q "${COMPLETION_FILE_NAME}" "${ACTIVATE_FILE}" ; then
  cp "${ACTIVATE_FILE}" "${ACTIVATE_FILE}.save-$(date +'%F')"
  cat >> "${ACTIVATE_FILE}" << EOF

# GeoNature command completion
if [[ -f "\${VIRTUAL_ENV}/bin/${COMPLETION_FILE_NAME}" ]]; then
  source "\${VIRTUAL_ENV}/bin/${COMPLETION_FILE_NAME}"
fi
EOF
fi

echo "Installation des paquets npm"
cd "${BASE_DIR}/frontend"
export NVM_DIR="$([ -z "${XDG_CONFIG_HOME-}" ] && printf %s "${HOME}/.nvm" || printf %s "${XDG_CONFIG_HOME}/nvm")"
[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
nvm use || exit 1
cd "${BASE_DIR}/backend/static"
npm ci || exit 1
