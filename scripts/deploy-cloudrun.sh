#!/usr/bin/env bash
# Deploy Go Daily to Google Cloud Run (see docs/DEPLOY_CLOUD_RUN.md).
#
#   API        Cloud Run service   (apps/api, target runtime, port 8000)
#   Admin web  Cloud Run service   (apps/admin-web, port 3000)
#   Database   Cloud SQL, PostgreSQL 16, connected through its socket
#   Receipts   private Cloud Storage bucket, S3-compatible access (HMAC key)
#   Secrets    Secret Manager; generated here and never printed
#   Jobs       Cloud Run Jobs (migrations, seed, first admin, scheduled CLI)
#   Schedules  Cloud Scheduler runs the CLI jobs
#
# Usage: scripts/deploy-cloudrun.sh [-c config] <command>
#
#   setup            one time: APIs, registry, service accounts, database,
#                    bucket, secrets (existing resources are left as they are)
#   build            build and push both images, tagged with the git commit
#   deploy           migrate the database, then deploy the API and the web
#   bootstrap-admin  create the first SUPER_ADMIN (asks for phone, name, password)
#   seed             insert reference data (safe to repeat)
#   schedule         create or update the scheduled CLI jobs
#   status           show the deployed addresses
#   all              setup, build, deploy, seed and schedule
#   github-setup     one time, after setup: let GitHub Actions deploy on each
#                    green CI run of main, with no Google key stored in GitHub
#
# Configuration: deploy/cloudrun.config (copy deploy/cloudrun.config.example).
# DRY_RUN=1 prints every gcloud and docker command without running it.
#
# Requires: gcloud (logged in with rights on the project), docker with BuildKit
# (or BUILDER=cloudbuild), git, openssl. Secrets go to Secret Manager through
# stdin; they never appear on a command line or in this script's output,
# except the database password, which `gcloud sql users create` only takes as
# an argument (on your machine, briefly, as an argument of that one command).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="$ROOT/deploy/cloudrun.config"
if [[ "${1:-}" == "-c" ]]; then
  CONFIG="$2"
  shift 2
fi
COMMAND="${1:-}"
DRY_RUN="${DRY_RUN:-0}"

# --- Configuration --------------------------------------------------------------------

if [[ -f "$CONFIG" ]]; then
  # Strip carriage returns: a config saved on Windows or pasted into GitHub's
  # variable editor has CRLF line endings, which would end every value in \r.
  # shellcheck source=/dev/null
  source <(tr -d '\r' <"$CONFIG")
elif [[ "$COMMAND" != "" && "$COMMAND" != "help" ]]; then
  echo "Missing $CONFIG: copy deploy/cloudrun.config.example and fill it in." >&2
  exit 2
fi

: "${PROJECT:=}"
: "${REGION:=europe-west1}"
: "${PREFIX:=godaily}"
: "${APP_ENV:=staging}"
: "${SQL_TIER:=db-custom-1-3840}"
# Newer projects default PostgreSQL 16 to the Enterprise Plus edition, which
# rejects db-custom-* tiers; ask for the standard edition explicitly.
: "${SQL_EDITION:=enterprise}"
: "${SQL_INSTANCE:=${PREFIX}-db}"
: "${DB_NAME:=godaily}"
: "${DB_USER:=godaily}"
: "${BUCKET:=${PROJECT}-${PREFIX}-files}"
: "${API_SERVICE:=${PREFIX}-api}"
: "${WEB_SERVICE:=${PREFIX}-web}"
: "${API_MIN_INSTANCES:=1}"
: "${API_MAX_INSTANCES:=1}"
: "${WEB_MIN_INSTANCES:=0}"
: "${WEB_MAX_INSTANCES:=3}"
: "${WEB_URL_OVERRIDE:=}"
: "${API_EXTRA_ENV_FILE:=}"
: "${WEB_EXTRA_ENV_FILE:=}"
: "${MAP_TILE_URL:=}"
: "${MAP_TILE_ATTRIBUTION:=}"
: "${BUILDER:=docker}"
: "${SCHEDULER_TIMEZONE:=Etc/UTC}"
: "${GITHUB_REPO:=}"

REGISTRY="$REGION-docker.pkg.dev/$PROJECT/$PREFIX"
RUN_SA="${PREFIX}-run@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER_SA="${PREFIX}-scheduler@${PROJECT}.iam.gserviceaccount.com"
SQL_CONNECTION="$PROJECT:$REGION:$SQL_INSTANCE"

# Secret Manager names (prefixed) -> environment variable they fill.
SECRET_DATABASE_URL="${PREFIX}-database-url"
SECRET_ENCRYPTION_KEY="${PREFIX}-data-encryption-key"
SECRET_METRICS_TOKEN="${PREFIX}-metrics-token"
SECRET_S3_KEY_ID="${PREFIX}-storage-s3-access-key-id"
SECRET_S3_SECRET="${PREFIX}-storage-s3-secret-access-key"
SECRET_BOOTSTRAP="${PREFIX}-bootstrap-admin-password"

# Scheduled CLI jobs: name|cron (UTC)|CLI command. Same cadence as DEPLOYMENT.md §9.
SCHEDULED_JOBS=(
  "detect-exceptions|5 * * * *|detect-exceptions"
  "generate-notifications|15 * * * *|generate-notifications"
  "prune-gps|30 1 * * *|prune-gps"
  "prune-idempotency|40 1 * * *|prune-idempotency"
)

# --- Helpers --------------------------------------------------------------------------

log() { printf '\n== %s\n' "$*" >&2; }

# Runs a command, or prints it when DRY_RUN=1.
run() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '+ %s\n' "$*" >&2
  else
    "$@"
  fi
}

# True when the probe command succeeds. In a dry run nothing exists yet, so
# every create step is shown.
exists() {
  [[ "$DRY_RUN" == "1" ]] && return 1
  "$@" >/dev/null 2>&1
}

require_settings() {
  [[ -n "$PROJECT" ]] || { echo "Set PROJECT in $CONFIG" >&2; exit 2; }
  [[ "$APP_ENV" == "staging" || "$APP_ENV" == "production" ]] ||
    { echo "APP_ENV must be staging or production" >&2; exit 2; }
}

require_config() {
  require_settings
  load_project_number
}

require_tools() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool" >&2; exit 2; }
  done
}

# Creates the secret from stdin, unless it already exists (never overwritten:
# replacing the encryption key would make stored national IDs unreadable).
put_secret_once() {
  local name="$1"
  if exists gcloud secrets describe "$name" --project="$PROJECT"; then
    echo "secret $name: kept" >&2
    cat >/dev/null
    return
  fi
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '+ gcloud secrets create %s --data-file=- (value from stdin, not shown)\n' "$name" >&2
    cat >/dev/null
    return
  fi
  gcloud secrets create "$name" --project="$PROJECT" --replication-policy=automatic \
    --data-file=- >/dev/null
  echo "secret $name: created" >&2
}

random_token() { openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-40; }

# Fernet key: urlsafe base64 of 32 random bytes.
fernet_key() { openssl rand 32 | base64 | tr '+/' '-_' | tr -d '\n'; }

# Looked up once, in the main shell, so a failure stops the script. Inside
# "$(...)" a failed lookup would only produce a broken URL (e.g. in CORS_ORIGINS).
PROJECT_NUMBER=""
load_project_number() {
  [[ -n "$PROJECT_NUMBER" ]] && return 0
  if [[ "$DRY_RUN" == "1" ]]; then
    PROJECT_NUMBER="PROJECT_NUMBER"
    return 0
  fi
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')" || true
  [[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] || {
    echo "Could not read the project number of $PROJECT. Run '$0 setup' (it enables the" \
      "Cloud Resource Manager API) and check the account can view the project." >&2
    exit 2
  }
}

project_number() {
  [[ -n "$PROJECT_NUMBER" ]] || { echo "Project number not loaded." >&2; exit 2; }
  echo "$PROJECT_NUMBER"
}

# Cloud Run addresses are predictable, so the API can be told the web origin
# (CORS_ORIGINS) before the web service exists.
web_url() {
  if [[ -n "$WEB_URL_OVERRIDE" ]]; then
    echo "$WEB_URL_OVERRIDE"
  else
    echo "https://${WEB_SERVICE}-$(project_number).${REGION}.run.app"
  fi
}

api_url() {
  echo "https://${API_SERVICE}-$(project_number).${REGION}.run.app"
}

image_tag() {
  local sha
  sha="$(git -C "$ROOT" rev-parse --short=12 HEAD)" || { echo "Not a git checkout." >&2; exit 2; }
  if [[ -n "$(git -C "$ROOT" status --porcelain)" && "${ALLOW_DIRTY:-0}" != "1" ]]; then
    echo "Uncommitted changes: commit first (or ALLOW_DIRTY=1 for a test build)." >&2
    exit 2
  fi
  echo "$sha"
}

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# YAML env file: values may contain commas (e.g. TWOFA_REQUIRED_ROLES), which
# --set-env-vars cannot carry. Extra settings come from the optional file.
env_file() {
  local out="$1" extra="$2"
  shift 2
  : >"$out"
  local pair key value
  for pair in "$@"; do
    key="${pair%%=*}"
    value="${pair#*=}"
    printf '%s: "%s"\n' "$key" "${value//\"/\\\"}" >>"$out"
  done
  if [[ -n "$extra" ]]; then
    [[ -f "$extra" ]] || { echo "Missing $extra" >&2; exit 2; }
    cat "$extra" >>"$out"
  fi
}

api_env_file() {
  env_file "$TMP_DIR/api-env.yaml" "$API_EXTRA_ENV_FILE" \
    "APP_ENV=$APP_ENV" \
    "APP_TIMEZONE=Africa/Cairo" \
    "LOG_JSON=true" \
    "FORWARDED_ALLOW_IPS=*" \
    "CORS_ORIGINS=$(web_url)" \
    "STORAGE_BACKEND=s3" \
    "STORAGE_S3_BUCKET=$BUCKET" \
    "STORAGE_S3_ENDPOINT_URL=https://storage.googleapis.com" \
    "STORAGE_S3_REGION=auto"
  echo "$TMP_DIR/api-env.yaml"
}

API_SECRETS="DATABASE_URL=${SECRET_DATABASE_URL}:latest,DATA_ENCRYPTION_KEY=${SECRET_ENCRYPTION_KEY}:latest,METRICS_TOKEN=${SECRET_METRICS_TOKEN}:latest,STORAGE_S3_ACCESS_KEY_ID=${SECRET_S3_KEY_ID}:latest,STORAGE_S3_SECRET_ACCESS_KEY=${SECRET_S3_SECRET}:latest"

current_image() {
  local tag="${IMAGE_TAG:-}"
  if [[ -z "$tag" ]]; then
    tag="$(image_tag)" || exit 2
  fi
  [[ -n "$tag" ]] || { echo "No image tag (git commit) found." >&2; exit 2; }
  echo "$REGISTRY/$1:$tag"
}

# Creates the Cloud Run job, or updates it to the current image and settings.
upsert_job() {
  local name="$1" image="$2" envfile="$3" secrets="$4"
  shift 4
  local verb=create
  exists gcloud run jobs describe "$name" --region="$REGION" --project="$PROJECT" && verb=update
  run gcloud run jobs "$verb" "$name" --project="$PROJECT" --region="$REGION" \
    --image="$image" --service-account="$RUN_SA" \
    --set-cloudsql-instances="$SQL_CONNECTION" \
    --env-vars-file="$envfile" --set-secrets="$secrets" \
    --max-retries=0 --task-timeout=1800s "$@"
}

# --- Commands -------------------------------------------------------------------------

cmd_setup() {
  require_settings
  require_tools gcloud openssl
  log "APIs"
  run gcloud services enable --project="$PROJECT" run.googleapis.com sqladmin.googleapis.com \
    artifactregistry.googleapis.com secretmanager.googleapis.com cloudscheduler.googleapis.com \
    cloudbuild.googleapis.com iam.googleapis.com cloudresourcemanager.googleapis.com
  load_project_number

  log "Container registry"
  exists gcloud artifacts repositories describe "$PREFIX" --location="$REGION" --project="$PROJECT" ||
    run gcloud artifacts repositories create "$PREFIX" --project="$PROJECT" \
      --repository-format=docker --location="$REGION"

  log "Service accounts"
  local sa
  for sa in run scheduler; do
    exists gcloud iam service-accounts describe "${PREFIX}-${sa}@${PROJECT}.iam.gserviceaccount.com" \
      --project="$PROJECT" ||
      run gcloud iam service-accounts create "${PREFIX}-${sa}" --project="$PROJECT" \
        --display-name="Go Daily ${sa}"
  done
  local role
  for role in roles/cloudsql.client roles/secretmanager.secretAccessor; do
    run gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$RUN_SA" \
      --role="$role" --condition=None >/dev/null
  done
  run gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$SCHEDULER_SA" \
    --role=roles/run.invoker --condition=None >/dev/null

  log "Database (Cloud SQL, PostgreSQL 16; the first creation takes several minutes)"
  exists gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT" ||
    run gcloud sql instances create "$SQL_INSTANCE" --project="$PROJECT" --region="$REGION" \
      --database-version=POSTGRES_16 --edition="$SQL_EDITION" --tier="$SQL_TIER" \
      --backup-start-time=01:00 \
      --enable-point-in-time-recovery --retained-backups-count=14
  exists gcloud sql databases describe "$DB_NAME" --instance="$SQL_INSTANCE" --project="$PROJECT" ||
    run gcloud sql databases create "$DB_NAME" --instance="$SQL_INSTANCE" --project="$PROJECT"
  if exists gcloud secrets describe "$SECRET_DATABASE_URL" --project="$PROJECT"; then
    echo "secret $SECRET_DATABASE_URL: kept (database user unchanged)" >&2
  else
    local db_password
    db_password="$(random_token)"
    if [[ "$DRY_RUN" == "1" ]]; then
      printf '+ gcloud sql users create %s --instance=%s --password=<generated>\n' \
        "$DB_USER" "$SQL_INSTANCE" >&2
    else
      gcloud sql users create "$DB_USER" --instance="$SQL_INSTANCE" --project="$PROJECT" \
        --password="$db_password" >/dev/null
    fi
    printf 'postgresql+psycopg://%s:%s@/%s?host=/cloudsql/%s' \
      "$DB_USER" "$db_password" "$DB_NAME" "$SQL_CONNECTION" | put_secret_once "$SECRET_DATABASE_URL"
  fi

  log "Receipt storage (private bucket, versioned)"
  exists gcloud storage buckets describe "gs://$BUCKET" --project="$PROJECT" ||
    run gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT" --location="$REGION" \
      --uniform-bucket-level-access --public-access-prevention
  run gcloud storage buckets update "gs://$BUCKET" --project="$PROJECT" --versioning
  run gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member="serviceAccount:$RUN_SA" --role=roles/storage.objectAdmin >/dev/null
  if exists gcloud secrets describe "$SECRET_S3_KEY_ID" --project="$PROJECT"; then
    echo "secret $SECRET_S3_KEY_ID: kept (HMAC key unchanged)" >&2
  elif [[ "$DRY_RUN" == "1" ]]; then
    printf '+ gcloud storage hmac create %s (key stored in Secret Manager, not shown)\n' "$RUN_SA" >&2
  else
    local key_id key_secret
    read -r key_secret key_id < <(gcloud storage hmac create "$RUN_SA" --project="$PROJECT" \
      --format='value(secret,metadata.accessId)')
    printf '%s' "$key_id" | put_secret_once "$SECRET_S3_KEY_ID"
    printf '%s' "$key_secret" | put_secret_once "$SECRET_S3_SECRET"
  fi

  log "Application secrets"
  fernet_key | put_secret_once "$SECRET_ENCRYPTION_KEY"
  random_token | put_secret_once "$SECRET_METRICS_TOKEN"
  cat >&2 <<EOF

Back up the data encryption key now, outside Google Cloud (password manager):
  gcloud secrets versions access latest --secret=$SECRET_ENCRYPTION_KEY --project=$PROJECT
Without it, stored national IDs cannot be read (docs/DISASTER_RECOVERY.md).
EOF
}

cmd_build() {
  require_config
  local tag api web
  tag="$(image_tag)"
  api="$REGISTRY/api:$tag"
  web="$REGISTRY/web:$tag"
  log "Images $tag"
  if [[ "$BUILDER" == "cloudbuild" ]]; then
    require_tools gcloud
    cat >"$TMP_DIR/cloudbuild.yaml" <<EOF
steps:
  - name: gcr.io/cloud-builders/docker
    env: ["DOCKER_BUILDKIT=1"]
    args: ["build", "--target", "runtime", "-t", "$api", "apps/api"]
  - name: gcr.io/cloud-builders/docker
    env: ["DOCKER_BUILDKIT=1"]
    args: ["build", "-f", "apps/admin-web/Dockerfile", "-t", "$web", "."]
images: ["$api", "$web"]
EOF
    run gcloud builds submit "$ROOT" --project="$PROJECT" --region="$REGION" \
      --config="$TMP_DIR/cloudbuild.yaml"
  else
    require_tools docker gcloud
    run gcloud auth configure-docker "$REGION-docker.pkg.dev" --quiet
    DOCKER_BUILDKIT=1 run docker build --target runtime -t "$api" "$ROOT/apps/api"
    DOCKER_BUILDKIT=1 run docker build -f "$ROOT/apps/admin-web/Dockerfile" -t "$web" "$ROOT"
    run docker push "$api"
    run docker push "$web"
  fi
  echo "$tag" >"$TMP_DIR/tag"
}

cmd_migrate() {
  require_config
  local image envfile
  image="$(current_image api)"
  envfile="$(api_env_file)"
  log "Database migrations ($image)"
  upsert_job "${PREFIX}-migrate" "$image" "$envfile" "$API_SECRETS" \
    --command=alembic --args=upgrade,head
  run gcloud run jobs execute "${PREFIX}-migrate" --project="$PROJECT" --region="$REGION" --wait
}

cmd_deploy() {
  require_config
  require_tools gcloud
  cmd_migrate
  local api_image web_image envfile url
  api_image="$(current_image api)"
  web_image="$(current_image web)"
  envfile="$(api_env_file)"

  log "API service"
  run gcloud run deploy "$API_SERVICE" --project="$PROJECT" --region="$REGION" \
    --image="$api_image" --port=8000 --service-account="$RUN_SA" \
    --set-cloudsql-instances="$SQL_CONNECTION" \
    --env-vars-file="$envfile" --set-secrets="$API_SECRETS" \
    --min-instances="$API_MIN_INSTANCES" --max-instances="$API_MAX_INSTANCES" \
    --memory=512Mi --cpu=1 --timeout=300 --allow-unauthenticated

  log "Admin web service"
  url="$(api_url)"
  local web_vars=("API_INTERNAL_URL=$url" "SESSION_COOKIE_SECURE=true")
  [[ -n "$MAP_TILE_URL" ]] && web_vars+=("MAP_TILE_URL=$MAP_TILE_URL")
  [[ -n "$MAP_TILE_ATTRIBUTION" ]] && web_vars+=("MAP_TILE_ATTRIBUTION=$MAP_TILE_ATTRIBUTION")
  env_file "$TMP_DIR/web-env.yaml" "$WEB_EXTRA_ENV_FILE" "${web_vars[@]}"
  run gcloud run deploy "$WEB_SERVICE" --project="$PROJECT" --region="$REGION" \
    --image="$web_image" --port=3000 --service-account="$RUN_SA" \
    --env-vars-file="$TMP_DIR/web-env.yaml" \
    --min-instances="$WEB_MIN_INSTANCES" --max-instances="$WEB_MAX_INSTANCES" \
    --memory=512Mi --cpu=1 --allow-unauthenticated
  cmd_status
}

cmd_seed() {
  require_config
  local image envfile
  image="$(current_image api)"
  envfile="$(api_env_file)"
  log "Reference data"
  upsert_job "${PREFIX}-seed" "$image" "$envfile" "$API_SECRETS" \
    --command=python --args=-m,app.cli,seed
  run gcloud run jobs execute "${PREFIX}-seed" --project="$PROJECT" --region="$REGION" --wait
}

cmd_bootstrap_admin() {
  require_config
  local phone name password confirm image envfile
  read -r -p "Admin phone (01xxxxxxxxx): " phone
  read -r -p "Admin name: " name
  read -r -s -p "Password (12+ characters): " password && echo >&2
  read -r -s -p "Password again: " confirm && echo >&2
  [[ "$password" == "$confirm" ]] || { echo "Passwords differ." >&2; exit 2; }
  [[ ${#password} -ge 12 ]] || { echo "Use at least 12 characters." >&2; exit 2; }
  image="$(current_image api)"
  envfile="$(api_env_file)"
  printf 'BOOTSTRAP_ADMIN_PHONE: "%s"\nBOOTSTRAP_ADMIN_NAME: "%s"\n' \
    "${phone//\"/\\\"}" "${name//\"/\\\"}" >>"$envfile"
  log "First SUPER_ADMIN"
  # A password left by an interrupted earlier run is replaced, never reused.
  exists gcloud secrets describe "$SECRET_BOOTSTRAP" --project="$PROJECT" &&
    run gcloud secrets delete "$SECRET_BOOTSTRAP" --project="$PROJECT" --quiet
  printf '%s' "$password" | put_secret_once "$SECRET_BOOTSTRAP"
  upsert_job "${PREFIX}-bootstrap-admin" "$image" "$envfile" \
    "$API_SECRETS,BOOTSTRAP_ADMIN_PASSWORD=${SECRET_BOOTSTRAP}:latest" \
    --command=python --args=-m,app.cli,bootstrap-admin
  local status=0
  run gcloud run jobs execute "${PREFIX}-bootstrap-admin" --project="$PROJECT" --region="$REGION" \
    --wait || status=$?
  # The password must not stay anywhere once the account exists (U41).
  run gcloud run jobs delete "${PREFIX}-bootstrap-admin" --project="$PROJECT" --region="$REGION" --quiet
  run gcloud secrets delete "$SECRET_BOOTSTRAP" --project="$PROJECT" --quiet
  return "$status"
}

cmd_schedule() {
  require_config
  require_tools gcloud
  local image envfile entry name cron cli job
  image="$(current_image api)"
  envfile="$(api_env_file)"
  for entry in "${SCHEDULED_JOBS[@]}"; do
    IFS='|' read -r name cron cli <<<"$entry"
    job="${PREFIX}-${name}"
    log "Scheduled job $job ($cron UTC)"
    upsert_job "$job" "$image" "$envfile" "$API_SECRETS" --command=python --args="-m,app.cli,$cli"
    local verb=create
    exists gcloud scheduler jobs describe "$job" --location="$REGION" --project="$PROJECT" &&
      verb=update
    run gcloud scheduler jobs "$verb" http "$job" --project="$PROJECT" --location="$REGION" \
      --schedule="$cron" --time-zone="$SCHEDULER_TIMEZONE" --http-method=POST \
      --uri="https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/$job:run" \
      --oauth-service-account-email="$SCHEDULER_SA"
  done
}

# Keyless deploys from GitHub Actions (.github/workflows/deploy-cloudrun.yml):
# GitHub's OIDC token is accepted only for GITHUB_REPO's main branch and may
# act only as the deployer account, which can deploy but not read secrets.
cmd_github_setup() {
  require_config
  require_tools gcloud
  [[ "$GITHUB_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] ||
    { echo "Set GITHUB_REPO=owner/repo in $CONFIG" >&2; exit 2; }
  local number pool provider deployer
  number="$(project_number)"
  pool="${PREFIX}-github"
  provider="projects/$number/locations/global/workloadIdentityPools/$pool/providers/github"
  deployer="${PREFIX}-deployer@${PROJECT}.iam.gserviceaccount.com"

  log "Workload identity pool for $GITHUB_REPO (main branch only)"
  exists gcloud iam workload-identity-pools describe "$pool" --location=global --project="$PROJECT" ||
    run gcloud iam workload-identity-pools create "$pool" --project="$PROJECT" --location=global \
      --display-name="GitHub Actions"
  exists gcloud iam workload-identity-pools providers describe github --location=global \
    --workload-identity-pool="$pool" --project="$PROJECT" ||
    run gcloud iam workload-identity-pools providers create-oidc github --project="$PROJECT" \
      --location=global --workload-identity-pool="$pool" \
      --issuer-uri=https://token.actions.githubusercontent.com \
      --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
      --attribute-condition="assertion.repository=='$GITHUB_REPO' && assertion.ref=='refs/heads/main'"

  log "Deployer service account"
  exists gcloud iam service-accounts describe "$deployer" --project="$PROJECT" ||
    run gcloud iam service-accounts create "${PREFIX}-deployer" --project="$PROJECT" \
      --display-name="Go Daily deployer (GitHub Actions)"
  local role
  # Deploy services and jobs, push images, manage schedules, read the project
  # number. No secret access: the services read the secrets, not the deployer.
  for role in roles/run.admin roles/artifactregistry.writer roles/cloudscheduler.admin roles/browser; do
    run gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$deployer" \
      --role="$role" --condition=None >/dev/null
  done
  # It deploys services and jobs that run as these two accounts.
  local sa
  for sa in "$RUN_SA" "$SCHEDULER_SA"; do
    run gcloud iam service-accounts add-iam-policy-binding "$sa" --project="$PROJECT" \
      --member="serviceAccount:$deployer" --role=roles/iam.serviceAccountUser >/dev/null
  done
  run gcloud iam service-accounts add-iam-policy-binding "$deployer" --project="$PROJECT" \
    --role=roles/iam.workloadIdentityUser \
    --member="principalSet://iam.googleapis.com/projects/$number/locations/global/workloadIdentityPools/$pool/attribute.repository/$GITHUB_REPO" >/dev/null

  cat >&2 <<GHVARS

In GitHub: $GITHUB_REPO → Settings → Secrets and variables → Actions → Variables,
add three repository variables (none of them is secret):

  GCP_WORKLOAD_IDENTITY_PROVIDER = $provider
  GCP_DEPLOY_SERVICE_ACCOUNT     = $deployer
  CLOUDRUN_CONFIG                = the whole contents of $CONFIG

From then on every green CI run on main deploys to Cloud Run
(Actions → "Deploy to Cloud Run" also has a manual "Run workflow" button).
GHVARS
}

cmd_status() {
  require_config
  cat >&2 <<EOF

API:        $(api_url)   (driver app: $(api_url)/api/v1/)
Admin web:  $(web_url)
Check:      curl -fsS $(api_url)/ready
EOF
}

usage() { sed -n '2,34p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

case "$COMMAND" in
  setup) cmd_setup ;;
  build) cmd_build ;;
  migrate) cmd_migrate ;;
  deploy) cmd_deploy ;;
  seed) cmd_seed ;;
  bootstrap-admin) cmd_bootstrap_admin ;;
  schedule) cmd_schedule ;;
  status) cmd_status ;;
  github-setup) cmd_github_setup ;;
  all)
    cmd_setup
    cmd_build
    IMAGE_TAG="$(cat "$TMP_DIR/tag" 2>/dev/null || image_tag)"
    export IMAGE_TAG
    cmd_deploy
    cmd_seed
    cmd_schedule
    echo "Next: scripts/deploy-cloudrun.sh bootstrap-admin" >&2
    ;;
  "" | help | -h | --help) usage ;;
  *)
    echo "Unknown command: $COMMAND" >&2
    usage
    exit 2
    ;;
esac
