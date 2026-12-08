# Restore MarketAlert

Keep the age decryption key, webhook encryption keys by version, and database configuration outside the backup. Verify that the encrypted dump was copied to independent storage.

On a replacement host, set up the same Compose files and private configuration. Use an empty target database. Restoring can overwrite or conflict with live data, so check the target before proceeding.

```bash
export COMPOSE_FILE=compose.yaml:compose.oci.yaml
docker compose up -d db
set -o pipefail
age --decrypt --identity /secure/backup-key.txt /secure/marketalert.dump.age |
  docker compose exec -T db pg_restore --exit-on-error --single-transaction --no-owner -U alerts_admin -d alerts
docker compose run --rm migrate
docker compose up -d --build
docker compose ps
curl --fail https://alerts.example.com/api/v1/health
```

Run a manual test notification and verify the exact subscribed market, event history and worker heartbeat. Alerts missed during the outage are recovered in order when the provider has complete history. Restoring an earlier snapshot can bring back deliveries that were sent after the backup. Review and cancel obsolete queued deliveries before starting the worker if needed.

Back up daily and retain encrypted copies for an agreed period, such as 30 days. Test restores monthly and before upgrades. To roll back a release, use the prior image if the schema is compatible. For an incompatible migration, restore the pre-release backup into an empty database using the earlier application revision.
