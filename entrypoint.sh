#!/bin/bash

# Default values
PUID=${PUID:-1000}
PGID=${PGID:-1000}

echo "-------------------------------------"
echo "User uid:    $(id -u)"
echo "User gid:    $(id -g)"
echo "-------------------------------------"
echo "Setting up user with PUID=$PUID and PGID=$PGID"

# Update group ID
groupmod -o -g "$PGID" appuser

# Update user ID  
usermod -o -u "$PUID" appuser

echo "-------------------------------------"
echo "User uid:    $(id -u appuser)"
echo "User gid:    $(id -g appuser)"
echo "-------------------------------------"

# Create all necessary directories
mkdir -p /app/data /app/logs /app/instance

# Set ownership of all app directories
chown -R appuser:appuser /app

# Get version from app.py
# Read the version from the source, not by importing the app: importing
# it here (as root) would create root-owned files in /app/data, e.g. a
# new log file the app (as appuser) then can't write.
VERSION=$(sed -n "s/^__version__ = '\(.*\)'/\1/p" /app/app.py)
echo "Starting PatronPass v$VERSION..."
# Switch to appuser and run the main command
exec gosu appuser "$@"