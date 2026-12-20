"""Flat, descriptor-relative exchange directory; no paths or symlinks are accepted."""
from __future__ import annotations
import os
import secrets
import stat
import threading
from pathlib import Path


class Exchange:
    def __init__(self, root: Path, max_file=100*1024*1024, quota=512*1024*1024, max_files=256):
        root.mkdir(parents=True,mode=0o700,exist_ok=True)
        self.fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        self.root=root
        self.max_file,self.quota,self.max_files=max_file,quota,max_files
        self.lock=threading.RLock()
        self.reservations: dict[str, int] = {}

    def _usage(self, name=None):
        used, count = sum(self.reservations.values()), len(self.reservations)
        old = None
        for filename in os.listdir(self.fd):
            if filename == '.binary':
                continue
            st = os.stat(filename, dir_fd=self.fd, follow_symlinks=False)
            if filename == name:
                self._regular(st)
                old = st
            used += st.st_size
            count += 1
        return used, count, old

    def reserve(self, key, size):
        with self.lock:
            used, count, _ = self._usage()
            if count >= self.max_files or used + size > self.quota:
                raise ValueError('Exchange quota exceeded')
            self.reservations[key] = size

    def close(self):os.close(self.fd)

    def _name(self,name):
        if not isinstance(name,str) or not name or len(name.encode())>200 or name.startswith('.') or any(c in name for c in ('/','\\','\x00')):
            raise ValueError('Use a plain filename in the exchange directory')
        return name

    def _regular(self,st):
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise PermissionError('Only regular, unlinked exchange files are allowed')
        if st.st_size>self.max_file:
            raise ValueError('File exceeds the transfer size limit')

    def open(self,name):
        name=self._name(name)
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=self.fd)
        try:
            self._regular(os.fstat(fd))
            return os.fdopen(fd,'rb')
        except BaseException:
            os.close(fd)
            raise

    def write(self,name,source,overwrite=False):
        name=self._name(name)
        with self.lock:
            used,count,old=self._usage(name)
            if old and not overwrite:raise FileExistsError('Exchange file exists; use overwrite=true')
            if old is None and count>=self.max_files:raise ValueError('Exchange file count quota reached')
            tmp='.partial-'+secrets.token_hex(16)
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.fd)
            size=0
            try:
                with os.fdopen(fd,'wb') as out:
                    while True:
                        chunk=source.read(min(65536,self.max_file-size+1))
                        if not chunk:break
                        size+=len(chunk)
                        if size>self.max_file or used-(old.st_size if old else 0)+size>self.quota:
                            raise ValueError('Exchange transfer size or directory quota exceeded')
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                if overwrite:
                    # No path is followed by replace; an existing symlink is never opened.
                    os.replace(tmp,name,src_dir_fd=self.fd,dst_dir_fd=self.fd)
                else:
                    os.link(tmp,name,src_dir_fd=self.fd,dst_dir_fd=self.fd,follow_symlinks=False)
                    os.unlink(tmp,dir_fd=self.fd)
                return size
            finally:
                try:os.unlink(tmp,dir_fd=self.fd)
                except FileNotFoundError:pass
