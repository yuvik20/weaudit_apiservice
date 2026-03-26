#!/bin/bash

# Exit immediately on error
set -e

# Define directories
PROJECT_DIR="/opt/wewin/WeAudit-APIService"
TMP_DIR="/tmp/WeAudit-APIService"
VENV_DIR="$PROJECT_DIR/venv"
BACKUP_DIR="/opt/wewin/backup/WeAudit-APIService/WeAudit-APIService_$(date +%Y%m%d_%H%M%S)"

echo "=============================="
echo "🚀 Starting deployment process"
echo "=============================="

# Step 1: Backup current project (excluding .env and venv)
echo "📦 Taking backup of $PROJECT_DIR into $BACKUP_DIR"
mkdir -p "$BACKUP_DIR"
rsync -av --progress "$PROJECT_DIR/" "$BACKUP_DIR/" --exclude venv --exclude .env

# Step 2: Delete everything except .env and venv
echo "🗑️  Cleaning old project files (excluding .env and venv)..."
cd "$PROJECT_DIR"
shopt -s extglob
rm -rf !(.env|venv)

# Step 3: Copy new files from TMP_DIR into PROJECT_DIR
if [ -d "$TMP_DIR" ]; then
    echo "📥 Copying new files from $TMP_DIR to $PROJECT_DIR"
    cp -r "$TMP_DIR"/* "$PROJECT_DIR"/
    
    echo "🧹 Cleaning up TMP_DIR..."
    rm -rf "$TMP_DIR"/*
else
    echo "⚠️  $TMP_DIR does not exist, skipping copy."
fi

# Step 4: Ensure virtual environment exists
if [ ! -d "$VENV_DIR" ]; then
    echo "🐍 Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
fi

# Step 5: Activate venv & install dependencies
echo "✅ Activating virtual environment..."
source "$VENV_DIR/bin/activate"

echo "📦 Installing dependencies from requirements.txt..."
pip install -r requirements.txt

# Step 6: Run database migrations
echo "🗄️  Running database migrations..."
if [ -f "migrations/create_users_table.sql" ]; then
    psql "$DATABASE_URL" -f migrations/create_users_table.sql || echo "⚠️  Migration failed or already applied"
fi

# Step 7: Restart service
# echo "🚀 Restarting WeAudit-APIService.service..."
# sudo systemctl restart WeAudit-APIService.service

echo "✅ Deployment complete. Please restart service from terminal: sudo systemctl restart WeAudit-APIService.service"
echo "📂 Backup stored at: $BACKUP_DIR"

