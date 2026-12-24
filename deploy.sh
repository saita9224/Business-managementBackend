#!/bin/bash

set -Eeuo pipefail

# ==========================================
# BIZZMAN PRODUCTION CONFIGURATION
# ==========================================

PROJECT_DIR="/home/collins/apps/Business-managementBackend"
VENV="/home/collins/venvs/business-management"
BRANCH="main"
SERVICE="business-management.service"
CELERY_SERVICE="business-management-celery.service"
API_URL="https://api.bizzman.hoppers.ink/status/"

# ==========================================
# ERROR HANDLING
# ==========================================

trap '
    echo ""
    echo "DEPLOYMENT FAILED!"
    echo "Check the error above."
    echo "Recent application logs:"
    sudo journalctl -u "$SERVICE" -n 40 --no-pager || true
' ERR

echo "=========================================="
echo "       BIZZMAN PRODUCTION DEPLOYMENT"
echo "=========================================="

cd "$PROJECT_DIR"

# ==========================================
# 1. CHECK GIT STATUS
# ==========================================

echo ""
echo "[1/9] Checking Git status..."

if [[ -n "$(git status --porcelain)" ]]; then
    echo "ERROR: Local changes or untracked files detected."
    echo "Resolve these before deployment:"
    git status --short
    exit 1
fi

# ==========================================
# 2. FETCH LATEST CODE
# ==========================================

echo ""
echo "[2/9] Fetching latest changes from GitHub..."

git fetch origin "$BRANCH"

# ==========================================
# 3. SYNCHRONIZE WITH MAIN
# ==========================================

echo ""
echo "[3/9] Synchronizing with origin/main..."

git pull --ff-only origin "$BRANCH"

echo ""
echo "Deployed commit:"
git log -1 --oneline

# ==========================================
# 4. ACTIVATE VIRTUAL ENVIRONMENT
# ==========================================

echo ""
echo "[4/9] Activating business-management environment..."

if [[ ! -f "$VENV/bin/activate" ]]; then
    echo "ERROR: Virtual environment not found: $VENV"
    exit 1
fi

source "$VENV/bin/activate"

echo "Active environment: $VIRTUAL_ENV"
echo "Python version:"
python --version

echo "Django version:"
python -m django --version

# ==========================================
# 5. INSTALL DEPENDENCIES
# ==========================================

echo ""
echo "[5/9] Installing Python dependencies..."

python -m pip install -r requirements.txt

# ==========================================
# 6. DJANGO PRODUCTION CHECKS
# ==========================================

echo ""
echo "[6/9] Running Django deployment checks..."

python manage.py check --deploy

# ==========================================
# 7. DATABASE MIGRATIONS
# ==========================================

echo ""
echo "[7/9] Applying database migrations..."

python manage.py migrate --noinput

# ==========================================
# 8. COLLECT STATIC FILES
# ==========================================

echo ""
echo "[8/9] Collecting static files..."

python manage.py collectstatic --noinput

# ==========================================
# 9. RESTART APPLICATION
# ==========================================

echo ""
echo "[9/9] Restarting Gunicorn service..."

sudo systemctl restart "$SERVICE"

sleep 3

if ! sudo systemctl is-active --quiet "$SERVICE"; then
    echo "ERROR: Gunicorn failed to start."
    sudo systemctl status "$SERVICE" --no-pager -l
    exit 1
fi

# Ensure Celery systemd service exists (first deploy only)
if ! sudo systemctl list-unit-files "$CELERY_SERVICE" &>/dev/null; then
    echo ""
    echo "Installing Celery systemd service (first time)..."
    sudo cp "$PROJECT_DIR/deploy/vps/business-management-celery.service" /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable "$CELERY_SERVICE"
    echo "Celery service installed."
fi

# Restart Celery worker
if sudo systemctl list-unit-files "$CELERY_SERVICE" &>/dev/null; then
    echo ""
    echo "Restarting Celery worker..."
    sudo systemctl restart "$CELERY_SERVICE"
    sleep 2
    if sudo systemctl is-active --quiet "$CELERY_SERVICE"; then
        echo "Celery worker is running."
    else
        echo "WARNING: Celery worker failed to start (non-fatal)."
        sudo systemctl status "$CELERY_SERVICE" --no-pager -l || true
    fi
else
    echo ""
    echo "WARNING: $CELERY_SERVICE not found — Celery tasks will run eagerly."
fi

# ==========================================
# FINAL VERIFICATION
# ==========================================

echo ""
echo "=========================================="
echo "       VERIFYING DEPLOYMENT"
echo "=========================================="

echo ""
echo "Gunicorn service:"
sudo systemctl status "$SERVICE" --no-pager -l

echo ""
echo "Testing API health endpoint..."

if curl -fsS --max-time 20 "$API_URL"; then
    echo ""
    echo "API health check successful."
else
    echo ""
    echo "WARNING: API health check failed."
    exit 1
fi

echo ""
echo "=========================================="
echo "       DEPLOYMENT SUCCESSFUL"
echo "=========================================="

echo ""
echo "Branch: $BRANCH"
echo "Commit: $(git rev-parse --short HEAD)"
echo "Environment: $VIRTUAL_ENV"
echo "Service: $SERVICE"

echo ""
echo "BizzMan is now synchronized with origin/main."
