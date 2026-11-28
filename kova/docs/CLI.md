# Codeskys CLI

One file, Python 3.9+, standard library only: `kova/cli/codeskys.py`. Students can download it
from the repository or you can publish it.

```bash
# 1. Create a token: Settings → API tokens (choose "Read + deploy" for CI)
python codeskys.py login --url https://codeskys.com          # paste the kova_… token
python codeskys.py projects

# Link a folder to a project, or create one from a repository (framework detected automatically)
python codeskys.py init my-site
python codeskys.py init --repo https://github.com/me/app

python codeskys.py deploy --wait          # Git projects build the branch; upload projects zip this folder
python codeskys.py deploy --dir dist      # upload a build output folder
python codeskys.py logs --follow
python codeskys.py rollback               # previous successful production deployment
python codeskys.py env set API_URL=https://x DEBUG=0 --plain
python codeskys.py domains add www.example.com
python codeskys.py stop | start | restart
python codeskys.py delete --yes
```

* Token storage: `~/.codeskys/config.json`, mode 0600. `CODESKYS_URL` / `CODESKYS_TOKEN` override it
  (useful in CI).
* `.env*`, `.git`, `node_modules`, virtualenvs and symlinks are never uploaded by `deploy --dir`.
* Exit code is 0 only when `--wait` ends with a ready deployment.
* The API behind it: `/api/openapi.json` (OpenAPI 3.1). Stable paths are under `/api/v1/…`.
