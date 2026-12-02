#!/bin/bash
# Point an installation at a finished build schema.
#
# Usage: promote-schema.sh SCHEMA [--ini PATH] [--restart]
#   SCHEMA     the schema a build produced, for example chem_20261201
#   --ini      database.ini of the installation. Defaults to the dev one next
#              to this repository; pass /home/alexb/database.ini for production.
#              The database named in that file stores the live schema. The
#              file itself is not rewritten.
#   --restart  restart the chemmaps gunicorn master afterwards. A restart is
#              not required: the next connection reads the new schema.
#
# The previous schema is left in the database untouched, so rolling back is
# this same script with the old schema name.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INI="${ROOT}/database.ini"
SCHEMA=""
RESTART=0
GUNICORN="/home/alexb/.conda/envs/django_run/bin/gunicorn"

while (( $# )); do
  case "$1" in
    --ini)
      [[ $# -ge 2 ]] || { echo "--ini needs a path" >&2; exit 2; }
      INI="$2"; shift 2 ;;
    --restart) RESTART=1; shift ;;
    -*) echo "Unknown argument: $1" >&2; exit 2 ;;
    *)
      [[ -z "$SCHEMA" ]] || { echo "Only one schema at a time." >&2; exit 2; }
      SCHEMA="$1"; shift ;;
  esac
done

if [[ -z "$SCHEMA" ]]; then
  echo "Usage: $0 SCHEMA [--ini PATH] [--restart]" >&2
  exit 2
fi
if [[ ! "$SCHEMA" =~ ^[a-z_][a-z0-9_]*$ ]]; then
  echo "Refusing schema name: ${SCHEMA}" >&2
  exit 2
fi
if [[ ! -f "$INI" ]]; then
  echo "No database.ini at ${INI}" >&2
  exit 1
fi

read_ini() {
  awk -F= -v key="$1" '$0 ~ "^"key"=" {gsub(/[ \t\r]/, "", $2); print $2; exit}' "$INI"
}

DB_NAME=$(read_ini '(database|dbname)')
DB_PORT=$(read_ini 'port')
DB_USER=$(read_ini 'user')
INI_SCHEMA=$(read_ini 'schema')
PSQL=(psql -U "${DB_USER:-postgres}" -p "${DB_PORT:-5432}" -d "$DB_NAME" -v ON_ERROR_STOP=1)

POINTED=$("${PSQL[@]}" -tAc "SELECT schema_name FROM public.chemmaps_active_schema" 2>/dev/null || true)
POINTED="${POINTED//[[:space:]]/}"
if [[ -n "$POINTED" && "$POINTED" == "$SCHEMA" ]]; then
  echo "${DB_NAME} already serves ${SCHEMA}."
  exit 0
fi
CURRENT="${POINTED:-${INI_SCHEMA:-public}}"

echo "Checking ${SCHEMA} in ${DB_NAME}"
if [[ "$("${PSQL[@]}" -tAc \
  "SELECT 1 FROM information_schema.schemata WHERE schema_name='${SCHEMA}'")" != "1" ]]; then
  echo "Schema ${SCHEMA} is not in ${DB_NAME}." >&2
  exit 1
fi

for view in mvwchemmap_mapdsstox mvwchemmap_mapdrugbank mvwchemmap_mappfas mvwchemmap_maptox21; do
  rows=$("${PSQL[@]}" -tAc "SELECT count(*) FROM ${SCHEMA}.${view}" 2>/dev/null || echo "missing")
  if [[ "$rows" == "missing" || "$rows" == "0" ]]; then
    echo "Refusing: ${SCHEMA}.${view} is empty or absent. Finish the build first." >&2
    exit 1
  fi
  echo "  ${view}: ${rows}"
done

STAMP=$(date +%d-%m-%Y-%H%M%S)

# The site places a visitor's chemical with the scaling and component files of
# the projection it is serving, so those move with the schema.
MAPS=(dsstox drugbank pfas tox21)
for map in "${MAPS[@]}"; do
  built="${ROOT}/static/chemmaps/map/${map}/${SCHEMA}"
  live="${ROOT}/static/chemmaps/map/${map}"
  [[ -d "$built" ]] || continue
  for name in 1D2Dscaling.csv 3Dscaling.csv CP1D2D.csv CP3D.csv; do
    [[ -f "${built}/${name}" ]] || continue
    if [[ -f "${live}/${name}" ]]; then
      cp -p "${live}/${name}" "${live}/${name%.csv}_${STAMP}.csv"
    fi
    cp -p "${built}/${name}" "${live}/${name}"
  done
  echo "Installed the ${map} projection from ${SCHEMA}"
done

"${PSQL[@]}" <<SQL
CREATE TABLE IF NOT EXISTS public.chemmaps_active_schema (
  singleton boolean PRIMARY KEY DEFAULT TRUE CHECK (singleton),
  schema_name text NOT NULL
);
INSERT INTO public.chemmaps_active_schema (singleton, schema_name)
VALUES (TRUE, '${SCHEMA}')
ON CONFLICT (singleton) DO UPDATE SET schema_name = EXCLUDED.schema_name;
SQL
echo "${DB_NAME}: schema ${CURRENT} -> ${SCHEMA}"

echo "Refreshing materialized views in ${SCHEMA}"
"${PSQL[@]}" -tAc \
  "SELECT schemaname || '.' || matviewname FROM pg_matviews WHERE schemaname='${SCHEMA}' ORDER BY 1" \
  | while read -r view; do
      [[ -z "$view" ]] && continue
      "${PSQL[@]}" -c "REFRESH MATERIALIZED VIEW ${view};"
    done
"${PSQL[@]}" -c "ANALYZE;"

if (( RESTART )); then
  echo "Restarting the chemmaps gunicorn master"
  pkill -f 'gunicor_config_chemmaps.py' || true
  sleep 2
  cd /home/alexb
  nohup "$GUNICORN" -c conf/gunicor_config_chemmaps.py django_server.wsgi \
    --env DJANGO_SETTINGS_MODULE=settings.production \
    >/home/alexb/gunicorn.log 2>&1 &
  echo "Gunicorn restarted on ${SCHEMA}."
else
  echo "The next connection to ${DB_NAME} serves ${SCHEMA}."
fi

echo "Rollback: $0 ${CURRENT} --ini ${INI}"
