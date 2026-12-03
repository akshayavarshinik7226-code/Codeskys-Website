# Replaces the Codeskys Coolify API token on the VPS (owner runs this; the token never passes through anyone else).
#
# Run it yourself in a normal PowerShell window:
#   powershell -ExecutionPolicy Bypass -File store_coolify_token.ps1
#
# You paste the new token at a hidden prompt. It goes over SSH standard input only (never on a command line,
# never on screen, never in a file on this PC). On the server:
#   1. the current token is kept as /etc/codeskys/secrets/coolify_token.prev (same owner and mode)
#   2. the new one is written as root:codeskys-coolifygw 0440 - the gateway container reads it through that group
#      (the Phase 3 script wrote 0600 root-only, which the gateway cannot read)
#   3. the gateway is asked for the Coolify version (token valid) and for one app's logs (read:sensitive present)
#   4. if the version check fails, the previous token is put back automatically
# The gateway reads the file on every request, so nothing is restarted.

$ErrorActionPreference = 'Stop'
$key = Join-Path $HOME '.ssh\coolify_bluehost_new'

$secure = Read-Host 'Paste the new Coolify API token (input is hidden)' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if ($plain.Length -lt 20 -or $plain -match '\s') {
    Remove-Variable plain
    throw 'That does not look like a Coolify token (too short or contains spaces). Nothing was sent.'
}

$remote = @'
set -eu
umask 077
d=/etc/codeskys/secrets; f=$d/coolify_token
test -s $f || { echo "no current token at $f: stopping"; exit 1; }
printf %s "$T" | tr -d '\r\n' > $f.new; unset T
test -s $f.new || { rm -f $f.new; echo "empty input: nothing changed"; exit 1; }
cp -p $f $f.prev
chown root:codeskys-coolifygw $f.new; chmod 0440 $f.new; mv -f $f.new $f
echo "stored: $(wc -c < $f) characters, mode $(stat -c %a $f), owner $(stat -c %U:%G $f)"
U=$(docker ps --filter label=coolify.managed=true --format '{{.Names}}' | sed -n 's/^app-\([a-z0-9]\{24\}\)$/\1/p' | head -n 1)
docker exec -e U="$U" codeskys-website-1 python -c "
import os, requests, sys
v = requests.get('http://coolify-gw:8080/api/v1/version', timeout=20)
print('token valid:', v.status_code == 200, '(Coolify', v.text.strip()[:12] + ')')
if v.status_code != 200: sys.exit(3)
u = os.environ.get('U')
if u:
    r = requests.get(f'http://coolify-gw:8080/api/v1/services/{u}/logs', params={'sub_service_name': 'app', 'lines': 1}, timeout=20)
    print('app logs readable (read:sensitive):', r.status_code == 200, '' if r.status_code == 200 else r.text[:120])
" || { cp -p $f.prev $f; echo "the new token was refused: the previous token is back in place"; exit 1; }
'@
# stdin = a line that reads the token, the token, then the script (bash reads a piped script line by line, so
# `read` consumes the token line). The first line absorbs a byte-order mark Windows PowerShell may prepend.
$OutputEncoding = New-Object System.Text.UTF8Encoding $false
try {
    (":`nIFS= read -r T`n" + $plain + "`n" + ($remote -replace "`r", "") + "`n") |
        ssh -i $key -o BatchMode=yes root@129.121.169.143 'bash -s'
} finally {
    Remove-Variable plain
}
