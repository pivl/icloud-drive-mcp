"""Root-only preparation; no network service runs before dropping privileges."""
import ctypes
import json
import os
import stat
import sys
from pathlib import Path


def revoke_legacy(data):
    legacy=data/'oauth-state.json'
    count=0
    if legacy.exists():
        try:
            raw=json.loads(legacy.read_text()) if not legacy.is_symlink() else {}
            count=len(raw.get('access_tokens',{}))+len(raw.get('refresh_tokens',{}))
        except (json.JSONDecodeError,TypeError,AttributeError):
            count=0  # Corrupt legacy state is invalidated as well; never restored.
        legacy.unlink()
        print(f'Legacy OAuth state removed; {count} old tokens invalidated',flush=True)
    (data/'oauth-state.tmp').unlink(missing_ok=True)
    return count


def prepare_directory(path,uid=1000,gid=1000):
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    for root,dirs,files in os.walk(path,followlinks=False):
        for entry in [Path(root),*(Path(root)/n for n in dirs+files)]:
            info=entry.lstat()
            if stat.S_ISLNK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink!=1) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise RuntimeError('Unexpected filesystem entry in private addon data')
            os.chown(entry,uid,gid,follow_symlinks=False)
            os.chmod(entry,0o700 if stat.S_ISDIR(info.st_mode) else 0o600,follow_symlinks=False)


def main():
    os.umask(0o077)
    data=Path('/data')
    if os.getuid()!=0:raise SystemExit('Bootstrap must prepare data as root')
    opts=json.loads((data/'options.json').read_text()) if (data/'options.json').exists() else {}
    env={k:os.environ[k] for k in ('PATH','LANG','TZ','PYTHONUNBUFFERED','PYTHONDONTWRITEBYTECODE') if k in os.environ}
    for key,var in [('public_url','PUBLIC_URL'),('setup_password','SETUP_PASSWORD'),('apple_id','ICLOUD_APPLE_ID')]:
        value=str(opts.get(key) or os.environ.get(var) or '').strip()
        if value:env[var]=value
    if len(env.get('SETUP_PASSWORD',''))<32:raise SystemExit('Configure a random setup_password of at least 32 characters')
    env.update(DATA_DIR='/data',ICLOUD_SESSION_DIR='/data/session',TRANSFER_ROOT='/data/transfers',HOME='/data/session')
    revoke_legacy(data)
    for directory in ('state','session','transfers'):prepare_directory(data/directory)
    for entry in (data/'transfers').glob('.partial-*'):
        if entry.is_file() and not entry.is_symlink():entry.unlink()
    os.chmod(data,0o711)
    os.setgroups([])
    os.setgid(1000)
    os.setuid(1000)
    libc=ctypes.CDLL(None,use_errno=True)
    if libc.prctl(38,1,0,0,0)!=0:raise OSError(ctypes.get_errno(),'Cannot disable privilege escalation')
    print('Starting bridge as unprivileged UID 1000; admin ingress on 8099',flush=True)
    os.execve(sys.executable,[sys.executable,'-m','app.server'],env)


if __name__=='__main__':main()
