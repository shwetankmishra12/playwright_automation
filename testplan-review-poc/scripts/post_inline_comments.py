#!/usr/bin/env python3
"""Post Confluence inline comments for test plan review findings (POC)."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any


SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def load_token() -> str:
    token = os.environ.get("CONFLUENCE_PERSONAL_ACCESS_TOKEN") or os.environ.get("CONFLUENCE_PAT", "")
    pat_file = os.path.expanduser("~/.confluence_pat")
    if not token and os.path.isfile(pat_file):
        with open(pat_file, encoding="utf-8") as fh:
            token = fh.read().strip()
    if not token:
        raise SystemExit("ERROR: set CONFLUENCE_PERSONAL_ACCESS_TOKEN (or CONFLUENCE_PAT, or ~/.confluence_pat)")
    return token


def api_request(
    base_url: str,
    token: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, str]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def strip_storage(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def find_occurrences(haystack: str, needle: str) -> list[int]:
    positions: list[int] = []
    start = 0
    while True:
        idx = haystack.find(needle, start)
        if idx == -1:
            break
        positions.append(idx)
        start = idx + max(1, len(needle))
    return positions


def fetch_page_storage(base_url: str, token: str, page_id: str) -> str:
    status, raw = api_request(
        base_url,
        token,
        f"/rest/api/content/{page_id}?expand=body.storage,version",
    )
    if status != 200:
        raise SystemExit(f"ERROR: failed to fetch page {page_id}: HTTP {status}\n{raw[:500]}")
    page = json.loads(raw)
    return page["body"]["storage"]["value"]


def format_comment(finding: dict[str, Any]) -> str:
    rule = finding.get("rule_id", "RULE")
    severity = finding.get("severity", "medium").upper()
    location = finding.get("location", "")
    message = finding.get("message", "")
    fix = finding.get("fix", "")
    parts = [
        f"<p><strong>[{rule}] ({severity})</strong>",
    ]
    if location:
        parts.append(f" — {html.escape(location)}")
    parts.append("</p>")
    parts.append(f"<p>{html.escape(message)}</p>")
    if fix:
        parts.append(f"<p><strong>Fix:</strong> {html.escape(fix)}</p>")
    return "".join(parts)


def post_inline_comment(
    base_url: str,
    token: str,
    page_id: str,
    anchor: str,
    comment_html: str,
) -> tuple[bool, str]:
    payload = {
        "type": "comment",
        "container": {"id": page_id, "type": "page"},
        "body": {
            "storage": {
                "value": comment_html,
                "representation": "storage",
            }
        },
        "extensions": {
            "location": "inline",
            "inlineProperties": {
                "originalSelection": anchor,
                "markerRef": anchor,
            },
        },
    }
    status, raw = api_request(
        base_url,
        token,
        f"/rest/api/content/{page_id}/child/comment",
        method="POST",
        body=payload,
    )
    if status in (200, 201):
        return True, raw
    return False, f"HTTP {status}: {raw[:400]}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Post Confluence inline comments for test plan findings")
    parser.add_argument("--page-id", required=True, help="Confluence page id")
    parser.add_argument("--findings", required=True, help="Path to findings JSON array")
    parser.add_argument("--max-comments", type=int, default=25, help="Max inline comments to post")
    args = parser.parse_args()

    base_url = os.environ.get("CONFLUENCE_URL", "https://confluence.cohesity.com")
    token = load_token()

    with open(args.findings, encoding="utf-8") as fh:
        findings: list[dict[str, Any]] = json.load(fh)

    findings.sort(key=lambda f: SEVERITY_ORDER.get(str(f.get("severity", "medium")).lower(), 9))
    findings = findings[: args.max_comments]

    storage_html = fetch_page_storage(base_url, token, args.page_id)
    plain = strip_storage(storage_html)

    posted = 0
    failed = 0
    results: list[dict[str, Any]] = []

    for finding in findings:
        anchor = str(finding.get("anchor", "")).strip()
        if not anchor:
            failed += 1
            results.append({"finding": finding, "ok": False, "error": "missing anchor"})
            continue

        match_index = int(finding.get("match_index", 0))
        occurrences_html = find_occurrences(storage_html, anchor)
        occurrences_plain = find_occurrences(plain, anchor)
        occurrences = occurrences_html or occurrences_plain
        if not occurrences:
            failed += 1
            results.append(
                {
                    "finding": finding,
                    "ok": False,
                    "error": f"anchor not found in page storage: {anchor!r}",
                }
            )
            continue
        if match_index >= len(occurrences):
            failed += 1
            results.append(
                {
                    "finding": finding,
                    "ok": False,
                    "error": f"match_index {match_index} out of range ({len(occurrences)} matches) for {anchor!r}",
                }
            )
            continue

        ok, detail = post_inline_comment(
            base_url,
            token,
            args.page_id,
            anchor,
            format_comment(finding),
        )
        if ok:
            posted += 1
            results.append({"finding": finding, "ok": True})
        else:
            failed += 1
            results.append({"finding": finding, "ok": False, "error": detail})

    summary = {"posted": posted, "failed": failed, "results": results}
    print(json.dumps(summary, indent=2))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
