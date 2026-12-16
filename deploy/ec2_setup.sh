#!/usr/bin/env bash
# Amazon EC2 Free-Tier (Ubuntu 22.04/24.04 t2.micro or t3.micro) Setup Script for MediStock
set -euo pipefail

APP_DIR="/opt/medistock"

sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip nginx

sudo mkdir -p "$APP_DIR"
sudo chown -R "$USER:$USER" "$APP_DIR"

cd "$APP_DIR"
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt gunicorn

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example - update SECRET_KEY and AWS settings before starting."
fi

python3 database.py

sudo cp deploy/medistock.service /etc/systemd/system/medistock.service
sudo systemctl daemon-reload
sudo systemctl enable medistock
sudo systemctl restart medistock

sudo cp deploy/nginx_medistock.conf /etc/nginx/sites-available/medistock
sudo ln -sf /etc/nginx/sites-available/medistock /etc/nginx/sites-enabled/medistock
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl restart nginx

echo "MediStock deployment complete."
