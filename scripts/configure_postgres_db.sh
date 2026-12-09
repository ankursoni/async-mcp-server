#!/usr/bin/env bash
set -euxo pipefail

DATABASE_NAME="async_mcp_server_db"
DATABASE_USER="async_mcp_server_user"
DATABASE_PASS="async_mcp_server_password"

# 1. Drop existing database with force
psql -d postgres -c "DROP DATABASE IF EXISTS $DATABASE_NAME WITH (FORCE);" || true

# 2. Create the user role if it doesn't exist
psql -d postgres -c "SELECT 1 FROM pg_roles WHERE rolname='$DATABASE_USER'" | grep -q 1 || \
  psql -d postgres -c "CREATE USER $DATABASE_USER WITH ENCRYPTED PASSWORD '$DATABASE_PASS';"

# 3. Grant superuser attributes for seamless local development
psql -d postgres -c "ALTER USER $DATABASE_USER WITH SUPERUSER;"

# 4. Create the database owned by the user role
psql -d postgres -c "CREATE DATABASE $DATABASE_NAME OWNER $DATABASE_USER;"

# 5. Grant schema privileges on public
psql -d $DATABASE_NAME -c "GRANT ALL ON SCHEMA public TO $DATABASE_USER;" || true
