#!/usr/bin/env bash
# Deploys api/ and web/ to Cloud Run as two separate services.
#
# Requires: gcloud CLI installed and authenticated (`gcloud init` /
# `gcloud auth login`) as an account with permission on the target project.
# No local Docker needed — `gcloud run deploy --source` builds remotely via
# Cloud Build.
#
# Usage:
#   PROJECT_ID=your-gcp-project-id ./deploy.sh
#   # or, to avoid retyping every var by hand each time (and risking one
#   # getting silently dropped — GEMINI_API_KEY has gone missing this way
#   # more than once, with no error anywhere, just a feature quietly doing
#   # nothing): cp deploy-env.sh.example deploy-env.sh, fill in your real
#   # values (gitignored, never commit it), then:
#   #   source deploy-env.sh && ./deploy.sh
#   # optionally: REGION=us-central1 GOOGLE_PLACES_API_KEY=... PROJECT_ID=... ./deploy.sh
#   # for Spotify OAuth: also set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET
#   # (from developer.spotify.com/dashboard) — this script computes and wires
#   # up SPOTIFY_REDIRECT_URI itself. See api/.env.example for details,
#   # including the Dev Mode user-allowlisting requirement.
#   # for Google sign-in (server-side OAuth, not Firebase's own client-side
#   # Google provider — see api/google_oauth.py for why): set
#   # GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET from a Web
#   # application OAuth 2.0 Client ID (Google Cloud Console -> APIs &
#   # Services -> Credentials -> Create Credentials -> OAuth client ID). This
#   # script computes and wires up GOOGLE_OAUTH_REDIRECT_URI itself, same as
#   # Spotify's above — register that exact URI on the OAuth client
#   # afterward (this script prints it).
#   # for Firebase Auth + the closed-pilot approval gate: set AUTH_ENABLED=true
#   # plus FIREBASE_API_KEY, FIREBASE_AUTH_DOMAIN, FIREBASE_PROJECT_ID,
#   # FIREBASE_APP_ID (from the Firebase console's web app config). See
#   # api/.env.example for the full setup, including the IAM role the
#   # travel-api service account needs for Firestore access.
#   # to also stand up the MCP server (exposes picks to Claude/other MCP
#   # clients — see api/mcp_server.py): set DEPLOY_MCP=true. Needs
#   # AUTH_ENABLED=true too, since that's how a user gets a token to
#   # authenticate to it (POST /api/tokens).
#   # to also stand up periodic re-ingestion (keeps Firestore venue data
#   # refreshed without a manual local `python -m ingest.run`): set
#   # DEPLOY_INGEST_JOB=true, needs AUTH_ENABLED=true (that's what makes
#   # ingest.run write to Firestore instead of only a local output.json) and
#   # GEMINI_API_KEY. Optionally INGEST_SCHEDULE (cron, default weekly) and
#   # SUPADATA_API_KEY. Each firing ingests only sources in api/ingest/run.py
#   # that have never been ingested before (new entries added since the last
#   # run), so a week with nothing new costs close to nothing. It no longer
#   # re-checks existing venues: a full re-run of every source, which
#   # re-grounds every venue older than INGEST_REFRESH_DAYS against Places,
#   # cost ~$97 for ~3,000 venues when last measured. Do that deliberately,
#   # by hand, with INGEST_FULL_REFRESH=true (see run.py).
set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID, e.g. PROJECT_ID=my-project ./deploy.sh}"
REGION="${REGION:-us-central1}"

gcloud config set project "$PROJECT_ID"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com

if [ -s ./api/ingest/output.json ]; then
  echo "Found api/ingest/output.json — ingested venues will be included in this deploy."
else
  echo "No api/ingest/output.json found — deploying with curated Lisbon data only."
  echo "  Run 'python -m ingest.run' from api/ first if you want ingested cities (e.g. Mumbai) included."
fi

echo "== Deploying API =="
# Stays at Cloud Run's own scale-to-zero default (min-instances 0, $0 when
# idle) rather than paying to keep an instance always warm — the user
# wants cost minimized, not traded for latency. --cpu-boost instead:
# temporarily gives a cold-starting container extra CPU specifically
# during startup, which Google documents as cutting cold-start latency
# substantially, billed only for that brief burst (same per-vCPU-second
# rate, just more of them for a few seconds), not continuously like
# --min-instances would be. Doesn't eliminate the cold start (a scaled-to-
# zero instance still has to boot), just shortens it — confirmed live,
# 2026-12-27: a user hit the "this is taking longer than usual" message
# AuthGate.jsx's own LoadingScreen shows for a slow /api/me, the scenario
# this is meant to make less likely to recur.
#
# Set API_MIN_INSTANCES=1 to go back to an always-warm instance instead
# (eliminates cold starts entirely, ~$2-4/month in ongoing Cloud Run
# billing for a small instance instead of $0 when idle).
# ^|^ switches this flag's pair-delimiter from its default comma to |,
# since ADMIN_EMAILS' own value is itself comma-separated (multiple admin
# addresses) — plain comma-separated parsing here would split that value
# apart into bogus extra "pairs" with no "=" in them, the same class of
# bug INGEST_SOURCE_FILTER hit earlier for the same reason. (Not @ either
# — every email address already contains one.)
API_MIN_INSTANCES="${API_MIN_INSTANCES:-0}"
gcloud run deploy travel-api \
  --source ./api \
  --region "$REGION" \
  --allow-unauthenticated \
  --min-instances "$API_MIN_INSTANCES" \
  --cpu-boost \
  --set-env-vars "^|^GOOGLE_PLACES_API_KEY=${GOOGLE_PLACES_API_KEY:-}|GEMINI_API_KEY=${GEMINI_API_KEY:-}|GEMINI_MODEL=${GEMINI_MODEL:-}|SPOTIFY_CLIENT_ID=${SPOTIFY_CLIENT_ID:-}|SPOTIFY_CLIENT_SECRET=${SPOTIFY_CLIENT_SECRET:-}|GOOGLE_OAUTH_CLIENT_ID=${GOOGLE_OAUTH_CLIENT_ID:-}|GOOGLE_OAUTH_CLIENT_SECRET=${GOOGLE_OAUTH_CLIENT_SECRET:-}|AUTH_ENABLED=${AUTH_ENABLED:-}|ADMIN_EMAILS=${ADMIN_EMAILS:-}"

API_URL=$(gcloud run services describe travel-api --region "$REGION" --format='value(status.url)')
echo "API live at: $API_URL"

echo "== Deploying web =="
gcloud run deploy travel-web \
  --source ./web \
  --region "$REGION" \
  --allow-unauthenticated \
  --set-env-vars "API_URL=${API_URL},FIREBASE_API_KEY=${FIREBASE_API_KEY:-},FIREBASE_AUTH_DOMAIN=${FIREBASE_AUTH_DOMAIN:-},FIREBASE_PROJECT_ID=${FIREBASE_PROJECT_ID:-},FIREBASE_APP_ID=${FIREBASE_APP_ID:-}"

# WEB_PUBLIC_URL overrides the auto-detected Cloud Run URL below — needed
# once a custom domain (e.g. app.traveldiscoveries.app) fronts travel-web.
# Without this, every redirect built from WEB_URL (notably the Spotify
# popup connect flow's final handoff page) pointed at the *.run.app URL
# instead — a different origin than the one the user's browser tab is
# actually on, so localStorage writes there were invisible to the real app
# tab. Confirmed live: the Spotify popup reached Spotify's consent screen
# and back fine, but the main tab never advanced past "Connect Spotify" —
# it was waiting on a signal that arrived on the wrong origin entirely.
WEB_URL="${WEB_PUBLIC_URL:-$(gcloud run services describe travel-web --region "$REGION" --format='value(status.url)')}"

# SPOTIFY_REDIRECT_URI/WEB_URL depend on URLs only known after both services
# exist, so wire them onto travel-api now via --update-env-vars (merges,
# unlike --set-env-vars above which would wipe the vars just set).
#
# ALLOWED_ORIGINS locks CORS down to the web app's own origin by default —
# previously this was left unset (main.py then defaults to "*", any origin)
# with a manual gcloud command suggested at the end of this script instead,
# which was never actually run. Now automatic; override by setting
# ALLOWED_ORIGINS yourself before calling this script if you need more than
# one origin (comma-separated — see main.py).
SPOTIFY_REDIRECT_URI="${API_URL}/auth/spotify/callback"
GOOGLE_OAUTH_REDIRECT_URI="${API_URL}/auth/google/callback"
gcloud run services update travel-api \
  --region "$REGION" \
  --update-env-vars "WEB_URL=${WEB_URL},SPOTIFY_REDIRECT_URI=${SPOTIFY_REDIRECT_URI},GOOGLE_OAUTH_REDIRECT_URI=${GOOGLE_OAUTH_REDIRECT_URI},ALLOWED_ORIGINS=${ALLOWED_ORIGINS:-$WEB_URL}" \
  >/dev/null

if [ -n "${SPOTIFY_CLIENT_ID:-}" ]; then
  echo
  echo "Spotify: make sure this exact Redirect URI is registered on your"
  echo "Spotify app (developer.spotify.com/dashboard -> your app -> Settings):"
  echo "  $SPOTIFY_REDIRECT_URI"
fi

if [ -n "${GOOGLE_OAUTH_CLIENT_ID:-}" ]; then
  echo
  echo "Google sign-in: make sure this exact Authorized redirect URI is"
  echo "registered on your OAuth client (Google Cloud Console -> APIs &"
  echo "Services -> Credentials -> your OAuth 2.0 Client ID):"
  echo "  $GOOGLE_OAUTH_REDIRECT_URI"
fi

if [ "${AUTH_ENABLED:-}" = "true" ]; then
  echo
  echo "Auth: make sure the travel-api service account has Firestore access"
  echo "(Cloud Datastore User role, at minimum) — see api/.env.example."
  echo "Approve yourself: add a document at approved_users/<your-uid> in the"
  echo "Firestore console (Firebase console -> Firestore -> Start collection)"
  echo "after signing in once so a uid exists to approve."
fi

if [ "${AUTH_ENABLED:-}" = "true" ]; then
  # api/persistent_cache.py stores Places answers in places_cache with an
  # expires_at timestamp; this TTL policy lets Firestore delete expired
  # ones on its own. Idempotent. Needs index-admin rights, so a deployer
  # without them just gets a note — the app ignores expired docs either way.
  if ! gcloud firestore fields ttls update expires_at \
      --collection-group=places_cache --enable-ttl --async --quiet >/dev/null 2>&1; then
    echo
    echo "Note: couldn't set the Firestore TTL policy on places_cache.expires_at."
    echo "Run once as a project owner to auto-delete expired Places cache entries:"
    echo "  gcloud firestore fields ttls update expires_at --collection-group=places_cache --enable-ttl"
  fi
fi

if [ "${AUTH_ENABLED:-}" = "true" ]; then
  # Diary photo uploads (POST /api/diary/{entry_id}/photo) need somewhere
  # to actually store the files — Firestore's 1MB-per-document limit rules
  # it out directly. One bucket per project, named off PROJECT_ID so it
  # never collides with anyone else's; idempotent, like the TTL policy
  # above. Uniform bucket-level access means no per-object ACLs — public
  # read is granted once here, at the bucket level, not per upload (main.py
  # doesn't and can't call blob.make_public(): that's exactly the ACL API
  # this access mode disables).
  #
  # Every gcloud call below is wrapped in its own check rather than left to
  # `set -e` — this needs roles/storage.admin on top of what every other
  # block in this script needs (see deploy.yml's setup comment), which a
  # deployer might not have yet. Failing this hard would abort the rest of
  # the script (the web frontend deploy included) over a feature nobody
  # asked this specific deploy to fix — better to skip it with a clear note
  # than take everything else down with it.
  DIARY_PHOTOS_BUCKET="${PROJECT_ID}-diary-photos"
  diary_photos_ready=true

  if ! gcloud storage buckets describe "gs://${DIARY_PHOTOS_BUCKET}" >/dev/null 2>&1; then
    if ! gcloud storage buckets create "gs://${DIARY_PHOTOS_BUCKET}" \
        --location "$REGION" --uniform-bucket-level-access >/dev/null 2>&1; then
      diary_photos_ready=false
    fi
  fi

  if [ "$diary_photos_ready" = true ]; then
    API_SA=$(gcloud run services describe travel-api --region "$REGION" --format='value(spec.template.spec.serviceAccountName)' 2>/dev/null)
    if [ -z "$API_SA" ]; then
      API_SA=$(gcloud iam service-accounts list --filter="displayName:'Default compute service account'" --format='value(email)' | head -n1)
    fi
    if gcloud storage buckets add-iam-policy-binding "gs://${DIARY_PHOTOS_BUCKET}" \
        --member "serviceAccount:${API_SA}" \
        --role "roles/storage.objectAdmin" >/dev/null 2>&1 \
      && gcloud storage buckets add-iam-policy-binding "gs://${DIARY_PHOTOS_BUCKET}" \
        --member "allUsers" \
        --role "roles/storage.objectViewer" >/dev/null 2>&1; then
      gcloud run services update travel-api \
        --region "$REGION" \
        --update-env-vars "DIARY_PHOTOS_BUCKET=${DIARY_PHOTOS_BUCKET}" \
        >/dev/null
    else
      diary_photos_ready=false
    fi
  fi

  if [ "$diary_photos_ready" != true ]; then
    echo
    echo "Note: couldn't create/IAM the diary-photos bucket (needs roles/storage.admin"
    echo "on this deploy's service account — see deploy.yml's setup comment)."
    echo "Diary photo uploads will 404 until it's set up manually:"
    echo "  gcloud storage buckets create gs://${DIARY_PHOTOS_BUCKET} --location $REGION --uniform-bucket-level-access"
    echo "  gcloud storage buckets add-iam-policy-binding gs://${DIARY_PHOTOS_BUCKET} --member serviceAccount:<travel-api's SA> --role roles/storage.objectAdmin"
    echo "  gcloud storage buckets add-iam-policy-binding gs://${DIARY_PHOTOS_BUCKET} --member allUsers --role roles/storage.objectViewer"
    echo "  gcloud run services update travel-api --region $REGION --update-env-vars DIARY_PHOTOS_BUCKET=${DIARY_PHOTOS_BUCKET}"
  fi
fi

MCP_URL=""
if [ "${DEPLOY_MCP:-}" = "true" ]; then
  echo
  echo "== Deploying MCP server =="
  gcloud run deploy travel-mcp \
    --source ./api \
    --region "$REGION" \
    --allow-unauthenticated \
    --set-env-vars "ASGI_APP=mcp_server:app,AUTH_ENABLED=${AUTH_ENABLED:-},GOOGLE_PLACES_API_KEY=${GOOGLE_PLACES_API_KEY:-},GEMINI_API_KEY=${GEMINI_API_KEY:-},GEMINI_MODEL=${GEMINI_MODEL:-},MCP_ISSUER_URL=${API_URL}"

  MCP_URL=$(gcloud run services describe travel-mcp --region "$REGION" --format='value(status.url)')

  # --allow-unauthenticated here is deliberate, not an oversight: Cloud
  # Run's own IAM auth and this server's bearer-token auth are two
  # different layers — requiring both would mean an external MCP client
  # also needs a Google Cloud identity token, which defeats the point of
  # the simpler personal-access-token scheme chosen for this.
  gcloud run services update travel-mcp \
    --region "$REGION" \
    --update-env-vars "MCP_RESOURCE_URL=${MCP_URL}" \
    >/dev/null

  echo "MCP server live at: ${MCP_URL}/mcp"
  if [ "${AUTH_ENABLED:-}" != "true" ]; then
    echo "Warning: DEPLOY_MCP=true but AUTH_ENABLED isn't 'true' — POST"
    echo "${API_URL}/api/tokens will 404, so there's no way to mint a token"
    echo "to authenticate to this server. Set both together."
  else
    echo "Also needs Firestore access on travel-mcp's service account, same"
    echo "as travel-api above (they can share the role grant if it's the"
    echo "same service account, which it is by default)."
  fi
fi

if [ "${DEPLOY_INGEST_JOB:-}" = "true" ]; then
  echo
  echo "== Deploying ingest job + scheduler =="
  gcloud services enable run.googleapis.com cloudscheduler.googleapis.com

  # Cloud Run Jobs run to completion instead of serving traffic, which is
  # what a batch re-ingest needs — a Service would just sit there between
  # runs. --command/--args override the image's default uvicorn CMD without
  # needing a separate Dockerfile.
  gcloud run jobs deploy travel-ingest \
    --source ./api \
    --region "$REGION" \
    --command python3 \
    --args="-m,ingest.run" \
    --max-retries 0 \
    --task-timeout 3600 \
    --set-env-vars "GEMINI_API_KEY=${GEMINI_API_KEY:-},GEMINI_MODEL=${GEMINI_MODEL:-},GOOGLE_PLACES_API_KEY=${GOOGLE_PLACES_API_KEY:-},SUPADATA_API_KEY=${SUPADATA_API_KEY:-},AUTH_ENABLED=${AUTH_ENABLED:-},INGEST_REFRESH_DAYS=${INGEST_REFRESH_DAYS:-30}"

  JOB_SA=$(gcloud run jobs describe travel-ingest --region "$REGION" --format='value(template.template.serviceAccount)')
  if [ -z "$JOB_SA" ]; then
    JOB_SA=$(gcloud iam service-accounts list --filter="displayName:'Default compute service account'" --format='value(email)' | head -n1)
  fi

  SCHEDULER_SA="travel-ingest-scheduler@${PROJECT_ID}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "$SCHEDULER_SA" >/dev/null 2>&1; then
    gcloud iam service-accounts create travel-ingest-scheduler \
      --display-name "Triggers the travel-ingest Cloud Run Job on a schedule"
  fi
  gcloud run jobs add-iam-policy-binding travel-ingest \
    --region "$REGION" \
    --member "serviceAccount:${SCHEDULER_SA}" \
    --role "roles/run.invoker" \
    >/dev/null

  INGEST_SCHEDULE="${INGEST_SCHEDULE:-0 3 * * 1}"  # weekly, Monday 3am UTC
  JOB_RUN_URI="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/travel-ingest:run"

  if gcloud scheduler jobs describe travel-ingest-schedule --location "$REGION" >/dev/null 2>&1; then
    gcloud scheduler jobs update http travel-ingest-schedule \
      --location "$REGION" \
      --schedule "$INGEST_SCHEDULE" \
      --uri "$JOB_RUN_URI" \
      --http-method POST \
      --oauth-service-account-email "$SCHEDULER_SA" \
      >/dev/null
  else
    gcloud scheduler jobs create http travel-ingest-schedule \
      --location "$REGION" \
      --schedule "$INGEST_SCHEDULE" \
      --uri "$JOB_RUN_URI" \
      --http-method POST \
      --oauth-service-account-email "$SCHEDULER_SA" \
      >/dev/null
  fi

  echo "Ingest job 'travel-ingest' deployed, scheduled '$INGEST_SCHEDULE' (UTC) via 'travel-ingest-schedule'."
  echo "Run it once by hand right now with:"
  echo "  gcloud run jobs execute travel-ingest --region $REGION"
  if [ -n "$JOB_SA" ]; then
    echo "Make sure ${JOB_SA} has the Cloud Datastore User role (same as travel-api) so it can write to Firestore."
  fi
  if [ "${AUTH_ENABLED:-}" != "true" ]; then
    echo "Warning: DEPLOY_INGEST_JOB=true but AUTH_ENABLED isn't 'true' — each run will"
    echo "produce output.json inside the ephemeral job container and then discard it,"
    echo "since there's nowhere durable to write it without Firestore. Set both together."
  fi
fi

echo
echo "======================================================"
echo "API:  $API_URL"
echo "Web:  $WEB_URL"
if [ -n "$MCP_URL" ]; then
  echo "MCP:  ${MCP_URL}/mcp"
fi
if [ "${DEPLOY_INGEST_JOB:-}" = "true" ]; then
  echo "Ingest job: travel-ingest (scheduled: ${INGEST_SCHEDULE})"
fi
echo "======================================================"
echo
echo "Open the web URL above — that's the app."
