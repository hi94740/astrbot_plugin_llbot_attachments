"""Standalone, bounded workspace I/O and OneBot transport."""
import asyncio
import base64
import hashlib
import ipaddress
import os
import re
import socket
import stat
from pathlib import Path
from urllib.parse import urlsplit, urljoin

ORIGIN = re.compile(r"([A-Za-z0-9._-]+):(GroupMessage|FriendMessage):([0-9]+)\Z")
MAX_BYTES = 16 * 1024 * 1024

def session_parts(origin):
    match = ORIGIN.fullmatch(str(origin))
    if not match:
        raise ValueError("Unsupported session")
    return match.groups()

def workspace(root, origin):
    session_parts(origin)
    root = Path(root).resolve(strict=True)
    return root / str(origin).replace(":", "_")

def safe_name(value):
    if not isinstance(value, str):
        raise ValueError("Missing filename")
    if not value or value in (".", "..") or len(value.encode("utf-8")) > 180 or any(c in value for c in "/\\\0") or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid filename")
    return value

def _relative(root, value):
    if not isinstance(value, str) or not value or "\0" in value or "://" in value:
        raise ValueError("Only workspace file paths are supported")
    p = Path(value)
    if p.is_absolute():
        p = p.relative_to(root)
    if not p.parts or any(part in ("..", ".") for part in p.parts):
        raise ValueError("Path outside workspace")
    return p

def _directory(path):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

def read_workspace(root, value, maximum):
    """Open each component relative to a directory fd, never follow symlinks."""
    root = Path(root)
    parts = _relative(root, value).parts
    fd = _directory(root)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        f = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(f, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > maximum:
                raise ValueError("File not regular, linked or exceeds limit")
            data = stream.read(maximum + 1)
            if len(data) > maximum or len(data) != st.st_size:
                raise ValueError("File changed or exceeds limit")
        return data, safe_name(parts[-1])
    finally:
        os.close(fd)

async def send_file(bot, root, origin, path, name, maximum, self_id):
    _, kind, target = session_parts(origin)
    if not str(self_id).isdigit():
        raise ValueError("Missing OneBot account identity")
    data, filename = await asyncio.to_thread(read_workspace, root, path, maximum)
    name = safe_name(name or filename)
    action, field = ("upload_group_file", "group_id") if kind == "GroupMessage" else ("upload_private_file", "user_id")
    # LLBot uri2local writes base64 to its own temporary directory. No shared mount.
    # No retry: a server timeout may occur after actual upload.
    encoded = await asyncio.to_thread(lambda: base64.b64encode(data).decode("ascii"))
    try:
        result = await bot.call_action(action, **{field: int(target), "file": "base64://" + encoded, "name": name, "self_id": int(self_id)})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise RuntimeError(f"LLBot file action failed or outcome uncertain ({type(exc).__name__}); inspect destination before retrying") from None
    if not isinstance(result, dict) or not isinstance(result.get("file_id"), str) or not result["file_id"]:
        raise RuntimeError("Upload outcome unconfirmed; inspect destination before retrying")
    return {"file_id": result["file_id"], "name": name, "size": len(data)}

def approved_url(url, domains):
    p = urlsplit(url)
    h = (p.hostname or "").lower().rstrip(".")
    if p.scheme != "https" or not h or p.username or p.password or p.port not in (None,443) or not any(h == d or h.endswith("." + d) for d in domains):
        raise ValueError("File URL is not an approved HTTPS CDN")
    return h

async def download_bounded(url, maximum, domains):
    import aiohttp
    from aiohttp.abc import AbstractResolver
    class PublicResolver(AbstractResolver):
        async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
            if not any(host.lower() == d or host.lower().endswith("." + d) for d in domains):
                raise OSError("Unexpected file host")
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
            if not infos or any(not ipaddress.ip_address(x[4][0]).is_global for x in infos):
                raise OSError("Nonpublic file address")
            return [{"hostname":host,"host":x[4][0],"port":port,"family":x[0],"proto":x[2],"flags":socket.AI_NUMERICHOST} for x in infos]
        async def close(self): pass
    timeout = aiohttp.ClientTimeout(total=45, sock_read=15)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver()), timeout=timeout, trust_env=False, auto_decompress=False) as client:
        for _ in range(4):
            approved_url(url, domains)
            async with client.get(url, allow_redirects=False) as response:
                if response.status in (301,302,303,307,308):
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                if response.content_length is not None and response.content_length > maximum:
                    raise ValueError("File exceeds limit")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data)>maximum:
                        raise ValueError("File exceeds limit")
                return bytes(data)
        raise ValueError("Too many redirects")

def cache_name(file_id, name):
    return hashlib.sha256(file_id.encode()).hexdigest()[:24] + "_" + safe_name(name)

def save_received(root, file_id, name, data, maximum):
    if len(data)>maximum:
        raise ValueError("File exceeds limit")
    root = Path(root)
    # Parent is the configured AstrBot workspace root, never user specified.
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    fd = _directory(root)
    try:
        try:
            os.mkdir("attachments", mode=0o700, dir_fd=fd)
        except FileExistsError:
            pass
        sub = os.open("attachments", os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=fd)
        try:
            target = cache_name(file_id, name)
            try:
                out = os.open(target, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, mode=0o600, dir_fd=sub)
            except FileExistsError:
                previous,_ = read_workspace(root, "attachments/"+target, maximum)
                if previous != data:
                    raise ValueError("Conflicting attachment identity")
                return "attachments/"+target, False
            try:
                with os.fdopen(out,"wb") as stream:
                    stream.write(data)
            except BaseException:
                os.unlink(target, dir_fd=sub)
                raise
            return "attachments/"+target, True
        finally:
            os.close(sub)
    finally:
        os.close(fd)
