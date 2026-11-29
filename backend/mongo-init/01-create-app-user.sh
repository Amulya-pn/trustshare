#!/bin/bash
set -euo pipefail

# Restrict interpolated values so they are safe inside the mongosh JavaScript.
case "${MONGODB_DB}:${MONGODB_APP_USER}" in
  *[!a-zA-Z0-9_:]*)
    echo "Mongo database and application user names may contain only letters, digits, and underscores." >&2
    exit 1
    ;;
esac
case "${MONGODB_APP_PASSWORD}" in
  *[!a-fA-F0-9]*|'')
    echo "MONGODB_APP_PASSWORD must be a non-empty hexadecimal secret." >&2
    exit 1
    ;;
esac

mongosh --quiet \
  --username "${MONGO_INITDB_ROOT_USERNAME}" \
  --password "${MONGO_INITDB_ROOT_PASSWORD}" \
  --authenticationDatabase admin \
  --eval "db.getSiblingDB('${MONGODB_DB}').createUser({user: '${MONGODB_APP_USER}', pwd: '${MONGODB_APP_PASSWORD}', roles: [{role: 'readWrite', db: '${MONGODB_DB}'}]})"
