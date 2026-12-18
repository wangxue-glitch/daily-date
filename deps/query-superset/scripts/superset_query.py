from __future__ import annotations

import argparse
import csv
import ctypes
import getpass
import hashlib
import json
import os
import random
import re
import string
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlparse

import requests
from ctypes import wintypes


APP_NAME = "query-superset"
DEFAULT_QUERY_TIMEOUT = 300
DEFAULT_SESSION_HOURS = 12
DEFAULT_TRANSIENT_RETRIES = 1
USER_AGENT = "query-superset/1.0 (Windows; read-only SQL Lab client)"
BLOCKED_KEYWORDS = {
    "ALTER", "CALL", "CREATE", "DELETE", "DROP", "GRANT", "INSERT",
    "MERGE", "OPTIMIZE", "REFRESH", "REVOKE", "SET", "TRUNCATE",
    "UPDATE", "USE",
}


def _state_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".local" / "share") / APP_NAME


def _profile_path() -> Path:
    return _state_root() / "profile.json"


def _credential_path() -> Path:
    return _state_root() / "credential.dpapi"


def _session_path() -> Path:
    return _state_root() / "session.dpapi"


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _require_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("This skill currently supports Windows only.")


def _blob_from_bytes(data: bytes) -> tuple[DATA_BLOB, ctypes.Array[Any]]:
    buffer = ctypes.create_string_buffer(data)
    blob = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def dpapi_protect(data: bytes) -> bytes:
    _require_windows()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buffer = _blob_from_bytes(data)
    out_blob = DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), APP_NAME, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    _require_windows()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buffer = _blob_from_bytes(data)
    out_blob = DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _save_secret(path: Path, data: bytes) -> None:
    _atomic_write(path, dpapi_protect(data))


def _load_secret(path: Path) -> bytes:
    return dpapi_unprotect(path.read_bytes())


@dataclass(frozen=True)
class Profile:
    base_url: str
    username: str
    database_id: str
    schema: str
    sql_editor_id: str = ""
    ca_bundle: str = ""
    query_timeout_seconds: int = DEFAULT_QUERY_TIMEOUT
    session_hours: int = DEFAULT_SESSION_HOURS

    @property
    def tls_verify(self) -> bool | str:
        return self.ca_bundle or True


def _validate_profile(data: dict[str, Any]) -> Profile:
    required = ("base_url", "username", "database_id", "schema")
    missing = [key for key in required if not str(data.get(key, "")).strip()]
    if missing:
        raise RuntimeError("Missing profile fields: " + ", ".join(missing))
    base_url = str(data["base_url"]).strip().rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise RuntimeError("base_url must be a complete HTTPS URL.")
    ca_bundle = str(data.get("ca_bundle", "")).strip()
    if ca_bundle and not Path(ca_bundle).is_file():
        raise RuntimeError(f"Configured CA bundle does not exist: {ca_bundle}")
    timeout = int(data.get("query_timeout_seconds", DEFAULT_QUERY_TIMEOUT))
    session_hours = int(data.get("session_hours", DEFAULT_SESSION_HOURS))
    if timeout < 1 or session_hours < 1:
        raise RuntimeError("Timeout and session lifetime must be positive integers.")
    return Profile(
        base_url=base_url,
        username=str(data["username"]).strip(),
        database_id=str(data["database_id"]).strip(),
        schema=str(data["schema"]).strip(),
        sql_editor_id=str(data.get("sql_editor_id", "")).strip(),
        ca_bundle=ca_bundle,
        query_timeout_seconds=timeout,
        session_hours=session_hours,
    )


def load_profile(path: Optional[Path] = None) -> Profile:
    target = path or _profile_path()
    if not target.exists():
        raise RuntimeError(f"Profile not configured. Run configure first. Expected: {target}")
    return _validate_profile(json.loads(target.read_text(encoding="utf-8")))


def save_profile(profile: Profile, path: Optional[Path] = None) -> Path:
    target = path or _profile_path()
    payload = (json.dumps(asdict(profile), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _atomic_write(target, payload)
    return target


def _extract_csrf_token(html: str) -> str:
    for pattern in (
        r'name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)',
        r'id=["\']csrf_token["\'][^>]*value=["\']([^"\']+)',
    ):
        match = re.search(pattern, html, re.IGNORECASE | re.DOTALL)
        if match:
            return match.group(1)
    return ""


def _generate_client_id() -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=10))


def _sql_code(sql: str) -> str:
    """Replace strings/comments with spaces while preserving statement punctuation."""
    out: list[str] = []
    i = 0
    state = "code"
    quote = ""
    while i < len(sql):
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < len(sql) else ""
        if state == "code":
            if ch in ("'", '"', "`"):
                state, quote = "quote", ch
                out.append(" ")
            elif ch == "-" and nxt == "-":
                state = "line_comment"
                out.extend((" ", " "))
                i += 1
            elif ch == "/" and nxt == "*":
                state = "block_comment"
                out.extend((" ", " "))
                i += 1
            else:
                out.append(ch)
        elif state == "quote":
            out.append(" ")
            if ch == quote:
                if nxt == quote:
                    out.append(" ")
                    i += 1
                else:
                    state = "code"
            elif ch == "\\" and nxt:
                out.append(" ")
                i += 1
        elif state == "line_comment":
            out.append("\n" if ch in "\r\n" else " ")
            if ch in "\r\n":
                state = "code"
        else:
            out.append(" ")
            if ch == "*" and nxt == "/":
                out.append(" ")
                i += 1
                state = "code"
        i += 1
    if state in {"quote", "block_comment"}:
        raise ValueError("SQL contains an unterminated string or block comment.")
    return "".join(out)


def validate_readonly_sql(sql: str) -> str:
    sql = sql.lstrip("\ufeff").strip()
    if not sql:
        raise ValueError("SQL is empty.")
    code = _sql_code(sql)
    semicolons = [m.start() for m in re.finditer(";", code)]
    if semicolons:
        if len(semicolons) != 1 or code[semicolons[0] + 1 :].strip():
            raise ValueError("Submit exactly one SQL statement; multi-statement SQL is blocked.")
        sql = sql[: semicolons[0]].rstrip()
        code = code[: semicolons[0]]
    words = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", code.upper())
    if not words:
        raise ValueError("No SQL keyword was found.")
    if words[0] in {"SHOW", "DESCRIBE", "DESC"}:
        raise ValueError("SHOW/DESCRIBE are blocked by this Superset connection; query information_schema instead.")
    if words[0] not in {"SELECT", "WITH", "EXPLAIN"}:
        raise ValueError("Only SELECT, WITH ... SELECT, or EXPLAIN SELECT is allowed.")
    blocked = sorted(set(words) & BLOCKED_KEYWORDS)
    if blocked:
        raise ValueError("Write or administration keyword blocked: " + ", ".join(blocked))
    if words[0] == "WITH" and "SELECT" not in words:
        raise ValueError("WITH must lead to a read-only SELECT.")
    if words[0] == "EXPLAIN" and not ({"SELECT", "WITH"} & set(words[1:])):
        raise ValueError("EXPLAIN must describe a SELECT query.")
    return sql


@dataclass
class ErrorInfo:
    category: str
    message: str
    query_id: Any = None
    status_code: Optional[int] = None
    retryable: bool = False
    details: Any = None


class SupersetError(RuntimeError):
    def __init__(self, info: ErrorInfo):
        super().__init__(info.message)
        self.info = info


class SupersetSQLError(SupersetError):
    pass


class SupersetServerError(SupersetError):
    pass


def _error_message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        error = payload.get("error") or payload.get("message")
        if isinstance(error, str):
            return error.strip()
        if error is not None:
            return json.dumps(error, ensure_ascii=False)
    return fallback.strip()


def classify_error(status_code: int, payload: Any, fallback: str = "") -> ErrorInfo:
    message = _error_message(payload, fallback or f"HTTP {status_code}")
    lower = message.lower()
    query_id = payload.get("query_id") if isinstance(payload, dict) else None
    details = payload if isinstance(payload, dict) else fallback[:1000]
    if "only select statements are allowed" in lower or "not allowed against this database" in lower:
        return ErrorInfo("policy", message, query_id, status_code, False, details)
    if any(
        x in lower
        for x in (
            "access denied",
            "permission denied",
            "not authorized",
            "do not have permission",
            "you do not have permission",
        )
    ):
        return ErrorInfo("permission", message, query_id, status_code, False, details)
    if status_code in {401, 403} or "redirected to login" in lower or "login required" in lower:
        return ErrorInfo("auth", message, query_id, status_code, False, details)
    if any(x in lower for x in ("does not exist", "cannot be resolved", "not found", "unknown column", "unknown table")):
        return ErrorInfo("object", message, query_id, status_code, False, details)
    if any(x in lower for x in ("exceeded", "out of memory", "memory limit", "insufficient resources")):
        return ErrorInfo("resource", message, query_id, status_code, False, details)
    if any(x in lower for x in ("syntax", "mismatched input", "line ")):
        return ErrorInfo("sql", message, query_id, status_code, False, details)
    if "timed out" in lower or "timeout" in lower:
        return ErrorInfo("timeout", message, query_id, status_code, False, details)
    retryable = status_code in {429, 502, 503, 504}
    return ErrorInfo("server", message, query_id, status_code, retryable, details)


def _is_login_response(response: requests.Response, payload: Any) -> bool:
    if "login" in response.url.lower():
        return True
    content_type = response.headers.get("content-type", "").lower()
    return not isinstance(payload, (dict, list)) and "html" in content_type and "login" in response.text[:2000].lower()


def _response_payload(response: requests.Response) -> Any:
    try:
        return response.json()
    except (requests.exceptions.JSONDecodeError, json.JSONDecodeError, ValueError):
        return None


class SupersetClient:
    def __init__(
        self,
        profile: Optional[Profile] = None,
        password_loader: Optional[Callable[[], str]] = None,
        *,
        session_path: Optional[Path] = None,
        database_id: Optional[str | int] = None,
        schema: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        selected_profile = profile or load_profile()
        overrides: dict[str, Any] = {}
        if database_id is not None:
            overrides["database_id"] = str(database_id)
        if schema is not None:
            overrides["schema"] = schema
        if timeout is not None:
            overrides["query_timeout_seconds"] = int(timeout)
        self.profile = replace(selected_profile, **overrides) if overrides else selected_profile
        self._password_loader = password_loader or self._default_password_loader
        self._session_path = session_path or _session_path()
        self._session: Optional[requests.Session] = None
        self._csrf_token = ""
        self._session_source = "none"
        self.last_result: dict[str, Any] = {}

    @staticmethod
    def _default_password_loader() -> str:
        if not _credential_path().exists():
            raise SupersetError(ErrorInfo("auth", "Credential not configured. Run auth first."))
        return _load_secret(_credential_path()).decode("utf-8")

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        session.verify = self.profile.tls_verify
        session.headers.update({"User-Agent": USER_AGENT})
        return session

    def _load_cached_session(self) -> bool:
        if not self._session_path.exists():
            return False
        try:
            saved = json.loads(_load_secret(self._session_path).decode("utf-8"))
            age = time.time() - float(saved["saved_at"])
            if age < 0 or age > self.profile.session_hours * 3600:
                self._session_path.unlink(missing_ok=True)
                return False
            session = self._new_session()
            for cookie in saved.get("cookies", []):
                session.cookies.set(
                    cookie["name"], cookie["value"], domain=cookie.get("domain") or None,
                    path=cookie.get("path") or "/", secure=bool(cookie.get("secure")),
                    expires=cookie.get("expires"),
                )
            self._session = session
            self._csrf_token = str(saved["csrf_token"])
            self._session_source = "cache"
            return bool(self._csrf_token and len(session.cookies))
        except Exception:
            self._session_path.unlink(missing_ok=True)
            self._session = None
            self._csrf_token = ""
            return False

    def _save_cached_session(self) -> None:
        if not self._session or not self._csrf_token:
            return
        cookies = []
        for cookie in self._session.cookies:
            cookies.append({
                "name": cookie.name, "value": cookie.value, "domain": cookie.domain,
                "path": cookie.path, "secure": bool(cookie.secure), "expires": cookie.expires,
            })
        data = {"saved_at": time.time(), "csrf_token": self._csrf_token, "cookies": cookies}
        _save_secret(self._session_path, json.dumps(data).encode("utf-8"))

    def _login(self) -> None:
        password = self._password_loader()
        if not password:
            raise SupersetError(ErrorInfo("auth", "Empty Superset password."))
        session = self._new_session()
        try:
            login_page = session.get(self.profile.base_url + "/login/", timeout=(15, 30))
            login_page.raise_for_status()
            csrf = _extract_csrf_token(login_page.text)
            if not csrf:
                raise SupersetServerError(ErrorInfo("server", "Could not find the login CSRF token."))
            response = session.post(
                self.profile.base_url + "/login/",
                data={"username": self.profile.username, "password": password, "csrf_token": csrf},
                headers={"Referer": self.profile.base_url + "/login/", "Origin": self.profile.base_url},
                timeout=(15, 30), allow_redirects=False,
            )
            has_session = "session" in session.cookies
            if not ((response.status_code == 302 or response.status_code >= 500) and has_session):
                raise SupersetError(ErrorInfo("auth", f"Login failed: HTTP {response.status_code}."))
            sql_lab = session.get(self.profile.base_url + "/superset/sqllab", timeout=(15, 30))
            if "login" in sql_lab.url.lower():
                raise SupersetError(ErrorInfo("auth", "Superset did not accept the saved credential."))
            csrf = _extract_csrf_token(sql_lab.text)
            if not csrf:
                raise SupersetServerError(ErrorInfo("server", "Could not find the SQL Lab CSRF token."))
        except requests.exceptions.SSLError as exc:
            raise SupersetServerError(ErrorInfo("network", "TLS certificate verification failed. Configure the company CA bundle if required.", details=str(exc))) from exc
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise SupersetServerError(ErrorInfo("network", "Could not connect to Superset. Check the company network/access client.", retryable=True, details=str(exc))) from exc
        self._session = session
        self._csrf_token = csrf
        self._session_source = "login"
        self._save_cached_session()

    def _ensure_session(self) -> None:
        if self._session and self._csrf_token:
            return
        if not self._load_cached_session():
            self._login()

    def _post_query(self, sql: str) -> tuple[requests.Response, Any]:
        assert self._session is not None
        response = self._session.post(
            self.profile.base_url + "/superset/sql_json/",
            data={
                "client_id": _generate_client_id(), "database_id": self.profile.database_id,
                "json": "true", "runAsync": "false", "schema": self.profile.schema,
                "sql": sql, "sql_editor_id": self.profile.sql_editor_id, "tab": "Query",
                "tmp_table_name": "", "select_as_cta": "false", "templateParams": "{}",
            },
            headers={"X-CSRFToken": self._csrf_token, "Referer": self.profile.base_url + "/superset/sqllab/"},
            timeout=(15, self.profile.query_timeout_seconds),
        )
        return response, _response_payload(response)

    def execute(self, sql: str, *, max_retries: int = DEFAULT_TRANSIENT_RETRIES) -> dict[str, Any]:
        sql = validate_readonly_sql(sql)
        max_retries = min(DEFAULT_TRANSIENT_RETRIES, max(0, int(max_retries)))
        relogged = False
        transient_attempt = 0
        started = time.perf_counter()
        while True:
            self._ensure_session()
            try:
                response, payload = self._post_query(sql)
            except requests.Timeout as exc:
                info = ErrorInfo("timeout", f"Query exceeded {self.profile.query_timeout_seconds} seconds.", details=str(exc))
                raise SupersetServerError(info) from exc
            except requests.ConnectionError as exc:
                info = ErrorInfo("network", "Connection to Superset failed.", retryable=True, details=str(exc))
                if transient_attempt < max_retries:
                    transient_attempt += 1
                    time.sleep(transient_attempt)
                    continue
                raise SupersetServerError(info) from exc
            if response.status_code in {401, 403} or _is_login_response(response, payload):
                info = classify_error(response.status_code, payload, response.text[:1000])
                if info.category == "permission":
                    raise SupersetSQLError(info)
                if relogged:
                    raise SupersetError(ErrorInfo("auth", "Superset session is invalid after a fresh login.", status_code=response.status_code))
                self._session_path.unlink(missing_ok=True)
                self._session = None
                self._csrf_token = ""
                self._login()
                relogged = True
                continue
            if response.status_code != 200:
                info = classify_error(response.status_code, payload, response.text[:1000])
                if info.retryable and transient_attempt < max_retries:
                    transient_attempt += 1
                    time.sleep(transient_attempt)
                    continue
                error_type = SupersetSQLError if info.category in {"policy", "sql", "object", "permission", "resource"} else SupersetServerError
                raise error_type(info)
            if not isinstance(payload, (dict, list)):
                raise SupersetServerError(ErrorInfo(
                    "server", "Superset returned a non-JSON response.", status_code=response.status_code,
                    details={"content_type": response.headers.get("content-type", ""), "body_start": response.text[:300]},
                ))
            if isinstance(payload, dict) and payload.get("error"):
                info = classify_error(response.status_code, payload)
                raise SupersetSQLError(info)
            rows = payload.get("data", []) if isinstance(payload, dict) else payload
            if not isinstance(rows, list):
                raise SupersetServerError(ErrorInfo("server", "Superset JSON did not contain a row list.", details=payload))
            columns = payload.get("columns", []) if isinstance(payload, dict) else []
            column_names = []
            for column in columns if isinstance(columns, list) else []:
                column_names.append(str(column.get("name"))) if isinstance(column, dict) else column_names.append(str(column))
            if not column_names and rows and isinstance(rows[0], dict):
                column_names = list(rows[0].keys())
            result = {
                "rows": rows, "columns": column_names,
                "query_id": payload.get("query_id") if isinstance(payload, dict) else None,
                "status": payload.get("status") if isinstance(payload, dict) else "success",
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "session_source": self._session_source,
            }
            self.last_result = result
            return result

    def query(
        self,
        sql: str,
        max_retries: Optional[int] = None,
        timeout: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        original_profile = self.profile
        if timeout is not None:
            self.profile = replace(self.profile, query_timeout_seconds=int(timeout))
        retries = (
            DEFAULT_TRANSIENT_RETRIES
            if max_retries is None
            else min(DEFAULT_TRANSIENT_RETRIES, max(0, int(max_retries) - 1))
        )
        try:
            return self.execute(sql, max_retries=retries)["rows"]
        finally:
            self.profile = original_profile

    def query_df(
        self,
        sql: str,
        to_numeric_cols: Optional[list[str]] = None,
        cache_dir: Optional[Path] = None,
        cache_ttl_hours: Optional[float] = None,
        timeout: Optional[int] = None,
    ):
        import pandas as pd
        del cache_dir, cache_ttl_hours
        frame = pd.DataFrame(self.query(sql, timeout=timeout))
        for column in to_numeric_cols or []:
            if column in frame.columns:
                frame[column] = pd.to_numeric(frame[column], errors="coerce")
        return frame

    def query_dataframe(
        self,
        sql: str,
        csrf_token: Optional[str] = None,
        cookies: Optional[str] = None,
        max_retries: Optional[int] = None,
    ):
        """Compatibility alias; manual browser tokens are deliberately ignored."""
        del csrf_token, cookies
        import pandas as pd
        return pd.DataFrame(self.query(sql, max_retries=max_retries))

    def close(self) -> None:
        if self._session:
            self._session.close()
        self._session = None
        self._csrf_token = ""


_default_client: Optional[SupersetClient] = None


def get_client() -> SupersetClient:
    global _default_client
    if _default_client is None:
        _default_client = SupersetClient()
    return _default_client


def query_hive(sql: str, to_numeric_cols: Optional[list[str]] = None):
    return get_client().query_df(sql, to_numeric_cols)


def query_df(sql: str, **kwargs: Any):
    """Compatibility entry for projects that expect a pandas DataFrame."""
    return get_client().query_df(sql, **kwargs)


def query(
    sql: str,
    cache_dir: Optional[Path] = None,
    cache_ttl_hours: Optional[float] = None,
    timeout: Optional[int] = None,
):
    """Compatibility entry; old implicit Parquet cache arguments are intentionally ignored."""
    return get_client().query_df(
        sql, cache_dir=cache_dir, cache_ttl_hours=cache_ttl_hours, timeout=timeout
    )


def query_superset(sql: str, max_retries: int = 2) -> list[dict[str, Any]]:
    """Compatibility entry for the removed Playwright implementation."""
    return get_client().query(sql, max_retries=min(2, max_retries))


def execute_superset_query(
    sql_query: Optional[str] = None,
    database_id: Optional[str | int] = None,
    schema: Optional[str] = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """Compatibility entry for old raw-HTTP callers, without cookies or browser tokens."""
    if not sql_query:
        raise ValueError("sql_query is required.")
    client = SupersetClient(database_id=database_id, schema=schema)
    result = client.execute(sql_query)
    return {
        "data": result["rows"], "columns": result["columns"],
        "query_id": result.get("query_id"), "status": result.get("status"),
    }


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def _result_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_csv(path: Path, rows: list[Any], columns: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    column_list = list(columns)
    if not column_list and rows and isinstance(rows[0], dict):
        column_list = list(rows[0].keys())
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        if rows and not isinstance(rows[0], dict):
            writer = csv.writer(handle)
            writer.writerow(["value"])
            writer.writerows([[_json_safe(row)] for row in rows])
            return
        writer = csv.DictWriter(handle, fieldnames=column_list, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _json_safe(value) for key, value in row.items()})


def save_run(sql: str, result: dict[str, Any], output: Optional[Path] = None) -> dict[str, str]:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    sql_hash = hashlib.sha256(sql.encode("utf-8")).hexdigest()
    run_id = f"{stamp}-{sql_hash[:8]}"
    run_dir = _state_root() / "runs" / run_id
    result_path = output.resolve() if output else run_dir / "result.csv"
    run_dir.mkdir(parents=True, exist_ok=True)
    query_path = run_dir / "query.sql"
    manifest_path = run_dir / "manifest.json"
    query_path.write_text(sql.rstrip() + "\n", encoding="utf-8")
    _write_csv(result_path, result["rows"], result["columns"])
    profile = load_profile()
    manifest = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "base_url": profile.base_url,
        "database_id": profile.database_id,
        "schema": profile.schema,
        "query_id": result.get("query_id"),
        "status": result.get("status"),
        "elapsed_seconds": result.get("elapsed_seconds"),
        "session_source": result.get("session_source"),
        "row_count": len(result["rows"]),
        "columns": result["columns"],
        "sql_sha256": sql_hash,
        "result_sha256": _result_hash(result_path),
        "query_path": str(query_path),
        "result_path": str(result_path),
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"run_dir": str(run_dir), "result_path": str(result_path), "manifest_path": str(manifest_path)}


def _prompt(label: str, current: str = "", *, required: bool = True) -> str:
    suffix = f" [{current}]" if current else ""
    value = input(f"{label}{suffix}: ").strip()
    value = value or current
    if required and not value:
        raise SystemExit(f"{label} is required.")
    return value


def command_configure(args: argparse.Namespace) -> int:
    current: dict[str, Any] = {}
    if _profile_path().exists():
        current = asdict(load_profile())
    interactive = not all((args.base_url, args.username, args.database_id, args.schema))
    data = {
        "base_url": args.base_url or (None if interactive else current.get("base_url")),
        "username": args.username or (None if interactive else current.get("username")),
        "database_id": args.database_id or (None if interactive else current.get("database_id")),
        "schema": args.schema or (None if interactive else current.get("schema")),
        "sql_editor_id": args.sql_editor_id if args.sql_editor_id is not None else current.get("sql_editor_id", ""),
        "ca_bundle": args.ca_bundle if args.ca_bundle is not None else current.get("ca_bundle", ""),
        "query_timeout_seconds": args.query_timeout or current.get("query_timeout_seconds", DEFAULT_QUERY_TIMEOUT),
        "session_hours": args.session_hours or current.get("session_hours", DEFAULT_SESSION_HOURS),
    }
    if interactive:
        data["base_url"] = args.base_url or _prompt("Superset HTTPS URL", str(current.get("base_url", "")))
        data["username"] = args.username or _prompt("Username", str(current.get("username", "")))
        data["database_id"] = args.database_id or _prompt("SQL Lab database ID", str(current.get("database_id", "")))
        data["schema"] = args.schema or _prompt("Default schema", str(current.get("schema", "")))
        if args.sql_editor_id is None:
            data["sql_editor_id"] = _prompt("SQL editor ID (optional)", str(current.get("sql_editor_id", "")), required=False)
        if args.ca_bundle is None:
            data["ca_bundle"] = _prompt("Company CA bundle path (optional)", str(current.get("ca_bundle", "")), required=False)
    target = save_profile(_validate_profile(data))
    _session_path().unlink(missing_ok=True)
    print(json.dumps({"ok": True, "profile_path": str(target), "tls_verification": True}, ensure_ascii=False))
    return 0


def command_auth(_args: argparse.Namespace) -> int:
    load_profile()
    password = getpass.getpass("Superset password: ")
    confirm = getpass.getpass("Confirm Superset password: ")
    if not password or password != confirm:
        raise SystemExit("Passwords were empty or did not match. Nothing was saved.")
    _save_secret(_credential_path(), password.encode("utf-8"))
    _session_path().unlink(missing_ok=True)
    print(json.dumps({"ok": True, "credential_path": str(_credential_path()), "secret_printed": False}, ensure_ascii=False))
    return 0


def command_status(_args: argparse.Namespace) -> int:
    profile_exists = _profile_path().exists()
    payload: dict[str, Any] = {
        "windows": os.name == "nt", "python": sys.version.split()[0],
        "requests": requests.__version__, "state_root": str(_state_root()),
        "profile_configured": profile_exists, "credential_configured": _credential_path().exists(),
        "cached_session_present": _session_path().exists(), "tls_verification": True,
    }
    if profile_exists:
        profile = load_profile()
        payload["profile"] = {
            "base_url": profile.base_url, "username": profile.username,
            "database_id": profile.database_id, "schema": profile.schema,
            "ca_bundle_configured": bool(profile.ca_bundle),
        }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if profile_exists and payload["credential_configured"] and payload["windows"] else 2


def command_run(args: argparse.Namespace) -> int:
    if bool(args.sql) == bool(args.sql_file):
        raise SystemExit("Provide exactly one of --sql or --sql-file.")
    sql = args.sql if args.sql else args.sql_file.read_text(encoding="utf-8-sig")
    sql = validate_readonly_sql(sql)
    client = SupersetClient()
    result = client.execute(sql, max_retries=args.transient_retries)
    paths = {} if args.no_save else save_run(sql, result, args.output)
    preview_count = max(0, args.preview_rows)
    payload = {
        "ok": True, "query_id": result.get("query_id"), "status": result.get("status"),
        "elapsed_seconds": result["elapsed_seconds"], "session_source": result["session_source"],
        "row_count": len(result["rows"]), "columns": result["columns"],
        "preview": _json_safe(result["rows"][:preview_count]), **paths,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def command_doctor(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    client = SupersetClient()
    result = client.execute("SELECT 1 AS connection_test", max_retries=args.transient_retries)
    print(json.dumps({
        "ok": True, "tls_verification": True, "query_id": result.get("query_id"),
        "session_source": result["session_source"],
        "query_seconds": result["elapsed_seconds"], "total_seconds": round(time.perf_counter() - started, 3),
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Windows Superset read-only query helper for Agent skills.")
    sub = parser.add_subparsers(dest="command", required=True)
    configure = sub.add_parser("configure", help="Create or update the local non-secret profile.")
    configure.add_argument("--base-url")
    configure.add_argument("--username")
    configure.add_argument("--database-id")
    configure.add_argument("--schema")
    configure.add_argument("--sql-editor-id")
    configure.add_argument("--ca-bundle")
    configure.add_argument("--query-timeout", type=int)
    configure.add_argument("--session-hours", type=int)
    configure.set_defaults(handler=command_configure)
    auth = sub.add_parser("auth", help="Save the password with Windows DPAPI.")
    auth.set_defaults(handler=command_auth)
    status = sub.add_parser("status", help="Show setup state without making a network request.")
    status.set_defaults(handler=command_status)
    doctor = sub.add_parser("doctor", help="Run a live SELECT 1 connectivity check.")
    doctor.add_argument("--transient-retries", type=int, default=DEFAULT_TRANSIENT_RETRIES)
    doctor.set_defaults(handler=command_doctor)
    run = sub.add_parser("run", help="Execute one read-only SQL statement.")
    run.add_argument("--sql")
    run.add_argument("--sql-file", type=Path)
    run.add_argument("--output", type=Path)
    run.add_argument("--preview-rows", type=int, default=20)
    run.add_argument("--transient-retries", type=int, default=DEFAULT_TRANSIENT_RETRIES)
    run.add_argument("--no-save", action="store_true")
    run.set_defaults(handler=command_run)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except SupersetError as exc:
        print(json.dumps({"ok": False, **_json_safe(asdict(exc.info))}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    except (RuntimeError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "category": "local", "message": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
