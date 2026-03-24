import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _fail(message: str) -> None:
    print(f"::error::{message}")
    raise SystemExit(1)


def _notice(message: str) -> None:
    print(message)


def _get_input(name: str, required: bool = True, default: str | None = None) -> str:
    key = f"INPUT_{name.upper()}"
    value = os.environ.get(key)
    if value is None or value == "":
        if default is not None:
            return default
        if required:
            _fail(f"Missing required input: {name}")
        return ""
    return value.strip()


def _to_int(name: str, raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        _fail(f"Input '{name}' must be an integer, got: {raw}")
        return 0
    if value < 0:
        _fail(f"Input '{name}' must be >= 0, got: {value}")
    return value


def _to_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _write_output(name: str, value: object) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        _notice(f"{name}={value}")
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")


def _request_json(
    *,
    method: str,
    url: str,
    api_key: str,
    timeout_seconds: int,
    body: dict | None,
) -> tuple[int, dict]:
    data = None
    headers = {
        "Accept": "application/json",
        "X-API-Key": api_key,
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url=url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status = resp.getcode()
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else {}
            return status, payload
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8") if exc.fp else ""
        payload: dict
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"detail": raw} if raw else {}
        return exc.code, payload


def _should_retry(status_code: int | None, exc: Exception | None) -> bool:
    if exc is not None:
        return isinstance(exc, (TimeoutError, urllib.error.URLError))
    if status_code is None:
        return False
    return status_code in (429, 500, 502, 503, 504)


def _call_with_retry(
    *,
    method: str,
    url: str,
    api_key: str,
    timeout_seconds: int,
    body: dict | None,
    retry_count: int,
    retry_backoff_seconds: int,
) -> tuple[int, dict]:
    attempt = 0
    while True:
        attempt += 1
        _notice(f"{method} {url} (attempt {attempt}/{retry_count + 1})")
        try:
            status, payload = _request_json(
                method=method,
                url=url,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
                body=body,
            )
            if _should_retry(status, None) and attempt <= retry_count:
                sleep_for = retry_backoff_seconds * (2 ** (attempt - 1))
                _notice(f"Transient HTTP {status}; retrying in {sleep_for}s")
                time.sleep(sleep_for)
                continue
            return status, payload
        except Exception as exc:
            if _should_retry(None, exc) and attempt <= retry_count:
                sleep_for = retry_backoff_seconds * (2 ** (attempt - 1))
                _notice(
                    f"Transient error '{type(exc).__name__}'; retrying in {sleep_for}s"
                )
                time.sleep(sleep_for)
                continue
            raise


def _join_url(base_url: str, path: str) -> str:
    normalized = base_url.rstrip("/")
    return f"{normalized}{path}"


def main() -> None:
    operation = _get_input("operation").lower()
    if operation not in {"create", "destroy"}:
        _fail("Input 'operation' must be one of: create, destroy")

    api_base_url = _get_input("api_base_url")
    api_key = _get_input("api_key")
    repo_slug = _get_input("repo_slug")
    branch = _get_input("branch")
    pr_number = _get_input("pr_number", required=False)
    commit_sha = _get_input("commit_sha", required=False)

    timeout_seconds = _to_int("timeout_seconds", _get_input("timeout_seconds"))
    retry_count = _to_int("retry_count", _get_input("retry_count"))
    retry_backoff_seconds = _to_int(
        "retry_backoff_seconds", _get_input("retry_backoff_seconds")
    )
    ignore_missing_on_destroy = _to_bool(_get_input("ignore_missing_on_destroy"))

    pr_number_value = 0
    if operation == "create":
        if not commit_sha:
            _fail("Input 'commit_sha' is required when operation=create")
        if not pr_number:
            _fail("Input 'pr_number' is required when operation=create")
        pr_number_value = _to_int("pr_number", pr_number)

    _write_output("operation", operation)
    _write_output("repo_slug", repo_slug)
    _write_output("branch", branch)

    query = urllib.parse.urlencode({"repo_slug": repo_slug, "branch": branch})
    if operation == "create":
        url = _join_url(api_base_url, "/previews")
        status, payload = _call_with_retry(
            method="POST",
            url=url,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            body={
                "repo_slug": repo_slug,
                "branch": branch,
                "commit_sha": commit_sha,
                "pr_number": pr_number_value,
            },
            retry_count=retry_count,
            retry_backoff_seconds=retry_backoff_seconds,
        )
        if status != 200:
            detail = payload.get("detail", payload)
            _fail(f"Create failed with HTTP {status}: {detail}")

        for key in (
            "ip",
            "hostname",
            "url",
            "droplet_id",
            "created",
            "exists",
            "expires_at",
            "seconds_remaining",
        ):
            _write_output(key, payload.get(key, ""))

        _notice(
            "Preview create completed"
            f" (created={payload.get('created')}, ip={payload.get('ip')})"
        )
        return

    destroy_url = _join_url(api_base_url, f"/previews?{query}")
    status, payload = _call_with_retry(
        method="DELETE",
        url=destroy_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        body=None,
        retry_count=retry_count,
        retry_backoff_seconds=retry_backoff_seconds,
    )
    if status == 404 and ignore_missing_on_destroy:
        _write_output("destroyed", "false")
        _notice("Preview not found; ignoring missing preview on destroy")
        return
    if status != 200:
        detail = payload.get("detail", payload)
        _fail(f"Destroy failed with HTTP {status}: {detail}")

    _write_output("destroyed", payload.get("destroyed", True))
    _notice("Preview destroy completed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::Unhandled error: {exc}")
        sys.exit(1)
