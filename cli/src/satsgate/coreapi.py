"""Small HTTP helpers for account and project commands. No new dependencies."""

from __future__ import annotations

from typing import Any

import httpx

from satsgate.init import network_message


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, body: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.body = body or {}


def request(
    api_url: str,
    method: str,
    path: str,
    *,
    key: str,
    transport: Any = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    url = api_url.rstrip("/") + path
    headers = {"X-Api-Key": key} if key else {}
    try:
        with httpx.Client(timeout=20.0, transport=transport) as http:
            response = http.request(method, url, headers=headers, json=json_body)
    except httpx.HTTPError as exc:
        raise ApiError(0, "network", network_message(api_url, exc)) from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return response.status_code, data


def raise_for_status(status: int, data: dict[str, Any], *, fallback: str) -> dict[str, Any]:
    if status < 400:
        return data
    code = str(data.get("error") or "request_failed")
    detail = data.get("detail") if isinstance(data.get("detail"), str) else ""
    raise ApiError(status, code, detail or fallback, data)
