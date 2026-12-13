"""CAPTCHA solving.

The engagement reality this module exists for: a scoped login form or contact
form puts a picture in front of the operator, and the answer is four characters
of OCR. That is a mechanical step, not a judgement call, and doing it by hand
twenty times in a row is where an engagement loses a day.

Provider chain, tried in order until one returns text:

1. ``hf:<space>`` — a Hugging Face Gradio space. Default is
   ``toandev/OCR-for-Captcha``. The space is public, so this needs no key.
2. ``local`` — ``tesseract`` if the binary is on PATH. Useful offline and as a
   second opinion when the space returns something implausible.

Gradio's HTTP contract is stable enough to speak directly: upload the file,
ask for a call, read the event stream. ``gradio_client`` is used when it is
installed because it handles version drift, but it is not required — a fresh
WSL install has neither the package nor the patience.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Iterable

from . import gate

DEFAULT_HF_SPACE = "toandev/OCR-for-Captcha"

# A CAPTCHA answer is alphanumeric. Anything else is the model thinking out
# loud, and feeding prose into a login form is worse than failing.
_ANSWER = re.compile(r"[A-Za-z0-9]+")

UA = "shellslatee-hunter/1"


class CaptchaError(RuntimeError):
    def __init__(self, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.detail = detail or {}


def _space_base(space: str) -> str:
    """``toandev/OCR-for-Captcha`` -> ``https://toandev-ocr-for-captcha.hf.space``."""
    slug = space.strip().rstrip("/").replace("/", "-").lower()
    if slug.endswith(".hf.space"):
        return "https://" + slug
    return f"https://{slug}.hf.space"


def _normalize(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    # A real answer is short. Two heuristics kill the noise: a token that
    # contains a digit is almost certainly the generated answer, and a
    # space-free single token (letter-only CAPTCHA) is acceptable on its own.
    # Prose like "could not read" has neither, so it is rejected.
    tokens = _ANSWER.findall(text)
    if not tokens:
        return None
    single = text.strip().isalnum()
    candidates = [t for t in tokens if any(ch.isdigit() for ch in t)]
    if not candidates and single and len(tokens) == 1:
        candidates = tokens
    if not candidates:
        return None
    best = max(candidates, key=len)
    return best if 1 <= len(best) <= 16 else None


# ---- Hugging Face Gradio space ---------------------------------------------


def _hf_upload(base: str, image: bytes, filename: str, timeout: float) -> str:
    """Upload a file, return the server-side path Gradio will accept."""
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(filename)[0] or "image/png"
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'.encode()
    body += f"Content-Type: {ctype}\r\n\r\n".encode()
    body += image
    body += f"\r\n--{boundary}--\r\n".encode()

    # Gradio moved this endpoint between versions; try the current one first.
    for path in ("/gradio_api/upload", "/upload"):
        request = urllib.request.Request(
            base + path,
            data=bytes(body),
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": UA},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read() or b"null")
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError):
            continue
        if isinstance(payload, list) and payload and isinstance(payload[0], str):
            return payload[0]
    raise CaptchaError("could not upload the image to the space", {"step": "upload"})


def _hf_api_name(base: str, timeout: float) -> str | None:
    """Pick the endpoint that takes a file. Guessing blind is how this breaks."""
    for path in ("/gradio_api/config", "/config"):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(base + path, headers={"User-Agent": UA}), timeout=timeout
            ) as response:
                config = json.loads(response.read() or b"{}")
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError):
            continue
        dependencies = config.get("dependencies") or []
        for dep in dependencies:
            name = dep.get("api_name")
            if not name or name is False:
                continue
            lowered = str(name).lower()
            if any(word in lowered for word in ("captcha", "ocr", "predict", "solve", "run")):
                return str(name)
        # Fall back to the first exposed endpoint; a single-function space is common.
        for dep in dependencies:
            name = dep.get("api_name")
            if name and name is not False:
                return str(name)
    return None


def _hf_call(base: str, api_name: str, uploaded: str, timeout: float) -> Any:
    payload = {
        "data": [
            {
                "path": uploaded,
                "meta": {"_type": "gradio.FileData"},
                "orig_name": "captcha.png",
            }
        ]
    }
    # Gradio 4.x and 5.x both live under /gradio_api/call; older builds under /call.
    for prefix in ("/gradio_api/call", "/call"):
        url = f"{base}{prefix}/{urllib.parse.quote(api_name)}"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": UA},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                started = json.loads(response.read() or b"{}")
        except (urllib.error.HTTPError, urllib.error.URLError, ValueError):
            continue
        event_id = started.get("event_id")
        if not event_id:
            continue
        # The result arrives as a server-sent event stream.
        stream_url = f"{url}/{event_id}"
        try:
            with urllib.request.urlopen(
                urllib.request.Request(stream_url, headers={"User-Agent": UA}), timeout=timeout
            ) as stream:
                for raw in stream:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if not chunk or chunk == "null":
                        continue
                    try:
                        return json.loads(chunk)
                    except ValueError:
                        continue
        except (urllib.error.HTTPError, urllib.error.URLError):
            continue
    raise CaptchaError("the space did not return a result", {"step": "call"})


def _first_text(payload: Any) -> str | None:
    """Dig the answer out of whatever shape the space replies with."""
    if isinstance(payload, str):
        return _normalize(payload)
    if isinstance(payload, list):
        for item in payload:
            found = _first_text(item)
            if found:
                return found
        return None
    if isinstance(payload, dict):
        for key in ("data", "text", "result", "output", "answer"):
            if key in payload:
                found = _first_text(payload[key])
                if found:
                    return found
        return None
    return None


def solve_hf(image: bytes, space: str = DEFAULT_HF_SPACE, timeout: float = 60.0) -> dict[str, Any]:
    base = _space_base(space)
    started = time.monotonic()

    # Preferred path: the official client, when it is installed.
    client_error: str | None = None
    try:
        from gradio_client import Client, handle_file  # type: ignore

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(image)
            path = tmp.name
        try:
            client = Client(space if not space.startswith("http") else base, verbose=False)
            raw = client.predict(handle_file(path), api_name="/predict")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        text = _first_text(raw)
        if text:
            return {
                "text": text,
                "provider": f"hf:{space}",
                "transport": "gradio_client",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "raw": raw if isinstance(raw, (str, int, float)) else None,
            }
        client_error = "the space returned no usable text"
    except ImportError:
        client_error = "gradio_client not installed"
    except Exception as exc:  # noqa: BLE001 - any client failure falls through
        client_error = f"{type(exc).__name__}: {exc}"

    uploaded = _hf_upload(base, image, "captcha.png", timeout)
    api_name = _hf_api_name(base, timeout)
    if not api_name:
        raise CaptchaError(
            f"could not find an endpoint on the space ({client_error})",
            {"space": space, "client_error": client_error},
        )
    raw = _hf_call(base, api_name, uploaded, timeout)
    text = _first_text(raw)
    if not text:
        raise CaptchaError(
            f"the space returned no usable text ({client_error})",
            {"space": space, "api_name": api_name, "raw": str(raw)[:400]},
        )
    return {
        "text": text,
        "provider": f"hf:{space}",
        "transport": "http",
        "api_name": api_name,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


# ---- local OCR -------------------------------------------------------------


def solve_local(image: bytes, timeout: float = 30.0) -> dict[str, Any]:
    binary = shutil.which("tesseract")
    if not binary:
        raise CaptchaError("tesseract is not installed", {"provider": "local"})
    started = time.monotonic()
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp.write(image)
        path = tmp.name
    try:
        # --psm 8 is "single word": CAPTCHAs are not paragraphs, and the default
        # page segmentation mangles spaced-out characters.
        proc = subprocess.run(
            [binary, path, "stdout", "--psm", "8", "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    text = _normalize(proc.stdout.decode("utf-8", "replace"))
    if not text:
        raise CaptchaError("tesseract found no text", {"provider": "local"})
    return {
        "text": text,
        "provider": "local",
        "transport": "tesseract",
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


# ---- public API ------------------------------------------------------------


def default_providers() -> list[str]:
    """Order matters: the space first, tesseract as the offline second opinion."""
    space = os.environ.get("SHELLSLATEE_CAPTCHA_SPACE") or DEFAULT_HF_SPACE
    providers = [f"hf:{space}"]
    if os.environ.get("SHELLSLATEE_CAPTCHA_EXTRA_SPACES"):
        for extra in os.environ["SHELLSLATEE_CAPTCHA_EXTRA_SPACES"].split(","):
            extra = extra.strip()
            if extra:
                providers.append(f"hf:{extra}")
    providers.append("local")
    return providers


def providers() -> list[dict[str, str]]:
    rows = []
    for entry in default_providers():
        kind, _, value = entry.partition(":")
        rows.append({"provider": entry, "kind": kind, "available": _available(kind, value)})
    return rows


def _available(kind: str, value: str) -> str:
    if kind == "local":
        return "yes" if shutil.which("tesseract") else "no (install tesseract-ocr)"
    if kind == "hf":
        return "yes"  # public space, no key
    return "unknown"


def solve(image: bytes, providers: Iterable[str] | None = None, timeout: float = 60.0) -> dict[str, Any]:
    """Try each provider until one answers. Every failure is kept in the error."""
    errors: list[dict[str, str]] = []
    for entry in providers or default_providers():
        kind, _, value = entry.partition(":")
        try:
            if kind == "hf":
                return solve_hf(image, value or DEFAULT_HF_SPACE, timeout=timeout)
            if kind == "local":
                return solve_local(image, timeout=timeout)
            errors.append({"provider": entry, "error": f"unknown provider kind: {kind}"})
        except CaptchaError as exc:
            errors.append({"provider": entry, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - one provider must not end the chain
            errors.append({"provider": entry, "error": f"{type(exc).__name__}: {exc}"})
    raise CaptchaError("no CAPTCHA provider produced an answer", {"attempts": errors})


def load_image(path: str | Path) -> bytes:
    source = Path(path).expanduser()
    if not source.is_file():
        raise CaptchaError(f"image not found: {path}")
    data = source.read_bytes()
    if not data:
        raise CaptchaError(f"image is empty: {path}")
    if len(data) > 8 * 1024 * 1024:
        raise CaptchaError(f"image is larger than 8 MiB: {path}")
    return data


def solve_vault(
    vault: Path,
    image: bytes,
    *,
    provider: str | None = None,
    timeout: float = 60.0,
    target: str | None = None,
) -> dict[str, Any]:
    """Solve under the gate, so the attempt lands in the ledger like everything else.

    No scope check applies: solving a picture does not touch the target, it sends
    the picture to an OCR service. ``target`` is recorded for context only.
    """
    chain = [provider] if provider else default_providers()

    def run() -> dict[str, Any]:
        return solve(image, chain, timeout=timeout)

    result = gate.execute(
        vault,
        action="captcha.solve",
        phase="recon",
        function=run,
        target=None,  # deliberately unscoped: the OCR service is not the target
        inputs={"bytes": len(image), "provider": provider or "chain", "target": target},
        approval_required=False,
        resume_hint="Re-solve the CAPTCHA image once the site is reachable again.",
    )
    solved = dict(result["result"])
    solved["action_id"] = (result.get("entry") or {}).get("action_id")
    return solved


def b64(image: bytes) -> str:
    """For clients that would rather paste than upload."""
    return base64.b64encode(image).decode()


def from_b64(payload: str) -> bytes:
    raw = payload.split(",", 1)[-1]  # tolerate a data: URI prefix
    try:
        return base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise CaptchaError(f"not valid base64: {exc}") from exc
