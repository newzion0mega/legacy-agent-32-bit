#!/bin/sh
cd "$(dirname "$0")"
echo "Starting Legacy Agent (legacy-agent)..."

if command -v python3 >/dev/null 2>&1; then
    python3 legacy_agent.py "$@"
elif command -v python >/dev/null 2>&1; then
    python legacy_agent.py "$@"
else
    echo ""
    echo "============================================================"
    echo "[ERROR] Python 3 is not installed or not in your PATH."
    echo "============================================================"
    echo "Please install Python 3 using your package manager:"
    echo "  Debian/Ubuntu: sudo apt-get install python3"
    echo "  Alpine:        apk add python3"
    echo "  CentOS/RHEL:   yum install python3"
    echo ""
    exit 1
fi
