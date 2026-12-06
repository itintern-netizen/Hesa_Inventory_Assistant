# SQL Server 2022 with the "inventory" database baked in as a verified backup (inventory.bak).
# Pinned to the exact image digest of the local warehouse-sqlserver, so the backup always restores.
# No password is in this image: MSSQL_SA_PASSWORD and APP_DB_PASSWORD come from the environment (Secret Manager).
# deploy/deploy.sh copies the newest backups/inventory_cloud_*.bak to deploy/sqlserver/inventory.bak first.
ARG MSSQL_IMAGE=mcr.microsoft.com/mssql/server@sha256:4525e3efac9f3e241cb003bb2ff2a82818b502f37e12049d788b1a9fa7e13b7f
FROM ${MSSQL_IMAGE}
USER root
# python3: the small ops server (health + GCS backup). No curl/jq needed.
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
 && rm -rf /var/lib/apt/lists/*
COPY inventory.bak /opt/baked/inventory.bak
COPY entrypoint.sh restore.sh ops_server.py /opt/wh/
RUN chmod 0644 /opt/baked/inventory.bak && chmod 0755 /opt/wh/entrypoint.sh /opt/wh/restore.sh \
 && chown -R mssql:root /opt/wh
USER mssql
ENV ACCEPT_EULA=Y \
    MSSQL_IP_ADDRESS=127.0.0.1 \
    MSSQL_MEMORY_LIMIT_MB=3000
EXPOSE 8081
ENTRYPOINT ["/opt/wh/entrypoint.sh"]
