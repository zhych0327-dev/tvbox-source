#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox / 影视仓 单仓源自动更新脚本 (v2)

流程：
  1. 读取 upstream.txt 中的上游源地址（每行一个，忽略 # 注释和空行）
  2. 并发拉取每个上游源的配置（兼容严格 JSON、JSONC 注释、尾随逗号）
  3. 按 upstream.txt 的声明顺序确定性合并 sites/lives/rules/flags/parses 并去重
  4. （可选）只对苹果CMS标准接口做真实探活，剔除确认失活的站点；带熔断保护
  5. 产出三份文件：
       config/tvbox.json       主配置（播放器导入这个）
       config/tvbox-cms.json   精简版（只含探活通过的苹果CMS接口，适合网络受限设备）
       config/health.json      探活与上游状态报告
  6. 内容无实质变化时保留原文件，避免无意义的自动提交

用法：
  python scripts/update.py                        # 拉取上游并合并写回
  python scripts/update.py --health-check         # 额外探活苹果CMS接口（推荐，工作流默认开启）
  python scripts/update.py --dry-run              # 只打印统计，不写文件
  python scripts/update.py --timeout 20           # 自定义单次请求超时（秒）
  python scripts/update.py --summary-file out.md  # 追加运行摘要（供 Actions Summary 使用）
"""

import argparse
import concurrent.futures
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

MERGE_SECTIONS = ("sites", "lives", "rules", "flags", "parses")
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPSTREAM_FILE = os.path.join(BASE_DIR, "upstream.txt")
OUTPUT_FILE = os.path.join(BASE_DIR, "config", "tvbox.json")
CMS_OUTPUT_FILE = os.path.join(BASE_DIR, "config", "tvbox-cms.json")
HEALTH_REPORT_FILE = os.path.join(BASE_DIR, "config", "health.json")

# 熔断阈值：探测到足够多的 CMS 接口却全部失败，或失败比例过高时，
# 判定为网络/上游异常，不剔除任何站点，保留上一版可用配置。
FAIL_SAFE_MIN_CMS = 3
FAIL_SAFE_MAX_DROP = 0.7


def log(msg):
    print("[%s] %s" % (datetime.now(timezone.utc).isoformat(), msg), flush=True)


def strip_jsonc_comments(text):
    """逐字符剥离 // 行注释与 /* */ 块注释，跳过字符串字面量内的斜杠。"""
    out = []
    i, n = 0, len(text)
    in_str, quote, esc = False, "", False
    in_line, in_block = False, False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line:
            if ch == "\n":
                in_line = False
                out.append(ch)
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                i += 2
                continue
            if ch == "\n":
                out.append(ch)
            i += 1
            continue
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                in_str = False
            i += 1
            continue
        if ch in ('"', "'"):
            in_str, quote = True, ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_json_text(raw_text):
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        cleaned = strip_jsonc_comments(raw_text)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", cleaned))


def fetch_json(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return parse_json_text(raw.decode("utf-8", "ignore"))


def normalize_key(value):
    """保留 Unicode 字母数字（含中文），避免纯中文 key 被判为空而丢弃。"""
    if value is None:
        return ""
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def dedupe(items, key_fn):
    seen, out = set(), []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = normalize_key(key_fn(item))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def load_upstreams(path):
    urls = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            urls.append(line)
    return urls


def is_cms_site(site):
    """只把标准苹果CMS采集接口当作可探活目标；csp/JS/本地引擎站点不误杀。"""
    api = str(site.get("api") or "")
    stype = str(site.get("type", ""))
    return "api.php/provide/vod" in api or (stype == "1" and api.startswith(("http://", "https://")))


def check_cms_site(site, timeout):
    """真实请求 ?ac=list，确认返回非空片单，而不只是 HTTP 200。"""
    api = site["api"]
    sep = "&" if "?" in api else "?"
    req = urllib.request.Request(api + sep + "ac=list", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(65536)
    data = parse_json_text(raw.decode("utf-8", "ignore"))
    items = data.get("list") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) > 0


def site_label(site):
    return "%s (%s)" % (site.get("name") or site.get("key") or "未命名", site.get("api") or "")


def stable_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def write_if_changed(path, new_obj, volatile_keys):
    """只有去掉时间戳后内容真的变了才写盘，减少无意义 commit。"""
    old_obj = None
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                old_obj = json.load(f)
        except Exception:
            old_obj = None

    def stable(o):
        return stable_json({k: v for k, v in o.items() if k not in volatile_keys})

    if old_obj is not None and stable(old_obj) == stable(new_obj):
        log("无实质变化，保留 %s" % path)
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(new_obj, f, ensure_ascii=False, indent=2)
    log("已写入 %s" % path)
    return True


def main():
    parser = argparse.ArgumentParser(description="TVBox 单仓源自动更新")
    parser.add_argument("--upstream", default=UPSTREAM_FILE)
    parser.add_argument("--output", default=OUTPUT_FILE)
    parser.add_argument("--cms-output", default=CMS_OUTPUT_FILE)
    parser.add_argument("--health-report", default=HEALTH_REPORT_FILE)
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--health-check", action="store_true")
    parser.add_argument("--health-workers", type=int, default=16)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--summary-file", default="")
    args = parser.parse_args()

    now = datetime.now(timezone.utc).isoformat()
    urls = load_upstreams(args.upstream)
    log("发现 %d 个上游地址，开始拉取……" % len(urls))

    results = {}
    upstream_ok, upstream_fail = [], []
    if urls:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, len(urls)))) as pool:
            futures = {url: pool.submit(fetch_json, url, args.timeout) for url in urls}
            # 按 upstream.txt 声明顺序收取结果，保证合并顺序确定
            for url in urls:
                try:
                    data = futures[url].result()
                    if not isinstance(data, dict):
                        raise ValueError("返回值不是 JSON 对象")
                    results[url] = data
                    upstream_ok.append(url)
                    log("  成功  %s" % url)
                except Exception as exc:
                    upstream_fail.append({"url": url, "error": str(exc)[:160]})
                    log("  失败  %s -> %s" % (url, exc))

    if not results:
        log("错误：所有上游均拉取失败，保留现有配置不做覆盖")
        if args.summary_file:
            os.makedirs(os.path.dirname(os.path.abspath(args.summary_file)), exist_ok=True)
            with open(args.summary_file, "a", encoding="utf-8") as f:
                f.write("## TVBox 源自动更新：失败告警\n\n所有上游均拉取失败，已保留上一版配置。\n")
        return 1

    merged = {}
    for url in urls:
        data = results.get(url)
        if not isinstance(data, dict):
            continue
        for section in MERGE_SECTIONS:
            items = data.get(section, [])
            if isinstance(items, list):
                merged.setdefault(section, []).extend(items)
        url_list = data.get("url")
        if isinstance(url_list, list) and url_list:
            light = []
            for u in url_list:
                if isinstance(u, str):
                    light.append({
                        "key": "src_%d" % len(light),
                        "name": (u.split("/")[-1] or "源"),
                        "url": u,
                        "type": 0,
                    })
                else:
                    light.append(u)
            merged.setdefault("sites", []).extend(light)

    for section in MERGE_SECTIONS:
        items = merged.get(section, [])
        if section == "sites":
            merged[section] = dedupe(items, lambda x: x.get("key") or x.get("api") or x.get("url"))
        elif section == "lives":
            merged[section] = dedupe(items, lambda x: x.get("key") or x.get("name") or x.get("url"))
        else:
            merged[section] = dedupe(items, lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True))

    if not merged.get("sites"):
        log("错误：合并后没有任何站点，保留现有配置不做覆盖")
        return 1

    cms_sites = [s for s in merged["sites"] if is_cms_site(s)]
    cms_ok, cms_fail = [], []
    removed_keys = set()
    fail_safe = False
    health_note = "未开启探活"

    if args.health_check:
        if cms_sites:
            log("开始探活 %d 个苹果CMS接口……" % len(cms_sites))
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.health_workers) as pool:
                futures = {idx: pool.submit(check_cms_site, s, args.timeout) for idx, s in enumerate(cms_sites)}
                for idx, s in enumerate(cms_sites):
                    try:
                        ok = futures[idx].result()
                    except Exception as exc:
                        log("  探活失败  %s -> %s" % (site_label(s), str(exc)[:120]))
                        ok = False
                    (cms_ok if ok else cms_fail).append(s)
            drop_ratio = len(cms_fail) / len(cms_sites)
            fail_safe = (
                (len(cms_ok) == 0 and len(cms_sites) >= FAIL_SAFE_MIN_CMS)
                or drop_ratio > FAIL_SAFE_MAX_DROP
            )
            if fail_safe:
                health_note = "熔断保护触发：失败率 %.0f%%，本轮不剔除任何站点" % (drop_ratio * 100)
                log(health_note)
            else:
                removed_keys = {normalize_key(s.get("key") or s.get("api") or s.get("url")) for s in cms_fail}
                merged["sites"] = [
                    s for s in merged["sites"]
                    if normalize_key(s.get("key") or s.get("api") or s.get("url")) not in removed_keys
                ]
                log("探活完成：通过 %d / 失败 %d（已剔除失败项）" % (len(cms_ok), len(cms_fail)))
                health_note = "已剔除 %d 个失活苹果CMS接口" % len(cms_fail)
        else:
            health_note = "没有可探活的苹果CMS接口"

    cms_only = [s for s in merged["sites"] if is_cms_site(s)]
    if args.health_check and not fail_safe:
        cms_only = cms_ok

    # 主配置（保持原有字段结构，导入地址不变）
    main_cfg = {s: merged.get(s, []) for s in MERGE_SECTIONS}
    main_cfg["last_updated"] = now
    main_cfg["upstream_count"] = len(urls)
    main_cfg["source_count"] = sum(len(main_cfg[s]) for s in MERGE_SECTIONS)
    main_cfg["cms_verified"] = (len(cms_ok) if (args.health_check and not fail_safe) else None)

    # 精简版：只保留苹果CMS标准接口 + 直播/解析/规则，适合网络受限或老版本客户端
    cms_cfg = {
        "sites": cms_only,
        "lives": merged.get("lives", []),
        "rules": merged.get("rules", []),
        "flags": merged.get("flags", []),
        "parses": merged.get("parses", []),
        "last_updated": now,
        "upstream_count": len(urls),
        "source_count": len(cms_only) + sum(len(merged.get(s, [])) for s in ("lives", "rules", "flags", "parses")),
        "profile": "cms-only",
    }

    health = {
        "checked_at": now,
        "upstream_total": len(urls),
        "upstream_ok": upstream_ok,
        "upstream_failed": upstream_fail,
        "sites_before_health": len(merged.get("sites", [])) + len(removed_keys),
        "sites_after_health": len(merged.get("sites", [])),
        "cms_total": len(cms_sites),
        "cms_ok": [site_label(s) for s in cms_ok],
        "cms_failed": [site_label(s) for s in cms_fail],
        "fail_safe": fail_safe,
        "note": health_note,
    }

    stats = {
        "upstream_ok": len(upstream_ok),
        "upstream_failed": len(upstream_fail),
        "sites": len(main_cfg["sites"]),
        "lives": len(main_cfg["lives"]),
        "parses": len(main_cfg["parses"]),
        "rules": len(main_cfg["rules"]),
        "cms_verified": len(cms_ok),
        "cms_failed": len(cms_fail),
        "cms_only_sites": len(cms_only),
        "fail_safe": fail_safe,
        "note": health_note,
    }
    log("STATS " + json.dumps(stats, ensure_ascii=False))

    if args.summary_file:
        lines = [
            "## TVBox 源自动更新",
            "",
            "| 指标 | 数值 |",
            "| --- | --- |",
            "| 上游成功 / 总数 | %d / %d |" % (len(upstream_ok), len(urls)),
            "| 主配置 sites / lives / parses / rules | %d / %d / %d / %d |" % (
                len(main_cfg["sites"]), len(main_cfg["lives"]), len(main_cfg["parses"]), len(main_cfg["rules"])),
            "| 苹果CMS探活通过 / 失败 | %d / %d |" % (len(cms_ok), len(cms_fail)),
            "| 精简版(cms-only) sites | %d |" % len(cms_only),
            "| 熔断保护 | %s |" % ("是" if fail_safe else "否"),
            "",
            "说明：%s" % health_note,
        ]
        if upstream_fail:
            lines += ["", "### 上游失败", ""] + ["- %s -> %s" % (x["url"], x["error"]) for x in upstream_fail]
        if cms_fail and not fail_safe:
            lines += ["", "### 已剔除的失活接口", ""] + ["- %s" % site_label(s) for s in cms_fail]
        os.makedirs(os.path.dirname(os.path.abspath(args.summary_file)), exist_ok=True)
        with open(args.summary_file, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    if args.dry_run:
        log("dry-run 模式，未写文件")
        return 0

    write_if_changed(args.output, main_cfg, ("last_updated",))
    write_if_changed(args.cms_output, cms_cfg, ("last_updated",))
    write_if_changed(args.health_report, health, ("checked_at",))
    return 0


if __name__ == "__main__":
    sys.exit(main())
