"""Print garage.toml for the Codeskys storage node (reads GARAGE_ADMIN_TOKEN from the environment)."""
import os
import secrets
import sys

token = os.environ.get("GARAGE_ADMIN_TOKEN", "")
if len(token) < 32:
    sys.exit("set GARAGE_ADMIN_TOKEN (at least 32 random characters)")
print(f'''metadata_dir = "/var/lib/garage/meta"
data_dir = "/var/lib/garage/data"
db_engine = "sqlite"
replication_factor = 1
rpc_bind_addr = "[::]:3901"
rpc_public_addr = "127.0.0.1:3901"
rpc_secret = "{secrets.token_hex(32)}"

[s3_api]
s3_region = "garage"
api_bind_addr = "[::]:3900"
root_domain = ".s3.garage.localhost"

[admin]
api_bind_addr = "[::]:3903"
admin_token = "{token}"''')
