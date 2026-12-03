from __future__ import annotations

import asyncio
import base64
import io
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path

import aiohttp
from astrbot.api import logger

from .io_guard import read_response_bounded, sniff_known_raster_mime
from .parsers.base import DEFAULT_BROWSER_UA

S1_EMOTICON_RELEASE_TAG = "r5.13"
S1_EMOTICON_ZIP_URL = f"https://github.com/kawaiidora/s1emoticon/releases/download/{S1_EMOTICON_RELEASE_TAG}/R5.13.zip"

# Zip 包与单文件安全上限（R5.13.zip 实际约 2.1MB）
MAX_EMOTICON_ZIP_BYTES = 15 * 1024 * 1024
MAX_SINGLE_EMOTICON_BYTES = 512 * 1024
MAX_TOTAL_EXTRACTED_BYTES = 20 * 1024 * 1024
DOWNLOAD_FAIL_COOLDOWN_SECONDS = 300.0

S1_PACK_NAMES = frozenset(
    {
        "face2017",
        "carton2017",
        "animal2017",
        "device2017",
        "goose2017",
        "bundam2017",
    }
)

SMILEY_URL_PACK_RE = re.compile(
    r"/smiley/(face2017|carton2017|animal2017|device2017|goose2017|bundam2017)/([0-9]{1,4})\.(png|gif|webp|jpg)",
    re.IGNORECASE,
)

ZIP_ENTRY_PACK_RE = re.compile(
    r"(face2017|carton2017|animal2017|device2017|goose2017|bundam2017)/([0-9]{1,4})\.(png|gif)$",
    re.IGNORECASE,
)


def parse_s1_smiley_url(url: str) -> tuple[str, str, str] | None:
    """从 Stage1st 表情 URL 提取 `(pack_dir, code, ext)`，非麻将脸系列返回 None。"""
    if not url:
        return None
    m = SMILEY_URL_PACK_RE.search(url)
    if not m:
        return None
    return m.group(1).lower(), m.group(2), m.group(3).lower()


def _extract_zip_bytes_to_dir(zip_bytes: bytes, target_dir: Path, marker_name: str) -> int:
    """在线程中校验并安全解压 kawaiidora/s1emoticon 发行包至目标目录，返回写入表情总数。"""
    uniq_tag = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
    staging_dir = target_dir.parent / f".{target_dir.name}_staging_{uniq_tag}"
    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        candidates: dict[tuple[str, str], tuple[str, bytes]] = {}
        # 先导入主包、再导入增补包，使增补包自动覆盖同编号旧文件
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            infos = sorted(
                zf.infolist(),
                key=lambda item: (1 if "增补" in item.filename else 0, item.filename),
            )
            for info in infos:
                if info.is_dir() or info.file_size <= 0:
                    continue
                if info.file_size > MAX_SINGLE_EMOTICON_BYTES:
                    continue
                norm_name = info.filename.replace("\\", "/")
                if "without prefix" not in norm_name.lower():
                    continue
                m = ZIP_ENTRY_PACK_RE.search(norm_name)
                if not m:
                    continue
                pack = m.group(1).lower()
                raw_code = m.group(2)
                ext = m.group(3).lower()
                if pack not in S1_PACK_NAMES or not raw_code.isdigit():
                    continue
                data = zf.read(info)
                if not data or len(data) > MAX_SINGLE_EMOTICON_BYTES:
                    continue
                mime = sniff_known_raster_mime(data[:16])
                if mime not in {"image/png", "image/gif"}:
                    continue
                actual_ext = "gif" if mime == "image/gif" else "png"
                code_padded = f"{int(raw_code):03d}" if len(raw_code) <= 3 else raw_code
                candidates[(pack, code_padded)] = (actual_ext, data)
                if raw_code != code_padded:
                    candidates[(pack, raw_code)] = (actual_ext, data)

        if not candidates:
            raise ValueError("压缩包中未找到有效的 Stage1st 麻将脸表情资源")

        total_written = 0
        written_count = 0
        for (pack, code), (ext, content) in candidates.items():
            total_written += len(content)
            if total_written > MAX_TOTAL_EXTRACTED_BYTES:
                raise ValueError("解压表情总大小超出安全上限")
            pack_dir = staging_dir / pack
            pack_dir.mkdir(parents=True, exist_ok=True)
            out_file = pack_dir / f"{code}.{ext}"
            out_file.write_bytes(content)
            written_count += 1

        (staging_dir / marker_name).write_text(S1_EMOTICON_RELEASE_TAG, encoding="utf-8")

        target_dir.parent.mkdir(parents=True, exist_ok=True)
        backup_dir = target_dir.parent / f".{target_dir.name}_old_{uniq_tag}"
        shutil.rmtree(backup_dir, ignore_errors=True)
        if target_dir.exists():
            os.replace(target_dir, backup_dir)
        os.replace(staging_dir, target_dir)
        shutil.rmtree(backup_dir, ignore_errors=True)
        return written_count
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


class S1EmoticonManager:
    """按需从 kawaiidora/s1emoticon 拉取并本地持久化缓存 Stage1st 麻将脸表情包。"""

    MARKER_FILENAME = f".ready_{S1_EMOTICON_RELEASE_TAG.replace('.', '_')}"

    def __init__(
        self,
        data_dir: Path | None,
        *,
        zip_url: str = S1_EMOTICON_ZIP_URL,
    ) -> None:
        self._root_dir: Path | None = (data_dir / "s1_emoticons") if data_dir is not None else None
        self._zip_url = zip_url
        self._init_lock = asyncio.Lock()
        self._last_fail_ts: float = 0.0
        self._mem_uri_cache: dict[tuple[str, str], str] = {}

    def _is_ready_on_disk(self) -> bool:
        if self._root_dir is None:
            return False
        return (self._root_dir / self.MARKER_FILENAME).is_file()

    async def ensure_ready(self, session: aiohttp.ClientSession | None) -> bool:
        """确保本地表情目录已就绪；若尚未下载则异步拉取一次发行包解压落盘。"""
        if self._root_dir is None:
            return False
        if self._is_ready_on_disk():
            return True
        if session is None:
            return False

        now = time.monotonic()
        if (now - self._last_fail_ts) < DOWNLOAD_FAIL_COOLDOWN_SECONDS:
            return False

        async with self._init_lock:
            if self._is_ready_on_disk():
                return True
            now = time.monotonic()
            if (now - self._last_fail_ts) < DOWNLOAD_FAIL_COOLDOWN_SECONDS:
                return False

            logger.info(
                f"Stage1st 麻将脸本地缓存尚未初始化，正在从 kawaiidora/s1emoticon ({S1_EMOTICON_RELEASE_TAG}) 下载表情包..."
            )
            timeout = aiohttp.ClientTimeout(total=45, connect=8, sock_connect=8, sock_read=25)
            try:
                async with session.get(
                    self._zip_url,
                    headers={"User-Agent": DEFAULT_BROWSER_UA},
                    timeout=timeout,
                    allow_redirects=True,
                ) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    zip_bytes = await read_response_bounded(resp, max_bytes=MAX_EMOTICON_ZIP_BYTES)

                count = await asyncio.to_thread(
                    _extract_zip_bytes_to_dir,
                    zip_bytes,
                    self._root_dir,
                    self.MARKER_FILENAME,
                )
                logger.info(f"Stage1st 麻将脸表情包初始化完成，共缓存 {count} 个表情文件。")
                return True
            except Exception as e:
                self._last_fail_ts = time.monotonic()
                logger.warning(
                    f"下载或解压 kawaiidora/s1emoticon 麻将脸表情包失败，将暂退回在线/文本模式: {e}"
                )
                return False

    def _read_local_data_uri_sync(self, pack: str, code: str, preferred_ext: str) -> str | None:
        if self._root_dir is None:
            return None
        pack_dir = self._root_dir / pack
        if not pack_dir.is_dir():
            return None

        code_candidates = [code]
        if code.isdigit():
            padded = f"{int(code):03d}"
            if padded not in code_candidates:
                code_candidates.append(padded)

        ext_order = ["gif", "png"] if preferred_ext == "gif" else ["png", "gif"]
        for c_val in code_candidates:
            for ext in ext_order:
                fpath = pack_dir / f"{c_val}.{ext}"
                if fpath.is_file():
                    raw = fpath.read_bytes()
                    if not raw:
                        continue
                    mime = "image/gif" if ext == "gif" else "image/png"
                    b64 = base64.b64encode(raw).decode("ascii")
                    return f"data:{mime};base64,{b64}"
        return None

    async def resolve_smiley_data_uri(
        self,
        url: str,
        session: aiohttp.ClientSession | None = None,
    ) -> str | None:
        """若 URL 属于 Stage1st 麻将脸系列，直接从本地缓存读取并返回 Base64 Data URI。"""
        parsed = parse_s1_smiley_url(url)
        if parsed is None or self._root_dir is None:
            return None

        pack, code, preferred_ext = parsed
        norm_code = f"{int(code):03d}" if code.isdigit() and len(code) <= 3 else code
        cache_key = (pack, norm_code)
        cached = self._mem_uri_cache.get(cache_key)
        if cached:
            return cached

        ready = await self.ensure_ready(session)
        if not ready:
            return None

        uri = await asyncio.to_thread(
            self._read_local_data_uri_sync, pack, norm_code, preferred_ext
        )
        if uri:
            # 单张麻将脸仅约 0.5~2KB，做上限 256 个的轻量字典缓存避免重复磁盘读取
            if len(self._mem_uri_cache) >= 256:
                self._mem_uri_cache.clear()
            self._mem_uri_cache[cache_key] = uri
        return uri
