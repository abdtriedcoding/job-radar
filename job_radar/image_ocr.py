"""Zero-cost offline OCR helper using native Windows.Media.Ocr (no pip/API dependencies).

Used by ``linkedin_posts_connector`` to extract recruiter/HR emails embedded inside
LinkedIn hiring-flyer images when no email appears in the post caption text.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable

import requests

log = logging.getLogger(__name__)

_SKIP_IMG_SUBSTRINGS = (
    "profile-displayphoto",
    "company-logo",
    "group-logo",
    "school-logo",
    "static.licdn.com",
    "shrink_100",
    "shrink_200",
    "emoji",
    "data:image/",
    ".svg",
    ".gif",
)

_MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB safety cap
_MIN_IMAGE_BYTES = 3_000  # skip tiny icons/placeholders

# Windows PowerShell script invoking native Windows.Media.Ocr.OcrEngine on image files
_WIN_OCR_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
[void][Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
  $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $asTask.Invoke($null, @($WinRtTask))
  $netTask.Wait(-1) | Out-Null
  $netTask.Result
}

$lang = New-Object Windows.Globalization.Language('en-US')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (-not $engine) {
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if (-not $engine) {
  Write-Output '{}'
  exit 0
}

$paths = Get-Content -Raw -Encoding UTF8 $args[0] | ConvertFrom-Json
$results = @{}
foreach ($p in $paths) {
  try {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $results[$p] = [string]$ocr.Text
    $stream.Dispose()
  } catch {
    $results[$p] = ''
  }
}
$results | ConvertTo-Json -Compress -Depth 3
"""


def filter_post_image_urls(urls: Iterable[str], *, max_images: int = 2) -> list[str]:
    """Keep only plausible hiring-flyer content images, skipping avatars/logos/icons."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in urls or ():
        u = (raw or "").strip()
        if not u.startswith(("http://", "https://")) or u in seen:
            continue
        low = u.lower()
        if any(bad in low for bad in _SKIP_IMG_SUBSTRINGS):
            continue
        seen.add(u)
        cleaned.append(u)
        if len(cleaned) >= max_images:
            break
    return cleaned


def normalize_ocr_email_text(text: str) -> str:
    """Fix minor OCR spacing artifacts around '@' and '.' without inventing characters."""
    s = text or ""
    # Collapse spaces around '@' inside email-like tokens: "hr @ company.com" -> "hr@company.com"
    s = re.sub(r"([A-Za-z0-9._%+-])\s+@\s+([A-Za-z0-9-])", r"\1@\2", s)
    s = re.sub(r"([A-Za-z0-9._%+-])\s+@([A-Za-z0-9-])", r"\1@\2", s)
    s = re.sub(r"([A-Za-z0-9._%+-])@\s+([A-Za-z0-9-])", r"\1@\2", s)
    # Collapse spaces before/after dot in common domain endings: "company . com" -> "company.com"
    s = re.sub(
        r"(@[A-Za-z0-9-]+)\s*\.\s*(com|io|ai|in|co|org|net|dev|tech|app|uk|de|nl|eu|xyz|work)\b",
        r"\1.\2",
        s,
        flags=re.IGNORECASE,
    )
    return s


def run_windows_ocr(image_paths: list[Path], *, timeout: float = 20.0) -> dict[str, str]:
    """Run native Windows.Media.Ocr across local image files in a single PowerShell call."""
    if os.name != "nt" or not image_paths:
        return {}
    str_paths = [str(p.resolve()) for p in image_paths if p.exists()]
    if not str_paths:
        return {}

    with tempfile.TemporaryDirectory(prefix="jr_ocr_") as td:
        list_file = Path(td) / "images.json"
        ps_file = Path(td) / "ocr.ps1"
        list_file.write_text(json.dumps(str_paths), encoding="utf-8")
        ps_file.write_text(_WIN_OCR_PS, encoding="utf-8")
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps_file),
                    str(list_file),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                log.debug("windows ocr failed rc=%s stderr=%s", proc.returncode, (proc.stderr or "")[:200])
                return {}
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            return {str(k): str(v or "") for k, v in (data or {}).items()} if isinstance(data, dict) else {}
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as exc:
            log.debug("windows ocr error: %s", exc)
            return {}


def extract_text_from_image_urls(
    urls: Iterable[str],
    *,
    max_images: int = 2,
    timeout: float = 6.0,
) -> str:
    """Download LinkedIn post content images transiently and extract text via native Windows OCR."""
    if os.name != "nt":
        return ""
    targets = filter_post_image_urls(urls, max_images=max_images)
    if not targets:
        return ""

    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
    )

    chunks: list[str] = []
    with tempfile.TemporaryDirectory(prefix="jr_ocr_dl_") as td:
        saved: list[Path] = []
        for idx, url in enumerate(targets):
            try:
                resp = sess.get(url, timeout=timeout, stream=True)
                if resp.status_code != 200:
                    continue
                ct = (resp.headers.get("Content-Type") or "").lower()
                if "image/" not in ct or "svg" in ct or "gif" in ct:
                    continue
                ext = ".png" if "png" in ct else (".webp" if "webp" in ct else ".jpg")
                data = resp.content[: _MAX_IMAGE_BYTES + 1]
                if len(data) < _MIN_IMAGE_BYTES or len(data) > _MAX_IMAGE_BYTES:
                    continue
                fpath = Path(td) / f"img_{idx}{ext}"
                fpath.write_bytes(data)
                saved.append(fpath)
            except requests.RequestException:
                continue

        if not saved:
            return ""

        ocr_map = run_windows_ocr(saved)
        for p in saved:
            txt = (ocr_map.get(str(p.resolve())) or "").strip()
            if txt:
                chunks.append(txt)

    return "\n".join(chunks)
