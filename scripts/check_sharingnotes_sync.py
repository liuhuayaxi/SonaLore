#!/usr/bin/env python3
"""Check sharingnotes_local/hosting/src against the upstream sharingnotes repository.

Fails if:
1. Any shared module outside the explicit allowlist differs from upstream.
2. Any allowlisted module drifts on either the local or upstream side relative
   to its recorded baseline SHA-256 (ensuring new upstream fixes are reviewed
   rather than silently ignored).

Usage:
    python3 scripts/check_sharingnotes_sync.py
    python3 scripts/check_sharingnotes_sync.py --upstream /path/to/sharingnotes
    python3 scripts/check_sharingnotes_sync.py --update-baseline
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SRC = ROOT / "sharingnotes_local" / "hosting" / "src"
DEFAULT_UPSTREAM = ROOT.parent / "sharingnotes"
BASELINE_PATH = ROOT / "scripts" / "sharingnotes_sync_allowlist.json"

ALLOWED_REASONS: dict[str, str] = {
    "ai-quota.js": "本地无站点赠送 AI 额度，调整 site_ai_not_configured 提示文案",
    "ai-shares.js": "本地阅读器挂载在 /sharingnotes 路径前缀下，文案为本机只读快照，资源版本随本地前端",
    "ai-site-providers.js": "本地版移除站点管理员写接口 saveSiteAIProvider / removeSiteAIProvider",
    "ai-usage.js": "env.LOCAL_READER 模式下跳过 D1 站点额度查询",
    "auth-view.js": "本地版无 OAuth 登录页，静态资源使用 /sharingnotes/ 前缀及本地前端版本",
    "auth.js": "本地单用户模式保留 authResponse、digest、isTestReader，不含托管用户会话查询、登录及站点统计授权",
    "credentials.js": "本地版无南邮学校凭据存储，readerAIQuota 在 LOCAL_READER 下短路；已同步上游 credentialModels",
    "homework-reader.js": "本地课后作业附件采用题目 ID/文件 ID，支持 PDF 附件；链接使用 /sharingnotes 前缀",
    "mcp.js": "本地 Bearer token 模式不含 hosted OAuth、更新提醒、全站统计及本地没有数据源的往年试卷；采用上游 MCP 版本和笔记、作业、课件检索协议",
    "note-reader.js": "本地 search 调用 env.refreshSearch()，课件链接使用 readerUrl(/sharingnotes/...)",
    "origin.js": "本地版用 AsyncLocalStorage 动态解析请求 origin 与 /sharingnotes 前缀",
    "search-api.js": "env.LOCAL_READER 模式下允许使用本地 SQLite 搜索",
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_baseline(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def build_baseline(local_src: Path, upstream_src: Path) -> dict[str, dict[str, str]]:
    baseline: dict[str, dict[str, str]] = {}
    for name, reason in sorted(ALLOWED_REASONS.items()):
        local_file = local_src / name
        upstream_file = upstream_src / name
        if not local_file.is_file() or not upstream_file.is_file():
            continue
        baseline[name] = {
            "reason": reason,
            "local_sha256": sha256_file(local_file),
            "upstream_sha256": sha256_file(upstream_file),
        }
    return baseline


def check_sync(local_src: Path, upstream_src: Path, baseline: dict[str, dict[str, str]]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    ok_notes: list[str] = []

    local_files = sorted(p.name for p in local_src.iterdir() if p.is_file() and p.suffix == ".js")
    for name in local_files:
        local_file = local_src / name
        upstream_file = upstream_src / name
        if not upstream_file.is_file():
            errors.append(f"[LOCAL-ONLY] {name}: 不存在于上游 {upstream_src}")
            continue

        local_hash = sha256_file(local_file)
        upstream_hash = sha256_file(upstream_file)

        if local_hash == upstream_hash:
            if name in ALLOWED_REASONS:
                ok_notes.append(f"[SYNCED] {name} 已与上游完全一致，可从白名单移除")
            continue

        if name not in ALLOWED_REASONS:
            diff_lines = list(
                difflib.unified_diff(
                    local_file.read_text(encoding="utf-8").splitlines(),
                    upstream_file.read_text(encoding="utf-8").splitlines(),
                    fromfile=f"local/{name}",
                    tofile=f"upstream/{name}",
                    n=1,
                )
            )
            errors.append(f"[UNEXPECTED-DRIFT] {name}: 未在白名单中但与上游存在差异 ({len(diff_lines)} 行 diff)")
            continue

        recorded = baseline.get(name)
        if not recorded:
            errors.append(f"[MISSING-BASELINE] {name}: 在白名单中但缺少基线记录，请运行 --update-baseline")
            continue

        drifted_sides = []
        if recorded.get("upstream_sha256") != upstream_hash:
            drifted_sides.append("上游已更新")
        if recorded.get("local_sha256") != local_hash:
            drifted_sides.append("本地已改动")
        if drifted_sides:
            errors.append(
                f"[ALLOWLIST-DRIFT] {name} ({'、'.join(drifted_sides)}): "
                f"请核对差异并同步必要修复后更新基线 ({ALLOWED_REASONS[name]})"
            )
        else:
            ok_notes.append(f"[ALLOWED] {name}: {ALLOWED_REASONS[name]}")

    return errors, ok_notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 sharingnotes_local 与上游 sharingnotes 的同步状态")
    parser.add_argument(
        "--upstream",
        default=os.getenv("SHARINGNOTES_UPSTREAM_DIR", str(DEFAULT_UPSTREAM)),
        help="上游 sharingnotes 仓库根目录（默认同级 ../sharingnotes）",
    )
    parser.add_argument("--strict", action="store_true", help="上游目录不存在时视为失败")
    parser.add_argument("--update-baseline", action="store_true", help="按当前已审核状态刷新白名单基线文件")
    args = parser.parse_args(argv)

    upstream_src = Path(args.upstream).expanduser().resolve() / "hosting" / "src"
    if not upstream_src.is_dir():
        msg = f"未找到上游目录 {upstream_src}，跳过 sharingnotes 同步检查。"
        if args.strict:
            print(msg, file=sys.stderr)
            return 2
        print(msg)
        return 0

    if args.update_baseline:
        baseline = build_baseline(LOCAL_SRC, upstream_src)
        BASELINE_PATH.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已更新白名单基线：{BASELINE_PATH}（共 {len(baseline)} 个允许差异文件）")
        return 0

    baseline = load_baseline(BASELINE_PATH)
    errors, ok_notes = check_sync(LOCAL_SRC, upstream_src, baseline)
    if errors:
        print("发现 sharingnotes_local 与上游 sharingnotes 存在未审核漂移：", file=sys.stderr)
        for item in errors:
            print("  " + item, file=sys.stderr)
        return 1

    print(f"sharingnotes_local 同步校验通过（{len(ok_notes)} 个白名单适配模块，其余共享模块与上游完全一致）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
