#!/bin/bash
# Runs once, on first initialization of the MySQL data volume.
# Creates the test database and grants the application user access to it.
# Credentials come from the container environment; nothing is hard-coded.
set -euo pipefail

TEST_DB="${MYSQL_TEST_DATABASE:-fishconnect_test}"

mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE DATABASE IF NOT EXISTS \`${TEST_DB}\`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
GRANT ALL PRIVILEGES ON \`${TEST_DB}\`.* TO '${MYSQL_USER}'@'%';
FLUSH PRIVILEGES;
SQL

echo "Created test database ${TEST_DB} for user ${MYSQL_USER}"
