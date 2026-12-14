#!/usr/bin/env python3
"""Local read-only monitor. Never installs, restarts, or calls an AI model."""
import argparse
import datetime
import json
import os
import pathlib
import re
import socket
import subprocess
import time
import urllib.request

CLI = "/usr/lib/chatgpt/resources/codex"
STATE = pathlib.Path.home() / ".local/state/codex-app-server-update-check"
REGISTRY = "https://registry.npmjs.org/-/package/@openai/codex/dist-tags"


def version_key(value):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?", value)
    if not match:
        raise ValueError("Not a SemVer: " + value)
    major, minor, patch, pre = match.groups()
    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in (pre or "").split("."))
    return (int(major), int(minor), int(patch), pre is None, parts)


def fetch_tags():
    for attempt in range(2):
        try:
            with urllib.request.urlopen(REGISTRY, timeout=20) as response:
                tags = json.load(response)
            return {k: tags[k] for k in ("latest", "alpha") if k in tags}
        except Exception:
            if attempt:
                raise
            time.sleep(2)


def notification(result):
    if result["status"] == "check_failed":
        return "Codex 更新检查失败", result["error"]
    if result["status"] == "daemon_unavailable":
        return "Codex app server 状态异常", "请查看更新检查日志，监控不会重启服务。"
    candidates = result["newer_candidates"]
    if candidates:
        labels = {"latest": "稳定版", "alpha": "预览版", "bundled": "桌面捆绑版"}
        detail = "，".join(labels[k] + " " + v for k, v in candidates.items())
        return "Codex app server 有可用更新", detail + "。尚未安装，需验证共享服务兼容性。"
    return "Codex app server 检查正常", "运行版本为 " + str(result.get("running"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notify", action="store_true",
                        help="Show a desktop notification even when the result is unchanged.")
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    state_file = STATE / "status.json"
    try:
        previous = json.loads(state_file.read_text())
    except (FileNotFoundError, ValueError):
        previous = {}
    result = {"checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "host": socket.gethostname(), "source": REGISTRY}
    try:
        proc = subprocess.run(
            [CLI, "app-server", "daemon", "version"],
            text=True, capture_output=True, timeout=25, check=True,
        )
        status = json.loads(proc.stdout)
        running = status.get("appServerVersion")
        bundled = status.get("cliVersion")
        result.update(running=running, bundled=bundled, daemon_status=status.get("status"))
        published = fetch_tags()
        result["official_npm_tags"] = published
        result["source"] = REGISTRY
        result["newer_candidates"] = {
            k: v for k, v in {"bundled": bundled, **published}.items()
            if v and running and version_key(v) > version_key(running)
        }
        result["status"] = "update_available" if result["newer_candidates"] else "up_to_date"
        if status.get("status") != "running":
            result["status"] = "daemon_unavailable"
        result["last_successful_check"] = result["checked_at"]
    except Exception as exc:
        result.update(status="check_failed", error=str(exc))
        for key in ("running", "bundled", "daemon_status", "official_npm_tags",
                    "newer_candidates", "last_successful_check"):
            if key not in result and key in previous:
                result[key] = previous[key]
    # Ignore timestamps and transient error wording for notification deduplication.
    tracked = ("running", "bundled", "daemon_status", "newer_candidates", "status")
    result["meaningful_change"] = any(result.get(k) != previous.get(k) for k in tracked)
    result["notification_forced"] = args.notify
    result["notification_attempted"] = False
    if result["meaningful_change"] or args.notify:
        title, body = notification(result)
        result["notification_attempted"] = True
        env = os.environ.copy()
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
        try:
            sent = subprocess.run(["/usr/bin/notify-send", "--app-name=Codex Update Monitor",
                                   title, body], env=env, capture_output=True, text=True, timeout=8)
            result["notification_delivered"] = sent.returncode == 0
            if sent.returncode:
                result["notification_error"] = sent.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["notification_delivered"] = False
            result["notification_error"] = str(exc)
        with (STATE / "events.jsonl").open("a") as events:
            events.write(json.dumps({**result, "title": title, "message": body},
                                    ensure_ascii=False) + "\n")
    temporary = state_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(state_file)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["status"] in ("check_failed", "daemon_unavailable") else 0


if __name__ == "__main__":
    raise SystemExit(main())
