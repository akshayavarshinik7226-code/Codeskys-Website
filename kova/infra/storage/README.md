# Managed object storage — operator setup

`kova.objectstore` gives each project bucket its own Garage access key, allowed read + write on that one
bucket (not "owner"), with a size and object quota Garage enforces. Off until configured.

1. `cp storage.env.example storage.env`, set `GARAGE_ADMIN_TOKEN` (long random) and `BRIDGE_IP`.
2. `python make_config.py > garage.toml` (writes a random `rpc_secret`; keep the file mode 600).
3. `docker compose --env-file storage.env --profile storage up -d`, then `python init_layout.py` once.
4. Website environment:

```
KOVA_STORAGE_ADMIN_URL=http://172.17.0.1:3903
KOVA_STORAGE_ADMIN_TOKEN=<GARAGE_ADMIN_TOKEN>
KOVA_STORAGE_S3_ENDPOINT=http://172.17.0.1:3900          # what apps use
KOVA_STORAGE_S3_PUBLIC_ENDPOINT=https://s3.codeskys.com  # optional: signed URLs for browsers (proxy route)
KOVA_STORAGE_QUOTA_MB=1024
KOVA_STORAGE_MAX_OBJECTS=100000
```

5. Allow `tcp 3900` to the bridge address in `codeskys-student-fw` (owner approval; same pattern as the
   database port). Port 3903 must NOT be reachable from student networks.

Verified on 28 Nov 2026 (`tests/test_objectstore.py`, Garage v1.0.1 in Docker, boto3 as the client):
tenant B's key cannot read, list, write or delete in tenant A's bucket; a key cannot set a bucket policy or
create buckets; multipart upload works; an upload beyond the quota is refused; signed GET/PUT URLs work,
expire, and break when the key in the URL is changed; a rotated key stops working; delete removes the
bucket. Backups of buckets are not part of this module yet (Garage has no snapshot API; copy
`garage-data` while stopped, or mirror buckets with `rclone`).
