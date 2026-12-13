"""养号会话报告：从甲骨文生产库取最近的养号会话，输出中文 Markdown 总结。

用法：
    python scripts\\warmup-report.py                 # 最近 20 条，打印到终端
    python scripts\\warmup-report.py --save           # 同时写入 .local\\reports\\
    python scripts\\warmup-report.py --limit 50 --save
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = os.environ.get("GM_SERVER_SSH", "ubuntu@your-server-ip")
KEY = os.environ.get("GM_SERVER_KEY", os.environ.get("GM_RELEASE_SSH_KEY", ""))
CONTAINER = os.environ.get("GM_DB_CONTAINER", "g-manager-db-1")
DATABASE = ("gmanager", "gmanager")  # 用户、库名
CST = timezone(timedelta(hours=8))
STATUS = {
    "completed": "完成",
    "partial": "部分完成",
    "failed": "失败",
    "running": "执行中",
    "queued": "排队中",
    "cancelled": "已取消",
}
REASONS = {
    "idle_session": "浏览器没有播放任何视频",
    "collector_timeout": "采集端租约过期",
    "security_challenge": "Google 要求人机验证",
    "invalid_login": "登录状态不可用",
    "account_mismatch": "账号与台账不一致",
    "browser_unavailable": "采集端打不开浏览器环境",
    "browser_network_unverified": "未能验证代理出口",
    "network_error": "访问 Google/YouTube 失败",
    "cancelled": "管理员取消",
}
ACTION_NAMES = {
    "network": "网络出口",
    "google_home": "Google 首页",
    "google_search": "Google 搜索",
    "google_home_again": "再次回到首页",
    "youtube_home": "YouTube 首页",
    "youtube_watch": "观看视频",
    "youtube_like": "点赞",
}


def query(sql: str) -> str:
    """在数据库容器里执行只读查询，返回 psql 的原始文本输出。"""
    user, name = DATABASE
    script = f'sudo -n docker exec {CONTAINER} psql -U {user} -d {name} -t -A -c "{sql}"\n'
    completed = subprocess.run(
        ["ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", HOST, "sudo -n bash -s"],
        input=script, text=True, encoding="utf-8", capture_output=True, timeout=120,
    )
    if completed.returncode != 0:
        raise SystemExit(f"查询失败：{completed.stderr.strip() or completed.returncode}")
    return completed.stdout.strip()


def fetch_sessions(limit: int) -> list[dict]:
    """取最近的养号会话，包含行为明细。"""
    rows = query(
        "select coalesce(json_agg(row_to_json(t)), '[]') from ("
        "select id, account_id, status, watch_seconds, liked, reason_code, actions,"
        " started_at, completed_at from warmup_sessions order by id desc limit %d) t" % limit
    )
    return json.loads(rows or "[]")


def fetch_accounts() -> list[dict]:
    """取已开启养号的账号及其累计统计。"""
    rows = query(
        "select coalesce(json_agg(row_to_json(t)), '[]') from ("
        "select id, name, email, warmup_enabled, warmup_state, warmup_next_at, warmup_stats"
        " from accounts where warmup_enabled is true and deleted_at is null order by id) t"
    )
    return json.loads(rows or "[]")


def stamp(value: str | None) -> str:
    """把 UTC 时间转成本地时间文本。"""
    if not value:
        return "—"
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return moment.astimezone(CST).strftime("%m-%d %H:%M:%S")


def duration(seconds: int | None) -> str:
    """观看时长写成分钟秒。"""
    total = int(seconds or 0)
    return f"{total // 60} 分 {total % 60} 秒" if total >= 60 else f"{total} 秒"


def action_line(actions) -> str:
    """把一次会话的行为串成一行摘要。"""
    if not actions:
        return "无行为记录"
    parts = []
    for item in actions:
        name = ACTION_NAMES.get(item.get("kind"), item.get("kind"))
        detail = item.get("detail")
        seconds = int(item.get("seconds") or 0)
        label = name if not detail else f"{name}({detail})"
        if seconds:
            label += f" {seconds}s"
        parts.append(label)
    return " → ".join(parts)


def build_report(sessions: list[dict], accounts: list[dict], limit: int) -> str:
    """生成 Markdown 报告文本。"""
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    lines = [f"# 养号报告 · {now}", ""]
    done = [row for row in sessions if row["status"] in {"completed", "partial", "failed"}]
    watched = sum(int(row.get("watch_seconds") or 0) for row in done)
    ok = sum(1 for row in done if row["status"] == "completed")
    challenges = sum(1 for row in done if row.get("reason_code") == "security_challenge")
    lines.append(f"最近 {len(sessions)} 条会话（上限 {limit}）：完成 {ok}，失败 "
                 f"{sum(1 for row in done if row['status'] == 'failed')}，"
                 f"累计观看 {duration(watched)}，人机验证 {challenges} 次。")
    lines.append("")
    lines.append("| 会话 | 账号 | 状态 | 观看 | 点赞 | 时间 | 备注 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for row in sessions:
        status = STATUS.get(row["status"], row["status"])
        note = REASONS.get(row.get("reason_code") or "", row.get("reason_code") or "")
        if not note and row["status"] == "completed":
            note = "正常"
        lines.append(
            f"| #{row['id']} | {row['account_id']} | {status} | {duration(row.get('watch_seconds'))} | "
            f"{'是' if row.get('liked') else '否'} | {stamp(row.get('completed_at') or row.get('started_at'))} | {note} |"
        )
    lines.append("")
    if accounts:
        lines.append("## 账号累计")
        for account in accounts:
            stats = account.get("warmup_stats") or {}
            lines.append(
                f"- 账号 {account['id']}（{account.get('name') or ''}）：会话 {stats.get('sessions', 0)} 次，"
                f"观看 {stats.get('watch_minutes', 0)} 分钟，点赞 {stats.get('likes', 0)} 次，"
                f"最近状态 {STATUS.get(stats.get('last_status'), stats.get('last_status') or '—')}，"
                f"下次 {stamp(account.get('warmup_next_at'))}"
            )
        lines.append("")
    lines.append("## 行为明细")
    for row in sessions[:8]:
        lines.append(f"- #{row['id']} {STATUS.get(row['status'], row['status'])}：{action_line(row.get('actions'))}")
    lines.append("")
    if challenges:
        lines.append(f"⚠️ 有 {challenges} 次命中人机验证，账号需要人工过验证后再继续养号。")
    elif done and all(row["status"] != "failed" for row in done):
        lines.append("✅ 最近会话没有失败，也没有人机验证拦截。")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成养号会话报告")
    parser.add_argument("--limit", type=int, default=20, help="取最近多少条会话")
    parser.add_argument("--save", action="store_true", help="写入 .local\\reports\\")
    parser.add_argument("--json", action="store_true", help="输出原始 JSON")
    options = parser.parse_args()
    sessions = fetch_sessions(max(1, min(options.limit, 200)))
    accounts = fetch_accounts()
    if options.json:
        print(json.dumps({"sessions": sessions, "accounts": accounts}, ensure_ascii=False, indent=1))
        return 0
    report = build_report(sessions, accounts, options.limit)
    print(report)
    if options.save:
        target = ROOT / ".local" / "reports"
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"养号报告-{datetime.now(CST).strftime('%Y%m%d-%H%M')}.md"
        path.write_text(report + "\n", encoding="utf-8")
        print(f"\n已保存：{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
