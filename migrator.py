#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

import requests
import yaml


APP_NAME = "qbit-mteam-tracker-migrator"
DEFAULT_IDENTITY_QUERY_KEYS = [
    "passkey",
    "pass_key",
    "authkey",
    "auth_key",
    "token",
    "key",
    "announce_key",
]


class MigratorError(Exception):
    pass


@dataclass
class RuntimeOptions:
    mode: str
    dry_run: bool
    limit: int | None
    timestamp: str
    output_dir: Path


class QBittorrentClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.base_url}/api/v2/{path.lstrip('/')}"

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        try:
            response = self.session.request(
                method,
                self._url(path),
                timeout=self.timeout,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise MigratorError(f"qB API request failed: {exc}") from exc
        if response.status_code >= 400:
            raise MigratorError(
                f"qB API {path} returned HTTP {response.status_code}: {response.text[:300]}"
            )
        return response

    def login(self) -> None:
        response = self._request(
            "POST",
            "auth/login",
            data={"username": self.username, "password": self.password},
        )
        if response.text.strip().lower() != "ok.":
            raise MigratorError(f"qB login failed: {response.text[:300]}")

    def get_torrents(self) -> list[dict[str, Any]]:
        response = self._request("GET", "torrents/info")
        return response.json()

    def get_trackers(self, infohash: str) -> list[dict[str, Any]]:
        response = self._request("GET", "torrents/trackers", params={"hash": infohash})
        return response.json()

    def edit_tracker(self, infohash: str, old_url: str, new_url: str) -> None:
        self._request(
            "POST",
            "torrents/editTracker",
            data={"hash": infohash, "origUrl": old_url, "newUrl": new_url},
        )

    def remove_tracker(self, infohash: str, old_url: str) -> None:
        self._request(
            "POST",
            "torrents/removeTrackers",
            data={"hash": infohash, "urls": old_url},
        )

    def add_tracker(self, infohash: str, url: str) -> None:
        self._request(
            "POST",
            "torrents/addTrackers",
            data={"hash": infohash, "urls": url},
        )

    def reannounce(self, infohash: str) -> str | None:
        try:
            self._request("POST", "torrents/reannounce", data={"hashes": infohash})
            return None
        except MigratorError as exc:
            return str(exc)


def load_config(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        config = yaml.safe_load(fh) or {}
    if not isinstance(config, dict):
        raise MigratorError("config file must contain a YAML object")
    return config


def parse_limit(value: Any) -> int | None:
    if value is None:
        return 1
    if isinstance(value, str):
        if value.lower() == "all":
            return None
        if not value.isdigit():
            raise MigratorError("limit must be 0, a positive integer, or 'all'")
        value = int(value)
    if not isinstance(value, int) or value < 0:
        raise MigratorError("limit must be 0, a positive integer, or 'all'")
    return value


def runtime_options(args: argparse.Namespace, config: dict[str, Any]) -> RuntimeOptions:
    safety = config.get("safety") or {}
    output = config.get("output") or {}
    config_dry_run = bool(safety.get("dry_run", True))
    dry_run = True if args.dry_run else config_dry_run
    if args.execute:
        dry_run = False
    if args.mode == "scan":
        dry_run = True

    limit_value = args.limit if args.limit is not None else safety.get("limit", 1)
    return RuntimeOptions(
        mode=args.mode,
        dry_run=dry_run,
        limit=parse_limit(limit_value),
        timestamp=datetime.now().strftime("%Y%m%d_%H%M%S"),
        output_dir=Path(output.get("output_dir") or "./output"),
    )


def ensure_output_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def listify(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    return [str(value)]


def torrent_tags(torrent: dict[str, Any]) -> set[str]:
    raw = torrent.get("tags") or ""
    if isinstance(raw, list):
        return {str(item).strip() for item in raw if str(item).strip()}
    return {item.strip() for item in str(raw).split(",") if item.strip()}


def torrent_matches_filters(torrent: dict[str, Any], config: dict[str, Any]) -> bool:
    filters = config.get("filters") or {}
    category_filter = listify(filters.get("category_filter"))
    tag_filter = listify(filters.get("tag_filter"))
    if category_filter and str(torrent.get("category") or "") not in category_filter:
        return False
    if tag_filter and not (torrent_tags(torrent) & set(tag_filter)):
        return False
    return True


def tracker_url_from_item(item: dict[str, Any]) -> str:
    return str(item.get("url") or "").strip()


def is_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def normalized_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def normalized_path(url: str) -> str:
    return urlparse(url).path or ""


def contains_keyword(url: str, keywords: list[str]) -> bool:
    lowered = url.lower()
    return any(keyword.lower() in lowered for keyword in keywords)


def matched_identities(url: str, identities: list[str]) -> list[str]:
    return [identity for identity in identities if identity and identity in url]


def detected_identity_values(url: str, config: dict[str, Any]) -> list[str]:
    detection = config.get("identity_detection") or {}
    if detection.get("enabled", True) is False:
        return []

    query_keys = {
        str(item).lower()
        for item in listify(detection.get("query_keys")) or DEFAULT_IDENTITY_QUERY_KEYS
    }
    values: list[str] = []
    parsed = urlparse(url)
    for key, value in parse_qsl(parsed.query, keep_blank_values=False):
        if key.lower() in query_keys and value:
            values.append(value)

    for pattern in listify(detection.get("regex_patterns")):
        try:
            match = re.search(pattern, url)
        except re.error:
            continue
        if not match:
            continue
        if match.groups():
            values.append(match.group(1))
        else:
            values.append(match.group(0))

    return unique_preserve_order(values)


def identity_values_for_url(url: str, config: dict[str, Any]) -> list[str]:
    configured = matched_identities(url, listify(config.get("old_identity_values")))
    detected = detected_identity_values(url, config)
    return unique_preserve_order(configured + detected)


def unique_preserve_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def is_mteam_tracker(url: str, config: dict[str, Any]) -> bool:
    filters = config.get("filters") or {}
    keywords = listify(filters.get("tracker_keywords")) or ["m-team"]
    return is_http_url(url) and contains_keyword(url, keywords)


def rule_matches(rule: dict[str, Any], url: str) -> bool:
    regex = rule.get("match_regex")
    if regex:
        return re.search(str(regex), url) is not None
    contains_values = listify(rule.get("match_contains"))
    return any(value in url for value in contains_values)


def find_matching_rules(url: str, config: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    matched = []
    for rule in config.get("replacement_rules") or []:
        try:
            if rule_matches(rule, url):
                matched.append(rule)
        except re.error as exc:
            return [], f"invalid regex in rule {rule.get('name')!r}: {exc}"
    if matched and bool(config.get("allow_first_match", False)):
        return [matched[0]], None
    return matched, None


def validate_new_trackers(config: dict[str, Any]) -> list[str]:
    errors = []
    for key, url in (config.get("new_tracker_urls") or {}).items():
        if not is_http_url(str(url)):
            errors.append(f"new_tracker_urls.{key} is not a valid http(s) URL")
    return errors


def collect_tracker_data(
    client: QBittorrentClient,
    torrents: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tracker_rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for torrent in torrents:
        infohash = torrent.get("hash")
        if not infohash:
            continue
        if not torrent_matches_filters(torrent, config):
            continue
        try:
            trackers = client.get_trackers(infohash)
        except Exception as exc:
            errors.append(
                {
                    "torrent_name": torrent.get("name"),
                    "infohash": infohash,
                    "action": "error",
                    "error": f"failed to fetch trackers: {exc}",
                }
            )
            continue
        for tracker in trackers:
            url = tracker_url_from_item(tracker)
            if not url:
                continue
            tracker_rows.append(
                {
                    "torrent": torrent,
                    "tracker": tracker,
                    "tracker_url": url,
                }
            )
    return tracker_rows, errors


def scan_report_rows(
    tracker_rows: list[dict[str, Any]],
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in tracker_rows:
        url = row["tracker_url"]
        torrent = row["torrent"]
        item = grouped.setdefault(
            url,
            {
                "tracker_url": url,
                "normalized_host": normalized_host(url),
                "normalized_path": normalized_path(url),
                "count": 0,
                "torrent_hashes": set(),
                "sample_torrent_names": [],
                "matched_old_identity_value": set(),
                "detected_identity_value": set(),
                "is_mteam": is_mteam_tracker(url, config),
            },
        )
        item["count"] += 1
        item["torrent_hashes"].add(torrent.get("hash"))
        if len(item["sample_torrent_names"]) < 5:
            item["sample_torrent_names"].append(torrent.get("name") or "")
        for identity in matched_identities(url, listify(config.get("old_identity_values"))):
            item["matched_old_identity_value"].add(identity)
        for identity in detected_identity_values(url, config):
            item["detected_identity_value"].add(identity)

    result = []
    for item in grouped.values():
        configured_values = sorted(item["matched_old_identity_value"])
        detected_values = sorted(item["detected_identity_value"])
        matched_values = unique_preserve_order(configured_values + detected_values)
        suggested = "not_mteam"
        if item["is_mteam"] and matched_values:
            suggested = "add replacement_rule for this host/path"
        elif item["is_mteam"]:
            suggested = "mteam_without_old_identity_check_old_identity_values"
        result.append(
            {
                "tracker_url": item["tracker_url"],
                "normalized_host": item["normalized_host"],
                "normalized_path": item["normalized_path"],
                "count": item["count"],
                "torrent_count": len(item["torrent_hashes"]),
                "contains_old_identity": bool(matched_values),
                "matched_old_identity_value": ";".join(configured_values),
                "detected_identity_value": ";".join(detected_values),
                "sample_torrent_names": " | ".join(item["sample_torrent_names"]),
                "suggested_action": suggested,
            }
        )
    return sorted(result, key=lambda row: (not row["contains_old_identity"], row["normalized_host"], row["tracker_url"]))


def csv_write(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def json_write(path: Path, payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)


def build_scan_outputs(
    options: RuntimeOptions,
    torrents: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
    fetch_errors: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    rows = scan_report_rows(tracker_rows, config)
    paths = {
        "report_csv": str(options.output_dir / f"scan_report_{options.timestamp}.csv"),
        "report_json": str(options.output_dir / f"scan_report_{options.timestamp}.json"),
    }
    csv_write(
        Path(paths["report_csv"]),
        rows,
        [
            "tracker_url",
            "normalized_host",
            "normalized_path",
            "count",
            "torrent_count",
            "contains_old_identity",
            "matched_old_identity_value",
            "detected_identity_value",
            "sample_torrent_names",
            "suggested_action",
        ],
    )
    summary = make_summary("scan", options, torrents, tracker_rows, rows, [], fetch_errors, config)
    json_write(
        Path(paths["report_json"]),
        {"summary": summary, "rows": rows, "fetch_errors": fetch_errors},
    )
    return summary, paths


def make_base_record(
    torrent: dict[str, Any],
    old_url: str,
    new_url: str = "",
    rule_name: str = "",
    target_key: str = "",
) -> dict[str, Any]:
    return {
        "torrent_name": torrent.get("name") or "",
        "infohash": torrent.get("hash") or "",
        "old_tracker_url": old_url,
        "new_tracker_url": new_url,
        "matched_rule_name": rule_name,
        "target_new_tracker_key": target_key,
        "action": "",
        "skip_reason": "",
        "error_message": "",
        "warning": "",
        "torrent_state": torrent.get("state") or "",
        "category": torrent.get("category") or "",
        "tags": torrent.get("tags") or "",
        "save_path": torrent.get("save_path") or "",
        "operation": "",
    }


def plan_migration(
    tracker_rows: list[dict[str, Any]],
    fetch_errors: list[dict[str, Any]],
    config: dict[str, Any],
    options: RuntimeOptions,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    filters = config.get("filters") or {}
    keywords = listify(filters.get("tracker_keywords")) or ["m-team"]
    new_trackers = config.get("new_tracker_urls") or {}
    new_tracker_values = {str(value) for value in new_trackers.values()}
    prevent_duplicate = bool((config.get("safety") or {}).get("prevent_duplicate_tracker", True))
    records: list[dict[str, Any]] = []
    rollback_entries: list[dict[str, Any]] = []
    change_slots_used = 0

    trackers_by_hash: dict[str, set[str]] = defaultdict(set)
    planned_targets_by_hash: dict[str, set[str]] = defaultdict(set)
    mteam_count_by_hash: Counter[str] = Counter()
    for row in tracker_rows:
        infohash = row["torrent"].get("hash") or ""
        trackers_by_hash[infohash].add(row["tracker_url"])
        if is_mteam_tracker(row["tracker_url"], config):
            mteam_count_by_hash[infohash] += 1

    for row in tracker_rows:
        torrent = row["torrent"]
        old_url = row["tracker_url"]
        infohash = torrent.get("hash") or ""
        record = make_base_record(torrent, old_url)

        if not is_http_url(old_url):
            record["action"] = "skipped"
            record["skip_reason"] = "tracker URL is not http(s)"
            records.append(record)
            continue
        if not contains_keyword(old_url, keywords):
            record["action"] = "skipped"
            record["skip_reason"] = "tracker does not match tracker_keywords"
            records.append(record)
            continue
        if old_url in new_tracker_values:
            record["action"] = "skipped"
            record["skip_reason"] = "tracker URL is configured as a new tracker URL"
            records.append(record)
            continue

        identities_found = identity_values_for_url(old_url, config)
        if not identities_found:
            record["action"] = "skipped"
            record["skip_reason"] = "M-Team tracker does not contain a configured or detected identity value"
            if mteam_count_by_hash[infohash] > 1:
                record["warning"] = "torrent has multiple M-Team trackers"
            records.append(record)
            continue

        matched_rules, match_error = find_matching_rules(old_url, config)
        if match_error:
            record["action"] = "error"
            record["error_message"] = match_error
            records.append(record)
            continue
        if not matched_rules:
            record["action"] = "skipped"
            record["skip_reason"] = "M-Team tracker has old identity but no replacement_rules matched"
            if mteam_count_by_hash[infohash] > 1:
                record["warning"] = "torrent has multiple M-Team trackers"
            records.append(record)
            continue
        if len(matched_rules) > 1:
            record["action"] = "ambiguous"
            record["skip_reason"] = "tracker matched multiple replacement_rules"
            record["matched_rule_name"] = ";".join(str(rule.get("name") or "") for rule in matched_rules)
            records.append(record)
            continue

        rule = matched_rules[0]
        target_key = str(rule.get("target_new_tracker_key") or "")
        target_url = str(new_trackers.get(target_key) or "")
        record["matched_rule_name"] = str(rule.get("name") or "")
        record["target_new_tracker_key"] = target_key
        record["new_tracker_url"] = target_url
        if not target_key or target_key not in new_trackers:
            record["action"] = "error"
            record["error_message"] = f"target_new_tracker_key {target_key!r} not found"
            records.append(record)
            continue
        if not is_http_url(target_url):
            record["action"] = "error"
            record["error_message"] = "target new tracker URL is not valid http(s)"
            records.append(record)
            continue
        if old_url == target_url:
            record["action"] = "skipped"
            record["skip_reason"] = "old tracker already equals target new tracker"
            records.append(record)
            continue

        if options.limit is not None and change_slots_used >= options.limit:
            record["action"] = "skipped"
            record["skip_reason"] = "limit reached"
            records.append(record)
            continue

        target_already_present = (
            target_url in trackers_by_hash[infohash]
            or target_url in planned_targets_by_hash[infohash]
        )
        if target_already_present and prevent_duplicate:
            record["operation"] = "remove_old_duplicate"
            record["action"] = "would_change" if options.dry_run else "pending"
            record["warning"] = "target tracker already exists or is already planned; old tracker will be removed to avoid duplicate"
        elif target_already_present and not prevent_duplicate:
            record["action"] = "skipped"
            record["skip_reason"] = "duplicate target tracker already exists"
            record["warning"] = "prevent_duplicate_tracker=false"
            records.append(record)
            continue
        else:
            record["operation"] = "edit_tracker"
            record["action"] = "would_change" if options.dry_run else "pending"

        change_slots_used += 1
        planned_targets_by_hash[infohash].add(target_url)
        records.append(record)
        rollback_entries.append(
            {
                "torrent_name": record["torrent_name"],
                "infohash": infohash,
                "old_tracker_url": old_url,
                "new_tracker_url": target_url,
                "matched_rule_name": record["matched_rule_name"],
                "target_new_tracker_key": target_key,
                "operation": record["operation"],
            }
        )

    for error in fetch_errors:
        records.append(
            {
                "torrent_name": error.get("torrent_name") or "",
                "infohash": error.get("infohash") or "",
                "old_tracker_url": "",
                "new_tracker_url": "",
                "matched_rule_name": "",
                "target_new_tracker_key": "",
                "action": "error",
                "skip_reason": "",
                "error_message": error.get("error") or "",
                "warning": "",
                "torrent_state": "",
                "category": "",
                "tags": "",
                "save_path": "",
                "operation": "",
            }
        )
    return records, rollback_entries


def apply_migration(
    client: QBittorrentClient,
    records: list[dict[str, Any]],
    config: dict[str, Any],
    options: RuntimeOptions,
) -> None:
    if options.dry_run:
        return
    reannounce = bool((config.get("safety") or {}).get("reannounce_after_change", True))
    for record in records:
        if record.get("action") != "pending":
            continue
        try:
            if record["operation"] == "edit_tracker":
                client.edit_tracker(record["infohash"], record["old_tracker_url"], record["new_tracker_url"])
            elif record["operation"] == "remove_old_duplicate":
                client.remove_tracker(record["infohash"], record["old_tracker_url"])
            else:
                record["action"] = "error"
                record["error_message"] = f"unknown operation {record.get('operation')}"
                continue
            record["action"] = "changed"
            if reannounce:
                warning = client.reannounce(record["infohash"])
                if warning:
                    record["warning"] = append_message(record.get("warning"), f"reannounce failed: {warning}")
        except Exception as exc:
            record["action"] = "error"
            record["error_message"] = str(exc)


def append_message(existing: Any, new_message: str) -> str:
    existing_text = str(existing or "")
    if not existing_text:
        return new_message
    return f"{existing_text}; {new_message}"


def build_migration_outputs(
    options: RuntimeOptions,
    torrents: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
    records: list[dict[str, Any]],
    fetch_errors: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    paths = {
        "report_csv": str(options.output_dir / f"migrate_report_{options.timestamp}.csv"),
        "backup_json": str(options.output_dir / f"migrate_backup_{options.timestamp}.json"),
        "rollback_json": str(options.output_dir / f"rollback_{options.timestamp}.json"),
    }
    fieldnames = [
        "torrent_name",
        "infohash",
        "old_tracker_url",
        "new_tracker_url",
        "matched_rule_name",
        "target_new_tracker_key",
        "action",
        "skip_reason",
        "error_message",
        "warning",
        "torrent_state",
        "category",
        "tags",
        "save_path",
        "operation",
    ]
    csv_write(Path(paths["report_csv"]), records, fieldnames)
    summary = make_summary("migrate", options, torrents, tracker_rows, [], records, fetch_errors, config)
    rollback_action = "would_change" if options.dry_run else "changed"
    final_rollback_entries = [
        {
            "torrent_name": record["torrent_name"],
            "infohash": record["infohash"],
            "old_tracker_url": record["old_tracker_url"],
            "new_tracker_url": record["new_tracker_url"],
            "matched_rule_name": record["matched_rule_name"],
            "target_new_tracker_key": record["target_new_tracker_key"],
            "operation": record["operation"],
        }
        for record in records
        if record.get("action") == rollback_action
    ]
    json_write(
        Path(paths["backup_json"]),
        {
            "app": APP_NAME,
            "created_at": options.timestamp,
            "dry_run": options.dry_run,
            "summary": summary,
            "records": records,
        },
    )
    json_write(
        Path(paths["rollback_json"]),
        {
            "app": APP_NAME,
            "created_at": options.timestamp,
            "source_mode": "migrate",
            "dry_run": options.dry_run,
            "entries": final_rollback_entries,
        },
    )
    return summary, paths


def load_rollback_file(path: str) -> list[dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    entries = payload.get("entries") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise MigratorError("rollback file must contain an entries list")
    return entries


def plan_rollback(
    entries: list[dict[str, Any]],
    torrents: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
    options: RuntimeOptions,
) -> list[dict[str, Any]]:
    torrent_hashes = {torrent.get("hash") for torrent in torrents}
    trackers_by_hash: dict[str, set[str]] = defaultdict(set)
    for row in tracker_rows:
        trackers_by_hash[row["torrent"].get("hash") or ""].add(row["tracker_url"])

    records = []
    slots_used = 0
    for entry in entries:
        infohash = str(entry.get("infohash") or "")
        old_url = str(entry.get("old_tracker_url") or "")
        new_url = str(entry.get("new_tracker_url") or "")
        operation = str(entry.get("operation") or "edit_tracker")
        record = {
            "torrent_name": entry.get("torrent_name") or "",
            "infohash": infohash,
            "old_tracker_url": old_url,
            "new_tracker_url": new_url,
            "matched_rule_name": entry.get("matched_rule_name") or "",
            "target_new_tracker_key": entry.get("target_new_tracker_key") or "",
            "action": "",
            "skip_reason": "",
            "error_message": "",
            "warning": "",
            "operation": operation,
        }
        if infohash not in torrent_hashes:
            record["action"] = "error"
            record["error_message"] = "torrent not found"
            records.append(record)
            continue
        if options.limit is not None and slots_used >= options.limit:
            record["action"] = "skipped"
            record["skip_reason"] = "limit reached"
            records.append(record)
            continue

        existing = trackers_by_hash[infohash]
        if operation == "remove_old_duplicate":
            if old_url in existing:
                record["action"] = "skipped"
                record["skip_reason"] = "old tracker already exists"
            else:
                record["action"] = "would_change" if options.dry_run else "pending"
                slots_used += 1
        else:
            if new_url not in existing:
                record["action"] = "error"
                record["error_message"] = "new tracker not found; it may have been changed manually"
            else:
                record["action"] = "would_change" if options.dry_run else "pending"
                slots_used += 1
        records.append(record)
    return records


def apply_rollback(
    client: QBittorrentClient,
    records: list[dict[str, Any]],
    config: dict[str, Any],
    options: RuntimeOptions,
) -> None:
    if options.dry_run:
        return
    reannounce = bool((config.get("safety") or {}).get("reannounce_after_change", True))
    for record in records:
        if record.get("action") != "pending":
            continue
        try:
            if record.get("operation") == "remove_old_duplicate":
                client.add_tracker(record["infohash"], record["old_tracker_url"])
            else:
                client.edit_tracker(record["infohash"], record["new_tracker_url"], record["old_tracker_url"])
            record["action"] = "changed"
            if reannounce:
                warning = client.reannounce(record["infohash"])
                if warning:
                    record["warning"] = append_message(record.get("warning"), f"reannounce failed: {warning}")
        except Exception as exc:
            record["action"] = "error"
            record["error_message"] = str(exc)


def build_rollback_outputs(
    options: RuntimeOptions,
    torrents: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
    records: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    paths = {
        "report_csv": str(options.output_dir / f"rollback_report_{options.timestamp}.csv"),
        "report_json": str(options.output_dir / f"rollback_report_{options.timestamp}.json"),
    }
    csv_write(
        Path(paths["report_csv"]),
        records,
        [
            "torrent_name",
            "infohash",
            "old_tracker_url",
            "new_tracker_url",
            "matched_rule_name",
            "target_new_tracker_key",
            "action",
            "skip_reason",
            "error_message",
            "warning",
            "operation",
        ],
    )
    summary = make_summary("rollback", options, torrents, tracker_rows, [], records, [], config)
    json_write(Path(paths["report_json"]), {"summary": summary, "records": records})
    return summary, paths


def make_summary(
    mode: str,
    options: RuntimeOptions,
    torrents: list[dict[str, Any]],
    tracker_rows: list[dict[str, Any]],
    scan_rows: list[dict[str, Any]],
    records: list[dict[str, Any]],
    fetch_errors: list[dict[str, Any]],
    config: dict[str, Any],
) -> dict[str, Any]:
    mteam_count = 0
    identity_count = 0
    for row in tracker_rows:
        url = row["tracker_url"]
        if is_mteam_tracker(url, config):
            mteam_count += 1
        if identity_values_for_url(url, config):
            identity_count += 1

    record_error_count = sum(1 for item in records if item.get("action") == "error")
    fetch_error_count = len(fetch_errors) if not records else 0

    return {
        "mode": mode,
        "dry_run": options.dry_run,
        "limit": "all" if options.limit is None else options.limit,
        "total_torrents": len(torrents),
        "total_trackers": len(tracker_rows),
        "mteam_trackers": mteam_count,
        "old_identity_matches": identity_count,
        "rule_matches": sum(1 for item in records if item.get("matched_rule_name")),
        "ambiguous": sum(1 for item in records if item.get("action") == "ambiguous"),
        "dry_run_would_change": sum(1 for item in records if item.get("action") == "would_change"),
        "changed": sum(1 for item in records if item.get("action") == "changed"),
        "skipped": sum(1 for item in records if item.get("action") == "skipped"),
        "errors": record_error_count + fetch_error_count,
        "unique_tracker_urls": len(scan_rows) if scan_rows else len({row["tracker_url"] for row in tracker_rows}),
    }


def print_summary(summary: dict[str, Any], paths: dict[str, str]) -> None:
    print("")
    print("Summary")
    print("-------")
    labels = [
        ("mode", "Mode"),
        ("dry_run", "Dry-run"),
        ("limit", "Limit"),
        ("total_torrents", "Total torrents"),
        ("total_trackers", "Total trackers"),
        ("mteam_trackers", "M-Team trackers"),
        ("old_identity_matches", "Old identity matches"),
        ("rule_matches", "Replacement rule matches"),
        ("ambiguous", "Ambiguous"),
        ("dry_run_would_change", "Dry-run would change"),
        ("changed", "Changed"),
        ("skipped", "Skipped"),
        ("errors", "Errors"),
        ("unique_tracker_urls", "Unique tracker URLs"),
    ]
    for key, label in labels:
        print(f"{label}: {summary.get(key)}")
    for label, path in paths.items():
        print(f"{label}: {path}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="qBittorrent M-Team tracker account migrator")
    parser.add_argument("mode", choices=["scan", "migrate", "rollback"])
    parser.add_argument("--config", required=True, help="Path to YAML config")
    parser.add_argument("--limit", help="0, positive integer, or all")
    parser.add_argument("--rollback-file", help="Rollback JSON path for rollback mode")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Preview only")
    group.add_argument("--execute", action="store_true", help="Actually modify qB trackers")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        options = runtime_options(args, config)
        ensure_output_dir(options.output_dir)

        validation_errors = validate_new_trackers(config)
        if args.mode == "migrate" and validation_errors:
            raise MigratorError("; ".join(validation_errors))
        if args.mode == "rollback" and not args.rollback_file:
            raise MigratorError("rollback mode requires --rollback-file")
        if args.mode in {"migrate", "rollback"} and not options.dry_run and not args.execute:
            raise MigratorError("real changes require explicit --execute")

        qb_config = config.get("qbittorrent") or {}
        client = QBittorrentClient(
            base_url=str(qb_config.get("url") or ""),
            username=str(qb_config.get("username") or ""),
            password=str(qb_config.get("password") or ""),
            timeout=int(qb_config.get("timeout_seconds") or 20),
        )
        client.login()
        torrents = client.get_torrents()
        tracker_rows, fetch_errors = collect_tracker_data(client, torrents, config)

        if args.mode == "scan":
            summary, paths = build_scan_outputs(options, torrents, tracker_rows, fetch_errors, config)
        elif args.mode == "migrate":
            records, rollback_entries = plan_migration(tracker_rows, fetch_errors, config, options)
            preflight_paths = {
                "backup_json": str(options.output_dir / f"migrate_preflight_backup_{options.timestamp}.json"),
                "rollback_json": str(options.output_dir / f"rollback_preflight_{options.timestamp}.json"),
            }
            json_write(Path(preflight_paths["backup_json"]), {"records": records})
            json_write(Path(preflight_paths["rollback_json"]), {"entries": rollback_entries})
            apply_migration(client, records, config, options)
            summary, paths = build_migration_outputs(
                options, torrents, tracker_rows, records, fetch_errors, config
            )
            paths.update({f"preflight_{key}": value for key, value in preflight_paths.items()})
        else:
            entries = load_rollback_file(args.rollback_file)
            records = plan_rollback(entries, torrents, tracker_rows, options)
            apply_rollback(client, records, config, options)
            summary, paths = build_rollback_outputs(options, torrents, tracker_rows, records, config)

        print_summary(summary, paths)
        return 0 if summary.get("errors", 0) == 0 else 2
    except MigratorError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
