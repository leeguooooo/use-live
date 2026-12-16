#!/bin/sh
# POSIX only. Verify before replacing a managed executable. Never overwrite a development link.
set -eu
python3 -c 'import sys; sys.exit(sys.version_info < (3,9))' || { echo 'Python 3.9+ required' >&2; exit 1; }
bin=${USE_LIVE_BIN_DIR:-"$HOME/.local/bin"}
mkdir -p "$bin"
target="$bin/use-live"
if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$bin/.use-live.sha256" ]; }; then
  echo "Unmanaged use-live at $target. Choose a different USE_LIVE_BIN_DIR." >&2
  exit 1
fi
stage=$(mktemp -d "$bin/.use-live-install.XXXXXX")
trap 'rm -rf "$stage"' EXIT
if [ -n "${USE_LIVE_FROM_DIR:-}" ]; then
  cp "$USE_LIVE_FROM_DIR/use-live" "$USE_LIVE_FROM_DIR/use-live.sha256" "$stage/"
else
  repo=${USE_LIVE_REPO:-leeguooooo/use-live}
  for file in use-live use-live.sha256; do
    curl --proto '=https' --proto-redir '=https' -fsSL "https://github.com/$repo/releases/latest/download/$file" -o "$stage/$file"
  done
fi
python3 - "$stage" "$bin" <<'PY'
import sys,hashlib,os,pathlib,subprocess
stage,bin=map(pathlib.Path,sys.argv[1:])
def verify(exe,checksum):
    expected=hashlib.sha256(exe.read_bytes()).hexdigest()+"  use-live"
    if checksum.read_text().strip()!=expected:
        sys.exit("Checksum mismatch; install stopped")
exe=stage/"use-live"
verify(exe,stage/"use-live.sha256")
exe.chmod(0o755)
subprocess.run([str(exe.resolve()),"--version"],check=True)
target=bin/"use-live"
if target.is_symlink():sys.exit("Refusing to replace a symlink")
if target.exists():verify(target,bin/".use-live.sha256")
os.replace(exe,target)
os.replace(stage/"use-live.sha256",bin/".use-live.sha256")
PY
echo "Installed $target"
